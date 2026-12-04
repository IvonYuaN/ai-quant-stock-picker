#!/usr/bin/env python3
"""高流动性档容量估算 —— 这套策略能吃多少钱。

动机：验证报告里明确列的「未测」项。核心问题不是「策略有没有 alpha」（六层验证已过），
而是「等权持有 ~1500 只票、每 5 日调仓，冲击成本会不会把 alpha 吃掉」。

## 算法

等权组合，N 只持仓，总资金 V ⇒ 每只持仓 V/N。
每 STEP 日调仓一次，单票单次成交额 = V/N（全买或全卖）。
要求单票单次成交额 ≤ 该票日均成交额 × max_impact_ratio（默认 1%，保守）。

⇒ V_max = N × min_over_pool(日均成交额) × max_impact_ratio

取池内**成交额 P10**（最保守的十分位）而不是中位数 —— 等权时所有票一样多钱，
受限的是最清淡的那只，用中位数算会把容量高估 3~5 倍。

## 口径

- 只用高流动性档（成交额前 1/3），与实盘实现一致
- 成交额 = volume × close 近似（库内 amount 列全 NULL）
- 每个信号日独立算，最后取中位数（不取最优日）

用法：
    python research/exclusion_h10_capacity.py --db data/astocks_raw.db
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

STEP = 5
H = 10
HIGH_PCT = 33.3
MAX_IMPACT_RATIO = 0.01   # 单票单次成交 ≤ 日均成交额 1%
SAFE_PERCENTILE = 10      # 用池内成交额 P10 做保守估计


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((len(sorted_vals) - 1) * q / 100.0))
    return sorted_vals[max(0, min(idx, len(sorted_vals) - 1))]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--impact-ratio", type=float, default=MAX_IMPACT_RATIO)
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
            f"SELECT ts_code, trade_date, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall())
        conn.close()

    # date -> list[(code, turnover)]
    by_date: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for code, date, c, v in all_rows:
        if c and v and float(c) > 0 and float(v) > 0:
            by_date[date].append((code, float(v) * float(c)))

    all_dates = sorted(by_date)
    print(f"交易日历: {len(all_dates)} 日")

    per_day = []
    for i in range(0, len(all_dates) - H - 1, STEP):
        d = all_dates[i]
        rows = by_date[d]
        if len(rows) < 300:
            continue
        rows_sorted = sorted(rows, key=lambda x: x[1])  # 按成交额升序
        n = len(rows_sorted)
        keep = max(1, int(round(n * args.high_pct / 100.0)))
        high = rows_sorted[n - keep:]          # 高流动性档
        turns = sorted(t for _, t in high)
        p10 = _pct(turns, SAFE_PERCENTILE)
        p25 = _pct(turns, 25)
        p50 = _pct(turns, 50)
        # 等权：最清淡的那只决定容量
        cap_p10 = len(high) * p10 * args.impact_ratio
        cap_p50 = len(high) * p50 * args.impact_ratio
        per_day.append({
            "date": d,
            "n_high": len(high),
            "turnover_p10": p10,
            "turnover_p25": p25,
            "turnover_p50": p50,
            "capacity_p10": cap_p10,
            "capacity_p50": cap_p50,
        })

    if not per_day:
        print("样本不足", file=sys.stderr)
        return 1

    def med(key):
        vals = sorted(x[key] for x in per_day)
        return vals[len(vals) // 2]

    n_high_med = med("n_high")
    p10_med = med("turnover_p10")
    p50_med = med("turnover_p50")
    cap_p10 = med("capacity_p10")
    cap_p50 = med("capacity_p50")

    def fmt(v: float) -> str:
        if v >= 1e8:
            return f"{v/1e8:.2f} 亿"
        if v >= 1e4:
            return f"{v/1e4:.0f} 万"
        return f"{v:.0f}"

    print(f"\n=== 容量估算（tier=high 前 {args.high_pct:.1f}%，单票冲击上限 "
          f"{args.impact_ratio*100:.1f}%/次）===")
    print(f"  高流动性档票数（中位）: {int(n_high_med)} 只")
    print(f"  日均成交额 P10: {fmt(p10_med)}   P50: {fmt(p50_med)}")
    print(f"  容量（按 P10 保守）: {fmt(cap_p10)}")
    print(f"  容量（按 P50 乐观）: {fmt(cap_p50)}")
    print(f"  每只票分配（P10 口径）: {fmt(cap_p10 / max(1, n_high_med))}")

    bol = cap_p10 >= 3e8
    print(f"\n判读: {'✅ 容量 ≥ 3 亿，个人/小机构规模无压力' if bol else '⚠️ 容量偏小，大资金受限'}")
    print(f"  注：单票单次成交 ≤ 日均 {args.impact_ratio*100:.1f}% 是保守假设；"
          f"实际小单冲击更小，容量可上浮。")

    summary = {
        "probe": "exclusion_h10_capacity",
        "step": STEP,
        "horizon": H,
        "high_pct": args.high_pct,
        "impact_ratio": args.impact_ratio,
        "safe_percentile": SAFE_PERCENTILE,
        "window": f"{args.start}~{args.end}",
        "n_days_sampled": len(per_day),
        "n_high_median": int(n_high_med),
        "turnover_p10_median": round(p10_med, 2),
        "turnover_p50_median": round(p50_med, 2),
        "capacity_p10": round(cap_p10, 2),
        "capacity_p50": round(cap_p50, 2),
        "per_stock_p10": round(cap_p10 / max(1, n_high_med), 2),
        "verdict": "SUFFICIENT" if bol else "CONSTRAINED",
    }
    out = Path(args.out) if args.out else HERE / "out_h10_capacity.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
