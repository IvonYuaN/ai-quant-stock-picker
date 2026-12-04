#!/usr/bin/env python3
"""用 baostock 串行补中间日缺口（腾讯通道被 HTTP 501 限流时的回退）。

与 backfill_mid_gaps.py（腾讯并发）互补：
- 腾讯：快（120 sym/s），但 8 并发会被限流到 HTTP 501
- baostock：慢（~2 sym/s 串行），但稳定，单请求验证可用

只补**库里确实缺**的 (symbol, date)，INSERT OR IGNORE 不覆盖已有行。

用法：
  python backfill_mid_gaps_bs.py <db> --dates 2026-12-01,2026-12-02 --sleep 0.3
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time

import baostock as bs


def to_bs(ts_code: str) -> str:
    code, _, mkt = ts_code.partition(".")
    return ("sh." if mkt.upper() == "SH" else "sz.") + code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--dates", required=True, help="逗号分隔 YYYY-MM-DD")
    ap.add_argument("--anchor", default="", help="锚定日：只补该日有数据的活跃票（默认用 dates 最后一天）")
    ap.add_argument("--sleep", type=float, default=0.3)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    anchor = (args.anchor or dates[-1]).replace("-", "")
    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA journal_mode = WAL")

    # 🔴 只补「活跃票」：锚定日有数据的 symbol。
    # 旧版把库里全部 5270 个 symbol 当候选，其中 ~2000 只早已退市（最新日
    # 2024/2025），它们缺 12-01 是**正常的**（那天没交易），却被当成缺口去查，
    # 于是小样本测试 10/10 全「失败」——看起来像数据源不可用，实际是任务表错了。
    active = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq WHERE trade_date = ? ORDER BY ts_code",
        (anchor,),
    ).fetchall()]
    print(f"[plan] anchor={anchor} active symbols={len(active)}", flush=True)

    # 找出每个日期缺失的 symbol（仅限活跃票）
    tasks: list[tuple[str, str]] = []
    for d in dates:
        raw = d.replace("-", "")
        have = {r[0] for r in conn.execute(
            "SELECT ts_code FROM daily_qfq WHERE trade_date = ?", (raw,)
        ).fetchall()}
        missing = [s for s in active if s not in have]
        print(f"[plan] {d}: have={len(have)} missing_from_active={len(missing)}", flush=True)
        tasks.extend((s, d) for s in missing)

    if args.limit:
        tasks = tasks[: args.limit]
    print(f"[plan] total tasks={len(tasks)}", flush=True)

    lg = bs.login()
    if lg.error_code != "0":
        print(f"login failed: {lg.error_code} {lg.error_msg}", file=sys.stderr)
        return 2
    print("login success", flush=True)

    written = failed = 0
    t0 = time.time()
    try:
        for i, (sym, d) in enumerate(tasks, start=1):
            rs = bs.query_history_k_data_plus(
                to_bs(sym), "date,open,high,low,close,volume",
                start_date=d, end_date=d, frequency="d", adjustflag="3",
            )
            if rs.error_code != "0":
                failed += 1
                time.sleep(args.sleep * 4)
                continue
            rows = []
            while rs.next():
                rows.append(rs.get_row_data())
            if not rows:
                failed += 1
                time.sleep(args.sleep)
                continue
            r = rows[0]
            # [date, open, high, low, close, volume(股)]
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO daily_qfq"
                    "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, close)"
                    " VALUES(?,?,?,?,?,?,?,NULL,?)",
                    (
                        sym, r[0].replace("-", ""),
                        float(r[1]) if r[1] else None,
                        float(r[2]) if r[2] else None,
                        float(r[3]) if r[3] else None,
                        float(r[4]) if r[4] else None,
                        int(float(r[5])) if r[5] else None,
                        float(r[4]) if r[4] else None,
                    ),
                )
                written += 1
            except (TypeError, ValueError):
                failed += 1
            if i % 100 == 0:
                conn.commit()
                rate = i / max(1e-9, time.time() - t0)
                print(f"[progress] {i}/{len(tasks)} written={written} failed={failed} "
                      f"{rate:.1f} task/s", flush=True)
            time.sleep(args.sleep)
        conn.commit()
    finally:
        bs.logout()
        conn.close()

    print(f"[done] written={written} failed={failed} elapsed={time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
