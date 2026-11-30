"""Double-gate notification checks, including held-out contamination blocking."""

from __future__ import annotations

import json

from aqsp.cli import (
    _check_notification_gate,
    _notification_gate_actions,
    HELDOUT_TRAIN_CUTOFF,
)


def _write_gate(tmp_path, **overrides):
    """写一个默认全过门的 sidecar，可用 overrides 覆盖字段。"""
    payload = {
        "run_date": "2026-06-01",
        "deflated_sharpe": 1.9,
        "pbo": 0.24,
        "pbo_valid": True,
        "dsr_pass": True,
        "pbo_pass": True,
        "both_pass": True,
        "data_start": "2018-01-01",
        "data_end": "2024-12-31",  # 边界内，干净
        "n_periods": 30,
        "effective_symbols": 3200,
    }
    payload.update(overrides)
    p = tmp_path / "gate.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return str(p)


# ---- 正常放行 ----


def test_all_three_gates_pass(tmp_path, monkeypatch):
    """冷启动够 + DSR/PBO 过 + 数据窗口干净 → 放行。"""
    # 固定 today 避免过期检查把测试跑挂
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30, gate_path=_write_gate(tmp_path)
    )
    assert ok is True
    assert reasons == []


# ---- 三门各自拦截 ----


def test_cold_start_blocks(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=10, gate_path=_write_gate(tmp_path)
    )
    assert ok is False
    assert any("冷启动" in r for r in reasons)


def test_dsr_fail_blocks(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, dsr_pass=False, deflated_sharpe=0.5),
    )
    assert ok is False
    assert any("DSR" in r for r in reasons)


def test_pbo_fail_blocks(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, pbo_pass=False, pbo=0.8),
    )
    assert ok is False
    assert any("PBO" in r for r in reasons)


def test_gate_actions_clarify_ready_coldstart_when_quality_gate_blocks():
    actions = _notification_gate_actions(
        ["DSR 未过门: -1.27（需 >1.0）", "PBO 未过门: 100.0%（需 <50%）"],
        cold_start_days=30,
    )

    assert (
        "冷启动样本门已达标；当前不是冷启动卡住，是 walk-forward 双门质量门未过。"
        in actions
    )
    assert any("保留观察模式" in action for action in actions)


def test_small_symbol_smoke_gate_blocks_notification(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, effective_symbols=300),
    )

    assert ok is False
    assert any("全市场覆盖不足" in reason for reason in reasons)


def test_missing_effective_symbols_blocks_notification(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, effective_symbols=None),
    )

    assert ok is False
    assert any("全市场覆盖缺失" in reason for reason in reasons)


def test_pbo_placeholder_reports_grid_evidence_gap(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(
            tmp_path,
            pbo=0.0,
            pbo_valid=False,
            pbo_pass=False,
            both_pass=False,
        ),
    )

    assert ok is False
    assert any("单策略占位" in reason for reason in reasons)
    assert all("PBO 有效性标志" not in reason for reason in reasons)


def test_string_boolean_sidecar_flags_fail_closed(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(
            tmp_path,
            pbo_valid="true",
            dsr_pass="true",
            pbo_pass="true",
            both_pass="true",
        ),
    )

    assert ok is False
    assert any("内部通过标志" in reason for reason in reasons)


def test_both_pass_flag_must_be_true(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, both_pass=False),
    )

    assert ok is False
    assert any("内部通过标志" in reason for reason in reasons)


def test_skip_pit_financials_blocks_even_when_metrics_claim_pass(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, skip_pit_financials=True),
    )

    assert ok is False
    assert any("PIT 财务数据被跳过" in reason for reason in reasons)


def test_malformed_n_periods_fail_closed(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, n_periods="many"),
    )

    assert ok is False
    assert any("n_periods=many" in reason for reason in reasons)


def test_boolean_n_periods_fail_closed(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, n_periods=True),
    )

    assert ok is False
    assert any("n_periods=True" in reason for reason in reasons)


def test_boolean_or_nan_metric_fields_fail_closed(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, deflated_sharpe=True, pbo="NaN"),
    )

    assert ok is False
    assert any("DSR 字段缺失" in reason for reason in reasons)
    assert any("PBO 字段缺失" in reason for reason in reasons)


def test_string_numeric_metric_fields_fail_closed(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, deflated_sharpe="1.9", pbo="0.24"),
    )

    assert ok is False
    assert any("DSR 字段缺失" in reason for reason in reasons)
    assert any("PBO 字段缺失" in reason for reason in reasons)


# ---- fail-closed：sidecar 缺失/解析失败/过期 ----


def test_missing_sidecar_fail_closed(tmp_path):
    ok, reasons = _check_notification_gate(
        cold_start_days=30, gate_path=str(tmp_path / "does_not_exist.json")
    )
    assert ok is False
    assert any("不存在" in r for r in reasons)


