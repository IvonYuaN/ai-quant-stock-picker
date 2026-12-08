"""变体刷新必须走已登记计算节点，不得在在线服务机本地计算。"""

from pathlib import Path
import os
import subprocess

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DISPATCH = PROJECT_ROOT / "scripts" / "runner" / "dispatch_variant_refresh.sh"
BT_TASK = PROJECT_ROOT / "scripts" / "maintenance" / "bt_task.sh"


def _fake_command(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def test_dispatch_does_not_pull_when_remote_refresh_already_running(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "pull"
    _fake_command(
        tmp_path / "ssh",
        f'''script=$(cat)
if [[ "$script" == *"systemctl is-active"* ]]; then
  [[ "$script" == *"exit 75"* ]] && exit 75
  exit 0
fi
touch "{marker}"
exit 1
''',
    )
    _fake_command(tmp_path / "rsync", f'touch "{marker}"\n')
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path),
        "AQSP_PROJECT_ROOT": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(DISPATCH)],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 75
    assert not marker.exists()


@pytest.mark.parametrize("remote_rc", [124, 137, 255])
def test_dispatch_does_not_pull_when_remote_completion_unknown(
    tmp_path: Path, remote_rc: int
) -> None:
    marker = tmp_path / "pull"
    _fake_command(
        tmp_path / "ssh",
        f'''case "$*" in
  *"test -f"*) touch "{marker}"; exit 0;;
  *) cat >/dev/null; exit {remote_rc};;
esac
''',
    )
    _fake_command(tmp_path / "rsync", f'touch "{marker}"\n')
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path),
        "AQSP_PROJECT_ROOT": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(DISPATCH)],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == remote_rc
    assert not marker.exists()


def test_dispatch_times_out_artifact_probe(tmp_path: Path) -> None:
    _fake_command(
        tmp_path / "ssh",
        """case "$*" in
  *"test -f"*) sleep 8;;
  *) cat >/dev/null;;
esac
""",
    )
    _fake_command(tmp_path / "rsync", "exit 0\n")
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path),
        "AQSP_PROJECT_ROOT": str(tmp_path),
        "AQSP_VARIANT_TRANSFER_TIMEOUT_SECONDS": "1",
    }
    result = subprocess.run(
        ["bash", str(DISPATCH)],
        env=env,
        capture_output=True,
        text=True,
        timeout=6,
        check=False,
    )
    assert result.returncode != 0


def test_dispatch_preserves_existing_artifact_when_transfer_times_out(
    tmp_path: Path,
) -> None:
    _fake_command(tmp_path / "ssh", "cat >/dev/null\nexit 0\n")
    _fake_command(tmp_path / "rsync", "sleep 8\n")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    existing = runtime / "variant_refresh_status.json"
    existing.write_text("old", encoding="utf-8")
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path),
        "AQSP_PROJECT_ROOT": str(tmp_path),
        "AQSP_VARIANT_TRANSFER_TIMEOUT_SECONDS": "1",
    }
    result = subprocess.run(
        ["bash", str(DISPATCH)],
        env=env,
        capture_output=True,
        text=True,
        timeout=6,
        check=False,
    )
    assert result.returncode != 0
    assert existing.read_text(encoding="utf-8") == "old"
    assert not list(runtime.glob("*.dispatch.*"))


def test_dispatch_variant_refresh_has_runner_identity_and_resource_guard() -> None:
    text = DISPATCH.read_text(encoding="utf-8")

    assert 'RUNNER_NODE_ID="${RUNNER_NODE_ID:-aqsp-runner}"' in text
    assert 'RUNNER_NODE_ID" != "aqsp-runner"' in text
    assert '"$RUNNER_HOST" != "root@38.147.170.174"' in text
    assert "systemd-run --quiet --wait --collect" in text
    assert "CPUQuota=100%" in text
    assert "MemoryMax=3G" in text
    assert "RuntimeMaxSec=900" in text
    assert "AQSP_COMPUTE_NODE_ID=aqsp-runner" in text
    assert "AQSP_VARIANT_DB" in text
    assert "rsync -a" in text


def test_dispatch_variant_refresh_rejects_unbounded_or_missing_dependencies() -> None:
    text = DISPATCH.read_text(encoding="utf-8")

    assert "AQSP_VARIANT_DISPATCH_TIMEOUT_SECONDS" in text
    assert "必须是正整数" in text
    assert "command -v rsync" in text
    assert "command -v timeout" in text
    assert "runner raw SQLite 不存在或为空" in text


