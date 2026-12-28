from __future__ import annotations

import argparse
import importlib.util
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest


def _load_daily_pipeline_module():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "daily_pipeline.py"
    spec = importlib.util.spec_from_file_location(
        "test_daily_pipeline_module", module_path
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _pipeline_config(
    daily_pipeline,
    tmp_path: Path,
    *,
    notify: bool = False,
    notify_mode: str = "summary",
):
    return daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=notify,
        notify_mode=notify_mode,
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )


def test_build_config_prefers_env_source_when_cli_source_missing(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "eastmoney")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.source == "eastmoney"


def test_build_config_switches_historical_only_runtime_source_to_online_first(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "sqlite_db")
    monkeypatch.setenv("AQSP_ALLOW_ONLINE_FALLBACK", "true")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.source == "online_first"
    assert config.requested_source == "sqlite_db"
    assert "sqlite_db" in config.source_override_reason
    assert "live_short" in config.source_override_reason
    assert "fit=avoid" in config.source_override_reason


def test_build_config_switches_realtime_alias_to_online_first(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "local_first")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.source == "online_first"
    assert config.requested_source == "local_first"
    assert "local_first" in config.source_override_reason
    assert "live_short" in config.source_override_reason
    assert "本地历史源" in config.source_override_reason


def test_build_config_switches_observation_only_source_to_online_first(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "akshare")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.source == "online_first"
    assert config.requested_source == "akshare"
    assert "observation" in config.source_override_reason


def test_build_config_caps_live_runtime_data_lag(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "eastmoney")
    monkeypatch.setenv("AQSP_MAX_DATA_LAG_DAYS", "3")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.max_data_lag_days == 1


def test_build_config_defaults_daily_universe_to_bounded_live_pool(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "eastmoney")
    monkeypatch.setenv("AQSP_MAX_UNIVERSE", "0")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.max_universe == 300


def test_build_config_allows_daily_universe_override(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "eastmoney")
    monkeypatch.setenv("AQSP_DAILY_MAX_UNIVERSE", "120")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.max_universe == 120


