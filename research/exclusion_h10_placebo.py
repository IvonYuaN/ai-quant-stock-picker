#!/usr/bin/env python3
"""H=10 排除过滤器安慰剂检验 —— 随机剔除同样数量的票，看 t 值是否也高。

逻辑：排除过滤器剔 overnight 最差 10% + intraday 最强 10%（共 ~18%）。
安慰剂随机剔同样比例的票。如果随机剔除也能给出 t≥2 的超额，那「信号」就是
噪声 —— 因为任何随机子集都会比全池略好或略差，关键看**分布**。

判据：真信号 t 必须落在安慰剂 t 分布的极端尾部（p < 0.05）。

口径与 exclusion_walkforward_h10.py 一致：STEP=5, H=10, close-to-close。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
STEP = 5
H = 10
N_PLACEBO = 50  # 安慰剂重复次数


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
    ap.add_argument("--db", default="", help="SQLite 行情库路径")
    ap.add_argument("--symbols-file", default="", help="股票池文件")
    ap.add_argument("--start", default="20230910")
    ap.add_argument("--end", default="20260909")
    ap.add_argument("--horizon", type=int, default=10, help="持有期（默认 10）")
    ap.add_argument("--top-n", type=int, default=0,
                    help="按成交额截断前 N 只（0=不截断）。H=20 形态需配 500")
    ap.add_argument("--high-pct", type=float, default=33.3,
                    help="底池取成交额前百分之几（0=全池）")
    ap.add_argument("--n-placebo", type=int, default=N_PLACEBO)
    ap.add_argument("--seed", type=int, default=20261204)
    ap.add_argument("--out", default="", help="输出 JSON 路径")
    args = ap.parse_args(argv)
    global H
    H = args.horizon

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    sym_file = args.symbols_file
    if sym_file and Path(sym_file).exists():
        codes = [line.strip() for line in Path(sym_file).read_text().splitlines() if line.strip()]
    else:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code").fetchall()
        conn.close()
        codes = [r[0] for r in rows]

    print(f"股票池: {len(codes)} 只, 窗口 {args.start} ~ {args.end}")

    all_rows = []
    batch_size = 500
    for i in range(0, len(codes), batch_size):
        batch = codes[i:i + batch_size]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        batch_rows = conn.execute(
            f"SELECT ts_code, trade_date, open_qfq, close_qfq, volume FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall()
        conn.close()
        all_rows.extend(batch_rows)

    by_code: dict[str, list] = defaultdict(list)
    turnover_by_date: dict[str, dict[str, float]] = defaultdict(dict)
    for code, date, o, c, v in all_rows:
        if o and c and o > 0 and c > 0:
            by_code[code].append((date, float(o), float(c)))
            if v:
                turnover_by_date[date][code] = float(v) * float(c)

    all_dates = sorted({d for v in by_code.values() for d, _, _ in v})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    stock_rets: dict[tuple[str, str], tuple[float, float]] = {}
    for code, series in by_code.items():
        for i in range(1, len(series)):
            d0, o0, c0 = series[i - 1]
            d1, o1, c1 = series[i]
            idx0 = date_idx.get(d0)
            idx1 = date_idx.get(d1)
            if idx0 is None or idx1 is None or idx1 != idx0 + 1:
                continue
            overnight = o1 / c0 - 1
            intraday = c1 / o1 - 1
            if abs(overnight) > MAX_JUMP or abs(intraday) > MAX_JUMP:
                continue
            stock_rets[(code, d1)] = (overnight, intraday)

    print(f"有效 overnight/intraday: {len(stock_rets)} 票日")

    # 预计算每个信号日的全池收益与可选池，避免重复 IO
    # 🔴 day_stocks 必须在这里一次性建好并随 signal_days 保存：
    # 旧写法在**每次安慰剂重复**里遍历全部 3.4M 条 stock_rets 做过滤，
    # 50 次 × 129 天 × 3.4M = 无法跑完的量级（估算 >10 小时）。
    signal_days: list[tuple[str, dict[str, tuple[float, float]], dict[str, float]]] = []
    # 先按日期分组一次
    by_date: dict[str, dict[str, tuple[float, float]]] = defaultdict(dict)
    for (code, d), rets in stock_rets.items():
        by_date[d][code] = rets

    # 底池：高流动性档（按当日成交额）+ 可选 top-N 截断。
    # turnover 用 volume×close 近似（amount 列全 NULL）。
    for i in range(0, len(all_dates) - H - 1, STEP):
        signal_date = all_dates[i]
        day_stocks = dict(by_date.get(signal_date, {}))
        if len(day_stocks) < 100:
            continue
        if args.high_pct > 0:
            turns = turnover_by_date.get(signal_date, {})
            ranked = sorted(day_stocks, key=lambda c: turns.get(c, 0.0))
            keep = max(1, int(round(len(ranked) * args.high_pct / 100.0)))
            pool_hi = set(ranked[len(ranked) - keep:])
            day_stocks = {c: r for c, r in day_stocks.items() if c in pool_hi}
            if args.top_n and len(day_stocks) > args.top_n:
                top = sorted(day_stocks, key=lambda c: turns.get(c, 0.0),
                             reverse=True)[: args.top_n]
                day_stocks = {c: day_stocks[c] for c in top}
        if len(day_stocks) < 50:
            continue
        fwd: dict[str, float] = {}
        for code in day_stocks:
            series = by_code[code]
            for j in range(len(series)):
                if series[j][0] == signal_date:
                    if j + H < len(series):
                        c0 = series[j][2]
                        c1 = series[j + H][2]
                        if c0 > 0 and c1 > 0:
                            fwd[code] = c1 / c0 - 1 - COST_ROUND_TRIP
                    break
        if fwd:
            signal_days.append((signal_date, day_stocks, fwd))

    print(f"可用信号日: {len(signal_days)}")

    def run_strategy(day_stocks: dict, fwd: dict[str, float], mode: str,
                     rng: np.random.Generator | None = None) -> float | None:
        """返回超额（kept 均值 − 全池均值）。"""
        codes_list = [c for c in fwd if c in day_stocks]
        if len(codes_list) < 100:
            return None
        n = len(codes_list)
        k = max(1, n // 10)
        if mode == "signal":
            sorted_on = sorted(codes_list, key=lambda c: day_stocks[c][0])
            sorted_in = sorted(codes_list, key=lambda c: day_stocks[c][1])
            exclude = set(sorted_on[:k]) | set(sorted_in[-k:])
        elif mode == "placebo":
            assert rng is not None
            idx = rng.permutation(n)
            exclude = {codes_list[j] for j in idx[: 2 * k]}
        else:
            exclude = set()
        kept = [c for c in codes_list if c not in exclude]
        if not kept:
            return None
        all_mean = sum(fwd[c] for c in codes_list) / n
        kept_mean = sum(fwd[c] for c in kept) / len(kept)
        return kept_mean - all_mean

    # 真信号
    signal_excess = []
    for _signal_date, day_stocks, fwd in signal_days:
        ex = run_strategy(day_stocks, fwd, "signal")
        if ex is not None:
            signal_excess.append(ex)

    s_mean = sum(signal_excess) / len(signal_excess)
    s_t, s_std, s_n = _tstat(signal_excess)
    print(f"\n真信号: n={s_n}, mean={s_mean*100:+.4f}%/期, t={s_t:.2f}")

    # 安慰剂
    rng = np.random.default_rng(args.seed)
    placebo_ts = []
    placebo_means = []
    for rep in range(args.n_placebo):
        pex = []
        for _signal_date, day_stocks, fwd in signal_days:
            ex = run_strategy(day_stocks, fwd, "placebo", rng)
            if ex is not None:
                pex.append(ex)
        pm = sum(pex) / len(pex)
        pt, _, _ = _tstat(pex)
        placebo_means.append(pm)
        placebo_ts.append(pt)
        if (rep + 1) % 10 == 0:
            print(f"  安慰剂 {rep+1}/{args.n_placebo}: mean={pm*100:+.4f}%, t={pt:.2f}")

    placebo_ts_arr = np.array(placebo_ts)
    p_value = float((placebo_ts_arr >= s_t).sum() + 1) / (len(placebo_ts_arr) + 1)

    print(f"\n安慰剂分布 (n={args.n_placebo}):")
    print(f"  t 均值={placebo_ts_arr.mean():.2f}  标准差={placebo_ts_arr.std():.2f}")
    print(f"  t 范围=[{placebo_ts_arr.min():.2f}, {placebo_ts_arr.max():.2f}]")
    print(f"  真信号 t={s_t:.2f} ⇒ p(安慰剂≥真)={p_value:.4f}")

    verdict = "ALPHA" if p_value < 0.05 else "NOT_SIGNIFICANT"
    print(f"\n判定: {'✅ 信号真实（p<0.05）' if verdict == 'ALPHA' else '❌ 与随机无异'}")

    summary = {
        "probe": "exclusion_h10_placebo",
        "step": STEP,
        "horizon": H,
        "window": f"{args.start}~{args.end}",
        "n_signal_days": len(signal_excess),
        "signal_mean_pct": round(s_mean * 100, 4),
        "signal_t": round(s_t, 2),
        "n_placebo": args.n_placebo,
        "placebo_t_mean": round(float(placebo_ts_arr.mean()), 2),
        "placebo_t_std": round(float(placebo_ts_arr.std()), 2),
        "placebo_t_min": round(float(placebo_ts_arr.min()), 2),
        "placebo_t_max": round(float(placebo_ts_arr.max()), 2),
        "p_value": round(p_value, 4),
        "verdict": verdict,
    }
    out_path = Path(args.out) if args.out else HERE / "out_h10_placebo.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
