from __future__ import annotations

import bisect
import inspect
import json
import logging
import os
from dataclasses import dataclass, asdict
from collections.abc import Callable, Mapping, Sequence
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

try:
    from scipy import stats as _scipy_stats
except (
    ImportError
):  # scipy is optional; DSR will fall back to a normal CDF approximation
    _scipy_stats = None

from aqsp.ledger.base import _check_executable as _ledger_check_executable
from aqsp.backtest.audit import validate_backtest_frame
from aqsp.execution.cost import BACKTEST_SLIPPAGE_BPS
from aqsp.regime.runtime import detect_runtime_regime_context
from aqsp.regime.strategy_mixer import canonicalize_regime
from aqsp.strategies.composite import CompositeStrategy
from aqsp.strategies.thresholds import RiskThresholds

_LOGGER = logging.getLogger("aqsp.backtest.walk_forward")


DEFAULT_STREAM_BATCH_SIZE = 200
MIN_STREAM_FRAME_ROWS = 100
FrameBatchLoader = Callable[[list[str], str, str], Mapping[str, pd.DataFrame]]


def _chunks(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[index : index + size]) for index in range(0, len(items), size)]


def _load_checkpoint(
    path: str,
) -> tuple[list["BacktestResult"], list["TradeResult"], set[str]]:
    """读取断点续跑检查点。

    返回 (已完成 periods, 已完成 trades, 已完成 window 集合)。任何损坏行都被跳过，
    保证「半行截断」不会让整批已完成结果作废（截断的最后一行会在续跑时重算）。
    """
    periods: list[BacktestResult] = []
    trades: list[TradeResult] = []
    windows: set[str] = set()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                    periods.append(BacktestResult(**rec["result"]))
                    for t in rec.get("trades", []):
                        trades.append(TradeResult(**t))
                    windows.add(rec["window"])
                except Exception:
                    # 单行损坏（如进程在写该行时被杀）→ 丢弃这一行，续跑时重算。
                    continue
    except FileNotFoundError:
        pass
    except Exception:
        # 整个文件读不了 → 视为无检查点，从头跑（安全降级）。
        return [], [], set()
    return periods, trades, windows


def _append_checkpoint(
    path: str,
    window_key: str,
    result: "BacktestResult",
    trades: list["TradeResult"],
) -> None:
    """把一个已完成 period（含其 trades）增量追加到检查点文件。

    逐行 jsonl：``{"window": key, "result": <asdict>, "trades": [<asdict>]}``。
    写完 flush+fsync，并 chmod 640（与 #172 一致，避免 ACL 把 mask 压成 ---）。
    """
    record = {
        "window": window_key,
        "result": asdict(result),
        "trades": [asdict(t) for t in trades],
    }
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(path, 0o640)
    except OSError:
        pass


