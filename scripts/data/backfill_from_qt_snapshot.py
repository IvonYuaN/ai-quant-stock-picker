#!/usr/bin/env python3
"""用腾讯**实时快照**接口（`qt.gtimg.cn`）补当日日线。

## 为什么需要这个

2026-12-08 事故：`web.ifzq.gtimg.cn`（历史 K 线）和 `proxy.finance.qq.com`
两个入口同时被腾讯 WAF 拦 501，`public-api.baostock.com:10030` 也
`Connection refused` ⇒ 双通道全断。

但 `qt.gtimg.cn`（实时快照）**完全正常**。它在收盘后返回的就是当日完整
OHLC + 成交量 —— 对「补今天这一根」够用。

## 局限（必须知道）

- **只能补当日**：快照没有历史，`trade_date` 必须是它的时间戳那天。
- **成交量单位是「手」**：与 `backfill_from_tencent` 一致，主板 ×100 换「股」，
  科创板（688/689）该接口返回的也是「手」（与 fqkline 不同！），同样 ×100。
- **不含复权因子**：`close` 与 `close_qfq` 都写收盘价（当日无除权时等价）。

## 用法

    python scripts/data/backfill_from_qt_snapshot.py --symbols-from need.txt \\
        --expect-date 2026-12-08 --db /opt/aqsp-runner/data/astocks_raw.db

    # 只输出 SQL（跨机搬运）
    ... --sql-only > out.sql
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

API = "https://qt.gtimg.cn/q={sym}"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
# 快照接口对并发更敏感：实测 8 并发会触发 501，3 并发稳定。
DEFAULT_WORKERS = 3

# `~` 分隔字段的 0-based 下标（用 sz000001 的已知值对照过）
IDX_NAME = 1
IDX_CODE = 2
IDX_CLOSE = 3
IDX_PREV_CLOSE = 4
IDX_OPEN = 5
IDX_VOLUME = 6
IDX_TIMESTAMP = 30
IDX_HIGH = 33
IDX_LOW = 34


def to_qt(ts_code: str) -> str:
    code, _, mkt = ts_code.partition(".")
    return ("sh" if mkt.upper() == "SH" else "sz") + code


def fetch_snapshot(ts_code: str) -> list[str] | None:
    """取单只快照，返回 `~` 分隔的字段列表；失败返回 None。"""
    url = API.format(sym=to_qt(ts_code))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
    # 腾讯这个接口是 GBK；解不出来就说明不是正常响应（多半是 WAF 页）
    try:
        text = raw.decode("gbk")
    except UnicodeDecodeError:
        return None
    if "=" not in text:
        return None
    body = text.split("=", 1)[1].strip().strip(';').strip('"')
    if not body:
        return None
    fields = body.split("~")
    return fields if len(fields) > IDX_LOW else None


def parse_snapshot(fields: list[str], ts_code: str, expect_date: str) -> tuple | None:
    """快照字段 → daily_qfq 一行。

    🔴 必须核对 `expect_date`：快照是「最新一根」，如果调用时点跨了交易日，
    拿到的是**别的日期**的数据，静默写进去会污染那一天。
    """
    ts = fields[IDX_TIMESTAMP]
    if not ts.startswith(expect_date):
        return None
    try:
        close = float(fields[IDX_CLOSE])
        open_ = float(fields[IDX_OPEN])
        high = float(fields[IDX_HIGH])
        low = float(fields[IDX_LOW])
        volume = int(float(fields[IDX_VOLUME])) * 100
    except (TypeError, ValueError, IndexError):
        return None
    if close <= 0 or open_ <= 0:
        # 停牌/未开盘时这些字段可能是 0，不能写进库
        return None
    return (ts_code, expect_date, open_, high, low, close, volume, close)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols-from", required=True)
    ap.add_argument("--expect-date", required=True, help="YYYY-MM-DD（快照必须落在这天）")
    ap.add_argument("--db", default="", help="直接写入该库；不给则走 --sql-only")
    ap.add_argument("--sql-only", action="store_true")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    args = ap.parse_args(argv)

    trade_date = args.expect_date.replace("-", "")
    symbols = [
        line.strip()
        for line in Path(args.symbols_from).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not symbols:
        print("[ERROR] symbol 清单为空", file=sys.stderr)
        return 2

    print(f"-- qt_snapshot date={trade_date} symbols={len(symbols)}",
          file=sys.stderr, flush=True)

    rows: list[tuple] = []
    failed: list[str] = []

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {s: pool.submit(fetch_snapshot, s) for s in symbols}
        for i, (sym, fut) in enumerate(futures.items(), 1):
            try:
                fields = fut.result()
            except Exception as exc:  # noqa: BLE001 — 单票失败不中断整批
                failed.append(f"{sym}: {type(exc).__name__}")
                continue
            if fields is None:
                failed.append(f"{sym}: 空响应")
                continue
            row = parse_snapshot(fields, sym, trade_date)
            if row is None:
                failed.append(f"{sym}: 日期/数值不符")
                continue
            rows.append(row)
            if i % 100 == 0:
                print(f"-- progress {i}/{len(symbols)} rows={len(rows)} "
                      f"failed={len(failed)}", file=sys.stderr, flush=True)

    if failed:
        print(f"-- 失败 {len(failed)} 只（前 10 条）:", file=sys.stderr)
        for line in failed[:10]:
            print(f"--   {line}", file=sys.stderr)
    print(f"-- done rows={len(rows)} failed={len(failed)}", file=sys.stderr, flush=True)

    if not rows:
        print("[ERROR] 一行都没拿到", file=sys.stderr)
        return 1

    if args.sql_only or not args.db:
        print("BEGIN;")
        print("INSERT OR REPLACE INTO daily_qfq "
              "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, "
              "open_qfq, high_qfq, low_qfq, close) VALUES")
        print(",\n".join(
            "({ts!r},{d!r},{o!r},{h!r},{l!r},{cq!r},{v!r},NULL,NULL,NULL,NULL,{c!r})".format(
                ts=r[0], d=r[1], o=r[2], h=r[3], l=r[4], cq=r[5], v=r[6], c=r[7],
            )
            for r in rows
        ) + ";")
        print("COMMIT;")
        return 0

    conn = sqlite3.connect(args.db, timeout=60)
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO daily_qfq "
            "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, "
            "open_qfq, high_qfq, low_qfq, close) "
            "VALUES (?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()
    print(f"-- written {len(rows)} rows to {args.db}", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
