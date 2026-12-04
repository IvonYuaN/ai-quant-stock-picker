#!/usr/bin/env python3
"""调仓频率 × 持有期 二维扫描 —— (STEP=5, H=10) 是平台还是孤立峰值？

动机：现在实盘推荐形态是 STEP=5 调仓 / H=10 持有。如果这个点在参数平面上是
一根孤立尖峰，那它就是被挑出来的；只有落在**平台**上才算稳。

## 换手与成本的关系（必须先说清）

持有 H 日、每 STEP 日调一次仓 ⇒ 稳态下持仓由 H/STEP 批叠加。
每 STEP 日卖掉最老一批 = STEP/H 的仓位，所以：

    单次调仓换手 = 2 × STEP/H（买 + 卖）
    年换手倍数   = (252/STEP) × (2 × STEP/H) = 504/H

⇒ **换手只由 H 决定，与 STEP 无关**。H=10 ⇒ 年换手 50.4 倍。
笔者的回测口径是每笔持仓扣一次往返成本（`COST_ROUND_TRIP`），等价于按笔计成本，
所以下面的年化读数**已经是扣成本后的净值**。

## 扫描范围

STEP ∈ {3, 5, 10, 15}, H ∈ {5, 10, 15, 20}, 只跑 STEP ≤ H（否则持仓批次重叠不上）。
全样本口径（不做 WF）用于找平台；最优组合需要另行 WF 复核。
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
HIGH_PCT = 33.3
TOP_N = 500
STEPS = [3, 5, 10, 15]
HORIZONS = [5, 10, 15, 20]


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
    ap.add_argument("--top-n", type=int, default=TOP_N)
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

    by_code: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and float(o) > 0 and float(c) > 0:
            by_code[code][date] = (float(o), float(c), float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    # 信号日特征（on/idr/turnover），与 H 无关，只算一次
    day_feats: dict[str, dict[str, tuple[float, float, float]]] = {}
    for sd in all_dates:
        j = date_idx[sd]
        if j == 0:
            continue
        prev_d = all_dates[j - 1]
        feats: dict[str, tuple[float, float, float]] = {}
        for code, m in by_code.items():
            cur = m.get(sd)
            prev = m.get(prev_d)
            if not cur or not prev:
                continue
            o, c, turn = cur
            pc = prev[1]
            if pc <= 0 or c <= 0:
                continue
            on = o / pc - 1
            idr = c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr, turn)
        if len(feats) >= 300:
            day_feats[sd] = feats
    print(f"可用信号日: {len(day_feats)}")

    # 高流动性档 + top-N 截断（只算一次，与 STEP/H 无关）
    pools: dict[str, dict[str, tuple[float, float]]] = {}
    for sd, feats in day_feats.items():
        ranked = sorted(feats, key=lambda x: feats[x][2])
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        high = ranked[len(ranked) - keep:]
        if args.top_n and len(high) > args.top_n:
            high = high[-args.top_n:]
        pools[sd] = {c: (feats[c][0], feats[c][1]) for c in high}
    print(f"底池构建完成（每期约 {sum(len(v) for v in pools.values())/max(1,len(pools)):.0f} 只）\n")

    grid = []
    print(f"{'STEP':>5} {'H':>4} {'n':>5} {'mean/期':>10} {'t':>7} {'超额年化':>9} "
          f"{'kept年化':>9} {'floor年化':>10} {'年换手':>7}")
    for STEP in STEPS:
        for H in HORIZONS:
            if STEP > H:
                continue
            excess = []
            kept_abs = []
            floor_abs = []
            for sd in sorted(pools):
                j = date_idx[sd]
                if j + H >= len(all_dates):
                    continue
                if j % STEP != 0:      # 固定相位，避免同一信号日被重复计入
                    continue
                td = all_dates[j + H]
                pool = pools[sd]
                fwd = {}
                for code in pool:
                    end = by_code[code].get(td)
                    if end and end[1] > 0:
                        cur = by_code[code][sd]
                        fwd[code] = end[1] / cur[1] - 1
                if len(fwd) < 20:
                    continue
                m = len(fwd)
                k = max(1, m // 10)
                s_on = sorted(fwd, key=lambda x: pool[x][0])
                s_in = sorted(fwd, key=lambda x: pool[x][1])
                exclude = set(s_on[:k]) | set(s_in[-k:])
                kept = [c for c in fwd if c not in exclude]
                if not kept:
                    continue
                all_mean = sum(fwd[c] for c in fwd) / m - COST_ROUND_TRIP
                kept_mean = sum(fwd[c] for c in kept) / len(kept) - COST_ROUND_TRIP
                excess.append(kept_mean - all_mean)
                kept_abs.append(kept_mean)
                floor_abs.append(all_mean)

            if len(excess) < 5:
                continue
            mean_ex = sum(excess) / len(excess)
            t_ex, _, n = _tstat(excess)
            annual = mean_ex * (252 / H)  # 🔴 重叠持仓：H/STEP 批叠加，年化必须除 H 而非 STEP
            turnover = 504 / H
            k_ann = sum(kept_abs) / len(kept_abs) * (252 / H)
            f_ann = sum(floor_abs) / len(floor_abs) * (252 / H)
            grid.append({
                "step": STEP, "horizon": H, "n_periods": n,
                "mean_excess_pct": round(mean_ex * 100, 4),
                "t": round(t_ex, 2) if t_ex else None,
                "annual_excess_pct": round(annual * 100, 2),
                "kept_annual_pct": round(k_ann * 100, 2),
                "floor_annual_pct": round(f_ann * 100, 2),
                "annual_turnover_x": round(turnover, 1),
                "annual_cost_pct": round(turnover * COST_ROUND_TRIP * 100, 2),
            })
            print(f"{STEP:>5} {H:>4} {n:>5} {mean_ex*100:>+9.4f}% {t_ex:>7.2f} "
                  f"{annual*100:>+8.2f}% {k_ann*100:>+8.2f}% {f_ann*100:>+8.2f}% {turnover:>6.1f}x")

    # 平台判读：把 t 值排成矩阵看是否孤立
    print("\n=== t 值矩阵（行=STEP, 列=H）===")
    print("       " + "".join(f"{h:>9}" for h in HORIZONS))
    for STEP in STEPS:
        row = f"{STEP:>5}  "
        for H in HORIZONS:
            if STEP > H:
                row += f"{'—':>9}"
            else:
                v = next((g["t"] for g in grid if g["step"] == STEP and g["horizon"] == H), None)
                row += f"{(f'{v:.2f}' if v else '—'):>9}"
        print(row)

    ts = [g["t"] for g in grid if g["t"] is not None]
    if ts:
        strong = sum(1 for v in ts if v >= 2.0)
        print(f"\n平台判定: {strong}/{len(ts)} 个组合 t≥2.0")
        print(f"  {'✅ 参数平台（多数组合有效，非孤立峰值）' if strong >= len(ts) * 0.6 else '⚠️ 孤立峰值，过拟合风险高'}")

    summary = {
        "probe": "exclusion_h10_freq_horizon_matrix",
        "high_pct": args.high_pct,
        "top_n": args.top_n,
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "window": f"{args.start}~{args.end}",
        "grid": grid,
        "turnover_note": "年换手 = 504/H（只由持有期决定，与调仓间隔无关）",
    }
    out = Path(args.out) if args.out else HERE / "out_h10_matrix.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