def test_corrupt_sidecar_fail_closed(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not valid json", encoding="utf-8")
    ok, reasons = _check_notification_gate(cold_start_days=30, gate_path=str(p))
    assert ok is False
    assert any("解析失败" in r for r in reasons)


def test_stale_sidecar_blocks(tmp_path, monkeypatch):
    """run_date 超过 35 天 → 过期拦截。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, run_date="2026-01-01"),  # 半年前
    )
    assert ok is False
    assert any("过期" in r for r in reasons)


# ---- 核心：held-out 污染拦截（本轮修复的 bug）----


def test_heldout_poisoned_grade_blocked(tmp_path, monkeypatch):
    """DSR/PBO 都过门，但 data_end 越过 held-out 边界（说明成绩用了 held-out
    数据，可能经 --allow-heldout 跑出）→ 必须拦截，不得解锁推送。
    这是摊2/摊4 接缝盲区的回归测试。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(
            tmp_path,
            run_date="2026-06-01",
            data_end="2026-04-30",  # 越过 2024-12-31 边界
            dsr_pass=True,
            pbo_pass=True,
        ),
    )
    assert ok is False
    assert any("held-out" in r for r in reasons), reasons


def test_dataend_exactly_cutoff_passes(tmp_path, monkeypatch):
    """data_end 正好等于边界 2024-12-31 → 不算越界，放行。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, data_end=HELDOUT_TRAIN_CUTOFF),
    )
    assert ok is True
    assert reasons == []


def test_recent_window_gate_can_notify_beyond_legacy_cutoff(tmp_path, monkeypatch):
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 21))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(
            tmp_path,
            data_end="2026-06-20",
            window_mode="rolling_recent",
            coverage_mode="auto_recent_window",
            production_gate_coverage={"stock_symbols": 5000},
            effective_symbols=5000,
        ),
    )
    assert ok is True
    assert reasons == []


def test_dataend_malformed_fail_closed(tmp_path, monkeypatch):
    """sidecar 的 data_end 格式异常 → fail-closed（看不懂就拦）。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, data_end="2026/04/30"),  # 非 ISO
    )
    assert ok is False
    assert any("格式异常" in r for r in reasons)


# ---- 省略 gate_path 时的默认解析（2026-09-19 回归）----
#
# 定时任务（bt_task.sh）的 CWD 是不可变 release 目录，其中没有
# data/walkforward_gate.json；sidecar 实际由 run_production_walkforward_gate.py
# 写到运行时数据根，并经 AQSP_WALKFORWARD_GATE_PATH 注入。
# 此前默认值直接是 CWD 相对的 "data/walkforward_gate.json"，于是 2026-07-21 起
# 每天误报 sidecar_missing，真实的 DSR/PBO 判定从未被读到。
# 既有的 30+ 个用例全部显式传 gate_path，所以这条路径一直无人覆盖。


def test_default_gate_path_honours_env(tmp_path, monkeypatch):
    """省略 gate_path 时必须走 AQSP_WALKFORWARD_GATE_PATH，而非 CWD 相对默认值。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    monkeypatch.setenv("AQSP_WALKFORWARD_GATE_PATH", _write_gate(tmp_path))
    # 切到一个没有 data/ 的目录，模拟 release 目录下运行的定时任务
    monkeypatch.chdir(tmp_path)

    ok, reasons = _check_notification_gate(cold_start_days=30)
    assert ok is True, reasons
    assert reasons == []


def test_default_gate_path_is_not_cwd_relative(tmp_path, monkeypatch):
    """env 里是相对路径时按项目根解析，绝不落到 CWD 上。"""
    import aqsp.cli as cli_mod
    from datetime import date
    from pathlib import Path

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    monkeypatch.setenv("AQSP_WALKFORWARD_GATE_PATH", "data/no-such-gate-for-test.json")
    monkeypatch.chdir(tmp_path)

    ok, reasons = _check_notification_gate(cold_start_days=30)
    assert ok is False
    joined = "\n".join(reasons)
    project_root = Path(cli_mod.__file__).resolve().parents[2]
    assert str(project_root / "data" / "no-such-gate-for-test.json") in joined
    assert str(tmp_path) not in joined


def test_default_gate_path_missing_sidecar_fails_closed(tmp_path, monkeypatch):
    """env 未设且文件真的不在 → 仍然 fail-closed，原因里带解析后的绝对路径。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    monkeypatch.delenv("AQSP_WALKFORWARD_GATE_PATH", raising=False)
    monkeypatch.setattr(
        cli_mod, "WALKFORWARD_GATE_PATH", "data/definitely-missing-gate.json"
    )
    monkeypatch.chdir(tmp_path)

    ok, reasons = _check_notification_gate(cold_start_days=30)
    assert ok is False
    assert any("sidecar 不存在" in r for r in reasons)
    assert any("definitely-missing-gate.json" in r for r in reasons)


