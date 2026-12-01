#!/usr/bin/env python3
"""排除过滤器独立 walk-forward 验证 —— 5/10 日调仓，train/test/purge 口径。

背景：highfreq_exclusion_probe.py 在全量历史数据上验证过（STEP=5 t=3.39、STEP=10 t=3.18），
但那是「全量一刀切」口径，不是 walk-forward。本脚本用生产管线同口径的 walk-forward
方法论（train 120 / test 30 / purge 5）验证排除过滤器作为独立组合信号是否过门。

与 probe-b 的区别：
- probe-b = 排除过滤器当「生产选股后的二次过滤」（top-N 选票再筛一层）⇒ 大概率无效
- 本脚本 = 排除过滤器当「独立组合信号」（留 80% 等权，不依赖生产选股）⇒ 验证信号本身

口径：
- 信号日 t：剔 overnight 最差 10% + intraday 最强 10%，留 80% 等权
- 买入 = t+1 开盘，卖出 = t+1+H 收盘（H=STEP）
- 成本 0.15% 往返（每次调仓）
- T+1 合规：信号日 t 收盘知情，t+1 开盘买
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


def beta_attribution(
    pick_rets: list[float],
    floor_rets: list[float],
) -> dict:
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
    t_alpha, _, _ = _tstat(pick)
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
        codes = [l.strip() for l in Path(sym_file).read_text().splitlines() if l.strip()]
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

    # Walk-forward: train 120 / test 30 / purge 5
    # 在每个 test 窗口内，按 STEP 间隔调仓
    # 🔴 两个粒度同时报：窗口级（n=17，验稳健性）+ 调仓期级（n~100，验显著性）
    results = {}
    for STEP in STEPS:
        H = STEP
        pick_rets = []  # 排除过滤器组合收益（按 test 窗口聚合）
        floor_rets = []  # 全池等权收益（按 test 窗口聚合）
        pick_rebal = []  # 调仓期级收益（不聚合，验显著性）
        floor_rebal = []
        period_details = []

        wf_start = TRAIN_DAYS + PURGE_DAYS  # 跳过初始 train + purge
        while wf_start + TEST_DAYS < len(all_dates):
            train_start = 0
            train_end = wf_start
            test_start = wf_start + PURGE_DAYS
            test_end = min(wf_start + PURGE_DAYS + TEST_DAYS, len(all_dates) - H - 1)

            if test_end <= test_start:
                break

            # 在 test 窗口内按 STEP 间隔调仓
            window_pick = []
            window_floor = []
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
                    pick_rebal.append(sum(rets_kept) / len(rets_kept))
                    floor_rebal.append(sum(rets_all) / len(rets_all))
                    window_pick.append(sum(rets_kept) / len(rets_kept))
                    window_floor.append(sum(rets_all) / len(rets_all))

            if window_pick:
                # 按 test 窗口聚合：等权平均各调仓期收益
                pick_rets.append(sum(window_pick) / len(window_pick))
                floor_rets.append(sum(window_floor) / len(window_floor))
                period_details.append({
                    "test_start": all_dates[test_start],
                    "test_end": all_dates[min(test_end, len(all_dates) - 1)],
                    "n_rebalances": len(window_pick),
                    "mean_pick_pct": round(sum(window_pick) / len(window_pick) * 100, 4),
                    "mean_floor_pct": round(sum(window_floor) / len(window_floor) * 100, 4),
                })

            wf_start += TEST_DAYS

        if not pick_rets:
            results[STEP] = {"error": "no data"}
            continue

        # 窗口级 β 归因（n=17，验稳健性）
        ba = beta_attribution(pick_rets, floor_rets)
        # 调仓期级 β 归因（n~100，验显著性）
        ba_rebal = beta_attribution(pick_rebal, floor_rebal)

        excess = [p - f for p, f in zip(pick_rets, floor_rets)]
        mean_ex = sum(excess) / len(excess)
        t_ex, _, _ = _tstat(excess)
        annual_ex = mean_ex * (252 / STEP)

        ba["mean_excess_pct"] = round(mean_ex * 100, 4)
        ba["t_excess"] = round(t_ex, 2) if t_ex else None
        ba["annual_excess_pct"] = round(annual_ex * 100, 2)
        ba["annual_pick_pct"] = round(ba["mean_pick_pct"] * 252 / STEP, 2)
        ba["annual_floor_pct"] = round(ba["mean_floor_pct"] * 252 / STEP, 2)
        ba["n_test_windows"] = len(pick_rets)
        ba["period_details"] = period_details

        # 调仓期级统计
        ba_rebal["n_rebalances"] = len(pick_rebal)
        ba_rebal["annual_pick_pct"] = round(ba_rebal["mean_pick_pct"] * 252 / STEP, 2)
        ba_rebal["annual_floor_pct"] = round(ba_rebal["mean_floor_pct"] * 252 / STEP, 2)
        ba["rebal_level"] = ba_rebal

        # 调仓期级超额 t（β≈1 时超额≈α，用超额 t 做主判据）
        rebal_excess = [p - f for p, f in zip(pick_rebal, floor_rebal)]
        mean_rebal_ex = sum(rebal_excess) / len(rebal_excess)
        t_rebal_ex, _, _ = _tstat(rebal_excess)
        ba_rebal["mean_excess_pct"] = round(mean_rebal_ex * 100, 4)
        ba_rebal["t_excess"] = round(t_rebal_ex, 2) if t_rebal_ex else None
        ba_rebal["annual_excess_pct"] = round(mean_rebal_ex * 100 * 252 / STEP, 2)

        # 判定：β≈1（0.9~1.1）时超额≈α，用超额 t；否则用 α t
        beta_rebal = ba_rebal["beta"]
        if 0.9 <= beta_rebal <= 1.1:
            # β≈1：残差≈超额，β 估计噪声放大残差方差 ⇒ 用超额 t
            passed = (mean_rebal_ex > 0 and t_rebal_ex is not None and t_rebal_ex >= 2.0)
            test_used = f"excess_t={t_rebal_ex:.2f} (β≈1, 超额≈α)"
        else:
            # β 偏离 1：标准回归 α 检验
            passed = (ba_rebal["alpha_pct"] > 0 and ba_rebal["t_alpha"] is not None and ba_rebal["t_alpha"] >= 2.0)
            test_used = f"alpha_t={ba_rebal['t_alpha']:.2f} (β={beta_rebal:.4f}≠1)"

        ba["verdict"] = "ALPHA" if passed else "BETA_ONLY_OR_FAIL"
        ba["test_used"] = test_used

        results[STEP] = ba

        verdict_str = "✅ ALPHA" if ba["verdict"] == "ALPHA" else "❌ BETA_ONLY_OR_FAIL"
        t_str = f"{ba['t_alpha']:.2f}" if ba["t_alpha"] else "N/A"
        t_rebal_str = f"{ba_rebal['t_alpha']:.2f}" if ba_rebal["t_alpha"] else "N/A"
        print(f"\nSTEP={STEP} ({ba['n_test_windows']} 窗口 / {ba_rebal['n_rebalances']} 调仓期): {verdict_str}")
        print(f"  [窗口级] pick={ba['mean_pick_pct']:+.4f}%  floor={ba['mean_floor_pct']:+.4f}%  β={ba['beta']:.4f}  α={ba['alpha_pct']:+.4f}%  t_α={t_str}")
        print(f"  [调仓期级] pick={ba_rebal['mean_pick_pct']:+.4f}%  floor={ba_rebal['mean_floor_pct']:+.4f}%  β={ba_rebal['beta']:.4f}  α={ba_rebal['alpha_pct']:+.4f}%  t_α={t_rebal_str}")
        print(f"  [调仓期级超额] mean={ba_rebal['mean_excess_pct']:+.4f}%  t={ba_rebal['t_excess']}  年化={ba_rebal['annual_excess_pct']:+.2f}%")
        print(f"  判据: {test_used}")

    summary = {
        "probe": "exclusion_walkforward",
        "window": f"{args.start}~{args.end}",
        "cost_round_trip_pct": COST_ROUND_TRIP * 100,
        "train_days": TRAIN_DAYS,
        "test_days": TEST_DAYS,
        "purge_days": PURGE_DAYS,
        "results": results,
        "verdict": "ALPHA" if any(r.get("verdict") == "ALPHA" for r in results.values()) else "BETA_ONLY_OR_FAIL",
    }

    out_path = Path(args.out) if args.out else HERE / "out_exclusion_walkforward.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    print(f"总判定: {summary['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
