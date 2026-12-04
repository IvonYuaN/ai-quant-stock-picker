#!/usr/bin/env python3
"""H=10 排除过滤器稳健性 —— 分板块 + 成本敏感性。

补完验证链最后两项（walk-forward / β归因 / 安慰剂已过）：
1. 分板块：主板（60/00 非三创科）/ 创业板（300）/ 科创板（688/689）
   —— H=5 时主板 t=6.20、创业板 4.93、科创 0.65（结构性效应）。H=10 是否同形？
2. 成本敏感性：往返 0.15% / 0.30% / 0.50% / 0.80%
   —— H=10 是 5 日调仓 10 日持有，换手低于 overnight，看成本吃掉多少。

口径：STEP=5, H=10, close-to-close。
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

MAX_JUMP = 0.105
STEP = 5
H = 10
COSTS = [0.0015, 0.0030, 0.0050, 0.0080]


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def board_of(code: str) -> str:
    """板块分类（只用代码前缀，不读外部映射）。"""
    num = code.split(".")[0]
    if num.startswith(("688", "689")):
        return "star"
    if num.startswith("300"):
        return "chinext"
    if num.startswith(("60", "00")):
        return "main"
    return "other"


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
    ap.add_argument("--out", default="", help="输出 JSON 路径")
    args = ap.parse_args(argv)
    H = args.horizon  # noqa: F841  (global 已在函数头声明)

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

    print(f"股票池: {len(codes)} 只")

    all_rows = []
    for i in range(0, len(codes), 500):
        batch = codes[i:i + 500]
        ph = ",".join("?" * len(batch))
        conn = sqlite3.connect(db_path)
        all_rows.extend(conn.execute(
            f"SELECT ts_code, trade_date, open_qfq, close_qfq FROM daily_qfq "
            f"WHERE ts_code IN ({ph}) AND trade_date >= ? AND trade_date <= ? "
            f"ORDER BY ts_code, trade_date",
            batch + [args.start, args.end]).fetchall())
        conn.close()

    by_code: dict[str, list] = defaultdict(list)
    for code, date, o, c in all_rows:
        if o and c and o > 0 and c > 0:
            by_code[code].append((date, float(o), float(c)))

    all_dates = sorted({d for v in by_code.values() for d, _, _ in v})
    date_idx = {d: i for i, d in enumerate(all_dates)}
    print(f"交易日历: {len(all_dates)} 日")

    stock_rets: dict[tuple[str, str], tuple[float, float]] = {}
    for code, series in by_code.items():
        for i in range(1, len(series)):
            d0, o0, c0 = series[i - 1]
            d1, o1, c1 = series[i]
            i0, i1 = date_idx.get(d0), date_idx.get(d1)
            if i0 is None or i1 is None or i1 != i0 + 1:
                continue
            on = o1 / c0 - 1
            idr = c1 / o1 - 1
            if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
                continue
            stock_rets[(code, d1)] = (on, idr)

    by_date: dict[str, dict[str, tuple[float, float]]] = defaultdict(dict)
    for (code, d), rets in stock_rets.items():
        by_date[d][code] = rets

    # 每个信号日的 (code -> raw fwd return，未扣成本)
    signal_days: list[tuple[dict[str, tuple[float, float]], dict[str, float]]] = []
    for i in range(0, len(all_dates) - H - 1, STEP):
        sd = all_dates[i]
        day_stocks = by_date.get(sd, {})
        if len(day_stocks) < 100:
            continue
        fwd: dict[str, float] = {}
        for code in day_stocks:
            series = by_code[code]
            for j in range(len(series)):
                if series[j][0] == sd:
                    if j + H < len(series):
                        c0, c1 = series[j][2], series[j + H][2]
                        if c0 > 0 and c1 > 0:
                            fwd[code] = c1 / c0 - 1
                    break
        if fwd:
            signal_days.append((day_stocks, fwd))

    print(f"可用信号日: {len(signal_days)}\n")

    def run_subset(boards: set[str] | None, cost: float) -> dict:
        excess = []
        for day_stocks, fwd in signal_days:
            pool = [c for c in fwd if c in day_stocks
                    and (boards is None or board_of(c) in boards)]
            if args.top_n and len(pool) > args.top_n:
                pool = sorted(pool, key=lambda x: day_stocks[x][1], reverse=True)[:args.top_n]
            if len(pool) < 30:
                continue
            n = len(pool)
            k = max(1, n // 10)
            s_on = sorted(pool, key=lambda c: day_stocks[c][0])
            s_in = sorted(pool, key=lambda c: day_stocks[c][1])
            exclude = set(s_on[:k]) | set(s_in[-k:])
            kept = [c for c in pool if c not in exclude]
            if not kept:
                continue
            all_mean = sum(fwd[c] for c in pool) / n - cost
            kept_mean = sum(fwd[c] for c in kept) / len(kept) - cost
            excess.append(kept_mean - all_mean)
        if not excess:
            return {"error": "no data"}
        m = sum(excess) / len(excess)
        t, _, n = _tstat(excess)
        return {
            "n_days": n,
            "mean_excess_pct": round(m * 100, 4),
            "t": round(t, 2) if t else None,
            "annual_excess_pct": round(m * 100 * 252 / H, 2),
            "pass": bool(m > 0 and t is not None and t >= 2.0),
        }

    # 1. 分板块（固定成本 0.15%）
    print("=== 分板块（成本 0.15%）===")
    board_results = {}
    for name, boards in [
        ("all", None),
        ("main", {"main"}),
        ("chinext", {"chinext"}),
        ("star", {"star"}),
    ]:
        r = run_subset(boards, COSTS[0])
        board_results[name] = r
        if "error" in r:
            print(f"  {name}: no data")
        else:
            print(f"  {name}: n={r['n_days']}  mean={r['mean_excess_pct']:+.4f}%  "
                  f"t={r['t']}  年化={r['annual_excess_pct']:+.2f}%  "
                  f"{'✅' if r['pass'] else '❌'}")

    # 2. 成本敏感性（全池）
    print("\n=== 成本敏感性（全池）===")
    cost_results = {}
    for c in COSTS:
        r = run_subset(None, c)
        cost_results[f"{c*100:.2f}%"] = r
        if "error" in r:
            print(f"  {c*100:.2f}%: no data")
        else:
            # 超额是 kept−floor，成本对两边同时扣，所以超额本身对成本免疫；
            # 真正要报的是 **kept 绝对收益** 扣成本后是否为负。
            print(f"  {c*100:.2f}%: mean_excess={r['mean_excess_pct']:+.4f}%  "
                  f"t={r['t']}  {'✅' if r['pass'] else '❌'}")

    # 3. kept 绝对收益 vs 成本（关键：超额对成本免疫，但绝对收益不免疫）
    print("\n=== kept 绝对收益扣成本后（这才是钱）===")
    abs_results = {}
    for c in COSTS:
        kept_abs = []
        floor_abs = []
        for day_stocks, fwd in signal_days:
            pool = [x for x in fwd if x in day_stocks]
            if len(pool) < 100:
                continue
            n = len(pool)
            k = max(1, n // 10)
            s_on = sorted(pool, key=lambda x: day_stocks[x][0])
            s_in = sorted(pool, key=lambda x: day_stocks[x][1])
            exclude = set(s_on[:k]) | set(s_in[-k:])
            kept = [x for x in pool if x not in exclude]
            if not kept:
                continue
            kept_abs.append(sum(fwd[x] for x in kept) / len(kept) - c)
            floor_abs.append(sum(fwd[x] for x in pool) / n - c)
        km = sum(kept_abs) / len(kept_abs)
        fm = sum(floor_abs) / len(floor_abs)
        kt, _, _ = _tstat(kept_abs)
        abs_results[f"{c*100:.2f}%"] = {
            "kept_abs_pct": round(km * 100, 4),
            "floor_abs_pct": round(fm * 100, 4),
            "kept_t": round(kt, 2) if kt else None,
            "kept_annual_pct": round(km * 100 * 252 / H, 2),
        }
        print(f"  {c*100:.2f}%: kept={km*100:+.4f}%/期 (年化{km*100*252/H:+.2f}%)  "
              f"floor={fm*100:+.4f}%/期  t={kt:.2f}" if kt else
              f"  {c*100:.2f}%: kept={km*100:+.4f}%/期  floor={fm*100:+.4f}%/期")

    summary = {
        "probe": "exclusion_h10_robustness",
        "step": STEP,
        "horizon": H,
        "window": f"{args.start}~{args.end}",
        "board_results": board_results,
        "cost_sensitivity": cost_results,
        "absolute_returns": abs_results,
    }
    out_path = Path(args.out) if args.out else HERE / "out_h10_robustness.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