def test_build_config_switches_historical_only_runtime_source_to_online_first_without_online_fallback(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SOURCE", "sqlite_db")
    monkeypatch.setenv("AQSP_ALLOW_ONLINE_FALLBACK", "false")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.source == "online_first"
    assert config.requested_source == "sqlite_db"
    assert "sqlite_db" in config.source_override_reason
    assert "live_short" in config.source_override_reason
    assert "fit=avoid" in config.source_override_reason


def test_build_config_enables_debate_from_env(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_ENABLE_DEBATE", "true")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.enable_debate is True


def test_build_config_enables_notify_and_auto_evolution_from_env(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_NOTIFY", "true")
    monkeypatch.setenv("AQSP_ENABLE_AUTO_EVOLUTION", "true")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.notify is True
    assert config.enable_auto_evolution is True


def test_build_config_uses_runtime_ledger_paths_from_env(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_LEDGER", "runtime/predictions.jsonl")
    monkeypatch.setenv("AQSP_PAPER_LEDGER", "runtime/paper.jsonl")

    args = argparse.Namespace(
        project_root="",
        source="",
        mode="",
        limit=0,
        max_universe=0,
        min_avg_amount=0,
        max_data_lag_days=0,
        enable_online_factors=False,
        ledger="",
        report="",
        csv="",
        briefing="",
        dashboard_html="",
        dashboard_db="",
        paper_ledger="",
        closing_review="",
        notify=False,
        dry_run=False,
        enable_debate=False,
    )

    config = daily_pipeline._build_config(args)

    assert config.ledger_path == "runtime/predictions.jsonl"
    assert config.paper_ledger == "runtime/paper.jsonl"


def test_morning_breakout_uses_runtime_symbols_without_sh300_override(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    captured: list[str] = []

    def fake_main(argv: list[str]) -> int:
        captured[:] = argv
        return 0

    monkeypatch.setattr("aqsp.cli.main", fake_main)
    monkeypatch.setattr(
        daily_pipeline,
        "_explicit_runtime_symbols",
        lambda: ["600519", "300750"],
    )

    config = _pipeline_config(daily_pipeline, Path.cwd())

    daily_pipeline._step_morning_breakout(config, logging.getLogger("test"))

    assert captured == [
        "morning-breakout",
        "--source",
        "eastmoney",
        "--symbols",
        "600519,300750",
        "--max-universe",
        "50",
        "--benchmark-symbol",
        "000300",
        "--top",
        "5",
    ]


def test_adaptive_learning_converts_rows_to_dataframe(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text("placeholder\n", encoding="utf-8")

    rows = [
        {
            "status": "validated",
            "signal_date": "2026-06-01",
            "return_pct": 1.2,
            "strategies": ["volume_breakout"],
        }
    ]

    monkeypatch.setattr("aqsp.ledger.base.read_ledger", lambda _path: rows)

    class FakeLearner:
        def __init__(self):
            self.config = type("Cfg", (), {"min_independent_signal_days": 14})()

        def compute_weights(self, ledger_df: pd.DataFrame) -> dict[str, float]:
            assert isinstance(ledger_df, pd.DataFrame)
            return {"volume_breakout": 1.1}

    class FakeDecayDetector:
        def detect(self, ledger_df: pd.DataFrame) -> list[object]:
            assert isinstance(ledger_df, pd.DataFrame)
            return []

    monkeypatch.setattr("aqsp.ledger.learner.PerformanceLearner", FakeLearner)
    monkeypatch.setattr("aqsp.ledger.learner.StrategyDecayDetector", FakeDecayDetector)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_adaptive_learning(config, logging.getLogger("test"))

    assert result["weights_proposed"] is True
    assert result["weights_applied"] is False
    assert result["proposed_weights"] == {"volume_breakout": 1.1}
    assert result["decay_alerts"] == 0
    assert result["cold_start_skip"] is True


def test_adaptive_learning_skips_decay_alerts_during_cold_start(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text("placeholder\n", encoding="utf-8")

    rows = [
        {
            "status": "validated",
            "signal_date": "2026-06-01",
            "return_pct": -1.2,
            "strategies": ["volume_breakout"],
        },
        {
            "status": "validated",
            "signal_date": "2026-06-02",
            "return_pct": -0.8,
            "strategies": ["volume_breakout"],
        },
    ]

    monkeypatch.setattr("aqsp.ledger.base.read_ledger", lambda _path: rows)

    class FakeLearner:
        def __init__(self):
            self.config = type("Cfg", (), {"min_independent_signal_days": 14})()

        def compute_weights(self, ledger_df: pd.DataFrame) -> dict[str, float]:
            return {"volume_breakout": 1.0}

    class FakeDecayDetector:
        def detect(self, ledger_df: pd.DataFrame) -> list[object]:
            raise AssertionError("decay detector should be skipped during cold start")

    monkeypatch.setattr("aqsp.ledger.learner.PerformanceLearner", FakeLearner)
    monkeypatch.setattr("aqsp.ledger.learner.StrategyDecayDetector", FakeDecayDetector)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    with caplog.at_level(logging.INFO):
        result = daily_pipeline._step_adaptive_learning(
            config, logging.getLogger("test")
        )

    assert result["decay_alerts"] == 0
    assert result["cold_start_skip"] is True
    assert "冷启动未满" in caplog.text


def test_auto_evolution_step_reads_output_when_success(
    monkeypatch, tmp_path: Path
) -> None:
    import subprocess

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SYMBOLS", "600000,600519")

    def fake_run(argv: list[str], **kwargs):
        output = Path(argv[argv.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            '{"strategy_name":"composite","confidence":0.82,"performance_improvement":0.11,"reason":"regime adaptation"}',
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="进化完成", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=True,
    )

    result = daily_pipeline._step_auto_evolution(config, logging.getLogger("test"))

    assert result["evolved"] is True
    assert result["strategy_name"] == "composite"
    assert result["confidence"] == 0.82


def test_auto_evolution_step_raises_when_cli_fails(
    monkeypatch, tmp_path: Path
) -> None:
    """子进程改造后自进化失败不再 raise，而是优雅跳过（可丢弃步）。"""
    import subprocess

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("AQSP_SYMBOLS", "600000,600519")

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=True,
    )

    result = daily_pipeline._step_auto_evolution(config, logging.getLogger("test"))

    assert result == {"skipped": True, "exit_code": 1, "reason": "evolve_failed"}


def test_auto_evolution_step_skips_when_prerequisites_missing(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=True,
    )

    result = daily_pipeline._step_auto_evolution(config, logging.getLogger("test"))

    assert result == {"skipped": True, "reason": "missing_tushare_or_symbols"}


def test_auto_evolution_step_skips_when_pool_constituents_unavailable(
    monkeypatch, tmp_path: Path
) -> None:
    """成分股不可用时子进程 evolve 非零退出 → 优雅跳过（不再进程内 raise）。"""
    import subprocess

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setenv("TUSHARE_TOKEN", "configured-but-unavailable")

    def fake_run(argv: list[str], **kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout=(
                "配置错误: Pool sh300 requires TUSHARE_TOKEN or explicit "
                "--symbols for point-in-time constituents"
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=True,
    )

    result = daily_pipeline._step_auto_evolution(config, logging.getLogger("test"))

    assert result == {"skipped": True, "exit_code": 1, "reason": "evolve_failed"}


def test_closing_review_step_writes_output_and_skips_fanout_notify_in_summary_mode(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    captured: list[str] = []
    monkeypatch.setattr(
        daily_pipeline,
        "today_shanghai",
        lambda: __import__("datetime").date(2026, 6, 8),
    )

    def fake_main(argv: list[str]) -> int:
        captured[:] = argv
        report_path = tmp_path / "reports" / "closing_review.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("# 收盘复盘\n", encoding="utf-8")
        return 0

    monkeypatch.setattr("aqsp.cli.main", fake_main)

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=True,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_closing_review(config, logging.getLogger("test"))

    assert captured == [
        "closing-review",
        "--date",
        "2026-06-08",
        "--output",
        "reports/closing_review.md",
    ]
    assert result["report_path"] == "reports/closing_review.md"
    assert result["dated_report_path"] == "reports/closing_review-2026-06-08.md"


def test_send_pipeline_digest_sends_summary_notification(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()

    ledger_path = tmp_path / "data" / "predictions.jsonl"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(
        '{"run_requested_source":"auto","run_actual_source":"eastmoney","run_source_health_label":"fallback","run_source_health_message":"fallback 到 eastmoney"}\n',
        encoding="utf-8",
    )
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "date": "2026-06-02",
                "close": 1498.0,
                "score": 71.0,
                "rating": "strong_buy_candidate",
                "entry_type": "close",
                "ideal_buy": 1495.0,
                "stop_loss": 1450.0,
                "take_profit": 1600.0,
                "position": "10%-30%",
                "portfolio_action": "promote",
                "candidate_status": "延续上升",
                "cross_market_primary_theme": "AI算力外溢",
                "cross_market_action": "优先复核",
                "cross_market_priority_score": 3,
                "cross_market_evidence_stack_summary": "同向 2 条｜反向 1 条",
                "debate_research_verdict": "优先纸面复核",
                "debate_support_points": "外盘算力链扩散；A股映射标的放量",
                "debate_opposition_points": "若高开过猛则回撤风险放大",
                "debate_watch_items": "先确认开盘承接是否持续",
                "debate_primary_risk_gate": "高开低走且量能背离",
                "debate_next_trigger": "竞价强于同板块均值",
            },
            {
                "symbol": "300750",
                "name": "宁德时代",
                "date": "2026-06-02",
                "close": 205.0,
                "score": 64.0,
                "rating": "watch",
                "entry_type": "watch",
                "ideal_buy": 0.0,
                "stop_loss": 0.0,
                "take_profit": 0.0,
                "position": "watch",
                "portfolio_action": "downgrade",
                "candidate_status": "观察阻塞",
                "candidate_blocker": "板块集中度过高，压低新能源暴露",
                "candidate_next_step": "等待板块暴露回落后，再重新评估纸面复核优先级",
                "candidate_review_window": "板块分化时",
                "candidate_review_priority": "medium",
            },
        ]
    ).to_csv(reports_dir / "latest.csv", index=False)

    sent: dict[str, str] = {}

    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: (
            sent.update({"title": title, "content": content})
            or [SimpleNamespace(channel="serverchan", ok=True, detail="HTTP 200")]
        ),
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=True,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("数据更新", True, 1.0),
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True}),
            daily_pipeline.StepResult(
                "预测验证",
                True,
                0.5,
                details={
                    "checked": 1,
                    "wins": 1,
                    "avg_return_pct": 2.3,
                    "avg_excess_pct": 1.1,
                    "skipped_not_executable": 2,
                    "not_executable_reasons": {
                        "limit_up_at_open": 1,
                        "suspended_or_no_trade": 1,
                    },
                    "strategy_not_executable_rates": {"limit_up_ladder": 0.5},
                },
            ),
        ],
        overall_success=True,
        summary="ok",
    )

    daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert sent["title"] == "收盘总览-2026-06-02"
    assert result.notify_status["status"] == "sent"
    assert result.notify_status["reason"] == "ok"
    assert "## 数据" in sent["content"]
    assert "- 健康: fallback" in sent["content"]
    assert "- 路径: auto -> eastmoney" in sent["content"]
    assert "## 候选" in sent["content"]
    assert "## 讨论" in sent["content"]
    assert "## 风险" in sent["content"]
    assert "## 结果" in sent["content"]
    assert "- 结论: " in sent["content"]
    assert "- PM: 上调 1 / 降级 1 / 维持 0" in sent["content"]
    assert "- 讨论结论: 600519 贵州茅台 | 优先纸面复核" in sent["content"]
    assert "- 执行触发: 600519 贵州茅台 | 竞价强于同板块均值" in sent["content"]
    assert sent["content"].index("- 讨论结论:") < sent["content"].index("## 讨论")
    assert sent["content"].index("- 执行触发:") < sent["content"].index("## 讨论")
    assert "- 跨市主线: AI算力外溢关联证据：600519 贵州茅台" in sent["content"]
    assert "- 讨论焦点: 600519 贵州茅台 | 优先纸面复核" in sent["content"]
    assert "- 讨论支持: 600519 贵州茅台 | 外盘算力链扩散" in sent["content"]
    assert "- 讨论反对: 600519 贵州茅台 | 若高开过猛则回撤风险放大" in sent["content"]
    assert "- 讨论待确认: 600519 贵州茅台 | 先确认开盘承接是否持续" in sent["content"]
    assert "讨论执行: 卡点 600519 贵州茅台 | 高开低走且量能背离" in sent["content"]
    assert "触发 600519 贵州茅台 | 竞价强于同板块均值" in sent["content"]
    assert "顺序 600519 贵州茅台 | 优先纸面复核" in sent["content"]
    assert "- 当前限制: " in sent["content"]
    assert "- 首要复核: 300750 宁德时代 | 中优先级 / 板块分化时" in sent["content"]
    assert (
        "600519 贵州茅台 | 纸面复核 | 延续上升 | 优先级上调 | 评分 71.0"
        in sent["content"]
    )
    assert "600519 贵州茅台 | 重点关注" not in sent["content"]
    assert (
        "300750 宁德时代 | 继续观察 | 观察阻塞 | 优先级下调 | 评分 64.0"
        in sent["content"]
    )
    assert "当前限制: 板块集中度过高，压低新能源暴露" in sent["content"]
    assert "下一步: 等待板块暴露回落后，再重新评估纸面复核优先级" in sent["content"]
    assert "再看时间: 中优先级 / 板块分化时" in sent["content"]
    assert (
        "- 策略自检: 验证 1 条 / 胜率 100.0% / 平均收益 2.30% / 不可成交跳过 2 条"
        in sent["content"]
    )
    assert (
        "- 不可成交原因: limit_up_at_open×1, suspended_or_no_trade×1" in sent["content"]
    )
    assert "- 不可成交策略: limit_up_ladder 50%" in sent["content"]
    forbidden = (
        "阅读方式",
        "不是交易指令",
        "不要做",
        "怎么验证",
        "## 🧭",
        "## 📋",
        "## 🔒",
        "## ✅",
    )
    assert not any(token in sent["content"] for token in forbidden)
    assert "运行侧写" not in sent["content"]
    assert "# 收盘总览" not in sent["content"]


def test_send_pipeline_digest_writes_daily_digest_when_notify_disabled(
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "date": "2026-06-02",
                "close": 1498.0,
                "score": 71.0,
                "rating": "strong_buy_candidate",
                "portfolio_action": "promote",
                "candidate_status": "延续上升",
            }
        ]
    ).to_csv(reports_dir / "latest.csv", index=False)
    config = _pipeline_config(daily_pipeline, tmp_path, notify=False)
    config = daily_pipeline.PipelineConfig(
        **{
            **config.__dict__,
            "source": "online_first",
            "requested_source": "sqlite_db",
            "source_override_reason": (
                "数据源 sqlite_db 不适合 live_short（fit=avoid）。 推荐改用: "
                "auto / local_first / online_first / eastmoney / sina / tencent"
            ),
        }
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    digest_path = tmp_path / "reports" / "daily_digest.md"
    digest_json_path = tmp_path / "reports" / "daily_digest.json"
    payload = json.loads(digest_json_path.read_text(encoding="utf-8"))
    assert result.notify_status == {
        "mode": "summary",
        "status": "skipped",
        "reason": "notify_disabled",
        "date": "2026-06-02",
    }
    assert "# 收盘总览-2026-06-02" in digest_path.read_text(encoding="utf-8")
    assert "数据源改写: sqlite_db -> online_first" in payload["markdown"]
    assert "sqlite_db 不适合 live_short" in payload["markdown"]
    assert "600519 贵州茅台 | 纸面复核" in payload["markdown"]
    assert payload["date"] == "2026-06-02"
    assert payload["steps"][0]["name"] == "策略运行"


def test_write_pipeline_digest_artifacts_writes_markdown_and_json_atomically(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    config = _pipeline_config(daily_pipeline, tmp_path, notify=False)
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[daily_pipeline.StepResult("策略运行", True, 2.0)],
        overall_success=True,
        summary="ok",
    )
    written: list[Path] = []
    original_atomic_write_text = daily_pipeline.atomic_write_text

    def record_atomic_write(path: str | Path, text: str) -> None:
        written.append(Path(path))
        original_atomic_write_text(path, text)

    monkeypatch.setattr(daily_pipeline, "atomic_write_text", record_atomic_write)

    daily_pipeline._write_pipeline_digest_artifacts(
        config,
        run_date="2026-06-02",
        digest="ok",
        result=result,
    )

    assert written == [
        tmp_path / "reports" / "daily_digest.md",
        tmp_path / "reports" / "daily_digest.json",
    ]


def test_send_pipeline_digest_logs_channel_results(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()

    ledger_path = tmp_path / "data" / "predictions.jsonl"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text("{}", encoding="utf-8")
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "date": "2026-06-02",
                "close": 1498.0,
                "score": 71.0,
                "rating": "strong_buy_candidate",
                "entry_type": "close",
                "ideal_buy": 1495.0,
                "stop_loss": 1450.0,
                "take_profit": 1600.0,
                "position": "10%-30%",
                "portfolio_action": "promote",
                "candidate_status": "延续上升",
            }
        ]
    ).to_csv(reports_dir / "latest.csv", index=False)

    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: [
            SimpleNamespace(channel="serverchan", ok=True, detail="HTTP 200"),
            SimpleNamespace(channel="wechat", ok=False, detail="HTTP 500"),
        ],
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=True,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert "channels=serverchan=ok(HTTP 200), wechat=failed(HTTP 500)" in caplog.text


