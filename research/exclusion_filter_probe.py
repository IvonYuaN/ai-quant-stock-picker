#!/usr/bin/env python3
"""把「日内/隔夜反号排除法」套进生产管线 —— 唯一正向信号的第一次实战检验。

背景：全项目 3 年的诚实读数是「零 alpha」（毛 −8.50%/3年、DSR FAIL）。唯一
找到的正向信号是 `intraday_overnight_factor.py` 的排除法：每 20 日剔掉
「隔夜最差 10%」+「日内最强 10%」，留 80% 等权 ⇒ +0.276%/20日 t3.19 —— 但它
只在独立探针里验证过（等权组合口径），**从没套在打分管线的 top-N 选票上**。

本探针回答一个可证伪的问题：在生产基线（thresholds.yaml 2 因子）选票之后
再过一道排除过滤器，诚实读数（全 20 窗、含崩溃窗）会不会比 −2.01% 变好？

口径（与 12-01 诚实探针对齐）：builtin、streaming、train120/test30/purge5、
horizon3、top_n=10、fee 3bp、滑点 20bp、无 benchmark（=> regime 标签走兜底，
与 gate 命令一致；#702 后兜底不再跳过整期）。双臂对照：
  A = 基线（不过滤）   B = 基线 + 排除过滤器
排除规则（信号日 T，每票用 T 日 bar）：
  overnight = open[T]/close[T-1] − 1；intraday = close[T]/open[T] − 1
  剔：overnight 落在全池最差 10%，或 intraday 落在全池最强 10%
用法（runner）：
  AQSP_SQLITE_DB_PATH=/opt/aqsp-runner/data/astocks_raw.db PYTHONPATH=<src> \
    python research/exclusion_filter_probe.py --symbols-file /tmp/sym_replay.txt
"""
from __future__ import annotations

import argparse
from datetime import date
from typing import Any

import numpy as np

from aqsp.backtest.walk_forward import WalkForwardTester
from aqsp.data.sqlite_db_source import SqliteDbSource
from aqsp.strategies.composite import CompositeStrategy
from aqsp.strategies.thresholds import load_thresholds

MAX_SINGLE_DAY = 0.105  # *_qfq 与原始列逐行相同（price_mode=raw），除权未消


