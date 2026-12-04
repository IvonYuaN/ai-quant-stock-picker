#!/usr/bin/env python3
"""排除过滤器的 β 归因 —— r_pick = α + β × r_floor。

#609 教训：转债 +0.1391%/t5.24 拆开是 β2.32、α 仅 +0.0268(t1.34) ⇒ 杠杆可以免费加，
β 不是能力。不做归因就会把 β 当成 alpha 报上去。

口径：
- r_pick = 排除过滤器组合日收益（剔 overnight 最差 10% + intraday 最强 10%，留 80% 等权）
- r_floor = 全池等权日收益（同窗口、同成本）
- β = Cov(r_pick, r_floor) / Var(r_floor)
- α = mean(r_pick) − β × mean(r_floor)
- t_α = α / (std_α / sqrt(n))，按调仓期聚类
- 判据：α > 0 且 t_α ≥ 2 才算真 alpha；β 大只是杠杆

T+1 合规：信号日 t 收盘知情，t+1 开盘买，t+1+H 收盘卖。
成本 0.15% 往返（每次调仓）。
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
# (调仓间隔 STEP, 持有期 H) 组合。
# 旧版 H 恒等于 STEP；2026-12-03 发现 H=10 是甜点（年化+7.03% walk-forward t=4.13），
# 持有期已被解耦，必须单列 (5, 10) 才能做 β 归因 —— 否则「H=10 更强」永远只是
# 未经 β 检验的原始收益差，杠杆（β）会被当成能力（α）报上去（#609 的老坑）。
PAIRS = [(5, 5), (5, 10), (10, 10)]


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

    # 🔴 t_α 必须按**残差序列**算：residual_i = pick_i − β × floor_i
    # 旧版用 _tstat(pick) 算的是 pick 自身的 t（pick 均值是否≠0），不是 α 的 t。
    # β≈1 时残差≈超额，t_α 应≈t_excess；β≠1 时两者差异大。
    residuals = [p - beta * f for p, f in zip(pick, floor)]
    t_alpha, std_alpha, n_days = _tstat(residuals)

    return {
        "n_periods": n,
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

    by_code: dict[str, list] = defaultdict(list)
    for code, date, o, c in all_rows:
        if o and c and o > 0 and c > 0:
            by_code[code].append((date, float(o), float(c)))

    all_dates = sorted({d for v in by_code.values() for d, _, _ in v})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日 ({all_dates[0]} ~ {all_dates[-1]})")

    # 计算每只股票的 overnight/intraday
    stock_rets: dict[tuple[str, str], tuple[float, float]] = {}
    for code, series in by_code.items():
        for i in range(1, len(series)):
            d0, o0, c0 = series[i - 1]
            d1, o1, c1 = series[i]
            if d0 not in date_idx or d1 not in date_idx:
                continue
            if date_idx[d1] != date_idx[d0] + 1:
                continue
            overnight = o1 / c0 - 1
            intraday = c1 / o1 - 1
            if abs(overnight) > MAX_JUMP or abs(intraday) > MAX_JUMP:
                continue
            stock_rets[(code, d1)] = (overnight, intraday)

    print(f"有效 overnight/intraday: {len(stock_rets)} 票日")

    results = {}
    for STEP, H in PAIRS:
        pick_rets = []  # 排除过滤器组合收益
        floor_rets = []  # 全池等权收益

        for i in range(0, len(all_dates) - H - 1, STEP):
            signal_date = all_dates[i]
            day_stocks = {code: rets for (code, d), rets in stock_rets.items()
                         if d == signal_date}
            if len(day_stocks) < 100:
                continue

            sorted_by_on = sorted(day_stocks.items(), key=lambda x: x[1][0])
            sorted_by_in = sorted(day_stocks.items(), key=lambda x: x[1][1])
            n = len(day_stocks)
            exclude_on = set(code for code, _ in sorted_by_on[:n // 10])
            exclude_in = set(code for code, _ in sorted_by_in[-n // 10:])
            exclude = exclude_on | exclude_in
            kept = set(day_stocks.keys()) - exclude

            rets_kept = []
            rets_all = []
            for code in kept:
                series = by_code[code]
                for j in range(len(series)):
                    if series[j][0] == signal_date:
                        if j + H < len(series):
                            c0 = series[j][2]
                            c1 = series[j + H][2]
                            if c0 > 0 and c1 > 0:
                                rets_kept.append(c1 / c0 - 1 - COST_ROUND_TRIP)
                        break
            for code in day_stocks:
                series = by_code[code]
                for j in range(len(series)):
                    if series[j][0] == signal_date:
                        if j + H < len(series):
                            c0 = series[j][2]
                            c1 = series[j + H][2]
                            if c0 > 0 and c1 > 0:
                                rets_all.append(c1 / c0 - 1 - COST_ROUND_TRIP)
                        break

            if rets_kept and rets_all:
                pick_rets.append(sum(rets_kept) / len(rets_kept))
                floor_rets.append(sum(rets_all) / len(rets_all))

        if not pick_rets:
            results[f"{STEP}_{H}"] = {"error": "no data"}
            continue

        ba = beta_attribution(pick_rets, floor_rets)

        # 额外统计
        excess = [p - f for p, f in zip(pick_rets, floor_rets)]
        mean_ex = sum(excess) / len(excess)
        t_ex, _, _ = _tstat(excess)
        annual_ex = mean_ex * (252 / STEP)

        ba["step"] = STEP
        ba["horizon"] = H
        ba["mean_excess_pct"] = round(mean_ex * 100, 4)
        ba["t_excess"] = round(t_ex, 2) if t_ex else None
        ba["annual_excess_pct"] = round(annual_ex * 100, 2)  # mean_ex 是小数，乘 100 转百分比
        ba["annual_pick_pct"] = round(ba["mean_pick_pct"] * 252 / STEP, 2)
        ba["annual_floor_pct"] = round(ba["mean_floor_pct"] * 252 / STEP, 2)

        results[f"{STEP}_{H}"] = ba

        verdict_str = "✅ ALPHA" if ba["verdict"] == "ALPHA" else "❌ BETA_ONLY_OR_FAIL"
        t_str = f"{ba['t_alpha']:.2f}" if ba["t_alpha"] else "N/A"
        print(f"\nSTEP={STEP} H={H}: {verdict_str}")
        print(f"  pick 均值={ba['mean_pick_pct']:+.4f}%/期  年化={ba['annual_pick_pct']:+.2f}%")
        print(f"  floor 均值={ba['mean_floor_pct']:+.4f}%/期  年化={ba['annual_floor_pct']:+.2f}%")
        print(f"  β={ba['beta']:.4f}  α={ba['alpha_pct']:+.4f}%  t_α={t_str}")
        print(f"  超额={ba['mean_excess_pct']:+.4f}%/期  t={ba['t_excess']}  年化={ba['annual_excess_pct']:+.2f}%")

    summary = {
        "probe": "beta_attribution_exclusion",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "results": results,
        "verdict": "ALPHA" if any(r.get("verdict") == "ALPHA" for r in results.values()) else "BETA_ONLY_OR_FAIL",
    }

    out_path = Path(args.out) if args.out else HERE / "out_beta_attribution_exclusion.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    print(f"总判定: {summary['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
