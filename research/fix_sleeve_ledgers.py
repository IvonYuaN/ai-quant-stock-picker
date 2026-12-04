#!/usr/bin/env python3
"""补数后修复 sleeve 账本 —— 删除 entry/exit 落在残缺日的记录（收益是缩池算的）。

残缺日（runner 库 baostock 卡死遗留）：20261023、20261113~20261127、20261130。
daily_track 用 T 日截面建池、T+H 日卖出 —— entry 或 exit 落在残缺日 ⇒ 该期收益
基于缩小后的池子/缺卖出价，是污染的。补数完成后删掉这些记录，让 sleeve backfill
重算（账本按 date 去重，删了自然会补）。

用法：
  python fix_sleeve_ledgers.py <ledger_dir> [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SPARSE_DAYS = {
    "2026-10-23", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18",
    "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25",
    "2026-11-26", "2026-11-27", "2026-11-30",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger_dir")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    dirty_total = 0
    for f in sorted(Path(args.ledger_dir).glob("exclusion_sleeve*.json")):
        led = json.loads(f.read_text(encoding="utf-8"))
        recs = led.get("records", [])
        keep = []
        dirty = []
        for r in recs:
            if r.get("entry_date") in SPARSE_DAYS or r.get("exit_date") in SPARSE_DAYS:
                dirty.append(r["date"])
            else:
                keep.append(r)
        if dirty:
            dirty_total += len(dirty)
            print(f"{f.name}: 删 {len(dirty)} 条污染记录 {dirty[:8]}{'...' if len(dirty) > 8 else ''}")
            if not args.dry_run:
                led["records"] = keep
                f.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n共 {dirty_total} 条污染记录待重算"
          f"{'（dry-run，未写盘）' if args.dry_run else '（已删除，跑 sleeve backfill 补回）'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
