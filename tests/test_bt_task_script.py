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


def test_bt_task_fetch_runner_artifacts_pulls_both_runner_only_outputs() -> None:
    """#662：prod 必须定时把 runner 独占的产物拉回来。

    runner 无连回 prod 的权限（`Permission denied (publickey)`），只能 prod 主动拉；
    在此之前 `push_health.json` 从来没被任何调度方拉过，面板上是 404。
    """
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    branch = _branch(script, "fetch-runner-artifacts")

    assert "scripts/fetch_paper_arena.sh" in branch
    assert "scripts/fetch_push_health.sh" in branch


def test_bt_task_fetch_runner_artifacts_does_not_fail_on_verdict_exit_codes() -> None:
    """两个回流脚本用 exit 2/3 表达「无产物 / 远端更旧」—— 那是**判定**不是故障。

    若走 `run_script`（`set -e` 下 return 非零），整条 cron 会被标红，
    红点失去信息量，真正的「连不上 runner」反而被淹没。
    """
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    branch = _branch(script, "fetch-runner-artifacts")

    assert "run_best_effort_script" in branch
    assert "run_script " not in branch

    helper = script.split("run_best_effort_script() {", maxsplit=1)[1].split(
        "\n}", maxsplit=1
    )[0]
    # 必须吞掉退出码，且留下可被抓取的告警行
    assert "return 0" in helper
    assert "[WARN] best-effort" in helper


def test_bt_task_usage_lists_fetch_runner_artifacts() -> None:
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    usage = script.split("cat <<'EOF'", maxsplit=1)[1].split("\nEOF", maxsplit=1)[0]

    assert "fetch-runner-artifacts" in usage