def test_send_pipeline_digest_dedupes_same_date_summary(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "date": "2026-06-02",
                "close": 1498.0,
                "score": 71.0,
                "rating": "strong_buy_candidate",
                "entry_type": "close",
                "ideal_buy": 1495.0,
                "stop_loss": 1450.0,
                "take_profit": 1600.0,
                "position": "10%-30%",
                "portfolio_action": "promote",
                "candidate_status": "延续上升",
            }
        ]
    ).to_csv(reports_dir / "latest.csv", index=False)

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: (
            calls.append((title, content))
            or [SimpleNamespace(channel="serverchan", ok=True, detail="HTTP 200")]
        ),
    )
    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=True,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert len(calls) == 1
    assert "收盘汇总通知已发送过" in caplog.text


def test_send_pipeline_digest_allows_same_day_gate_block_then_ok(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "date": "2026-06-02",
                "close": 1498.0,
                "score": 71.0,
                "rating": "strong_buy_candidate",
                "entry_type": "close",
                "ideal_buy": 1495.0,
                "stop_loss": 1450.0,
                "take_profit": 1600.0,
                "position": "10%-30%",
                "portfolio_action": "promote",
                "candidate_status": "延续上升",
            }
        ]
    ).to_csv(reports_dir / "latest.csv", index=False)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: (
            calls.append((title, content))
            or [SimpleNamespace(channel="serverchan", ok=True, detail="HTTP 200")]
        ),
    )
    config = _pipeline_config(
        daily_pipeline, tmp_path, notify=True, notify_mode="summary"
    )
    blocked = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[daily_pipeline.StepResult("策略运行", True, 2.0)],
        overall_success=True,
        summary="blocked",
    )
    ok = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:10:00+08:00",
        finished_at="2026-06-02T18:10:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    daily_pipeline._send_pipeline_digest(config, blocked, logging.getLogger("test"))
    daily_pipeline._send_pipeline_digest(config, ok, logging.getLogger("test"))

    assert len(calls) == 2
    assert "正常候选未放行" in calls[0][1]
    assert "正常候选未放行" not in calls[1][1]


