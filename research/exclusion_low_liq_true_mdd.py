#!/usr/bin/env python3
"""低流动性桶真实回撤 —— 逐日重估口径（对照 exclusion_h20_true_mdd.py）。

## 为什么做
低流动性桶（成交额最小 500 只）17 年年化 +20.92%，但**从未算过真实回撤**。
H=20 top-500 排除过滤器就是被真实 MDD −48.42% 判死的（批次口径 −31.87% 藏了 16.5pp）。
同一口径必须再问一次低流动性桶：**+21%/年 配多大回撤？**

## 口径
- 桶：信号日成交额（volume×close）最小的 500 只（纯选桶，**不做排除**——
  NEGATIVE_RESULTS §9bis 已证排除在低流动性档是负贡献）
- H=30 / STEP=5 ⇒ 6 槽位叠加，每槽 1/6 资金
- 逐日按收盘价重估（股数固定），真实 MDD
- floor 对照 = **全市场等权**（桶策略的真正基准，不是同桶等权）
- 成本：往返 0.15%（机构）/ 0.55%（含 5 元最低佣金×500 笔的真实估算）

## 退市口径说明
逐日重估用「最后已知价」，退市票会停在最后价（幸存者偏差，利好策略）。
NEGATIVE_RESULTS 的 17 年读数按退市 −100% 计 —— 两者不可混用，本脚本输出里
明确标注口径。决策相关的近期窗口（2023-09 起）退市影响小。

用法：
    python research/exclusion_low_liq_true_mdd.py --db ... --start 20230910 --end 20261203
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

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
TOP_N = 500
STEP = 5
H = 30
N_SLOTS = H // STEP   # 6


def load_series(db_path: str, start: str, end: str):
    conn = sqlite3.connect(db_path)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    px: dict[str, dict[str, float]] = defaultdict(dict)
    turn: dict[str, dict[str, float]] = defaultdict(dict)
    for i in range(0, len(codes), 500):
        batch = codes[i:i + 500]
        ph = ",".join("?" * len(batch))
        for code, d, c, v in conn.execute(
            f"SELECT ts_code, trade_date, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ?",
            batch + [start, end]).fetchall():
            if c and float(c) > 0:
                px[code][d] = float(c)
                if v:
                    turn[code][d] = float(v) * float(c)
    conn.close()
    all_dates = sorted({d for m in px.values() for d in m})
    return px, turn, all_dates


def _feats(sd: str, all_dates: list[str], px: dict) -> dict[str, float]:
    j = all_dates.index(sd)
    if j == 0:
        return {}
    feats = {}
    for code, m in px.items():
        cur, pv = m.get(sd), m.get(all_dates[j - 1])
        if not cur or not pv:
            continue
        if abs(cur / pv - 1) > MAX_JUMP:
            continue
        feats[code] = cur
    return feats


def build_bucket(sd: str, all_dates: list[str], px: dict, turn: dict,
                 bucket: str = "low") -> dict[str, float]:
    """纯选桶（无排除）：low=成交额最小 TOP_N，high=最大 TOP_N，market=全市场。"""
    feats = _feats(sd, all_dates, px)
    if len(feats) < 300:
        return {}
    if bucket == "market":
        return feats
    tv = turn.get(sd, {})
    ranked = sorted(feats, key=lambda x: tv.get(x, 0.0))
    if bucket == "high":
        return {c: feats[c] for c in ranked[-TOP_N:]}
    return {c: feats[c] for c in ranked[:TOP_N]}


def run_nav(all_dates, px, turn, args, bucket: str = "low"):
    slots: list[dict | None] = [None] * N_SLOTS
    mslots: list[dict | None] = [None] * N_SLOTS
    cash = 1.0
    mcash = 1.0
    nav_series: list[tuple[str, float]] = []
    mnav_series: list[tuple[str, float]] = []
    phase_base = all_dates.index(all_dates[0])

    for di, d in enumerate(all_dates):
        # 1) 到期清仓
        for si in range(N_SLOTS):
            sl = slots[si]
            if sl and di >= sl["expire"]:
                proceeds = sum(sh * px[c].get(d, sl["last"][c]) for c, sh in sl["shares"].items())
                cash += proceeds * (1 - args.cost)
                slots[si] = None
            ms = mslots[si]
            if ms and di >= ms["expire"]:
                mpro = sum(sh * px[c].get(d, ms["last"][c]) for c, sh in ms["shares"].items())
                mcash += mpro * (1 - args.cost)
                mslots[si] = None

        # 2) 建新仓（额度 = 当前总资产 1/N_SLOTS）
        if (di - phase_base) % STEP == 0 and di >= 1:
            total_now = cash + sum(
                sh * px[c].get(d, sl["last"][c])
                for sl in slots if sl for c, sh in sl["shares"].items())
            budget = min(cash, total_now / N_SLOTS)
            if budget > 0:
                pool = build_bucket(d, all_dates, px, turn, bucket)
                if pool:
                    per = budget / len(pool)
                    shares = {c: per / pr for c, pr in pool.items() if pr > 0}
                    if shares:
                        for si in range(N_SLOTS):
                            if slots[si] is None:
                                slots[si] = {
                                    "shares": shares,
                                    "expire": di + H,
                                    "last": {c: px[c][d] for c in shares},
                                }
                                break
                        cash -= per * len(shares)

            mtotal = mcash + sum(
                sh * px[c].get(d, ms["last"][c])
                for ms in mslots if ms for c, sh in ms["shares"].items())
            mbudget = min(mcash, mtotal / N_SLOTS)
            if mbudget > 0:
                mpool = build_bucket(d, all_dates, px, turn, "market")
                if mpool:
                    mper = mbudget / len(mpool)
                    msh = {c: mper / pr for c, pr in mpool.items() if pr > 0}
                    if msh:
                        for si in range(N_SLOTS):
                            if mslots[si] is None:
                                mslots[si] = {
                                    "shares": msh,
                                    "expire": di + H,
                                    "last": {c: px[c][d] for c in msh},
                                }
                                break
                        mcash -= mper * len(msh)

        # 3) 每日重估
        mtm = cash + sum(
            sh * px[c].get(d, sl["last"][c])
            for sl in slots if sl for c, sh in sl["shares"].items())
        nav_series.append((d, mtm))
        fmtm = mcash + sum(
            sh * px[c].get(d, ms["last"][c])
            for ms in mslots if ms for c, sh in ms["shares"].items())
        mnav_series.append((d, fmtm))

    return nav_series, mnav_series


def mdd_stats(series):
    peak = series[0][1]
    mdd, trough = 0.0, series[0][0]
    for d, v in series:
        peak = max(peak, v)
        dd = v / peak - 1
        if dd < mdd:
            mdd, trough = dd, d
    years = len(series) / 252
    first, last = series[0][1], series[-1][1]
    cagr = (last / first) ** (1 / years) - 1 if years > 0 and last > 0 else 0.0
    return mdd, trough, cagr, first, last


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20261203")
    ap.add_argument("--cost", type=float, default=COST_ROUND_TRIP)
    ap.add_argument("--bucket", default="low", choices=["low", "high", "market"],
                    help="low=成交额最小 TOP_N / high=最大 TOP_N / market=全市场")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db_path = args.db or str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    px, turn, all_dates = load_series(db_path, args.start, args.end)
    print(f"库 {len(px)} 只 | {all_dates[0]} ~ {all_dates[-1]}（{len(all_dates)} 日）"
          f" | H={H} STEP={STEP} 槽位={N_SLOTS} 成本={args.cost*100:.2f}% | 桶={args.bucket}")
    print(f"口径: 逐日重估（股数固定）| 纯选桶无排除 | floor=全市场等权 | "
          f"退市=最后已知价（幸存者偏差）")

    nav_series, mnav_series = run_nav(all_dates, px, turn, args, bucket=args.bucket)
    if not nav_series:
        print("无数据", file=sys.stderr)
        return 1

    mdd, trough, cagr, first, last = mdd_stats(nav_series)
    fmdd, ftrough, fcagr, ff, fl = mdd_stats(mnav_series)

    label = {"low": "低流动性桶", "high": "高流动性桶", "market": "全市场等权"}[args.bucket]
    print(f"\n=== {label}（逐日重估真实回撤）===")
    print(f"  交易日数: {len(nav_series)}")
    print(f"  净值: {first:.4f} → {last:.4f}")
    print(f"  年化: {cagr*100:+.2f}%")
    print(f"  🔴 真实最大回撤: {mdd*100:.2f}%（谷底 {trough}）")
    print(f"  floor（全市场等权）: 净值 {ff:.4f} → {fl:.4f}  年化 {fcagr*100:+.2f}%  "
          f"真实 MDD {fmdd*100:.2f}%（谷底 {ftrough}）")
    print(f"  ⇒ 回撤归因: 策略 {mdd*100:.2f}% vs floor {fmdd*100:.2f}% "
          f"（差 {(mdd-fmdd)*100:+.2f}pp）")

    # 风险收益比：回撤修复年数
    repair_years = (-mdd * 100 and abs(mdd) > 0) and (math.exp(-math.log(1 + mdd)) / (cagr if cagr > 0 else 0.01)) or None
    if cagr > 0 and mdd < 0:
        needed = (1 / (1 + mdd) - 1) * 100
        print(f"  ⇒ 回撤修复: 需涨 {needed:.1f}% 才回本，按 {cagr*100:+.2f}%/年 ≈ "
              f"{needed / (cagr*100):.1f} 年")

    summary = {
        "probe": "exclusion_low_liq_true_mdd",
        "bucket": args.bucket,
        "step": STEP, "horizon": H, "n_slots": N_SLOTS, "top_n": TOP_N,
        "cost_round_trip_pct": round(args.cost * 100, 2),
        "start": all_dates[0], "end": all_dates[-1],
        "n_days": len(nav_series),
        "nav_first": round(first, 4), "nav_last": round(last, 4),
        "cagr_pct": round(cagr * 100, 2),
        "true_mdd_pct": round(mdd * 100, 2),
        "mdd_trough_date": trough,
        "floor_nav_last": round(fl, 4),
        "floor_cagr_pct": round(fcagr * 100, 2),
        "floor_true_mdd_pct": round(fmdd * 100, 2),
        "mdd_attribution_pp": round((mdd - fmdd) * 100, 2),
        "delisting_treatment": "last-known-price (survivorship-biased)",
    }
    default_out = {"low": "out_low_liq_true_mdd", "high": "out_high_liq_true_mdd",
                   "market": "out_market_true_mdd"}[args.bucket]
    out = Path(args.out) if args.out else HERE / f"{default_out}.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
