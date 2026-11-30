from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime
from pathlib import Path

from aqsp.core.time import SHANGHAI_TZ
from scripts.check_before_live import (
    KNOWN_UNKNOWN_CRON_SUBCOMMANDS,
    _bt_task_valid_subcommands,
    _check_strategy_executability_runtime_feedback,
    _cron_wrapper_unknown_subcommand,
    _check_strategy_weight_snapshot_audit,
    _schedule_matches_bt_action,
    _strategy_threshold_consistency_blockers,
    _check_notify_channels,
    check_before_live,
    _environment_path,
)
from aqsp.strategies.thresholds import (
    CompositeThresholds,
    MeanReversionThresholds,
    Thresholds,
    VolumeThresholds,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 与生产 `config/trading_holidays.json` 保持逐日一致的夹具副本（2026 年口径）。
# ⚠️ 不要手改这里——生产配置更新时同步，`test_fixture_calendar_matches_production_config_for_2026`
# 会在两边漂移时失败（#310/#312 的教训：夹具滞后 = 在测一个「不存在于生产」的日历）。
_FIXTURE_CALENDAR: dict = {
    "holidays": [
        "2026-01-01",
        "2026-01-02",
        "2026-01-03",
        "2026-02-15",
        "2026-02-16",
        "2026-02-17",
        "2026-02-18",
        "2026-02-19",
        "2026-02-20",
        "2026-02-21",
        "2026-02-22",
        "2026-02-23",
        "2026-04-04",
        "2026-04-05",
        "2026-04-06",
        "2026-05-01",
        "2026-05-02",
        "2026-05-03",
        "2026-05-04",
        "2026-05-05",
        "2026-06-19",
        "2026-06-20",
        "2026-06-21",
        "2026-09-25",
        "2026-09-26",
        "2026-09-27",
        "2026-10-01",
        "2026-10-02",
        "2026-10-03",
        "2026-10-04",
        "2026-10-05",
        "2026-10-06",
        "2026-10-07",
    ],
}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def test_environment_path_prefers_runtime_env_for_immutable_release(
    tmp_path: Path, monkeypatch
) -> None:
    release_root = tmp_path / "release"
    runtime_root = tmp_path / "runtime"
    release_root.mkdir()
    runtime_root.mkdir()
    (runtime_root / ".env").write_text("AQSP_SOURCE=sqlite_db\n", encoding="utf-8")
    monkeypatch.setenv("AQSP_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.delenv("AQSP_ENV_FILE", raising=False)

    assert _environment_path(release_root) == runtime_root / ".env"


def _write_runtime_outputs(root: Path) -> None:
    for rel in (
        "reports/latest.md",
        "reports/briefing.md",
        "reports/closing_review.md",
        "dist/dashboard/index.html",
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ok\n", encoding="utf-8")
    (root / "reports" / "walkforward-grid-latest.md").write_text(
        "### PBO 失败定位\n"
        "CSCV 失败组合占比\n"
        "最差对齐周期\n"
        "训练选中变体\n"
        "测试最优变体\n",
        encoding="utf-8",
    )
    (root / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 5000\n"
        "### PBO 失败定位\n"
        "CSCV 失败组合占比\n"
        "最差对齐周期\n"
        "训练选中变体\n"
        "测试最优变体\n",
        encoding="utf-8",
    )


def _touch_runtime_db(root: Path, name: str, *, mtime_day: date) -> str:
    path = root / "data" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("sqlite placeholder\n", encoding="utf-8")
    timestamp = datetime(
        mtime_day.year,
        mtime_day.month,
        mtime_day.day,
        18,
        0,
        0,
        tzinfo=SHANGHAI_TZ,
    ).timestamp()
    os.utime(path, (timestamp, timestamp))
    return str(path.relative_to(root))


def _prepare_ready_runtime(root: Path) -> None:
    raw_db = _touch_runtime_db(root, "astocks_raw.db", mtime_day=date(2026, 6, 12))
    (root / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        f"AQSP_SQLITE_DB_PATH={raw_db}\n"
        "AQSP_NOTIFY=true\n"
        "SERVERCHAN_SENDKEY=sctp_test_key\n",
        encoding="utf-8",
    )
    _write_json(
        root / "config/trading_holidays.json",
        _FIXTURE_CALENDAR,
    )
    _write_json(
        root / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
            "effective_symbols": 5000,
            "window_mode": "rolling_recent",
            "production_gate_coverage": {
                "stock_symbols": 5533,
                "covered_symbols": 5000,
                "coverage_mode": "auto_recent_window",
            },
        },
    )
    _write_jsonl(
        root / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "watch_only",
            }
            for day in range(1, 31)
        ],
    )
    _write_jsonl(
        root / "data/paper_trades.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "entry_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "closed",
                "signal_id": f"sig-{day}",
            }
            for day in range(1, 31)
        ],
    )
    _write_jsonl(
        root / "data/daily_run_history.jsonl",
        [{"date": f"2026-06-{day:02d}", "success": True} for day in range(1, 6)],
    )
    _write_runtime_outputs(root)


def test_check_before_live_passes_when_all_hard_gates_are_met(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        thresholds=Thresholds(
            volume=VolumeThresholds(enabled=False),
            mean_reversion=MeanReversionThresholds(enabled=False),
            composite=CompositeThresholds(
                quality_weight=0.0,
                value_weight=0.0,
                volume_weight=0.0,
                triple_rise_weight=0.3,
            ),
        ),
    )

    assert all(finding.ok for finding in findings)


def test_check_before_live_blocks_missing_critical_trading_holiday(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "config/trading_holidays.json",
        {"holidays": ["2026-01-01"]},
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
    )

    finding = next(
        item for item in findings if item.gate == "trading_calendar_coverage"
    )
    assert finding.ok is False
    assert "2026-02-16" in finding.detail
    # 02-23（周一）曾整段缺失，导致被误判成交易日（issue #312）。
    assert "2026-02-23" in finding.detail
    assert "2026-06-19" in finding.detail


def test_fixture_calendar_matches_production_config_for_2026() -> None:
    """夹具日历必须与生产 `config/trading_holidays.json` 的 2026 年逐日一致。

    ⚠️ 防漂移守卫（issue #310/#312 的教训）：生产日历改了、夹具忘了同步时，
    `_prepare_ready_runtime` 跑的是一个「不存在于生产」的日历，`all gates met`
    全绿也是假绿。只比对 2026 年（夹具的 `today` 固定在 2026-06-14）；
    生产配置 11 月起补 2027 年份时本守卫不失效（见 issue #314）。
    """
    production = json.loads(
        (PROJECT_ROOT / "config" / "trading_holidays.json").read_text(
            encoding="utf-8"
        )
    )
    prod_2026 = {
        str(item) for item in production.get("holidays", []) if str(item).startswith("2026")
    }
    fixture_2026 = {
        str(item)
        for item in _FIXTURE_CALENDAR["holidays"]
        if str(item).startswith("2026")
    }
    assert fixture_2026 == prod_2026, (
        "夹具日历与生产配置在 2026 年发生漂移："
        f"仅夹具有 {sorted(fixture_2026 - prod_2026)}；"
        f"仅生产有 {sorted(prod_2026 - fixture_2026)}。请同步 _FIXTURE_CALENDAR。"
    )


def test_strategy_threshold_consistency_blocks_enabled_zero_weight() -> None:
    thresholds = Thresholds(
        volume=VolumeThresholds(enabled=True),
        composite=CompositeThresholds(volume_weight=0.0),
    )

    blockers = _strategy_threshold_consistency_blockers(thresholds)

    assert "volume.enabled=true but composite.volume_weight<=0" in blockers


def test_strategy_threshold_consistency_blocks_disabled_positive_weight() -> None:
    thresholds = Thresholds(
        mean_reversion=MeanReversionThresholds(enabled=False),
        composite=CompositeThresholds(mean_reversion_weight=0.2),
    )

    blockers = _strategy_threshold_consistency_blockers(thresholds)

    assert (
        "mean_reversion.enabled=false but composite.mean_reversion_weight>0" in blockers
    )


def test_strategy_threshold_consistency_blocks_invalid_blend_weights() -> None:
    thresholds = Thresholds(
        composite=CompositeThresholds(
            base_blend_weight=0.8,
            regime_blend_weight=0.4,
        ),
    )

    blockers = _strategy_threshold_consistency_blockers(thresholds)

    assert "composite blend weights must sum to 1.0" in blockers[0]


def test_check_before_live_blocks_unblended_regime_screening_weights(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/strategy.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def strategy_weights_for_regime(thresholds, regime):\n"
        "    return {strategy_id: weight for strategy_id, weight in items}\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "regime_strategy_weight_blending"
    )
    assert finding.ok is False
    assert "same composite regime blend formula" in finding.detail


def test_check_before_live_blocks_missing_runtime_threshold_application(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/strategy.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def screen_universe(frames, config, thresholds=None):\n"
        "    current_thresholds = thresholds\n"
        "    return score_symbol(symbol, frame, config, scoring, current_thresholds.internet_strategy)\n"
        "def score_symbol(symbol, frame, config, scoring, internet_strategy=None):\n"
        "    for signal in strategy_signals:\n"
        "        weight = config.strategy_weights.get(signal.strategy_id, 1.0)\n"
        "def strategy_weights_for_regime(thresholds, regime):\n"
        "    return {strategy_id: _blend_regime_multiplier(thresholds, weight) for strategy_id, weight in items}\n"
        "def _blend_regime_multiplier(thresholds, weight):\n"
        "    base_blend_weight = thresholds.composite.base_blend_weight\n"
        "    regime_blend_weight = thresholds.composite.regime_blend_weight\n"
        "    return base_blend_weight + regime_blend_weight * weight\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item
        for item in findings
        if item.gate == "strategy_runtime_threshold_application"
    )
    assert finding.ok is False
    assert "full Thresholds" in finding.detail


