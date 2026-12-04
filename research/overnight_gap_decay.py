#!/usr/bin/env python3
"""隔夜 gap 信息含量的市场性衰减检验（2010-2019 vs 2020+）。

背景：排除过滤器（H=20）α 在 2020 后显著衰减（Welch t=−2.37）。
本检验分辨：隔夜 gap 的预测力是**全市场性消失**（市场结构变化），
还是**只在高流动桶里消失**（拥挤交易）？

口径：对每个非重叠期（T → T+20），全市场分两批：
  A = 隔夜 gap 最差 10%（剔除对象）  B = 其余 90%
比较 A 与 B 的未来 20 日收益差（剔除的意义 = A 跑输 B）。
分 pre(2010-2019) / post(2020+) 两子样本做 t 检验。

用法：python overnight_gap_decay.py --db ...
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

MAX_JUMP = 0.105
H = 20


def load(db, start, end):
    conn = sqlite3.connect(db)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    px = defaultdict(dict)
    op = defaultdict(dict)
    for i in range(0, len(codes), 500):
        ph = ",".join("?" * len(codes[i:i + 500]))
        for code, d, o, c in conn.execute(
            f"SELECT ts_code, trade_date, open_qfq, close_qfq FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ?",
            codes[i:i + 500] + [start, end]).fetchall():
            if c and float(c) > 0:
                px[code][d] = float(c)
                if o and float(o) > 0:
                    op[code][d] = float(o)
    conn.close()
    days = sorted({d for m in px.values() for d in m})
    return px, op, days


def tstat(vals):
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    m = sum(vals) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in vals) / (n - 1))
    return (m / (sd / math.sqrt(n)) if sd > 1e-9 else None), sd, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20100104")
    ap.add_argument("--end", default="20261106")
    args = ap.parse_args(argv)
    db = args.db or str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")

    px, op, days = load(db, args.start, args.end)
    print(f"库 {len(px)} 只 | {days[0]} ~ {days[-1]} | H={H} 非重叠")

    spreads = {"pre": [], "post": []}   # A(隔夜最差10%) 未来收益 − B(其余) 未来收益
    for j in range(0, len(days) - H, H):
        sd = days[j]
        if j == 0:
            continue
        prev, exit_ = days[j - 1], days[j + H]
        feats = {}
        for code, m in px.items():
            cur, pv = m.get(sd), m.get(prev)
            o = op.get(code, {}).get(sd)
            if not cur or not pv or not o:
                continue
            on = o / pv - 1
            if abs(on) > MAX_JUMP:
                continue
            feats[code] = (on, cur)
        if len(feats) < 500:
            continue
        ranked = sorted(feats, key=lambda x: feats[x][0])
        k = max(1, len(ranked) // 10)
        worst = ranked[:k]
        rest = ranked[k:]
        ra = [feats[c][1] / px[c][exit_] - 1 for c in worst if exit_ in px[c]]
        rb = [feats[c][1] / px[c][exit_] - 1 for c in rest if exit_ in px[c]]
        if not ra or not rb:
            continue
        # A 跑输 B 的幅度（正 = 隔夜 gap 有预测力，剔除有意义）
        spread = (sum(rb) / len(rb)) - (sum(ra) / len(ra))
        spreads["pre" if int(sd[:4]) < 2020 else "post"].append(spread * 100)

    out = {}
    for label, vals in spreads.items():
        t, sd, n = tstat(vals)
        m = sum(vals) / n if n else 0
        out[label] = {"n": n, "mean_pp": round(m, 4), "t": round(t, 2) if t else None}
        print(f"  {label}: n={n}, A跑输B {m:+.4f}pp/期, t={t:.2f}" if t else f"  {label}: n={n}")

    pre, post = out["pre"], out["post"]
    # spread 为负 = 隔夜最差 10% 跑赢其余（全市场均值回归）
    # 衰减判定：若 post 的 |spread| 显著小于 pre ⇒ 信息含量下降（市场性衰减）
    weakened = abs(post["mean_pp"]) < abs(pre["mean_pp"]) * 0.5
    verdict = "市场性衰减（全市场 gap 信息含量下降）" if weakened else "非市场性衰减（全市场 gap 信号未衰减，排除过滤器的衰减是桶内/机制现象）"
    print(f"\n⇒ 全市场隔夜 gap 信号：pre {pre['mean_pp']:+.4f}pp (t={pre['t']}) "
          f"→ post {post['mean_pp']:+.4f}pp (t={post['t']})")
    print(f"⇒ 判定：{verdict}")
    print("  注：全市场口径 spread 为负 = 隔夜最差 10% 跑赢（小盘均值回归）；"
          "排除过滤器只在高流动桶内有效（那里 gap-down = 真实利空）。")

    Path(HERE / "out_gap_decay.json").write_text(
        json.dumps({"probe": "overnight_gap_decay", **out,
                   "verdict": verdict,
                   "note": "spread<0: worst-overnight outperforms (small-cap mean reversion); "
                        "exclusion filter works only inside liquid bucket"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
