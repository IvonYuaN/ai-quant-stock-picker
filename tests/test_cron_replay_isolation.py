"""`#737–739` 日更/回流/告警隔离回放（C 线）。

全程在 tmp_path + 假 ssh 中进行：不 ssh、不改生产、不发通知、不碰真实日志。
把「失败、失明、恢复、去重」串成一条生产者→消费者链路，防止单调测各自通过
但接起来仍然静默漏报。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FETCH_SCRIPT = PROJECT_ROOT / "scripts" / "data" / "fetch_cron_logs.sh"

sys.path.insert(0, str(PROJECT_ROOT / "scripts" / "monitor"))
import check_cron_failures as watch_cli  # noqa: E402
from aqsp.monitor.cron_failure_watch import (  # noqa: E402
    STATUS_FAILING,
    STATUS_OK,
    STATUS_STALE,
    STATUS_UNKNOWN,
    check_jobs,
)

_FAKE_SSH = r"""#!/usr/bin/env bash
last="${@: -1}"
if [ "${FAKE_SSH_FAIL:-0}" = "1" ]; then
  echo "ssh: Connection refused" >&2
  exit 255
fi
case "$last" in
  true) exit 0 ;;
  *"tail -n "*)
    f="${last##* }"
    f="${f//\'/}"
    for miss in ${FAKE_FAIL_FILES:-}; do
      case "$f" in */"${miss}") exit 1 ;; esac
    done
    local_f="${FAKE_REMOTE_DIR}/${f##*/}"
    if [ ! -f "$local_f" ]; then exit 1; fi
    if [ -n "${FAKE_MTIME:-}" ]; then
      printf '__AQSP_MTIME__=%s\n' "${FAKE_MTIME}"
    fi
    tail -n "${TAIL_LINES:-400}" "$local_f"
    exit 0
    ;;