class ExclusionFilterStrategy:
    """打分管线选票之后，再按日内/隔夜反号规则剔一层。

    只用信号日当日及之前的数据（隔夜=昨收→今开、日内=今开→今收，均在 T 日
    收盘时已知）⇒ 无前视。
    """

    def __init__(self, inner: CompositeStrategy) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def select_stocks(
        self,
        data: dict[str, Any],
        n: int = 10,
        regime: str = "unknown",
    ) -> list[str]:
        picked = self.inner.select_stocks(data, n=n * 3, regime=regime)
        if not picked:
            return []
        overnight: dict[str, float] = {}
        intraday: dict[str, float] = {}
        for symbol, frame in data.items():
            if frame is None or frame.empty or len(frame) < 2:
                continue
            last = frame.iloc[-1]
            prev = frame.iloc[-2]
            try:
                o = float(last["open"])
                c = float(last["close"])
                pc = float(prev["close"])
            except (KeyError, ValueError, TypeError):
                continue
            if o <= 0 or pc <= 0 or c <= 0:
                continue
            on = (o / pc - 1.0)
            idr = (c / o - 1.0)
            if not (np.isfinite(on) and np.isfinite(idr)):
                continue
            if abs(on) > MAX_SINGLE_DAY or abs(idr) > MAX_SINGLE_DAY:
                continue
            overnight[symbol] = on
            intraday[symbol] = idr
        if len(overnight) < 20:
            return picked[:n]
        # 按**名次计数**取十分位（不是百分位值比较 —— 大量票隔夜恰为 0 时
        # 百分位切点会落在 0 上，`<=` 会把 90% 的池子划进「最差档」）
        sym_list = list(overnight.keys())
        on_arr = np.array([overnight[s] for s in sym_list])
        id_arr = np.array([intraday[s] for s in sym_list])
        worst_n = max(1, int(np.ceil(0.10 * len(sym_list))))
        top_n = max(1, int(np.ceil(0.10 * len(sym_list))))
        # argsort 返回**位置下标**，必须映射回 symbol（曾把它当 symbol 用 ⇒ 集合里
        # 全是 np.int64，永远匹配不上 ⇒ 过滤器静默变成 no-op）
        worst_set = set(sym_list[i] for i in np.argsort(on_arr)[:worst_n])
        top_set = set(sym_list[i] for i in np.argsort(-id_arr)[:top_n])
        kept: list[str] = []
        for s in picked:
            if s in worst_set or s in top_set:
                continue
            kept.append(s)
        return kept[:n]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols-file", required=True)
    p.add_argument("--start", default="2023-09-10")
    p.add_argument("--end", default="2026-09-09")
    p.add_argument("--db", default="")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    source = SqliteDbSource(db_path=args.db) if args.db else SqliteDbSource()
    symbols = [
        line.strip()
        for line in open(args.symbols_file, encoding="utf-8")
        if line.strip() and not line.startswith("#")
    ]
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)

    import sqlite3

    conn = sqlite3.connect(source.db_path)
    dates = [
        f"{r[0][:4]}-{r[0][4:6]}-{r[0][6:]}"
        for r in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_qfq "
            "WHERE trade_date >= ? AND trade_date <= ? ORDER BY trade_date",
            (args.start.replace("-", ""), args.end.replace("-", "")),
        )
    ]
    conn.close()
    print(f"日历 {len(dates)} 日，池 {len(symbols)} 只", flush=True)

    def load_batch(chunk, train_start, test_end):
        frames = source.fetch_daily(chunk, start, end)
        return {s: f for s, f in frames.items() if f is not None and not f.empty}

    thresholds = load_thresholds()
    arms = {
        "A_基线（不过滤）": CompositeStrategy(thresholds=thresholds),
        "B_基线+排除过滤器": ExclusionFilterStrategy(
            CompositeStrategy(thresholds=thresholds)
        ),
    }
    results = {}
    for name, strategy in arms.items():
        print(f"\n===== 臂 {name} =====", flush=True)
        tester = WalkForwardTester(
            strategy=strategy,
            train_period_days=120,
            test_period_days=30,
            purge_days=5,
            horizon_days=3,
            top_n=10,
            benchmark_symbol=None,
            crash_protection=False,
        )
        results[name] = tester.run_streaming(symbols, load_batch, dates)

    hdr = f"{'臂':<22}{'总收益':>10}{'年化':>10}{'Sharpe':>9}{'胜率':>8}{'笔':>6}{'毛':>10}{'净':>10}{'成本':>9}"
    print("\n" + hdr)
    for name, res in results.items():
        gross = res.diagnostics.gross_return_sum
        net = res.diagnostics.net_return_sum
        cost = (gross - net) if (gross is not None and net is not None) else float("nan")
        print(
            f"{name:<22}"
            f"{res.overall.total_return:>9.2%}"
            f"{res.overall.annual_return:>10.2%}"
            f"{res.overall.sharpe_ratio:>9.2f}"
            f"{res.overall.win_rate:>8.0%}"
            f"{res.overall.trades:>6}"
            f"{(gross or 0):>+9.2f}%"
            f"{(net or 0):>+9.2f}%"
            f"{cost:>+8.2f}%"
        )
    a = results["A_基线（不过滤）"]
    b = results["B_基线+排除过滤器"]
    print(f"\n过滤器效应（总收益差）：{b.overall.total_return - a.overall.total_return:+.2%}")
    print(f"过滤器效应（毛差）："
          f"{(b.diagnostics.gross_return_sum or 0) - (a.diagnostics.gross_return_sum or 0):+.2f}pp")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