def test_check_before_live_blocks_runtime_synthetic_regime_scoring(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/regime/runtime.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def detect_runtime_regime(frames, *, benchmark_symbol):\n"
        "    synthetic = build_synthetic_regime_frame(frames)\n"
        "    return detector.detect({'synthetic_market': synthetic}).name\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "runtime_regime_requires_benchmark"
    )
    assert finding.ok is False
    assert "benchmark data is missing" in finding.detail


def test_check_before_live_accepts_context_runtime_regime_fail_closed(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/regime/runtime.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def detect_runtime_regime(frames, *, benchmark_symbol):\n"
        "    return detect_runtime_regime_context(frames, benchmark_symbol=benchmark_symbol).regime\n"
        "def detect_runtime_regime_context(frames, *, benchmark_symbol):\n"
        "    if not benchmark_symbol:\n"
        '        return RuntimeRegimeContext("", "", 0.0, 0.0, "missing_benchmark")\n'
        "    bench_frame = frames.get(benchmark_symbol)\n"
        "    if bench_frame is None or bench_frame.empty:\n"
        '        return RuntimeRegimeContext("", "", 0.0, 0.0, "missing_benchmark")\n'
        '    return RuntimeRegimeContext("stable_bull", "bull", 0.72, 0.1, "hmm")\n',
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "runtime_regime_requires_benchmark"
    )
    assert finding.ok is True
    assert finding.detail == "ok"


def test_check_before_live_blocks_small_runtime_universe_cap(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\nAQSP_MAX_UNIVERSE=300\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "runtime_universe_cap")
    assert finding.ok is False
    assert "AQSP_MAX_UNIVERSE=300" in finding.detail


def test_check_before_live_blocks_small_runtime_symbol_override(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\nAQSP_SYMBOLS=600519,300750,000001\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "runtime_symbol_override")
    assert finding.ok is False
    assert "AQSP_SYMBOLS=3" in finding.detail


def test_check_before_live_blocks_runtime_online_fallback(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=auto\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=true\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "runtime_data_source_config"
    )
    assert finding.ok is False
    assert "AQSP_SOURCE=auto" in finding.detail
    assert "AQSP_ALLOW_ONLINE_FALLBACK" in finding.detail


def test_check_before_live_blocks_runtime_qfq_sqlite_db(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _touch_runtime_db(tmp_path, "astocks_qfq.db", mtime_day=date(2026, 6, 12))
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_qfq.db\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "runtime_sqlite_price_mode"
    )
    assert finding.ok is False
    assert "astocks_qfq.db" in finding.detail


def test_check_before_live_blocks_runtime_ledger_path_drift(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_LEDGER=data/coldstart_predictions.jsonl\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "runtime_ledger_paths")
    assert finding.ok is False
    assert "ledger path drift" in finding.detail
    assert "AQSP_LEDGER=data/coldstart_predictions.jsonl" in finding.detail


def test_check_before_live_blocks_coldstart_db_drift_for_sqlite_runtime(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _touch_runtime_db(tmp_path, "coldstart_qfq.db", mtime_day=date(2026, 6, 12))
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_COLDSTART_DB_PATH=data/coldstart_qfq.db\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "coldstart_runtime_alignment"
    )
    assert finding.ok is False
    assert "AQSP_COLDSTART_DB_PATH" in finding.detail


def test_check_before_live_blocks_legacy_coldstart_update_script_override(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_COLDSTART_UPDATE_SCRIPT=/opt/market-data/update_daily.py\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "coldstart_runtime_alignment"
    )
    assert finding.ok is False
    assert "legacy qfq updater" in finding.detail


def test_check_before_live_blocks_stale_runtime_sqlite_db(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _touch_runtime_db(tmp_path, "astocks_raw.db", mtime_day=date(2026, 6, 10))

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "runtime_sqlite_freshness")
    assert finding.ok is False
    assert "mtime=2026-06-10" in finding.detail
    assert "require >= 2026-06-12" in finding.detail


def test_check_before_live_blocks_partial_runtime_sqlite_db_coverage(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    db_path = tmp_path / "data" / "astocks_raw.db"
    db_path.unlink()
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TABLE IF EXISTS daily_qfq")
        conn.execute(
            "CREATE TABLE daily_qfq (ts_code TEXT NOT NULL, trade_date TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO daily_qfq(ts_code, trade_date) VALUES(?, ?)",
            [(f"{idx:06d}.SH", "20260612") for idx in range(2999)],
        )
        conn.commit()
    timestamp = datetime(2026, 6, 12, 18, 0, 0).timestamp()
    os.utime(db_path, (timestamp, timestamp))

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "runtime_sqlite_freshness")
    assert finding.ok is False
    assert "2026-06-12 rows=2999/3000 symbols" in finding.detail


def test_check_before_live_blocks_missing_executability_runtime_feedback(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    runtime_path = tmp_path / "src/aqsp/ledger/runtime.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n    pass\n", encoding="utf-8"
    )
    runtime_path.write_text(
        "def count_independent_signal_days(path):\n    return 30\n", encoding="utf-8"
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item
        for item in findings
        if item.gate == "strategy_executability_runtime_feedback"
    )
    assert finding.ok is False
    assert "not_executable" in finding.detail


def test_check_before_live_blocks_executability_feedback_applied_to_weights(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    runtime_path = tmp_path / "src/aqsp/ledger/runtime.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n"
        "    executability_adjustments, executability_reasons = (\n"
        "        strategy_executability_weight_adjustments(args.ledger)\n"
        "    )\n"
        "    for strategy_id, multiplier in executability_adjustments.items():\n"
        "        if strategy_id not in weights:\n"
        "            continue\n"
        "        weights[strategy_id] = float(weights[strategy_id]) * float(multiplier)\n"
        "        reason = executability_reasons.get(strategy_id, '')\n"
        "        if reason:\n"
        "            strategy_weight_reasons[strategy_id] = reason\n"
        "    print('不可成交反馈降权: ok')\n",
        encoding="utf-8",
    )
    runtime_path.write_text(
        "def strategy_executability_weight_adjustments(path):\n    return {}, {}\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item
        for item in findings
        if item.gate == "strategy_executability_runtime_feedback"
    )
    assert finding.ok is False
    assert "deterministic" in finding.detail


def test_check_before_live_blocks_executability_feedback_with_formal_runtime_ledger(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    runtime_path = tmp_path / "src/aqsp/ledger/runtime.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n"
        "    executability_adjustments, executability_reasons = (\n"
        "        strategy_executability_weight_adjustments(formal_ledger_path)\n"
        "    )\n"
        "    for strategy_id, multiplier in executability_adjustments.items():\n"
        "        if strategy_id not in weights:\n"
        "            continue\n"
        "        weights[strategy_id] = float(weights[strategy_id]) * float(multiplier)\n"
        "        reason = executability_reasons.get(strategy_id, '')\n"
        "        if reason:\n"
        "            strategy_weight_reasons[strategy_id] = reason\n"
        "    print('不可成交反馈降权: ok')\n",
        encoding="utf-8",
    )
    runtime_path.write_text(
        "def strategy_executability_weight_adjustments(path):\n    return {}, {}\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item
        for item in findings
        if item.gate == "strategy_executability_runtime_feedback"
    )
    assert finding.ok is False
    assert "deterministic" in finding.detail


def test_strategy_executability_runtime_feedback_accepts_current_runtime_contract(
    tmp_path: Path,
) -> None:
    cli_path = tmp_path / "src/aqsp/cli.py"
    runtime_path = tmp_path / "src/aqsp/ledger/runtime.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n"
        "    weights = _runtime_strategy_weights(thresholds, regime)\n"
        "    config = ScreeningConfig(strategy_weights=weights)\n",
        encoding="utf-8",
    )
    runtime_path.write_text(
        "def strategy_executability_weight_adjustments(path):\n    return {}, {}\n",
        encoding="utf-8",
    )

    finding = _check_strategy_executability_runtime_feedback(tmp_path)

    assert finding.ok is True
    assert finding.detail == "ok"


def test_strategy_weight_snapshot_audit_accepts_current_runtime_fields(
    tmp_path: Path,
) -> None:
    cli_path = tmp_path / "src/aqsp/cli.py"
    ledger_path = tmp_path / "src/aqsp/ledger/base.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def _runtime_weight_snapshot():\n    return {}\n\n"
        "def _attach_runtime_weight_snapshot(picks):\n"
        "    snapshot = _runtime_weight_snapshot()\n"
        '    return [{"strategy_weight_snapshot": snapshot}]\n\n'
        "def _run_scheduled_legacy(args):\n"
        "    screened_picks = _attach_runtime_weight_snapshot(\n"
        "        screened_picks, strategy_weights=weights\n"
        "    )\n",
        encoding="utf-8",
    )
    ledger_path.write_text(
        "prediction_fields = {\n"
        '    "strategy_weight_snapshot": pick.metrics.get("strategy_weight_snapshot", {}),\n'
        '    "composite_score_raw": pick.metrics.get("composite_score_raw", 0.0),\n'
        '    "composite_score_normalized": pick.metrics.get("composite_score_normalized", 0.0),\n'
        '    "base_score_before_composite": pick.metrics.get("base_score_before_composite", 0.0),\n'
        '    "final_score_after_composite": pick.metrics.get("final_score_after_composite", pick.score),\n'
        "}\n",
        encoding="utf-8",
    )

    finding = _check_strategy_weight_snapshot_audit(tmp_path)

    assert finding.ok is True
    assert finding.detail == "ok"


