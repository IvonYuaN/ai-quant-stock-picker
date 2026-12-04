#!/usr/bin/env python3
"""排除过滤器分量测试 —— overnight-only vs intraday-only vs both。

背景：排除过滤器 = 剔 overnight 最差 10% + intraday 最强 10%。
本探针拆开验证：哪个分量在干活？

- A: 只剔 overnight 最差 10%（不剔 intraday）
- B: 只剔 intraday 最强 10%（不剔 overnight）
- C: 两个都剔（原始排除过滤器）
- D: 全池等权（不过滤，对照）

如果 A 和 B 都显著，C 只是 A+B 的叠加 ⇒ 两个独立信号。
如果只有 C 显著而 A/B 不显著 ⇒ 需要两个条件同时满足才有效。
如果 A 显著 B 不显著 ⇒ overnight 是主力，intraday 是噪音。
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
PCT = 0.10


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

    results = {}
    for STEP in STEPS:
        H = STEP
        for label, filter_fn in [
            ("A_overnight_only", lambda sorted_on, sorted_in, n: set(c for c, _ in sorted_on[:n // 10])),
            ("B_intraday_only", lambda sorted_on, sorted_in, n: set(c for c, _ in sorted_in[-n // 10:])),
            ("C_both", lambda sorted_on, sorted_in, n: set(c for c, _ in sorted_on[:n // 10]) | set(c for c, _ in sorted_in[-n // 10:])),
        ]:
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
                exclude = filter_fn(sorted_by_on, sorted_by_in, n)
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
                results[(STEP, label)] = {"error": "no data"}
                continue

            n_periods = len(excess_list)
            mean_ex = sum(excess_list) / n_periods
            median_ex = sorted(excess_list)[n_periods // 2]
            ratio = mean_ex / median_ex if median_ex != 0 else float("inf")
            t_ex, std_ex, _ = _tstat(excess_list)
            annual_ex = mean_ex * (252 / STEP)
            passed = (mean_ex > 0 and t_ex is not None and t_ex >= 2.0
                      and abs(ratio) <= 1.5)

            results[(STEP, label)] = {
                "step": STEP,
                "label": label,
                "n_periods": n_periods,
                "mean_excess_pct": round(mean_ex * 100, 4),
                "median_excess_pct": round(median_ex * 100, 4),
                "ratio": round(ratio, 2),
                "t": round(t_ex, 2) if t_ex else None,
                "annual_excess_pct": round(annual_ex * 100, 2),
                "pass": passed,
            }

            flag = "✅ PASS" if passed else "❌ FAIL"
            t_str = f"{t_ex:.2f}" if t_ex is not None else "N/A"
            print(f"STEP={STEP} {label}: {flag}  "
                  f"mean={mean_ex*100:+.4f}%  t={t_str}  "
                  f"annual={annual_ex*100:+.2f}%  n={n_periods}")

    # 汇总
    print(f"\n{'STEP':>6} {'label':<22} {'mean':>10} {'t':>6} {'annual':>10} {'pass':>6}")
    for STEP in STEPS:
        for label in ["A_overnight_only", "B_intraday_only", "C_both"]:
            r = results.get((STEP, label), {})
            if "error" in r:
                continue
            print(f"{STEP:>6} {label:<22} {r['mean_excess_pct']:>+9.4f}% "
                  f"{r['t']:>6.2f} {r['annual_excess_pct']:>+9.2f}% "
                  f"{'✅' if r['pass'] else '❌':>6}")

    summary = {
        "probe": "exclusion_component_test",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "results": {f"s{s}_{label}": r for (s, label), r in results.items()},
        "verdict": "PASS" if any(
            r.get("pass") for r in results.values() if isinstance(r, dict)
        ) else "FAIL",
    }

    out_path = Path(args.out) if args.out else HERE / "out_exclusion_component.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
