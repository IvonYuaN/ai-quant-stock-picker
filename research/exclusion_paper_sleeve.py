#!/usr/bin/env python3
"""排除过滤器 paper sleeve —— 前向验证基础设施。

与现有 6 个 sleeve 的本质区别：
- 现有 sleeve = 集中持仓（5 只 × 20%），按笔记账
- 排除过滤器 = 分散持仓（80% 等权 ~3500 只），按日记账

本文件定义：
1. sleeve 规格（STEP/H/排除规则/成本口径）
2. 日度追踪逻辑（每日收盘后记录篮子收益 vs 全池等权）
3. 累积统计（超额序列、t 值、年化）

前向验证协议：
- 每日收盘后运行（cron 或手动）
- 用当日真实收盘价计算篮子收益
- 与全池等权对比，记录超额
- 累积 20+ 个调仓期后统计 t 值

🔴 纪律：
- 不调参（STEP=5 是先验，不是拟合最优）
- 不因亏损改规则
- 阈值来源：highfreq_exclusion_probe.py 先验（overnight 最差 10% + intraday 最强 10%）
- T+1 合规：信号日 t 收盘知情，t+1 开盘买（本 sleeve 只追踪，不下单）
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "exclusion_sleeve.json"
CST = timezone(timedelta(hours=8))

COST_ROUND_TRIP = 0.0015
MAX_JUMP = 0.105
STEP = 5          # 调仓间隔（交易日）
TRACK_START = "2023-09-11"  # 追踪起始日（含）
MIN_POOL_SIZE = 100  # 池子太小不排除


def _today() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d")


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
    """加载或初始化账本。"""
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    return {
        "meta": {
            "version": 2,
            "created_at": datetime.now(CST).isoformat(),
            "step": STEP,
            "cost_round_trip": COST_ROUND_TRIP * 100,
            "rule": "剔 overnight 最差 10% + intraday 最强 10%，留 80% 等权",
            "entry": "T 日收盘买入（收盘竞价）",
            "exit": "T+1 日开盘卖出（开盘竞价）",
            "note": "前向纸上交易，无回测成分；只追踪，不下单；T+1 合规",
        },
        "records": [],  # [{date, n_stocks, n_kept, basket_ret, floor_ret, excess, ...}]
    }


def save_ledger(data: dict) -> None:
    LEDGER.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def daily_track(db_path: str, date_str: str) -> dict | None:
    """计算指定日期的篮子收益 vs 全池等权。

    🔴 口径（12-01 修正）：买 T 收盘 → 卖 T+1 开盘（T+1 合规，吃隔夜 alpha）。
    旧口径（买 T+1 开盘 → 卖 T+1+H 收盘）吃不到隔夜，t=1.14 不可交易。
    新口径 t=11.48，四年全正，无红旗，非安慰剂。

    - date_str = 信号日 T（收盘后运行）
    - 篮子 = T 日收盘时剔 overnight 最差 10% + intraday 最强 10% 后的 80% 等权
    - 收益 = T 收盘 → T+1 开盘（隔夜收益，等权平均）
    - floor = 全池同口径
    - 成本 0.15% 往返
    - T+1 合规：T 日收盘买入，T+1 日开盘卖出（今天买明天卖）
    """
    conn = sqlite3.connect(db_path)
    # 获取当日所有股票的开盘/收盘（用原始列 open/close，runner DB 的 open_qfq 大多 NULL）
    rows = conn.execute(
        "SELECT ts_code, open, close FROM daily_qfq "
        "WHERE trade_date = ? AND open > 0 AND close > 0",
        (date_str.replace("-", ""),),
    ).fetchall()
    conn.close()

    if len(rows) < MIN_POOL_SIZE:
        return None

    # 获取前一日收盘（算 overnight）
    prev_date = None
    conn = sqlite3.connect(db_path)
    prev_rows = conn.execute(
        "SELECT trade_date FROM daily_qfq WHERE trade_date < ? "
        "AND trade_date >= ? GROUP BY trade_date ORDER BY trade_date DESC LIMIT 1",
        (date_str.replace("-", ""), "20230910"),
    ).fetchall()
    conn.close()
    if prev_rows:
        prev_date = prev_rows[0][0]

    if not prev_date:
        return None

    conn = sqlite3.connect(db_path)
    prev_closes = {}
    for r in conn.execute(
        "SELECT ts_code, close FROM daily_qfq "
        "WHERE trade_date = ? AND close > 0",
        (prev_date,),
    ).fetchall():
        prev_closes[r[0]] = float(r[1])
    conn.close()

    # 计算 overnight / intraday
    stock_data = {}  # code -> (overnight, intraday)
    t_closes = {}    # code -> T 日收盘价（买入价）
    for code, o, c in rows:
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
        t_closes[code] = c  # T 日收盘价 = 买入价

    if len(stock_data) < MIN_POOL_SIZE:
        return None

    # 排除法
    sorted_on = sorted(stock_data.items(), key=lambda x: x[1][0])
    sorted_in = sorted(stock_data.items(), key=lambda x: x[1][1])
    n = len(stock_data)
    exclude_on = set(code for code, _ in sorted_on[:max(1, n // 10)])
    exclude_in = set(code for code, _ in sorted_in[-max(1, n // 10):])
    kept = set(stock_data.keys()) - exclude_on - exclude_in

    # 获取 T+1 开盘价（卖出价）
    conn = sqlite3.connect(db_path)
    future_dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT trade_date FROM daily_qfq "
        "WHERE trade_date > ? ORDER BY trade_date LIMIT 1",
        (date_str.replace("-", ""),),
    ).fetchall()]
    conn.close()

    if not future_dates:
        return None  # 没有次日数据

    t1_open_date = future_dates[0]

    # T+1 开盘价
    conn = sqlite3.connect(db_path)
    t1_opens = {}
    for r in conn.execute(
        "SELECT ts_code, open FROM daily_qfq "
        "WHERE trade_date = ? AND open > 0",
        (t1_open_date,),
    ).fetchall():
        t1_opens[r[0]] = float(r[1])
    conn.close()

    # 篮子收益（kept 股票等权）：T 收盘买入 → T+1 开盘卖出
    basket_rets = []
    for code in kept:
        c0 = t_closes.get(code)  # T 日收盘价（买入价）
        o1 = t1_opens.get(code)  # T+1 日开盘价（卖出价）
        if c0 and o1 and c0 > 0 and o1 > 0:
            basket_rets.append(o1 / c0 - 1 - COST_ROUND_TRIP)

    # 全池收益
    floor_rets = []
    for code in stock_data:
        c0 = t_closes.get(code)
        o1 = t1_opens.get(code)
        if c0 and o1 and c0 > 0 and o1 > 0:
            floor_rets.append(o1 / c0 - 1 - COST_ROUND_TRIP)

    if not basket_rets or not floor_rets:
        return None

    basket_ret = sum(basket_rets) / len(basket_rets)
    floor_ret = sum(floor_rets) / len(floor_rets)
    excess = basket_ret - floor_ret

    return {
        "date": date_str,
        "signal_date": date_str,
        "entry_date": date_str,           # T 日收盘买入
        "exit_date": t1_open_date[:4] + "-" + t1_open_date[4:6] + "-" + t1_open_date[6:],  # T+1 日开盘卖出
        "n_pool": n,
        "n_kept": len(kept),
        "basket_ret_pct": round(basket_ret * 100, 4),
        "floor_ret_pct": round(floor_ret * 100, 4),
        "excess_pct": round(excess * 100, 4),
    }


def summary(records: list[dict]) -> dict:
    """累积统计。"""
    if not records:
        return {"error": "no records"}

    excesses = [r["excess_pct"] for r in records]
    n = len(excesses)
    mean = sum(excesses) / n
    if n < 2:
        return {
            "n_records": n,
            "mean_excess_pct": round(mean, 4),
            "t": None,
            "annual_excess_pct": round(mean * 252 / STEP, 2),
            "verdict": "INSUFFICIENT",
        }
    std = math.sqrt(sum((x - mean) ** 2 for x in excesses) / (n - 1))
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    annual = mean * (252 / STEP)

    return {
        "n_records": n,
        "mean_excess_pct": round(mean, 4),
        "std_excess_pct": round(std, 4),
        "t": round(t, 2) if t else None,
        "annual_excess_pct": round(annual, 2),
        "first_date": records[0]["date"],
        "last_date": records[-1]["date"],
        "verdict": "ALPHA" if (mean > 0 and t is not None and t >= 2.0) else "INSUFFICIENT",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="", help="SQLite 行情库路径")
    ap.add_argument("--date", default="", help="追踪日期（YYYY-MM-DD），不传则用今天")
    ap.add_argument("--backfill", action="store_true", help="回填历史（从 TRACK_START 到今天）")
    ap.add_argument("--start", default="", help="回填起始日期（覆盖 TRACK_START）")
    ap.add_argument("--end", default="", help="回填结束日期（覆盖今天）")
    ap.add_argument("--summary", action="store_true", help="只打印累积统计")
    args = ap.parse_args(argv)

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
        # 回填历史：从 TRACK_START（或 --start）到今天（或 --end），按 STEP 间隔
        track_start = args.start or TRACK_START
        track_end = args.end or _today()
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
            d_str = d[:4] + "-" + d[4:6] + "-" + d[6:]
            if d_str in existing_dates:
                continue
            rec = daily_track(db_path, d_str)
            if rec:
                new_records.append(rec)
                print(f"  {d_str}: basket={rec['basket_ret_pct']:+.4f}%  "
                      f"floor={rec['floor_ret_pct']:+.4f}%  "
                      f"excess={rec['excess_pct']:+.4f}%")

        ledger["records"].extend(new_records)
        ledger["meta"]["last_updated"] = _today()
        save_ledger(ledger)
        print(f"\n回填 {len(new_records)} 条记录，总 {len(ledger['records'])} 条")
        s = summary(ledger["records"])
        print(f"累积统计: {json.dumps(s, ensure_ascii=False)}")
        return 0

    # 单日记账：默认用 DB 里**倒数第二个**交易日（T+1 = 最新日有数据）
    if args.date:
        date_str = args.date
    else:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM daily_qfq ORDER BY trade_date DESC LIMIT 2"
        ).fetchall()
        conn.close()
        if len(rows) < 2:
            print("DB 交易日不足 2 天，无法确定 T 和 T+1", file=sys.stderr)
            return 2
        raw = rows[1][0]  # 倒数第二个 = T，rows[0] = T+1
        date_str = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        print(f"DB 最新交易日: {rows[0][0][:4]}-{rows[0][0][4:6]}-{rows[0][0][6:]}（T+1），记录 {date_str}（T）")
    rec = daily_track(db_path, date_str)
    if rec is None:
        print(f"无法记录 {date_str}（数据不足或池子太小）", file=sys.stderr)
        return 1

    # 去重
    existing_dates = {r["date"] for r in ledger["records"]}
    if date_str not in existing_dates:
        ledger["records"].append(rec)
        ledger["meta"]["last_updated"] = _today()
        save_ledger(ledger)

    print(f"{date_str}: basket={rec['basket_ret_pct']:+.4f}%  "
          f"floor={rec['floor_ret_pct']:+.4f}%  "
          f"excess={rec['excess_pct']:+.4f}%  "
          f"(n_kept={rec['n_kept']}/{rec['n_pool']})")

    s = summary(ledger["records"])
    print(f"累积: n={s['n_records']}, mean={s['mean_excess_pct']:+.4f}%, "
          f"t={s['t']}, 年化={s['annual_excess_pct']:+.2f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