def test_check_before_live_blocks_small_symbol_walkforward_gate(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 300\n",
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
            "effective_symbols": 300,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is False
    assert "300/3000 effective symbols" in finding.detail
    assert "smoke tests only" in finding.detail


def test_check_before_live_blocks_when_gate_and_report_symbol_counts_diverge(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 300\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is False
    assert "symbol count mismatch" in finding.detail
    assert "report=300" in finding.detail
    assert "gate=5000" in finding.detail


def test_check_before_live_keeps_gate_effective_symbols_when_status_coverage_differs(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 5000\n",
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "blocked_coverage",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "coverage": {
                "covered_symbols": 1286,
            },
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is True
    assert "5000/5533 effective symbols" in finding.detail


def test_check_before_live_falls_back_to_status_coverage_when_gate_missing_effective_symbols(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data" / "walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
            "window_mode": "rolling_recent",
            "production_gate_coverage": {
                "stock_symbols": 5533,
                "coverage_mode": "auto_recent_window",
            },
        },
    )
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 1286\n",
        encoding="utf-8",
    )
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "blocked_coverage",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "coverage": {
                "covered_symbols": 1286,
            },
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is False
    assert "1286/5533 effective symbols" in finding.detail
    assert "require >= 4980" in finding.detail


def test_check_before_live_accepts_selected_symbol_denominator_from_production_gate(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data" / "walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
            "effective_symbols": 5157,
            "window_mode": "rolling_recent",
            "production_gate_coverage": {
                "stock_symbols": 5797,
                "covered_symbols": 5157,
                "selected_symbols": 5193,
                "coverage_mode": "auto_recent_window",
            },
        },
    )
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 5157\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is True
    assert "5157/5193 effective symbols" in finding.detail


def test_check_before_live_blocks_drifted_launchd_wrapper(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    repo_wrapper_dir = tmp_path / "scripts" / "launchd"
    repo_wrapper_dir.mkdir(parents=True, exist_ok=True)
    (repo_wrapper_dir / "aqsp_daily_run_wrapper.sh").write_text(
        "#!/usr/bin/env bash\nexec repo\n",
        encoding="utf-8",
    )
    fake_home = tmp_path / "fake-home"
    wrapper_dir = fake_home / ".aqsp"
    wrapper_dir.mkdir(parents=True, exist_ok=True)
    (wrapper_dir / "aqsp_daily_run_wrapper.sh").write_text(
        "#!/usr/bin/env bash\n# aqsp paper\n# 周末跳过\n",
        encoding="utf-8",
    )

    original_home = Path.home
    try:
        Path.home = lambda: fake_home  # type: ignore[method-assign]
        findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finally:
        Path.home = original_home  # type: ignore[method-assign]

    finding = next(item for item in findings if item.gate == "launchd_wrapper_drift")
    assert finding.ok is False
    assert "drifted" in finding.detail


def test_check_before_live_reads_only_formal_production_report_for_symbol_count(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 3199\n",
        encoding="utf-8",
    )
    (
        tmp_path / "reports" / "walkforward-grid-raw-production-diagnostic-latest.md"
    ).write_text(
        "**标的数量**: 3200\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is False
    assert "symbol count mismatch" in finding.detail
    assert "report=3199" in finding.detail
    assert "gate=5000" in finding.detail


def test_check_before_live_accepts_markdown_table_effective_symbols_report(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "| 项目 | 值 |\n|------|-----|\n| effective_symbols | 5000 |\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(
        item for item in findings if item.gate == "walkforward_market_coverage"
    )

    assert finding.ok is True


def test_check_before_live_blocks_when_walkforward_gate_failed(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.75,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    assert any(
        finding.gate == "walkforward_gate" and not finding.ok for finding in findings
    )


def test_check_before_live_distinguishes_failed_gate_from_timeout_rerun(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 0.8275,
            "pbo": 0.7778,
            "pbo_valid": True,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 28,
            "effective_symbols": 5000,
        },
    )
    _write_json(
        tmp_path / "data/walkforward_production_status.json",
        {
            "status": "timeout",
            "updated_at": "2026-06-30T13:56:09+08:00",
            "child_exit_code": 124,
            "timeout_seconds": 1500,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "DSR=0.8275 <= 1.0" in finding.detail
    assert "production_status: status=timeout" in finding.detail
    assert (
        "production rerun timed out before producing new DSR/PBO evidence"
        in finding.detail
    )
    assert "keeping previous failed gate active" in finding.detail


def test_check_before_live_blocks_when_walkforward_metrics_are_invalid(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": "not-a-number",
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    assert any(
        finding.gate == "walkforward_gate" and not finding.ok for finding in findings
    )


def test_check_before_live_blocks_non_boolean_gate_flags(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": "true",
            "dsr_pass": "true",
            "pbo_pass": "true",
            "both_pass": "true",
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "pbo_valid flag missing/invalid/false" in finding.detail
    assert "both_pass flag missing/invalid/false" in finding.detail


def test_check_before_live_blocks_non_integer_period_count(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": True,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "n_periods missing/invalid" in finding.detail


def test_check_before_live_blocks_boolean_or_nan_metrics(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": True,
            "pbo": "NaN",
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "deflated_sharpe missing/invalid" in finding.detail
    assert "pbo missing/invalid" in finding.detail


def test_check_before_live_blocks_string_numeric_metrics(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": "1.2",
            "pbo": "0.24",
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "deflated_sharpe missing/invalid" in finding.detail
    assert "pbo missing/invalid" in finding.detail


def test_check_before_live_explains_zero_period_walkforward_block(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.24,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": True,
            "both_pass": True,
            "n_periods": 0,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))
    finding = next(item for item in findings if item.gate == "walkforward_gate")

    assert finding.ok is False
    assert "n_periods=FAIL(0)" in finding.detail
    assert "blockers: n_periods=0" in finding.detail


def test_check_before_live_blocks_when_signal_samples_are_too_small(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "watch_only",
            }
            for day in range(1, 10)
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    assert any(
        finding.gate == "signal_sample_size" and not finding.ok for finding in findings
    )


def test_check_before_live_ignores_simulated_and_strategy_grouped_samples(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_date": f"2026-05-{day:02d}",
            "signal_day_group": f"2026-05-{day:02d}_volume_breakout",
            "symbol": "600519",
            "status": "watch_only",
        }
        for day in range(1, 16)
    ]
    rows.extend(
        {
            "signal_date": f"2026-05-{day:02d}",
            "signal_day_group": f"2026-05-{day:02d}_mock",
            "symbol": "000001",
            "is_simulated": True,
        }
        for day in range(16, 31)
    )
    rows.append(
        {
            "signal_date": "2026-05-01",
            "signal_day_group": "2026-05-01_rps_momentum",
            "symbol": "300750",
            "status": "watch_only",
        }
    )
    _write_jsonl(tmp_path / "data/predictions.jsonl", rows)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "signal_sample_size")
    assert finding.ok is False
    assert (
        finding.detail
        == "15/30 real independent signal days; latest real signal day=2026-05-15; excluded simulated days=15"
    )


def test_check_before_live_counts_runtime_signal_date_aliases(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_day_group": f"2026-05-{day:02d}_ma_pullback",
            "symbol": "600519",
            "status": "watch_only",
        }
        for day in range(1, 11)
    ]
    rows.extend(
        {
            "created_at": f"2026-05-{day:02d}T18:00:00+08:00",
            "symbol": "000001",
            "rating": "watch",
        }
        for day in range(11, 21)
    )
    rows.extend(
        {
            "date": f"2026-05-{day:02d}",
            "symbol": "601318",
            "score": 42.0,
        }
        for day in range(21, 31)
    )
    _write_jsonl(tmp_path / "data/predictions.jsonl", rows)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "signal_sample_size")
    assert finding.ok is True
    assert (
        finding.detail
        == "30/30 real independent signal days; latest real signal day=2026-05-30"
    )


def test_check_before_live_excludes_not_executable_from_signal_sample_size(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_day_group": f"2026-05-{day:02d}_ma_pullback",
            "symbol": "600519",
            "status": "watch_only",
        }
        for day in range(1, 30)
    ]
    rows.append(
        {
            "created_at": "2026-05-30T18:00:00+08:00",
            "symbol": "300750",
            "status": "not_executable",
        }
    )
    _write_jsonl(tmp_path / "data/predictions.jsonl", rows)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "signal_sample_size")
    assert finding.ok is False
    assert (
        finding.detail
        == "29/30 real independent signal days; latest real signal day=2026-05-29"
    )


def test_check_before_live_blocks_when_gate_notify_state_missing_after_cold_start_ready(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-14",
            "deflated_sharpe": 0.82,
            "pbo": 0.7778,
            "pbo_valid": True,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 19,
            "effective_symbols": 5209,
            "data_end": "2026-06-13",
        },
    )
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "watch_only",
            }
            for day in range(1, 31)
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "gate_cold_start_alignment"
    )
    assert finding.ok is False
    assert "gate notify state missing/unreadable" in finding.detail


