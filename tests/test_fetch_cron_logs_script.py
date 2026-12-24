"""`fetch_cron_logs.sh` 的回流契约测试（#740）。

这个脚本只做一件事：把 runner 上 8 个定时任务日志的**尾部**拉到 prod 本地，
交给 `check_cron_failures.py` 判定。所以测试只守三条不变量：

1. **拉到就覆盖本地**：判定必须基于「最新状态」，不是「上一次拉到的东西」。
2. **单个日志缺失不拖垮整体**：某个任务还没产出日志是正常的，
   不能因此让其余 7 个也拉不到（否则告警会永远看不到真正的失败）。
3. **连不上 runner ⇒ exit 1 且不动本地副本**：保留旧副本比清空更有用。

第 2 条是这里最容易被写错的地方：`set -e` 下 `ssh ... || true` 写漏一个，
整批就断了。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "data" / "fetch_cron_logs.sh"

# 假 ssh：
#   · 首条连通性探测（末参为 "true"）按 FAKE_SSH_FAIL 决定成败；
#   · `test -f ... && tail ...` 按 FAKE_MISSING 名单决定该文件是否存在。
_FAKE_SSH = """#!/usr/bin/env bash
last="${@: -1}"
if [ "${FAKE_SSH_FAIL:-0}" = "1" ]; then
  echo "ssh: connect to host port 31777: Connection refused" >&2
  exit 255
fi
case "$last" in
  true) exit 0 ;;
esac
case "$last" in
  *"tail -n "*)
    for miss in ${FAKE_MISSING:-}; do
      case "$last" in
        *"/${miss}'"*) exit 1 ;;
      esac
    done
    if [ -n "${FAKE_MTIME:-}" ]; then
      printf '__AQSP_MTIME__=%s\n' "${FAKE_MTIME}"
    fi
    echo "line1 for ${last##*/}"
    echo "line2"
    exit 0
    ;;