def test_send_pipeline_digest_sends_block_summary_when_strategy_gate_not_confirmed(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: (
            calls.append((title, content))
            or [SimpleNamespace(channel="serverchan", ok=True, detail="HTTP 200")]
        ),
    )
    config = _pipeline_config(
        daily_pipeline, tmp_path, notify=True, notify_mode="summary"
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[daily_pipeline.StepResult("策略运行", True, 2.0)],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert len(calls) == 1
    assert calls[0][0] == "收盘总览-2026-06-02"
    assert "正常候选未放行" in calls[0][1]
    assert "strategy_gate_not_confirmed" in calls[0][1]
    assert result.notify_status == {
        "mode": "summary",
        "status": "sent",
        "reason": "gate_block_summary_sent",
        "date": "2026-06-02",
        "channels": "serverchan=ok(HTTP 200)",
    }
    assert "收盘汇总通知降级" in caplog.text


def test_send_pipeline_digest_skips_block_summary_when_gate_notice_recorded(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: calls.append((title, content)) or [],
    )
    state_path = tmp_path / "data" / "gate_notify_state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "sent_by_date": {
                    "2026-06-02": {
                        "fingerprint": "cold_start|dsr",
                        "status": "sent",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    config = _pipeline_config(
        daily_pipeline, tmp_path, notify=True, notify_mode="summary"
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[daily_pipeline.StepResult("策略运行", True, 2.0)],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert calls == []
    assert result.notify_status == {
        "mode": "summary",
        "status": "skipped",
        "reason": "gate_block_already_notified",
        "date": "2026-06-02",
    }


def test_send_pipeline_digest_uses_runtime_gate_state_path(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: calls.append((title, content)) or [],
    )
    monkeypatch.setenv("AQSP_GATE_NOTIFY_STATE_PATH", "runtime/gate_notify_state.json")
    state_path = tmp_path / "runtime" / "gate_notify_state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "sent_by_date": {
                    "2026-06-02": {
                        "fingerprint": "cold_start|dsr",
                        "status": "sent",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    config = _pipeline_config(
        daily_pipeline, tmp_path, notify=True, notify_mode="summary"
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[daily_pipeline.StepResult("策略运行", True, 2.0)],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert calls == []
    assert result.notify_status == {
        "mode": "summary",
        "status": "skipped",
        "reason": "gate_block_already_notified",
        "date": "2026-06-02",
    }
    assert "gate-block 通知已由主链发送" in caplog.text


def test_send_pipeline_digest_skips_non_trading_day(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "aqsp.notifier.send_notification",
        lambda title, content: calls.append((title, content)) or [],
    )
    config = _pipeline_config(
        daily_pipeline, tmp_path, notify=True, notify_mode="summary"
    )
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-19T18:00:00+08:00",
        finished_at="2026-06-19T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    with caplog.at_level(logging.INFO, logger="test"):
        daily_pipeline._send_pipeline_digest(config, result, logging.getLogger("test"))

    assert calls == []
    assert "非交易日" in caplog.text


def test_write_result_file_appends_daily_run_history(tmp_path: Path) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("数据更新", True, 1.0),
            daily_pipeline.StepResult("策略运行", True, 2.0),
        ],
        overall_success=True,
        summary="ok",
    )

    daily_pipeline._write_result_file(result, tmp_path)

    result_file = tmp_path / "logs" / "pipeline" / "2026-06-02.json"
    payload = json.loads(result_file.read_text(encoding="utf-8"))
    assert payload["notify_status"] == {}

    history_path = tmp_path / "data" / "daily_run_history.jsonl"
    rows = [
        json.loads(line)
        for line in history_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert rows == [
        {
            "date": "2026-06-02",
            "exit_code": 0,
            "finished_at": "2026-06-02T18:00:30+08:00",
            "started_at": "2026-06-02T18:00:00+08:00",
            "success": True,
            "successful_steps": 2,
            "total_steps": 2,
        }
    ]


def test_write_result_file_marks_circuit_breaker_run_as_successful_history(
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult(
                "策略运行",
                True,
                2.0,
                details={"raw_exit_code": 2, "circuit_breaker": True, "gate_ok": True},
            )
        ],
        overall_success=True,
        summary="ok",
    )

    daily_pipeline._write_result_file(result, tmp_path)

    rows = [
        json.loads(line)
        for line in (tmp_path / "data" / "daily_run_history.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert rows[0]["success"] is True
    assert rows[0]["exit_code"] == 0


def test_main_writes_notify_status_after_summary_send(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    result = daily_pipeline.PipelineResult(
        started_at="2026-06-02T18:00:00+08:00",
        finished_at="2026-06-02T18:00:30+08:00",
        duration_seconds=30.0,
        steps=[
            daily_pipeline.StepResult("策略运行", True, 2.0, details={"gate_ok": True})
        ],
        overall_success=True,
        summary="ok",
    )

    monkeypatch.setattr(daily_pipeline, "run_pipeline", lambda _config: result)

    def fake_send(_config, sent_result, _logger):
        sent_result.notify_status = {
            "mode": "summary",
            "status": "sent",
            "reason": "ok",
            "date": "2026-06-02",
        }

    monkeypatch.setattr(daily_pipeline, "_send_pipeline_digest", fake_send)

    code = daily_pipeline.main(["--project-root", str(tmp_path), "--notify"])

    assert code == 0
    payload = json.loads(
        (tmp_path / "logs" / "pipeline" / "2026-06-02.json").read_text(encoding="utf-8")
    )
    assert payload["notify_status"] == {
        "mode": "summary",
        "status": "sent",
        "reason": "ok",
        "date": "2026-06-02",
    }


def test_run_step_logs_stable_completion_label(caplog) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    logger = logging.getLogger("test.pipeline")

    with caplog.at_level(logging.INFO, logger="test.pipeline"):
        result = daily_pipeline._run_step("策略运行", lambda: {"ok": True}, logger)

    assert result.success is True
    assert "✓ 完成步骤: 策略运行" in caplog.text


def test_run_step_marks_non_zero_exit_code_as_failure(caplog) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    logger = logging.getLogger("test.pipeline.exit")

    with caplog.at_level(logging.ERROR, logger="test.pipeline.exit"):
        result = daily_pipeline._run_step(
            "收盘复盘",
            lambda: {"exit_code": 2, "error": "参数错误"},
            logger,
        )

    assert result.success is False
    assert result.message == "参数错误"
    assert result.details["exit_code"] == 2
    assert "✗ 失败: 收盘复盘 - 参数错误" in caplog.text


def test_latest_portfolio_summary_logs_csv_read_failure(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    csv_path = tmp_path / "reports" / "latest.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text("bad", encoding="utf-8")

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    monkeypatch.setattr(
        daily_pipeline.pd,
        "read_csv",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("csv boom")),
    )

    with caplog.at_level(logging.WARNING, logger="aqsp.pipeline"):
        result = daily_pipeline._latest_portfolio_summary(config)

    assert result is None
    assert "读取候选 CSV 失败，无法生成组合摘要: csv boom" in caplog.text


def test_closing_premium_uses_explicit_symbols(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    captured: list[str] = []

    def fake_main(argv: list[str]) -> int:
        captured[:] = argv
        return 0

    monkeypatch.setattr("aqsp.cli.main", fake_main)
    monkeypatch.setattr(
        daily_pipeline,
        "_explicit_runtime_symbols",
        lambda: ["000001", "601318"],
    )

    config = _pipeline_config(daily_pipeline, Path.cwd())

    daily_pipeline._step_closing_premium(config, logging.getLogger("test"))

    assert captured == [
        "closing-premium",
        "--source",
        "eastmoney",
        "--symbols",
        "000001,601318",
        "--max-universe",
        "50",
        "--benchmark-symbol",
        "000300",
        "--top",
        "5",
    ]


def test_run_pipeline_excludes_intraday_sub_strategies(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    executed: list[str] = []

    def fake_run_step(name: str, fn, logger, dry_run: bool = False):
        executed.append(name)
        return daily_pipeline.StepResult(name, True, 0.0)

    monkeypatch.setattr(daily_pipeline, "_run_step", fake_run_step)
    monkeypatch.setattr(daily_pipeline, "_is_trade_day", lambda _d: True)

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline.run_pipeline(config)

    assert result.overall_success is True
    assert executed == [
        "数据更新",
        "排雷/事件数据预载",
        "策略运行",
        "预测验证",
        "虚拟盘同步",
        "因子IC回流",
        "影子账户回流",
        "推送健康回流",
        "收盘复盘",
        "自适应学习",
        "策略自进化",
        "报告生成",
        "Dashboard刷新",
        "数据清理",
    ]


def test_run_pipeline_trims_writeback_steps_when_non_trade_day(monkeypatch) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    executed: list[str] = []

    def fake_run_step(name: str, fn, logger, dry_run: bool = False):
        executed.append(name)
        return daily_pipeline.StepResult(name, True, 0.0)

    monkeypatch.setattr(daily_pipeline, "_run_step", fake_run_step)
    monkeypatch.setattr(daily_pipeline, "_is_trade_day", lambda _d: False)

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline.run_pipeline(config)

    assert result.overall_success is True
    assert executed == ["报告生成", "Dashboard刷新", "数据清理"]
    assert "数据更新" not in executed
    assert "策略运行" not in executed
    assert "虚拟盘同步" not in executed
    assert "收盘复盘" not in executed


def test_refresh_dashboard_prefers_intraday_candidates(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    selected_paths: dict[str, Path] = {}

    render_dashboard = type(sys)("render_dashboard")
    export_dashboard_db = type(sys)("export_dashboard_db")

    def fake_read_preferred_candidates(csv_path: Path, *, intraday_csv_path: Path):
        selected_paths["close"] = csv_path
        selected_paths["intraday"] = intraday_csv_path
        return SimpleNamespace(
            candidates=[{"symbol": "002025", "name": "航天电器"}],
            path=intraday_csv_path,
        )

    def fake_render_all_panels(*, candidates, ledger_path: str, paper_ledger_path: str):
        assert candidates == [{"symbol": "002025", "name": "航天电器"}]
        return "<html>候选来源 盘中实时</html>"

    def fake_export_db(csv_path: Path, ledger_path: Path, db_path: Path) -> None:
        selected_paths["export_csv"] = csv_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_text("db", encoding="utf-8")

    render_dashboard.read_preferred_candidates = fake_read_preferred_candidates
    render_dashboard.render_all_panels = fake_render_all_panels
    export_dashboard_db.export_db = fake_export_db
    monkeypatch.setitem(sys.modules, "render_dashboard", render_dashboard)
    monkeypatch.setitem(sys.modules, "export_dashboard_db", export_dashboard_db)
    monkeypatch.setattr(
        daily_pipeline,
        "_refresh_home_snapshot",
        lambda _config, _logger: {"path": "snapshot.json"},
    )

    config = _pipeline_config(daily_pipeline, tmp_path)
    logger = logging.getLogger("test-refresh-dashboard")
    result = daily_pipeline._step_refresh_dashboard(config, logger)

    assert result["exit_code"] == 0
    assert selected_paths["close"] == tmp_path / "reports" / "latest.csv"
    assert selected_paths["intraday"] == tmp_path / "reports" / "intraday_latest.csv"
    assert selected_paths["export_csv"] == tmp_path / "reports" / "intraday_latest.csv"
    assert (tmp_path / "dist" / "dashboard" / "archive.html").read_text(
        encoding="utf-8"
    ) == "<html>候选来源 盘中实时</html>"
    entry = (tmp_path / "dist" / "dashboard" / "index.html").read_text(encoding="utf-8")
    assert 'content="canonical-research-surface"' in entry


def test_refresh_dashboard_marks_home_snapshot_failure_as_pipeline_failure(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    render_dashboard = type(sys)("render_dashboard")
    export_dashboard_db = type(sys)("export_dashboard_db")
    render_dashboard.read_preferred_candidates = lambda *_args, **_kwargs: (
        SimpleNamespace(candidates=[], path=tmp_path / "reports" / "latest.csv")
    )
    render_dashboard.render_all_panels = lambda **_kwargs: "<html>ok</html>"

    def fake_export_db(_csv_path: Path, _ledger_path: Path, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_text("db", encoding="utf-8")

    export_dashboard_db.export_db = fake_export_db
    monkeypatch.setitem(sys.modules, "render_dashboard", render_dashboard)
    monkeypatch.setitem(sys.modules, "export_dashboard_db", export_dashboard_db)
    monkeypatch.setattr(
        daily_pipeline,
        "_refresh_home_snapshot",
        lambda _config, _logger: {"error": "snapshot write failed"},
    )

    result = daily_pipeline._step_refresh_dashboard(
        _pipeline_config(daily_pipeline, tmp_path), logging.getLogger("test")
    )

    assert result["exit_code"] == 1
    assert result["error"] == "首页快照刷新失败: snapshot write failed"


def test_generate_report_suppresses_fanout_notify_when_non_trade_day(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    captured: list[str] = []

    def fake_main(argv: list[str]) -> int:
        captured[:] = argv
        output_path = tmp_path / "reports" / "briefing.md"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("briefing\n", encoding="utf-8")
        return 0

    monkeypatch.setattr("aqsp.cli.main", fake_main)
    config = _pipeline_config(
        daily_pipeline,
        tmp_path,
        notify=True,
        notify_mode="fanout",
    )

    result = daily_pipeline._step_generate_report(
        config, logging.getLogger("test"), allow_notify=False
    )

    assert result["exit_code"] == 0
    assert "--notify" not in captured


def test_run_pipeline_marks_overall_failure_when_later_step_fails(
    monkeypatch,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()

    def fake_run_step(name: str, fn, logger, dry_run: bool = False):
        return daily_pipeline.StepResult(
            name,
            name != "策略自进化",
            0.0,
            "" if name != "策略自进化" else "数据错误: 策略自进化失败, exit_code=1",
        )

    monkeypatch.setattr(daily_pipeline, "_run_step", fake_run_step)
    monkeypatch.setattr(daily_pipeline, "_is_trade_day", lambda _d: True)

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=True,
    )

    result = daily_pipeline.run_pipeline(config)

    assert result.overall_success is False
    assert "✗ 策略自进化" in result.summary


def test_step_run_strategy_uses_real_benchmark_for_regime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    seen: dict[str, list[str]] = {}

    def fake_main(argv):
        seen["argv"] = list(argv)
        return 0

    monkeypatch.setattr("aqsp.cli.main", fake_main)
    monkeypatch.setattr(
        daily_pipeline,
        "_explicit_runtime_symbols",
        lambda: ["000001", "000002"],
    )
    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="sqlite_db",
        mode="close",
        limit=10,
        max_universe=0,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_run_strategy(config, logging.getLogger("test"))

    assert result["exit_code"] == 0
    argv = seen["argv"]
    assert argv[argv.index("--symbols") + 1] == "000001,000002"
    assert argv[argv.index("--benchmark-symbol") + 1] == "000300"
    assert "--notify" not in argv


def test_step_run_strategy_leaves_symbols_empty_for_runtime_universe(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    seen: dict[str, list[str]] = {}

    def fake_main(argv):
        seen["argv"] = list(argv)
        return 0

    monkeypatch.setenv("AQSP_SYMBOLS", "")
    monkeypatch.setattr("aqsp.cli.main", fake_main)
    monkeypatch.setattr(daily_pipeline, "_explicit_runtime_symbols", lambda: [])
    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="online_first",
        mode="close",
        limit=10,
        max_universe=300,
        min_avg_amount=50_000_000,
        max_data_lag_days=1,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_run_strategy(config, logging.getLogger("test"))

    assert result["exit_code"] == 0
    argv = seen["argv"]
    assert argv[argv.index("--symbols") + 1] == ""
    assert argv[argv.index("--max-universe") + 1] == "300"


def test_daily_pipeline_cleanup_only_removes_live_short_cache_rows(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    seen: list[dict[str, object]] = []
    source_workloads: list[str | None] = []

    class FakeSource:
        def set_workload(self, workload: str | None) -> None:
            source_workloads.append(workload)

    class FakeCache:
        def clear_expired(self, **kwargs):
            seen.append(kwargs)
            return 0

    monkeypatch.setattr("aqsp.data.cache.DataCache", FakeCache)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )
    monkeypatch.setattr(
        daily_pipeline,
        "_resolve_symbols",
        lambda _config, _logger: ["600000"],
    )
    monkeypatch.setattr(
        "aqsp.data.fetch_with_source",
        lambda *_args, **_kwargs: {"600000": pd.DataFrame([{"date": "2026-07-15"}])},
    )
    config = _pipeline_config(daily_pipeline, tmp_path)

    daily_pipeline._step_update_data(config, logging.getLogger("test"))
    daily_pipeline._step_cleanup(config, logging.getLogger("test"))

    assert seen == [
        {"max_age_hours": 168, "workloads": ("live_short",)},
        {"max_age_hours": 168, "workloads": ("live_short",)},
    ]
    assert source_workloads == ["live_short", None]


def test_daily_pipeline_update_fails_when_live_snapshot_is_incomplete(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()

    class FakeSource:
        def set_workload(self, _workload: str | None) -> None:
            pass

    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )
    monkeypatch.setattr(
        daily_pipeline,
        "_resolve_symbols",
        lambda _config, _logger: ["600000", "000001"],
    )
    monkeypatch.setattr(
        "aqsp.data.fetch_with_source",
        lambda *_args, **_kwargs: {"600000": pd.DataFrame([{"date": "2026-07-15"}])},
    )

    with pytest.raises(daily_pipeline.DataError, match="取数不完整"):
        daily_pipeline._step_update_data(
            _pipeline_config(daily_pipeline, tmp_path),
            logging.getLogger("test"),
        )


def test_step_run_strategy_treats_circuit_breaker_as_controlled_result(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    report_path = tmp_path / "reports" / "latest.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("# report\n", encoding="utf-8")

    monkeypatch.setattr("aqsp.cli.main", lambda _argv: 2)
    monkeypatch.setattr(
        daily_pipeline,
        "_explicit_runtime_symbols",
        lambda: ["000001", "000002"],
    )
    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="sqlite_db",
        mode="close",
        limit=10,
        max_universe=0,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_run_strategy(config, logging.getLogger("test"))

    assert result["exit_code"] == 0
    assert result["raw_exit_code"] == 2
    assert result["circuit_breaker"] is True
    assert result["gate_ok"] is True


def test_validate_predictions_fetches_benchmark_from_ledger(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text('{"symbol":"600519","status":"pending"}\n', encoding="utf-8")

    rows = [
        {
            "symbol": "600519",
            "benchmark_symbol": "000300",
            "status": "pending",
            "rating": "buy_candidate",
        }
    ]
    seen: dict[str, object] = {}

    class FakeSource:
        def fetch_index(self, symbols, start, end):
            seen["fetch_index_symbols"] = list(symbols)
            return {
                symbol: pd.DataFrame([{"date": str(start), "close": 1.0}])
                for symbol in symbols
            }

    monkeypatch.setattr(
        daily_pipeline,
        "_build_data_source",
        lambda _config: FakeSource(),
    )
    monkeypatch.setattr("aqsp.ledger.base.read_ledger", lambda _path: rows)
    monkeypatch.setattr(
        "aqsp.data.fetch_with_source",
        lambda _source, symbols, days=60, benchmark_symbol=None: (
            seen.update(
                {
                    "symbols": list(symbols),
                    "benchmark_symbol": benchmark_symbol,
                }
            )
            or {"600519": pd.DataFrame([{"date": "2026-06-02"}])}
        ),
    )
    monkeypatch.setattr(
        "aqsp.ledger.validate_predictions",
        lambda _path, frames: (
            seen.update({"frames": frames})
            or type(
                "Validation",
                (),
                {
                    "checked": 0,
                    "wins": 0,
                    "avg_return_pct": 0.0,
                    "avg_excess_pct": 0.0,
                    "skipped_not_executable": 0,
                    "not_executable_reasons": {},
                },
            )()
        ),
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    daily_pipeline._step_validate_predictions(config, logging.getLogger("test"))

    assert seen["symbols"] == ["600519"]
    assert seen["benchmark_symbol"] == "000300"
    assert seen["fetch_index_symbols"] == ["000300"]
    assert "000300" in seen["frames"]


def test_validate_predictions_uses_resilient_history_when_primary_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text('{"symbol":"600519","status":"pending"}\n', encoding="utf-8")
    rows = [{"symbol": "600519", "status": "pending", "rating": "buy_candidate"}]
    seen: dict[str, object] = {}

    monkeypatch.setattr("aqsp.ledger.base.read_ledger", lambda _path: rows)
    monkeypatch.setattr(daily_pipeline, "_build_data_source", lambda _config: object())
    monkeypatch.setattr(
        daily_pipeline,
        "_build_resilient_history_source",
        lambda _config: "fallback-source",
    )

    def fake_fetch(source, symbols, days=60, benchmark_symbol=None):
        seen.setdefault("sources", []).append(source)
        if source != "fallback-source":
            raise RuntimeError("remote disconnected")
        return {"600519": pd.DataFrame([{"date": "2026-06-02", "close": 1.0}])}

    monkeypatch.setattr("aqsp.data.fetch_with_source", fake_fetch)
    monkeypatch.setattr(
        "aqsp.ledger.validate_predictions",
        lambda _path, frames: (
            seen.update({"frames": frames})
            or type(
                "Validation",
                (),
                {
                    "checked": 0,
                    "wins": 0,
                    "avg_return_pct": 0.0,
                    "avg_excess_pct": 0.0,
                    "skipped_not_executable": 0,
                    "not_executable_reasons": {},
                },
            )()
        ),
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_validate_predictions(
        config, logging.getLogger("test")
    )

    assert len(seen["sources"]) == 2
    assert seen["sources"][1] == "fallback-source"
    assert "600519" in seen["frames"]
    assert result["sources_attempted"] == ["eastmoney", "resilient_history"]


def test_validate_predictions_returns_not_executable_summary(
    monkeypatch,
    tmp_path: Path,
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text('{"symbol":"600519","status":"pending"}\n', encoding="utf-8")

    monkeypatch.setattr(
        "aqsp.ledger.base.read_ledger",
        lambda _path: [{"symbol": "600519", "status": "pending", "rating": "buy_candidate"}],
    )
    monkeypatch.setattr(daily_pipeline, "_build_data_source", lambda _config: object())
    monkeypatch.setattr(
        "aqsp.data.fetch_with_source",
        lambda *_args, **_kwargs: {
            "600519": pd.DataFrame([{"date": "2026-06-02", "close": 1.0}])
        },
    )
    monkeypatch.setattr(
        "aqsp.ledger.validate_predictions",
        lambda *_args, **_kwargs: type(
            "Validation",
            (),
            {
                "checked": 1,
                "wins": 1,
                "avg_return_pct": 2.3,
                "avg_excess_pct": 1.1,
                "skipped_not_executable": 2,
                "not_executable_reasons": {
                    "limit_up_at_open": 1,
                    "suspended_or_no_trade": 1,
                },
            },
        )(),
    )
    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_validate_predictions(
        config, logging.getLogger("test")
    )

    assert result["skipped_not_executable"] == 2
    assert result["not_executable_reasons"] == {
        "limit_up_at_open": 1,
        "suspended_or_no_trade": 1,
    }


def test_sync_paper_trades_writes_report(monkeypatch, tmp_path: Path) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    ledger_path = tmp_path / "predictions.jsonl"
    ledger_path.write_text('{"symbol":"600519","status":"pending"}\n', encoding="utf-8")

    monkeypatch.setattr(
        daily_pipeline,
        "_build_data_source",
        lambda _config: object(),
    )
    monkeypatch.setattr(
        "aqsp.data.fetch_with_source",
        lambda _source, _symbols, days=60: {
            "600519": pd.DataFrame([{"date": "2026-06-02"}])
        },
    )
    monkeypatch.setattr(
        "aqsp.ledger.base.read_ledger",
        lambda _path: [{"symbol": "600519", "status": "pending"}],
    )
    monkeypatch.setattr(
        "aqsp.paper.read_paper_trades",
        lambda _path: [{"symbol": "600519", "status": "open"}],
    )

    class FakeSummary:
        opened = 1
        closed = 0
        open_positions = 1
        pending_entry = 0
        not_executable = 0

    monkeypatch.setattr(
        "aqsp.paper.sync_paper_trades",
        lambda **_kwargs: FakeSummary(),
    )
    monkeypatch.setattr(
        "aqsp.paper.render_paper_report",
        lambda summary, trades: f"opened={summary.opened}, rows={len(trades)}",
    )

    config = daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path=ledger_path.name,
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    result = daily_pipeline._step_sync_paper_trades(config, logging.getLogger("test"))

    assert result["opened"] == 1
    assert result["open_positions"] == 1
    assert (tmp_path / "reports" / "paper.md").read_text(
        encoding="utf-8"
    ) == "opened=1, rows=1"


def _write_quote_plan_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_daily_quote_plan_fetches_only_eligible_pending_symbols_and_benchmarks_when_ledger_has_history(
    monkeypatch, tmp_path: Path,
) -> None:
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    rows = [
        {"symbol": "__RUN__", "name": "run_event", "status": "run_completed_no_picks"},
        {"symbol": "600001", "status": "validated", "benchmark_symbol": "000300"},
        {"symbol": "600002", "status": "pending", "rating": "buy_candidate", "benchmark_symbol": "000905"},
        {"symbol": "600002", "status": "pending", "rating": "strong_buy_candidate", "benchmark_symbol": "000852"},
        {"symbol": "600002", "status": "pending", "rating": "buy_candidate", "benchmark_symbol": "__RUN__"},
        {"symbol": "600003", "status": "not_executable", "benchmark_symbol": "000300"},
        {"symbol": "600004", "status": "pending", "rating": "watch", "benchmark_symbol": "000300"},
        {"symbol": "600005", "status": "pending", "rating": "buy_candidate", "quality_gate_action": "blocked"},
        {"symbol": "__RUN__", "name": "run_event", "status": "pending", "rating": "buy_candidate"},
        {"symbol": "600006", "name": "run_event", "status": "pending", "rating": "buy_candidate"},
    ]
    _write_quote_plan_rows(tmp_path / config.ledger_path, rows)
    requests = []
    def fetch(_config, symbols, **kwargs):
        requests.append((symbols, kwargs["benchmark_symbols"]))
        return {}, ["synthetic"]
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    daily._step_validate_predictions(config, logging.getLogger("test"))
    assert requests == [(["600002"], ["000905", "000852"])]


def test_daily_quote_plan_preserves_original_symbol_key_when_consumers_use_untrimmed_symbol(
    monkeypatch, tmp_path: Path,
) -> None:
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    _write_quote_plan_rows(tmp_path / config.ledger_path, [
        {"id": "signal", "symbol": " 600001 ", "status": "pending", "rating": "buy_candidate"}])
    requests = []

    def fetch(_config, symbols, **kwargs):
        requests.append(symbols)
        return {}, ["synthetic"]

    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    daily._step_validate_predictions(config, logging.getLogger("test"))
    daily._step_sync_paper_trades(config, logging.getLogger("test"))
    assert requests == [[" 600001 "], [" 600001 "]]


@pytest.mark.parametrize("rows", [
    [{"symbol": "__RUN__", "name": "run_event", "status": "run_completed_no_picks"}],
    [{"symbol": "600001", "status": "validated"}, {"symbol": "600002", "status": "closed"},
     {"symbol": "600003", "status": "not_executable"}, {"symbol": "600004", "status": "watch_only"}],
    [{"symbol": "600001", "status": "pending", "rating": "watch"},
     {"symbol": "600002", "status": "pending", "rating": "buy_candidate", "paper_review_eligible": False}],
])
def test_daily_quote_plan_preserves_price_less_validation_when_no_rows_need_quotes(
    monkeypatch, tmp_path: Path, rows: list[dict],
) -> None:
    from aqsp.ledger.base import read_ledger
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    path = tmp_path / config.ledger_path
    _write_quote_plan_rows(path, rows)
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", lambda *_args, **_kwargs: pytest.fail("no quote needed"))
    result = daily._step_validate_predictions(config, logging.getLogger("test"))
    assert result["frames_loaded"] == 0 and result["sources_attempted"] == []
    assert result["checked"] == 0
    expected = [{**row, "status": "watch_only"} if row["status"] == "pending" else row for row in rows]
    assert read_ledger(path) == expected


def test_daily_quote_plan_updates_only_unsynced_signals_and_active_paper_trades_when_history_exists(
    monkeypatch, tmp_path: Path,
) -> None:
    from aqsp.paper import PaperSummary
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    signals = [
        {"id": "event", "symbol": "__RUN__", "name": "run_event", "status": "run_completed_no_picks"},
        {"id": "done", "symbol": "600001", "status": "validated", "rating": "buy_candidate"},
        {"id": "new-validated", "symbol": "600002", "status": "validated", "rating": "buy_candidate"},
        {"id": "new-pending", "symbol": "600003", "status": "pending", "rating": "buy_candidate"},
        {"id": "duplicate", "symbol": "600003", "status": "validated", "rating": "buy_candidate"},
        {"id": "ineligible", "symbol": "600004", "status": "pending", "rating": "watch"},
        {"id": "blocked", "symbol": "600005", "status": "validated", "rating": "buy_candidate", "quality_gate_action": "blocked"},
        {"id": "terminal", "symbol": "600006", "status": "not_executable", "rating": "buy_candidate"},
        {"symbol": "600007", "status": "validated", "rating": "buy_candidate"},
    ]
    trades = [
        {"signal_id": "done", "symbol": "600001", "status": "closed"},
        {"signal_id": "open", "symbol": "600008", "status": "open", "paper_review_eligible": False},
        {"signal_id": "pending", "symbol": "600009", "status": "pending_entry", "rating": "watch"},
        {"signal_id": "pending-ineligible", "symbol": "600010", "status": "pending_entry", "paper_review_eligible": False},
        {"signal_id": "terminal", "symbol": "600011", "status": "not_executable"},
    ]
    _write_quote_plan_rows(tmp_path / config.ledger_path, signals)
    _write_quote_plan_rows(tmp_path / config.paper_ledger, trades)
    requests = []
    def fetch(_config, symbols, **kwargs):
        requests.append(symbols)
        return {}, ["synthetic"]
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    monkeypatch.setattr("aqsp.paper.sync_paper_trades", lambda **_kwargs: PaperSummary(0, 0, 0))
    monkeypatch.setattr("aqsp.paper.render_paper_report", lambda **_kwargs: "synthetic planning report")
    daily._step_sync_paper_trades(config, logging.getLogger("test"))
    assert requests == [["600002", "600003", "600008", "600009"]]


def test_daily_quote_plan_keeps_price_less_paper_conversion_and_report_when_entry_is_ineligible(
    monkeypatch, tmp_path: Path,
) -> None:
    from aqsp.paper import read_paper_trades
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    _write_quote_plan_rows(tmp_path / config.ledger_path, [])
    trade = {"id": "paper", "signal_id": "old", "symbol": "600001", "status": "pending_entry",
             "paper_review_eligible": False}
    _write_quote_plan_rows(tmp_path / config.paper_ledger, [trade])
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", lambda *_args, **_kwargs: pytest.fail("no quote needed"))
    result = daily._step_sync_paper_trades(config, logging.getLogger("test"))
    stored = read_paper_trades(tmp_path / config.paper_ledger)
    assert result["frames_loaded"] == 0 and result["sources_attempted"] == []
    assert stored[0]["status"] == "watch_only"
    assert stored[0]["symbol"] == trade["symbol"] and stored[0]["signal_id"] == trade["signal_id"]
    assert (tmp_path / config.paper_report_path).is_file()


def test_daily_quote_plan_updates_open_paper_trade_when_signal_ledger_is_empty(
    monkeypatch, tmp_path: Path,
) -> None:
    from aqsp.paper import read_paper_trades
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    _write_quote_plan_rows(tmp_path / config.ledger_path, [])
    trade = {"id": "paper", "signal_id": "old", "symbol": "600001", "status": "open",
             "entry_date": "2026-10-28", "entry_price": 10, "horizon_days": 2,
             "stop_loss": 8, "take_profit": 12, "fee_bps": 0, "slippage_bps": 0}
    _write_quote_plan_rows(tmp_path / config.paper_ledger, [trade])
    frame = pd.DataFrame([{"date": day, "open": 10, "high": 11, "low": 9, "close": 10.5}
                          for day in ("2026-10-28", "2026-10-29")])
    requests = []
    def fetch(_config, symbols, **kwargs):
        requests.append(symbols)
        return {"600001": frame}, ["synthetic"]
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    result = daily._step_sync_paper_trades(config, logging.getLogger("test"))
    assert requests == [["600001"]]
    assert result["closed"] == 1
    assert read_paper_trades(tmp_path / config.paper_ledger)[0]["status"] == "closed"


@pytest.mark.parametrize("status", ["pending", "validated"])
def test_daily_quote_plan_opens_unsynced_paper_signal_when_original_consumer_allows_it(
    monkeypatch, tmp_path: Path, status: str,
) -> None:
    from aqsp.paper import read_paper_trades
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    signal = {"id": "new-signal", "symbol": "600001", "status": status, "rating": "buy_candidate",
              "signal_date": "2026-10-28", "signal_close": 10, "horizon_days": 2,
              "stop_loss": 8, "take_profit": 12, "fee_bps": 0, "slippage_bps": 0}
    _write_quote_plan_rows(tmp_path / config.ledger_path, [
        {"symbol": "__RUN__", "status": "run_completed_no_picks", "name": "run_event"}, signal])
    before = (tmp_path / config.ledger_path).read_bytes()
    frame = pd.DataFrame([{"date": day, "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}
                          for day in ("2026-10-28", "2026-10-29")])
    requests = []
    def fetch(_config, symbols, **kwargs):
        requests.append(symbols)
        return {"600001": frame}, ["synthetic"]
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    result = daily._step_sync_paper_trades(config, logging.getLogger("test"))
    assert requests == [["600001"]] and result["opened"] == 1
    assert read_paper_trades(tmp_path / config.paper_ledger)[0]["status"] == "open"
    assert (tmp_path / config.ledger_path).read_bytes() == before


def test_daily_quote_plan_keeps_pending_entry_price_update_when_old_rating_is_not_tradable(
    monkeypatch, tmp_path: Path,
) -> None:
    from aqsp.paper import read_paper_trades
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    _write_quote_plan_rows(tmp_path / config.ledger_path, [])
    trade = {"id": "paper", "signal_id": "old", "symbol": "600001", "status": "pending_entry",
             "rating": "watch", "signal_date": "2026-10-28", "signal_close": 10, "horizon_days": 2,
             "stop_loss": 8, "take_profit": 12, "fee_bps": 0, "slippage_bps": 0}
    _write_quote_plan_rows(tmp_path / config.paper_ledger, [trade])
    frame = pd.DataFrame([{"date": day, "open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 1000}
                          for day in ("2026-10-28", "2026-10-29")])
    requests = []
    def fetch(_config, symbols, **kwargs):
        requests.append(symbols)
        return {"600001": frame}, ["synthetic"]
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", fetch)
    result = daily._step_sync_paper_trades(config, logging.getLogger("test"))
    assert requests == [["600001"]] and result["opened"] == 1
    assert read_paper_trades(tmp_path / config.paper_ledger)[0]["status"] == "open"


def test_daily_quote_plan_keeps_original_validation_when_frame_is_invalid(
    monkeypatch, tmp_path: Path,
) -> None:
    from aqsp.core.errors import DataError
    daily = _load_daily_pipeline_module()
    config = _pipeline_config(daily, tmp_path)
    _write_quote_plan_rows(tmp_path / config.ledger_path, [
        {"symbol": "600001", "status": "pending", "rating": "buy_candidate", "signal_date": "2026-10-28"}])
    monkeypatch.setattr(daily, "_fetch_history_frames_resilient", lambda *_args, **_kwargs:
                        ({"600001": pd.DataFrame([{"date": "2026-10-29", "close": 10}])}, ["synthetic"]))
    with pytest.raises(DataError, match="缺少必需列"):
        daily._step_validate_predictions(config, logging.getLogger("test"))


def test_resolve_symbols_keeps_full_available_universe_when_max_universe_zero(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class FakeSource:
        def get_available_symbols(self) -> list[str]:
            return ["000001", "000002", "000003"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="fake",
        mode="close",
        limit=10,
        max_universe=0,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "000001",
        "000002",
        "000003",
    ]


def test_resolve_symbols_truncates_available_universe_when_max_universe_positive(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class FakeSource:
        def get_available_symbols(self) -> list[str]:
            return ["000001", "000002", "000003"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="fake",
        mode="close",
        limit=10,
        max_universe=2,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "000001",
        "000002",
    ]


def test_resolve_symbols_samples_live_liquid_universe_across_turnover_ladder(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    seen: dict[str, object] = {}

    class FakeSource:
        def get_liquid_symbols(self, *, limit: int, min_amount: float) -> list[str]:
            seen["limit"] = limit
            seen["min_amount"] = min_amount
            return ["600000", "000001", "300750", "002594", "688981"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=3,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "600000",
        "300750",
        "688981",
    ]
    assert seen == {"limit": 0, "min_amount": 50_000_000}


def test_resolve_symbols_returns_full_sqlite_db_available_universe(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class FakeSource:
        def get_available_symbols(self) -> list[str]:
            return ["000001", "000002", "000003"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="sqlite_db",
        mode="close",
        limit=10,
        max_universe=0,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "000001",
        "000002",
        "000003",
    ]


def test_resolve_symbols_filters_sqlite_db_universe_by_recent_coverage(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    seen: dict[str, object] = {}

    class FakeSource:
        def get_available_symbols(self) -> list[str]:
            return ["000001", "000002", "000003"]

        def get_symbols_with_daily_coverage(
            self,
            symbols: list[str],
            start,
            end,
            *,
            min_rows: int | None = None,
        ) -> list[str]:
            seen["symbols"] = symbols
            seen["min_rows"] = min_rows
            return ["000001", "000003"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="sqlite_db",
        mode="close",
        limit=10,
        max_universe=0,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "000001",
        "000003",
    ]
    assert seen == {
        "symbols": ["000001", "000002", "000003"],
        "min_rows": None,
    }


def test_resolve_symbols_truncates_sqlite_db_available_universe_when_max_universe_positive(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class FakeSource:
        def get_available_symbols(self) -> list[str]:
            return ["000001", "000002", "000003"]

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setattr(
        daily_pipeline, "_build_data_source", lambda _config: FakeSource()
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="sqlite_db",
        mode="close",
        limit=10,
        max_universe=2,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "000001",
        "000002",
    ]


def test_resolve_symbols_falls_back_to_sqlite_pool_when_live_discovery_fails(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class LiveSource:
        def get_liquid_symbols(self, *, limit: int, min_amount: float) -> list[str]:
            raise daily_pipeline.DataError("live snapshot unavailable")

        def get_available_symbols(self) -> list[str]:
            raise daily_pipeline.DataError("live available unavailable")

    class SqliteSource:
        def get_liquid_symbols(self, *, limit: int, min_amount: float) -> list[str]:
            return ["600000", "000001", "300750"]

    def fake_build_data_source(config):
        assert config.source == "online_first"
        return LiveSource()

    def fake_build_named_source(source_name: str):
        if source_name == "sqlite_db":
            return SqliteSource()
        raise daily_pipeline.DataError(source_name)

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_SYMBOL_CACHE", "/missing/symbols.json")
    monkeypatch.setattr(daily_pipeline, "_build_data_source", fake_build_data_source)
    monkeypatch.setattr(
        "aqsp.data.source_factory.build_data_source",
        fake_build_named_source,
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="online_first",
        mode="close",
        limit=10,
        max_universe=2,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    assert daily_pipeline._resolve_symbols(config, logging.getLogger("test")) == [
        "600000",
        "000001",
    ]


def test_resolve_symbols_rejects_default_large_cap_pool_when_live_universe_missing(
    monkeypatch,
) -> None:
    from scripts import daily_pipeline

    class LiveSource:
        def get_liquid_symbols(self, *, limit: int, min_amount: float) -> list[str]:
            raise daily_pipeline.DataError("live snapshot unavailable")

        def get_available_symbols(self) -> list[str]:
            raise daily_pipeline.DataError("live available unavailable")

    def fake_build_data_source(config):
        assert config.source == "eastmoney"
        return LiveSource()

    def fake_build_named_source(source_name: str):
        raise daily_pipeline.DataError(source_name)

    monkeypatch.delenv("AQSP_SYMBOLS", raising=False)
    monkeypatch.setenv("AQSP_RUNTIME_SYMBOL_CACHE", "/missing/symbols.json")
    monkeypatch.setattr(daily_pipeline, "_build_data_source", fake_build_data_source)
    monkeypatch.setattr(
        "aqsp.data.source_factory.build_data_source",
        fake_build_named_source,
    )

    config = daily_pipeline.PipelineConfig(
        project_root=Path.cwd(),
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=2,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )

    with pytest.raises(daily_pipeline.DataError, match="拒绝退回默认大盘池"):
        daily_pipeline._resolve_symbols(config, logging.getLogger("test"))


# ── 因子 IC 回流（best-effort，pull 步骤恒不判失败）────────────────────────
def _pull_config(tmp_path: Path, daily_pipeline) -> object:
    return daily_pipeline.PipelineConfig(
        project_root=tmp_path,
        source="eastmoney",
        mode="close",
        limit=10,
        max_universe=50,
        min_avg_amount=50_000_000,
        max_data_lag_days=3,
        enable_online_factors=False,
        allow_online_fallback=True,
        ledger_path="data/predictions.jsonl",
        report_path="reports/latest.md",
        csv_path="reports/latest.csv",
        briefing_path="reports/briefing.md",
        paper_report_path="reports/paper.md",
        dashboard_html="dist/dashboard/index.html",
        dashboard_db="dist/dashboard/aqsp.db",
        paper_ledger="data/paper_trades.jsonl",
        closing_review_path="reports/closing_review.md",
        notify=False,
        notify_mode="summary",
        dry_run=False,
        enable_debate=False,
        enable_auto_evolution=False,
    )


def _write_fetch_script(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts" / "fetch_ic_diagnosis.sh").write_text(
        "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8"
    )


def test_pull_ic_step_success_marks_pulled_not_failed(
    monkeypatch, tmp_path: Path
) -> None:
    daily_pipeline = _load_daily_pipeline_module()
    _write_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 0

    monkeypatch.setattr(
        "subprocess.run", lambda *a, **k: _FakeProc(), raising=False
    )

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0, "best-effort 步骤恒 success（exit_code=0）"
    assert details["pulled"] is True
    assert details["fetch_exit_code"] == 0
    assert details["reason"] == "PULLED"


def test_pull_ic_step_no_result_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """fetch 判 NO_RESULT（exit 2）：无新结果、保留旧产物，但步骤不得判失败。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 2

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0, "NO_RESULT 不得让 pull 步骤失败"
    assert details["pulled"] is False
    assert details["fetch_exit_code"] == 2
    assert details["reason"] == "NO_RESULT"


def test_pull_ic_step_runner_unreachable_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """连不上 runner（exit 1）：保留本地旧产物，不阻断跑批。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 1

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["fetch_exit_code"] == 1
    assert details["reason"] == "RUNNER_UNREACHABLE"


def test_pull_ic_step_stale_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """IC_READY 陈旧（exit 3）：绝不冒充本周结果，保留旧产物，不阻断。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 3

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["fetch_exit_code"] == 3
    assert details["reason"] == "STALE"


def test_pull_ic_step_missing_script_skips_gracefully(
    tmp_path: Path,
) -> None:
    """fetch 脚本缺失（如旧 release 未带）：跳过，不报错、不阻断。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)  # 不写 fetch 脚本

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["reason"] == "script_missing"
    assert details["fetch_exit_code"] is None


def test_pull_ic_step_timeout_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """fetch 卡住超时：保留旧产物、不阻断（避免拖垮 18:00 主链路）。"""
    import subprocess as _sp

    daily_pipeline = _load_daily_pipeline_module()
    _write_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    def _raise_timeout(*a, **k):
        raise _sp.TimeoutExpired(cmd="bash", timeout=300)

    monkeypatch.setattr(
        "subprocess.run", _raise_timeout, raising=False
    )

    details = daily_pipeline._step_pull_ic_diagnosis(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["reason"] == "timeout"
    assert details["fetch_exit_code"] is None


def test_pipeline_includes_pull_step_before_closing_review() -> None:
    """pull 必须排在收盘复盘之前（收评日报读 freshly-pulled 的 JSON）。"""
    daily_pipeline = _load_daily_pipeline_module()
    src = (
        Path(daily_pipeline.__file__).read_text(encoding="utf-8")
    )
    idx_pull = src.find('("因子IC回流"')
    idx_review = src.find('("收盘复盘"')
    assert idx_pull > 0, "交易日管线缺少「因子IC回流」步骤"
    assert idx_review > idx_pull, "pull 步骤必须排在收盘复盘之前"


def _patch_risk_producers(monkeypatch, returns: dict) -> None:
    """把 4 个排雷/事件数据源的 load() mock 成给定返回值。

    returns 值：list（含数据 / 空表）/ Exception 子类（注入异常）。
    """
    mapping = {
        "holder_count": "aqsp.data.holder_num.HolderNumSource.load",
        "announcements": "aqsp.data.announcement.AnnouncementSource.load",
        "lockup": "aqsp.data.lockup.LockupSource.load",
        "longhubang": "aqsp.data.longhubang.LongHubangSource.load",
    }

    def _make_loader(value):
        if isinstance(value, type) and issubclass(value, Exception):
            def _loader(self, *a, **k):
                raise value("injected-failure")

            return _loader

        def _loader(self, *a, **k):
            return value

        return _loader

    for name, path in mapping.items():
        monkeypatch.setattr(path, _make_loader(returns.get(name, [1, 2, 3])), raising=True)


def test_risk_refresh_step_runs_after_data_update_before_closing_review() -> None:
    """排雷/事件预载必须排在「数据更新」之后、「收盘复盘」之前（同源 data root）。"""
    daily_pipeline = _load_daily_pipeline_module()
    src = Path(daily_pipeline.__file__).read_text(encoding="utf-8")
    idx_data = src.find('("数据更新"')
    idx_risk = src.find('("排雷/事件数据预载"')
    idx_review = src.find('("收盘复盘"')
    assert idx_data > 0 and idx_risk > idx_data, "排雷/事件预载须在数据更新之后"
    assert idx_review > idx_risk, "排雷/事件预载须排在收盘复盘之前"


def test_risk_refresh_step_all_sources_ok(monkeypatch, tmp_path: Path) -> None:
    """4 源全部产出：exit_code 恒 0、ok_count=4、各源标记 OK。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)
    _patch_risk_producers(
        monkeypatch,
        {
            "holder_count": [1, 2],
            "announcements": [3],
            "lockup": [4, 5],
            "longhubang": [6],
        },
    )

    details = daily_pipeline._step_refresh_risk_datasources(
        config, logging.getLogger("t")
    )
    assert details["exit_code"] == 0
    assert details["total"] == 4
    assert details["ok_count"] == 4
    assert details["sources"] == {
        "holder_count": "OK",
        "announcements": "OK",
        "lockup": "OK",
        "longhubang": "OK",
    }


def test_risk_refresh_step_empty_source_counts_as_ok(monkeypatch, tmp_path: Path) -> None:
    """空表仍算成功（不阻断）；对应过滤器/事件日历会自行降级为 data_missing。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)
    _patch_risk_producers(
        monkeypatch,
        {
            "holder_count": [],
            "announcements": [1],
            "lockup": [],
            "longhubang": [1],
        },
    )

    details = daily_pipeline._step_refresh_risk_datasources(
        config, logging.getLogger("t")
    )
    assert details["exit_code"] == 0
    assert details["ok_count"] == 4, "EMPTY 仍计入成功（不阻断跑批）"
    assert details["sources"]["holder_count"] == "EMPTY"
    assert details["sources"]["lockup"] == "EMPTY"


def test_risk_refresh_step_source_error_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """单源异常：仅记录、不阻断，exit_code 仍 0、ok_count 减一。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)
    _patch_risk_producers(
        monkeypatch,
        {
            "holder_count": [1],
            "announcements": ValueError,
            "lockup": [1],
            "longhubang": [1],
        },
    )

    details = daily_pipeline._step_refresh_risk_datasources(
        config, logging.getLogger("t")
    )
    assert details["exit_code"] == 0, "单源失败不得让本步骤判失败"
    assert details["ok_count"] == 3
    assert details["sources"]["announcements"].startswith("ERROR:")
    assert details["sources"]["holder_count"] == "OK"



# ---------------------------------------------------------------------------
# #684：影子账户回流步骤（best-effort，与因子 IC 回流同范式）
# ---------------------------------------------------------------------------


def _write_paper_fetch_script(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts" / "fetch_paper_arena.sh").write_text(
        "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8"
    )


def test_pull_paper_arena_step_success_marks_pulled(
    monkeypatch, tmp_path: Path
) -> None:
    """新产物 ⇒ exit_code=0（步骤成功）+ pulled=True。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_paper_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 0

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_paper_arena(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is True
    assert details["fetch_exit_code"] == 0
    assert details["reason"] == "PULLED"


def test_pull_paper_arena_stale_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """🔴 陈旧（exit 3）⇒ 保留本地旧产物，但步骤绝不判失败、不阻断跑批。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_paper_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 3

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_paper_arena(config, logging.getLogger("t"))
    assert details["exit_code"] == 0, "STALE 不得让 pull 步骤失败"
    assert details["pulled"] is False
    assert details["fetch_exit_code"] == 3
    assert details["reason"] == "STALE"


def test_pull_paper_arena_script_missing_is_not_a_failure(
    tmp_path: Path,
) -> None:
    """脚本不存在 ⇒ 跳过但仍 success（发版漏带脚本时不能阻断跑批）。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)

    details = daily_pipeline._step_pull_paper_arena(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["reason"] == "script_missing"
    assert details["fetch_exit_code"] is None


def test_pipeline_includes_paper_arena_pull_before_closing_review() -> None:
    """回流必须排在收盘复盘之前，且 DEST 与 bridge 读源同源。"""
    daily_pipeline = _load_daily_pipeline_module()
    src = Path(daily_pipeline.__file__).read_text(encoding="utf-8")
    idx_pull = src.find('("影子账户回流"')
    idx_review = src.find('("收盘复盘"')
    assert idx_pull > 0, "交易日管线缺少「影子账户回流」步骤"
    assert idx_review > idx_pull, "回流必须排在收盘复盘之前"
    assert 'env["DEST"] = str(data_root / "paper_arena.json")' in src, \
        "DEST 必须与 paper_arena_bridge.DEFAULT_PATH 同源（data/paper_arena.json）"


# ---------------------------------------------------------------------------
# #662：推送健康回流步骤（best-effort，与影子账户回流同范式）
# ---------------------------------------------------------------------------


def _write_push_health_fetch_script(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts" / "fetch_push_health.sh").write_text(
        "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8"
    )


def test_pull_push_health_step_success_marks_pulled(
    monkeypatch, tmp_path: Path
) -> None:
    """拉到新记录 ⇒ exit_code=0（步骤成功）+ pulled=True。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_push_health_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 0

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_push_health(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is True
    assert details["fetch_exit_code"] == 0
    assert details["reason"] == "PULLED"


def test_pull_push_health_regress_is_not_a_failure(
    monkeypatch, tmp_path: Path
) -> None:
    """🔴 远端比本地旧（exit 3）⇒ 保留本地，但步骤绝不判失败、不阻断跑批。"""
    daily_pipeline = _load_daily_pipeline_module()
    _write_push_health_fetch_script(tmp_path)
    config = _pull_config(tmp_path, daily_pipeline)

    class _FakeProc:
        returncode = 3

    monkeypatch.setattr("subprocess.run", lambda *a, **k: _FakeProc(), raising=False)

    details = daily_pipeline._step_pull_push_health(config, logging.getLogger("t"))
    assert details["exit_code"] == 0, "REGRESS 不得让 pull 步骤失败"
    assert details["pulled"] is False
    assert details["fetch_exit_code"] == 3
    assert details["reason"] == "REGRESS"


def test_pull_push_health_script_missing_is_not_a_failure(
    tmp_path: Path,
) -> None:
    """脚本不存在 ⇒ 跳过但仍 success（发版漏带脚本时不能阻断跑批）。"""
    daily_pipeline = _load_daily_pipeline_module()
    config = _pull_config(tmp_path, daily_pipeline)

    details = daily_pipeline._step_pull_push_health(config, logging.getLogger("t"))
    assert details["exit_code"] == 0
    assert details["pulled"] is False
    assert details["reason"] == "script_missing"
    assert details["fetch_exit_code"] is None


def test_pipeline_includes_push_health_pull_before_closing_review() -> None:
    """回流必须排在收盘复盘之前，且 DEST 与 bridge 读源同源。"""
    daily_pipeline = _load_daily_pipeline_module()
    src = Path(daily_pipeline.__file__).read_text(encoding="utf-8")
    idx_pull = src.find('("推送健康回流"')
    idx_review = src.find('("收盘复盘"')
    assert idx_pull > 0, "交易日管线缺少「推送健康回流」步骤"
    assert idx_review > idx_pull, "回流必须排在收盘复盘之前"
    assert 'env["DEST"] = str(data_root / "push_health.json")' in src, \
        "DEST 必须与 push_health_bridge.DEFAULT_PATH 同源（data/push_health.json）"


# ---------------------------------------------------------------------------
# #453：prod 小机内存峰值 —— 「策略运行」步 env 门控跳过
# ---------------------------------------------------------------------------


def test_strategy_step_runs_normally_when_env_unset(monkeypatch, tmp_path):
    """默认（不设 AQSP_SKIP_STRATEGY_STEP）⇒ 正常执行策略步。"""
    monkeypatch.delenv("AQSP_SKIP_STRATEGY_STEP", raising=False)
    called = {"n": 0}

    def _fake_step(config, logger):
        called["n"] += 1
        return {"exit_code": 0}

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setattr(daily_pipeline, "_step_run_strategy", _fake_step)
    config = _pipeline_config(daily_pipeline, tmp_path)
    result = daily_pipeline._run_strategy_step(config, logging.getLogger("test"))
    assert called["n"] == 1
    assert result.get("skipped") is not True


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "Yes"])
def test_strategy_step_skipped_when_env_truthy(monkeypatch, tmp_path, value):
    """AQSP_SKIP_STRATEGY_STEP 真值 ⇒ 策略步 no-op，且不触碰 _step_run_strategy。"""
    monkeypatch.setenv("AQSP_SKIP_STRATEGY_STEP", value)
    called = {"n": 0}

    def _boom(config, logger):  # noqa: ANN001
        called["n"] += 1
        raise AssertionError("env 开启时不得执行策略步")

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setattr(daily_pipeline, "_step_run_strategy", _boom)
    config = _pipeline_config(daily_pipeline, tmp_path)
    result = daily_pipeline._run_strategy_step(config, logging.getLogger("test"))
    assert called["n"] == 0
    assert result == {"skipped": True, "reason": "AQSP_SKIP_STRATEGY_STEP"}


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_strategy_step_not_skipped_when_env_falsy(monkeypatch, tmp_path, value):
    """AQSP_SKIP_STRATEGY_STEP 假值/未设 ⇒ 正常执行。"""
    monkeypatch.setenv("AQSP_SKIP_STRATEGY_STEP", value)
    called = {"n": 0}

    def _fake_step(config, logger):
        called["n"] += 1
        return {"exit_code": 0}

    daily_pipeline = _load_daily_pipeline_module()
    monkeypatch.setattr(daily_pipeline, "_step_run_strategy", _fake_step)
    config = _pipeline_config(daily_pipeline, tmp_path)
    result = daily_pipeline._run_strategy_step(config, logging.getLogger("test"))
    assert called["n"] == 1
    assert "skipped" not in result
