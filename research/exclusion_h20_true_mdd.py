#!/usr/bin/env python3
"""H=20 真实回撤 —— 逐日重估，不再用批次结算口径。

## 为什么必须做

之前所有 MDD 都是「批次到期结算」算的：一批持仓 20 天后一次性结算收益，
中途的涨跌完全不进净值。这会把回撤系统性低估 —— 一批持仓中途跌 30% 再涨回来，
结算口径看不到，逐日重估会看到。

## 口径

- 4 个仓位槽位（H=20 / STEP=5 ⇒ 稳态 4 批叠加），每槽 25% 资金
- 每 STEP 日，最老的槽位到期清仓，买入新一批
- **每日**按当日收盘价重估所有在持槽位 ⇒ 日净值序列
- 逐日算 MDD

这同时给出真实年化（逐日复利），可以与批次口径对照。

用法：
    python research/exclusion_h20_true_mdd.py --db data/astocks_raw.db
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

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
HIGH_PCT = 33.3
TOP_N = 500
STEP = 5
H = 20
N_SLOTS = H // STEP   # 4


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--cost", type=float, default=COST_ROUND_TRIP)
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--top-n", type=int, default=TOP_N)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(db_path)
    codes = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()]
    conn.close()
    print(f"股票池 {len(codes)} 只 | STEP={STEP} H={H} 槽位={N_SLOTS} 成本={args.cost*100:.2f}%")

    # code -> date -> (open, close, turnover)
    px: dict[str, dict[str, tuple[float, float]]] = defaultdict(dict)
    turn: dict[str, dict[str, float]] = defaultdict(dict)
    for i in range(0, len(codes), 500):
        batch = codes[i:i + 500]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        for code, d, o, c, v in conn.execute(
            f"SELECT ts_code, trade_date, open, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ?",
            batch + [args.start, args.end]).fetchall():
            if o and c and float(o) > 0 and float(c) > 0:
                px[code][d] = (float(o), float(c))
                if v:
                    turn[code][d] = float(v) * float(c)
        conn.close()

    all_dates = sorted({d for m in px.values() for d in m})
    idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历 {len(all_dates)} 日\n")

    # 信号日选池（与其它探针同口径）
    def build_pool(sd: str) -> dict[str, float]:
        j = idx[sd]
        if j == 0:
            return {}
        prev = all_dates[j - 1]
        feats = {}
        for code, m in px.items():
            cur, pv = m.get(sd), m.get(prev)
            if not cur or not pv:
                continue
            o, c = cur
            pc = pv[1]
            if pc <= 0 or c <= 0:
                continue
            on, idr = o / pc - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr)
        if len(feats) < 300:
            return {}
        tv = turn.get(sd, {})
        ranked = sorted(feats, key=lambda x: tv.get(x, 0.0))
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        hi = ranked[len(ranked) - keep:]
        if args.top_n and len(hi) > args.top_n:
            hi = hi[-args.top_n:]
        m_ = len(hi)
        k = max(1, m_ // 10)
        s_on = sorted(hi, key=lambda x: feats[x][0])
        s_in = sorted(hi, key=lambda x: feats[x][1])
        exc = set(s_on[:k]) | set(s_in[-k:])
        kept = [c for c in hi if c not in exc]
        return {c: px[c][sd][1] for c in kept if c in px and sd in px[c]}

    def build_pool_all(sd: str) -> dict[str, float]:
        """同一高流动档 top-N，但不做排除 —— 作为 floor 对照。"""
        j = idx[sd]
        if j == 0:
            return {}
        prev = all_dates[j - 1]
        feats = {}
        for code, m in px.items():
            cur, pv = m.get(sd), m.get(prev)
            if not cur or not pv:
                continue
            o, c = cur
            pc = pv[1]
            if pc <= 0 or c <= 0:
                continue
            on, idr = o / pc - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr)
        if len(feats) < 300:
            return {}
        tv = turn.get(sd, {})
        ranked = sorted(feats, key=lambda x: tv.get(x, 0.0))
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        hi = ranked[len(ranked) - keep:]
        if args.top_n and len(hi) > args.top_n:
            hi = hi[-args.top_n:]
        return {c: px[c][sd][1] for c in hi if c in px and sd in px[c]}

    # 逐日净值：**持仓股数固定**的市值记账。
    # 🔴 不能用「日度收益累积」：那等于假设每天免费再平衡（换掉成分权重），
    # 与实际「每 STEP 日调一次仓」不符 —— 实测会算出净值 1.69 / 年化 +19.98%，
    # 而批次口径是 1.148 / +5.06%，多出来的全是日度再平衡的隐含交易。
    # 正确做法：建仓时按当日收盘价定股数，之后股数不动，只按价格重估。
    # 同时跑两份：kept（策略）与 floor（同池等权，不做排除）—— 用来判断回撤是
    # 市场带来的还是策略自己放大的。这是「−48% 到底该不该算策略的锅」的直接答案。
    slots: list[dict | None] = [None] * N_SLOTS
    fslots: list[dict | None] = [None] * N_SLOTS
    weight = 1.0 / N_SLOTS
    cash = 1.0                   # 未投入现金（kept）
    fcash = 1.0                  # 未投入现金（floor）
    nav_series: list[tuple[str, float]] = []
    fnav_series: list[tuple[str, float]] = []
    phase_base = idx[all_dates[0]]

    for di, d in enumerate(all_dates):
        # 1) 到期槽位：按当日价卖出，扣往返成本，转回现金（kept 与 floor 同步）
        # 🔴 缺数据日回退到最后已知价（缺失日按 0 估值会把 NAV 砸塌 ——
        # 2026-12-04 runner 残缺日实测 −99.97% 假回撤）。停牌/缺数≠归零。
        for si in range(N_SLOTS):
            sl = slots[si]
            if sl and di >= sl["expire"]:
                proceeds = 0.0
                for c, sh in sl["shares"].items():
                    cur = px[c].get(d)
                    proceeds += sh * (cur[1] if cur else sl["last"][c])
                cash += proceeds * (1 - args.cost)
                slots[si] = None
            fs = fslots[si]
            if fs and di >= fs["expire"]:
                fpro = 0.0
                for c, sh in fs["shares"].items():
                    cur = px[c].get(d)
                    fpro += sh * (cur[1] if cur else fs["last"][c])
                fcash += fpro * (1 - args.cost)
                fslots[si] = None

        # 2) 建新仓：额度 = 当前**总资产**的 25%（不是固定的 0.25）。
        # 🔴 用固定 0.25 会在净值<1 时隐含加杠杆、净值>1 时隐含减仓，
        # 实测把年化从 5.06% 抬到 13.05% —— 那不是策略收益，是仓位漂移。
        if (di - phase_base) % STEP == 0 and di >= 1:
            total_now = cash
            for sl0 in slots:
                if sl0:
                    for c0, sh0 in sl0["shares"].items():
                        cur0 = px[c0].get(d)
                        total_now += sh0 * (cur0[1] if cur0 else sl0["last"][c0])
            budget = min(cash, weight * total_now)
            for si in range(N_SLOTS):
                if slots[si] is None and budget > 0:
                    pool = build_pool(d)
                    if pool:
                        per = budget / len(pool)
                        shares = {c: per / pr for c, pr in pool.items() if pr > 0}
                        if shares:
                            slots[si] = {"shares": shares, "expire": di + H,
                                     "last": {c: px[c][d][1] for c in shares}}
                            cash -= per * len(shares)
                    # floor：同池全部票等权（不剔除）
                    fpool = build_pool_all(d)
                    if fpool:
                        ftot = fcash
                        for fs0 in fslots:
                            if fs0:
                                for c0, sh0 in fs0["shares"].items():
                                    cur0 = px[c0].get(d)
                                    ftot += sh0 * (cur0[1] if cur0 else fs0["last"][c0])
                        fbudget = min(fcash, weight * ftot)
                        if fbudget > 0:
                            fper = fbudget / len(fpool)
                            fsh = {c: fper / pr for c, pr in fpool.items() if pr > 0}
                            if fsh:
                                fslots[si] = {"shares": fsh, "expire": di + H,
                                              "last": {c: px[c][d][1] for c in fsh}}
                                fcash -= fper * len(fsh)
                    break

        # 3) 每日重估（股数固定，不看权重漂移）
        # 🔴 缺数据日回退最后已知价（同到期结算口径）；停牌/缺数≠归零
        mtm = cash
        for sl in slots:
            if not sl:
                continue
            for c, sh in sl["shares"].items():
                cur = px[c].get(d)
                mtm += sh * (cur[1] if cur else sl["last"][c])
        nav_series.append((d, mtm))

        fmtm = fcash
        for fs in fslots:
            if not fs:
                continue
            for c, sh in fs["shares"].items():
                cur = px[c].get(d)
                fmtm += sh * (cur[1] if cur else fs["last"][c])
        fnav_series.append((d, fmtm))

    if not nav_series:
        print("无数据", file=sys.stderr)
        return 1

    peak = nav_series[0][1]
    mdd = 0.0
    mdd_date = nav_series[0][0]
    for d, v in nav_series:
        if v > peak:
            peak = v
        dd = v / peak - 1
        if dd < mdd:
            mdd, mdd_date = dd, d

    first, last = nav_series[0][1], nav_series[-1][1]
    years = len(nav_series) / 252
    cagr = (last / first) ** (1 / years) - 1 if years > 0 and last > 0 else 0.0

    fpeak = fnav_series[0][1]
    fmdd = 0.0
    for _d, v in fnav_series:
        fpeak = max(fpeak, v)
        fmdd = min(fmdd, v / fpeak - 1)
    f_first, f_last = fnav_series[0][1], fnav_series[-1][1]
    f_cagr = (f_last / f_first) ** (1 / years) - 1 if years > 0 and f_last > 0 else 0.0

    print("=== 逐日重估（真实回撤）===")
    print(f"  交易日数: {len(nav_series)}（{nav_series[0][0]} ~ {nav_series[-1][0]}）")
    print(f"  净值: {first:.4f} → {last:.4f}")
    print(f"  年化: {cagr*100:+.2f}%")
    print(f"  🔴 真实最大回撤: {mdd*100:.2f}%（谷底 {mdd_date}）")
    print(f"  floor（同池等权不做排除）: 净值 {f_first:.4f} → {f_last:.4f}  "
          f"年化 {f_cagr*100:+.2f}%  真实 MDD {fmdd*100:.2f}%")
    print("  注：批次结算口径此前报 −31.87%，两者差异 = 持仓中途波动。")

    # 逐年分解：剔除的 α 在哪些年份兑现（危机防御型假设的直接检验）
    # 逐年净值对（kept, floor）年末值
    yk: dict[str, float] = {}
    yf: dict[str, float] = {}
    for (d, v) in nav_series:
        yk[d[:4]] = v
    for (d, v) in fnav_series:
        yf[d[:4]] = v
    print("\n  逐年（kept 年末净值 / floor 年末净值 / 剔除贡献）：")
    prev_k, prev_f = 1.0, 1.0
    rows_y = []
    for y in sorted(set(list(yk)) & set(list(yf))):
        rk = yk[y] / prev_k - 1
        rf = yf[y] / prev_f - 1
        prev_k, prev_f = yk[y], yf[y]
        rows_y.append((y, rk, rf, rk - rf))
        print(f"    {y}: kept {rk*100:+6.2f}%  floor {rf*100:+6.2f}%  "
              f"α {((rk-rf)*100):+5.2f}pp")
    n_pos = sum(1 for _, _, _, a in rows_y if a > 0)
    print(f"    ⇒ {n_pos}/{len(rows_y)} 年剔除为正；危机年（2015/2018/2024）"
          f"α: " + ", ".join(f"{y} {a*100:+.2f}pp" for y, _, _, a in rows_y
                            if y in ("2015", "2018", "2024")))
    print(f"  ⇒ 回撤归因：策略 {mdd*100:.2f}% vs floor {fmdd*100:.2f}% "
          f"（差 {(mdd-fmdd)*100:+.2f}pp；接近 0 说明回撤是市场带来的，不是策略放大的）")

    summary = {
        "probe": "exclusion_h20_true_mdd",
        "step": STEP, "horizon": H, "n_slots": N_SLOTS,
        "top_n": args.top_n, "high_pct": args.high_pct,
        "cost_round_trip_pct": args.cost * 100,
        "n_days": len(nav_series),
        "nav_first": round(first, 4), "nav_last": round(last, 4),
        "cagr_pct": round(cagr * 100, 2),
        "true_mdd_pct": round(mdd * 100, 2),
        "mdd_trough_date": mdd_date,
        "batch_settled_mdd_pct": -31.87,
        "floor_nav_last": round(f_last, 4),
        "floor_cagr_pct": round(f_cagr * 100, 2),
        "floor_true_mdd_pct": round(fmdd * 100, 2),
        "mdd_attribution_pp": round((mdd - fmdd) * 100, 2),
    }
    out = Path(args.out) if args.out else HERE / "out_h20_true_mdd.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
