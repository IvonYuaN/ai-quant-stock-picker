#!/usr/bin/env python3
"""排除过滤器净值回测 —— 「每期均值年化」掩盖了真实持有体验，必须看净值。

## 为什么要做这个

矩阵给出两个口径，差 10~20 倍：
- 全样本（含 2023-09~2024-03 暴跌段）：H=10 kept 绝对年化 +0.68%
- walk-forward（跳过前 125 天）：H=10 pick 绝对年化 +16.19%

「每期收益均值 × 年化系数」把两段极端行情平摊了，既不代表「从暴跌起点持有」
也不代表「躲过暴跌后持有」。真实体验必须看**复利净值曲线**和**最大回撤**。

## 做法

固定资金、逐 STEP 日调仓、按 H 日持有、每笔扣往返成本、**复利**累计。

起点敏感性：从 2023-09、2024-03、2024-09 三个起点分别跑 ——
同一策略换个起点结果差多少，直接说明它依赖不依赖「避开某段行情」。

## 组合收益的正确算法（重叠持仓）

持有 H 日 / 每 STEP 日调仓 ⇒ H/STEP 批叠加，每批权重 STEP/H。
每期的组合收益 = Σ(每批收益 × STEP/H)，等价于「滚动窗口内所有批次的加权平均」。
本脚本按批次记账：每 STEP 日开一批新仓（权重 STEP/H），H 日后该批到期结算。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
HIGH_PCT = 33.3
TOP_N = 500


def _max_drawdown(nav: list[float]) -> float:
    peak = nav[0]
    mdd = 0.0
    for v in nav:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--top-n", type=int, default=TOP_N)
    ap.add_argument("--cost", type=float, default=COST_ROUND_TRIP)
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

    print(f"股票池: {len(codes)} 只, 成本 {args.cost*100:.2f}% 往返")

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

    by_code: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and float(o) > 0 and float(c) > 0:
            by_code[code][date] = (float(o), float(c), float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日 ({all_dates[0]} ~ {all_dates[-1]})\n")

    # 信号日特征（与 H 无关）
    day_pools: dict[str, dict[str, tuple[float, float]]] = {}
    for sd in all_dates:
        j = date_idx[sd]
        if j == 0:
            continue
        prev_d = all_dates[j - 1]
        feats = {}
        for code, m in by_code.items():
            cur, prev = m.get(sd), m.get(prev_d)
            if not cur or not prev:
                continue
            o, c, turn = cur
            pc = prev[1]
            if pc <= 0 or c <= 0:
                continue
            on, idr = o / pc - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr, turn)
        if len(feats) < 300:
            continue
        ranked = sorted(feats, key=lambda x: feats[x][2])
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        high = ranked[len(ranked) - keep:]
        if args.top_n and len(high) > args.top_n:
            high = high[-args.top_n:]
        day_pools[sd] = {c: (feats[c][0], feats[c][1]) for c in high}

    results = {}
    for STEP, H in [(5, 10), (5, 20)]:
        for anchor_label, anchor in [("2023-09 起（含暴跌）", all_dates[0]),
                                     ("2024-03 起（跳过暴跌）", None),
                                     ("2024-09 起", None)]:
            if anchor is None:
                target = "2024-03" if "2024-03" in anchor_label else "2024-09"
                cand = [d for d in all_dates if d[:6] >= target.replace("-", "")]
                if not cand:
                    continue
                anchor = cand[0]
            ai = date_idx[anchor]

            # 批次记账：每个 STEP 日开一批，H 日后结算
            # 组合净值按「每批权重 = STEP/H」加权滚动
            nav = 1.0
            nav_floor = 1.0
            roll = STEP / H            # 每批权重
            nav_series = [1.0]
            # pending 批次在结算时贡献；未结算期间按已实现部分滚动（简化：结算时一次性计入）
            # 更严谨做法：每日重估，但需要每票逐日价格，成本高。
            # 这里按「批次到期结算」记账，等价于持有到期策略，不含中途波动 —— 
            # 会低估回撤，但年化与矩阵口径一致，可用于起点敏感度对比。

            i = ai
            while i + H < len(all_dates):
                sd = all_dates[i]
                pool = day_pools.get(sd)
                if pool:
                    td = all_dates[i + H]
                    fwd = {}
                    for code in pool:
                        cur = by_code[code].get(sd)
                        end = by_code[code].get(td)
                        if cur and end and end[1] > 0:
                            fwd[code] = end[1] / cur[1] - 1
                    if len(fwd) >= 20:
                        m = len(fwd)
                        k = max(1, m // 10)
                        s_on = sorted(fwd, key=lambda x: pool[x][0])
                        s_in = sorted(fwd, key=lambda x: pool[x][1])
                        exc = set(s_on[:k]) | set(s_in[-k:])
                        kept = [c for c in fwd if c not in exc]
                        if kept:
                            kr = sum(fwd[c] for c in kept) / len(kept) - args.cost
                            fr = sum(fwd[c] for c in fwd) / m - args.cost
                            nav *= (1 + kr * roll)
                            nav_floor *= (1 + fr * roll)
                            nav_series.append(nav)
                i += STEP

            n_periods = len(nav_series) - 1
            years = n_periods * STEP / 252
            cagr = nav ** (1 / years) - 1 if years > 0 else 0
            cagr_floor = nav_floor ** (1 / years) - 1 if years > 0 else 0
            mdd = _max_drawdown(nav_series)

            key = f"S{STEP}_H{H}|{anchor_label}"
            results[key] = {
                "step": STEP, "horizon": H, "anchor": anchor_label,
                "n_periods": n_periods,
                "final_nav": round(nav, 4),
                "final_nav_floor": round(nav_floor, 4),
                "cagr_pct": round(cagr * 100, 2),
                "cagr_floor_pct": round(cagr_floor * 100, 2),
                "max_drawdown_pct": round(mdd * 100, 2),
            }
            print(f"STEP={STEP} H={H:<2} {anchor_label:<20} "
                  f"期数={n_periods:>3}  净值={nav:>6.3f} (floor {nav_floor:>6.3f})  "
                  f"年化={cagr*100:>+7.2f}% (floor {cagr_floor*100:>+6.2f}%)  "
                  f"MDD={mdd*100:>7.2f}%")

    print("\n🔴 读法：同一策略换起点，年化差多少 = 它有多依赖「避开某段行情」。")
    summary = {
        "probe": "exclusion_h10_equity",
        "high_pct": args.high_pct,
        "top_n": args.top_n,
        "cost_round_trip_pct": args.cost * 100,
        "window": f"{args.start}~{args.end}",
        "note": ("批次到期结算口径（不含中途波动），年化与矩阵一致；"
                 "MDD 因此被低估，只用来看相对差异"),
        "results": results,
    }
    out = Path(args.out) if args.out else HERE / "out_h10_equity.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
