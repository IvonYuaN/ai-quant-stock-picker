#!/usr/bin/env python3
"""下跌段空仓（择时）—— 能不能把「少亏」变成「真赚」？

## 动机

净值表（§2.12）显示：H=10 从 2023-09 全程是 −2.02%，从 2024-09 起是 +23.26%。
25 个百分点的差异全部来自「有没有经历 2023-09~2024-09 那段暴跌」。

如果能在当时就知道「现在是下跌段」并空仓，净值会完全不同。
如果做不到（需要未来信息），那这个策略就是不可交易的。

## 规则（严格无前视）

信号日 t 收盘时，用**截至 t 日已经发生**的数据判断：
    全池过去 LOOKBACK 日等权收益 = mean_i( close[t,i] / close[t-LOOKBACK,i] − 1 )

若该值 < 阈值 ⇒ 下一期不建仓（空仓，收益 0）。
否则正常执行排除过滤器（高流动性档 + top-500 + 剔 10%/10%）。

注意这与之前测过的「跳过牛市」不同：那次剔的是上涨段（结果 t 反而降），
这次剔的是下跌段。两者方向相反。

## 判据

不只看年化。择时最容易骗人的地方是「少交易 → 少亏 → 看着更稳」，
所以同时报：
- 净值 / 年化
- 参与期数占比（空仓多少）
- 空仓期与持仓期的平均 floor 收益（验证空仓期确实更差，否则是误伤）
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
LOOKBACK = 20
THRESHOLDS = [-0.02, -0.04, -0.06, -0.08, -0.10]


def _max_drawdown(nav: list[float]) -> float:
    peak = nav[0]
    mdd = 0.0
    for v in nav:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="")
    ap.add_argument("--symbols-file", default="")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--high-pct", type=float, default=HIGH_PCT)
    ap.add_argument("--top-n", type=int, default=TOP_N)
    ap.add_argument("--step", type=int, default=5)
    ap.add_argument("--horizon", type=int, default=10)
    ap.add_argument("--lookback", type=int, default=LOOKBACK)
    ap.add_argument("--cost", type=float, default=COST_ROUND_TRIP)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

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

    STEP, H, LB = args.step, args.horizon, args.lookback
    print(f"股票池: {len(codes)} 只 | STEP={STEP} H={H} lookback={LB} 成本={args.cost*100:.2f}%")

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

    # 信号日特征 + 池子 + 市场状态
    pools: dict[str, dict[str, tuple[float, float]]] = {}
    market_state: dict[str, float] = {}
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

        # 市场状态：过去 LB 日全池等权收益（只用截至 sd 的已发生数据）
        if j >= LB:
            base_d = all_dates[j - LB]
            rets = []
            for code, m in by_code.items():
                a, b = m.get(base_d), m.get(sd)
                if a and b and a[1] > 0 and b[1] > 0:
                    rets.append(b[1] / a[1] - 1)
            if len(rets) >= 100:
                market_state[sd] = sum(rets) / len(rets)

    print(f"可用信号日: {len(pools)}，其中有市场状态 {len(market_state)}\n")

    def run(threshold: float | None) -> dict:
        """threshold=None 表示不择时。"""
        nav = 1.0
        nav_floor = 1.0
        series = [1.0]
        used = 0
        skipped = 0
        skipped_floor = []
        used_floor = []
        roll = STEP / H

        for sd in sorted(pools):
            j = date_idx[sd]
            if j + H >= len(all_dates):
                continue
            # 固定相位：保证可复算
            if (j - date_idx[all_dates[0]]) % STEP != 0:
                continue

            if threshold is not None:
                ms = market_state.get(sd)
                if ms is None:
                    continue
                if ms < threshold:
                    skipped += 1
                    td = all_dates[j + H]
                    pool = pools[sd]
                    fr = [by_code[c][td][1] / by_code[c][sd][1] - 1
                          for c in pool
                          if c in by_code and sd in by_code[c] and td in by_code[c]]
                    if fr:
                        skipped_floor.append(sum(fr) / len(fr) - args.cost)
                    continue

            td = all_dates[j + H]
            pool = pools[sd]
            fwd = {}
            for c in pool:
                cur, end = by_code[c].get(sd), by_code[c].get(td)
                if cur and end and end[1] > 0:
                    fwd[c] = end[1] / cur[1] - 1
            if len(fwd) < 20:
                continue
            m = len(fwd)
            k = max(1, m // 10)
            s_on = sorted(fwd, key=lambda x: pool[x][0])
            s_in = sorted(fwd, key=lambda x: pool[x][1])
            exc = set(s_on[:k]) | set(s_in[-k:])
            kept = [c for c in fwd if c not in exc]
            if not kept:
                continue
            kr = sum(fwd[c] for c in kept) / len(kept) - args.cost
            fr = sum(fwd[c] for c in fwd) / m - args.cost
            used += 1
            used_floor.append(fr)
            nav *= (1 + kr * roll)
            nav_floor *= (1 + fr * roll)
            series.append(nav)

        total = used + skipped
        years = max(total, 1) * STEP / 252
        cagr = nav ** (1 / years) - 1 if years > 0 and nav > 0 else 0
        cagr_f = nav_floor ** (1 / years) - 1 if years > 0 and nav_floor > 0 else 0
        return {
            "threshold": threshold,
            "n_used": used, "n_skipped": skipped,
            "participation_pct": round(used / max(1, total) * 100, 1),
            "final_nav": round(nav, 4),
            "final_nav_floor": round(nav_floor, 4),
            "cagr_pct": round(cagr * 100, 2),
            "cagr_floor_pct": round(cagr_f * 100, 2),
            "max_drawdown_pct": round(_max_drawdown(series) * 100, 2),
            "skipped_floor_mean_pct": (round(sum(skipped_floor) / len(skipped_floor) * 100, 4)
                                       if skipped_floor else None),
            "used_floor_mean_pct": (round(sum(used_floor) / len(used_floor) * 100, 4)
                                    if used_floor else None),
        }

    base = run(None)
    print(f"【不择时】期数={base['n_used']}  净值={base['final_nav']}  "
          f"年化={base['cagr_pct']:+.2f}%  MDD={base['max_drawdown_pct']:.2f}%")
    print(f"\n{'阈值':>8} {'参与%':>7} {'空仓期':>6} {'净值':>7} {'年化':>8} {'MDD':>8} "
          f"{'空仓期floor均值':>16} {'持仓期floor均值':>16}")
    rows = [base]
    for th in THRESHOLDS:
        r = run(th)
        rows.append(r)
        print(f"{th*100:>7.0f}% {r['participation_pct']:>7.1f} {r['n_skipped']:>6} "
              f"{r['final_nav']:>7.3f} {r['cagr_pct']:>+7.2f}% {r['max_drawdown_pct']:>7.2f}% "
              f"{(r['skipped_floor_mean_pct'] if r['skipped_floor_mean_pct'] is not None else 0):>15.4f}% "
              f"{(r['used_floor_mean_pct'] if r['used_floor_mean_pct'] is not None else 0):>15.4f}%")

    print("\n🔴 验伪：空仓期的 floor 均值必须显著低于持仓期，否则是误伤（白少赚）。")
    best = max(rows[1:], key=lambda r: r["cagr_pct"]) if len(rows) > 1 else None
    if best:
        sf = best["skipped_floor_mean_pct"]
        uf = best["used_floor_mean_pct"]
        if sf is not None and uf is not None and sf < uf:
            print(f"  ✅ 最优阈值 {best['threshold']*100:.0f}%：空仓期 floor {sf:+.4f}% "
                  f"< 持仓期 {uf:+.4f}% ⇒ 确实避开了差行情")
        else:
            print("  ❌ 空仓期不比持仓期差 ⇒ 择时在误伤，不是识别")

    summary = {
        "probe": "exclusion_h10_timing",
        "step": STEP, "horizon": H, "lookback": LB,
        "high_pct": args.high_pct, "top_n": args.top_n,
        "cost_round_trip_pct": args.cost * 100,
        "window": f"{args.start}~{args.end}",
        "note": "阈值 = 过去 lookback 日全池等权收益的下限；低于它就空仓",
        "baseline": base,
        "with_timing": [r for r in rows[1:]],
    }
    out = Path(args.out) if args.out else HERE / "out_h10_timing.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