def _norm_cdf(x: float) -> float:
    """Standard normal CDF. Uses scipy when available, else A&S 26.2.17."""
    if _scipy_stats is not None:
        return float(_scipy_stats.norm.cdf(x))
    t = 1.0 / (1.0 + 0.2316419 * abs(x))
    d = 0.39894228 * float(np.exp(-x * x / 2.0))
    poly = t * (
        0.319381530
        + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429)))
    )
    cdf_abs = 1.0 - d * poly
    return float(cdf_abs if x >= 0 else 1.0 - cdf_abs)


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF. Uses scipy when available, else
    Beasley-Springer-Moro / Acklam-style rational approximation."""
    if _scipy_stats is not None:
        return float(_scipy_stats.norm.ppf(p))
    # Acklam (2003) approximation, abs error < 1.15e-9 for p in (0,1)
    if p <= 0.0:
        return -float("inf")
    if p >= 1.0:
        return float("inf")
    a = [
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    ]
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = float(np.sqrt(-2.0 * np.log(p)))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = float(np.sqrt(-2.0 * np.log(1.0 - p)))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


@dataclass(frozen=True)
class TradeResult:
    symbol: str
    signal_date: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    return_pct: float
    exit_reason: str
    market_regime: str = "unknown"
    executable: bool = True
    # 扣成本前的毛收益（百分点）。None = 来源未记录（legacy/akquant 路径），
    # 报告只在**全部可成交笔都有毛收益**时才印「毛/净/成本」拆分 ——
    # 半已知口径比没有更糟（会诱导把 akquant 读数当毛口径读）。
    gross_return_pct: float | None = None


@dataclass(frozen=True)
class BacktestResult:
    period: str
    total_return: float
    annual_return: float
    max_drawdown: float
    sharpe_ratio: float
    win_rate: float
    profit_factor: float
    trades: int
    not_executable: int
    # —— C4 口径分离（附加字段，历史读数逐位不变）——
    # ``skipped`` 标记「整期被熊市过滤跳过」（策略空仓），与「真实 0 收益期」
    # 区分开：二者 ``total_return`` 都是 0.0 且 ``trades`` 都是 0，产物里**同形**，
    # 违反「skipped ≠ 健康」——整轮过滤若全命中，报告会显示「0% 收益 / 无交易」
    # 像「很稳」，而不是「根本没跑」。
    skipped: bool = False
    # 聚合口径：跳过期数与真正出场的活跃期数。
    skipped_periods: int = 0
    active_periods: int = 0
    # 仅用活跃期重算的统计量（``skipped`` 期不计入）；无跳过期时与主指标相等。
    # 实测方向（见 tests/test_walkforward_skipped_periods.py）：
    #   ``win_rate_active >= win_rate`` 恒成立 —— 跳过期被旧口径计成「非胜」，
    #     故旧 win_rate 被系统性**低估**（实测 0.469 → 0.288，20 期跳过）。
    #   ``|sharpe_active| >= |sharpe|`` 恒成立 —— 0 收益期把 |Sharpe| 拉向 0，
    #     即对正 Sharpe 是**低估**、对负 Sharpe 是**美化**，**不是单向高估**。
    # 故这两个字段是「口径敏感性」证据，不是「一定虚高」的断言。
    sharpe_ratio_active: float = 0.0
    win_rate_active: float = 0.0


@dataclass(frozen=True)
class WalkForwardDiagnostics:
    total_trades: int
    executable_trades: int
    not_executable: int
    worst_symbols: tuple[tuple[str, int, float, float], ...]
    exit_reason_counts: tuple[tuple[str, int], ...]
    not_executable_reason_counts: tuple[tuple[str, int], ...]
    # regime 判定来源计数：``hmm`` = 有基准且 HMM 正常；``fallback`` = 无基准或
    # HMM 异常退化到「20 日横截面均涨幅」分桶。**必须显式落产物** ——
    # 2026-12-01 定位：streaming gate（`--benchmark-symbol` 为空）20 期全部走
    # fallback，而 fallback 是唯一能返回「整期跳过」的分支 ⇒ 报告里 7/20 期
    # 「熊市过滤跳过」其实是兜底代理判定，不是 HMM 制度判定。
    regime_source_counts: tuple[tuple[str, int], ...] = ()
    # 毛收益合计（百分点，扣成本前）。None = 可成交笔里存在未记录毛收益的笔
    # （legacy/akquant 路径）⇒ 报告不印拆分，避免半已知口径被当全已知读。
    gross_return_sum: float | None = None
    # 净收益合计（与毛**同批笔**、同口径）。与毛同时已知才印拆分。
    net_return_sum: float | None = None


@dataclass(frozen=True)
class WalkForwardResult:
    periods: List[BacktestResult]
    overall: BacktestResult
    robustness_score: float
    parameter_std: float
    deflated_sharpe: float = 0.0
    # PBO 经真 CSCV（多变体）才能计算。None 表示「单序列无法做 CSCV」或
    # 计算未完成（如 N=1 walkforward）；调用方须显式区分 None 与 0.0，避免把
    # 「无法计算」伪装成「无过拟合」——参见宪法 §17.7。
    pbo: float | None = None
    regime_winrates: Dict[str, float] = None
    diagnostics: WalkForwardDiagnostics | None = None
    # C4：把跳过期剔除后重算的 DSR（观测数用活跃期数）。``None`` = 未计算（无跳过
    # 期，或该引擎没产出活跃期口径）；调用方须区分 ``None`` 与合法的 0.0。
    deflated_sharpe_active: float | None = None

    def __post_init__(self):
        if self.regime_winrates is None:
            object.__setattr__(self, "regime_winrates", {})


class WalkForwardTester:
    def __init__(
        self,
        strategy: CompositeStrategy,
        train_period_days: int = 120,
        test_period_days: int = 30,
        purge_days: int = 5,
        horizon_days: int = 3,
        fee_bps: float = 3.0,
        # 与 backtest/variant_account.py 共用同一出处（execution/cost.py
        # BACKTEST_SLIPPAGE_BPS，对齐 thresholds.yaml execution.slippage=0.002），
        # 避免两个回测引擎成本口径不一致（健康报告 #R7）。
        slippage_bps: float = BACKTEST_SLIPPAGE_BPS,
        # net 口径卖出端费率（佣金+印花税，bps）。None = legacy（每笔只扣
        # 单边 fee_bps，历史行为逐位不变）；非 None 时每笔额外扣 sell_fee_bps。
        sell_fee_bps: float | None = None,
        top_n: int = 10,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
        atr_stop_multiplier: float | None = None,
        use_tiered_stop: bool = False,
        n_variants: int = 1,
        benchmark_symbol: str | None = None,
        crash_protection: bool = False,
    ):
        self.strategy = strategy
        self.train_period_days = train_period_days
        self.test_period_days = test_period_days
        self.purge_days = purge_days
        self.horizon_days = horizon_days
        self.fee_bps = fee_bps
        self.slippage_bps = slippage_bps
        self.sell_fee_bps = sell_fee_bps
        self.top_n = top_n
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.atr_stop_multiplier = atr_stop_multiplier
        self.use_tiered_stop = use_tiered_stop
        self.n_variants = n_variants
        self.benchmark_symbol = benchmark_symbol
        self.crash_protection = crash_protection
        # regime 判定来源计数（每次 run/run_streaming 开始时重置）。
        self._regime_sources: dict[str, int] = {}

    def _note_regime_source(self, source: str) -> None:
        """记录本期 regime 判定来源（``hmm`` / ``fallback``）。

        存在的理由：判定来源决定产物的**可解释性** —— HMM 制度判定与
        「20 日横截面均涨幅 < -2%」的兜底代理判定是两种完全不同的证据等级，
        但产物里此前**完全无法分辨**（报告只印「熊市过滤跳过 N 期」）。
        """
        self._regime_sources[source] = self._regime_sources.get(source, 0) + 1

    def _reset_regime_sources(self) -> None:
        self._regime_sources = {}

    def run(
        self,
        data: Dict[str, pd.DataFrame],
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> WalkForwardResult:
        normalized_data = self._prepare_data_views(data)
        self._reset_regime_sources()
        all_dates = self._collect_all_dates(normalized_data)
        if not all_dates:
            raise ValueError("No data available")

        start_idx = (
            0 if start_date is None else self._find_date_idx(all_dates, start_date)
        )
        end_idx = (
            len(all_dates) - 1
            if end_date is None
            else self._find_date_idx(all_dates, end_date)
        )

        periods: list[BacktestResult] = []
        all_trades: list[TradeResult] = []

        step = self.test_period_days
        i = start_idx + self.train_period_days + self.purge_days
        total_periods = self._planned_period_count(start_idx, end_idx)
        progress_enabled = str(
            os.getenv("AQSP_WALKFORWARD_PROGRESS", "true")
        ).strip().lower() in {"1", "true", "yes", "on"}
        period_index = 0
        while i + step <= end_idx:
            train_end_idx = i - self.purge_days - 1
            if train_end_idx < start_idx:
                i += step
                continue
            period_index += 1

            train_start = all_dates[start_idx]
            train_end = all_dates[train_end_idx]
            test_start = all_dates[i]
            test_end = all_dates[min(i + step - 1, end_idx)]
            if progress_enabled:
                print(
                    f"walkforward period {period_index}/{total_periods}: "
                    f"train={train_start}..{train_end} test={test_start}..{test_end}"
                )

            train_data = self._slice_data(normalized_data, train_start, train_end)
            test_data = self._slice_data(normalized_data, test_start, test_end)

            period_skip: list[bool] = []
            trades = self._run_single_period(
                train_data, test_data, train_end, period_skip=period_skip
            )
            skipped = bool(period_skip and period_skip[0])
            all_trades.extend(trades)

            executable = [t for t in trades if t.executable]
            returns = [t.return_pct for t in executable]
            period_result = _compute_backtest_metrics(
                returns,
                f"{test_start} to {test_end}",
                len(trades) - len(executable),
                skipped=skipped,
            )
            periods.append(period_result)

            i += step

        all_executable = [t for t in all_trades if t.executable]
        all_returns = [t.return_pct for t in all_executable]
        not_exec_count = sum(1 for t in all_trades if not t.executable)
        periods_per_year = 252.0 / max(step, 1)
        overall = _compute_aggregate_metrics(
            [p.total_return for p in periods],
            period="Overall",
            periods_per_year=periods_per_year,
            trades=len(all_returns),
            not_executable=not_exec_count,
            period_skipped=[p.skipped for p in periods],
        )
        robustness = self._calculate_robustness(periods)

        n_trials = self.n_variants
        dsr = self._calculate_deflated_sharpe(
            overall.sharpe_ratio,
            n_trials,
            len(periods),
            sharpe_is_annualized=True,
            periods_per_year=periods_per_year,
        )
        pbo = self._calculate_pbo(periods)
        dsr_active = self._deflated_sharpe_active(overall, periods_per_year)
        regime_winrates_calc: dict[str, list[float]] = {}
        for trade in all_trades:
            if trade.executable:
                regime_winrates_calc.setdefault(trade.market_regime, []).append(
                    1.0 if trade.return_pct > 0 else 0.0
                )
        regime_winrate_dict: dict[str, float] = {}
        for regime, wins in sorted(regime_winrates_calc.items()):
            regime_winrate_dict[regime] = sum(wins) / len(wins)

        return WalkForwardResult(
            periods=periods,
            overall=overall,
            robustness_score=robustness,
            parameter_std=self._calculate_parameter_std(periods),
            deflated_sharpe=dsr,
            pbo=pbo,
            regime_winrates=regime_winrate_dict,
            diagnostics=self._build_diagnostics(all_trades, self._regime_sources),
            deflated_sharpe_active=dsr_active,
        )

    def run_streaming(
        self,
        symbols: Sequence[str],
        load_batch: FrameBatchLoader,
        all_dates: Sequence[str],
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        *,
        fixed_frames: Mapping[str, pd.DataFrame] | None = None,
        batch_size: int = DEFAULT_STREAM_BATCH_SIZE,
        min_frame_rows: int = MIN_STREAM_FRAME_ROWS,
        resume_checkpoint: str | None = None,
    ) -> WalkForwardResult:
        """Run walk-forward without retaining the full market in memory.

        ``load_batch`` must return raw, point-in-time-safe frames for exactly the
        requested symbols. Each batch is scored independently and only its local
        top-N frames are retained; the final selection is then reranked across
        that bounded candidate set. This is equivalent to a global top-N for
        per-symbol scoring strategies while keeping the memory bound independent
        of the market size.
        """
        if not symbols:
            raise ValueError("No symbols available for streaming walk-forward")
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if min_frame_rows <= 0:
            raise ValueError("min_frame_rows must be positive")

        self._reset_regime_sources()
        normalized_dates = sorted({str(value)[:10] for value in all_dates if value})
        if not normalized_dates:
            raise ValueError("No dates available for streaming walk-forward")
        start_idx = (
            0
            if start_date is None
            else self._find_date_idx(normalized_dates, str(start_date)[:10])
        )
        end_idx = (
            len(normalized_dates) - 1
            if end_date is None
            else self._find_date_idx(normalized_dates, str(end_date)[:10])
        )
        if end_idx <= start_idx:
            raise ValueError("Streaming walk-forward date range is empty")

        fixed_data = self._prepare_data_views(dict(fixed_frames or {}))
        ordered_symbols = list(dict.fromkeys(str(symbol) for symbol in symbols))
        if self.benchmark_symbol:
            ordered_symbols = [
                symbol for symbol in ordered_symbols if symbol != self.benchmark_symbol
            ]
        if not ordered_symbols:
            raise ValueError("No non-benchmark symbols available for streaming run")

        periods: list[BacktestResult] = []
        all_trades: list[TradeResult] = []
        # 断点续跑：若提供 resume_checkpoint 且文件存在，载入已完成 period + trades，
        # 循环中对已完成的窗口跳过计算（见下方 window_key 跳过分支）。
        completed_windows: set[str] = set()
        checkpoint_path = resume_checkpoint
        if checkpoint_path:
            _loaded_periods, _loaded_trades, completed_windows = _load_checkpoint(
                checkpoint_path
            )
            if _loaded_periods:
                periods = _loaded_periods
                all_trades = _loaded_trades
        step = self.test_period_days
        cursor = start_idx + self.train_period_days + self.purge_days
        total_periods = self._planned_period_count(start_idx, end_idx)
        progress_enabled = str(
            os.getenv("AQSP_WALKFORWARD_PROGRESS", "true")
        ).strip().lower() in {"1", "true", "yes", "on"}
        period_index = 0

        while cursor + step <= end_idx:
            train_end_idx = cursor - self.purge_days - 1
            if train_end_idx < start_idx:
                cursor += step
                continue
            period_index += 1
            train_start = normalized_dates[start_idx]
            train_end = normalized_dates[train_end_idx]
            test_start = normalized_dates[cursor]
            test_end = normalized_dates[min(cursor + step - 1, end_idx)]
            # 断点续跑：该窗口已在上次运行中完成 → 跳过计算。
            # period_index 已在循环顶部统一 +1，这里不再重复（只跳过计算、推进 cursor）。
            window_key = f"{test_start}..{test_end}"
            if window_key in completed_windows:
                cursor += step
                continue
            if progress_enabled:
                print(
                    f"walkforward streaming period {period_index}/{total_periods}: "
                    f"train={train_start}..{train_end} test={test_start}..{test_end}"
                )

            fixed_signal = self._slice_data(fixed_data, train_start, train_end)
            if fixed_signal:
                market_regime, regime_is_bear_filter = self._resolve_market_regime(
                    fixed_signal,
                    as_of=train_end,
                )
            else:
                # 无基准帧：走兜底制度标签。🔴 兜底只给标签、不给「整期跳过」
                # 权限（见 _fallback_market_regime_from_returns 的修复说明）。
                market_returns: list[float] = []
                for chunk in _chunks(ordered_symbols, batch_size):
                    batch = self._prepare_stream_batch(
                        load_batch(chunk, train_start, test_end),
                        min_frame_rows=min_frame_rows,
                    )
                    signal_batch = self._screening_data(
                        self._slice_data(batch, train_start, train_end)
                    )
                    market_returns.extend(
                        self._market_returns_from_frames(signal_batch)
                    )
                market_regime, regime_is_bear_filter = (
                    self._fallback_market_regime_from_returns(market_returns)
                )
                self._note_regime_source("fallback")

            candidate_train: dict[str, pd.DataFrame] = {}
            candidate_test: dict[str, pd.DataFrame] = {}
            candidate_signal: dict[str, pd.DataFrame] = {}
            if not regime_is_bear_filter:
                for chunk in _chunks(ordered_symbols, batch_size):
                    batch = self._prepare_stream_batch(
                        load_batch(chunk, train_start, test_end),
                        min_frame_rows=min_frame_rows,
                    )
                    train_batch = self._slice_data(batch, train_start, train_end)
                    test_batch = self._slice_data(batch, test_start, test_end)
                    signal_batch = self._screening_data(train_batch)
                    if not signal_batch:
                        continue
                    local_selected = self._select_stocks(
                        signal_batch,
                        regime=market_regime,
                    )
                    for symbol in local_selected:
                        if symbol not in signal_batch or symbol not in test_batch:
                            continue
                        candidate_signal[symbol] = signal_batch[symbol]
                        candidate_train[symbol] = train_batch[symbol]
                        candidate_test[symbol] = test_batch[symbol]

                selected = (
                    self._select_stocks(
                        candidate_signal,
                        regime=market_regime,
                    )
                    if candidate_signal
                    else []
                )
                trades = self._run_selected_trades(
                    candidate_train,
                    candidate_test,
                    signal_date=train_end,
                    selected=selected,
                    market_regime=market_regime,
                )
            else:
                trades = []

            all_trades.extend(trades)
            executable = [trade for trade in trades if trade.executable]
            period_result = _compute_backtest_metrics(
                [trade.return_pct for trade in executable],
                f"{test_start} to {test_end}",
                len(trades) - len(executable),
                skipped=bool(regime_is_bear_filter),
            )
            periods.append(period_result)
            if checkpoint_path:
                _append_checkpoint(checkpoint_path, window_key, period_result, trades)
                completed_windows.add(window_key)
            cursor += step

        all_executable = [trade for trade in all_trades if trade.executable]
        all_returns = [trade.return_pct for trade in all_executable]
        periods_per_year = 252.0 / max(step, 1)
        overall = _compute_aggregate_metrics(
            [p.total_return for p in periods],
            period="Overall",
            periods_per_year=periods_per_year,
            trades=len(all_returns),
            not_executable=sum(1 for trade in all_trades if not trade.executable),
            period_skipped=[p.skipped for p in periods],
        )
        regime_winrates: dict[str, list[float]] = {}
        for trade in all_executable:
            regime_winrates.setdefault(trade.market_regime, []).append(
                1.0 if trade.return_pct > 0 else 0.0
            )
        # 断点续跑一致性断言：续跑完成后 periods 数应等于总期数，否则说明检查点
        # 与本次计算窗口不一致（可能检查点损坏/参数变化），打印告警以便人工核查。
        if checkpoint_path and len(periods) != total_periods:
            _LOGGER.warning(
                "walkforward resume mismatch: loaded+computed periods=%d, "
                "total_periods=%d; checkpoint may be stale or params changed",
                len(periods),
                total_periods,
            )
        return WalkForwardResult(
            periods=periods,
            overall=overall,
            robustness_score=self._calculate_robustness(periods),
            parameter_std=self._calculate_parameter_std(periods),
            deflated_sharpe=self._calculate_deflated_sharpe(
                overall.sharpe_ratio,
                self.n_variants,
                len(periods),
                sharpe_is_annualized=True,
                periods_per_year=periods_per_year,
            ),
            pbo=self._calculate_pbo(periods),
            regime_winrates={
                regime: sum(values) / len(values)
                for regime, values in sorted(regime_winrates.items())
            },
            diagnostics=self._build_diagnostics(all_trades, self._regime_sources),
            deflated_sharpe_active=self._deflated_sharpe_active(
                overall, periods_per_year
            ),
        )

    def _prepare_stream_batch(
        self,
        data: Mapping[str, pd.DataFrame],
        *,
        min_frame_rows: int,
    ) -> dict[str, pd.DataFrame]:
        normalized = self._prepare_data_views(dict(data))
        prepared: dict[str, pd.DataFrame] = {}
        for symbol, frame in normalized.items():
            if frame is None or frame.empty or len(frame) < min_frame_rows:
                continue
            prepared[str(symbol)] = frame
        return prepared

    @staticmethod
    def _market_returns_from_frames(
        data: Mapping[str, pd.DataFrame],
    ) -> list[float]:
        returns: list[float] = []
        for frame in data.values():
            if len(frame) < 20:
                continue
            recent = frame.tail(20)
            first = float(recent.iloc[0]["close"])
            last = float(recent.iloc[-1]["close"])
            if first > 0:
                returns.append((last - first) / first)
        return returns

    @staticmethod
    def _fallback_market_regime_from_returns(
        market_returns: Sequence[float],
    ) -> tuple[str, bool]:
        """无基准（或 HMM 异常）时的**兜底制度标签**。

        🔴 2026-12-01 修复：本函数**不再返回 ``True``**（即不再决定「整期跳过」）。

        缺陷现场：streaming gate 命令 ``--benchmark-symbol`` 为空 ⇒ ``fixed_frames``
        为空 ⇒ 每期走本兜底；而 HMM 主路径恒返回 ``False``，本兜底是**唯一**
        能返回 ``True`` 的分支。于是「全样本近 20 日横截面均涨幅 < -2%」这个
        粗糙代理判定，直接把整期空仓 —— 实测 gate 产物 ``skipped_periods=7/20``
        全部出自这里，而生产侧市场择时早已按 #552 关闭。即：**回测里 35% 的
        时间根本没跑策略，且这个决定从未被任何设计文档或阈值配置授权**。

        修复原则：兜底判定的是「市场状态标签」（供 regime 权重调整用），它
        **无权**决定「整期不开仓」。跳过整期是资金级决策，必须有显式授权
        （阈值配置 + walk-forward 验证），不能由数据缺失路径顺手产生。
        """
        if not market_returns:
            return "unknown", False
        average = sum(market_returns) / len(market_returns)
        if average < -0.02:
            return "defensive_bear", False
        if average < -0.005:
            return "defensive_bear", False
        if average < 0.005:
            return "rotation_sideways", False
        return "aggressive_bull", False

    def _planned_period_count(self, start_idx: int, end_idx: int) -> int:
        step = self.test_period_days
        cursor = start_idx + self.train_period_days + self.purge_days
        count = 0
        while cursor + step <= end_idx:
            if cursor - self.purge_days - 1 >= start_idx:
                count += 1
            cursor += step
        return count

    def _prepare_data_views(
        self, data: Dict[str, pd.DataFrame]
    ) -> Dict[str, pd.DataFrame]:
        prepared: dict[str, pd.DataFrame] = {}
        for symbol, df in data.items():
            if df is None or df.empty:
                continue
            audit = validate_backtest_frame(df, symbol=str(symbol))
            if not audit.ok:
                raise ValueError("; ".join(audit.blockers))
            ordered = df.sort_values("date").reset_index(drop=True).copy()
            ordered.attrs["_aqsp_date_keys"] = ordered["date"].astype(str).tolist()
            prepared[symbol] = ordered
        return prepared

    def _collect_all_dates(self, data: Dict[str, pd.DataFrame]) -> list[str]:
        dates: set[str] = set()
        for df in data.values():
            if df is not None and not df.empty:
                dates.update(self._date_keys(df))
        return sorted(dates)

    def _find_date_idx(self, dates: list[str], target: str) -> int:
        idx = bisect.bisect_left(dates, target)
        if idx >= len(dates):
            return len(dates) - 1
        return idx

    def _slice_data(
        self, data: Dict[str, pd.DataFrame], start_date: str, end_date: str
    ) -> Dict[str, pd.DataFrame]:
        result: dict[str, pd.DataFrame] = {}
        for symbol, df in data.items():
            if df is None or df.empty:
                continue
            date_keys = self._date_keys(df)
            left = bisect.bisect_left(date_keys, start_date)
            right = bisect.bisect_right(date_keys, end_date)
            if left < right:
                sliced = df.iloc[left:right]
                result[symbol] = sliced.copy()
        return result

    def _run_single_period(
        self,
        train_data: Dict[str, pd.DataFrame],
        test_data: Dict[str, pd.DataFrame],
        signal_date: str,
        *,
        period_skip: list[bool] | None = None,
    ) -> list[TradeResult]:
        """跑一个信号日。返回值契约不变（仍是 trades 列表）。

        ``period_skip`` 是可选**探针**：非 None 时每次调用恰好追加一个布尔值，
        标记本期是否被熊市过滤整期跳过。仅用于让调用方区分「跳过」与「真实 0
        有效交易期」——二者 trades 都是空列表，无法从返回值分辨。
        """
        trades: list[TradeResult] = []

        signal_data: dict[str, pd.DataFrame] = {}
        for symbol, df in train_data.items():
            hist = self._slice_until(df, signal_date)
            if not hist.empty:
                signal_data[symbol] = hist

        if not signal_data:
            if period_skip is not None:
                period_skip.append(False)
            return trades

        market_regime, regime_is_bear_filter = self._resolve_market_regime(
            signal_data, as_of=signal_date
        )
        # Keep the historical safety filter, but label the trade with the same
        # canonical regime used by the live runtime whenever a benchmark exists.
        if period_skip is not None:
            period_skip.append(bool(regime_is_bear_filter))
        if regime_is_bear_filter:
            return trades

        selected = self._select_stocks(
            self._screening_data(signal_data),
            regime=market_regime,
        )

        if self.crash_protection and market_regime == "crash":
            reduced_n = max(1, self.top_n // 2)
            selected = selected[:reduced_n]

        return self._run_selected_trades(
            train_data,
            test_data,
            signal_date=signal_date,
            selected=selected,
            market_regime=market_regime,
        )

    def _run_selected_trades(
        self,
        train_data: Mapping[str, pd.DataFrame],
        test_data: Mapping[str, pd.DataFrame],
        *,
        signal_date: str,
        selected: Sequence[str],
        market_regime: str,
    ) -> list[TradeResult]:
        trades: list[TradeResult] = []
        for symbol in selected:
            if symbol not in test_data:
                continue
            test_df = test_data[symbol]
            if test_df.empty:
                continue

            train_sym = train_data.get(symbol)
            if train_sym is None or train_sym.empty:
                continue
            prev_rows = self._slice_until(train_sym, signal_date)
            if prev_rows.empty:
                continue
            prev_close = float(prev_rows.iloc[-1]["close"])

            entry_bar = test_df.iloc[0]
            entry_date = str(entry_bar["date"])

            executable, reason = _check_executable(entry_bar, prev_close, symbol)
            if not executable:
                trades.append(
                    TradeResult(
                        symbol=symbol,
                        signal_date=signal_date,
                        entry_date=entry_date,
                        exit_date=entry_date,
                        entry_price=0.0,
                        exit_price=0.0,
                        return_pct=0.0,
                        exit_reason=reason,
                        market_regime=market_regime,
                        executable=False,
                    )
                )
                continue

            entry_price = float(entry_bar["open"]) * (1 + self.slippage_bps / 10000)

            stop_pct, take_profit_pct = self._resolve_exit_parameters(
                prev_rows, entry_price
            )
            stop_loss = entry_price * (1 - stop_pct)
            take_profit = entry_price * (1 + take_profit_pct)

            horizon_df = test_df.iloc[: self.horizon_days]
            if self.use_tiered_stop:
                exit_bar, exit_price, exit_reason = _resolve_exit_tiered(
                    horizon_df, entry_price, stop_pct, self.slippage_bps
                )
            else:
                exit_bar, exit_price, exit_reason = _resolve_exit(
                    horizon_df, stop_loss, take_profit, self.slippage_bps
                )

            fee_pct = self.fee_bps / 100
            gross_pct = (exit_price - entry_price) / entry_price * 100
            ret = gross_pct - fee_pct
            if self.sell_fee_bps is not None:
                # net 口径：补卖出端佣金+印花税（legacy 缺口 13bp/笔）。
                ret -= self.sell_fee_bps / 100

            trades.append(
                TradeResult(
                    symbol=symbol,
                    signal_date=signal_date,
                    entry_date=entry_date,
                    exit_date=str(exit_bar["date"]),
                    entry_price=round(entry_price, 4),
                    exit_price=round(exit_price, 4),
                    return_pct=round(ret, 4),
                    gross_return_pct=round(gross_pct, 4),
                    exit_reason=exit_reason,
                    market_regime=market_regime,
                    executable=True,
                )
            )

        return trades

    def _resolve_market_regime(
        self,
        signal_data: Dict[str, pd.DataFrame],
        *,
        as_of: str | None = None,
    ) -> tuple[str, bool]:
        """Resolve regime from data available at the signal cutoff only."""
        benchmark = self._benchmark_symbol_for(signal_data)
        if benchmark:
            try:
                detect_kwargs = {
                    "benchmark_symbol": benchmark,
                    "thresholds": getattr(self.strategy, "thresholds", None),
                }
                if (
                    "as_of"
                    in inspect.signature(detect_runtime_regime_context).parameters
                ):
                    detect_kwargs["as_of"] = as_of
                context = detect_runtime_regime_context(signal_data, **detect_kwargs)
                regime = canonicalize_regime(str(context.regime or "unknown"))
                self._note_regime_source("hmm")
                return regime, False
            except Exception:
                # A malformed historical benchmark falls back to breadth rather
                # than silently using data outside the training cutoff.
                pass
        self._note_regime_source("fallback")
        return self._fallback_market_regime(signal_data)

    def _select_stocks(
        self,
        data: Dict[str, pd.DataFrame],
        *,
        regime: str,
    ) -> list[str]:
        """Pass the cutoff regime without breaking legacy strategy adapters."""
        selector = self.strategy.select_stocks
        try:
            parameters = inspect.signature(selector).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "regime" in parameters:
            return list(selector(data, n=self.top_n, regime=regime))
        return list(selector(data, n=self.top_n))

    def _risk_thresholds(self) -> RiskThresholds:
        thresholds = getattr(self.strategy, "thresholds", None)
        risk = getattr(thresholds, "risk", None)
        return risk if isinstance(risk, RiskThresholds) else RiskThresholds()

    def _resolve_exit_parameters(
        self,
        signal_frame: pd.DataFrame,
        entry_price: float,
    ) -> tuple[float, float]:
        risk = self._risk_thresholds()
        if self.stop_loss_pct is not None:
            stop_pct = float(self.stop_loss_pct)
        else:
            atr = _compute_atr(signal_frame, period=risk.dynamic_stop_atr_period)
            multiplier = (
                float(self.atr_stop_multiplier)
                if self.atr_stop_multiplier is not None
                else float(risk.dynamic_stop_atr_multiplier)
            )
            atr_pct = atr * multiplier / entry_price if entry_price > 0 else 0.0
            stop_pct = atr_pct if atr_pct > 0 else float(risk.dynamic_stop_fallback_pct)
            stop_pct = min(stop_pct, float(risk.single_stock_stop_pct))
        take_profit_pct = (
            float(self.take_profit_pct)
            if self.take_profit_pct is not None
            else float(risk.profit_take_threshold_pct)
        )
        return max(0.0, stop_pct), max(0.0, take_profit_pct)

    def _benchmark_symbol_for(self, signal_data: Dict[str, pd.DataFrame]) -> str | None:
        benchmark = self.benchmark_symbol
        if benchmark is None and "000300" in signal_data:
            benchmark = "000300"
        return benchmark if benchmark and benchmark in signal_data else None

    def _screening_data(
        self, signal_data: Dict[str, pd.DataFrame]
    ) -> Dict[str, pd.DataFrame]:
        benchmark = self._benchmark_symbol_for(signal_data)
        if benchmark is None:
            return signal_data
        return {
            symbol: frame
            for symbol, frame in signal_data.items()
            if symbol != benchmark
        }

    @staticmethod
    def _fallback_market_regime(
        signal_data: Dict[str, pd.DataFrame],
    ) -> tuple[str, bool]:
        return WalkForwardTester._fallback_market_regime_from_returns(
            WalkForwardTester._market_returns_from_frames(signal_data)
        )

    @staticmethod
    def _date_keys(df: pd.DataFrame) -> list[str]:
        cached = df.attrs.get("_aqsp_date_keys")
        if isinstance(cached, list):
            return cached
        values = df["date"].astype(str).tolist()
        df.attrs["_aqsp_date_keys"] = values
        return values

    def _slice_until(self, df: pd.DataFrame, end_date: str) -> pd.DataFrame:
        date_keys = self._date_keys(df)
        right = bisect.bisect_right(date_keys, end_date)
        if right <= 0:
            return df.iloc[0:0]
        return df.iloc[:right]

    @staticmethod
    def _calculate_robustness(periods: list[BacktestResult]) -> float:
        if len(periods) < 2:
            return 0.0
        period_returns = [p.total_return for p in periods if p.total_return != 0]
        if not period_returns:
            return 0.0
        mean_return = float(np.mean(period_returns))
        std_return = float(np.std(period_returns))
        consistency = 1.0 - (std_return / (abs(mean_return) + 1e-6))
        return max(0.0, min(1.0, consistency))

    @staticmethod
    def _calculate_parameter_std(periods: list[BacktestResult]) -> float:
        if len(periods) < 2:
            return 0.0
        returns = np.array([p.total_return for p in periods])
        return float(np.std(returns))

    @staticmethod
    def _build_diagnostics(
        trades: list[TradeResult],
        regime_sources: dict[str, int] | None = None,
    ) -> WalkForwardDiagnostics:
        executable = [trade for trade in trades if trade.executable]
        not_executable = [trade for trade in trades if not trade.executable]

        symbol_returns: dict[str, list[float]] = {}
        exit_reason_counts: dict[str, int] = {}
        not_exec_reason_counts: dict[str, int] = {}
        gross_values = [t.gross_return_pct for t in executable if t.gross_return_pct is not None]
        gross_known = len(gross_values) == len(executable)
        for trade in executable:
            symbol_returns.setdefault(trade.symbol, []).append(trade.return_pct)
            exit_reason_counts[trade.exit_reason] = (
                exit_reason_counts.get(trade.exit_reason, 0) + 1
            )

        for trade in not_executable:
            not_exec_reason_counts[trade.exit_reason] = (
                not_exec_reason_counts.get(trade.exit_reason, 0) + 1
            )

        worst_symbols = tuple(
            sorted(
                (
                    (
                        symbol,
                        len(returns),
                        round(float(np.mean(returns)), 4),
                        round(float(sum(returns)), 4),
                    )
                    for symbol, returns in symbol_returns.items()
                ),
                key=lambda item: (item[3], item[2], item[0]),
            )[:10]
        )

        return WalkForwardDiagnostics(
            total_trades=len(trades),
            executable_trades=len(executable),
            not_executable=len(not_executable),
            worst_symbols=worst_symbols,
            exit_reason_counts=tuple(sorted(exit_reason_counts.items())),
            not_executable_reason_counts=tuple(sorted(not_exec_reason_counts.items())),
            regime_source_counts=tuple(sorted((regime_sources or {}).items())),
            gross_return_sum=(
                round(sum(gross_values), 4)
                if gross_known and gross_values
                else None
            ),
            net_return_sum=(
                round(sum(t.return_pct for t in executable), 4)
                if gross_known and gross_values
                else None
            ),
        )

    @staticmethod
    def _calculate_deflated_sharpe(
        sharpe: float,
        n_trials: int,
        n_obs: int,
        skew: float = 0.0,
        kurtosis: float = 3.0,
        sharpe_is_annualized: bool = True,
        periods_per_year: float = 252.0,
    ) -> float:
        """Deflated Sharpe Ratio (Bailey & López de Prado 2014, eq. 8).

        Returns the **deflated test statistic** (z-score), not the
        probability Φ(z). This matches CONSTITUTION §1.3 #12's gate
        semantics (`DSR > 1.0`), which is only meaningful for an unbounded
        z-statistic — Φ(z) is bounded in [0, 1].

        Replaces the previous implementation `psr * (1 - log(2^n - 1)/n)`
        which collapsed to ≈ 0.3069 for any `n_trials ≥ 10`, making the
        gate mathematically unreachable.

        Form (per-period units):

            σ_SR   = √( (1 − γ_3·SR + (γ_4 − 1)/4·SR²) / (T − 1) )
            SR*/σ  = (1 − γ_E)·Φ⁻¹(1 − 1/N) + γ_E·Φ⁻¹(1 − 1/(N·e))
            z      = SR/σ_SR  −  SR*/σ

        SR is converted to per-period units when `sharpe_is_annualized=True`.
        Higher z = the observed Sharpe sits further above the deflated
        benchmark; z > 1 corresponds roughly to a one-sided 84% confidence
        that the strategy is real after deflating for `n_trials` selections.
        """
        if n_trials <= 1 or n_obs <= 1:
            return 0.0

        sr = (
            float(sharpe) / float(np.sqrt(periods_per_year))
            if sharpe_is_annualized
            else float(sharpe)
        )
        n = max(int(n_trials), 2)
        t_obs = max(int(n_obs), 2)

        # σ_SR — standard error of the Sharpe ratio estimator (per-period units)
        sigma_sq = (1.0 - skew * sr + (kurtosis - 1.0) / 4.0 * sr * sr) / (t_obs - 1)
        if sigma_sq <= 0.0:
            sigma_sq = 1e-12
        sigma_sr = float(np.sqrt(sigma_sq))

        # Expected maximum of N iid SR estimates (in σ_SR units)
        EULER = 0.5772156649015329
        z1 = _norm_ppf(1.0 - 1.0 / n)
        z2 = _norm_ppf(1.0 - 1.0 / (n * float(np.e)))
        threshold_in_sigma = (1.0 - EULER) * z1 + EULER * z2

        z_stat = sr / sigma_sr - threshold_in_sigma
        return round(float(z_stat), 4)

    def _deflated_sharpe_active(
        self, overall: BacktestResult, periods_per_year: float
    ) -> float | None:
        """C4：跳过期剔除后用活跃期数重算的 DSR。无跳过期返回 ``None``。

        实测（32 期 + 追加 20 期跳过的合成序列）：DSR 对跳过期**近似不敏感**
        （−2.8042 → −2.8051），因为 ``n_obs`` 变大带来的 σ_SR 收缩与 Sharpe 向 0
        的衰减大致抵消。把它算出来并展示，是为了**证明**这件事 —— 防止把「有跳过
        期」误读成「门禁被放松」。
        """
        if overall.skipped_periods <= 0 or overall.active_periods <= 1:
            return None
        return self._calculate_deflated_sharpe(
            overall.sharpe_ratio_active,
            self.n_variants,
            overall.active_periods,
            sharpe_is_annualized=True,
            periods_per_year=periods_per_year,
        )

    @staticmethod
    def _calculate_pbo(periods: list[BacktestResult]) -> float | None:
        return WalkForwardTester.calculate_cscv_pbo_from_single(periods)

    @staticmethod
    def calculate_cscv_pbo(
        returns_matrix: np.ndarray, s: int = 10
    ) -> tuple[float, dict]:
        """Combinatorially Symmetric Cross-Validation (CSCV) PBO。

        口径说明（参见 reports/pbo-attribution-2026-09-07.md §3.1）：

        - 返回的 ``pbo``（主口径）= mean(λ ≤ 0)，即训练最优变体在测试集排名
          **不优于中位数**（rank 恰好中位时 ω=0.5、λ=0）的比例。这是
          Bailey & López de Prado 的原始定义，作为 gate 门禁判定的唯一依据。
        - ``details["pbo_strict"]``（对照口径）= mean(λ < 0)，把「恰好中位」的
          中性组合剔除后的严格读数，仅用于对照展示，**不参与 gate 判定**。
        - ``details["n_lambda_eq_0"]`` 显式暴露中性组合数，供小 N 场景评估
          λ 网格离散化造成的偏置。二者绝不可反向用于「调低门禁」——那属于
          数据窥探红线。
        """
        t, n = returns_matrix.shape
        if n < 2:
            raise ValueError("CSCV requires N >= 2 strategy configurations")
        if t < s:
            raise ValueError(f"returns_matrix rows ({t}) must be >= S ({s})")

        block_size = t // s
        if block_size < 2:
            raise ValueError(
                f"Block size ({block_size}) must be >= 2; reduce S or increase T"
            )

        trimmed = returns_matrix[: block_size * s]
        blocks = trimmed.reshape(s, block_size, n)

        from itertools import combinations

        combos = list(combinations(range(s), s // 2))
        n_combos = len(combos)

        lambdas = []
        for train_indices in combos:
            test_indices = [i for i in range(s) if i not in train_indices]

            train_matrix = np.concatenate([blocks[i] for i in train_indices], axis=0)
            test_matrix = np.concatenate([blocks[i] for i in test_indices], axis=0)

            train_sr = np.array(
                [
                    _sample_sharpe_ratio(train_matrix[:, j], annualized=False)
                    for j in range(n)
                ]
            )
            test_sr = np.array(
                [
                    _sample_sharpe_ratio(test_matrix[:, j], annualized=False)
                    for j in range(n)
                ]
            )

            n_star = int(np.argmax(train_sr))

            ranks = np.argsort(np.argsort(test_sr))
            omega = (ranks[n_star] + 1) / (n + 1)

            omega = max(1e-10, min(1 - 1e-10, omega))
            lam = np.log(omega / (1 - omega))
            lambdas.append(float(lam))

        lambdas_arr = np.array(lambdas)
        n_le_0 = int(np.sum(lambdas_arr <= 0))
        n_lt_0 = int(np.sum(lambdas_arr < 0))
        pbo = float(n_le_0 / len(lambdas_arr))
        pbo_strict = float(n_lt_0 / len(lambdas_arr))

        warnings: list[str] = []
        if block_size < 4:
            warnings.append(
                f"block_size={block_size} < 4: 每块仅 {block_size} 个周期，"
                f"train/test Sharpe 估计噪声极大，PBO 读数方差高；"
                f"建议拉长回测区间使 T >= 40（block_size >= 4）"
            )
        if n < 8:
            warnings.append(
                f"n_variants={n} < 8: λ 网格粗糙（仅 {n} 档），"
                f"中性组合（λ=0）占比偏高时 PBO 易系统性向上偏置；"
                f"建议扩 grid 到 N >= 8 提升 rank 分辨率"
            )

        if len(lambdas_arr) > 0:
            percentiles = np.percentile(lambdas_arr, [25, 50, 75])
            lambda_p25, lambda_p50, lambda_p75 = (
                float(percentiles[0]),
                float(percentiles[1]),
                float(percentiles[2]),
            )
        else:
            lambda_p25, lambda_p50, lambda_p75 = 0.0, 0.0, 0.0

        details = {
            "n_combos": n_combos,
            "n_lambda_le_0": n_le_0,
            "n_lambda_lt_0": n_lt_0,
            "n_lambda_eq_0": n_le_0 - n_lt_0,
            "pbo_strict": round(pbo_strict, 4),
            "lambda_median": lambda_p50,
            "lambda_mean": float(np.mean(lambdas_arr)),
            "lambda_std": float(np.std(lambdas_arr)),
            "lambda_p25": lambda_p25,
            "lambda_p75": lambda_p75,
            "s": s,
            "block_size": block_size,
            "t_trimmed": block_size * s,
            "n_variants": n,
            "cscv_reliability": "ok" if not warnings else "degraded",
            "cscv_warnings": tuple(warnings),
        }
        return round(pbo, 4), details

    @staticmethod
    def calculate_cscv_pbo_from_single(
        periods: list[BacktestResult], s: int = 10
    ) -> float | None:
        """单序列回测的 PBO 计算。

        真 CSCV 要求 N>=2 个变体组合（多变体 walkforward），单策略场景
        `calculate_cscv_pbo` 会抛 ValueError。**返回 None 表示「无法做有效 CSCV」**，
        调用方需显式区分 None 与 0.0，避免把「无法计算」伪装成「零过拟合」。
        参见宪法 §17.7（禁止 N=1 伪 CSCV）。
        """
        if len(periods) < 2:
            return None
        returns = np.array([[p.total_return] for p in periods])
        try:
            pbo, _ = WalkForwardTester.calculate_cscv_pbo(returns, s=s)
            return pbo
        except ValueError:
            return None

    def print_report(self, result: WalkForwardResult) -> None:
        print("=" * 60)
        print("Walk-Forward 回测报告")
        print("=" * 60)
        print(f"稳健性评分: {result.robustness_score:.2%}")
        print(f"参数标准差: {result.parameter_std:.4f}")
        print(f"Deflated Sharpe Ratio: {result.deflated_sharpe:.4f}")
        pbo_repr = (
            "N/A（单策略需 grid 多变体 CSCV）"
            if result.pbo is None
            else f"{result.pbo:.2%}"
        )
        print(f"PBO (过拟合概率): {pbo_repr}")
        print("-" * 60)
        print("整体表现:")
        print(f"  总收益: {result.overall.total_return:.2%}")
        print(f"  年化收益: {result.overall.annual_return:.2%}")
        print(f"  最大回撤: {result.overall.max_drawdown:.2%}")
        print(f"  Sharpe: {result.overall.sharpe_ratio:.2f}")
        print(f"  胜率: {result.overall.win_rate:.2%}")
        print(f"  盈利因子: {result.overall.profit_factor:.2f}")
        print(f"  交易次数: {result.overall.trades}")
        print(f"  不可成交: {result.overall.not_executable}")
        if result.regime_winrates:
            print("-" * 60)
            print("分 Regime 胜率:")
            for regime, wr in sorted(result.regime_winrates.items()):
                print(f"  {regime}: {wr:.2%}")
        print("-" * 60)
        print("分阶段表现:")
        for period in result.periods[:5]:
            print(
                f"  {period.period}: 收益 {period.total_return:.2%}, "
                f"Sharpe {period.sharpe_ratio:.2f}, "
                f"交易 {period.trades}, 不可成交 {period.not_executable}"
            )
        if len(result.periods) > 5:
            print(f"  ... 还有 {len(result.periods) - 5} 个阶段")
        print("=" * 60)


def _check_executable(
    entry_bar: pd.Series, prev_close: float, symbol: str = ""
) -> tuple[bool, str]:
    name = entry_bar.get("name") if hasattr(entry_bar, "get") else None
    if name is None or bool(pd.isna(name)):
        name = ""
    return _ledger_check_executable(
        entry_bar, prev_close, {"symbol": symbol, "name": str(name)}
    )


def _resolve_exit(
    window: pd.DataFrame,
    stop_loss: float,
    take_profit: float,
    slippage_bps: float,
) -> tuple[pd.Series, float, str]:
    """Resolve exit bar/price/reason from a horizon window.

    A-share T+1 semantics: the entry bar (``window.iloc[0]``) is the bar at
    which the position was opened; it cannot be exited on the same bar. We
    therefore start scanning from the **second bar** onward. If the window
    contains only the entry bar, the position is carried to the close of that
    bar (``hold_period_close``), matching the ``variant_account`` engine's
    ``available_quantity`` rollover.
    """
    slippage = slippage_bps / 10000
    if len(window) <= 1:
        last = window.iloc[-1]
        return last, float(last["close"]) * (1 - slippage), "hold_period_close"
    for bar in window.iloc[1:].itertuples(index=False, name="PriceBar"):
        bar_close = float(getattr(bar, "close"))
        low = float(getattr(bar, "low", bar_close))
        high = float(getattr(bar, "high", bar_close))
        if stop_loss > 0 and low <= stop_loss:
            return pd.Series(bar._asdict()), stop_loss * (1 - slippage), "stop_loss"
        if take_profit > 0 and high >= take_profit:
            return pd.Series(bar._asdict()), take_profit * (1 - slippage), "take_profit"
    last = window.iloc[-1]
    return last, float(last["close"]) * (1 - slippage), "hold_period_close"


def _compute_atr(frame: pd.DataFrame, *, period: int) -> float:
    """Compute ATR using only bars available at the signal cutoff."""
    if frame.empty or not {"high", "low", "close"}.issubset(frame.columns):
        return 0.0
    ordered = frame.sort_values("date")
    high = pd.to_numeric(ordered["high"], errors="coerce")
    low = pd.to_numeric(ordered["low"], errors="coerce")
    close = pd.to_numeric(ordered["close"], errors="coerce")
    previous_close = close.shift(1)
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    true_range = true_range.dropna()
    if true_range.empty:
        return 0.0
    window = max(1, int(period))
    return float(true_range.tail(window).mean())


def _resolve_exit_tiered(
    window: pd.DataFrame,
    entry_price: float,
    hard_stop_pct: float,
    slippage_bps: float,
) -> tuple[pd.Series, float, str]:
    """Tiered partial-exit with A-share T+1 semantics.

    See :func:`_resolve_exit` for the entry-bar skip rationale. The tiered
    logic applies identically, but starts from the second bar onward.
    """
    slippage = slippage_bps / 10000
    hard_stop = entry_price * (1 - hard_stop_pct)
    remaining_weight = 1.0
    weighted_exit = 0.0
    exit_bar = None

    if len(window) <= 1:
        last = window.iloc[-1]
        close = float(last["close"]) * (1 - slippage)
        return last, close, "hold_period_close"

    for bar in window.iloc[1:].itertuples(index=False, name="PriceBar"):
        bar_series = pd.Series(bar._asdict())
        low = float(getattr(bar, "low", getattr(bar, "close")))
        close = float(getattr(bar, "close"))
        drop_pct = (entry_price - low) / entry_price

        if drop_pct >= hard_stop_pct and remaining_weight > 0:
            exit_price = hard_stop * (1 - slippage)
            weighted_exit += remaining_weight * exit_price
            return bar_series, weighted_exit, "hard_stop"

        if drop_pct >= 0.02 and remaining_weight > 0.9:
            reduce = 0.20
            exit_price = entry_price * 0.98 * (1 - slippage)
            weighted_exit += reduce * exit_price
            remaining_weight -= reduce

        elif drop_pct >= 0.0 and remaining_weight > 0.9:
            reduce = 0.10
            exit_price = entry_price * (1 - drop_pct) * (1 - slippage)
            weighted_exit += reduce * exit_price
            remaining_weight -= reduce

        if remaining_weight <= 0:
            return bar_series, weighted_exit, "tiered_exit"

    if remaining_weight > 0:
        last = window.iloc[-1]
        close = float(last["close"]) * (1 - slippage)
        weighted_exit += remaining_weight * close
        return last, weighted_exit, "hold_period_close"

    return exit_bar, weighted_exit, "tiered_exit"


def _sample_sharpe_ratio(
    values: np.ndarray,
    *,
    annualized: bool,
    periods_per_year: int = 252,
    zero_std_epsilon: float = 1e-12,
) -> float:
    if values.size == 0:
        return 0.0
    mean_value = float(np.mean(values))
    std_value = float(np.std(values))
    if not np.isfinite(mean_value) or not np.isfinite(std_value):
        return 0.0
    if std_value <= zero_std_epsilon:
        return 0.0
    scale = float(np.sqrt(periods_per_year)) if annualized else 1.0
    return float(mean_value / std_value * scale)


def _compute_backtest_metrics(
    returns: list[float],
    period: str,
    not_executable: int = 0,
    *,
    trading_days: int | None = None,
    periods_per_year: float = 252.0,
    skipped: bool = False,
) -> BacktestResult:
    """单期指标：``total_return`` 为 top_n 并行持仓的**等权组合收益**。

    一个信号日的 top_n 只股票是同时买入、并行持有的，组合收益应取等权平均，
    而不是 ``np.cumprod`` 串行复利。旧实现把并行持仓误当串行滚仓，放大了收益
    并污染 PBO/DSR 的输入（参见 reports/pbo-attribution-2026-09-07.md §3.2）。
    跨期 annual/sharpe/max_drawdown 由 :func:`_compute_aggregate_metrics` 计算，
    本函数仅承担单期口径。

    ``skipped=True`` 表示该期被熊市过滤**整期跳过**（策略空仓），其全零指标
    与「真实 0 有效交易期」同形但语义不同 —— 只有前者会被聚合层排除出波动率/
    胜率口径。
    """
    if not returns:
        return BacktestResult(
            period=period,
            total_return=0.0,
            annual_return=0.0,
            max_drawdown=0.0,
            sharpe_ratio=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            trades=0,
            not_executable=not_executable,
            skipped=skipped,
            skipped_periods=1 if skipped else 0,
            active_periods=0,
        )
    arr = np.array(returns) / 100.0
    total_return = float(np.mean(arr))
    n = len(returns)
    span = trading_days if trading_days and trading_days > 0 else n
    annual_return = float((1 + total_return) ** (periods_per_year / span) - 1)
    wins = sum(1 for r in returns if r > 0)
    win_rate = wins / n
    pos_sum = float(np.sum(arr[arr > 0])) if any(r > 0 for r in returns) else 0.0
    neg_sum = float(np.sum(arr[arr < 0])) if any(r < 0 for r in returns) else 0.0
    profit_factor = pos_sum / abs(neg_sum) if neg_sum != 0 else 0.0
    return BacktestResult(
        period=period,
        total_return=round(total_return, 6),
        annual_return=round(annual_return, 6),
        max_drawdown=0.0,
        sharpe_ratio=0.0,
        win_rate=round(win_rate, 4),
        profit_factor=round(profit_factor, 4),
        trades=n,
        not_executable=not_executable,
        skipped=skipped,
        skipped_periods=1 if skipped else 0,
        active_periods=0 if skipped else 1,
        sharpe_ratio_active=0.0,
        win_rate_active=round(win_rate, 4),
    )


def _compute_aggregate_metrics(
    period_returns: list[float],
    *,
    period: str,
    periods_per_year: float,
    trades: int,
    not_executable: int,
    period_skipped: Sequence[bool] | None = None,
) -> BacktestResult:
    """跨期组合层指标：基于各期等权组合收益序列（小数）。

    每个 period 贡献一个组合收益点，相邻 period 之间资金滚动（``np.cumprod``
    跨期复合是**正确**的，因为 period 之间是串行时间）。年化按 ``periods_per_year``
    折算，Sharpe 用跨期收益序列、以 ``sqrt(periods_per_year)`` 年化。这是 DSR
    与 overall 展示的正确口径。

    ``period_skipped`` 与 ``period_returns`` **等长**，标记哪些期是熊市过滤跳过
    期（策略空仓）。**主指标口径逐位不变**（0 收益期照旧进 ``cumprod``：空仓在
    组合收益上确实贡献 0）。跳过期只额外产出 ``sharpe_ratio_active`` /
    ``win_rate_active``，把「空仓不是一次投资判断」这件事从胜率/波动率分母里剔除
    —— 旧口径下跳过期被计成「非胜」，win_rate 被系统性低估。长度不一致 →
    fail-closed 抛错，绝不静默按最长序列截断。
    """
    skipped_flags = list(period_skipped) if period_skipped is not None else []
    if skipped_flags and len(skipped_flags) != len(period_returns):
        raise ValueError(
            "period_skipped must align with period_returns: "
            f"{len(skipped_flags)} != {len(period_returns)}"
        )
    skipped_periods = sum(1 for flag in skipped_flags if flag)
    active_returns = [
        value
        for value, flag in zip(period_returns, skipped_flags)
        if not flag
    ]
    if skipped_flags and not active_returns:
        # 全部期都被跳过 → 没有任何活跃期，活跃口径指标无意义，不得回落到主序列
        # 假装「有活跃期」（那会把「根本没跑」伪装成「正常读数」）。
        stats_returns: list[float] = []
    else:
        # 无标记（旧调用方，等价于全部活跃）→ 与主序列一致。
        stats_returns = active_returns or list(period_returns)
    if not period_returns:
        return BacktestResult(
            period=period,
            total_return=0.0,
            annual_return=0.0,
            max_drawdown=0.0,
            sharpe_ratio=0.0,
            win_rate=0.0,
            profit_factor=0.0,
            trades=trades,
            not_executable=not_executable,
            skipped=skipped_periods > 0,
            skipped_periods=skipped_periods,
            active_periods=0,
        )
    arr = np.array(period_returns, dtype=float)
    equity = np.cumprod(1 + arr)
    total_return = float(equity[-1] - 1)
    n_periods = len(arr)
    annual_return = float((1 + total_return) ** (periods_per_year / n_periods) - 1)
    running_max = np.maximum.accumulate(equity)
    max_drawdown = float((1 - equity / running_max).max())
    sharpe_ratio = _sample_sharpe_ratio(
        arr, annualized=True, periods_per_year=periods_per_year
    )
    wins = sum(1 for r in period_returns if r > 0)
    win_rate = wins / n_periods
    pos_sum = float(np.sum(arr[arr > 0])) if any(r > 0 for r in period_returns) else 0.0
    neg_sum = float(np.sum(arr[arr < 0])) if any(r < 0 for r in period_returns) else 0.0
    profit_factor = pos_sum / abs(neg_sum) if neg_sum != 0 else 0.0
    active_arr = np.array(stats_returns, dtype=float)
    if stats_returns:
        sharpe_ratio_active = _sample_sharpe_ratio(
            active_arr, annualized=True, periods_per_year=periods_per_year
        )
        win_rate_active = sum(1 for r in stats_returns if r > 0) / len(stats_returns)
    else:
        sharpe_ratio_active = 0.0
        win_rate_active = 0.0
    return BacktestResult(
        period=period,
        total_return=round(total_return, 6),
        annual_return=round(annual_return, 6),
        max_drawdown=round(max_drawdown, 6),
        sharpe_ratio=round(sharpe_ratio, 4),
        win_rate=round(win_rate, 4),
        profit_factor=round(profit_factor, 4),
        trades=trades,
        not_executable=not_executable,
        skipped=skipped_periods > 0,
        skipped_periods=skipped_periods,
        active_periods=len(stats_returns),
        sharpe_ratio_active=round(sharpe_ratio_active, 4),
        win_rate_active=round(win_rate_active, 4),
    )
