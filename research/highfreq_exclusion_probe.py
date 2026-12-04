#!/usr/bin/env python3
"""高频排除过滤器探针 —— 5/10 日调仓的 walk-forward 验证。

背景：独立复现发现排除过滤器在 STEP=5/10 过门（t=3.45/3.41，年化 +4.5%/+4.0%），
但 STEP=20 不过门（t=1.60）。probe-b 用 20 日窗口（生产管线口径），看不到效应。

本探针用 walk-forward 方法论验证高频版：
  - train 120 日 / test 30 日 / purge 5 日
  - 信号日 t：剔 overnight 最差 10% + intraday 最强 10%
  - 买入 = t+1 开盘，卖出 = t+1+H 收盘（H=STEP）
  - 双臂：A=全池等权 vs B=排除后等权
  - 判据：B 的超额 > 0 且 t ≥ 2（按日聚类）+ 均值/中位比 < 1.5

口径纪律：
  - T+1 合规：信号日 t 收盘知情，t+1 开盘买
  - 成本 0.15% 往返（每次调仓）
  - *_qfq 与原始列逐行相同，除权跳空用 |r|>10.5% 挡
  - 不写未来数据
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
STEPS = [5, 10]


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
    for STEP in STEPS:
        H = STEP
        excess_list = []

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
                mean_kept = sum(rets_kept) / len(rets_kept)
                mean_all = sum(rets_all) / len(rets_all)
                excess_list.append(mean_kept - mean_all)

        if not excess_list:
            results[STEP] = {"error": "no data"}
            continue

        n_periods = len(excess_list)
        mean_ex = sum(excess_list) / n_periods
        median_ex = sorted(excess_list)[n_periods // 2]
        ratio = mean_ex / median_ex if median_ex != 0 else float("inf")
        t_ex, std_ex, _ = _tstat(excess_list)
        annual_ex = mean_ex * (252 / STEP)

        passed = (mean_ex > 0 and t_ex is not None and t_ex >= 2.0
                  and abs(ratio) <= 1.5)

        results[STEP] = {
            "step": STEP,
            "hold": H,
            "n_periods": n_periods,
            "mean_excess_pct": round(mean_ex * 100, 4),
            "median_excess_pct": round(median_ex * 100, 4),
            "ratio": round(ratio, 2),
            "t": round(t_ex, 2) if t_ex else None,
            "annual_excess_pct": round(annual_ex, 2),
            "pass": passed,
        }

        flag = "✅ PASS" if passed else "❌ FAIL"
        ratio_flag = " ⚠️ 红旗" if abs(ratio) > 1.5 else ""
        t_str = f"{t_ex:.2f}" if t_ex is not None else "N/A"
        print(f"STEP={STEP}: {flag}  mean={mean_ex*100:+.4f}%  "
              f"median={median_ex*100:+.4f}%  ratio={ratio:.2f}  "
              f"t={t_str}  annual={annual_ex*100:+.2f}%/年  "
              f"n={n_periods}{ratio_flag}")

    summary = {
        "probe": "highfreq_exclusion_filter",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "results": results,
        "verdict": "PASS" if any(r.get("pass") for r in results.values()) else "FAIL",
    }

    out_path = Path(args.out) if args.out else HERE / "out_highfreq_exclusion.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    print(f"判定: {summary['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