def test_bt_task_routes_variant_refresh_to_runner_dispatch() -> None:
    text = BT_TASK.read_text(encoding="utf-8")
    block = text.split("    variant-refresh)", 1)[1].split("    walkforward-gate)", 1)[
        0
    ]

    assert "dispatch_variant_refresh.sh" in block
    assert "run_synced_task_with_result" not in block
    assert "变体刷新属于离线计算" in block


def test_dispatch_failure_explains_itself_instead_of_bare_exit_code() -> None:
    """🔴 失败时**必须**说出原因，不能只留一个退出码。

    2026-12-08 事故：变体刷新连续 5 个交易日（12-01~12-07）exit=1，而宝塔 wrapper
    日志里只有一行「任务执行失败，退出码: 1」—— 运维无法区分：
    远端没跑 / 跑了但产物没生成 / 产物生成了但拉不回来 / 解释器不可用。
    实际原因是「运行时 Python 路径不存在」，而这个错误被 `timeout ... ssh`
    的管道吞掉了。

    这里锁两件事：
    1. 远端失败时打印「远端退出码」+「产物拉回状态」；
    2. 首页快照刷新失败（解释器不可用）时也打印一行，不再静默。
    """
    text = DISPATCH.read_text(encoding="utf-8")

    assert "变体刷新失败：远端退出码" in text, "远端失败时必须打印退出码与上下文"
    assert "产物拉回状态" in text, "要能区分「远端失败」与「产物拉不回来」"
    assert "首页快照未刷新" in text, "解释器不可用时不能静默"
    # 解释器检查要把 project_root 传进去，否则报错里没有完整候选路径
    assert 'aqsp_require_runtime_python "$PYTHON_BIN" "$PROJECT_ROOT"' in text


def test_dispatch_never_swallows_snapshot_failure_silently() -> None:
    """`|| true` 可以保留（快照不是主产物），但**失败原因必须另有一行**。"""
    text = DISPATCH.read_text(encoding="utf-8")
    # 允许 write_home_snapshot 那一行仍然 || true
    assert "write_home_snapshot.py\" --task-id variant-refresh >/dev/null 2>&1 || true" in text
    # 但必须有一个 else 分支说话
    block = text.split("aqsp_require_runtime_python", 1)[1]
    assert "else" in block, "缺少 else 分支 ⇒ 解释器不可用时完全静默"


def test_dispatch_brings_back_runner_log_when_remote_fails() -> None:
    """🔴 远端失败时要把 **runner 的日志尾部**带回来，不能只印一个退出码。

    2026-12-01~12-07 那 5 个交易日，真正的根因（「运行时 Python 不存在或不可执行」）
    **一直写在 runner 的 `variant_refresh.sh` 日志里**：

        /opt/aqsp-runner/variant_run/logs/variant-refresh-2026-12-01.log

    但 prod 侧完全看不到 —— 于是每天只留一个「退出码 1」，没人会上 runner 去看。
    修好解释器路径只是治了这一种病因；**让根因自动出现在 cron 日志里**才是治这个病。

    这里锁三件事：
    1. 失败分支里确实去读远端日志（`tail` + `REMOTE_VARIANT_ROOT/logs`）；
    2. 读不到时明说「需登录 runner 查看」，而不是静默跳过；
    3. 拉日志失败**不能**盖掉真实退出码（诊断信息不该改变判定）。
    """
    text = DISPATCH.read_text(encoding="utf-8")

    assert "REMOTE_VARIANT_ROOT}/logs/variant-refresh-" in text, (
        "失败时要定位 runner 当天的变体日志"
    )
    assert "tail -n 15" in text, "要把日志尾部拉回来"
    assert "runner 日志尾部" in text, "拉回来的内容要标明来源"
    assert "需登录 runner 查看" in text, "拉不到时不能静默 —— 要给出下一步动作"

    # 拉日志这一段必须允许失败（`|| log_tail=""`），否则 set -e 会改掉退出码
    log_block = text.split("远端退出码", 1)[1].split("exit \"$REMOTE_RC\"", 1)[0]
    assert 'log_tail=""' in log_block, "拉日志失败要吞掉，不能盖掉真实退出码"
    # 失败分支最后的退出码仍然来自 REMOTE_RC
    assert 'exit "$REMOTE_RC"' in log_block or 'exit "$REMOTE_RC"' in text

