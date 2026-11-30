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