def test_check_before_live_blocks_when_gate_notify_state_still_marks_cold_start(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "watch_only",
            }
            for day in range(1, 31)
        ],
    )
    (tmp_path / "data" / "gate_notify_state.json").write_text(
        json.dumps(
            {
                "sent_by_date": {
                    "2026-06-14": {
                        "fingerprint": "cold_start|dsr",
                        "status": "sent",
                    }
                }
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "gate_cold_start_alignment"
    )
    assert finding.ok is False
    assert "latest gate fingerprint still contains cold_start" in finding.detail


def test_check_before_live_passes_when_gate_notify_state_is_cleared_for_open_gate(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "gate_cold_start_alignment"
    )
    assert finding.ok is True
    assert "current gate open and gate notify state already cleared" in finding.detail


def test_check_before_live_blocks_when_gate_notify_state_fingerprint_drifted(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-14",
            "deflated_sharpe": 0.82,
            "pbo": 0.7778,
            "pbo_valid": True,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 19,
            "effective_symbols": 5209,
            "data_end": "2026-06-13",
        },
    )
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "watch_only",
            }
            for day in range(1, 31)
        ],
    )
    (tmp_path / "data" / "gate_notify_state.json").write_text(
        json.dumps(
            {
                "sent_by_date": {
                    "2026-06-14": {
                        "fingerprint": "dsr|pbo|market_coverage_insufficient",
                        "status": "suppressed",
                    }
                }
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "gate_cold_start_alignment"
    )
    assert finding.ok is False
    assert "gate notify fingerprint drifted" in finding.detail


def test_check_before_live_blocks_when_paper_tracking_samples_are_too_small(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/paper_trades.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": "600519",
                "status": "closed",
            }
            for day in range(1, 10)
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "paper_tracking_sample_size"
    )
    assert finding.ok is False
    assert (
        finding.detail
        == "9/30 real paper tracking days; no additional tradable signal days available yet"
    )


def test_check_before_live_counts_real_paper_tracking_statuses(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_date": f"2026-05-{day:02d}",
            "symbol": "600519",
            "status": "closed",
        }
        for day in range(1, 11)
    ]
    rows.extend(
        {
            "signal_date": f"2026-05-{day:02d}",
            "symbol": "000001",
            "status": "open",
        }
        for day in range(11, 21)
    )
    rows.extend(
        {
            "signal_date": f"2026-05-{day:02d}",
            "symbol": "300750",
            "status": "not_executable",
        }
        for day in range(21, 31)
    )
    rows.extend(
        [
            {
                "signal_date": "2026-05-01",
                "symbol": "600519",
                "status": "closed",
            },
            {
                "signal_date": "2026-05-31",
                "symbol": "688981",
                "status": "closed",
                "is_simulated": True,
            },
            {
                "signal_date": "2026-06-01",
                "symbol": "601318",
                "status": "watch_only",
            },
        ]
    )
    _write_jsonl(tmp_path / "data/paper_trades.jsonl", rows)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "paper_tracking_sample_size"
    )
    assert finding.ok is True
    assert finding.detail == "30/30 real paper tracking days"


def test_check_before_live_reports_missing_tradable_signal_days_for_paper_samples(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": "2026-05-01",
                "symbol": "600519",
                "status": "pending",
                "rating": "buy_candidate",
            },
            {
                "signal_date": "2026-05-02",
                "symbol": "000001",
                "status": "watch_only",
                "rating": "avoid",
            },
        ],
    )
    _write_jsonl(
        tmp_path / "data/paper_trades.jsonl",
        [
            {
                "signal_date": "2026-05-03",
                "symbol": "300750",
                "status": "closed",
            }
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "paper_tracking_sample_size"
    )
    assert finding.ok is False
    assert "missing tradable signal days=1 [2026-05-01]" in finding.detail


def test_check_before_live_allows_paper_samples_when_all_tradable_days_are_covered(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": f"600{day:03d}",
                "status": "pending",
                "rating": "buy_candidate",
            }
            for day in range(1, 27)
        ],
    )
    _write_jsonl(
        tmp_path / "data/paper_trades.jsonl",
        [
            {
                "signal_date": f"2026-05-{day:02d}",
                "symbol": f"600{day:03d}",
                "status": "closed",
            }
            for day in range(1, 27)
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "paper_tracking_sample_size"
    )
    assert finding.ok is True
    assert (
        finding.detail
        == "26/30 real paper tracking days; tradable signal day ceiling=26/30"
    )


def test_check_before_live_blocks_signal_samples_counting_paper_statuses(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    runtime_path = tmp_path / "src/aqsp/ledger/runtime.py"
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_text(
        'REAL_SIGNAL_STATUSES = frozenset({"pending", "open", "closed"})\n'
        'PAPER_TRACKING_STATUSES = frozenset({"open", "closed"})\n'
        "def count_independent_signal_days(path):\n    return 30\n"
        "def count_paper_tracking_days(path):\n    return 30\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "signal_sample_status_boundary"
    )
    assert finding.ok is False
    assert "paper-only statuses" in finding.detail


def test_check_before_live_blocks_high_strategy_not_executable_rate(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_date": f"2026-05-{idx + 1:02d}",
            "entry_date": f"2026-05-{idx + 1:02d}",
            "symbol": "600519",
            "status": "not_executable" if idx < 4 else "closed",
            "strategies": ["limit_up_ladder"],
        }
        for idx in range(6)
    ]
    _write_jsonl(tmp_path / "data/paper_trades.jsonl", rows)

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        thresholds=Thresholds(
            volume=VolumeThresholds(enabled=False),
            mean_reversion=MeanReversionThresholds(enabled=False),
            composite=CompositeThresholds(
                quality_weight=0.0,
                value_weight=0.0,
                volume_weight=0.0,
                triple_rise_weight=0.3,
            ),
        ),
    )

    finding = next(
        item for item in findings if item.gate == "strategy_executability_feedback"
    )
    assert finding.ok is False
    assert "limit_up_ladder=67%" in finding.detail


def test_check_before_live_excludes_pending_entry_from_executability_rate(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    rows = [
        {
            "signal_date": f"2026-05-{idx + 1:02d}",
            "entry_date": f"2026-05-{idx + 1:02d}",
            "symbol": "600519",
            "status": "not_executable" if idx < 4 else "closed",
            "strategies": ["limit_up_ladder"],
        }
        for idx in range(6)
    ]
    rows.extend(
        {
            "signal_date": f"2026-05-{idx + 7:02d}",
            "symbol": "000001",
            "status": "pending_entry",
            "strategies": ["limit_up_ladder"],
        }
        for idx in range(20)
    )
    _write_jsonl(tmp_path / "data/paper_trades.jsonl", rows)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "strategy_executability_feedback"
    )
    assert finding.ok is False
    assert "limit_up_ladder=67% (4/6)" in finding.detail


def test_check_before_live_blocks_when_daily_run_history_is_missing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    assert any(
        finding.gate == "successful_daily_runs" and not finding.ok
        for finding in findings
    )


def test_check_before_live_merges_history_with_legacy_pipeline_logs(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_jsonl(
        tmp_path / "data/daily_run_history.jsonl",
        [{"date": f"2026-06-{day:02d}", "success": True} for day in range(15, 19)]
        + [{"date": "2026-06-19", "success": False, "exit_code": 1}],
    )
    pipeline_dir = tmp_path / "logs" / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        pipeline_dir / "2026-06-12.json",
        {
            "started_at": "2026-06-12T18:00:00+08:00",
            "finished_at": "2026-06-12T18:01:00+08:00",
            "overall_success": True,
            "steps": [{"name": "策略运行", "success": True}],
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 20))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is True
    assert (
        finding.detail
        == "5/5 successful daily run days (daily_run_history+pipeline_logs)"
    )


def test_check_before_live_counts_legacy_pipeline_logs_when_history_is_missing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()
    pipeline_dir = tmp_path / "logs" / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    for day in range(1, 6):
        _write_json(
            pipeline_dir / f"2026-06-{day:02d}.json",
            {
                "started_at": f"2026-06-{day:02d}T18:00:00+08:00",
                "finished_at": f"2026-06-{day:02d}T18:01:00+08:00",
                "overall_success": True,
                "steps": [
                    {"name": "数据更新", "success": True},
                    {"name": "策略运行", "success": True},
                ],
            },
        )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is True
    assert finding.detail == "5/5 successful daily run days (pipeline_logs)"


