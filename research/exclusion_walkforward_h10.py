#!/usr/bin/env python3
"""排除过滤器 H=10 walk-forward 验证 —— STEP=5 调仓 + H=10 持有。

背景：exclusion_horizon_sensitivity.py 显示 H=10 是甜点（年化+5.92%，t=3.75）。
本脚本用 walk-forward 方法论（train 120 / test 30 / purge 5）验证 H=10 是否过门。

与 exclusion_walkforward.py 的区别：
- 那个用 H=STEP（STEP=5→H=5, STEP=10→H=10）
- 本脚本固定 STEP=5 + H=10（5 日调仓，10 日持有）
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
TRAIN_DAYS = 120
TEST_DAYS = 30
PURGE_DAYS = 5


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

    # 计算 overnight/intraday
    stock_rets: dict[tuple[str, str], tuple[float, float]] = {}
    for code, series in by_code.items():
        for i in range(1, len(series)):
            d0, o0, c0 = series[i - 1]
            d1, o1, c1 = series[i]
            idx0 = date_idx.get(d0)
            idx1 = date_idx.get(d1)
            if idx0 is None or idx1 is None:
                continue
            if idx1 != idx0 + 1:
                continue
            overnight = o1 / c0 - 1
            intraday = c1 / o1 - 1
            if abs(overnight) > MAX_JUMP or abs(intraday) > MAX_JUMP:
                continue
            stock_rets[(code, d1)] = (overnight, intraday)

    print(f"有效 overnight/intraday: {len(stock_rets)} 票日")

    # Walk-forward: train 120 / test 30 / purge 5
    excess_rebal = []  # 调仓期级超额
    period_details = []

    wf_start = TRAIN_DAYS + PURGE_DAYS
    while wf_start + TEST_DAYS < len(all_dates):
        test_start = wf_start + PURGE_DAYS
        test_end = min(wf_start + PURGE_DAYS + TEST_DAYS, len(all_dates) - H - 1)
        if test_end <= test_start:
            break

        # 在 test 窗口内按 STEP 间隔调仓
        rebal_excesses = []
        for i in range(test_start, test_end, STEP):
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
                mean_kept = sum(rets_kept) / len(rets_kept)
                mean_all = sum(rets_all) / len(rets_all)
                excess = mean_kept - mean_all
                rebal_excesses.append(excess)

        if rebal_excesses:
            excess_rebal.extend(rebal_excesses)
            period_details.append({
                "test_start": all_dates[test_start],
                "test_end": all_dates[test_end],
                "n_rebal": len(rebal_excesses),
                "mean_excess": sum(rebal_excesses) / len(rebal_excesses),
            })

        wf_start += TEST_DAYS

    # 统计
    n_periods = len(period_details)
    n_rebal = len(excess_rebal)
    if n_rebal < 2:
        print("样本不足")
        return 1

    mean_ex = sum(excess_rebal) / n_rebal
    median_ex = sorted(excess_rebal)[n_rebal // 2]
    ratio = abs(mean_ex / median_ex) if median_ex != 0 else float("inf")
    t_ex, std_ex, _ = _tstat(excess_rebal)
    annual_ex = mean_ex * (252 / H)  # 🔴 重叠持仓：H/STEP 批叠加，年化必须除 H

    passed = (mean_ex > 0 and t_ex is not None and t_ex >= 2.0 and ratio <= 1.5)

    print(f"\nWalk-forward (STEP={STEP}, H={H}):")
    print(f"  窗口数: {n_periods}")
    print(f"  调仓期数: {n_rebal}")
    print(f"  均值超额: {mean_ex*100:+.4f}%/期")
    print(f"  中位超额: {median_ex*100:+.4f}%/期")
    print(f"  均值/中位: {ratio:.2f} {'⚠️红旗' if ratio > 1.5 else '✅无红旗'}")
    print(f"  t值: {t_ex:.2f}" if t_ex else "  t值: N/A")
    print(f"  年化超额: {annual_ex*100:+.2f}%/年")
    print(f"  判定: {'✅ ALPHA' if passed else '❌ INSUFFICIENT'}")

    # 分年（按调仓期日期）
    yearly: dict[str, list[float]] = defaultdict(list)
    rebal_idx = 0
    for p in period_details:
        year = p["test_start"][:4]
        for _ in range(p["n_rebal"]):
            if rebal_idx < len(excess_rebal):
                yearly[year].append(excess_rebal[rebal_idx])
                rebal_idx += 1

    print("\n分年:")
    for year in sorted(yearly):
        vals = yearly[year]
        ym = sum(vals) / len(vals)
        yt, _, _ = _tstat(vals)
        t_str = f"{yt:.2f}" if yt else "N/A"
        print(f"  {year}: n={len(vals)}, mean={ym*100:+.4f}%, t={t_str}")

    summary = {
        "probe": "exclusion_walkforward_h10",
        "step": STEP,
        "horizon": H,
        "window": f"{args.start}~{args.end}",
        "n_periods": n_periods,
        "n_rebal": n_rebal,
        "mean_excess_pct": round(mean_ex * 100, 4),
        "median_excess_pct": round(median_ex * 100, 4),
        "ratio": round(ratio, 2),
        "t": round(t_ex, 2) if t_ex else None,
        "annual_excess_pct": round(annual_ex * 100, 2),
        "pass": passed,
        "yearly": {y: {"n": len(v), "mean_pct": round(sum(v)/len(v)*100, 4),
                       "t": round(_tstat(v)[0], 2) if _tstat(v)[0] else None}
                  for y, v in yearly.items()},
        "period_details": period_details,
    }

    out_path = Path(args.out) if args.out else HERE / "out_walkforward_h10.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
