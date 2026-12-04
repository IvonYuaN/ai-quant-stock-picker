#!/usr/bin/env python3
"""H=10 排除过滤器流动性分层 —— alpha 是不是只藏在买不到的票里？

动机：排除过滤器留 80% 等权 = 数千只票，其中必然包含成交极清淡的小票。
如果 alpha 全部集中在低流动性档，实盘容量就很小（冲击成本吃掉超额）。
这是验证报告里明确列的「未测」项。

做法：信号日按 **成交额**（volume × close，库内 amount 全 NULL 故近似）
把全池分三档，每档内独立跑排除过滤器，比较超额。

判据：
- 若高流动性档仍有 t≥2 ⇒ alpha 可交易（大盘票也有效）
- 若只有低流动性档显著 ⇒ alpha 是流动性溢价，实盘容量受限

口径：STEP=5, H=10, close-to-close, 往返成本 0.15%。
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
            f"SELECT ts_code, trade_date, open_qfq, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall())
        conn.close()

    # code -> date -> (o, c, turnover_approx)
    by_code: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and o > 0 and c > 0:
            turnover = float(v) * float(c) if v else 0.0
            by_code[code][date] = (float(o), float(c), turnover)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    # 信号日特征：overnight / intraday / turnover / fwd return
    signal_days: list[tuple[dict[str, tuple[float, float, float, float]]]] = []
    for i in range(0, len(all_dates) - H - 1, STEP):
        sd = all_dates[i]
        if date_idx[sd] + H >= len(all_dates):
            continue
        td = all_dates[date_idx[sd] + H]
        feats: dict[str, tuple[float, float, float, float]] = {}
        for code, m in by_code.items():
            cur = m.get(sd)
            if not cur:
                continue
            o, c, turn = cur
            # 前一日收盘
            j = date_idx[sd]
            if j == 0:
                continue
            prev = m.get(all_dates[j - 1])
            if not prev:
                continue
            pc = prev[1]
            if pc <= 0:
                continue
            on = o / pc - 1
            idr = c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            end = m.get(td)
            if not end:
                continue
            ec = end[1]
            if ec <= 0:
                continue
            fwd = ec / c - 1
            feats[code] = (on, idr, turn, fwd)
        if len(feats) >= 300:
            signal_days.append(feats)

    print(f"可用信号日: {len(signal_days)}\n")

    def run_tier(feats: dict, tier: str) -> float | None:
        codes_list = list(feats)
        n = len(codes_list)
        if n < 100:
            return None
        if tier == "all":
            pool = codes_list
        else:
            ranked = sorted(codes_list, key=lambda x: feats[x][2])  # 成交额升序
            third = n // 3
            if tier == "low":
                pool = ranked[:third]
            elif tier == "mid":
                pool = ranked[third: 2 * third]
            else:  # high
                pool = ranked[2 * third:]
        if len(pool) < 100:
            return None
        m = len(pool)
        k = max(1, m // 10)
        s_on = sorted(pool, key=lambda x: feats[x][0])
        s_in = sorted(pool, key=lambda x: feats[x][1])
        exclude = set(s_on[:k]) | set(s_in[-k:])
        kept = [c for c in pool if c not in exclude]
        if not kept:
            return None
        all_mean = sum(feats[c][3] for c in pool) / m - COST_ROUND_TRIP
        kept_mean = sum(feats[c][3] for c in kept) / len(kept) - COST_ROUND_TRIP
        return kept_mean - all_mean

    results = {}
    for tier in ("all", "low", "mid", "high"):
        excess = []
        for feats in signal_days:
            ex = run_tier(feats, tier)
            if ex is not None:
                excess.append(ex)
        if not excess:
            results[tier] = {"error": "no data"}
            continue
        m = sum(excess) / len(excess)
        t, _, n = _tstat(excess)
        results[tier] = {
            "n_days": n,
            "mean_excess_pct": round(m * 100, 4),
            "t": round(t, 2) if t else None,
            "annual_excess_pct": round(m * 100 * 252 / STEP, 2),
            "pass": bool(m > 0 and t is not None and t >= 2.0),
        }
        r = results[tier]
        print(f"{tier:>5}: n={r['n_days']}  mean={r['mean_excess_pct']:+.4f}%  "
              f"t={r['t']}  年化={r['annual_excess_pct']:+.2f}%  "
              f"{'✅' if r['pass'] else '❌'}")

    print("\n判读：")
    if results.get("high", {}).get("pass"):
        print("  ✅ 高流动性档仍显著 ⇒ alpha 不依赖流动性溢价，容量不是硬伤")
    else:
        print("  ❌ 高流动性档不显著 ⇒ alpha 集中在清淡票，实盘容量受限")

    summary = {
        "probe": "exclusion_h10_liquidity",
        "step": STEP,
        "horizon": H,
        "window": f"{args.start}~{args.end}",
        "turnover_proxy": "volume * close (amount 列全 NULL)",
        "results": results,
    }
    out = Path(args.out) if args.out else HERE / "out_h10_liquidity.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