esac
exit 0
"""


def _setup(tmp_path: Path, *, ssh_fail: str = "0", missing: str = "") -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ssh"
    fake.write_text(_FAKE_SSH, encoding="utf-8")
    fake.chmod(0o755)
    dest = tmp_path / "cron_logs"
    return bin_dir, dest


def _run(tmp_path: Path, bin_dir: Path, dest: Path, *, missing: str = "",
         ssh_fail: str = "0", mtime: str = "") -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["DEST_DIR"] = str(dest)
    env["FAKE_SSH_FAIL"] = ssh_fail
    env["FAKE_MISSING"] = missing
    env["FAKE_MTIME"] = mtime
    return subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True, text=True, env=env, timeout=60,
    )


def test_fetches_all_logs_and_writes_files(tmp_path):
    bin_dir, dest = _setup(tmp_path)
    r = _run(tmp_path, bin_dir, dest)
    assert r.returncode == 0, r.stderr
    written = sorted(p.name for p in dest.glob("*.log"))
    assert len(written) == 8
    assert "exclusion_sleeve_h10.log" in written
    assert "data_update_3y_cron.log" in written
    assert (dest / "exclusion_sleeve_h10.log").read_text(encoding="utf-8").strip()


def test_one_missing_log_does_not_block_the_rest(tmp_path):
    """某个任务还没产出日志是正常的 —— 不能让其余 7 个也拉不到。"""
    bin_dir, dest = _setup(tmp_path)
    r = _run(tmp_path, bin_dir, dest, missing="exclusion_sleeve_h10_low.log")
    assert r.returncode == 0, r.stderr
    written = sorted(p.name for p in dest.glob("*.log"))
    assert len(written) == 7
    assert "exclusion_sleeve_h10_low.log" not in written
    assert not (dest / "exclusion_sleeve_h10_low.log.tmp").exists()


def test_unreachable_runner_returns_1_and_keeps_local_copy(tmp_path):
    bin_dir, dest = _setup(tmp_path)
    dest.mkdir(parents=True, exist_ok=True)
    keep = dest / "exclusion_sleeve_h10.log"
    keep.write_text("OLD CONTENT\n", encoding="utf-8")

    r = _run(tmp_path, bin_dir, dest, ssh_fail="1")
    assert r.returncode == 1
    assert keep.read_text(encoding="utf-8") == "OLD CONTENT\n"


def test_all_logs_missing_returns_2(tmp_path):
    bin_dir, dest = _setup(tmp_path)
    r = _run(tmp_path, bin_dir, dest, missing=" ".join([
        "data_update_3y_cron.log", "ic_diagnosis_cron.log", "exclusion_sleeve.log",
        "exclusion_sleeve_h10.log", "exclusion_sleeve_h10_high.log",
        "exclusion_sleeve_h10_h20.log", "exclusion_sleeve_h10_h30.log",
        "exclusion_sleeve_h10_low.log",
    ]))
    assert r.returncode == 2


def test_no_tmp_files_left_behind(tmp_path):
    bin_dir, dest = _setup(tmp_path)
    _run(tmp_path, bin_dir, dest, missing="ic_diagnosis_cron.log")
    assert not list(dest.glob("*.tmp")), "失败的分支必须清掉 .tmp，否则下次 mv 会覆盖"


# ---------------------------------------------------------------------------
# C 线隔离回放：回流不能把旧成功刷成健康（#737–739 回放暴露的两处失明）
# ---------------------------------------------------------------------------


def _state(dest: Path, name: str) -> dict:
    import json

    return json.loads((dest / ".fetch_state" / (name + ".json")).read_text(encoding="utf-8"))


def test_local_copy_mtime_matches_remote_not_pull_time(tmp_path):
    """🔴 远端 100 小时未更新时，prod 今天拉取不得把 mtime 刷成今天。

    否则 `check_cron_failures.py` 永远 age=0.0h，`stale` 判定完全失明。
    """
    bin_dir, dest = _setup(tmp_path)
    old_epoch = "1700000000"  # 2023-11-14，远早于现在
    r = _run(tmp_path, bin_dir, dest, mtime=old_epoch)
    assert r.returncode == 0, r.stderr
    p = dest / "exclusion_sleeve_h10.log"
    assert abs(p.stat().st_mtime - int(old_epoch)) <= 1, "mtime 应等于远端写入时间"
    assert "__AQSP_MTIME__" not in p.read_text(encoding="utf-8"), "控制行不得混入日志正文"
    st = _state(dest, "exclusion_sleeve_h10.log")
    assert st["ok"] is True
    assert st["remote_mtime"] == int(old_epoch)


def test_single_log_fetch_failure_marks_that_log_only(tmp_path):
    """单个日志回流中断：其余照常拉，但失败的那个必须写 ok=false。"""
    bin_dir, dest = _setup(tmp_path)
    r = _run(tmp_path, bin_dir, dest, missing="exclusion_sleeve_h10.log", mtime="1700000000")
    assert r.returncode == 0, r.stderr
    assert _state(dest, "exclusion_sleeve_h10.log")["ok"] is False
    assert _state(dest, "exclusion_sleeve_h10.log")["reason"] == "ssh tail failed"
    assert _state(dest, "exclusion_sleeve_h10_high.log")["ok"] is True
    assert not (dest / "exclusion_sleeve_h10.log").exists()


def test_unreachable_runner_marks_all_states_failed(tmp_path):
    """连不上 runner 时保留旧日志副本，但所有回流状态必须置 ok=false。"""
    bin_dir, dest = _setup(tmp_path)
    dest.mkdir(parents=True, exist_ok=True)
    keep = dest / "exclusion_sleeve_h10.log"
    keep.write_text("OLD CONTENT\n", encoding="utf-8")
    r = _run(tmp_path, bin_dir, dest, ssh_fail="1")
    assert r.returncode == 1
    assert keep.read_text(encoding="utf-8") == "OLD CONTENT\n"
    for name in [
        "data_update_3y_cron.log", "ic_diagnosis_cron.log", "exclusion_sleeve.log",
        "exclusion_sleeve_h10.log", "exclusion_sleeve_h10_high.log",
        "exclusion_sleeve_h10_h20.log", "exclusion_sleeve_h10_h30.log",
        "exclusion_sleeve_h10_low.log",
    ]:
        assert _state(dest, name)["ok"] is False, name


def test_recovery_clears_failed_fetch_state(tmp_path):
    """回流恢复后状态回到 ok=true，旧失败状态不得残留。"""
    bin_dir, dest = _setup(tmp_path)
    _run(tmp_path, bin_dir, dest, missing="exclusion_sleeve_h10.log")
    assert _state(dest, "exclusion_sleeve_h10.log")["ok"] is False
    r = _run(tmp_path, bin_dir, dest)
    assert r.returncode == 0, r.stderr
    assert _state(dest, "exclusion_sleeve_h10.log")["ok"] is True
