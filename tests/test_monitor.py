from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
import yaml

from aqsp.monitor.checker import MonitorChecker, MonitorResult, MonitorConfig
from aqsp.monitor.notifier import format_alert, send_alerts, _monitor_notify_state_path
from aqsp.notification_runtime import notification_state_path


@pytest.fixture
def sample_config(tmp_path: Path) -> Path:
    config = {
        "version": "1.0.0",
        "monitors": [
            {
                "name": "test_monitor",
                "description": "Test monitor",
                "enabled": True,
                "check": "data_freshness",
                "params": {"max_lag_days": 3},
                "severity": "warning",
            },
            {
                "name": "disabled_monitor",
                "description": "Disabled monitor",
                "enabled": False,
                "check": "data_freshness",
                "params": {},
                "severity": "info",
            },
        ],
    }
    config_path = tmp_path / "monitors.yaml"
    config_path.write_text(yaml.dump(config, allow_unicode=True), encoding="utf-8")
    return config_path


@pytest.fixture
def sample_results() -> list[MonitorResult]:
    return [
        MonitorResult(
            name="critical_alert",
            triggered=True,
            severity="critical",
            message="Critical issue",
            details={"key": "value"},
        ),
        MonitorResult(
            name="warning_alert",
            triggered=True,
            severity="warning",
            message="Warning issue",
        ),
        MonitorResult(
            name="normal_check",
            triggered=False,
            severity="info",
            message="Normal",
        ),
    ]


