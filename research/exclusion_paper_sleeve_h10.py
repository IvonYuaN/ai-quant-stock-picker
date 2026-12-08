#!/usr/bin/env python3
"""排除过滤器 H=10 paper sleeve —— 前向验证基础设施（多日持有版）。

与 exclusion_paper_sleeve.py 的区别：
- overnight sleeve: T 收盘买入 → T+1 开盘卖出（1 日持有，吃隔夜 alpha）
- H=10 sleeve: T 收盘买入 → T+H 收盘卖出（H 日持有，close-to-close 口径）

信号相同：T 日收盘时剔 overnight 最差 10% + intraday 最强 10%，留 80% 等权。
调仓：STEP=5 日间隔。
T+1 合规：T 收盘买，T+H 收盘卖（H≥1 ⇒ 卖出日 ≥ T+1）。

口径与 exclusion_walkforward_h10.py 一致（close-to-close），
验证 H=10 walk-forward（t=4.13, 年化+7.03%）能否前向复现。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "exclusion_sleeve_h10.json"
CST = timezone(timedelta(hours=8))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
STEP = 5          # 调仓间隔（交易日）
H = 10            # 持有期（交易日）
TRACK_START = "2023-09-11"
MIN_POOL_SIZE = 100


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def load_ledger() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    return {"meta": {}, "records": []}


def save_ledger(led: dict) -> None:
    LEDGER.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8")


def _fmt_date(raw: str) -> str:
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"


def daily_track(db_path: str, date_str: str, tier: str = "all",
                top_n: int = 0, no_exclude: bool = False) -> dict | None:
    """记录一个调仓期：T 日信号 → T 日收盘买 → T+H 收盘卖（close-to-close）。

    tier: all / low / mid / high（按 T 日成交额三分位；规则只用当日截面，无未来数据）
    """
    conn = sqlite3.connect(db_path)

    # T 日所有股票的开盘/收盘/成交量（amount 列全 NULL，成交额用 volume×close 近似）
    rows = conn.execute(
        "SELECT ts_code, open, close, volume FROM daily_qfq "
        "WHERE trade_date = ? AND open > 0 AND close > 0",
        (date_str.replace("-", ""),),
    ).fetchall()

    if len(rows) < MIN_POOL_SIZE:
        conn.close()
        return None

    # T-1 收盘（算 overnight）
    prev_rows = conn.execute(
        "SELECT trade_date FROM daily_qfq WHERE trade_date < ? "
        "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 1",
        (date_str.replace("-", ""),),
    ).fetchall()
    if not prev_rows:
        conn.close()
        return None
    prev_date = prev_rows[0][0]

    prev_closes = {}
    for r in conn.execute(
        "SELECT ts_code, close FROM daily_qfq "
        "WHERE trade_date = ? AND close > 0",
        (prev_date,),
    ).fetchall():
        prev_closes[r[0]] = float(r[1])

    # 计算 overnight / intraday / 成交额
    stock_data: dict[str, tuple[float, float]] = {}
    t_closes: dict[str, float] = {}  # T 日收盘价（买入价）
    turnover: dict[str, float] = {}
    for code, o, c, v in rows:
        pc = prev_closes.get(code)
        if not pc or pc <= 0:
            continue
        o = float(o)
        c = float(c)
        on = o / pc - 1
        idr = c / o - 1
        if abs(on) > MAX_JUMP or abs(idr) > MAX_JUMP:
            continue
        stock_data[code] = (on, idr)
        t_closes[code] = c  # T 日收盘价（买入价）
        turnover[code] = float(v) * c if v else 0.0

    if len(stock_data) < MIN_POOL_SIZE:
        conn.close()
        return None

    # 流动性分层（只用当日截面排名，无未来数据）
    if tier != "all":
        ranked = sorted(stock_data, key=lambda x: turnover[x])
        third = len(ranked) // 3
        keep_set = {
            "low": set(ranked[:third]),
            "mid": set(ranked[third: 2 * third]),
            "high": set(ranked[2 * third:]),
        }[tier]
        stock_data = {c: r for c, r in stock_data.items() if c in keep_set}
        if len(stock_data) < MIN_POOL_SIZE:
            conn.close()
            return None

    # 纯选桶模式：跳过剔除，直接全留
    if no_exclude:
        pool = list(stock_data)
        if top_n and len(pool) > top_n:
            pool = pool[: top_n]
        stock_data = {c: stock_data[c] for c in pool}
    # 持仓宽度截断：按成交额降序保留前 top_n（只是截断，不是按打分选优）
    # 🔴 1777 只等权不可执行（每次 1777 笔单）。N=500 的 OOS t=5.98 / 年化 +15.30%
    # 反而优于全档（t=5.86 / +11.10%）—— 见验证报告 2.9 节。
    if top_n and len(stock_data) > top_n:
        ranked_t = sorted(stock_data, key=lambda x: turnover[x], reverse=True)[:top_n]
        stock_data = {c: stock_data[c] for c in ranked_t}

    # 排除法
    sorted_on = sorted(stock_data.items(), key=lambda x: x[1][0])
    sorted_in = sorted(stock_data.items(), key=lambda x: x[1][1])
    n = len(stock_data)
    exclude_on = set(code for code, _ in sorted_on[:max(1, n // 10)])
    exclude_in = set(code for code, _ in sorted_in[-max(1, n // 10):])
    kept = set(stock_data.keys()) - exclude_on - exclude_in

    # T 日收盘价 = 买入价（close-to-close 口径）
    # T+H 收盘价 = 卖出价

    # T+H 日期（卖出日）
    sell_dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT trade_date FROM daily_qfq "
        "WHERE trade_date > ? ORDER BY trade_date LIMIT 1 OFFSET ?",
        (date_str.replace("-", ""), H - 1),
    ).fetchall()]
    if not sell_dates:
        conn.close()
        return None
    sell_date = sell_dates[0]

    # T+H 收盘价（卖出价）
    sell_closes = {}
    for r in conn.execute(
        "SELECT ts_code, close FROM daily_qfq "
        "WHERE trade_date = ? AND close > 0",
        (sell_date,),
    ).fetchall():
        sell_closes[r[0]] = float(r[1])

    conn.close()

    # 篮子收益：T 收盘买入 → T+H 收盘卖出（close-to-close，与 walk-forward 口径一致）
    # T+1 合规：T 收盘买，T+H 收盘卖（H≥1 ⇒ 卖出日 ≥ T+1）
    basket_rets = []
    for code in kept:
        c0 = t_closes.get(code)    # T 日收盘（买入价）
        cH = sell_closes.get(code)  # T+H 日收盘（卖出价）
        if c0 and cH and c0 > 0 and cH > 0:
            basket_rets.append(cH / c0 - 1 - COST_ROUND_TRIP)

    # 全池收益
    floor_rets = []
    for code in stock_data:
        c0 = t_closes.get(code)
        cH = sell_closes.get(code)
        if c0 and cH and c0 > 0 and cH > 0:
            floor_rets.append(cH / c0 - 1 - COST_ROUND_TRIP)

    if not basket_rets or not floor_rets:
        return None

    basket_ret = sum(basket_rets) / len(basket_rets)
    floor_ret = sum(floor_rets) / len(floor_rets)
    excess = basket_ret - floor_ret

    return {
        "date": date_str,
        "signal_date": date_str,
        "entry_date": date_str,           # T 日收盘买入
        "exit_date": _fmt_date(sell_date),  # T+H 日收盘卖出
        "tier": tier,
        "top_n": top_n or None,
        "no_exclude": no_exclude,
        "horizon": H,
        "n_pool": n,
        "n_kept": len(kept),
        "basket_ret_pct": round(basket_ret * 100, 4),
        "floor_ret_pct": round(floor_ret * 100, 4),
        "excess_pct": round(excess * 100, 4),
    }


def summary(records: list[dict]) -> dict:
    if not records:
        return {"error": "no records"}
    baskets = [r["basket_ret_pct"] for r in records]
    excesses = [r["excess_pct"] for r in records]
    n = len(excesses)
    mean_basket = sum(baskets) / n
    mean_excess = sum(excesses) / n

    # 绝对收益（B 篮子）—— beta 策略的核心指标
    if n < 2:
        return {
            "n_records": n,
            "mean_basket_pct": round(mean_basket, 4),
            "annual_basket_pct": round(mean_basket * 252 / H, 2),
            "mean_excess_pct": round(mean_excess, 4),
            "t": None,
            "annual_excess_pct": round(mean_excess * 252 / H, 2),
            "verdict": "INSUFFICIENT",
        }
    std_basket = math.sqrt(sum((x - mean_basket) ** 2 for x in baskets) / (n - 1))
    t_basket = mean_basket / (std_basket / math.sqrt(n)) if std_basket > 1e-9 else None
    annual_basket = mean_basket * (252 / H)  # 🔴 重叠持仓：年化除 H

    std_excess = math.sqrt(sum((x - mean_excess) ** 2 for x in excesses) / (n - 1))
    t = mean_excess / (std_excess / math.sqrt(n)) if std_excess > 1e-9 else None
    annual = mean_excess * (252 / H)  # 🔴 重叠持仓：年化除 H
    ratio = abs(mean_excess / sorted(excesses)[n // 2]) if sorted(excesses)[n // 2] != 0 else float("inf")

    return {
        "n_records": n,
        # 绝对收益（B 篮子）
        "mean_basket_pct": round(mean_basket, 4),
        "std_basket_pct": round(std_basket, 4),
        "t_basket": round(t_basket, 2) if t_basket else None,
        "annual_basket_pct": round(annual_basket, 2),
        # 超额
        "mean_excess_pct": round(mean_excess, 4),
        "std_excess_pct": round(std_excess, 4),
        "t": round(t, 2) if t else None,
        "annual_excess_pct": round(annual, 2),
        "mean_median_ratio": round(ratio, 2),
        "first_date": records[0]["date"],
        "last_date": records[-1]["date"],
        "verdict": "ALPHA" if (mean_excess > 0 and t is not None and t >= 2.0 and ratio <= 1.5) else "INSUFFICIENT",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="", help="SQLite 行情库路径")
    ap.add_argument("--date", default="", help="追踪日期（YYYY-MM-DD）")
    ap.add_argument("--backfill", action="store_true", help="回填历史")
    ap.add_argument("--start", default="", help="回填起始日期")
    ap.add_argument("--end", default="", help="回填结束日期")
    ap.add_argument("--summary", action="store_true", help="只打印累积统计")
    ap.add_argument("--horizon", type=int, default=10,
                    help="持有期。净值回测显示 H=20 是唯一完整三年为正的形态"
                         "（+5.06%/年 vs H=10 的 -2.02%），且对成本不敏感")
    ap.add_argument("--no-exclude", action="store_true",
                    help="只按 --tier 选桶，不剔除隔夜最差/日内最强。"
                         "低流动性方向用：17 年回测显示纯选桶（low tier）年化 +20.9%，"
                         "加剔除反而引入追高偏差")
    ap.add_argument("--top-n", type=int, default=0,
                    help="持仓宽度上限（按成交额降序截断）。500 是 OOS 验证过的最优点")
    ap.add_argument("--tier", default="all", choices=["all", "low", "mid", "high"],
                    help="流动性档（按当日成交额三分位；非 all 时账本自动分流到独立文件）")
    args = ap.parse_args(argv)

    # 账本按 tier 分流：不同档位是不同策略，混在一个账本里统计会串味
    global LEDGER, H
    H = args.horizon
    if args.tier != "all" or args.top_n:
        # horizon=10 是原有默认，不加后缀以保住既有账本；其它档才加 h 标记
        suffix = args.tier + (f"_n{args.top_n}" if args.top_n else "")
        if H != 10:
            suffix += f"_h{H}"
        LEDGER = HERE / f"exclusion_sleeve_h10_{suffix}.json"

    db_path = args.db or str(Path.home() / "A股量化分析数据" / "astocks_raw.db")
    if not Path(db_path).exists():
        print(f"DB not found: {db_path}", file=sys.stderr)
        return 2

    ledger = load_ledger()

    if args.summary:
        s = summary(ledger["records"])
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0

    if args.backfill:
        track_start = args.start or TRACK_START
        track_end = args.end or datetime.now(CST).strftime("%Y-%m-%d")
        conn = sqlite3.connect(db_path)
        all_dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_qfq "
            "WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
            (track_start.replace("-", ""), track_end.replace("-", "")),
        ).fetchall()]
        conn.close()

        existing_dates = {r["date"] for r in ledger["records"]}
        new_records = []
        for i in range(0, len(all_dates) - 1, STEP):
            d = all_dates[i]
            d_str = _fmt_date(d)
            if d_str in existing_dates:
                continue
            rec = daily_track(db_path, d_str, args.tier, args.top_n, args.no_exclude)
            if rec:
                new_records.append(rec)
                print(f"  {d_str}: basket={rec['basket_ret_pct']:+.4f}%  "
                      f"floor={rec['floor_ret_pct']:+.4f}%  "
                      f"excess={rec['excess_pct']:+.4f}%")

        ledger["records"].extend(new_records)
        ledger["meta"]["last_updated"] = datetime.now(CST).strftime("%Y-%m-%d")
        save_ledger(ledger)
        print(f"\n回填 {len(new_records)} 条记录，总 {len(ledger['records'])} 条")
        s = summary(ledger["records"])
        print(f"累积统计: {json.dumps(s, ensure_ascii=False)}")
        return 0

    # 单日记账：找最新的 T 使得 T+H 存在（DB 可能缺最近 H 天数据）
    if args.date:
        date_str = args.date
    else:
        conn = sqlite3.connect(db_path)
        # 从最近往前找第一个 T 使得 T+H 存在
        all_dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_qfq ORDER BY trade_date"
        ).fetchall()]
        conn.close()
        date_str = None
        # 从最近往前找第一个 T 使得 T+H 存在
        for i in range(len(all_dates) - 1, -1, -1):
            t_raw = all_dates[i]
            # 检查 t_raw + H 是否存在
            conn = sqlite3.connect(db_path)
            future = conn.execute(
                "SELECT DISTINCT trade_date FROM daily_qfq "
                "WHERE trade_date > ? ORDER BY trade_date LIMIT 1 OFFSET ?",
                (t_raw, H - 1),
            ).fetchall()
            conn.close()
            if future:
                date_str = _fmt_date(t_raw)
                break
        if not date_str:
            print("DB 中没有 T+H 都存在的日期", file=sys.stderr)
            return 2
        print(f"DB 最新可记录: {date_str}（T），T+H={_fmt_date(future[0][0])}")

    rec = daily_track(db_path, date_str, args.tier, args.top_n, args.no_exclude)
    if rec is None:
        print(f"无法记录 {date_str}（数据不足或池子太小）", file=sys.stderr)
        return 1

    existing_dates = {r["date"] for r in ledger["records"]}
    if date_str not in existing_dates:
        ledger["records"].append(rec)
        ledger["meta"]["last_updated"] = datetime.now(CST).strftime("%Y-%m-%d")
        save_ledger(ledger)

    print(f"{date_str}: basket={rec['basket_ret_pct']:+.4f}%  "
          f"floor={rec['floor_ret_pct']:+.4f}%  "
          f"excess={rec['excess_pct']:+.4f}%  "
          f"(n_kept={rec['n_kept']}/{rec['n_pool']})")

    s = summary(ledger["records"])
    print(f"累积: n={s['n_records']}, basket={s.get('mean_basket_pct', 0):+.4f}%/"
          f"年化{s.get('annual_basket_pct', 0):+.2f}%/t={s.get('t_basket')}, "
          f"excess={s.get('mean_excess_pct', 0):+.4f}%/t={s.get('t')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
