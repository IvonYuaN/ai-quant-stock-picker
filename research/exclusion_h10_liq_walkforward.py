#!/usr/bin/env python3
"""H=10 高流动性档 walk-forward —— 「只做高流动性票」是否稳健。

# 🔴🔴🔴 2026-12-04 警告：本脚本的读数与最简验算冲突，不可采信

同一批数据（同池 top-500、同 H=20、同信号日），本脚本报超额 t=4.69~4.93，
而最简实现的直接验算（kept − floor，逐期配对）只有 t=0.10~0.23，且在
2024-03 之后、非暴跌期、暴跌期**每一个分区里 t 都小于 1**。

三条独立证据都指向「没有超额」：
  1. 最简验算：全样本 +0.0180%/期 t=+0.23；2024-03 后 +0.0083% t=+0.10
  2. 四种剔除组合在 top-500 池内 t 全 < 0.7
  3. 逐日重估的绝对收益：策略 +4.11%/年 vs 同池不剔 floor +4.22%/年

本脚本与这三条冲突的原因**尚未定位**（已排除 open_qfq 数据列问题：
改用原始 open 后仍报 t=4.69）。在查清之前，**不要引用本脚本的 t 值**。

原 docstring 如下。


背景：exclusion_h10_liquidity.py 分层显示单调性
  低流动性 t=−1.42 / 中 0.72 / 高 **6.17**
alpha 完全在高流动性档。但分层是**同一批数据上的切片**，可能是抽样偶然。

本脚本把「只做高流动性档」当作固定规则，用 walk-forward（train120/test30/purge5）
检验它是否在样本外稳健。**分层规则不使用未来数据**：每个信号日按当日的
成交额排名取三分之一，排名只看当日截面。

口径：STEP=5, H=10, close-to-close, 往返成本 0.15%。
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
    global H
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--tier", default="high", choices=["all", "low", "mid", "high"])
    ap.add_argument("--high-pct", type=float, default=33.3,
                    help="high 档取成交额前百分之几（默认 33.3 = 三分位）。"
                         "扫 20/33/40 可判断分层阈值是否被过拟合到精确 1/3")
    ap.add_argument("--horizon", type=int, default=10,
                    help="持有期覆盖（默认 10）。矩阵显示 H=20 的净收益远高于 H=10，需 WF 复核")
    ap.add_argument("--top-n", type=int, default=0,
                    help="截断到成交额前 N 只（0=不截断）。用于回答「能少下多少笔单」："
                         "1777 只等权不可执行，需确认截断到几百只后 alpha 是否还在")
    ap.add_argument("--deprecated", action="store_true",
                    help="确认已知本脚本读数与最简验算冲突（见模块 docstring），仍需运行")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    H = args.horizon
    if not args.deprecated:
        print("[WARN] 本脚本读数与最简验算冲突（t=4.69 vs 0.10），"
              "结论不可采信。见模块 docstring。加 --deprecated 可强制运行。",
              file=sys.stderr)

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

    print(f"股票池: {len(codes)} 只, tier={args.tier}")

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
        if o and c and o > 0 and c > 0:
            by_code[code][date] = (float(o), float(c), float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    # 预计算每个信号日的 feats: code -> (on, idr, turnover, fwd)
    day_feats: dict[str, dict[str, tuple[float, float, float, float]]] = {}
    for sd in all_dates:
        j = date_idx[sd]
        if j + H >= len(all_dates) or j == 0:
            continue
        td = all_dates[j + H]
        prev_d = all_dates[j - 1]
        feats: dict[str, tuple[float, float, float, float]] = {}
        for code, m in by_code.items():
            cur = m.get(sd)
            if not cur:
                continue
            o, c, turn = cur
            prev = m.get(prev_d)
            if not prev:
                continue
            pc = prev[1]
            if pc <= 0:
                continue
            on = o / pc - 1
            idr = c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            end = m.get(td)
            if not end or end[1] <= 0:
                continue
            feats[code] = (on, idr, turn, end[1] / c - 1)
        if len(feats) >= 300:
            day_feats[sd] = feats

    print(f"可用信号日: {len(day_feats)}")

    def eval_signal(sd: str) -> float | None:
        feats = day_feats.get(sd)
        if not feats:
            return None
        codes_list = list(feats)
        n = len(codes_list)
        if args.tier == "all":
            pool = codes_list
        else:
            ranked = sorted(codes_list, key=lambda x: feats[x][2])
            if args.tier == "high":
                keep = max(1, int(round(n * args.high_pct / 100.0)))
                pool = ranked[n - keep:]
            else:
                third = n // 3
                pool = ranked[:third] if args.tier == "low" else ranked[third: 2 * third]
        if args.top_n and len(pool) > args.top_n:
            # 按成交额降序保留前 N（只是截断流动性最好的，不引入选优偏差）
            pool = sorted(pool, key=lambda x: feats[x][2], reverse=True)[: args.top_n]
        if len(pool) < 20:
            return None
        m = len(pool)
        k = max(1, m // 10)
        s_on = sorted(pool, key=lambda x: feats[x][0])
        s_in = sorted(pool, key=lambda x: feats[x][1])
        exclude = set(s_on[:k]) | set(s_in[-k:])
        kept = [c for c in pool if c not in exclude]
        if not kept:
            return None
        all_mean = sum(feats[c][3] for c in pool) / m - COST_ROUND_TRIP
        kept_mean = sum(feats[c][3] for c in kept) / len(kept) - COST_ROUND_TRIP
        # 返回三元组：超额 与 两侧原始收益（β 归因需要 pick/floor 配对，只用超额做不了）
        return kept_mean - all_mean, kept_mean, all_mean

    # Walk-forward
    excess_rebal = []
    pick_rebal = []   # kept 绝对收益（扣成本）
    floor_rebal = []  # 全池等权（扣成本）
    period_details = []
    wf_start = TRAIN_DAYS + PURGE_DAYS
    while wf_start + TEST_DAYS < len(all_dates):
        test_start = wf_start + PURGE_DAYS
        test_end = min(wf_start + PURGE_DAYS + TEST_DAYS, len(all_dates) - H - 1)
        if test_end <= test_start:
            break
        rebal = []
        for i in range(test_start, test_end, STEP):
            got = eval_signal(all_dates[i])
            if got is not None:
                ex, kp, fm = got
                rebal.append(ex)
                excess_rebal.append(ex)
                pick_rebal.append(kp)
                floor_rebal.append(fm)
            # 注意：超额与两侧收益必须同批追加，否则 β 回归配对会错位
        if rebal:
            period_details.append({
                "test_start": all_dates[test_start],
                "test_end": all_dates[test_end],
                "n_rebal": len(rebal),
                "mean_excess": sum(rebal) / len(rebal),
            })
        wf_start += TEST_DAYS

    n_rebal = len(excess_rebal)
    if n_rebal < 2:
        print("样本不足")
        return 1

    mean_ex = sum(excess_rebal) / n_rebal
    median_ex = sorted(excess_rebal)[n_rebal // 2]
    ratio = abs(mean_ex / median_ex) if median_ex != 0 else float("inf")
    t_ex, std_ex, _ = _tstat(excess_rebal)
    annual_ex = mean_ex * (252 / H)  # 🔴 重叠持仓：年化必须除 H 而非 STEP
    passed = (mean_ex > 0 and t_ex is not None and t_ex >= 2.0 and ratio <= 1.5)

    print(f"\nWalk-forward tier={args.tier} (STEP={STEP}, H={H}):")
    print(f"  窗口数: {len(period_details)}   调仓期: {n_rebal}")
    print(f"  均值超额: {mean_ex*100:+.4f}%/期")
    print(f"  中位超额: {median_ex*100:+.4f}%/期")
    print(f"  均值/中位: {ratio:.2f} {'⚠️红旗' if ratio > 1.5 else '✅无红旗'}")
    print(f"  t 值: {t_ex:.2f}" if t_ex else "  t 值: N/A")
    print(f"  年化超额: {annual_ex*100:+.2f}%/年")
    print(f"  判定: {'✅ ALPHA' if passed else '❌ INSUFFICIENT'}")

    # 分年
    yearly: dict[str, list[float]] = defaultdict(list)
    idx = 0
    for p in period_details:
        y = p["test_start"][:4]
        for _ in range(p["n_rebal"]):
            if idx < len(excess_rebal):
                yearly[y].append(excess_rebal[idx])
                idx += 1
    print("\n分年:")
    for y in sorted(yearly):
        v = yearly[y]
        ym = sum(v) / len(v)
        yt, _, _ = _tstat(v)
        print(f"  {y}: n={len(v)}, mean={ym*100:+.4f}%, t={yt:.2f}" if yt else
              f"  {y}: n={len(v)}, mean={ym*100:+.4f}%, t=N/A")

    # β 归因（r_pick = α + β × r_floor）
    # 🔴 不做这步就把 β 当能力报上去 —— 高流动性档更接近「大盘票」，
    # β 天然更靠近 1，看着收益高很容易是杠杆而不是 alpha（#609 的老坑）。
    ba: dict = {}
    if len(pick_rebal) >= 10:
        n2 = len(pick_rebal)
        mp = sum(pick_rebal) / n2
        mf = sum(floor_rebal) / n2
        cov = sum((a - mp) * (b - mf) for a, b in zip(pick_rebal, floor_rebal)) / (n2 - 1)
        vf = sum((b - mf) ** 2 for b in floor_rebal) / (n2 - 1)
        beta = cov / vf if vf > 1e-12 else 0.0
        alpha = mp - beta * mf
        resid = [a - beta * b for a, b in zip(pick_rebal, floor_rebal)]
        t_alpha, _, _ = _tstat(resid)
        ba = {
            "beta": round(beta, 4),
            "alpha_pct": round(alpha * 100, 4),
            "t_alpha": round(t_alpha, 2) if t_alpha else None,
            "alpha_annual_pct": round(alpha * 100 * 252 / H, 2),
            "pick_mean_pct": round(mp * 100, 4),
            "floor_mean_pct": round(mf * 100, 4),
            "verdict": "ALPHA" if (alpha > 0 and t_alpha and t_alpha >= 2.0)
                       else "BETA_ONLY_OR_FAIL",
        }
        print(f"\nβ 归因 (tier={args.tier}):")
        print(f"  pick={ba['pick_mean_pct']:+.4f}%/期  floor={ba['floor_mean_pct']:+.4f}%/期")
        print(f"  β={ba['beta']:.4f}  α={ba['alpha_pct']:+.4f}%/期  "
              f"t_α={ba['t_alpha']}  年化α={ba['alpha_annual_pct']:+.2f}%")
        print(f"  判定: {'✅ 真 alpha' if ba['verdict'] == 'ALPHA' else '❌ β 占主导或 α 不显著'}")

    summary = {
        "probe": "exclusion_h10_liquidity_walkforward",
        "tier": args.tier,
        "top_n": args.top_n or None,
        "high_pct": args.high_pct if args.tier == "high" else None,
        "step": STEP,
        "horizon": H,
        "window": f"{args.start}~{args.end}",
        "n_windows": len(period_details),
        "n_rebal": n_rebal,
        "mean_excess_pct": round(mean_ex * 100, 4),
        "median_excess_pct": round(median_ex * 100, 4),
        "ratio": round(ratio, 2),
        "t": round(t_ex, 2) if t_ex else None,
        "annual_excess_pct": round(annual_ex * 100, 2),
        "pass": passed,
        "beta_attribution": ba,
        "yearly": {y: {"n": len(v), "mean_pct": round(sum(v)/len(v)*100, 4)}
                   for y, v in yearly.items()},
    }
    out = Path(args.out) if args.out else HERE / f"out_h10_liq_wf_{args.tier}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
