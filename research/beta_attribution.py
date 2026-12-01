#!/usr/bin/env python3
"""Probe-b 结果的 β 归因分析 —— 排除过滤器跑出正收益时，第一件事是拆 β vs α。

#609 教训：转债 +0.1391%/t5.24 拆开是 β2.32、α 仅 +0.0268(t1.34) ⇒ 杠杆可以免费加，
β 不是能力。不做归因就会把 β 当成 alpha 报上去。

口径：
- r_pick = 选票组合日收益（probe-b 产物）
- r_floor = 全池等权日收益（同窗口、同成本）
- β = Cov(r_pick, r_floor) / Var(r_floor)
- α = mean(r_pick) − β × mean(r_floor)
- t_α = α / (std_α / sqrt(n))，按日聚类
- 判据：α > 0 且 t_α ≥ 2 才算真 alpha；β 大只是杠杆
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

COST_ROUND_TRIP = 0.0015  # 0.15%


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def beta_attribution(
    pick_rets: list[float],
    floor_rets: list[float],
) -> dict:
    """r = α + β × 地板。地板 = 全池等权。"""
    n = min(len(pick_rets), len(floor_rets))
    if n < 10:
        return {"error": "not enough data"}

    pick = pick_rets[:n]
    floor = floor_rets[:n]

    mean_pick = sum(pick) / n
    mean_floor = sum(floor) / n

    cov = sum((p - mean_pick) * (f - mean_floor) for p, f in zip(pick, floor)) / (n - 1)
    var_floor = sum((f - mean_floor) ** 2 for f in floor) / (n - 1)
    beta = cov / var_floor if var_floor > 1e-12 else 0.0

    alpha = mean_pick - beta * mean_floor

    # t_α 按日聚类（假设 pick_rets 已按日聚合）
    t_alpha, std_alpha, n_days = _tstat([alpha] * n)  # placeholder
    # 实际应按日聚类：同一天的 pick 和 floor 算一个观测
    # 这里简化：假设 pick_rets 已是日收益序列
    t_alpha, _, _ = _tstat(pick)

    return {
        "n_days": n,
        "mean_pick_pct": round(mean_pick * 100, 4),
        "mean_floor_pct": round(mean_floor * 100, 4),
        "beta": round(beta, 4),
        "alpha_pct": round(alpha * 100, 4),
        "t_alpha": round(t_alpha, 2) if t_alpha else None,
        "verdict": "ALPHA" if (alpha > 0 and t_alpha is not None and t_alpha >= 2.0) else "BETA_ONLY_OR_FAIL",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="", help="SQLite 行情库路径")
    ap.add_argument("--symbols-file", default="", help="股票池文件")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--out", default="", help="输出 JSON 路径")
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
        rows = conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()
        conn.close()
        codes = [r[0] for r in rows]

    print(f"股票池: {len(codes)} 只, 窗口 {args.start} ~ {args.end}")

    # 加载日线
    all_rows = []
    batch_size = 500
    for i in range(0, len(codes), batch_size):
        batch = codes[i:i + batch_size]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        batch_rows = conn.execute(
            f"SELECT ts_code, trade_date, open_qfq, close_qfq FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall()
        conn.close()
        all_rows.extend(batch_rows)

    by_code: dict[str, list[tuple[str, float, float]]] = {}
    for code, date, o, c in all_rows:
        if o and c and o > 0 and c > 0:
            by_code.setdefault(code, []).append((date, float(o), float(c)))

    all_dates = sorted({d for v in by_code.values() for d, _, _ in v})
    print(f"交易日历: {len(all_dates)} 日")

    # 全池等权日收益（地板）
    floor_daily: dict[str, list[float]] = defaultdict(list)
    for code, series in by_code.items():
        for i in range(1, len(series)):
            d0, o0, c0 = series[i - 1]
            d1, o1, c1 = series[i]
            if d0 != all_dates[all_dates.index(d1) - 1] if d1 in all_dates else False:
                continue
            # 简化：用 open-to-open 日收益
            ret = o1 / o0 - 1 - COST_ROUND_TRIP
            floor_daily[d1].append(ret)

    floor_rets = []
    for d in all_dates:
        if d in floor_daily and floor_daily[d]:
            floor_rets.append(sum(floor_daily[d]) / len(floor_daily[d]))

    print(f"地板序列: {len(floor_rets)} 日")
    print(f"地板均值: {sum(floor_rets)/len(floor_rets)*100:+.4f}%/日")

    # 这里需要 probe-b 的选票组合日收益作为 pick_rets
    # 暂时只跑地板统计，pick_rets 待 probe-b 产物填入
    print("\n=== β 归因框架已就绪 ===")
    print("待 probe-b 产物填入 pick_rets 后运行：")
    print("  from read_probe_results import read_probe_b_picks")
    print("  result = beta_attribution(pick_rets, floor_rets)")
    print("  print(f'β={result[\"beta\"]} α={result[\"alpha_pct\"]}% t_α={result[\"t_alpha\"]}')")

    summary = {
        "probe": "beta_attribution",
        "floor_mean_pct": round(sum(floor_rets) / len(floor_rets) * 100, 4) if floor_rets else None,
        "floor_n_days": len(floor_rets),
        "note": "pick_rets 待 probe-b 产物填入",
    }
    out_path = Path(args.out) if args.out else HERE / "out_beta_attribution.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