def test_check_before_live_counts_legacy_daily_logs_when_history_is_missing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()
    daily_dir = tmp_path / "logs" / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    for day in range(1, 6):
        (daily_dir / f"run-2026-06-{day:02d}.log").write_text(
            "\n".join(
                [
                    f"=== aqsp run @ Mon Jun {day:02d} 18:00:00 CST 2026 ===",
                    "source=tdx_vipdoc symbols=600519 mode=close",
                    "=== outputs ===",
                    "ok",
                    "=== aqsp dashboard @ Mon Jun 01 18:05:00 CST 2026 ===",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is True
    assert finding.detail == "5/5 successful daily run days (daily_logs)"


def test_check_before_live_ignores_failed_legacy_daily_log_segments(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()
    daily_dir = tmp_path / "logs" / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    (daily_dir / "run-2026-06-01.log").write_text(
        "\n".join(
            [
                "=== aqsp run @ Mon Jun 01 09:00:00 CST 2026 ===",
                "aqsp run failed: 1",
                "=== aqsp run @ Mon Jun 01 18:00:00 CST 2026 ===",
                "=== outputs ===",
                "ok",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is False
    assert finding.detail == "1/5 successful daily run days (daily_logs)"


def test_check_before_live_counts_ledger_run_events_when_history_is_missing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-06-0{day}",
                "signal_day_group": f"2026-06-0{day}",
                "symbol": "__RUN__",
                "status": "blocked_by_circuit_breaker",
                "event_type": "blocked_by_circuit_breaker",
                "reason": "cooldown",
            }
            for day in range(1, 6)
        ],
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is True
    assert finding.detail == "5/5 successful daily run days (ledger_run_events)"


def test_check_before_live_dedupes_ledger_run_events_against_daily_logs(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "data/daily_run_history.jsonl").unlink()
    _write_jsonl(
        tmp_path / "data/predictions.jsonl",
        [
            {
                "signal_date": f"2026-06-0{day}",
                "signal_day_group": f"2026-06-0{day}",
                "symbol": "__RUN__",
                "status": "blocked_by_circuit_breaker",
                "event_type": "blocked_by_circuit_breaker",
                "reason": "cooldown",
            }
            for day in range(1, 4)
        ],
    )
    daily_dir = tmp_path / "logs" / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    for day in range(1, 4):
        (daily_dir / f"run-2026-06-0{day}.log").write_text(
            "\n".join(
                [
                    f"=== aqsp run @ Mon Jun 0{day} 18:00:00 CST 2026 ===",
                    "=== outputs ===",
                    "ok",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "successful_daily_runs")
    assert finding.ok is False
    assert (
        finding.detail == "3/5 successful daily run days (daily_logs+ledger_run_events)"
    )


def test_check_before_live_blocks_when_dashboard_output_is_missing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "dist/dashboard/index.html").unlink()

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    assert any(
        finding.gate == "dashboard_html" and not finding.ok for finding in findings
    )


def test_check_before_live_blocks_every_10_minute_notify_cron(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron = tmp_path / "cron.txt"
    cron.write_text(
        "*/10 9-14 * * 1-5 /bin/bash /opt/aqsp/scripts/bt_task.sh daily --notify\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_path=cron,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "high-frequency notify risk" in finding.detail


def test_check_before_live_blocks_every_10_minute_daily_even_without_notify_flag(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron = tmp_path / "cron.txt"
    cron.write_text(
        "*/10 9-14 * * 1-5 /bin/bash /opt/aqsp/scripts/bt_task.sh daily\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_path=cron,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "bt_task.sh daily" in finding.detail


def test_check_before_live_allows_intraday_without_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron = tmp_path / "cron.txt"
    cron.write_text(
        "*/10 9-14 * * 1-5 /bin/bash /opt/aqsp/scripts/bt_task.sh intraday\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_path=cron,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is True


def test_scheduler_rejects_all_day_bt_runtime_tasks() -> None:
    assert _schedule_matches_bt_action(schedule="*/10 9-11 * * 1-5", action="intraday")
    assert _schedule_matches_bt_action(schedule="*/15 * * * 1-5", action="monitor")
    assert _schedule_matches_bt_action(schedule="0 18 * * 1-5", action="daily")
    assert _schedule_matches_bt_action(schedule="5 12 * * 1-5", action="midday")
    assert _schedule_matches_bt_action(schedule="40 19 * * 1-5", action="coldstart")

    assert not _schedule_matches_bt_action(schedule="*/15 * * * *", action="monitor")
    assert not _schedule_matches_bt_action(schedule="0 18 * * *", action="daily")
    assert not _schedule_matches_bt_action(schedule="5 12 * * *", action="midday")
    assert not _schedule_matches_bt_action(schedule="40 19 * * *", action="coldstart")


def test_check_before_live_blocks_system_cron_installer_without_noop_guard(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "scripts/install_server_cron.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/usr/bin/env bash\n"
        "echo '*/15 * * * 1-5 /bin/bash /opt/aqsp/scripts/bt_task.sh monitor' | crontab -\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "system_cron_install_guard"
    )
    assert finding.ok is False
    assert "double-run" in finding.detail


def test_check_before_live_blocks_unstable_gate_notify_state_path(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_GATE_NOTIFY_STATE_PATH=/tmp/gate_notify_state.json\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "gate_notify_state_path")
    assert finding.ok is False
    assert "unstable external path" in finding.detail


def test_check_before_live_blocks_unstable_monitor_notify_state_path(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_MONITOR_NOTIFY_STATE_PATH=/tmp/monitor_notify_state.json\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "monitor_notify_state_path"
    )
    assert finding.ok is False
    assert "AQSP_MONITOR_NOTIFY_STATE_PATH" in finding.detail


def test_check_before_live_blocks_unstable_regular_notify_state_path(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY_STATE_PATH=/tmp/notify_state.json\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_state_path")
    assert finding.ok is False
    assert "AQSP_NOTIFY_STATE_PATH" in finding.detail


def test_check_before_live_blocks_when_no_notify_channel_configured(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_channels")
    assert finding.ok is False
    assert "no real notification channel configured" in finding.detail


def test_check_before_live_blocks_incomplete_telegram_notify_config(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "TELEGRAM_BOT_TOKEN=test-token\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_channels")
    assert finding.ok is False
    assert "telegram notify config incomplete" in finding.detail


def test_check_before_live_accepts_configured_notify_channel(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_NOTIFY=true\n"
        "SERVERCHAN_SENDKEY=sctp_test_key\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_channels")
    assert finding.ok is True
    assert "SERVERCHAN_SENDKEY" in finding.detail


def test_check_before_live_blocks_disabled_notify_even_with_channel_config(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_NOTIFY=false\n"
        "SERVERCHAN_SENDKEY=sctp_test_key\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_channels")
    assert finding.ok is False
    assert "AQSP_NOTIFY=false" in finding.detail


def test_check_before_live_accepts_summary_mode_with_only_full_notify_channel(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SOURCE=sqlite_db\n"
        "AQSP_ALLOW_ONLINE_FALLBACK=false\n"
        "AQSP_SQLITE_DB_PATH=data/astocks_raw.db\n"
        "AQSP_NOTIFY=true\n"
        "AQSP_NOTIFY_MODE=summary\n"
        "FEISHU_WEBHOOK_URL=https://open.feishu.cn/webhook/test\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "notify_channels")
    assert finding.ok is True
    assert "FEISHU_WEBHOOK_URL" in finding.detail


def test_check_before_live_blocks_non_http_webhook_url(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY=true\nGENERIC_WEBHOOK_URL=ftp://example.com/hook\n",
        encoding="utf-8",
    )

    finding = _check_notify_channels(tmp_path)

    assert finding.ok is False
    assert "GENERIC_WEBHOOK_URL" in finding.detail
    assert "ftp://" not in finding.detail


def test_check_before_live_blocks_invalid_notify_mode(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY=true\nAQSP_NOTIFY_MODE=serverchan\nSERVERCHAN_SENDKEY=test\n",
        encoding="utf-8",
    )

    finding = _check_notify_channels(tmp_path)

    assert finding.ok is False
    assert "summary/full/fanout" in finding.detail


def test_check_before_live_blocks_dingtalk_secret_without_webhook(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY=true\nDINGTALK_SECRET=test-secret\n",
        encoding="utf-8",
    )

    finding = _check_notify_channels(tmp_path)

    assert finding.ok is False
    assert "DINGTALK_SECRET" in finding.detail


def test_check_before_live_accepts_dingtalk_webhook_without_secret(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY=true\nDINGTALK_WEBHOOK_URL=https://example.com/hook\n",
        encoding="utf-8",
    )

    finding = _check_notify_channels(tmp_path)

    assert finding.ok is True


def test_check_before_live_accepts_http_webhook_and_dingtalk_pair(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_NOTIFY=true\n"
        "DINGTALK_WEBHOOK_URL=http://example.com/hook\n"
        "DINGTALK_SECRET=test-secret\n",
        encoding="utf-8",
    )

    finding = _check_notify_channels(tmp_path)

    assert finding.ok is True
    assert "DINGTALK_WEBHOOK_URL" in finding.detail
    assert "test-secret" not in finding.detail


def test_check_before_live_blocks_direct_cli_subcommand_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text(
        "def _notify_via_config(markdown, *, mode):\n"
        "    return []\n"
        "def run_child(args):\n"
        "    return _notify_via_config('x', mode='summary')\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "cli_subcommand_notify_dedupe"
    )
    assert finding.ok is False
    assert "bypass notification state" in finding.detail


def test_check_before_live_blocks_news_catalysts_failed_notify_without_guard(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text(
        "def run_news_catalysts(args):\n"
        "    report = build_catalyst_report()\n"
        "    if args.notify:\n"
        "        _dispatch_notification_once('x')\n"
        '    if report.source_status == "failed":\n'
        "        return 1\n"
        "    return 0\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "news_catalysts_failed_notify_guard"
    )
    assert finding.ok is False
    assert "source_status=failed" in finding.detail


def test_check_before_live_blocks_run_scheduled_ignoring_env_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n"
        "    notification_artifacts = finalize_scheduled_notification(\n"
        "        markdown='x', args_notify=args.notify,\n"
        "    )\n"
        "    return 0\n"
        "def run_monitor(args):\n"
        "    if not args.notify_critical_only:\n"
        "        warning_targets = []\n"
        "        notify_targets.extend(warning_targets)\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "run_scheduled_env_notify_guard"
    )
    assert finding.ok is False
    assert "daily/scheduled tasks" in finding.detail


def test_check_before_live_blocks_monitor_warning_notify_suppression(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text(
        "def _run_scheduled_legacy(args):\n"
        "    runtime_config = load_runtime_config()\n"
        "    notify_requested = bool(args.notify or runtime_config.notify)\n"
        "    finalize_scheduled_notification(args_notify=notify_requested)\n"
        "def run_monitor(args):\n"
        "    notify_targets = [r for r in triggered if r.severity == 'critical']\n"
        "    if not args.notify_critical_only:\n"
        "        print('monitor notify: warning-only alerts suppressed')\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "monitor_warning_notify_guard"
    )
    assert finding.ok is False
    assert "AQSP_MONITOR_NOTIFY_WARNINGS" in finding.detail


def test_check_before_live_blocks_monitor_wrapper_without_critical_only_default(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "scripts/server_monitor.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        'MONITOR_ARGS=( -m aqsp monitor --config "${MONITOR_CONFIG}" --notify )\n',
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item
        for item in findings
        if item.gate == "monitor_wrapper_critical_only_default"
    )
    assert finding.ok is False
    assert "critical-only" in finding.detail


def test_check_before_live_blocks_pipeline_gate_block_summary_skip(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "scripts/daily_pipeline.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def _send_pipeline_digest(config, result, logger):\n"
        "    if not _pipeline_strategy_gate_ok(result):\n"
        "        return\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "pipeline_gate_block_summary_notify"
    )
    assert finding.ok is False
    assert "blocked digest" in finding.detail


def test_check_before_live_blocks_cli_concrete_data_source_constructor(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text(
        "from aqsp.data.eastmoney_source import EastmoneySource\n"
        "def run(args):\n"
        "    return EastmoneySource()\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "cli_data_source_boundary")
    assert finding.ok is False
    assert "EastmoneySource(" in finding.detail


def test_check_before_live_blocks_data_source_empty_frame_skip(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    source_path = tmp_path / "src/aqsp/data/eastmoney_source.py"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_text(
        "def fetch_daily(self, symbols, start, end):\n"
        "    out = {}\n"
        "    for symbol in symbols:\n"
        "        df = self._fetch(symbol)\n"
        "        if df is not None and not df.empty:\n"
        "            out[symbol] = df\n"
        "    require_non_empty_fetch_result(self.name, '日线', symbols, out)\n"
        "    return out\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "data_source_fail_closed_contract"
    )
    assert finding.ok is False
    assert "eastmoney_source.py: skips empty frame" in finding.detail


def test_check_before_live_blocks_daily_pipeline_concrete_data_source_constructor(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    pipeline_path = tmp_path / "scripts/daily_pipeline.py"
    pipeline_path.parent.mkdir(parents=True)
    pipeline_path.write_text(
        "from aqsp.data.tdx_vipdoc_source import TdxVipdocSource\n"
        "def build():\n"
        "    return TdxVipdocSource()\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "cli_data_source_boundary")
    assert finding.ok is False
    assert "scripts/daily_pipeline.py:TdxVipdocSource(" in finding.detail


def test_check_before_live_blocks_walkforward_source_branches_in_cli(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    service_path = tmp_path / "src/aqsp/services/walkforward_data.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    service_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def run_walkforward(args):\n"
        '    if args.source == "baostock":\n'
        "        return 0\n",
        encoding="utf-8",
    )
    service_path.write_text(
        "def fetch_walkforward_frames():\n    return None\n", encoding="utf-8"
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "walkforward_service_boundary"
    )
    assert finding.ok is False
    assert 'args.source == "baostock"' in finding.detail


def test_check_before_live_blocks_news_binding_concrete_akshare_source(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/news/catalysts.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "from aqsp.data.news_source import AkshareNewsSource\n", encoding="utf-8"
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "business_layer_source_abstractions"
    )
    assert finding.ok is False
    assert "AkshareNewsSource" in finding.detail


def test_check_before_live_blocks_global_quantile_return_leakage(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/strategies/factor_backtest.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "pd.qcut(x, 5)\ny.groupby(quantile_labels).mean()\n", encoding="utf-8"
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "backtest_no_global_quantile_leakage"
    )
    assert finding.ok is False
    assert "factor_backtest.py" in finding.detail


def test_check_before_live_blocks_factor_backtest_without_multiindex_guard(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/strategies/factor_backtest.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def backtest_factor(factor_values, returns):\n    return returns.mean()\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "backtest_no_global_quantile_leakage"
    )
    assert finding.ok is False
    assert "factor_backtest.py" in finding.detail


def test_check_before_live_blocks_briefing_direct_notify_without_dedupe(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/briefing/notifier.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("def send():\n    notify_markdown('x')\n", encoding="utf-8")

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "notification_runtime_boundaries"
    )
    assert finding.ok is False
    assert "briefing/notifier.py" in finding.detail


def test_check_before_live_blocks_unstable_notification_fingerprint(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/notification_runtime.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import hashlib\n"
        "def notification_fingerprint(*, kind, markdown):\n"
        "    digest = hashlib.sha256(markdown.strip().encode()).hexdigest()\n"
        "    return f'{kind}:{digest}'\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "notification_runtime_boundaries"
    )
    assert finding.ok is False
    assert "unstable fingerprint" in finding.detail


def test_check_before_live_blocks_monitor_direct_notify_routing(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/monitor/notifier.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def send_alerts(results):\n    notify_markdown('x')\n", encoding="utf-8"
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "notification_runtime_boundaries"
    )
    assert finding.ok is False
    assert "monitor/notifier.py" in finding.detail


def test_check_before_live_blocks_implicit_summary_fallback(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/notifier.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def notify_markdown_via_config(markdown, *, mode):\n"
        '    if normalized_mode == "summary":\n'
        "        results.extend(_notify_with_senders(markdown, _full_senders()))\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "notification_runtime_boundaries"
    )
    assert finding.ok is False
    assert "implicit summary fallback" in finding.detail


def test_check_before_live_blocks_auto_evolution_threshold_write(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    path = tmp_path / "src/aqsp/strategies/auto_evolution.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "def _apply_evolution(self, result):\n"
        "    content = self.thresholds_path.read_text(encoding='utf-8')\n"
        "    self.thresholds_path.write_text(content, encoding='utf-8')\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "auto_evolution_proposal_only"
    )
    assert finding.ok is False
    assert "proposals only" in finding.detail


def test_check_before_live_blocks_missing_strategy_weight_snapshot_audit(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    ledger_path = tmp_path / "src/aqsp/ledger/base.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text("def run_scheduled(args):\n    score = 1\n", encoding="utf-8")
    ledger_path.write_text(
        "def append_predictions(path, picks):\n    return None\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "strategy_weight_snapshot_audit"
    )
    assert finding.ok is False
    assert "runtime ranking is not reproducible" in finding.detail


def test_check_before_live_blocks_missing_scheduled_service_boundary(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    service_path = tmp_path / "src/aqsp/services/scheduled.py"
    cli_path.parent.mkdir(parents=True)
    service_path.parent.mkdir(parents=True)
    cli_path.write_text("def run_scheduled(args):\n    return 0\n", encoding="utf-8")
    service_path.write_text("def run_other(args):\n    return 0\n", encoding="utf-8")

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "scheduled_service_boundary"
    )
    assert finding.ok is False
    assert "services.scheduled" in finding.detail


def test_check_before_live_blocks_bt_wrapper_high_frequency_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    (cron_dir / "aqsp-intraday").write_text(
        "#!/bin/bash\n"
        "cd /opt/aqsp\n"
        "/bin/bash /opt/aqsp/scripts/bt_task.sh intraday --notify\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "intraday" in finding.detail


def test_check_before_live_blocks_bt_wrapper_that_bypasses_bt_task(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    (cron_dir / "aqsp-daily-direct").write_text(
        "#!/bin/bash\ncd /opt/aqsp\n/bin/bash /opt/aqsp/scripts/daily_pipeline.sh\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "bypasses bt_task.sh" in finding.detail


def test_check_before_live_allows_bt_wrapper_through_unified_entry(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    (cron_dir / "aqsp-daily").write_text(
        "#!/bin/bash\ncd /opt/aqsp\n/bin/bash /opt/aqsp/scripts/bt_task.sh daily\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is True


def test_check_before_live_blocks_wrapper_enabling_daily_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    (cron_dir / "aqsp-daily-notify").write_text(
        "#!/bin/bash\n"
        "export AQSP_NOTIFY=true\n"
        "cd /opt/aqsp\n"
        "/bin/bash /opt/aqsp/scripts/bt_task.sh daily\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "AQSP_NOTIFY" in finding.detail


def test_check_before_live_blocks_wrapper_enabling_gate_notify(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    (cron_dir / "aqsp-daily-gate-notify").write_text(
        "#!/bin/bash\n"
        "export AQSP_NOTIFY=true\n"
        "export AQSP_GATE_NOTIFY=true\n"
        "export AQSP_RUN_TASK_ID=daily\n"
        "cd /opt/aqsp\n"
        "/bin/bash /opt/aqsp/scripts/bt_task.sh daily\n",
        encoding="utf-8",
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "AQSP_GATE_NOTIFY" in finding.detail


def test_check_before_live_blocks_bt_wrapper_with_unexpected_live_cron_cadence(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    wrapper = cron_dir / "aqsp-news"
    wrapper.write_text(
        "#!/bin/bash\n"
        "AQSP_NEWS_ENABLE_LLM_REVIEW=true /bin/bash /opt/aqsp/scripts/bt_task.sh news\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "scripts.check_before_live._load_live_crontab_text",
        lambda: (
            "*/5 * * * * flock -xn /www/server/cron/aqsp-news.lock -c /www/server/cron/aqsp-news\n"
        ),
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "unexpected wrapper cadence for news" in finding.detail


def test_check_before_live_blocks_legacy_all_day_news_polling(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    wrapper = cron_dir / "aqsp-news"
    wrapper.write_text(
        "#!/bin/bash\n"
        "AQSP_NEWS_ENABLE_LLM_REVIEW=true /bin/bash /opt/aqsp/scripts/bt_task.sh news\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "scripts.check_before_live._load_live_crontab_text",
        lambda: (
            "*/5 * * * * flock -xn /www/server/cron/aqsp-news.lock -c /www/server/cron/aqsp-news\n"
        ),
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is False
    assert "legacy all-day */5 cadence for news" in finding.detail


def test_check_before_live_allows_news_wrapper_with_time_gate_even_if_cron_polls(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cron_dir = tmp_path / "bt-cron"
    cron_dir.mkdir()
    wrapper = cron_dir / "aqsp-news"
    wrapper.write_text(
        "#!/bin/bash\n"
        "if ! btpython /www/server/panel/script/time_check.py time_type=sweek special_time=08:35 time_list=1,2,3,4,5; then\n"
        "  exit 1\n"
        "fi\n"
        "AQSP_NEWS_ENABLE_LLM_REVIEW=true /bin/bash /opt/aqsp/scripts/bt_task.sh news\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "scripts.check_before_live._load_live_crontab_text",
        lambda: (
            "*/5 * * * * flock -xn /www/server/cron/aqsp-news.lock -c /www/server/cron/aqsp-news\n"
        ),
    )

    findings = check_before_live(
        root=tmp_path,
        today=date(2026, 6, 14),
        cron_dir=cron_dir,
    )

    finding = next(item for item in findings if item.gate == "scheduler_notify_cadence")
    assert finding.ok is True


def test_check_before_live_blocks_unguarded_special_strategy_ledger_writes(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    ledger_path = tmp_path / "src/aqsp/ledger/special_signals.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        "def run_morning_breakout(args):\n"
        "    append_special_strategy_signals('x', [])\n"
        "def run_closing_premium(args):\n"
        "    append_special_strategy_signals('x', [])\n",
        encoding="utf-8",
    )
    ledger_path.write_text(
        "def append_special_strategy_signals(path, signals):\n"
        "    write_ledger(path, [])\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "special_strategy_ledger_guards"
    )
    assert finding.ok is False
    assert "intraday merge" in finding.detail


def test_check_before_live_blocks_default_sh300_short_line_entrypoints(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    cli_path = tmp_path / "src/aqsp/cli.py"
    cli_path.parent.mkdir(parents=True, exist_ok=True)
    cli_path.write_text(
        'multi_factor_cmd.add_argument("--pool", default="sh300")\n'
        'morning_cmd.add_argument("--pool", default="sh300")\n'
        'closing_cmd.add_argument("--pool", default="sh300")\n',
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(
        item for item in findings if item.gate == "short_line_subcommand_universe"
    )
    assert finding.ok is False
    assert "default small-pool entrypoints detected" in finding.detail


def test_check_before_live_requires_pbo_diagnostics_when_gate_failed(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.75,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 12,
        },
    )
    (tmp_path / "reports" / "walkforward-grid-latest.md").write_text(
        "### PBO 失败定位\nCSCV 失败组合占比\n",
        encoding="utf-8",
    )
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "**标的数量**: 3200\n### PBO 失败定位\nCSCV 失败组合占比\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "pbo_diagnostics")
    assert finding.ok is False
    assert "训练选中变体" in finding.detail


def test_check_before_live_accepts_pbo_diagnostics_when_gate_failed(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.75,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 12,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "pbo_diagnostics")
    assert finding.ok is True


def test_check_before_live_blocks_git_divergence_from_origin(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".git").mkdir()

    def fake_run(cmd: list[str], **kwargs):
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return type("Result", (), {"returncode": 0, "stdout": "main\n"})()
        if cmd[:4] == ["git", "rev-list", "--left-right", "--count"]:
            return type("Result", (), {"returncode": 0, "stdout": "4\t1\n"})()
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr("scripts.check_before_live.subprocess.run", fake_run)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "git_sync_health")
    assert finding.ok is False
    assert finding.detail == "branch=main behind=4 ahead=1; fast-forward sync blocked"


def test_check_before_live_allows_git_ahead_only_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".git").mkdir()

    def fake_run(cmd: list[str], **kwargs):
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return type("Result", (), {"returncode": 0, "stdout": "main\n"})()
        if cmd[:4] == ["git", "rev-list", "--left-right", "--count"]:
            return type("Result", (), {"returncode": 0, "stdout": "0\t2\n"})()
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr("scripts.check_before_live.subprocess.run", fake_run)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "git_sync_health")
    assert finding.ok is True
    assert finding.detail == "branch=main behind=0 ahead=2"


def test_check_before_live_accepts_sidecar_grid_diagnostics_when_gate_failed(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data/walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 1.2,
            "pbo": 0.75,
            "pbo_valid": True,
            "dsr_pass": True,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 12,
            "grid_diagnostics": {
                "n_combos": 252,
                "n_lambda_le_0": 196,
                "best_variant": "WF-S06",
                "worst_periods": [{"period": "2020-05-19 to 2020-07-01"}],
                "selection_inversions": [{"selected_variant": "WF-S05"}],
            },
        },
    )
    (tmp_path / "reports" / "walkforward-grid-latest.md").unlink()

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "pbo_diagnostics")
    assert finding.ok is True
    assert finding.detail == "ok(sidecar)"


def test_check_before_live_accepts_production_pbo_diagnostics_report(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-latest.md").unlink()
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").write_text(
        "### PBO 失败定位\n"
        "CSCV 失败组合占比\n"
        "最差对齐周期\n"
        "训练选中变体\n"
        "测试最优变体\n",
        encoding="utf-8",
    )
    gate_path = tmp_path / "data/walkforward_gate.json"
    payload = json.loads(gate_path.read_text(encoding="utf-8"))
    payload.update({"pbo_pass": False, "both_pass": False, "pbo": 0.75})
    _write_json(gate_path, payload)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "pbo_diagnostics")
    assert finding.ok is True


def test_check_before_live_accepts_separate_production_diagnostic_report(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / "reports" / "walkforward-grid-latest.md").unlink()
    (tmp_path / "reports" / "walkforward-grid-raw-production-latest.md").unlink()
    (
        tmp_path / "reports" / "walkforward-grid-raw-production-diagnostic-latest.md"
    ).write_text(
        "### PBO 失败定位\n"
        "CSCV 失败组合占比\n"
        "最差对齐周期\n"
        "训练选中变体\n"
        "测试最优变体\n",
        encoding="utf-8",
    )
    gate_path = tmp_path / "data/walkforward_gate.json"
    payload = json.loads(gate_path.read_text(encoding="utf-8"))
    payload.update({"pbo_pass": False, "both_pass": False, "pbo": 0.75})
    _write_json(gate_path, payload)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "pbo_diagnostics")
    assert finding.ok is True


def test_check_before_live_appends_production_status_to_walkforward_block_detail(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    gate_path = tmp_path / "data" / "walkforward_gate.json"
    payload = json.loads(gate_path.read_text(encoding="utf-8"))
    payload.update(
        {
            "run_date": "2026-06-01",
            "deflated_sharpe": 0.0,
            "pbo": 0.0,
            "pbo_valid": False,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 4,
        }
    )
    _write_json(gate_path, payload)
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "timeout",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "child_exit_code": 124,
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_gate")
    assert finding.ok is False
    assert "production_status: status=timeout" in finding.detail
    assert "child_exit_code=124" in finding.detail


def test_check_before_live_reports_running_production_walkforward_as_pending(
    tmp_path: Path, monkeypatch
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data" / "walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 0.0,
            "pbo": 0.0,
            "pbo_valid": False,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 4,
            "effective_symbols": 3200,
        },
    )
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "running",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "pid": 12345,
        },
    )
    monkeypatch.setattr("scripts.check_before_live.os.kill", lambda *_args: None)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_gate")
    assert finding.ok is False
    assert "production walkforward running" in finding.detail


def test_check_before_live_treats_stale_running_production_status_as_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data" / "walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 0.0,
            "pbo": 0.0,
            "pbo_valid": False,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 4,
            "effective_symbols": 3200,
        },
    )
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "running",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "pid": 999999,
        },
    )
    monkeypatch.setattr(
        "scripts.check_before_live.os.kill",
        lambda *_args: (_ for _ in ()).throw(OSError("missing pid")),
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_gate")
    assert finding.ok is False
    assert "status=timeout" in finding.detail
    assert "stale_running_status" in finding.detail


def test_check_before_live_ignores_ephemeral_test_production_status_path(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    _write_json(
        tmp_path / "data" / "walkforward_gate.json",
        {
            "run_date": "2026-06-10",
            "deflated_sharpe": 0.0,
            "pbo": 0.0,
            "pbo_valid": False,
            "dsr_pass": False,
            "pbo_pass": False,
            "both_pass": False,
            "n_periods": 4,
            "effective_symbols": 3200,
        },
    )
    _write_json(
        tmp_path / "data" / "walkforward_production_status.json",
        {
            "status": "timeout",
            "updated_at": "2026-06-14T18:10:00+08:00",
            "child_exit_code": 124,
            "db_path": "/private/var/folders/xx/pytest-of-ivon/pytest-999/test_gate/raw.db",
        },
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_gate")
    assert finding.ok is False
    assert "production_status ignored: ephemeral test artifact" in finding.detail


def test_check_before_live_blocks_qfq_walkforward_price_mode(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SQLITE_DB_PATH=/opt/market-data/astocks_qfq.db\n",
        encoding="utf-8",
    )

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_price_mode")
    assert finding.ok is False
    assert "qfq historical database" in finding.detail


def test_check_before_live_blocks_unknown_walkforward_price_mode(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SQLITE_DB_PATH=/opt/market-data/astocks.db\n",
        encoding="utf-8",
    )
    gate_path = tmp_path / "data" / "walkforward_gate.json"
    payload = json.loads(gate_path.read_text(encoding="utf-8"))
    payload.pop("price_mode", None)
    payload.pop("sqlite_db_path", None)
    _write_json(gate_path, payload)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_price_mode")
    assert finding.ok is False
    assert "price_mode is unknown" in finding.detail


def test_check_before_live_allows_raw_gate_metadata_over_qfq_env(
    tmp_path: Path,
) -> None:
    _prepare_ready_runtime(tmp_path)
    (tmp_path / ".env").write_text(
        "AQSP_SQLITE_DB_PATH=/opt/market-data/astocks_qfq.db\n",
        encoding="utf-8",
    )
    gate_path = tmp_path / "data" / "walkforward_gate.json"
    payload = json.loads(gate_path.read_text(encoding="utf-8"))
    payload.update(
        {
            "source": "sqlite_db",
            "sqlite_db_path": "/opt/market-data/astocks_raw.db",
            "price_mode": "raw",
        }
    )
    _write_json(gate_path, payload)

    findings = check_before_live(root=tmp_path, today=date(2026, 6, 14))

    finding = next(item for item in findings if item.gate == "walkforward_price_mode")
    assert finding.ok is True


# ---------------------------------------------------------------------------
# issue #366：cron 包装器引用的 bt_task 子命令必须合法
# ---------------------------------------------------------------------------
def _write_fake_bt_task(root: Path, subcommands: str) -> None:
    """在 root 下放一个只含 usage 行的 bt_task.sh（合法清单的「单一真源」）。"""
    path = root / "scripts" / "maintenance" / "bt_task.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"Usage: bt_task.sh <{subcommands}>\n", encoding="utf-8"
    )


def test_cron_wrapper_unknown_subcommand_is_flagged(tmp_path: Path) -> None:
    """包装器调一个**未登记**的不存在子命令 ⇒ 必须报出来（这正是 #366 的形状）。"""
    _write_fake_bt_task(tmp_path, "daily|intraday|data-refresh")
    text = (
        "PATH=/bin\n"
        "/bin/bash /opt/aqsp-releases/aqsp-scheduler-current/scripts/"
        "release_task_entrypoint.sh made-up-task || status=$?\n"
    )

    blocker = _cron_wrapper_unknown_subcommand(root=tmp_path, text=text)

    assert blocker is not None
    assert "made-up-task" in blocker
    assert "data-refresh" in blocker  # 报错里给出合法清单，便于直接照抄修


def test_cron_wrapper_allowlisted_subcommand_is_not_flagged(tmp_path: Path) -> None:
    """已登记进白名单的存量条目**不得**报 —— 否则等于给 prod 加一盏立刻变红的灯。

    这是本守卫「可安全上线」的关键：白名单让 #366 的存量保持绿，只拦**新增**的非法子命令。
    """
    _write_fake_bt_task(tmp_path, "daily|intraday|data-refresh")
    assert KNOWN_UNKNOWN_CRON_SUBCOMMANDS, "白名单不应为空（否则本条测试失去意义）"

    for sub in KNOWN_UNKNOWN_CRON_SUBCOMMANDS:
        text = f"release_task_entrypoint.sh {sub}"
        assert _cron_wrapper_unknown_subcommand(root=tmp_path, text=text) is None, sub


def test_cron_wrapper_known_subcommands_pass(tmp_path: Path) -> None:
    """合法子命令（两种调用形式）都不得报。"""
    _write_fake_bt_task(tmp_path, "daily|intraday|data-refresh")

    for text in (
        "release_task_entrypoint.sh data-refresh",
        "/bin/bash /opt/aqsp/scripts/bt_task.sh intraday || status=$?",
        "# bt_task.sh owns the market-hours gate",  # 注释行不得误报
        "echo 'no invocation here'",
    ):
        assert _cron_wrapper_unknown_subcommand(root=tmp_path, text=text) is None, text


def test_cron_wrapper_missing_bt_task_source_does_not_block(tmp_path: Path) -> None:
    """拿不到 bt_task.sh（合法清单真源）时不判 —— 宁可不报，也不要假阳性。"""
    text = "release_task_entrypoint.sh definitely-not-a-real-subcommand"
    assert _cron_wrapper_unknown_subcommand(root=tmp_path, text=text) is None


def test_known_unknown_cron_subcommands_are_not_stale() -> None:
    """白名单自毁断言：条目对应的子命令若已合法（被加回 bt_task.sh），必须删掉该条目。

    与 #361 的 `test_known_dangling_allowlist_is_not_stale` 同一模式 ——
    否则白名单会只增不减，最终退化成「永久豁免」。
    """
    valid = _bt_task_valid_subcommands(PROJECT_ROOT)
    assert valid, "没能从 bt_task.sh 解析出合法子命令 —— usage 行格式变了？"
    stale = sorted(set(KNOWN_UNKNOWN_CRON_SUBCOMMANDS) & valid)
    assert not stale, (
        "以下子命令已是 bt_task.sh 的合法子命令 ⇒ 请从 KNOWN_UNKNOWN_CRON_SUBCOMMANDS 删除："
        f"{stale}"
    )


def test_known_unknown_cron_subcommands_cite_an_issue() -> None:
    """白名单每条都要注明归属 issue，否则无从追踪。"""
    bad = sorted(sub for sub, why in KNOWN_UNKNOWN_CRON_SUBCOMMANDS.items() if "#" not in why)
    assert not bad, f"以下白名单条目未注明归属 issue：{bad}"


def test_check_before_live_uses_configured_blocked_production_status(tmp_path: Path, monkeypatch) -> None:
    _prepare_ready_runtime(tmp_path)
    monkeypatch.delenv("AQSP_WALKFORWARD_PRODUCTION_STATUS", raising=False)
    with (tmp_path / ".env").open("a", encoding="utf-8") as env:
        env.write("AQSP_WALKFORWARD_PRODUCTION_STATUS=custom/status.json\n")
    _write_json(tmp_path / "custom/status.json", {
        "status": "blocked_evidence", "updated_at": "2026-06-11T01:00:00+08:00"
    })
    findings = check_before_live(root=tmp_path, today=date(2026, 6, 12))
    gate = next(item for item in findings if item.gate == "walkforward_gate")
    assert not gate.ok
    assert "blocked_evidence" in gate.detail


def test_check_before_live_blocks_corrupt_or_non_object_production_status(tmp_path: Path) -> None:
    _prepare_ready_runtime(tmp_path)
    status = tmp_path / "data/walkforward_production_status.json"
    def finding():
        return next(
            item for item in check_before_live(root=tmp_path, today=date(2026, 6, 12))
            if item.gate == "walkforward_gate"
        )
    assert finding().ok
    for content in ("{broken", "[]", "null"):
        status.write_text(content, encoding="utf-8")
        assert not finding().ok


def test_check_before_live_status_target_takes_precedence(tmp_path: Path, monkeypatch) -> None:
    _prepare_ready_runtime(tmp_path)
    configured = tmp_path / "configured.json"
    target = tmp_path / "target.json"
    _write_json(configured, {"status": "completed"})
    _write_json(target, {"status": "blocked_evidence", "updated_at": "2026-06-11T01:00:00+08:00"})
    monkeypatch.setenv("AQSP_WALKFORWARD_PRODUCTION_STATUS", str(configured))
    monkeypatch.setenv("AQSP_WALKFORWARD_STATUS_TARGET", str(target))
    findings = check_before_live(root=tmp_path, today=date(2026, 6, 12))
    gate = next(item for item in findings if item.gate == "walkforward_gate")
    assert not gate.ok
    assert "blocked_evidence" in gate.detail
