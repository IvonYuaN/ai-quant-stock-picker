#!/usr/bin/env python3
"""sleeve 组合分析 —— overnight(H=1) 与 H=20 的相关性，以及组合能否降回撤。

## 动机

H=20 形态全程 +5.06%/年但 MDD −31.87%（且低估），单看风险收益比不吸引人。
两个 sleeve 信号相同、持有期差 20 倍，机制不同：
- overnight(H=1)：吃「T 收 → T+1 开」的隔夜跳空修复
- H=20：吃「20 日漂移」

如果两者收益相关性不高，等权组合能在不明显牺牲年化的前提下压低回撤。

## 口径

两者都在**同一批信号日**（每 STEP=5 日）上决策，所以逐期收益可以直接配对。
- overnight 每期：T 收盘买 → T+1 开盘卖，只占 1/5 资金（其余时间空转）
- H=20 每期：T 收盘买 → T+20 收盘卖，稳态占满资金（4 批叠加，每批 1/4）

组合按「每期各投一半决策额度」：r_comb = 0.5 × r_overnight × w1 + 0.5 × r_h20 × w2
其中 w1/w2 按各自资金利用率折算，否则 comparison 不公平（overnight 只投 1/5 时间）。

## 判据

组合优于单 H=20 的条件：年化不明显下降（≥ 90%）且 MDD 明显改善（≤ 85%）。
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
H_LONG = 20


def _corr(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n < 3:
        return 0.0
    a, b = a[:n], b[:n]
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (n - 1)
    va = sum((x - ma) ** 2 for x in a) / (n - 1)
    vb = sum((y - mb) ** 2 for y in b) / (n - 1)
    return cov / (va * vb) ** 0.5 if va > 1e-12 and vb > 1e-12 else 0.0


def _max_drawdown(nav: list[float]) -> float:
    peak = nav[0]
    mdd = 0.0
    for v in nav:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd


def _stats(period_returns: list[float], years: float) -> dict:
    nav = 1.0
    series = [1.0]
    for r in period_returns:
        nav *= (1 + r)
        series.append(nav)
    cagr = nav ** (1 / years) - 1 if years > 0 and nav > 0 else 0.0
    return {"nav": nav, "cagr": cagr, "mdd": _max_drawdown(series)}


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
    print(f"股票池 {len(codes)} 只 | STEP={STEP} 成本={args.cost*100:.2f}%")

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
        if o and c and float(o) > 0 and float(c) > 0:
            by_code[code][date] = (float(o), float(c), float(v) * float(c) if v else 0.0)

    all_dates = sorted({d for m in by_code.values() for d in m})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日\n")

    pools: dict[str, dict[str, tuple[float, float]]] = {}
    for sd in all_dates:
        j = date_idx[sd]
        if j == 0:
            continue
        prev_d = all_dates[j - 1]
        feats = {}
        for code, m in by_code.items():
            cur, prev = m.get(sd), m.get(prev_d)
            if not cur or not prev:
                continue
            o, c, turn = cur
            pc = prev[1]
            if pc <= 0 or c <= 0:
                continue
            on, idr = o / pc - 1, c / o - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            feats[code] = (on, idr, turn)
        if len(feats) < 300:
            continue
        ranked = sorted(feats, key=lambda x: feats[x][2])
        keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
        high = ranked[len(ranked) - keep:]
        if args.top_n and len(high) > args.top_n:
            high = high[-args.top_n:]
        pools[sd] = {c: (feats[c][0], feats[c][1]) for c in high}

    phase_base = date_idx[all_dates[0]]
    common_dates = []
    r_on: list[float] = []
    r_long: list[float] = []

    for sd in sorted(pools):
        j = date_idx[sd]
        if (j - phase_base) % STEP != 0:
            continue
        if j + H_LONG >= len(all_dates) or j + 1 >= len(all_dates):
            continue
        pool = pools[sd]
        d1, dL = all_dates[j + 1], all_dates[j + H_LONG]

        # overnight：T 收盘 → T+1 开盘
        on_rets = []
        for c in pool:
            cur, nxt = by_code[c].get(sd), by_code[c].get(d1)
            if cur and nxt and cur[1] > 0 and nxt[0] > 0:
                on_rets.append(nxt[0] / cur[1] - 1)
        # 20 日：T 收盘 → T+20 收盘
        lg_rets = []
        for c in pool:
            cur, endp = by_code[c].get(sd), by_code[c].get(dL)
            if cur and endp and cur[1] > 0 and endp[1] > 0:
                lg_rets.append(endp[1] / cur[1] - 1)

        if len(on_rets) < 20 or len(lg_rets) < 20:
            continue

        # 分别对 overnight 和 long 做排除（用同一批票的 on/idr 排序）
        m = len(pool)
        k = max(1, m // 10)
        s_on = sorted(pool, key=lambda x: pool[x][0])
        s_in = sorted(pool, key=lambda x: pool[x][1])
        exc = set(s_on[:k]) | set(s_in[-k:])
        kept = set(pool) - exc

        on_kept = [nxt / by_code[c][sd][1] - 1 for c in kept
                   if (nxt := (by_code[c].get(d1) or (0, 0, 0))[0]) and by_code[c][sd][1] > 0]
        lg_kept = [by_code[c][dL][1] / by_code[c][sd][1] - 1 for c in kept
                   if c in by_code and dL in by_code[c] and by_code[c][sd][1] > 0]

        if not on_kept or not lg_kept:
            continue
        r_on.append(sum(on_kept) / len(on_kept) - args.cost)
        r_long.append(sum(lg_kept) / len(lg_kept) - args.cost)
        common_dates.append(sd)

    n = len(r_on)
    if n < 10:
        print("样本不足", file=sys.stderr)
        return 1

    years = n * STEP / 252
    print(f"对齐期数: {n}（{common_dates[0]} ~ {common_dates[-1]}，{years:.2f} 年）")
    print(f"相关性（逐期）: {_corr(r_on, r_long):+.3f}\n")

    # 资金利用率：overnight 每期只投 1 天，占 STEP 天的 1/5
    # ⇒ 组合里给 overnight 50% 额度时，它实际只占用 50%×1/5 = 10% 资金
    # 为公平比较「同样的钱」，把 overnight 的每期收益按 1/STEP 折算，long 按 1/roll
    st_long = _stats([r * (STEP / H_LONG) for r in r_long], years)  # 组合权重按批
    st_on = _stats([r * (1 / STEP) for r in r_on], years)
    comb = [0.5 * r_on[i] * (1 / STEP) + 0.5 * r_long[i] * (STEP / H_LONG)
            for i in range(n)]
    st_comb = _stats(comb, years)

    rows = [
        ("H=1 overnight", st_on),
        (f"H={H_LONG}", st_long),
        ("50/50 组合", st_comb),
    ]
    print(f"{'形态':<16}{'净值':>8}{'年化':>9}{'MDD':>9}")
    for lb, st in rows:
        print(f"{lb:<16}{st['nav']:>8.3f}{st['cagr']*100:>+8.2f}%{st['mdd']*100:>8.2f}%")

    cagr_ok = st_comb["cagr"] >= st_long["cagr"] * 0.9
    mdd_ok = st_comb["mdd"] >= st_long["mdd"] * 0.85
    print()
    if cagr_ok and mdd_ok:
        print("✅ 组合优于单 H=20：年化保住 90%+，回撤改善 15%+")
    else:
        reasons = []
        if not cagr_ok:
            reasons.append(f"年化掉到 {st_comb['cagr']/max(1e-9, st_long['cagr'])*100:.0f}%")
        if not mdd_ok:
            reasons.append(f"回撤只改善到 {st_comb['mdd']/max(1e-9, st_long['mdd'])*100:.0f}%")
        print(f"❌ 组合不划算：{'；'.join(reasons)}")

    summary = {
        "probe": "exclusion_sleeve_combo",
        "step": STEP, "horizon_long": H_LONG,
        "n_periods": n, "years": round(years, 2),
        "corr": round(_corr(r_on, r_long), 4),
        "forms": {lb: {"nav": round(st["nav"], 4), "cagr_pct": round(st["cagr"]*100, 2),
                       "mdd_pct": round(st["mdd"]*100, 2)} for lb, st in rows},
        "verdict": "COMBO_BETTER" if (cagr_ok and mdd_ok) else "COMBO_NOT_WORTH",
    }
    out = Path(args.out) if args.out else HERE / "out_sleeve_combo.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
