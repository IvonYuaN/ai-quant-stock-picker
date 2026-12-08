#!/usr/bin/env python3
"""跨通道补稀疏日 —— runner IP 被腾讯限流（501）时用本机通道补。

背景：runner 库 2026-10-23、11-13~11-30 稀疏（baostock 半途卡死）。
`backfill_sparse_days.py` 直连腾讯补数；本通道不通时（501 限流）：
  ① runner 导出各日在市票清单（`present_<day>.txt`）
  ② 本机算缺口（相邻交易日并集 − 当日已有）→ 腾讯拉数
  ③ 生成 INSERT SQL → scp 回 runner 执行

用法：
  python3 backfill_sparse_days_remote.py --days 20261125,20261126,20261127,20261130 \
      --present-dir /tmp/sparse_fix [--out insert_rows.sql]

依赖：scripts/data/backfill_from_tencent.py（fetch_range/to_tx/volume_scale）。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts" / "data"))
from backfill_from_tencent import fetch_range, to_tx, volume_scale  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", required=True, help="逗号分隔残缺日 YYYYMMDD")
    ap.add_argument("--present-dir", required=True, help="runner 导出的清单目录")
    ap.add_argument("--out", default="insert_rows.sql")
    args = ap.parse_args()

    pdir = Path(args.present_dir)
    days = sorted(args.days.split(","))
    # 目录里所有清单日都可做邻日（--days 之外也可能有，如 20261201）
    all_days = sorted({d for d in days}
                      | {p.stem.split("_")[1] for p in pdir.glob("present_*.txt")})

    def present(day):
        return set((pdir / f"present_{day}.txt").read_text().split())

    rows = []
    for day in days:
        have = present(day)
        # 前后邻日 = 有清单的最近前/后一天
        prev = max((d for d in all_days if d < day), default=None)
        nxt = min((d for d in all_days if d > day), default=None)
        union = set()
        for nb in (prev, nxt):
            if nb:
                union |= present(nb)
        missing = sorted(union - have)
        print(f"{day}: have={len(have)} union={len(union)} missing={len(missing)}")
        iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        for sym in missing:
            try:
                bars = fetch_range(to_tx(sym), iso, iso)
            except Exception as e:
                print(f"  {sym} FETCH-ERR {str(e)[:60]}", flush=True)
                continue
            bar = bars[-1] if bars else None
            if not bar or len(bar) < 6:
                print(f"  {sym} NO-BAR", flush=True)
                continue
            d, o, c, h, low, vol = bar[:6]
            scale = volume_scale(sym)
            rows.append((sym, d.replace("-", ""),
                         float(o) if o else None,
                         float(h) if h else None,
                         float(low) if low else None,
                         float(c) if c else None,
                         int(float(vol) * scale) if vol else None,
                         float(c) if c else None))
        print(f"  rows so far: {len(rows)}", flush=True)

    out = Path(args.out)
    with out.open("w") as f:
        f.write("BEGIN;\n")
        f.write("INSERT OR IGNORE INTO daily_qfq"
                "(ts_code, trade_date, open, high, low, close_qfq, volume, amount, close) VALUES")
        chunks = [",".join("(" + ",".join(
            "NULL" if x is None else (repr(x) if isinstance(x, str) else str(x))
            for x in r) + ")" for r in rows[i:i + 200])
            for i in range(0, len(rows), 200)]
        f.write("\n".join(chunks) + ";\nCOMMIT;\n")
    print(f"SQL written: {len(rows)} rows → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
