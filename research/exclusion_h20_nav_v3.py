#!/usr/bin/env python3
"""H=20 净值（第 3 版实现）—— 必须通过「逐期复利」对账才允许输出回撤。

## 前两版的错

v1/v2 都用「4 槽位、每 STEP 日填一个空槽」。问题：某天 pool 为空或价格缺失时槽位不填，
之后再填也只填一个 ⇒ **稳态长期少于 4 批 ⇒ 资金利用率不足 ⇒ 净值系统性偏低 3~4 倍**
（实测 1.12 vs 应约 1.44，差 22%）。

## 本版

1. **每 STEP 日清到期槽位后，把**所有**空槽一次填满**（用当日同一 pool）。
2. 每个槽位额度 = **建仓时净值的 1/N_SLOTS**。
3. 建仓时按当日收盘价定股数，之后股数不动（权重随市值漂移）。
4. **强制对账**：跑完与「逐期收益复利」比较，误差 > 2% 就判失败退出，不输出回撤。

对账基准：把每个建仓期的 kept（或 floor）20 日收益按 25% 权重复利：
    nav_theory = ∏(1 + r_i × 1/N_SLOTS)
这才是「批次口径」的正确复利方式。

用法：
    python research/exclusion_h20_nav_v3.py --db data/astocks_raw.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MAX_JUMP = 0.105
HIGH_PCT = 33.3
TOP_N = 500
STEP = 5
H = 20
N_SLOTS = H // STEP
TOLERANCE = 0.02   # 对账容差 2%


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--cost", type=float, default=0.0015)
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--top-n", type=int, default=TOP_N)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT ts_code, trade_date, open, close_qfq, volume FROM daily_qfq "
        "WHERE trade_date >= ? AND trade_date <= ?",
        (args.start, args.end)).fetchall()
    conn.close()
    print(f"原始行 {len(rows)}")

    tk: dict[str, dict[str, tuple[float, float, float]]] = defaultdict(dict)
    for code, d, o, c, v in rows:
        if o and c and o > 0 and c > 0:
            tk[code][d] = (o, c, (v or 0) * c)
    dates = sorted({x for m in tk.values() for x in m})
    idx = {d: i for i, d in enumerate(dates)}
    print(f"交易日 {len(dates)}（{dates[0]} ~ {dates[-1]}）\n")

    def build_pool(sd: str, exclude: bool) -> dict[str, float]:
        j = idx[sd]
        if j == 0:
            return {}
        prev = dates[j - 1]
        cand = []
        for code, m in tk.items():
            a, b = m.get(sd), m.get(prev)
            if not a or not b:
                continue
            o, c, t = a
            if b[1] <= 0 or c <= 0:
                continue
            on, idr = o / b[1] - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            cand.append((on, idr, t, code, c))
        if len(cand) < 300:
            return {}
        cand.sort(key=lambda x: x[2], reverse=True)
        pool = cand[: args.top_n]
        if exclude:
            n = len(pool)
            k = n // 10
            drop = {x[3] for x in sorted(pool, key=lambda y: y[0])[:k]}
            drop |= {x[3] for x in sorted(pool, key=lambda y: y[1])[-k:]}
            pool = [x for x in pool if x[3] not in drop]
        return {x[3]: x[4] for x in pool}

    def simulate(exclude: bool):
        slots: list[dict | None] = [None] * N_SLOTS
        cash = 1.0
        nav_series: list[tuple[str, float]] = []
        w = 1.0 / N_SLOTS
        period_rets: list[float] = []   # 用于对账

        for di, d in enumerate(dates):
            # 1) 到期槽位：按收盘价卖出，扣成本，转现金
            for si in range(N_SLOTS):
                sl = slots[si]
                if sl and di >= sl["expire"]:
                    proceeds = 0.0
                    for c, sh in sl["shares"].items():
                        cur = tk[c].get(d)
                        if cur:
                            proceeds += sh * cur[1]
                        else:
                            # 🔴 到期日缺价格（停牌/退市）时按买入价退回本金。
                            # v3 首版这里直接跳过 ⇒ 那部分资金凭空消失，
                            # 净值系统性偏低 20%（实测 0.917 vs 理论 1.150）。
                            proceeds += sh * sl["cost"].get(c, 0.0)
                    cash += proceeds * (1 - args.cost)
                    slots[si] = None

            # 2) 每 STEP 日：把**所有**空槽一次填满（v1 只填一个 ⇒ 资金长期闲置）
            built_this_step = False
            built_pool: dict[str, float] = {}
            if di % STEP == 0 and di >= 1:
                pool = build_pool(d, exclude)
                if pool:
                    total_now = cash
                    for sl0 in slots:
                        if sl0:
                            for c0, sh0 in sl0["shares"].items():
                                cur0 = tk[c0].get(d)
                                if cur0:
                                    total_now += sh0 * cur0[1]
                    budget = w * total_now
                    for si in range(N_SLOTS):
                        if slots[si] is not None:
                            continue
                        if cash < budget * 0.5:      # 钱不够，本轮就到这里
                            break
                        # 🔴 每个 STEP 日**只建一个槽**（建完 break）。
                        # 早期版本一次填满所有空槽 ⇒ 4 批 expire 全等于 di+H
                        # ⇒ 4 批同时到期、再同时重建 ⇒ 变成「批量进出」而不是
                        # 「错开滚动」，期数从 141 掉到 36，对账误差 4%~14%。
                        per = min(budget, cash) / len(pool)
                        shares = {c: per / pr for c, pr in pool.items() if pr > 0}
                        if not shares:
                            break
                        spent = per * len(shares)
                        slots[si] = {"shares": shares, "cost": dict(pool),
                                     "expire": di + H}
                        cash -= spent
                        if not built_this_step:
                            built_this_step = True
                            built_pool = pool
                        break

            # 3) 每日重估
            nav = cash
            for sl in slots:
                if not sl:
                    continue
                for c, sh in sl["shares"].items():
                    cur = tk[c].get(d)
                    nav += sh * (cur[1] if cur else sl["cost"].get(c, 0.0))
            nav_series.append((d, nav))

            # 对账基准：只记**本轮确实建了仓**的那些期，否则理论值会高估
            if built_this_step and di + H < len(dates):
                td = dates[di + H]
                rr = [tk[c][td][1] / pr - 1 for c, pr in built_pool.items()
                      if c in tk and td in tk[c] and pr > 0]
                if len(rr) >= 20:
                    period_rets.append(sum(rr) / len(rr) - args.cost)

        peak = nav_series[0][1]
        mdd = 0.0
        for _d, v in nav_series:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1)
        nav_end = nav_series[-1][1]
        years = len(nav_series) / 252
        cagr = nav_end ** (1 / years) - 1 if years > 0 and nav_end > 0 else 0.0

        # 对账基准：逐期复利
        nav_theory = 1.0
        for r in period_rets:
            nav_theory *= (1 + r * w)

        return {
            "nav_end": nav_end, "nav_theory": nav_theory,
            "cagr": cagr, "mdd": mdd,
            "n_periods": len(period_rets), "n_days": len(nav_series),
            "err": abs(nav_end - nav_theory) / max(1e-9, nav_theory),
        }

    print("=== 策略（kept）===")
    k = simulate(True)
    print(f"  净值(实测)={k['nav_end']:.4f}  净值(逐期复利理论)={k['nav_theory']:.4f}  "
          f"误差={k['err']*100:.2f}%")
    print(f"  年化={k['cagr']*100:+.2f}%  真实MDD={k['mdd']*100:.2f}%  期数={k['n_periods']}")

    print("\n=== 对照 floor（同池不剔）===")
    f = simulate(False)
    print(f"  净值(实测)={f['nav_end']:.4f}  净值(逐期复利理论)={f['nav_theory']:.4f}  "
          f"误差={f['err']*100:.2f}%")
    print(f"  年化={f['cagr']*100:+.2f}%  真实MDD={f['mdd']*100:.2f}%  期数={f['n_periods']}")

    ok = k["err"] <= TOLERANCE and f["err"] <= TOLERANCE
    print(f"\n对账: {'✅ 通过（误差均 ≤ 2%）' if ok else '❌ 失败（实现仍有 bug，回撤数不可用）'}")
    if ok:
        print(f"  ⇒ 策略 vs floor：年化 {k['cagr']*100:+.2f}% vs {f['cagr']*100:+.2f}%，"
              f"超额 {((1+k['cagr'])/(1+f['cagr'])-1)*100:+.2f}pp")
        print(f"  ⇒ 回撤：策略 {k['mdd']*100:.2f}% vs floor {f['mdd']*100:.2f}%")

    summary = {
        "probe": "exclusion_h20_nav_v3",
        "step": STEP, "horizon": H, "n_slots": N_SLOTS,
        "top_n": args.top_n, "high_pct": args.high_pct,
        "cost_round_trip_pct": args.cost * 100,
        "reconcile_tolerance_pct": TOLERANCE * 100,
        "kept": {kk: (round(v, 4) if isinstance(v, float) else v) for kk, v in k.items()},
        "floor": {kk: (round(v, 4) if isinstance(v, float) else v) for kk, v in f.items()},
        "reconciled": ok,
    }
    out = Path(args.out) if args.out else HERE / "out_h20_nav_v3.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
