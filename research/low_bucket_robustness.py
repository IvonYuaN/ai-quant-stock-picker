#!/usr/bin/env python3
"""低流动性桶（成交额最小 500 只）17 年 +20.92%/年效应的稳健性检验。

三个疑点（NEGATIVE_RESULTS §9bis「别下注」的理由）：
  1. 是否只是「小盘股溢价」重述 —— 库无市值数据，用**价格分层**代理：
     low 桶内按价格分 3 档，效应若集中在低价档 ⇒ 小盘/低价溢价重述
  2. 退市处理影响 —— 桶间「消失率」对比（退市按 -100% 计是否拖累 low 桶）
  3. 2024 后是否失效 —— 2024+ 用 H=10 非重叠提高样本量（n=22 → ~55）

口径与 exclusion_low_liq_true_mdd.py 一致：逐日重估固定股数，
退市（连续 60 日无行且当年曾出现）按最后已知价 -100% 计。

用法：python3 low_bucket_robustness.py [--db ...]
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
H = 30
TOP_N = 500
GONE_DAYS = 60  # 连续无行 ≥60 交易日视为退市（按 -100% 计）


def load(db, start, end):
    conn = sqlite3.connect(db)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    px = defaultdict(dict)
    turn = defaultdict(dict)  # code -> date -> turnover(vol*close)
    for i in range(0, len(codes), 500):
        ph = ",".join("?" * len(codes[i:i + 500]))
        for code, d, c, v in conn.execute(
            f"SELECT ts_code, trade_date, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ?",
            codes[i:i + 500] + [start, end]).fetchall():
            if c and float(c) > 0:
                px[code][d] = float(c)
                if v:
                    turn[code][d] = float(v) * float(c)
    conn.close()
    days = sorted({d for m in px.values() for d in m})
    return px, turn, days


def bucket_of(sd, all_dates, px, turn, by_price=False):
    """按 T 日 20 日成交额取最小 500 只；by_price=True 时在桶内再按价格分档。"""
    i = all_dates.index(sd)
    prev_d = all_dates[i - 1] if i > 0 else None
    feats = {}
    for code, m in px.items():
        cur, prev = m.get(sd), m.get(prev_d)
        if not cur or not prev:
            continue
        t20 = sum(turn[code].get(d, 0.0) for d in all_dates[max(0, i - 20):i])
        if t20 <= 0:
            continue
        feats[code] = (t20, cur)
    ranked = sorted(feats, key=lambda x: feats[x][0])
    low = {c: feats[c] for c in ranked[:TOP_N]}
    if not by_price:
        return low, {}
    # 桶内按价格分 3 档（<5 / 5-10 / >10 元）
    tiers = {"p_low": {}, "p_mid": {}, "p_high": {}}
    for c, (t, price) in low.items():
        k = "p_low" if price < 5 else ("p_mid" if price < 10 else "p_high")
        tiers[k][c] = feats[c]
    return low, tiers


def nav_of(sd, all_dates, px, bucket, horizon=H):
    """从 sd 持有 horizon 天：等权初始（shares=1/首价），逐日重估；
    停牌日回退最后已知价；期末后 GONE_DAYS 仍无行 = 退市，期末一次性 -100%。"""
    s0 = all_dates.index(sd)
    end_idx = min(s0 + horizon, len(all_dates) - 1)
    shares = {c: 1.0 / px[c][sd] for c in bucket if sd in px[c]}
    if not shares:
        return None, 0, 0
    base = len(shares)  # 期初组合价值 = 票数（每票归一到 1 份权重）

    def day_val(di):
        d = all_dates[di]
        val = 0.0
        for c, sh in shares.items():
            if d in px[c]:
                val += sh * px[c][d]
            else:
                prev = [px[c][dd] for dd in all_dates[s0:di] if dd in px[c]]
                if prev:
                    val += sh * prev[-1]  # 停牌回退最后已知价
        return val

    # 退市检测：期末后 GONE_DAYS 仍无行（研究口径，允许期末后数据分类）
    gone = set()
    fut_end = min(end_idx + GONE_DAYS, len(all_dates) - 1)
    for c in shares:
        last_seen = None
        for di in range(s0, end_idx + 1):
            if all_dates[di] in px[c]:
                last_seen = di
        still_there = any(all_dates[di] in px[c] for di in range(end_idx + 1, fut_end + 1))
        if last_seen is None or (not still_there and end_idx - last_seen >= 5):
            gone.add(c)

    nav = day_val(end_idx) / base
    if gone:  # 退市票：持有期按市价，期末一次性扣 -100%
        nav -= sum(shares[c] * (px[c].get(all_dates[end_idx]) or
                               next((px[c][dd] for dd in all_dates[s0:end_idx] if dd in px[c]), 0.0))
                   for c in gone) / base
    return nav, len(gone), len(shares)


def tstat(vals):
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    m = sum(vals) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in vals) / (n - 1))
    return (m / (sd / math.sqrt(n)) if sd > 1e-9 else None), sd, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20100104")
    ap.add_argument("--end", default="20261106")
    args = ap.parse_args(argv)
    db = args.db or str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")

    px, turn, days = load(db, args.start, args.end)
    print(f"库 {len(px)} 只 | {days[0]} ~ {days[-1]}")

    # ---- 检验 1：桶内价格分层（每 H 天非重叠采样）----
    print("\n[1] low 桶内价格分层（H=30 非重叠）")
    tier_navs = {"p_low": [], "p_mid": [], "p_high": []}
    for j in range(0, len(days) - H, H):
        sd = days[j]
        low, tiers = bucket_of(sd, days, px, turn, by_price=True)
        for k, sub in tiers.items():
            nav, gone, n = nav_of(sd, days, px, sub)
            if nav is not None and nav > 0:
                tier_navs[k].append(math.log(nav))  # 每期 log 收益
    for k in ("p_low", "p_mid", "p_high"):
        navs = tier_navs[k]
        if not navs:
            print(f"  {k}: 无样本")
            continue
        final = math.exp(sum(navs))
        t, sd, n = tstat(navs)
        ann = (final ** (252.0 / (n * H)) - 1) * 100 if n else 0
        print(f"  {k}: n={n}, 17年净值 {final:.3f}, 年化 {ann:+.2f}%, log-NAV t={t:.2f}" if t else f"  {k}: n={n}")

    # ---- 检验 2：消失率对比（退市拖累检验）----
    print("\n[2] 桶间消失率（连续≥60日无行 = 退市/长停牌，按 -100%）")
    gone_stats = {}
    for label, picker in [("low", lambda feats: sorted(feats, key=lambda x: feats[x])[:TOP_N]),
                          ("high", lambda feats: sorted(feats, key=lambda x: feats[x])[-TOP_N:])]:
        counts = defaultdict(int)
        for j in range(0, len(days) - H, H):
            sd = days[j]
            feats = {}
            for code, m in px.items():
                cur = m.get(sd)
                prev = m.get(days[j - 1]) if j > 0 else None
                if not cur or not prev:
                    continue
                t20 = sum(turn[code].get(d, 0.0) for d in days[max(0, j - 20):j])
                if t20 > 0:
                    feats[code] = t20
            pool = picker(feats)
            # 持有期后 60 日仍无行 = 真退市（研究口径，允许用期末后数据分类）
            s0, e0 = j, min(j + H, len(days) - 1)
            fut_end = min(e0 + GONE_DAYS, len(days) - 1)
            for c in pool:
                last_seen = None
                for di in range(s0, e0 + 1):
                    if days[di] in px[c]:
                        last_seen = di
                still_there = any(days[di] in px[c] for di in range(e0 + 1, fut_end + 1))
                if last_seen is None or (not still_there and e0 - last_seen >= 5):
                    counts[sd[:4]] += 1
        gone_stats[label] = dict(counts)
        tot = sum(counts.values())
        print(f"  {label}: 17 年持有期内消失 {tot} 只次")

    # ---- 检验 3：2024 后 H=10 非重叠 ----
    print("\n[3] 2024+ low 桶（H=10 非重叠，提高功效）")
    post_navs = []
    for j in range(0, len(days) - 10, 10):
        sd = days[j]
        if sd[:4] < "2024":
            continue
        feats = {}
        for code, m in px.items():
            cur = m.get(sd)
            prev = m.get(days[j - 1]) if j > 0 else None
            if not cur or not prev:
                continue
            t20 = sum(turn[code].get(d, 0.0) for d in days[max(0, j - 20):j])
            if t20 > 0:
                feats[code] = t20
        pool = sorted(feats, key=lambda x: feats[x])[:TOP_N]
        nav, gone, n = nav_of(sd, days, px, pool, horizon=10)
        if nav is not None and nav > 0:
            post_navs.append(math.log(nav))
    if post_navs:
        t, sd_, n = tstat(post_navs)
        print(f"  2024+: n={n}, 净值 {math.exp(sum(post_navs)):.3f}, log-收益 t={t:.2f}")

    out = {"probe": "low_bucket_robustness",
           "tiers": {k: {"n": len(v), "final_nav": round(math.exp(sum(v)), 3) if v else None}
                     for k, v in tier_navs.items()},
           "gone_counts": gone_stats}
    Path(HERE / "out_low_bucket_robustness.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
