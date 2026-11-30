"""The resource-isolated gate retains its node identity and run settings."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_runner_gate_preserves_identity_through_clean_systemd_environment(tmp_path: Path) -> None:
    fake = tmp_path / "systemd-run"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "env = {'PATH': os.environ['PATH']}\n"
        "for arg in args:\n"
        "    if arg.startswith('--setenv='):\n"
        "        key, value = arg[len('--setenv='):].split('=', 1)\n"
        "        env[key] = value\n"
        "index = args.index('bash')\n"
        "sys.exit(subprocess.run(args[index:], env=env, check=False).returncode)\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    runner_root = tmp_path / "runner"
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AQSP_COMPUTE_NODE_ID": "aqsp-runner",
        "RUNNER_ROOT": str(runner_root),
        "LOAD_GUARD": "0",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "runner" / "runner_gate.sh")],
        env=env, capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 1
    assert f"缺 release：{runner_root}/aqsp-scheduler-current" in result.stdout
    assert "节点身份拒绝" not in result.stdout
