#!/usr/bin/env python3
"""按 (symbol, date) 补中间日缺口 —— backfill_from_tencent 只补「symbol 最新日之后」，
对中间日整段缺失（baostock 半途卡死留下的 12-01/12-02 只有 3200 行）是盲的。

本脚本对所有 symbol 重拉指定窗口，INSERT OR IGNORE（已有行原样保留，
不会把 baostock 时代的 amount 清成 NULL）。

用法：
  python backfill_mid_gaps.py <db> --start 2026-12-01 --target 2026-12-02
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_from_tencent import fetch_range, to_tx, volume_scale  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--start", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--batch", type=int, default=300)
    args = ap.parse_args()

    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA journal_mode = WAL")

    symbols = [r[0] for r in conn.execute(
        "SELECT DISTINCT ts_code FROM daily_qfq ORDER BY ts_code"
    ).fetchall()]
    print(f"[plan] all={len(symbols)} window={args.start}~{args.target}", flush=True)

    written = failed = done = 0
    t0 = time.time()
    for i in range(0, len(symbols), args.batch):
        chunk = symbols[i:i + args.batch]
        rows: list[tuple] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {s: pool.submit(fetch_range, to_tx(s), args.start, args.target) for s in chunk}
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
                rows,
            )
            conn.commit()
            written += len(rows)
        done += len(chunk)
        print(f"[progress] {done}/{len(symbols)} written={written} failed={failed} "
              f"{done / max(1e-9, time.time() - t0):.1f} sym/s", flush=True)
        time.sleep(0.1)

    print(f"[done] written={written} failed={failed} elapsed={time.time() - t0:.0f}s", flush=True)
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
