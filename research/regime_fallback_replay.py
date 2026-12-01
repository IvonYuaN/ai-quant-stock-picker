#!/usr/bin/env python3
"""重放 streaming gate 的兜底 regime 判定：旧代码到底砍掉了哪几个窗口。

背景（2026-12-01 定位）：gate 命令 ``--benchmark-symbol`` 为空 ⇒ fixed_frames
为空 ⇒ 20 期全部走 ``_fallback_market_regime_from_returns``，而它是唯一能返回
「整期跳过」的分支。产物 ``skipped_periods=7/20``。

本脚本只重放**判定**（不跑交易）：按 gate 的窗口算术（train=120 / test=30 /
purge=5 / step=30），在每个 train_end 截面上取「近 20 日各票涨幅」的横截面均值，
对照旧阈值 -2%，列出旧代码会整期跳过的窗口。抽样 300 只（均均值的标准误可忽略），
读数是**估计**而非产物本身 —— 用于回答「35% 的时间砍在哪一段」。

用法（在 runner 上）：
    python research/regime_fallback_replay.py \
        --db /opt/aqsp-runner/data/astocks_raw.db \
        --start 2023-09-10 --end 2026-09-09 \
        --symbols-file /tmp/aqsp-walkforward-symbols-XXXX.txt \
        --sample 300
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

import numpy as np


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True)
    p.add_argument("--start", required=True, help="YYYY-MM-DD")
    p.add_argument("--end", required=True, help="YYYY-MM-DD")
    p.add_argument("--symbols-file", required=True)
    p.add_argument("--sample", type=int, default=300)
    p.add_argument("--seed", type=int, default=20261201)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    conn = sqlite3.connect(args.db)

    dates = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_qfq "
            "WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
            (args.start.replace("-", ""), args.end.replace("-", "")),
        )
    ]
    if not dates:
        print("no dates", file=sys.stderr)
        return 2
    print(f"日历 {len(dates)} 个交易日：{dates[0]} ~ {dates[-1]}")

    symbols = [
        line.strip()
        for line in open(args.symbols_file, encoding="utf-8")
        if line.strip() and not line.startswith("#")
    ]
    rng = np.random.default_rng(args.seed)
    picked = rng.choice(
        symbols, size=min(args.sample, len(symbols)), replace=False
    )
    # 名单是无后缀代码，DB 的 ts_code 带 .SZ/.SH 后缀
    sample = [
        s if "." in s else (s + ".SH" if s.startswith("6") else s + ".SZ")
        for s in picked
    ]
    print(f"池 {len(symbols)} 只，抽样 {len(sample)} 只重放兜底判定")

    # 每只票的 (日期, 收盘) 序列（截断到窗口内）
    series: dict[str, list[tuple[str, float]]] = {}
    for sym in sample:
        rows = conn.execute(
            "SELECT trade_date, close FROM daily_qfq "
            "WHERE ts_code = ? AND trade_date >= ? AND trade_date <= ? "
            "ORDER BY trade_date",
            (sym, args.start.replace("-", ""), args.end.replace("-", "")),
        ).fetchall()
        if len(rows) < 20:
            continue
        series[sym] = [(r[0], float(r[1])) for r in rows]

    # gate 的窗口算术：train=120 / purge=5 / step=30（test=30）
    train_days, purge, step = 120, 5, 30
    start_idx = 0
    end_idx = len(dates) - 1
    cursor = start_idx + train_days + purge
    windows = []
    while cursor + step <= end_idx:
        train_end_idx = cursor - purge - 1
        if train_end_idx < start_idx:
            cursor += step
            continue
        windows.append((dates[cursor], dates[train_end_idx]))
        cursor += step
    print(f"计划窗口 {len(windows)} 个（与 gate 的 n_periods 对齐）")

    skipped = []
    print(f"\n{'test_start':<12}{'train_end':<12}{'20日均涨幅':>12}  旧判定")
    for test_start, train_end in windows:
        # 与 _market_returns_from_frames 一致：每股在 train_end 截断后取 tail(20)
        rets = []
        for sym, rows in series.items():
            sliced = [c for d, c in rows if d <= train_end.replace("-", "")]
            if len(sliced) < 20:
                continue
            window = sliced[-20:]
            if window[0] <= 0:
                continue
            rets.append((window[-1] - window[0]) / window[0])
        if not rets:
            continue
        avg = float(np.mean(rets))
        verdict = "跳过整期" if avg < -0.02 else "继续"
        print(f"{test_start:<12}{train_end:<12}{avg:>11.4%}  {verdict}")
        if avg < -0.02:
            skipped.append((test_start, train_end, avg))

    print(f"\n旧代码会整期跳过 {len(skipped)}/{len(windows)} 期")
    for test_start, train_end, avg in skipped:
        print(f"  {test_start}（train_end={train_end}，20日均 {avg:.4%}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
