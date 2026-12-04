#!/usr/bin/env python3
"""持仓宽度扫描 —— 1777 只等权不可执行，收窄到多少只还能保住 alpha。

## 为什么必须回答这个

高流动性档 = 1777 只票等权、每 5 日调仓。现实中要下 1777 笔单，散户做不了，
小机构也要程序化交易。但历史结论是「alpha 来自分散，top-N 选股全负」
（`highfreq_exclusion_probe` 的 TOP_N=5/10/20 全 FAIL）。

⚠️ 注意那两个结论测的不是同一件事：
- 旧结论的 top-N = **按打分排序取前 N**（选优）
- 本脚本的 top-N = **从 kept 池里按成交额取前 N**（不是选优，只是截断流动性最好的）

如果「按成交额截断」能把 N 降到几百还能保住 alpha，策略就可执行了；
如果一截断就崩，那它只能作为大资金的篮子策略，散户无法复现。

## 口径

STEP=5, H=10, close-to-close, 往返成本 0.15%, 高流动性档（成交额前 1/3）为底池。
持仓数 N ∈ {50, 100, 200, 500, 1000, 0(=全档)}，0 表示不截断。

判据：N 对应的超额 t 与全档 t 的比值（保留率）+ 是否仍 t≥2。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
STEP = 5
H = 10
HIGH_PCT = 33.3
BREADTHS = [50, 100, 200, 500, 1000, 0]


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    sym_file = args.symbols_file
    if sym_file and Path(sym_file).exists():
        codes = [line.strip() for line in Path(sym_file).read_text().splitlines() if line.strip()]
    else:
        conn = sqlite3.connect(db_path)
        codes = [r[0] for r in conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
        conn.close()

    print(f"股票池: {len(codes)} 只")

    all_rows = []
    for i in range(0, len(codes), 500):
        batch = codes[i:i + 500]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        all_rows.extend(conn.execute(
            f"SELECT ts_code, trade_date, open, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall())
        conn.close()

    # code -> date -> (open, close, turnover)
    by_code: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and float(o) > 0 and float(c) > 0:
            by_code[code][date] = (float(o), float(c),
                                   float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    # 预计算每个信号日的高流动性档 + 各自 fwd 收益
    day_pools: list[dict[str, tuple[float, float, float]]] = []  # code -> (on, idr, turnover, fwd)
    for sd in all_dates:
        j = date_idx[sd]
        if j + H >= len(all_dates) or j == 0:
            continue
        td = all_dates[j + H]
        prev_d = all_dates[j - 1]
        feats: dict[str, tuple[float, float, float, float]] = {}
        for code, m in by_code.items():
            cur = m.get(sd)
            prev = m.get(prev_d)
            end = m.get(td)
            if not cur or not prev or not end:
                continue
            o, c, turn = cur
            pc = prev[1]
            if pc <= 0 or c <= 0 or end[1] <= 0:
                continue
            on = o / pc - 1
            idr = c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr, turn, end[1] / c - 1)
        if len(feats) < 300:
            continue
        # 高流动性档
        ranked = sorted(feats, key=lambda x: feats[x][2])
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        high = {c: feats[c] for c in ranked[len(ranked) - keep:]}
        day_pools.append(high)

    print(f"可用信号日: {len(day_pools)}\n")

    results = {}
    for N in BREADTHS:
        excess = []
        for pool in day_pools:
            codes_list = list(pool)
            m = len(codes_list)
            if N and m > N:
                # 按成交额降序取前 N（截断流动性最好的）
                ranked = sorted(codes_list, key=lambda x: pool[x][2], reverse=True)
                pool_use = {c: pool[c] for c in ranked[:N]}
            else:
                pool_use = pool
            mm = len(pool_use)
            if mm < 20:
                continue
            k = max(1, mm // 10)
            s_on = sorted(pool_use, key=lambda x: pool_use[x][0])
            s_in = sorted(pool_use, key=lambda x: pool_use[x][1])
            exclude = set(s_on[:k]) | set(s_in[-k:])
            kept = [c for c in pool_use if c not in exclude]
            if not kept:
                continue
            all_mean = sum(pool_use[c][3] for c in pool_use) / mm - COST_ROUND_TRIP
            kept_mean = sum(pool_use[c][3] for c in kept) / len(kept) - COST_ROUND_TRIP
            excess.append(kept_mean - all_mean)

        if not excess:
            results[N] = {"error": "no data"}
            continue
        mean_ex = sum(excess) / len(excess)
        t_ex, _, n = _tstat(excess)
        results[N] = {
            "n_holdings": N if N else "all",
            "n_periods": n,
            "mean_excess_pct": round(mean_ex * 100, 4),
            "t": round(t_ex, 2) if t_ex else None,
            "annual_excess_pct": round(mean_ex * 100 * 252 / STEP, 2),
            "pass": bool(mean_ex > 0 and t_ex is not None and t_ex >= 2.0),
        }
        r = results[N]
        label = f"N={N}" if N else "全档(1777)"
        print(f"{label:<12} n={r['n_periods']}  mean={r['mean_excess_pct']:+.4f}%  "
              f"t={r['t']:>5}  年化={r['annual_excess_pct']:+.2f}%  "
              f"{'✅' if r['pass'] else '❌'}")

    full_t = results.get(0, {}).get("t")
    if full_t:
        print(f"\n保留率（相对全档 t={full_t}）:")
        for N in BREADTHS:
            if N == 0:
                continue
            r = results.get(N, {})
            if r.get("t") is not None:
                print(f"  N={N:<5}: {r['t']/full_t*100:5.1f}%")

    summary = {
        "probe": "exclusion_h10_breadth",
        "step": STEP,
        "horizon": H,
        "high_pct": args.high_pct,
        "window": f"{args.start}~{args.end}",
        "breadths": {str(k): v for k, v in results.items()},
        "note": ("截断按成交额降序（流动性最好的 N 只），不是按打分选优 —— "
                 "与 highfreq_exclusion_probe 的 TOP_N（打分选前 N）不是同一件事"),
    }
    out = Path(args.out) if args.out else HERE / "out_h10_breadth.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
