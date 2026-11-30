"""Dispatch must reject an unregistered SSH destination before connecting."""

import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script", ["dispatch_gate.sh", "dispatch_variant_refresh.sh"])
@pytest.mark.parametrize("host,port", [("root@8.130.124.238", "31777"), ("aqsp-server", "31777"), ("unknown-host", "31777"), ("root@38.147.170.174", "22")])
def test_dispatch_refuses_unregistered_host_before_ssh(
    tmp_path: Path, script: str, host: str, port: str
) -> None:
    marker = tmp_path / "ssh-called"
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n", encoding="utf-8")
    fake_ssh.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_HOST": host,
        "RUNNER_PORT": port,
        "RUNNER_NODE_ID": "aqsp-runner",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "runner" / script)],
        env=env, capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 125
    assert not marker.exists()


@pytest.mark.parametrize("script", ["dispatch_gate.sh", "dispatch_variant_refresh.sh"])
def test_dispatch_accepts_registered_target_with_fake_ssh(tmp_path: Path, script: str) -> None:
    marker = tmp_path / "ssh-called"
    for command in ("ssh", "rsync"):
        executable = tmp_path / command
        executable.write_text(
            f"#!/bin/sh\ntouch '{marker}'\ncase \"$*\" in *\"test -f\"*) exit 1;; esac\nexit 0\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_HOST": "root@38.147.170.174",
        "RUNNER_PORT": "31777",
        "RUNNER_NODE_ID": "aqsp-runner",
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path),
        "AQSP_PROJECT_ROOT": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "runner" / script)],
        env=env, capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 0
    assert marker.exists()