esac
exit 0
"""

LOG_NAMES = [Path(p).name for _, p, _ in watch_cli.DEFAULT_RUNNER_JOBS]
OK_TEXT = "DB 最新可记录: 2026-12-24（T）\n累积: n=146, t=5.31\n"
FAIL_TEXT = (
    "DB 最新可记录: 2026-12-24（T）\n"
    "/opt/aqsp-runner/venv/bin/python: can't open file '/x/y.py': "
    "[Errno 2] No such file or directory\n"
)
BLIND_TEXT = "DB 最新可记录: 2026-12-24（T）\nbrand new output format, no marker\n"


class Replay:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.remote = tmp_path / "remote"
        self.dest = tmp_path / "cron_logs"
        bindir = tmp_path / "bin"
        self.remote.mkdir()
        self.dest.mkdir()
        bindir.mkdir()
        fake = bindir / "ssh"
        fake.write_text(_FAKE_SSH, encoding="utf-8")
        fake.chmod(0o755)
        self.monkeypatch = monkeypatch
        monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
        monkeypatch.setenv("DEST_DIR", str(self.dest))
        monkeypatch.setenv("FAKE_REMOTE_DIR", str(self.remote))
        monkeypatch.setenv("AQSP_CRON_LOG_ROOT", str(self.dest))
        self.set_all(OK_TEXT)

    def set_all(self, text: str) -> None:
        for name in LOG_NAMES:
            (self.remote / name).write_text(text, encoding="utf-8")

    def set_one(self, name: str, text: str) -> None:
        (self.remote / name).write_text(text, encoding="utf-8")

    def fetch(self, *, mtime: str = "", fail_files: str = "",
              ssh_fail: str = "0") -> subprocess.CompletedProcess:
        self.monkeypatch.setenv("FAKE_MTIME", mtime)
        self.monkeypatch.setenv("FAKE_FAIL_FILES", fail_files)
        self.monkeypatch.setenv("FAKE_SSH_FAIL", ssh_fail)
        return subprocess.run(
            ["bash", str(FETCH_SCRIPT)], capture_output=True, text=True, timeout=60
        )

    def verdicts(self):
        from aqsp.core.time import now_shanghai

        return check_jobs(watch_cli._default_jobs(), now_shanghai())


def test_replay_stopped_remote_is_stale_not_refreshed_healthy(tmp_path, monkeypatch):
    """远端 100h 未更新，今天照拉 ⇒ 必须 stale，不得被拉取时间刷成 ok。"""
    rp = Replay(tmp_path, monkeypatch)
    r = rp.fetch(mtime="1700000000")
    assert r.returncode == 0, r.stderr
    counts = {v.label: v.status for v in rp.verdicts()}
    assert counts["exclusion_h10"] == STATUS_STALE, counts
    assert counts["data_update_3y"] == STATUS_STALE, counts


def test_replay_fetch_interruption_does_not_hide_old_success(tmp_path, monkeypatch):
    """远端已失败但该文件回流中断 ⇒ unknown 并告警，旧成功不得掩盖。"""
    rp = Replay(tmp_path, monkeypatch)
    rp.fetch()
    rp.set_one("exclusion_sleeve_h10.log", FAIL_TEXT)
    r = rp.fetch(fail_files="exclusion_sleeve_h10.log")
    assert r.returncode == 0, r.stderr
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_UNKNOWN
    assert v.needs_alert
    assert "ssh tail failed" in v.reason


def test_replay_trailing_failure_then_recovery(tmp_path, monkeypatch):
    """最后一轮失败 → failing；远端恢复 → ok（不带历史失败残留）。"""
    rp = Replay(tmp_path, monkeypatch)
    rp.fetch()
    rp.set_one("exclusion_sleeve_h10.log", OK_TEXT + FAIL_TEXT)
    assert rp.fetch().returncode == 0
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_FAILING
    assert "can't open file" in v.excerpt

    rp.set_one("exclusion_sleeve_h10.log", OK_TEXT + "累积: n=147, t=5.40\n")
    assert rp.fetch().returncode == 0
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_OK
    assert not v.needs_alert


def test_replay_output_format_change_is_blindness_not_ok(tmp_path, monkeypatch):
    """输出格式变更、无成功标记 ⇒ unknown（默认清单对 exclusion 已声明 marker）。"""
    rp = Replay(tmp_path, monkeypatch)
    rp.fetch()
    rp.set_one("exclusion_sleeve_h10.log", BLIND_TEXT)
    assert rp.fetch().returncode == 0
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_UNKNOWN
    assert v.needs_alert


def test_replay_unreachable_runner_marks_every_job_unknown(tmp_path, monkeypatch):
    """连不上 runner 时旧副本保留，但所有任务判 unknown，不假报正常。"""
    rp = Replay(tmp_path, monkeypatch)
    rp.fetch()
    r = rp.fetch(ssh_fail="1")
    assert r.returncode == 1
    assert {v.status for v in rp.verdicts()} == {STATUS_UNKNOWN}


def test_replay_long_stop_escalates_to_alert(tmp_path, monkeypatch):
    """🔴 停跑 100 小时（4 天）无人知道：判 stale 且必须升级为告警。"""
    rp = Replay(tmp_path, monkeypatch)
    old = str(int(time.time()) - 100 * 3600)
    r = rp.fetch(mtime=old)
    assert r.returncode == 0, r.stderr
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_STALE
    assert v.needs_alert, "停跑超过阈值仍不告警 = 数据链断了几天没人知道"


def test_replay_weekend_gap_does_not_alert(tmp_path, monkeypatch):
    """周末不跑（约 60h）不得刷屏告警。"""
    rp = Replay(tmp_path, monkeypatch)
    weekend = str(int(time.time()) - 60 * 3600)
    r = rp.fetch(mtime=weekend)
    assert r.returncode == 0, r.stderr
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_STALE
    assert not v.needs_alert, "周末间隔不应升级为告警"


def test_replay_recovery_after_stop_clears_alert(tmp_path, monkeypatch):
    """恢复运行后回到 ok，告警自动解除。"""
    rp = Replay(tmp_path, monkeypatch)
    rp.fetch(mtime=str(int(time.time()) - 100 * 3600))
    assert {x.label: x for x in rp.verdicts()}["exclusion_h10"].needs_alert
    rp.fetch(mtime=str(int(time.time())))
    v = {x.label: x for x in rp.verdicts()}["exclusion_h10"]
    assert v.status == STATUS_OK
    assert not v.needs_alert


def test_notification_kind_distinguishes_failure_sets_without_truncation():
    """🔴 长任务清单下尾部新增故障不得因 120 字符截断而复用旧 kind（静默吞告警）。

    旧实现把有序签名拼串后截到 120 字符：20 个失败任务时前 120 字符全部来自
    排在最前的任务，末尾新增的第 21 个故障完全落在截断之外 ⇒ kind 不变 ⇒
    `reserve_notification` 判重复并把新告警吞掉。本用例正是为抓这一缺陷构造。
    """
    from aqsp.monitor.cron_failure_watch import JobVerdict

    base = [
        JobVerdict(
            label=f"job_{i:02d}",
            status=STATUS_FAILING,
            log_path=f"/tmp/job_{i:02d}.log",
            failures=[r"can't open file"],
        )
        for i in range(20)
    ]
    kind_base = watch_cli.notification_kind(base)
    assert kind_base == watch_cli.notification_kind(base), "同一集合必须稳定去重"

    extended = base + [
        JobVerdict(
            label="zz_tail",
            status=STATUS_UNKNOWN,
            log_path="/tmp/zz_tail.log",
            failures=["fetch:runner unreachable"],
        )
    ]
    assert watch_cli.notification_kind(extended) != kind_base, (
        "尾部新增故障必须换 kind，否则新告警被去重吞掉"
    )
