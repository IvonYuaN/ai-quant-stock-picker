"""runner_fetch.sh 的新鲜度契约测试。

背景（2026-09-19）：旧版 runner_fetch.sh 只按「远端文件存在」就拉，不校验
runner_gate.sh 已经落好的 RESULT_READY 标记，于是 runner 上 9 月的旧
report.md / gate_summary.md 会被拉成 runner.* 前缀，在 prod 侧伪造出
「本周有结果」。旧版还从不回传 walkforward_production_status.json，
导致 prod 无法区分「本轮超时」与「本轮没跑」。

这里用假 ssh/rsync 回放远端事实，锁死退出码契约：
  0 成功 / 2 让位跳过 / 3 跑了没结果 / 4 产物陈旧 / 1 连不上
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "runner_fetch.sh"


def test_runner_fetch_resolves_promoter_from_release_root() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'dirname "${BASH_SOURCE[0]}")/../..' in text
    assert '"$LOCAL_RELEASE/scripts/runner/promote_gate_sidecar.py"' in text
    assert '"$LOCAL_RELEASE/scripts/promote_gate_sidecar.py"' not in text


_FAKE_SSH = """#!/usr/bin/env bash
# 回放 probe 之后远端 gate 消失或无法探测的情况。
if [[ "$*" == *"test -f"*"/walkforward_gate.json"* ]] && [ "${FAKE_GATE_DISAPPEARED:-0}" = "1" ]; then
  exit 1
fi
if [ "${FAKE_SSH_FAIL:-0}" = "1" ]; then
  echo "ssh: connect to host runner port 31777: Connection refused" >&2
  cat >/dev/null 2>&1 || true
  exit 255
fi
cat >/dev/null 2>&1 || true
now=$(date +%s)
echo "NOW=$now"
if [ "${FAKE_READY_PRESENT:-0}" = "1" ]; then
  echo "READY_PRESENT=1"
  echo "READY_MTIME=$(( now - ${FAKE_READY_AGE_H:-0} * 3600 ))"
  echo "READY_VALUE=2026-09-19T05:13:00Z"
else
  echo "READY_PRESENT=0"
fi
if [ "${FAKE_GATE_PRESENT:-0}" = "1" ]; then
  echo "GATE_PRESENT=1"
  echo "GATE_MTIME=$(( now - ${FAKE_GATE_AGE_H:-0} * 3600 ))"
else
  echo "GATE_PRESENT=0"
fi
if [ "${FAKE_STATUS_PRESENT:-0}" = "1" ]; then
  echo "STATUS_PRESENT=1"
  echo "STATUS_MTIME=$(( now - ${FAKE_STATUS_AGE_MIN:-0} * 60 ))"
  echo "STATUS_VALUE=${FAKE_STATUS_VALUE:-}"
  echo "STATUS_DETAIL=${FAKE_STATUS_DETAIL:-}"
else
  echo "STATUS_PRESENT=0"
fi
echo "SKIP_TAIL=${FAKE_SKIP_TAIL:-}"
echo "SHA=deadbeef"
"""

_FAKE_RSYNC = """#!/usr/bin/env bash
# 只创建目标文件，不真的传输；最后一个参数是目标路径
for last in "$@"; do :; done
mkdir -p "$(dirname "$last")"
if [[ "$*" == *"/walkforward_gate.json"* ]] && [ "${FAKE_GATE_RSYNC_FAIL:-0}" = "1" ]; then
  exit 1
fi
if [[ "$last" == *".runner.status."* ]]; then
  [ "${FAKE_RSYNC_FAIL:-0}" = "1" ] && exit 1
  printf '%s' "${FAKE_FETCHED_STATUS_JSON}" >"$last"
else
  printf 'stub\\n' >"$last"
