"""streaming 兜底 regime 判定**不得**拥有「整期跳过」权限（2026-12-01 修复）。

缺陷现场：gate 命令 ``--benchmark-symbol`` 为空 ⇒ ``fixed_frames={}`` ⇒ 每期
走 ``_fallback_market_regime_from_returns``；而 HMM 主路径恒返回 ``False``，
兜底是**唯一**能返回 ``True``（整期空仓）的分支。于是「近 20 日横截面均涨幅
< -2%」这个粗糙代理判定直接决定整期不开仓 —— 实测 gate 产物
``skipped_periods=7/20`` 全部出自这里，而生产侧市场择时早已按 #552 关闭。

即：回测里 35% 的时间根本没跑策略，且这个决定从未被任何阈值配置授权。
本文件锁死：兜底只给制度标签、不给跳过期权限，并把判定来源显式落产物。
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from aqsp.backtest.walk_forward import WalkForwardTester


def _ohlcv(dates: list[str], closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": [c * 1.01 for c in closes],
            "low": [c * 0.99 for c in closes],
            "close": closes,
            "volume": [100000.0] * len(dates),
        }
    )


class _PriceRankStrategy:
    name = "price_rank"

    def select_stocks(self, data, n: int = 2, regime: str = "unknown") -> list[str]:
        del regime
        return sorted(data, key=lambda s: float(data[s].iloc[-1]["close"]), reverse=True)[
            :n
        ]


def _declining_frames(n_symbols: int = 6, days: int = 200) -> dict[str, pd.DataFrame]:
    """单边下跌的合成市：20 日跌幅远超 -2% ⇒ 旧兜底会返回 ``True`` 整期跳过。"""
    dates = [(date(2024, 1, 1) + timedelta(days=d)).isoformat() for d in range(days)]
    frames = {}
    for i in range(n_symbols):
        base = 50.0 + i
        closes = [base * (0.995**d) for d in range(days)]
        frames[f"{i:06d}"] = _ohlcv(dates, closes)
    return frames


def _flat_frames(n_symbols: int = 6, days: int = 200) -> dict[str, pd.DataFrame]:
    dates = [(date(2024, 1, 1) + timedelta(days=d)).isoformat() for d in range(days)]
    return {
        f"{i:06d}": _ohlcv(dates, [10.0 + i] * days) for i in range(n_symbols)
    }


def _streaming_tester(**overrides) -> WalkForwardTester:
    kwargs = dict(
        strategy=_PriceRankStrategy(),
        train_period_days=30,
        test_period_days=10,
        purge_days=2,
        horizon_days=2,
        top_n=2,
        benchmark_symbol="000300",
    )
    kwargs.update(overrides)
    return WalkForwardTester(**kwargs)


def test_fallback_regime_never_authorizes_period_skip() -> None:
    """兜底判定再熊，也只返回标签 —— ``True``（整期跳过）从此不再出现。"""
    bear = WalkForwardTester._fallback_market_regime_from_returns(
        [-0.05] * 50
    )
    assert bear == ("defensive_bear", False)

    mild = WalkForwardTester._fallback_market_regime_from_returns([-0.01] * 50)
    assert mild == ("defensive_bear", False)

    sideways = WalkForwardTester._fallback_market_regime_from_returns([0.001] * 50)
    assert sideways == ("rotation_sideways", False)

    empty = WalkForwardTester._fallback_market_regime_from_returns([])
    assert empty == ("unknown", False)


def test_streaming_without_benchmark_never_skips_crash_periods() -> None:
    """端到端：无基准帧的 streaming 崩溃市里，策略必须真的跑起来。

    旧行为：``fixed_frames={}`` ⇒ 兜底 ``average < -0.02`` ⇒ 整期空仓，
    产物里与「真实 0 收益期」同形（skipped=True / trades=0）。
    """
    tester = _streaming_tester()
    frames = _declining_frames()
    dates = sorted({d for f in frames.values() for d in f["date"]})

    def load_batch(chunk, train_start, test_end):  # noqa: ARG001
        return {s: frames[s] for s in chunk}

    result = tester.run_streaming(list(frames), load_batch, dates)

    assert result.periods, "至少应有一个测试期"
    assert not any(p.skipped for p in result.periods), (
        "无基准时兜底判定不得整期跳过 —— 2026-12-01 前这里会全 True"
    )
    assert result.overall.skipped_periods == 0
    assert sum(p.trades for p in result.periods) > 0, "崩溃市里策略一只都没跑"


def test_streaming_regime_source_counts_report_fallback() -> None:
    """判定来源必须落产物：无基准 ⇒ 全部 ``fallback``（证据等级可见）。"""
    tester = _streaming_tester()
    frames = _declining_frames()
    dates = sorted({d for f in frames.values() for d in f["date"]})

    def load_batch(chunk, train_start, test_end):  # noqa: ARG001
        return {s: frames[s] for s in chunk}

    result = tester.run_streaming(list(frames), load_batch, dates)

    counts = dict(result.diagnostics.regime_source_counts)
    assert counts.get("fallback") == len(result.periods), counts
    assert "hmm" not in counts, "无基准帧时不得出现 HMM 来源"


def test_streaming_with_benchmark_uses_hmm_source() -> None:
    """有基准帧 ⇒ 走 HMM 制度判定（``hmm``），不再退化到兜底代理。"""
    tester = _streaming_tester()
    frames = _flat_frames()
    benchmark = _ohlcv(
        frames["000000"]["date"].tolist(),
        [3000.0 + float(d) * 0.5 for d in range(len(frames["000000"]))],
    )
    dates = sorted({d for f in frames.values() for d in f["date"]})

    def load_batch(chunk, train_start, test_end):  # noqa: ARG001
        return {s: frames[s] for s in chunk}

    result = tester.run_streaming(
        list(frames),
        load_batch,
        dates,
        fixed_frames={"000300": benchmark},
    )

    counts = dict(result.diagnostics.regime_source_counts)
    assert counts.get("hmm") == len(result.periods), counts
    assert not any(p.skipped for p in result.periods)


def test_regime_source_counts_reset_between_runs() -> None:
    """同一 tester 连续跑两轮，计数不得跨轮累加（否则诊断不可信）。"""
    tester = _streaming_tester()
    frames = _flat_frames()
    dates = sorted({d for f in frames.values() for d in f["date"]})

    def load_batch(chunk, train_start, test_end):  # noqa: ARG001
        return {s: frames[s] for s in chunk}

    first = tester.run_streaming(list(frames), load_batch, dates)
    second = tester.run_streaming(list(frames), load_batch, dates)

    assert dict(second.diagnostics.regime_source_counts) == dict(
        first.diagnostics.regime_source_counts
    )
    assert sum(c for _s, c in second.diagnostics.regime_source_counts) == len(
        second.periods
    )


def test_build_diagnostics_defaults_regime_sources_to_empty() -> None:
    """旧调用形态（只传 trades）仍然合法：新字段默认空元组。"""
    diagnostics = WalkForwardTester._build_diagnostics([])
    assert diagnostics.regime_source_counts == ()


def test_report_renders_regime_source_counts() -> None:
    """报告必须把判定来源印出来 —— 否则「熊市过滤跳过 N 期」无法解读。"""
    from aqsp.cli import _append_walkforward_diagnostics

    class _StubDiagnostics:
        total_trades = 3
        executable_trades = 3
        not_executable = 0
        worst_symbols = ()
        exit_reason_counts = (("stop_loss", 3),)
        not_executable_reason_counts = ()

    class _StubResult:
        diagnostics = _StubDiagnostics()

    for counts in ((("fallback", 6),), (("hmm", 6),), (("hmm", 4), ("fallback", 2))):
        _StubDiagnostics.regime_source_counts = counts
        lines: list[str] = []
        _append_walkforward_diagnostics(lines, _StubResult())
        rendered = "\n".join(lines)
        assert "regime 判定来源" in rendered, counts
        for source, count in counts:
            assert f"{source}×{count}期" in rendered, counts


def test_report_omits_regime_row_without_counts() -> None:
    """无来源计数（旧产物/未走 regime 路径）⇒ 不印该行，不得伪造读数。"""
    from aqsp.cli import _append_walkforward_diagnostics

    class _StubDiagnostics:
        total_trades = 3
        executable_trades = 3
        not_executable = 0
        worst_symbols = ()
        exit_reason_counts = (("stop_loss", 3),)
        not_executable_reason_counts = ()
        regime_source_counts = ()

    class _StubResult:
        diagnostics = _StubDiagnostics()

    lines: list[str] = []
    _append_walkforward_diagnostics(lines, _StubResult())
    assert "regime 判定来源" not in "\n".join(lines)


# ---------------------------------------------------------------------------
# 毛/净拆分（#703）：「净收益」到底是策略没有能力，还是成本吃掉了？
# 此前只有一条算术（129 笔 × 43bp ≈ 18.5%），没有逐笔背书 —— 产物现在直接带毛收益。
# ---------------------------------------------------------------------------


def test_trade_records_gross_before_fees() -> None:
    """单笔交易的毛收益 = 扣费前的价格收益，且与净的差 = 费用。"""
    tester = _streaming_tester()
    frames = _flat_frames()
    dates = sorted({d for f in frames.values() for d in f["date"]})

    def load_batch(chunk, train_start, test_end):  # noqa: ARG001
        return {s: frames[s] for s in chunk}

    result = tester.run_streaming(list(frames), load_batch, dates)

    # periods 不带 trades；用诊断的毛/净合计验证口径一致性
    assert result.diagnostics.gross_return_sum is not None
    assert result.diagnostics.net_return_sum is not None
    cost = result.diagnostics.gross_return_sum - result.diagnostics.net_return_sum
    # 每笔成本恒为 fee_bps（3bp）⇒ 合计成本 = 3bp × 笔数
    assert cost == pytest.approx(0.03 * result.diagnostics.executable_trades)


def test_diagnostics_gross_net_split_matches_trades() -> None:
    """诊断的毛/净合计必须等于同批可成交笔的逐笔和（口径一致才可印）。"""
    from aqsp.backtest.walk_forward import TradeResult

    trades = [
        TradeResult("000001", "d1", "d2", "d3", 10.0, 11.0, 6.9, "hold", executable=True,
                    gross_return_pct=10.0),
        TradeResult("000002", "d1", "d2", "d3", 10.0, 9.0, -4.1, "stop", executable=True,
                    gross_return_pct=-4.0),
    ]
    diag = WalkForwardTester._build_diagnostics(trades)
    assert diag.gross_return_sum == pytest.approx(6.0)
    assert diag.net_return_sum == pytest.approx(2.8)


def test_diagnostics_omits_split_when_gross_unknown() -> None:
    """legacy/akquant 笔无毛收益 ⇒ 不印拆分（半已知口径不得当全已知读）。"""
    from aqsp.backtest.walk_forward import TradeResult

    trades = [
        TradeResult("000001", "d1", "d2", "d3", 10.0, 11.0, 6.9, "hold", executable=True),
    ]
    diag = WalkForwardTester._build_diagnostics(trades)
    assert diag.gross_return_sum is None
    assert diag.net_return_sum is None


def test_report_renders_gross_net_rows() -> None:
    """报告印「毛/净/成本」三行 —— 成本合计不再靠算术推。"""
    from aqsp.cli import _append_walkforward_diagnostics

    class _StubDiagnostics:
        total_trades = 2
        executable_trades = 2
        not_executable = 0
        worst_symbols = ()
        exit_reason_counts = ()
        not_executable_reason_counts = ()
        regime_source_counts = ()
        gross_return_sum = 6.0
        net_return_sum = 2.8

    class _StubResult:
        diagnostics = _StubDiagnostics()

    lines: list[str] = []
    _append_walkforward_diagnostics(lines, _StubResult())
    rendered = "\n".join(lines)
    assert "毛收益合计（扣成本前·按笔） | +6.00%" in rendered
    assert "净收益合计（按笔） | +2.80%" in rendered
    assert "成本合计（毛−净·按笔） | +3.20%" in rendered


def test_report_omits_gross_net_when_unknown() -> None:
    """无毛收益（旧产物/akquant）⇒ 不印拆分行，不得伪造。"""
    from aqsp.cli import _append_walkforward_diagnostics

    class _StubDiagnostics:
        total_trades = 2
        executable_trades = 2
        not_executable = 0
        worst_symbols = ()
        exit_reason_counts = ()
        not_executable_reason_counts = ()
        regime_source_counts = ()

    class _StubResult:
        diagnostics = _StubDiagnostics()

    lines: list[str] = []
    _append_walkforward_diagnostics(lines, _StubResult())
    rendered = "\n".join(lines)
    assert "毛收益合计" not in rendered
    assert "成本合计" not in rendered
