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


def test_bt_task_fetch_runner_artifacts_alerts_push_channel_after_pull() -> None:
    """#728：回流之后必须检查推送通道是否连续失败。

    11-25 起推送通道（当时是企业微信机器人）权限过期，连续 8 个交易日 18 次
    推送全失败而无人发现 —— 因为失败只躺在 runner 的 cron.log，而唯一会主动
    通知的渠道正是坏掉的那个。
    """
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    branch = _branch(script, "fetch-runner-artifacts")

    assert "scripts/monitor/alert_push_channel.py" in branch
    # 顺序必须是「先回流、后判定」：告警读的是 prod 侧回流产物，反过来会读到旧数据。
    pull_at = branch.index("scripts/fetch_push_health.sh")
    alert_at = branch.index("alert_push_channel.py")
    assert pull_at < alert_at, "告警排在了回流之前，会读到上一轮的旧台账"


def test_bt_task_has_best_effort_cmd_for_non_shell_commands() -> None:
    """`run_best_effort_script` 硬编码 `/bin/bash`，不能拿来跑 .py。

    传 .py 进去会被 bash 当脚本读 → 语法错 → 被 best-effort 吞掉 →
    表现成「跑过了但什么都没发生」，比直接失败更难查。
    """
    script = (PROJECT_ROOT / "scripts" / "bt_task.sh").read_text(encoding="utf-8")
    assert "run_best_effort_cmd() {" in script

    helper = script.split("run_best_effort_cmd() {", maxsplit=1)[1].split(
        "\n}", maxsplit=1
    )[0]
    assert '"/bin/bash"' not in helper, "best_effort_cmd 不该硬编码解释器"
    assert '"$@"' in helper, "没有把参数透传给命令"
    assert "return 0" in helper
    assert "[WARN] best-effort 命令退出码" in helper
