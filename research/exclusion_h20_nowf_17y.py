#!/usr/bin/env python3
"""H=20 非重叠显著性检验（17 年）—— 可部署形态的统计有效性。

为什么做：17 年 WF（t=15.11）是 H=10 口径；可部署形态是 H=20（换手减半）。
H=20 的 17 年 NAV α 为正（+2.73pp/年），但非重叠 t 检验没做过 —— 这是
「危机防御型 α 能否引用」的决定性数字：非重叠（STEP=H=20）每期独立，
17 年应给 ~100 期。

口径与 exclusion_walkforward_h10.py 一致（open_qfq 剔除信号，close-to-close 结算）：
- T 日收盘：高流动 top-500（当日成交额），剔 overnight 最差 10% + intraday 最强 10%
- T+20 收盘结算；floor = 同池不剔除
- 非重叠：每隔 20 个交易日取一期

用法：python exclusion_h20_nowf_17y.py --db ... --start 20100104 --end 20261106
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

COST = 0.0015
MAX_JUMP = 0.105
TOP_N = 500
H = 20


def load(db, start, end):
    conn = sqlite3.connect(db)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    px = defaultdict(dict)      # close
    op = defaultdict(dict)      # open_qfq
    turn = defaultdict(dict)
    for i in range(0, len(codes), 500):
        ph = ",".join("?" * len(codes[i:i + 500]))
        for code, d, o, c, v in conn.execute(
            f"SELECT ts_code, trade_date, open_qfq, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ?",
            codes[i:i + 500] + [start, end]).fetchall():
            if c and float(c) > 0:
                px[code][d] = float(c)
                if o and float(o) > 0:
                    op[code][d] = float(o)
                if v:
                    turn[code][d] = float(v) * float(c)
    conn.close()
    days = sorted({d for m in px.values() for d in m})
    return px, op, turn, days


def period(sd, days, px, op, turn, exclude: bool):
    """T 日信号 → T+H 结算。返回篮子均值收益（含成本）或 None。"""
    j = days.index(sd)
    if j == 0 or j + H >= len(days):
        return None
    prev, exit_ = days[j - 1], days[j + H]
    feats = {}
    for code, m in px.items():
        cur, pv = m.get(sd), m.get(prev)
        o = op.get(code, {}).get(sd)
        if not cur or not pv or not o:
            continue
        on, idr = o / pv - 1, cur / o - 1
        if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
            continue
        feats[code] = (on, idr, cur)
    if len(feats) < 300:
        return None
    tv = turn.get(sd, {})
    ranked = sorted(feats, key=lambda x: tv.get(x, 0.0))
    hi = ranked[-TOP_N:]
    if exclude:
        k = max(1, len(hi) // 10)
        s_on = sorted(hi, key=lambda x: feats[x][0])
        s_in = sorted(hi, key=lambda x: feats[x][1])
        exc = set(s_on[:k]) | set(s_in[-k:])
        pool = [c for c in hi if c not in exc]
    else:
        pool = list(hi)
    rs = []
    for c in pool:
        c0, c1 = feats[c][2], px[c].get(exit_)
        if c1:
            rs.append(c1 / c0 - 1 - COST)
    return sum(rs) / len(rs) if rs else None


def tstat(vals):
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    return (mean / (std / math.sqrt(n)) if std > 1e-9 else None), std, n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20100104")
    ap.add_argument("--end", default="20261106")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db = args.db or str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")
    px, op, turn, days = load(db, args.start, args.end)
    print(f"库 {len(px)} 只 | {days[0]} ~ {days[-1]}（{len(days)} 日）| H={H} 非重叠")

    rets, frets = [], []
    for j in range(0, len(days) - H, H):
        sd = days[j]
        r = period(sd, days, px, op, turn, exclude=True)
        f = period(sd, days, px, op, turn, exclude=False)
        if r is not None and f is not None:
            rets.append(r)
            frets.append(f)
    if len(rets) < 10:
        print("样本不足", file=sys.stderr)
        return 1

    excess = [r - f for r, f in zip(rets, frets)]
    t, std, n = tstat(excess)
    mean = sum(excess) / n
    med = sorted(excess)[n // 2]
    ratio = abs(mean / med) if med != 0 else float("inf")
    annual = mean * 252 / H
    print(f"\n=== H={H} 非重叠（{n} 期，{rets[0] and ''}{days[0]} 起）===")
    print(f"  kept 均值: {sum(rets)/n*100:+.4f}%/期  年化 {sum(rets)/n*252/H*100:+.2f}%")
    print(f"  floor 均值: {sum(frets)/n*100:+.4f}%/期  年化 {sum(frets)/n*252/H*100:+.2f}%")
    print(f"  超额均值: {mean*100:+.4f}%/期  t={t}  年化 {annual*100:+.2f}%")
    print(f"  均值/中位: {ratio:.2f} {'✅' if ratio <= 1.5 else '🔴红旗'}")
    print(f"  判定: {'✅ ALPHA' if (mean > 0 and t and t >= 2.0 and ratio <= 1.5) else '❌'}")

    # 分年（按信号日年份）
    yex = defaultdict(list)
    for j in range(0, len(days) - H, H):
        sd = days[j]
        r = period(sd, days, px, op, turn, exclude=True)
        f = period(sd, days, px, op, turn, exclude=False)
        if r is not None and f is not None:
            yex[sd[:4]].append((r - f) * 100)
    print("\n  分年超额（pp/期 → t）：")
    for y in sorted(yex):
        vals = yex[y]
        ty, _, ny = tstat(vals)
        print(f"    {y}: n={ny}, mean={sum(vals)/ny:+.4f}%, t={ty}")

    summary = {
        "probe": "exclusion_h20_nowf_17y", "horizon": H, "n_periods": n,
        "kept_annual_pct": round(sum(rets) / n * 252 / H * 100, 2),
        "floor_annual_pct": round(sum(frets) / n * 252 / H * 100, 2),
        "excess_mean_pct": round(mean * 100, 4),
        "excess_t": round(t, 2) if t else None,
        "excess_annual_pct": round(annual * 100, 2),
        "mean_median_ratio": round(ratio, 2),
        "verdict": "ALPHA" if (mean > 0 and t and t >= 2.0 and ratio <= 1.5) else "INSUFFICIENT",
    }
    out = Path(args.out) if args.out else HERE / "out_h20_nowf_17y.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
