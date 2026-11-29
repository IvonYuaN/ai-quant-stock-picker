from __future__ import annotations

import subprocess
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "analysis" / "ic_diagnosis_runner.sh"


def test_ic_diagnosis_runner_has_fail_closed_resource_guard() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'RESOURCE_GUARD="${RESOURCE_GUARD:-1}"' in text
    assert 'MemoryMax=${RESOURCE_MEMORY_MAX}' in text
    assert 'MemorySwapMax=${RESOURCE_MEMORY_SWAP_MAX}' in text
    assert 'RuntimeMaxSec=${RESOURCE_RUNTIME_MAX_SEC}' in text
    assert '缺 systemd-run，拒绝启动无界 IC 诊断' in text
    assert 'ALLOW_UNSCOPED_RUN=1' in text
    assert '--setenv="AQSP_RESOURCE_GUARDED=1"' in text
    assert "--wait --collect --scope" not in text


def test_ic_diagnosis_runner_is_valid_shell() -> None:
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
