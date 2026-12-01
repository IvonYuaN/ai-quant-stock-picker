#!/usr/bin/env python3
"""多日持有探针 —— N 天持有能否跨过 0.15% 成本门槛。

🔴 背景（paper_strategies.py 注册表注释里记的唯一残留方向）：
   日频短线的死因是成本：0.15%/笔 × 240 ≈ 36%/年，而日均税前只有 +0.030%。
   但如果持有 N 天再卖，成本只付一次，收益累积 N 天：
       N×0.030% − 0.15% > 0  ⇒  N > 5
   N≥10 时每笔 +0.15%，N≥20 时 +0.45% —— 理论上可行。

   问题是：**真实数据里 N 天累计收益是不是真的有 +0.030%/天的漂移？**
   还是说日均 +0.030% 是少数极端日撑起来的（均值/中位比 > 1.5 = 红旗）？

口径：
- 买入 = 收盘价 t，卖出 = 收盘价 t+N（T+1 合规：不买当日卖）
- 全市场等权截面（每只股票算一笔 N 日收益）
- N ∈ {1, 3, 5, 10, 15, 20, 30}
- 成本 = 0.15% 往返（一次性，与 N 无关）
- 判据：N 日均收益 > 0.15% 且 t ≥ 2（按日聚类）

🔴 均值/中位比是最快的验伪器：比值 > 1.5 = 收益靠少数极端日撑着，
   等权组合的真实体验接近中位数而不是均值。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COST_ROUND_TRIP = 0.0015  # 0.15%
HOLDS = [1, 3, 5, 10, 15, 20, 30]


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def _clustered_t(daily_means: list[float]) -> tuple[float | None, float, int]:
    """按交易日聚类的 t 值：同一天的 N 只股票只算 1 个观测。"""
    return _tstat(daily_means)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="", help="SQLite 行情库路径")
    ap.add_argument("--symbols-file", default="", help="股票池文件（每行一个 code）")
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
        codes = [l.strip() for l in Path(sym_file).read_text().splitlines() if l.strip()]
    else:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()
        conn.close()
        codes = [r[0] for r in rows]

    print(f"股票池: {len(codes)} 只, 窗口 {args.start} ~ {args.end}")

    # 加载日线数据（分批避免 SQL 参数过多）
    all_rows = []
    batch_size = 500
    for i in range(0, len(codes), batch_size):
        batch = codes[i:i + batch_size]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        batch_rows = conn.execute(
            f"SELECT ts_code, trade_date, close_qfq FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall()
        conn.close()
        all_rows.extend(batch_rows)
    rows = all_rows

    # 组织成 {code: [(date, close), ...]}
    by_code: dict[str, list[tuple[str, float]]] = {}
    for code, date, close in rows:
        if close and close > 0:
            by_code.setdefault(code, []).append((date, float(close)))

    print(f"加载 {sum(len(v) for v in by_code.values())} 行日线, {len(by_code)} 只有数据")

    # 交易日历
    all_dates = sorted({d for v in by_code.values() for d, _ in v})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日 ({all_dates[0]} ~ {all_dates[-1]})")

    results = {}
    for N in HOLDS:
        # N 日 forward return: close[t+N] / close[t] - 1
        daily_rets: dict[str, list[float]] = {}  # date -> [rets]
        all_rets = []
        skipped = 0
        for code, series in by_code.items():
            for i in range(len(series) - N):
                d0, c0 = series[i]
                d1, c1 = series[i + N]
                if c0 <= 0 or c1 <= 0:
                    continue
                ret = c1 / c0 - 1 - COST_ROUND_TRIP
                all_rets.append(ret)
                daily_rets.setdefault(d0, []).append(ret)
                skipped += 0  # not used

        if not all_rets:
            results[N] = {"n": 0, "mean": None, "t": None, "pass": False}
            continue

        daily_means = [sum(v) / len(v) for v in daily_rets.values()]
        t_clustered, std_clustered, n_days = _clustered_t(daily_means)
        mean_all = sum(all_rets) / len(all_rets)
        median_all = sorted(all_rets)[len(all_rets) // 2]
        mean_median_ratio = mean_all / median_all if median_all != 0 else float("inf")

        # 🔴 红旗检测：|ratio| > 1.5 = 收益靠少数极端日撑着。
        # 负比值 = 均值与中位反号 = 一半以上票亏钱，正均值全靠少数赢家。
        red_flag = abs(mean_median_ratio) > 1.5 if mean_median_ratio != float("inf") else True
        # pass 须同时：无红旗 + 均值 > 成本 + t ≥ 2
        passed = (not red_flag and mean_all > COST_ROUND_TRIP
                  and t_clustered is not None and t_clustered >= 2.0)

        results[N] = {
            "n": len(all_rets),
            "days": n_days,
            "mean_pct": round(mean_all * 100, 4),
            "median_pct": round(median_all * 100, 4),
            "mean_median_ratio": round(mean_median_ratio, 2),
            "red_flag": red_flag,
            "t_clustered": round(t_clustered, 2) if t_clustered else None,
            "std_clustered_pct": round(std_clustered * 100, 4),
            "cost_pct": round(COST_ROUND_TRIP * 100, 2),
            "pass": passed,
        }

        flag = "✅ PASS" if passed else "❌ FAIL"
        ratio_flag = " ⚠️ 红旗|ratio|>{:.1f}".format(abs(mean_median_ratio)) if red_flag else ""
        print(f"N={N:2d}: {flag}  mean={mean_all*100:+.4f}%  median={median_all*100:+.4f}%  "
              f"ratio={mean_median_ratio:.2f}  t={t_clustered:.2f}  n={len(all_rets)}{ratio_flag}")

    # 输出
    summary = {
        "probe": "multiday_hold",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "results": results,
        "verdict": "PASS" if any(r["pass"] for r in results.values()) else "FAIL",
        "red_flag_any": any(r.get("red_flag") for r in results.values()),
    }

    out_path = Path(args.out) if args.out else HERE / "out_multiday_hold.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    print(f"判定: {summary['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