# ---- 覆盖度不足的原因必须打印真实门槛（2026-09-19 回归 / issue #159）----
#
# 真实门槛是 max(min_symbols, ceil(stock_symbols × ratio))，而原因里曾只打印
# min_symbols，于是生产上出现过「双门全市场覆盖不足: 4404/3000」这种自相矛盾
# 的文案（4404 > 3000 却判不足），运维无法据此判断差多少。


def test_coverage_reason_reports_real_threshold_not_min_symbols(tmp_path, monkeypatch):
    """4404 有效标的 / 5553 全市场 → 门槛是 4998，原因里必须是 4404/4998。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(
            tmp_path,
            effective_symbols=4404,
            production_gate_coverage={"stock_symbols": 5553},
        ),
    )

    assert ok is False
    coverage = [r for r in reasons if "全市场覆盖不足" in r]
    assert coverage, reasons
    text = coverage[0]
    assert "4404/4998" in text, text
    assert "4404/3000" not in text, text
    assert "79.3%" in text, text
    assert "90%" in text, text


def test_coverage_reason_falls_back_to_min_symbols_without_stock_symbols(
    tmp_path, monkeypatch
):
    """sidecar 没有全市场基数时退回 min_symbols，不能因此崩或漏报。"""
    import aqsp.cli as cli_mod
    from datetime import date

    monkeypatch.setattr(cli_mod, "today_shanghai", lambda: date(2026, 6, 5))
    ok, reasons = _check_notification_gate(
        cold_start_days=30,
        gate_path=_write_gate(tmp_path, effective_symbols=300),
    )

    assert ok is False
    coverage = [r for r in reasons if "全市场覆盖不足" in r]
    assert coverage, reasons
    assert "300/3000" in coverage[0], coverage[0]


def test_notification_blocked_production_status_overrides_old_gate(tmp_path):
    from datetime import date

    gate = _write_gate(tmp_path)
    (tmp_path / "walkforward_production_status.json").write_text(
        json.dumps({"status": "blocked_evidence", "updated_at": "2026-06-02T01:00:00+08:00"})
    )
    ok, reasons = _check_notification_gate(cold_start_days=30, gate_path=gate, validation_date=date(2026, 6, 5))
    assert not ok
    assert any("blocked_evidence" in reason for reason in reasons)


def test_production_status_time_and_configured_path(tmp_path, monkeypatch):
    from datetime import date

    gate = _write_gate(tmp_path)
    configured = tmp_path / "other" / "status.json"
    configured.parent.mkdir()
    monkeypatch.setenv("AQSP_WALKFORWARD_PRODUCTION_STATUS", str(configured))
    for updated, expected in [
        ("2026-05-31T23:00:00+08:00", True),
        ("2026-06-01T00:00:00+08:00", False),
        ("2026-06-01T00:00:00", False),
        ("invalid", False),
    ]:
        configured.write_text(json.dumps({"status": "blocked_evidence", "updated_at": updated}))
        ok, _ = _check_notification_gate(cold_start_days=30, gate_path=gate, validation_date=date(2026, 6, 5))
        assert ok is expected


def test_notification_status_missing_is_compatible_but_corrupt_blocks(tmp_path):
    from datetime import date

    gate = _write_gate(tmp_path)
    status = tmp_path / "walkforward_production_status.json"
    def check():
        return _check_notification_gate(
            cold_start_days=30, gate_path=gate, validation_date=date(2026, 6, 5)
        )

    assert check()[0]
    for content in ("{broken", "[]", "null", "\ufffd"):
        status.write_text(content, encoding="utf-8")
        ok, reasons = check()
        assert not ok
        assert any("生产状态" in reason for reason in reasons)
    status.unlink()
    status.mkdir()
    assert not check()[0]


def test_notification_status_target_takes_precedence(tmp_path, monkeypatch):
    from datetime import date

    gate = _write_gate(tmp_path)
    configured = tmp_path / "configured.json"
    target = tmp_path / "target.json"
    configured.write_text(json.dumps({"status": "completed"}))
    target.write_text(json.dumps({"status": "blocked_evidence", "updated_at": "2026-06-02T01:00:00+08:00"}))
    monkeypatch.setenv("AQSP_WALKFORWARD_PRODUCTION_STATUS", str(configured))
    monkeypatch.setenv("AQSP_WALKFORWARD_STATUS_TARGET", str(target))
    ok, reasons = _check_notification_gate(cold_start_days=30, gate_path=gate, validation_date=date(2026, 6, 5))
    assert not ok
    assert any("blocked_evidence" in reason for reason in reasons)