class TestMonitorChecker:
    def test_load_config(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        assert len(checker.config) == 2
        assert checker.config[0].name == "test_monitor"
        assert checker.config[0].enabled is True
        assert checker.config[1].name == "disabled_monitor"
        assert checker.config[1].enabled is False

    def test_load_config_missing_file(self) -> None:
        with pytest.raises(FileNotFoundError):
            MonitorChecker(config_path="nonexistent.yaml")

    def test_check_all_skips_disabled(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        with patch.object(checker, "_check_data_freshness") as mock_check:
            mock_check.return_value = MonitorResult(
                name="test_monitor",
                triggered=False,
                severity="info",
                message="ok",
            )
            results = checker.check_all()

            assert len(results) == 1
            assert results[0].name == "test_monitor"
            assert results[0].severity == "warning"

    def test_check_all_applies_configured_severity_to_source_health(
        self, tmp_path: Path
    ) -> None:
        config = {
            "monitors": [
                {
                    "name": "data_source_failure",
                    "description": "数据源连续失败",
                    "enabled": True,
                    "check": "source_health",
                    "params": {"max_consecutive_failures": 3},
                    "severity": "critical",
                }
            ]
        }
        config_path = tmp_path / "monitors.yaml"
        config_path.write_text(yaml.dump(config, allow_unicode=True), encoding="utf-8")
        (tmp_path / "data").mkdir()
        (tmp_path / "data/source_health.json").write_text(
            json.dumps({"consecutive_failures": 4}),
            encoding="utf-8",
        )
        with patch("aqsp.monitor.checker.Path", side_effect=lambda raw: Path(raw)):
            checker = MonitorChecker(config_path=str(config_path))

        with patch("pathlib.Path.exists", return_value=True):
            with patch(
                "pathlib.Path.read_text",
                return_value=json.dumps({"consecutive_failures": 4}),
            ):
                result = checker.check_all()[0]

        assert result.name == "data_source_failure"
        assert result.triggered is True
        assert result.severity == "critical"

    def test_check_data_freshness(self, sample_config: Path, tmp_path: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        cache = tmp_path / "cache.db"
        cache.write_text("")  # 让 cache_path.exists() 为真，使其走数据库查询分支

        with patch("sqlite3.connect") as mock_connect:
            mock_cursor = MagicMock()
            mock_cursor.fetchone.return_value = ("2026-05-20",)
            mock_conn = MagicMock()
            mock_conn.cursor.return_value = mock_cursor
            mock_connect.return_value.__enter__.return_value = mock_conn

            result = checker._check_data_freshness(
                {"max_lag_days": 3, "cache_path": str(cache)}
            )

            assert result.name == "stale_data"
            assert result.severity == "critical"
            mock_connect.assert_called_once_with(str(cache), timeout=30.0)

    def test_check_data_freshness_uses_trading_day_lag(
        self, sample_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        cache = tmp_path / "cache.db"
        cache.write_text("")  # 让 cache_path.exists() 为真，使其走数据库查询分支
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 6, 22)
        )

        with patch("sqlite3.connect") as mock_connect:
            mock_cursor = MagicMock()
            # 2026-06-19(五) 到 2026-06-22(一) 之间仅 1 个交易日，trading_day_lag=1
            mock_cursor.fetchone.return_value = ("2026-06-19",)
            mock_conn = MagicMock()
            mock_conn.cursor.return_value = mock_cursor
            mock_connect.return_value.__enter__.return_value = mock_conn

            result = checker._check_data_freshness(
                {"max_lag_days": 1, "cache_path": str(cache)}
            )

        assert result.triggered is False
        assert result.details["trading_lag_days"] == 1

    def test_check_data_freshness_skips_when_cache_missing_and_optional(
        self, sample_config: Path
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        result = checker._check_data_freshness(
            {
                "cache_path": "data/missing_cache.db",
                "max_lag_days": 3,
                "required": False,
            }
        )

        assert result.name == "stale_data"
        assert result.triggered is False
        assert result.severity == "warning"
        assert result.skipped is True
        assert "跳过本地缓存新鲜度检查" in result.message

    def test_check_data_freshness_fails_when_cache_missing_and_required(
        self, sample_config: Path
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        result = checker._check_data_freshness(
            {"cache_path": "data/missing_cache.db", "max_lag_days": 3, "required": True}
        )

        assert result.name == "stale_data"
        assert result.triggered is True
        assert result.severity == "critical"
        assert "数据缓存文件不存在" in result.message

    def test_check_circuit_breaker(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        with patch("aqsp.risk.circuit_breaker.CircuitBreaker") as mock_breaker:
            mock_instance = MagicMock()
            mock_instance.is_in_cooldown.return_value = True
            mock_instance._cooldown_until = date(2026, 7, 1)
            mock_breaker.return_value = mock_instance

            result = checker._check_circuit_breaker({})

            assert result.name == "circuit_breaker"
            assert result.triggered is False
            assert result.severity == "critical"
            assert result.message == "组合保护冷却期中"
            assert result.details["cooldown_until"] == "2026-07-01"
            assert mock_breaker.call_args.kwargs["config"].daily_loss_pct > 0

    def test_check_llm_available_skips_when_disabled(
        self, sample_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        monkeypatch.setenv("ENABLE_LLM_BRIEFING", "")
        monkeypatch.setenv("AQSP_DEBATE_ENABLE_LLM", "")

        result = checker._check_llm_available({})

        assert result.triggered is False
        assert "未启用" in result.message

    def test_check_llm_available_fails_loud_on_missing_sdk(
        self, sample_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """回归：2026-09-25 prod 事故——openai SDK 缺失，LLM 静默降级两个月。"""
        import sys

        checker = MonitorChecker(config_path=str(sample_config))
        monkeypatch.setenv("ENABLE_LLM_BRIEFING", "1")
        monkeypatch.setenv("AQSP_DEBATE_ENABLE_LLM", "true")
        monkeypatch.setenv("LLM_PROVIDER", "agnes")
        monkeypatch.setenv("AGNES_API_KEY", "sk-test")
        monkeypatch.setitem(sys.modules, "openai", None)  # import 时抛 ImportError

        result = checker._check_llm_available({})

        assert result.triggered is True
        assert result.severity == "critical"
        assert "openai" in result.message
        assert "fix_hint" in result.details

    def test_check_llm_available_fails_loud_on_missing_key(
        self, sample_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys

        checker = MonitorChecker(config_path=str(sample_config))
        monkeypatch.setenv("ENABLE_LLM_BRIEFING", "1")
        monkeypatch.setenv("AQSP_DEBATE_ENABLE_LLM", "true")
        monkeypatch.setenv("LLM_PROVIDER", "agnes")
        monkeypatch.delenv("AGNES_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setitem(sys.modules, "openai", MagicMock())

        result = checker._check_llm_available({})

        assert result.triggered is True
        assert result.severity == "critical"
        assert "AGNES_API_KEY" in result.message

    def test_check_llm_available_ok_when_configured(
        self, sample_config: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys

        checker = MonitorChecker(config_path=str(sample_config))
        monkeypatch.setenv("ENABLE_LLM_BRIEFING", "1")
        monkeypatch.setenv("AQSP_DEBATE_ENABLE_LLM", "true")
        monkeypatch.setenv("LLM_PROVIDER", "agnes")
        monkeypatch.setenv("AGNES_API_KEY", "sk-test")
        monkeypatch.setitem(sys.modules, "openai", MagicMock())

        result = checker._check_llm_available({})

        assert result.triggered is False
        assert result.details["provider"] == "agnes"

    def test_check_win_rate(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        with patch("aqsp.monitor.checker.read_ledger") as mock_read:
            mock_read.return_value = [
                {"status": "validated", "win": True},
                {"status": "validated", "win": False},
                {"status": "validated", "win": True},
                {"status": "pending", "win": None},
            ]

            result = checker._check_win_rate({"min_win_rate": 0.5, "min_samples": 3})

            assert result.name == "win_rate_drop"
            assert result.triggered is False
            assert result.details["win_rate"] == pytest.approx(2 / 3)

    def test_check_win_rate_below_threshold(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        with patch("aqsp.monitor.checker.read_ledger") as mock_read:
            mock_read.return_value = [
                {"status": "validated", "win": True},
                {"status": "validated", "win": False},
                {"status": "validated", "win": False},
            ]

            result = checker._check_win_rate({"min_win_rate": 0.5, "min_samples": 3})

            assert result.triggered is True
            assert result.severity == "warning"

    def test_check_source_health(self, sample_config: Path) -> None:
        checker = MonitorChecker(config_path=str(sample_config))

        health_data = {"consecutive_failures": 4, "last_failure": "2026-05-27"}

        with patch("pathlib.Path.exists", return_value=True):
            with patch("pathlib.Path.read_text", return_value=json.dumps(health_data)):
                result = checker._check_source_health({"max_consecutive_failures": 3})

            assert result.name == "data_source_failure"
            assert result.triggered is True
            assert result.severity == "warning"

    @pytest.mark.parametrize("status", ["blocked_resources", "blocked_evidence"])
    def test_monitor_walkforward_runtime_alerts_when_resources_blocked(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        gate_path.write_text(
            json.dumps(
                {
                    "run_date": "2026-07-20",
                    "deflated_sharpe": 0.8,
                    "pbo": 0.7,
                    "pbo_valid": True,
                    "dsr_pass": False,
                    "pbo_pass": False,
                    "both_pass": False,
                    "n_periods": 20,
                }
            ),
            encoding="utf-8",
        )
        status_path.write_text(
            json.dumps(
                {
                    "status": status,
                    "updated_at": "2026-07-24T17:00:00+08:00",
                    "detail": "server memory too low",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.triggered is True
        assert result.severity == "critical"
        assert result.message == f"walk-forward 未完成: {status}"
        assert result.details["production_detail"] == "server memory too low"

    def test_monitor_variant_refresh_runtime_is_healthy_when_completed_in_window(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        status_path = tmp_path / "variant_refresh_status.json"
        status_path.write_text(
            json.dumps(
                {
                    "schema_version": "variant-refresh-status-v1",
                    "generated_at": "2026-07-24T22:00:00+08:00",
                    "status": "completed",
                    "message": "ok",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_variant_refresh_runtime(
            {"status_path": str(status_path), "max_staleness_trading_days": 1}
        )

        assert result.triggered is False
        assert result.details["status"] == "completed"
        assert result.details["trading_lag_days"] == 0

    def test_monitor_variant_refresh_runtime_blocks_status_artifact_date_mismatch(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        status_path = tmp_path / "variant_refresh_status.json"
        artifact_path = tmp_path / "variant_results.json"
        status_path.write_text(
            json.dumps(
                {
                    "generated_at": "2026-07-24T22:00:00+08:00",
                    "status": "completed",
                    "end_date": "2026-07-24",
                }
            ),
            encoding="utf-8",
        )
        artifact_path.write_text(json.dumps({"end_date": "2026-07-23"}), encoding="utf-8")
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_variant_refresh_runtime(
            {
                "status_path": str(status_path),
                "artifact_path": str(artifact_path),
                "max_staleness_trading_days": 1,
            }
        )

        assert result.triggered is True
        assert "不一致" in result.message
        assert result.details["artifact_end_date"] == "2026-07-23"

    def test_monitor_variant_refresh_runtime_distinguishes_skipped_lock(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        status_path = tmp_path / "variant_refresh_status.json"
        status_path.write_text(
            json.dumps(
                {
                    "generated_at": "2026-07-24T22:00:00+08:00",
                    "status": "skipped_lock",
                    "message": "已有任务占锁",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_variant_refresh_runtime(
            {"status_path": str(status_path), "max_staleness_trading_days": 1}
        )

        assert result.triggered is True
        assert "skipped_lock" in result.message

    def test_monitor_variant_refresh_runtime_blocks_stale_completed_status(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        status_path = tmp_path / "variant_refresh_status.json"
        status_path.write_text(
            json.dumps(
                {
                    "generated_at": "2026-07-21T22:00:00+08:00",
                    "status": "completed",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_variant_refresh_runtime(
            {"status_path": str(status_path), "max_staleness_trading_days": 1}
        )

        assert result.triggered is True
        assert "过期" in result.message
        assert result.details["status"] == "completed"

    def test_monitor_variant_refresh_runtime_blocks_missing_timestamp(
        self, sample_config: Path, tmp_path: Path
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        status_path = tmp_path / "variant_refresh_status.json"
        status_path.write_text(json.dumps({"status": "completed"}), encoding="utf-8")

        result = checker._check_variant_refresh_runtime(
            {"status_path": str(status_path), "required": True}
        )

        assert result.triggered is True
        assert "缺少" in result.message

    def _write_gate_and_status(
        self, gate_path: Path, status_path: Path, *, gate: dict, status: dict
    ) -> None:
        gate_path.write_text(json.dumps(gate), encoding="utf-8")
        status_path.write_text(json.dumps(status), encoding="utf-8")

    def test_monitor_walkforward_runtime_alerts_when_dsr_pbo_gate_blocked(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DSR/PBO 双门未通过必须告警（健康报告 #R10）。

        修复前该分支恒 triggered=False，只把结论写进 message——gate 里明写
        both_pass=false 而监控全绿。生产 gate 曾长期处于 DSR=-1.28、PBO=100%
        无人知晓，即此静默所致。这里把「必须告警」钉死，防止回退。
        """
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        self._write_gate_and_status(
            gate_path,
            status_path,
            gate={
                "run_date": "2026-07-20",
                "deflated_sharpe": 0.8,
                "pbo": 0.7,
                "pbo_valid": True,
                "dsr_pass": False,
                "pbo_pass": False,
                "both_pass": False,
                "n_periods": 20,
            },
            status={"status": "completed"},
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.triggered is True
        assert result.severity == "critical"
        assert result.details["dsr_pbo_blocked"] is True
        assert "DSR/PBO 双门未通过" in result.message
        # 具体是哪个门没过必须进正文，避免告警只能靠翻 gate 文件才能看懂
        assert "dsr_pass" in result.message
        assert "both_pass" in result.message

    def test_monitor_walkforward_runtime_suppresses_dsr_pbo_alert_when_disabled(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """alert_on_dsr_pbo_blocked=false 时抑制告警，且必须在 details 里留痕。"""
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        self._write_gate_and_status(
            gate_path,
            status_path,
            gate={
                "run_date": "2026-07-20",
                "deflated_sharpe": 0.8,
                "pbo": 0.7,
                "pbo_valid": True,
                "dsr_pass": False,
                "pbo_pass": False,
                "both_pass": False,
                "n_periods": 20,
            },
            status={"status": "completed"},
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {
                "gate_path": str(gate_path),
                "status_path": str(status_path),
                "alert_on_dsr_pbo_blocked": False,
            }
        )

        assert result.triggered is False
        assert result.details["dsr_pbo_blocked"] is True
        assert result.details["alert_suppressed"] is True

    def test_monitor_walkforward_runtime_silent_when_both_gates_pass(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """双门通过时不告警——确保 #R10 修复没有把正常状态误报成故障。"""
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        self._write_gate_and_status(
            gate_path,
            status_path,
            gate={
                "run_date": "2026-07-20",
                "deflated_sharpe": 1.5,
                "pbo": 0.15,
                "pbo_valid": True,
                "dsr_pass": True,
                "pbo_pass": True,
                "both_pass": True,
                "n_periods": 20,
            },
            status={"status": "completed"},
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.triggered is False
        assert result.message == "walk-forward 已完成且双门通过"

    def test_monitor_walkforward_runtime_renders_unknown_version_when_missing(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """健康报告 #R8：gate sidecar 缺 thresholds_version 字段时，审计 details
        必须显示 "unknown" 而非空白，避免掩盖「gate 未记录版本」这一事实。"""
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        # 注意：gate 没有 thresholds_version 字段（生产 data/walkforward_gate.json 现状）
        self._write_gate_and_status(
            gate_path,
            status_path,
            gate={
                "run_date": "2026-07-20",
                "deflated_sharpe": 1.5,
                "pbo": 0.15,
                "pbo_valid": True,
                "dsr_pass": True,
                "pbo_pass": True,
                "both_pass": True,
                "n_periods": 20,
            },
            status={"status": "completed"},
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.details["thresholds_version"] == "unknown"

    def test_monitor_walkforward_runtime_alerts_when_gate_is_stale(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        gate_path.write_text(
            json.dumps(
                {
                    "run_date": "2026-06-01",
                    "deflated_sharpe": 1.2,
                    "pbo": 0.2,
                    "pbo_valid": True,
                    "dsr_pass": True,
                    "pbo_pass": True,
                    "both_pass": True,
                    "n_periods": 20,
                }
            ),
            encoding="utf-8",
        )
        status_path.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.triggered is True
        assert result.message == "walk-forward gate 已过期: 53 天"

    def test_monitor_walkforward_runtime_skipped_when_gate_missing(
        self, sample_config: Path, tmp_path: Path
    ) -> None:
        checker = MonitorChecker(config_path=str(sample_config))
        missing_gate = tmp_path / "missing_walkforward_gate.json"
        missing_status = tmp_path / "missing_status.json"

        result = checker._check_walkforward_runtime(
            {
                "gate_path": str(missing_gate),
                "status_path": str(missing_status),
                "max_age_days": 35,
            }
        )

        assert result.name == "walkforward_runtime"
        assert result.triggered is False
        assert result.skipped is True
        assert "跳过" in result.message

    def test_monitor_walkforward_runtime_alerts_when_failed(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 子进程非 0 退出时 wrapper 写 status="failed"，但 gate sidecar 可能未刷新。
        # 监控必须直接标 critical，而不是等 gate 过期（>max_age_days）才被动发现。
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        gate_path.write_text(
            json.dumps(
                {
                    "run_date": "2026-07-20",
                    "deflated_sharpe": 1.2,
                    "pbo": 0.2,
                    "pbo_valid": True,
                    "dsr_pass": True,
                    "pbo_pass": True,
                    "both_pass": True,
                    "n_periods": 20,
                }
            ),
            encoding="utf-8",
        )
        status_path.write_text(
            json.dumps(
                {
                    "status": "failed",
                    "updated_at": "2026-07-24T17:00:00+08:00",
                    "child_exit_code": 1,
                    "detail": "sqlite_db 指数获取失败: ['000300']",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {"gate_path": str(gate_path), "status_path": str(status_path)}
        )

        assert result.triggered is True
        assert result.severity == "critical"
        assert result.message == "walk-forward 未完成: failed"
        assert (
            result.details["production_detail"] == "sqlite_db 指数获取失败: ['000300']"
        )

    def test_monitor_walkforward_runtime_alerts_when_gate_missing_but_status_failed(
        self, sample_config: Path, tmp_path: Path
    ) -> None:
        # gate sidecar 未落盘（失败发生在写 gate 之前），但 production status 已记录
        # failed——这是真实的运行失败，绝不能误判为 skipped=健康。
        checker = MonitorChecker(config_path=str(sample_config))
        missing_gate = tmp_path / "missing_walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        status_path.write_text(
            json.dumps(
                {
                    "status": "failed",
                    "updated_at": "2026-07-24T17:00:00+08:00",
                    "child_exit_code": 1,
                    "detail": "child walkforward returned non-zero",
                }
            ),
            encoding="utf-8",
        )

        result = checker._check_walkforward_runtime(
            {
                "gate_path": str(missing_gate),
                "status_path": str(status_path),
                "max_age_days": 14,
            }
        )

        assert result.name == "walkforward_runtime"
        assert result.triggered is True
        assert result.skipped is False
        assert result.severity == "critical"
        assert "failed" in result.message

    def test_monitor_walkforward_runtime_alerts_when_gate_stale_at_14_days(
        self, sample_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 收紧后的 freshness 窗口：gate 每周六跑一次，单次缺失/失败应在一周内被标红。
        # 20 天前的 gate 在 max_age_days=14 下必须触发 stale，而不是放行。
        checker = MonitorChecker(config_path=str(sample_config))
        gate_path = tmp_path / "walkforward_gate.json"
        status_path = tmp_path / "walkforward_production_status.json"
        gate_path.write_text(
            json.dumps(
                {
                    "run_date": "2026-07-04",
                    "deflated_sharpe": 1.2,
                    "pbo": 0.2,
                    "pbo_valid": True,
                    "dsr_pass": True,
                    "pbo_pass": True,
                    "both_pass": True,
                    "n_periods": 20,
                }
            ),
            encoding="utf-8",
        )
        status_path.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
        monkeypatch.setattr(
            "aqsp.monitor.checker.today_shanghai", lambda: date(2026, 7, 24)
        )

        result = checker._check_walkforward_runtime(
            {
                "gate_path": str(gate_path),
                "status_path": str(status_path),
                "max_age_days": 14,
            }
        )

        assert result.triggered is True
        assert result.message == "walk-forward gate 已过期: 20 天"


class TestNotifier:
    @pytest.fixture(autouse=True)
    def _isolated_monitor_notify_state(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")

    def test_format_alert(self, sample_results: list[MonitorResult]) -> None:
        alert = format_alert(sample_results)

        assert "系统监控告警" in alert
        assert "## 严重" in alert
        assert "警告" in alert
        assert "critical_alert" in alert
        assert "warning_alert" in alert
        assert "normal_check" not in alert
        assert "## 🔴" not in alert
        assert "## 🟡" not in alert

    def test_format_alert_no_triggered(self) -> None:
        results = [
            MonitorResult(name="ok", triggered=False, severity="info", message="ok"),
        ]
        alert = format_alert(results)

        assert "总体状态: 正常" in alert

    def test_send_alerts(self, sample_results: list[MonitorResult]) -> None:
        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]
            send_alerts(sample_results)

            mock_notify.assert_called_once()
            alert_msg = mock_notify.call_args[0][0]
            assert "系统监控告警" in alert_msg
            assert mock_notify.call_args.kwargs["mode"] == "summary"

    def test_send_alerts_prints_channel_results(
        self, sample_results: list[MonitorResult], capsys
    ) -> None:
        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200"),
                MagicMock(channel="wechat", ok=False, detail="HTTP 500"),
            ]

            send_alerts(sample_results)

        output = capsys.readouterr().out
        assert "monitor notify serverchan: ok (HTTP 200)" in output
        assert "monitor notify wechat: failed (HTTP 500)" in output

    def test_send_alerts_dedupes_same_critical_alert(
        self, sample_results: list[MonitorResult], tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]

            send_alerts(sample_results)
            send_alerts(sample_results)

        assert mock_notify.call_count == 1
        assert "skipped duplicate alert" in capsys.readouterr().out

    def test_monitor_notify_state_path_uses_project_root_when_relative(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv(
            "AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_notify_state.json"
        )

        assert _monitor_notify_state_path() == (
            tmp_path / "data/monitor_notify_state.json"
        )

    def test_monitor_notify_state_path_rejects_tmp_state_path(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv(
            "AQSP_MONITOR_NOTIFY_STATE_PATH", "/tmp/monitor_notify_state.json"
        )

        with pytest.raises(OSError):
            _monitor_notify_state_path()

    def test_regular_notify_state_path_rejects_tmp_state_path(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", "/tmp/notify_state.json")

        with pytest.raises(OSError):
            notification_state_path()

    def test_send_alerts_dedupes_across_cwd_changes(
        self, sample_results: list[MonitorResult], tmp_path: Path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv(
            "AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_notify_state.json"
        )
        first_cwd = tmp_path / "first"
        second_cwd = tmp_path / "second"
        first_cwd.mkdir()
        second_cwd.mkdir()

        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]
            monkeypatch.chdir(first_cwd)
            send_alerts(sample_results)
            monkeypatch.chdir(second_cwd)
            send_alerts(sample_results)

        assert mock_notify.call_count == 1
        assert (tmp_path / "data/monitor_notify_state.json").exists()
        assert "skipped duplicate alert" in capsys.readouterr().out

    def test_send_alerts_reserves_before_delivery(
        self, sample_results: list[MonitorResult], tmp_path: Path, monkeypatch
    ) -> None:
        state_path = tmp_path / "data" / "monitor_state.json"
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")

        def _notify(_markdown: str, **_kwargs) -> list[MagicMock]:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            assert state["status"] == "pending"
            return [MagicMock(channel="serverchan", ok=True, detail="HTTP 200")]

        with patch(
            "aqsp.monitor.notifier.notify_markdown_via_config", side_effect=_notify
        ):
            send_alerts(sample_results)

        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["status"] == "sent"

    def test_send_alerts_suppresses_duplicate_retries_when_delivery_fails(
        self, sample_results: list[MonitorResult], tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=False, detail="HTTP 500")
            ]

            send_alerts(sample_results)
            send_alerts(sample_results)

        assert mock_notify.call_count == 1

    def test_send_alerts_sends_new_alert_name_once(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        first = [
            MonitorResult(
                name="win_rate_drop",
                triggered=True,
                severity="warning",
                message="胜率 20.0% 低于阈值 30.0%",
                details={"win_rate": 0.2},
            )
        ]
        second = [
            MonitorResult(
                name="data_source_failure",
                triggered=True,
                severity="warning",
                message="数据源连续失败 4 次",
                details={"consecutive_failures": 4},
            )
        ]

        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]

            send_alerts(first)
            send_alerts(second)
            send_alerts(second)

        assert mock_notify.call_count == 2

    def test_send_alerts_dedupes_flapping_alert_set_per_alert(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        alert_a = MonitorResult(
            name="stale_data",
            triggered=True,
            severity="critical",
            message="数据滞后",
        )
        alert_b = MonitorResult(
            name="notify_failure",
            triggered=True,
            severity="warning",
            message="通知失败",
        )

        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]
            send_alerts([alert_a])
            send_alerts([alert_a, alert_b])
            send_alerts([alert_a])

        assert mock_notify.call_count == 2
        assert "stale_data" in mock_notify.call_args_list[0].args[0]
        assert "notify_failure" in mock_notify.call_args_list[1].args[0]
        assert "stale_data" not in mock_notify.call_args_list[1].args[0]

    def test_send_alerts_dedupes_same_alert_names_when_message_changes(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        first = [
            MonitorResult(
                name="stale_data",
                triggered=True,
                severity="critical",
                message="数据滞后 4 天，超过阈值 3 天",
            )
        ]
        second = [
            MonitorResult(
                name="stale_data",
                triggered=True,
                severity="critical",
                message="数据滞后 5 天，超过阈值 3 天",
            )
        ]

        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]
            send_alerts(first)
            send_alerts(second)

        assert mock_notify.call_count == 1

    def test_send_alerts_no_triggered(self) -> None:
        results = [
            MonitorResult(name="ok", triggered=False, severity="info", message="ok"),
        ]

        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            send_alerts(results)
            mock_notify.assert_not_called()

    def test_send_alerts_keeps_today_dedupe_state_after_normal_round(
        self, sample_results: list[MonitorResult], tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("AQSP_PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("AQSP_MONITOR_NOTIFY_STATE_PATH", "data/monitor_state.json")
        with patch("aqsp.monitor.notifier.notify_markdown_via_config") as mock_notify:
            mock_notify.return_value = [
                MagicMock(channel="serverchan", ok=True, detail="HTTP 200")
            ]
            send_alerts(sample_results)
            send_alerts(
                [
                    MonitorResult(
                        name="ok",
                        triggered=False,
                        severity="info",
                        message="ok",
                    )
                ]
            )
            send_alerts(sample_results)

        assert mock_notify.call_count == 1


class TestMonitorResult:
    def test_monitor_result_creation(self) -> None:
        result = MonitorResult(
            name="test",
            triggered=True,
            severity="critical",
            message="test message",
            details={"key": "value"},
        )

        assert result.name == "test"
        assert result.triggered is True
        assert result.severity == "critical"
        assert result.message == "test message"
        assert result.details == {"key": "value"}

    def test_monitor_result_defaults(self) -> None:
        result = MonitorResult(
            name="test",
            triggered=False,
            severity="info",
            message="test",
        )

        assert result.details == {}


class TestMonitorConfig:
    def test_monitor_config_creation(self) -> None:
        config = MonitorConfig(
            name="test",
            description="test description",
            enabled=True,
            check="test_check",
            params={"key": "value"},
            severity="warning",
        )

        assert config.name == "test"
        assert config.description == "test description"
        assert config.enabled is True
        assert config.check == "test_check"
        assert config.params == {"key": "value"}
        assert config.severity == "warning"


def test_default_data_source_failure_monitor_is_critical() -> None:
    payload = yaml.safe_load(Path("config/monitors.yaml").read_text(encoding="utf-8"))
    monitors = {item["name"]: item for item in payload["monitors"]}

    assert monitors["data_source_failure"]["severity"] == "critical"
