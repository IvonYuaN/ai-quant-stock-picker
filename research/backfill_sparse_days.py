#!/usr/bin/env python3
"""精准补残缺日 —— 只补「相邻交易日有、残缺日没有」的 symbol。

runner 库 2026-10-23（1876 行）、11-13~11-27（缺 ~600）、11-30（3216 行）
是 baostock 半途卡死留下的。日更管线只补「今天」，历史缺口不管；
全量重拉（backfill_mid_gaps.py）会浪费请求在 ~2000 只退市票上。

本脚本：对每个残缺日 D，取「D 的前一个交易日 P 和后一个交易日 N 都有、但 D 没有」
的 symbol 列表，只对这些票拉 D 的数据（INSERT OR IGNORE，已有行不动）。

用法：
  python backfill_sparse_days.py <db> --days 20261023,20261113,20261130
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "data"))
from backfill_from_tencent import fetch_range, to_tx, volume_scale  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--days", required=True, help="逗号分隔的残缺日 YYYYMMDD")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    conn = sqlite3.connect(args.db, timeout=120)
    conn.execute("PRAGMA busy_timeout = 120000")
    conn.execute("PRAGMA journal_mode = WAL")

    all_days = [r[0] for r in conn.execute(
        "SELECT DISTINCT trade_date FROM daily_qfq ORDER BY trade_date").fetchall()]

    written = failed = 0
    t0 = time.time()
    for day in args.days.split(","):
        if day not in all_days:
            print(f"[skip] {day} 不在交易日历", flush=True)
            continue
        i = all_days.index(day)
        prev_d = all_days[i - 1] if i > 0 else None
        next_d = all_days[i + 1] if i + 1 < len(all_days) else None
        if not prev_d or not next_d:
            print(f"[skip] {day} 无相邻日", flush=True)
            continue

        have = {r[0] for r in conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq WHERE trade_date=?", (day,))}
        prev_have = {r[0] for r in conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq WHERE trade_date=?", (prev_d,))}
        next_have = {r[0] for r in conn.execute(
            "SELECT DISTINCT ts_code FROM daily_qfq WHERE trade_date=?", (next_d,))}
        missing = sorted((prev_have | next_have) - have)
        print(f"[plan] {day}: 现有 {len(have)}，相邻并集 {len(prev_have | next_have)}，"
              f"缺 {len(missing)}", flush=True)
        if not missing:
            continue

        day_written = 0
        day_iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        for j in range(0, len(missing), 200):
            chunk = missing[j:j + 200]
            rows: list[tuple] = []
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = {s: pool.submit(fetch_range, to_tx(s), day_iso, day_iso) for s in chunk}
                for sym, fut in futures.items():
                    try:
                        bars = fut.result()
                    except Exception:
                        failed += 1
                        continue
                    if not bars:
                        failed += 1
                        continue
                    scale = volume_scale(sym)
                    for bar in bars:
                        if len(bar) < 6:
                            continue
                        d, o, c, h, low, vol = bar[0], bar[1], bar[2], bar[3], bar[4], bar[5]
                        try:
                            rows.append((
                                sym, d.replace("-", ""),
                                float(o) if o else None,
                                float(h) if h else None,
                                float(low) if low else None,
                                float(c) if c else None,
                                int(float(vol) * scale) if vol else None,
                                float(c) if c else None,
                            ))
                        except (TypeError, ValueError):
                            continue
            if rows:
                conn.executemany(
                    "INSERT OR IGNORE INTO daily_qfq"
                    "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, close)"
                    " VALUES(?,?,?,?,?,?,?,NULL,?)",
                    rows)
                conn.commit()
                day_written += len(rows)
            time.sleep(1.0)  # 腾讯限流纪律：批间冷却
        written += day_written
        n_after = conn.execute(
            "SELECT COUNT(*) FROM daily_qfq WHERE trade_date=?", (day,)).fetchone()[0]
        print(f"[done] {day}: 写入 {day_written}，补后 {n_after} 行", flush=True)

    conn.close()
    print(f"\n汇总: written={written} failed={failed} 耗时 {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
