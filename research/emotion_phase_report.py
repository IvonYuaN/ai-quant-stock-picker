#!/usr/bin/env python3
"""#394 phase 分布确认报告 —— 快照库积累够天数后，一条命令出结论。

背景：issue #394 的滞回（prev_phase / phase_days / percentile_1y）触发条件是
「v1 phase 分布与人工判断一致」。这份报告把「确认」变成可执行的一条命令：
读快照库 CSV → phase 分布 + 切换频率 + 异常标记。

判读标准（事先写死，防事后挪 goalpost）：
- 样本 < 20 个交易日 ⇒ 只报「样本不足」，不给分布结论（v1 刚上线，别拿 3 天说话）
- 分布：每个 phase 的占比；**从未出现的 phase 单独标出**（规则写了却永不命中
  = 静默失效，emotion_cycle 启动校验只查键名不查命中率）
- 切换率：相邻交易日 phase 变化的比例。>50% = phase 太抖（当日观测噪声主导），
  <10% = 太黏（可能规则区间过宽）；v1 的合理区间待老大看过分布后拍板
- unknown 但有数据（zt+dt+zb>0）⇒ assess 的降级路径被触发，查 breadth/题材缺失

用法：
  python3 emotion_phase_report.py [快照CSV目录或文件]
  # prod 上：python3 ... /var/lib/aqsp-vibe/.vibe-research/emotion_history
  # 本地：python3 ... ~/.vibe-research/emotion_history
"""
from __future__ import annotations

import csv
import sys
from collections import Counter
from pathlib import Path

MIN_DAYS = 20  # 低于此只报样本不足，不给分布结论
PHASES = ("freezing", "repairing", "fermenting", "climax", "ebbing", "diverging", "unknown")


def load_rows(target: Path) -> list[dict[str, str]]:
    """读快照库（目录=全部月份文件升序；文件=单月）。"""
    rows: list[dict[str, str]] = []
    if target.is_dir():
        for p in sorted(target.glob("????-??.csv")):
            rows.extend(_read(p))
    else:
        rows.extend(_read(target))
    rows.sort(key=lambda r: r.get("trade_date", ""))
    return rows


def _read(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def _has_data(row: dict[str, str]) -> bool:
    try:
        return int(row.get("zt_count") or 0) + int(row.get("dt_count") or 0) + int(row.get("zb_count") or 0) > 0
    except ValueError:
        return False


def main() -> int:
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else Path(
        "~/.vibe-research/emotion_history"
    ).expanduser()
    rows = load_rows(target)
    if not rows:
        print(f"快照库为空：{target}")
        return 1

    dated = [r for r in rows if _has_data(r)]
    undated = [r for r in rows if not _has_data(r)]
    phases = [r.get("phase") or "unknown" for r in dated]

    print(f"快照库：{target}")
    print(f"总行数 {len(rows)}（有数据 {len(dated)}，无数据 {len(undated)}）")

    if len(dated) < MIN_DAYS:
        print(f"\n⚠️ 样本不足：{len(dated)}/{MIN_DAYS} 个交易日 —— 不给分布结论，")
        print("   等积累够再跑（v1 刚上线，别拿几天说话）。")
        return 0

    print("\n== phase 分布 ==")
    counts = Counter(phases)
    for name in PHASES:
        n = counts.get(name, 0)
        if n:
            print(f"  {name:12s} {n:4d}  {n / len(dated):5.1%}")
        else:
            print(f"  {name:12s}    0  —— 从未出现（规则写了却永不命中 = 静默失效信号）")
    other = [p for p in counts if p not in PHASES]
    if other:
        print(f"  ⚠️ 未知 phase 名：{other}")

    print("\n== 切换频率 ==")
    changes = sum(1 for a, b in zip(phases, phases[1:]) if a != b)
    rate = changes / max(len(phases) - 1, 1)
    print(f"  相邻交易日 phase 变化 {changes}/{len(phases) - 1} = {rate:.1%}")
    if rate > 0.5:
        print("  ⚠️ >50%：phase 太抖 —— 当日观测噪声主导，滞回阈值没法稳")
    elif rate < 0.1:
        print("  ⚠️ <10%：太黏 —— 规则区间可能过宽，转折不敏感")

    streak = 1
    for a, b in zip(phases, phases[1:]):
        streak = streak + 1 if a == b else 1
    print(f"  当前 phase 连续 {streak} 日：{phases[-1]}")

    unknown_with_data = [r["trade_date"] for r in dated if r.get("phase") in ("", "unknown")]
    if unknown_with_data:
        print(f"\n⚠️ 有数据但 phase=unknown：{len(unknown_with_data)} 日 {unknown_with_data[:5]}")
        print("   ⇒ assess 降级路径被触发（breadth/题材缺失），查 _breadth_counts")

    print("\n结论：这是 v1 的分布基线。滞回（prev_phase/phase_days/percentile_1y）")
    print("是否开、阈值怎么定，看这份分布与人工判断是否一致 —— 老大拍板。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
