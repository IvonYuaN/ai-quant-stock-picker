#!/usr/bin/env python3
"""在**网络可达腾讯**的机器上抓指定交易日日线，输出可导入 runner 的 SQL。

## 为什么需要这个

2026-12-08 事故：runner 的公网 IP 被腾讯 WAF 封禁（`web.ifzq.gtimg.cn` 稳定返回
501 拦截页），baostock 服务端同时下线（`public-api.baostock.com:10030`
两台机器都 `Connection refused`）⇒ **双通道同时失效**，runner DB 停在 12-04。

prod 上腾讯完全正常（200 + 真实数据）。所以把「抓取」这一步搬到 prod，
产物是纯 SQL 文本，再回灌 runner —— 不需要两台机器互相能 SSH，
也不需要在 prod 上维护一份 `astocks_raw.db` 副本。

## 用法

    # prod 上跑，输出到 stdout
    python scripts/data/dump_tx_daily_sql.py --date 2026-12-08 --symbols-from <清单> > out.sql

    # runner 上导入
    sqlite3 /opt/aqsp-runner/data/astocks_raw.db < out.sql

## 与 backfill_from_tencent.py 的关系

那个脚本是「对着已有 DB 补缺口」（需要 `daily_qfq` 表 + symbols 列表）；
本脚本是「无状态导出」（只需一份 symbol 清单），用于跨机搬运。
两者共用同一套 `to_tx` / `volume_scale` / 分段拉取语义，避免第二份口径。
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backfill_from_tencent import (  # noqa: E402
    fetch_range,
    to_tx,
    volume_scale,
)


def _parse_bar(bar: list[str], ts_code: str, trade_date: str) -> tuple | None:
    """腾讯 qfqday 单根 K 线 → daily_qfq 一行。

    腾讯字段序：`[日期, 开, 收, 高, 低, 成交量]`（注意**收在高低之前**）。
    """
    if not bar or len(bar) < 6:
        return None
    d = bar[0].replace("-", "")
    if d != trade_date:
        return None
    try:
        open_ = float(bar[1])
        close = float(bar[2])
        high = float(bar[3])
        low = float(bar[4])
        volume = int(float(bar[5])) * volume_scale(ts_code)
    except (TypeError, ValueError):
        return None
    return (ts_code, d, open_, high, low, close, volume, None, None, None, None, close)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="目标交易日 YYYY-MM-DD")
    ap.add_argument("--symbols-from", required=True,
                    help="symbol 清单文件（每行一个 ts_code，如 000001.SZ）")
    ap.add_argument("--workers", type=int, default=4,
                    help="并发（实测 >4 会被腾讯 HTTP 501 封）")
    ap.add_argument("--batch", type=int, default=300)
    args = ap.parse_args(argv)

    trade_date = args.date.replace("-", "")
    symbols = [
        line.strip()
        for line in Path(args.symbols_from).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not symbols:
        print("[ERROR] symbol 清单为空", file=sys.stderr)
        return 2

    print(f"-- dump_tx_daily_sql date={trade_date} symbols={len(symbols)}",
          file=sys.stderr, flush=True)

    rows: list[tuple] = []
    failed: list[str] = []

    for i in range(0, len(symbols), args.batch):
        chunk = symbols[i: i + args.batch]
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                s: pool.submit(fetch_range, to_tx(s), args.date, args.date)
                for s in chunk
            }
            for sym, fut in futures.items():
                try:
                    bars = fut.result()
                except Exception as exc:  # noqa: BLE001 — 单票失败不该中断整批
                    failed.append(f"{sym}: {type(exc).__name__}: {exc}")
                    continue
                for bar in bars:
                    row = _parse_bar(bar, sym, trade_date)
                    if row is not None:
                        rows.append(row)
        print(f"-- progress {min(i + args.batch, len(symbols))}/{len(symbols)} "
              f"rows={len(rows)} failed={len(failed)}", file=sys.stderr, flush=True)

    if failed:
        print(f"-- 失败 {len(failed)} 只（前 10 条）:", file=sys.stderr)
        for line in failed[:10]:
            print(f"--   {line}", file=sys.stderr)

    if not rows:
        print("[ERROR] 一行都没抓到 —— 上游可能又拦了", file=sys.stderr)
        return 1

    print("BEGIN;")
    print("INSERT OR REPLACE INTO daily_qfq "
          "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, "
          "open_qfq, high_qfq, low_qfq, close) VALUES")
    # 🔴 必须逐字段显式列出 12 个值，**不能用 `format(*row)` 配混合字面量**。
    # 第一版写成 `...{},NULL,NULL,NULL,NULL,{!r}` —— 4 个字面 NULL 不消耗参数，
    # 于是最后一个 `{!r}` 拿到的是 row 的第 8 个元素（None），
    # `close` 列被静默写成 NULL，而看起来「导入成功」。
    print(",\n".join(
        "({ts!r},{d!r},{o!r},{h!r},{l!r},{cq!r},{v!r},NULL,NULL,NULL,NULL,{c!r})".format(
            ts=r[0], d=r[1], o=r[2], h=r[3], l=r[4], cq=r[5], v=r[6], c=r[11],
        )
        for r in rows
    ) + ";")
    print("COMMIT;")

    print(f"-- done rows={len(rows)} failed={len(failed)}", file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
