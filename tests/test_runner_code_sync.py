"""`runner_code_sync.sh` 的代码-only 同步契约。"""

from pathlib import Path
import subprocess


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "runner" / "runner_code_sync.sh"


def test_runner_code_sync_is_shell_valid() -> None:
    result = subprocess.run(["bash", "-n", str(SCRIPT)], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_runner_code_sync_excludes_only_root_runtime_directories() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "--exclude='/.git/'" in text
    assert "--exclude='/data/'" in text
    assert "--exclude='/reports/'" in text
    assert "--exclude='src/aqsp/data/'" not in text
    code_lines = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "--exclude data/" not in code_lines
    assert "src/aqsp/data" in text


def test_runner_code_sync_does_not_copy_runtime_database_or_start_gate() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "astocks_raw.db" not in text
    assert "walkforward" not in text.lower()
    assert "runner_gate.sh" not in text
    assert "RESULT_READY" not in text
    assert "aqsp-scheduler-current" in text
