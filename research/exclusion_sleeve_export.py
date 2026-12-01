#!/usr/bin/env python3
"""排除过滤器 sleeve 报告导出 —— 读 exclusion_sleeve.json 生成可读摘要。

与 paper_export.py 的区别：
- paper_export = 集中持仓 sleeve（P1~P6），按笔记账，导出给前端渲染
- exclusion_export = 分散持仓 sleeve（80% 等权），按日记账，导出摘要给老大看

用法：
  python3 exclusion_sleeve_export.py              # 打印摘要到 stdout
  python3 exclusion_sleeve_export.py --out x.json  # 写 JSON 文件
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CST = timezone(timedelta(hours=8))
LEDGER = HERE / "exclusion_sleeve.json"
STEP = 5


def load_ledger() -> dict:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    return {"meta": {}, "records": []}


def _tstat(vals: list[float]) -> tuple[float | None, float, int]:
    n = len(vals)
    if n < 2:
        return None, 0.0, n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / (n - 1)
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n)) if std > 1e-9 else None
    return t, std, n


def build_summary(ledger: dict) -> dict:
    records = ledger.get("records", [])
    if not records:
        return {"error": "no records", "note": "cron 尚未运行或账本为空"}

    excesses = [r["excess_pct"] for r in records]
    n = len(excesses)
    mean = sum(excesses) / n
    med = sorted(excesses)[n // 2]
    t, std, _ = _tstat(excesses)
    annual = mean * (252 / STEP)
    ratio = abs(mean / med) if med != 0 else float("inf")

    # 分年
    yearly: dict[str, list[float]] = {}
    for r in records:
        yearly.setdefault(r["date"][:4], []).append(r["excess_pct"])
    yearly_stats = {}
    for year in sorted(yearly):
        vals = yearly[year]
        ym = sum(vals) / len(vals)
        yt, _, _ = _tstat(vals)
        yearly_stats[year] = {
            "n": len(vals),
            "mean_pct": round(ym, 4),
            "t": round(yt, 2) if yt else None,
        }

    # 最近 10 条
    recent = records[-10:][::-1]

    verdict = "ALPHA" if (mean > 0 and t is not None and t >= 2.0 and ratio <= 1.5) else "INSUFFICIENT"

    return {
        "meta": ledger.get("meta", {}),
        "summary": {
            "n_records": n,
            "mean_excess_pct": round(mean, 4),
            "median_excess_pct": round(med, 4),
            "std_excess_pct": round(std, 4),
            "t": round(t, 2) if t else None,
            "annual_excess_pct": round(annual, 2),
            "mean_median_ratio": round(ratio, 2),
            "verdict": verdict,
            "first_date": records[0]["date"],
            "last_date": records[-1]["date"],
        },
        "yearly": yearly_stats,
        "recent_records": [
            {
                "date": r["date"],
                "basket_pct": r["basket_ret_pct"],
                "floor_pct": r["floor_ret_pct"],
                "excess_pct": r["excess_pct"],
                "n_kept": r["n_kept"],
                "n_pool": r["n_pool"],
            }
            for r in recent
        ],
    }


def print_summary(s: dict) -> None:
    if "error" in s:
        print(f"⚠️ {s['error']}: {s.get('note', '')}")
        return

    m = s["summary"]
    print("=" * 60)
    print("排除过滤器 Paper Sleeve 摘要")
    print("=" * 60)
    print(f"窗口: {m['first_date']} ~ {m['last_date']}  ({m['n_records']} 条记录)")
    print(f"调仓: STEP={STEP} 日  |  成本: 0.15% 往返")
    print(f"口径: T日收盘买 → T+1开盘卖 (T+1合规)")
    print(f"规则: 剔 overnight最差10% + intraday最强10%, 留80%等权")
    print("-" * 60)
    print(f"均值超额: {m['mean_excess_pct']:+.4f}%/期")
    print(f"中位超额: {m['median_excess_pct']:+.4f}%/期")
    print(f"标准差:   {m['std_excess_pct']:.4f}%")
    print(f"t值:      {m['t']}")
    print(f"年化:     {m['annual_excess_pct']:+.2f}%/年")
    print(f"均值/中位: {m['mean_median_ratio']:.2f}  {'⚠️红旗' if m['mean_median_ratio'] > 1.5 else '✅无红旗'}")
    print(f"判定:     {'✅ ALPHA' if m['verdict'] == 'ALPHA' else '❌ INSUFFICIENT'}")
    print("-" * 60)

    print("\n分年:")
    for year, ys in s.get("yearly", {}).items():
        t_str = f"{ys['t']:.2f}" if ys["t"] is not None else "N/A"
        print(f"  {year}: n={ys['n']}, mean={ys['mean_pct']:+.4f}%, t={t_str}")

    print(f"\n最近 {len(s.get('recent_records', []))} 条:")
    for r in s.get("recent_records", []):
        print(f"  {r['date']}: basket={r['basket_pct']:+.4f}%  "
              f"floor={r['floor_pct']:+.4f}%  excess={r['excess_pct']:+.4f}%  "
              f"({r['n_kept']}/{r['n_pool']})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="", help="输出 JSON 路径")
    args = ap.parse_args(argv)

    ledger = load_ledger()
    summary = build_summary(ledger)

    if args.out:
        out = Path(args.out)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[export] {out}")
    else:
        print_summary(summary)

    return 0


if __name__ == "__main__":
    sys.exit(main())