fi
exit 0
"""


def _fake_bin(
    tmp_path: Path,
    *,
    ready_present: int = 0,
    ready_age_h: int = 0,
    gate_present: int = 0,
    gate_age_h: int = 0,
    status_present: int = 0,
    status_value: str = "",
    status_detail: str = "",
    status_age_min: int = 0,
    skip_tail: str = "",
    ssh_fail: bool = False,
    promote_py: str = "",
    gate_target: str = "",
) -> tuple[Path, dict[str, str]]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    (fake_bin / "ssh").write_text(_FAKE_SSH, encoding="utf-8")
    (fake_bin / "ssh").chmod(0o755)
    (fake_bin / "rsync").write_text(_FAKE_RSYNC, encoding="utf-8")
    (fake_bin / "rsync").chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "GATE_DIR": str(tmp_path / "gate_run"),
        "FAKE_READY_PRESENT": str(ready_present),
        "FAKE_READY_AGE_H": str(ready_age_h),
        "FAKE_GATE_PRESENT": str(gate_present),
        "FAKE_GATE_AGE_H": str(gate_age_h),
        "FAKE_STATUS_PRESENT": str(status_present),
        "FAKE_STATUS_VALUE": status_value,
        "FAKE_FETCHED_STATUS_JSON": json.dumps({"status": status_value, "detail": status_detail}),
        "FAKE_STATUS_DETAIL": status_detail,
        "FAKE_STATUS_AGE_MIN": str(status_age_min),
        "FAKE_SKIP_TAIL": skip_tail,
        "FAKE_SSH_FAIL": "1" if ssh_fail else "0",
    }
    if promote_py:
        env["PROMOTE_PY"] = promote_py
    if gate_target:
        env["AQSP_WALKFORWARD_GATE_PATH"] = gate_target
    return fake_bin, env


def _run(tmp_path: Path, *, promote_py: str = "", gate_target: str = "", **kwargs) -> tuple[subprocess.CompletedProcess[str], Path]:
    _, env = _fake_bin(
        tmp_path, promote_py=promote_py, gate_target=gate_target, **kwargs
    )
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        cwd=str(PROJECT_ROOT),
    )
    return result, Path(env["GATE_DIR"])


def _result_env(gate_dir: Path) -> dict[str, str]:
    payload = gate_dir / "runner_fetch_result.env"
    assert payload.exists(), "runner_fetch_result.env 未生成"
    parsed: dict[str, str] = {}
    for line in payload.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            parsed[key] = value
    return parsed


def test_runner_fetch_accepts_fresh_result(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AQSP_FETCH_PROMOTE", "0")
    result, gate_dir = _run(
        tmp_path,
        ready_present=1,
        ready_age_h=2,
        gate_present=1,
        gate_age_h=2,
        status_present=1,
        status_value="completed",
    )

    assert result.returncode == 0, result.stderr
    assert (gate_dir / "runner.walkforward_gate.json").exists()
    assert (gate_dir / "runner.report.md").exists()
    env = _result_env(gate_dir)
    assert env["status"] == "ok"
    assert env["verdict"] == "FRESH"
    assert env["ready_age_hours"] == "2"


def test_runner_fetch_quarantines_stale_result_instead_of_faking_current(
    tmp_path: Path,
) -> None:
    """旧版会把 9 月旧产物拉成 runner.* —— 现在必须隔离且不落该前缀。"""
    result, gate_dir = _run(
        tmp_path,
        ready_present=1,
        ready_age_h=240,  # 10 天前的标记
        gate_present=1,
        gate_age_h=240,
        status_present=1,
        status_value="failed",
    )

    assert result.returncode == 4, result.stderr
    assert not (gate_dir / "runner.walkforward_gate.json").exists()
    assert not (gate_dir / "runner.report.md").exists()
    quarantined = list((gate_dir / "runner.stale").glob("*/walkforward_gate.json"))
    assert quarantined, "陈旧产物必须被隔离留证"
    env = _result_env(gate_dir)
    assert env["status"] == "stale"
    assert env["verdict"] == "STALE"


def test_runner_fetch_reports_missing_result_and_always_returns_runner_status(
    tmp_path: Path,
) -> None:
    result, gate_dir = _run(
        tmp_path,
        ready_present=0,
        gate_present=0,
        status_present=1,
        status_value="timeout",
        status_detail="child walkforward timed out",
    )

    assert result.returncode == 3, result.stderr
    # 状态文件是 prod 区分「超时 / 没跑 / 成功」的唯一证据，必须无条件回传
    assert (gate_dir / "runner.walkforward_production_status.json").exists()
    env = _result_env(gate_dir)
    assert env["status"] == "missing"
    assert env["runner_status"] == "timeout"


def test_runner_fetch_classifies_load_skip_as_skipped_not_failed(
    tmp_path: Path,
) -> None:
    """让位跳过 ≠ 失败：必须与「跑了没结果」分开。"""
    result, gate_dir = _run(
        tmp_path,
        ready_present=0,
        gate_present=0,
        status_present=0,
        skip_tail="2026-09-19 01:00:01 load1=6.12 > 4,让位于业务,跳过本轮",
    )

    assert result.returncode == 2, result.stderr
    env = _result_env(gate_dir)
    assert env["status"] == "skipped"
    assert env["verdict"] == "SKIPPED"


def test_runner_fetch_flags_stale_running_status_instead_of_waiting_forever(
    tmp_path: Path,
) -> None:
    """进程被杀但状态仍写 running 时，必须提示「疑似已死」而不是让人干等一周。"""
    result, gate_dir = _run(
        tmp_path,
        ready_present=0,
        gate_present=0,
        status_present=1,
        status_value="running",
        status_detail="child walkforward running; elapsed=840s",
        status_age_min=600,
    )

    assert result.returncode == 3, result.stderr
    assert "疑似进程已死" in result.stdout
    env = _result_env(gate_dir)
    assert env["runner_status"] == "running"
    assert env["status_age_minutes"] == "600"


def test_runner_fetch_fails_closed_when_runner_unreachable(tmp_path: Path) -> None:
    result, gate_dir = _run(tmp_path, ssh_fail=True)

    assert result.returncode == 1, result.stderr
    assert not (gate_dir / "runner_fetch_result.env").exists()


def _write_fake_promote(tmp_path: Path, *, exit_code: int) -> Path:
    """造一个假的 promote_gate_sidecar.py：直接以给定退出码返回，便于控制 promote_rc。"""
    fake = tmp_path / "fake_promote"
    fake.write_text(
        f"#!/usr/bin/env bash\necho 'fake promote rc={exit_code}'\nexit {exit_code}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake


def test_runner_fetch_promotes_status_file_when_gate_promoted(tmp_path: Path) -> None:
    """gate 提升成功时，runner 回传的 status 必须同步提升到监控 status_path，避免冻结。"""
    prod_dir = tmp_path / "prod"
    gate_target = str(prod_dir / "walkforward_gate.json")
    status_target = prod_dir / "walkforward_production_status.json"
    fake_promote = _write_fake_promote(tmp_path, exit_code=0)

    result, gate_dir = _run(
        tmp_path,
        ready_present=1,
        ready_age_h=2,
        gate_present=1,
        gate_age_h=2,
        status_present=1,
        status_value="completed",
        promote_py=str(fake_promote),
        gate_target=gate_target,
    )

    assert result.returncode == 0, result.stderr
    # 回传的 runner.* 状态文件必须存在
    assert (gate_dir / "runner.walkforward_production_status.json").exists()
    # 关键：状态文件必须与 gate 一起被提升到监控 status_path
    assert status_target.exists(), "gate 提升成功后 status 必须同步提升，否则监控会读冻结的旧值"
    pulled = (gate_dir / "runner.walkforward_production_status.json").read_text(encoding="utf-8")
    promoted = status_target.read_text(encoding="utf-8")
    assert promoted == pulled, "提升后的 status 内容应与 runner 回传的一致"


def test_runner_fetch_keeps_stale_status_when_gate_refused(tmp_path: Path) -> None:
    """gate 未过门（promote 拒绝）时不更动 status，避免 「status 说完成、gate 却是旧版」 的错位。"""
    prod_dir = tmp_path / "prod"
    gate_target = str(prod_dir / "walkforward_gate.json")
    status_target = prod_dir / "walkforward_production_status.json"
    fake_promote = _write_fake_promote(tmp_path, exit_code=3)

    result, gate_dir = _run(
        tmp_path,
        ready_present=1,
        ready_age_h=2,
        gate_present=1,
        gate_age_h=2,
        status_present=1,
        status_value="completed",
        promote_py=str(fake_promote),
        gate_target=gate_target,
    )

    assert result.returncode != 0, result.stderr
    assert _result_env(gate_dir)["status"] != "ok"
    # 回传的副本仍在（留证），但监控 status_path 不得被写成这一跑的状态
    assert (gate_dir / "runner.walkforward_production_status.json").exists()
    assert not status_target.exists(), "gate 未过门时不应提升 status，否则与旧 gate 错位"


def test_runner_fetch_blocked_evidence_overrides_fresh_ready(tmp_path: Path) -> None:
    prod = tmp_path / "prod"
    prod.mkdir()
    gate = prod / "walkforward_gate.json"
    gate.write_text("old gate", encoding="utf-8")
    promoter = _write_fake_promote(tmp_path, exit_code=0)
    result, gate_dir = _run(
        tmp_path, ready_present=1, gate_present=1, status_present=1,
        status_value="blocked_evidence", gate_target=str(gate), promote_py=str(promoter),
    )
    assert result.returncode == 3
    assert gate.read_text(encoding="utf-8") == "old gate"
    assert not (gate_dir / "promote_result.txt").exists()
    assert not (gate_dir / "runner.walkforward_gate.json").exists()
    assert list((gate_dir / "runner.stale").glob("*/walkforward_gate.json"))
    assert json.loads((prod / "walkforward_production_status.json").read_text())["status"] == "blocked_evidence"
    assert _result_env(gate_dir)["verdict"] == "BLOCKED"


def test_runner_fetch_blocked_evidence_without_ready_syncs_status(tmp_path: Path) -> None:
    gate = tmp_path / "prod" / "walkforward_gate.json"
    result, _ = _run(tmp_path, status_present=1, status_value="blocked_evidence", gate_target=str(gate))
    assert result.returncode == 3
    assert json.loads(gate.with_name("walkforward_production_status.json").read_text())["status"] == "blocked_evidence"


def test_runner_fetch_rejects_changed_or_invalid_status_and_transfer_failure(tmp_path: Path) -> None:
    for case, payload, fail in (("changed", '{"status":"blocked_evidence"}', "0"), ("invalid", "{", "0"), ("failure", "{}", "1")):
        root = tmp_path / case
        root.mkdir()
        _, env = _fake_bin(root, ready_present=1, gate_present=1, status_present=1, status_value="completed", gate_target=str(root / "prod" / "walkforward_gate.json"))
        env.update(FAKE_FETCHED_STATUS_JSON=payload, FAKE_RSYNC_FAIL=fail)
        result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, cwd=PROJECT_ROOT)
        assert result.returncode != 0
        assert not (root / "gate_run" / "promote_result.txt").exists()
        status = root / "prod" / "walkforward_production_status.json"
        if case == "changed":
            assert json.loads(status.read_text())["status"] == "blocked_evidence"
        else:
            assert not status.exists()


@pytest.mark.parametrize("status", ["running", "preparing_child", "failed", "timeout", "error"])
def test_runner_fetch_does_not_promote_fresh_old_gate_when_status_not_completed(
    tmp_path: Path, status: str,
) -> None:
    prod = tmp_path / "prod"
    prod.mkdir()
    gate = prod / "walkforward_gate.json"
    gate.write_text("old gate", encoding="utf-8")
    existing_status = prod / "walkforward_production_status.json"
    existing_status.write_text('{"status":"completed"}', encoding="utf-8")
    result, gate_dir = _run(
        tmp_path, ready_present=1, gate_present=1, status_present=1,
        status_value=status, gate_target=str(gate),
        promote_py=str(_write_fake_promote(tmp_path, exit_code=0)),
    )
    assert result.returncode == 3
    assert gate.read_text(encoding="utf-8") == "old gate"
    assert existing_status.read_text(encoding="utf-8") == '{"status":"completed"}'
    assert not (gate_dir / "promote_result.txt").exists()
    assert not (gate_dir / "runner.walkforward_gate.json").exists()
    assert _result_env(gate_dir)["verdict"] == "NO_RESULT"


@pytest.mark.parametrize("override", [False, True])
def test_runner_fetch_uses_configured_status_path_priority(tmp_path: Path, override: bool) -> None:
    gate = tmp_path / "prod" / "walkforward_gate.json"
    configured = tmp_path / "runtime" / "status.json"
    explicit = tmp_path / "override" / "status.json"
    _, env = _fake_bin(tmp_path, status_present=1, status_value="blocked_evidence", gate_target=str(gate))
    env["AQSP_WALKFORWARD_PRODUCTION_STATUS"] = str(configured)
    if override:
        env["AQSP_WALKFORWARD_STATUS_TARGET"] = str(explicit)
    else:
        env.pop("AQSP_WALKFORWARD_STATUS_TARGET", None)
    result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, cwd=PROJECT_ROOT)
    assert result.returncode == 3
    target = explicit if override else configured
    assert json.loads(target.read_text())["status"] == "blocked_evidence"
    assert not gate.with_name("walkforward_production_status.json").exists()
    if override:
        assert not configured.exists()


@pytest.mark.parametrize("failure", ["FAKE_GATE_DISAPPEARED", "FAKE_GATE_RSYNC_FAIL"])
def test_runner_fetch_never_promotes_old_gate_when_current_download_fails(
    tmp_path: Path, failure: str,
) -> None:
    prod = tmp_path / "prod"
    prod.mkdir()
    gate = prod / "walkforward_gate.json"
    gate.write_text("previous production gate", encoding="utf-8")
    status = prod / "walkforward_production_status.json"
    status.write_text('{"status":"completed","run":"previous"}', encoding="utf-8")
    gate_dir = tmp_path / "gate_run"
    gate_dir.mkdir()
    old_fetched = gate_dir / "runner.walkforward_gate.json"
    old_fetched.write_text("previous fetched gate", encoding="utf-8")
    promoter = _write_fake_promote(tmp_path, exit_code=0)
    _, env = _fake_bin(
        tmp_path, ready_present=1, gate_present=1, status_present=1,
        status_value="completed", gate_target=str(gate), promote_py=str(promoter),
    )
    env[failure] = "1"
    result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, cwd=PROJECT_ROOT)
    assert result.returncode != 0
    assert _result_env(gate_dir)["status"] != "ok"
    assert not (gate_dir / "promote_result.txt").exists()
    assert gate.read_text(encoding="utf-8") == "previous production gate"
    assert status.read_text(encoding="utf-8") == '{"status":"completed","run":"previous"}'
    assert old_fetched.read_text(encoding="utf-8") == "previous fetched gate"


def test_runner_fetch_promoter_reads_current_staged_gate(tmp_path: Path) -> None:
    gate_dir = tmp_path / "gate_run"
    gate_dir.mkdir()
    (gate_dir / "runner.walkforward_gate.json").write_text("old", encoding="utf-8")
    promoter = tmp_path / "verify_promoter"
    promoter.write_text(
        '#!/usr/bin/env bash\n'
        '[[ "$3" == *"/.runner-fetch."*"/walkforward_gate.json" ]] || exit 9\n'
        '[[ "$(cat "$3")" == stub ]] || exit 10\n'
        'echo verified-staged-gate\n',
        encoding="utf-8",
    )
    promoter.chmod(0o755)
    result, _ = _run(
        tmp_path, ready_present=1, gate_present=1, status_present=1,
        status_value="completed", promote_py=str(promoter),
        gate_target=str(tmp_path / "prod" / "walkforward_gate.json"),
    )
    assert result.returncode == 0, result.stderr
    assert "verified-staged-gate" in (gate_dir / "promote_result.txt").read_text()
    assert not list(gate_dir.glob(".runner-fetch.*"))
