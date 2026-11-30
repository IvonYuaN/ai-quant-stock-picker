from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _branch(script: str, action: str) -> str:
    return script.split(f"{action})", maxsplit=1)[1].split(";;", maxsplit=1)[0]


def test_bt_task_monitor_skips_weekday_market_holiday() -> None:
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    monitor_branch = _branch(script, "monitor")

    assert "skip_weekday_market_holiday" in monitor_branch


def test_bt_task_walkforward_gate_dispatches_to_runner() -> None:
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    branch = _branch(script, "walkforward-gate")

    assert "scripts/runner/dispatch_gate.sh" in branch
    assert "run_production_walkforward_gate.py" not in branch


def test_dispatch_gate_has_runner_identity_and_resource_guard() -> None:
    dispatch = (PROJECT_ROOT / "scripts" / "runner" / "dispatch_gate.sh").read_text(
        encoding="utf-8"
    )
    assert "AQSP_COMPUTE_NODE_ID=aqsp-runner" in dispatch
    assert "systemd-run" in dispatch


def test_dispatch_gate_refuses_online_service_and_unregistered_nodes() -> None:
    dispatch = (PROJECT_ROOT / "scripts" / "runner" / "dispatch_gate.sh").read_text(
        encoding="utf-8"
    )

    assert 'RUNNER_NODE_ID="${RUNNER_NODE_ID:-aqsp-runner}"' in dispatch
    assert 'RUNNER_NODE_ID" != "aqsp-runner"' in dispatch
    assert "aqsp-server" in dispatch
    assert "拒绝投递" in dispatch
    assert "timeout --signal=TERM" in dispatch
