#!/usr/bin/env python3
"""三桶对比的选桶定义敏感性 + 2024 后梯度检查。

问题：§9bis 已发表的三桶表（low +2.37% / high +1.84% / market +0.31%，high MDD −74.97%）
全部用「当日成交额」选桶 —— 而 low_bucket_robustness.py 证明该定义被
「平时活跃、当天清淡」的票污染（与 20 日累加定义重叠仅 44/500）。
本探针用**同一套已验证的 rolling NAV 实现**，只换选桶函数，重做：
  ① 三桶 × 两定义（当日 / 20 日累加）× 17 年 → 已发表数字是否成立
  ② 三桶 × 20 日累加 × 2024 起 → 流动性梯度是否 flatten（low 死了 mid/high 呢）

口径与 exclusion_low_liq_true_mdd.py 完全一致（STEP=5/H=30/6 槽位/停牌回退/
成本 0.15%/退市按最后已知价），仅选桶定义不同 ⇒ 差异可干净归因。

用法：python3 bucket_def_compare.py [--db ...]
"""
from __future__ import annotations

import argparse
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import exclusion_low_liq_true_mdd as old  # noqa: E402

TOP_N = 500


def build_bucket_sum20(sd, all_dates, px, turn, bucket="low"):
    """20 日累加成交额选桶（真·持续流动性），复用旧脚本的 MAX_JUMP 过滤。"""
    j = all_dates.index(sd)
    if j == 0:
        return {}
    feats = old._feats(sd, all_dates, px)
    if len(feats) < 300:
        return {}
    tv = {c: sum(turn[c].get(d, 0.0) for d in all_dates[max(0, j - 20):j])
          for c in feats}
    ranked = sorted(feats, key=lambda x: tv[x])
    n = len(ranked)
    if bucket == "market":
        return feats
    if bucket == "high":
        return {c: feats[c] for c in ranked[n - TOP_N:]}
    if bucket == "mid":
        lo = max(0, n // 2 - TOP_N // 2)
        return {c: feats[c] for c in ranked[lo:lo + TOP_N]}
    return {c: feats[c] for c in ranked[:TOP_N]}


def run(db, start, end, defn, bucket):
    """defn: 'sameday'=当日成交额（旧定义）| 'sum20'=20 日累加。"""
    px, turn, days = old.load_series(db, start, end)
    old.build_bucket = (old.__dict__["build_bucket_orig"] if defn == "sameday"
                        else build_bucket_sum20)
    args = types.SimpleNamespace(cost=0.0015)
    nav, _ = old.run_nav(days, px, turn, args, bucket)
    mdd, trough, cagr, first, last = old.mdd_stats(nav)
    return {"nav": (first, last), "ann": cagr * 100, "mdd": mdd * 100,
            "trough": trough, "days": len(days)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="")
    args_cli = ap.parse_args(argv)
    db = args_cli.db or str(HERE.parent / "A股量化分析数据" / "astocks_raw.db")

    # 保存原函数
    old.__dict__["build_bucket_orig"] = old.build_bucket

    print("=== ① 三桶 × 选桶定义 × 17 年（rolling NAV，口径同旧脚本）===")
    print(f"{'定义':<8}{'桶':<8}{'年化':>8}{'真实MDD':>10}{'谷底':>12}")
    for defn in ("sameday", "sum20"):
        old.build_bucket = (old.__dict__["build_bucket_orig"] if defn == "sameday"
                            else build_bucket_sum20)
        for bucket in ("low", "mid", "high", "market"):
            r = run(db, "20100104", "20261106", defn, bucket)
            print(f"{defn:<8}{bucket:<8}{r['ann']:>+7.2f}%{r['mdd']:>+9.2f}%"
                  f"{r['trough']:>12}")

    print("\n=== ② 三桶 × 20 日累加 × 2024 起（梯度是否 flatten）===")
    old.build_bucket = build_bucket_sum20
    for bucket in ("low", "mid", "high", "market"):
        r = run(db, "20240101", "20261106", "sum20", bucket)
        print(f"{bucket:<8}{r['ann']:>+7.2f}%{r['mdd']:>+9.2f}%{r['trough']:>12}"
              f"  (n_days={r['days']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
