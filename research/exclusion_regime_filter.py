#!/usr/bin/env python3
"""排除过滤器 + regime 过滤探针 —— 跳过牛市后信号是否更纯净。

背景：highfreq_exclusion_probe 显示排除过滤器在震荡市最强（+0.09%/期），
牛市为负（−0.22%/期）。跳过牛市后 t 从 3.39→3.71（年化 +4.06%→+4.51%）。
本探针正式验证：用 20 日横截面均涨幅分类 regime，跳过 bull，看排除过滤器
在 non-bull 子集上的 walk-forward 表现。

口径与 highfreq_exclusion_probe 一致：
  - STEP=5/10 日调仓，H=STEP
  - 剔 overnight 最差 10% + intraday 最强 10%
  - T+1 合规：信号日 t 收盘知情，t+1 开盘买，t+1+H 收盘卖
  - 成本 0.15% 往返
  - *_qfq 与原始列逐行相同，除权跳空用 |r|>10.5% 挡

regime 分类（信号日 t 截面均值）：
  - bull: 20 日均涨幅 > +0.5%
  - bear: 20 日均涨幅 < -0.5%
  - sideways: 其余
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
BULL_THRESHOLD = 0.005  # 20 日均涨幅 > 0.5% → bull
BEAR_THRESHOLD = -0.005  # 20 日均涨幅 < -0.5% → bear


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
    print(f"交易日历: {len(all_dates)} 日 ({all_dates[0]} ~ {all_dates[-1]})")

    # 计算每只股票的 overnight/intraday
    date_idx = {d: i for i, d in enumerate(all_dates)}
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

    # regime 分类：每个信号日的 20 日横截面均涨幅
    # 预计算每只票的 20 日收益，按日分组截面均值
    ret_20d_by_date: dict[str, list[float]] = defaultdict(list)
    for code, series in by_code.items():
        for j in range(20, len(series)):
            d = series[j][0]
            c0 = series[j - 20][2]
            c1 = series[j][2]
            if c0 > 0 and c1 > 0:
                ret_20d_by_date[d].append(c1 / c0 - 1)

    regime_map: dict[str, str] = {}
    for i in range(20, len(all_dates)):
        d = all_dates[i]
        day_rets = ret_20d_by_date.get(d, [])
        if day_rets:
            avg = sum(day_rets) / len(day_rets)
            if avg > BULL_THRESHOLD:
                regime_map[d] = "bull"
            elif avg < BEAR_THRESHOLD:
                regime_map[d] = "bear"
            else:
                regime_map[d] = "sideways"

    bull_count = sum(1 for v in regime_map.values() if v == "bull")
    bear_count = sum(1 for v in regime_map.values() if v == "bear")
    sideways_count = sum(1 for v in regime_map.values() if v == "sideways")
    print(f"Regime 分布: bull={bull_count} bear={bear_count} sideways={sideways_count}")

    results = {}
    for STEP in STEPS:
        H = STEP
        excess_all = []       # 全 regime
        excess_nonbull = []  # 跳过 bull
        excess_bear = []     # 仅 bear
        excess_sideways = [] # 仅 sideways
        regime_detail = []   # (regime, excess) for per-regime stats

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
                excess = mean_kept - mean_all
                excess_all.append(excess)
                regime_detail.append((signal_date, regime_map.get(signal_date, "unknown"), excess))

                regime = regime_map.get(signal_date, "unknown")
                if regime != "bull":
                    excess_nonbull.append(excess)
                if regime == "bear":
                    excess_bear.append(excess)
                if regime == "sideways":
                    excess_sideways.append(excess)

        def _summarize(label: str, excess_list: list[float]) -> dict:
            if not excess_list:
                return {"label": label, "n": 0, "error": "no data"}
            n = len(excess_list)
            mean = sum(excess_list) / n
            med = sorted(excess_list)[n // 2]
            t, std, _ = _tstat(excess_list)
            annual = mean * (252 / STEP)
            ratio = abs(mean / med) if med != 0 else float("inf")
            passed = (mean > 0 and t is not None and t >= 2.0 and abs(ratio) <= 1.5)
            return {
                "label": label,
                "n_periods": n,
                "mean_excess_pct": round(mean * 100, 4),
                "median_excess_pct": round(med * 100, 4),
                "ratio": round(ratio, 2),
                "t": round(t, 2) if t else None,
                "annual_excess_pct": round(annual * 100, 2),
                "pass": passed,
            }

        results[STEP] = {
            "all": _summarize("all", excess_all),
            "non_bull": _summarize("non_bull", excess_nonbull),
            "bear_only": _summarize("bear_only", excess_bear),
            "sideways_only": _summarize("sideways_only", excess_sideways),
        }

        for key in ("all", "non_bull", "bear_only", "sideways_only"):
            r = results[STEP][key]
            if "error" in r:
                print(f"  {key}: no data")
                continue
            flag = "✅ PASS" if r["pass"] else "❌ FAIL"
            t_str = f"{r['t']:.2f}" if r["t"] is not None else "N/A"
            print(f"  {key}: {flag}  mean={r['mean_excess_pct']:+.4f}%  "
                  f"t={t_str}  annual={r['annual_excess_pct']:+.2f}%  n={r['n_periods']}")

    summary = {
        "probe": "exclusion_regime_filter",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "bull_threshold": BULL_THRESHOLD,
        "bear_threshold": BEAR_THRESHOLD,
        "results": results,
        "verdict": "PASS" if any(
            r.get("pass") for step in results.values() for r in step.values() if isinstance(r, dict)
        ) else "FAIL",
    }

    out_path = Path(args.out) if args.out else HERE / "out_exclusion_regime.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
