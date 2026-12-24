"""`cron_failure_watch` 的判定测试（#740）。

核心场景全部来自 2026-12-01~12-09 的真实日志形态，不是编的：

· `exclusion_sleeve_h10.log` 8 行：前 3 行成功（12-07 之前）、第 4–5 行是
  硬编码 sha 的 `can't open file`、第 6–8 行是修复后的成功。**整文件 grep 永远命中**，
  只有按轮次切分才判得对。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


from aqsp.monitor.cron_failure_watch import (
    STATUS_FAILING,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_STALE,
    STATUS_UNKNOWN,
    CronJob,
    build_markdown,
    check_job,
    check_jobs,
    split_runs,
    summarize,
)

# 真实日志形态：12-07 报错夹在两次成功之间
MIXED_LOG = """DB 最新可记录: 2026-11-19（T），T+H=2026-12-03
2026-11-19: basket=+4.0239%  floor=+4.3209%  excess=-0.2970%  (n_kept=3699/4522)
累积: n=147, mean=+0.1315%, t=4.96, 年化=+3.31%
/opt/aqsp-runner/venv/bin/python: can't open file '/opt/aqsp-runner/releases/fc54fea720ffbece11a8b0b23352adf2e2bf1265/research/exclusion_paper_sleeve_h10.py': [Errno 2] No such file or directory
/opt/aqsp-runner/venv/bin/python: can't open file '/opt/aqsp-runner/releases/fc54fea720ffbece11a8b0b23352adf2e2bf1265/research/exclusion_paper_sleeve_h10.py': [Errno 2] No such file or directory
DB 最新可记录: 2026-11-24（T），T+H=2026-12-08
2026-11-24: basket=+5.2562%  floor=+4.8132%  excess=+0.4430%  (n_kept=3637/4365)
累积: n=146, basket=+0.5965%/年化+15.03%/t=1.21, excess=+0.1400%/t=5.31
"""


def _write(tmp_path: Path, name: str, text: str, age_hours: float = 1.0) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    ts = (datetime.now().timestamp()) - age_hours * 3600
    os.utime(p, (ts, ts))
    return p


def _now() -> datetime:
    return datetime.now()


def test_last_run_is_ok_when_old_errors_are_followed_by_success(tmp_path):
    """🔴 本模块存在的理由：历史报错行不能让今天判成失败。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=2)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    assert v.status == STATUS_OK, v.reason
    assert v.run_count >= 2
    assert v.failures == []


def test_trailing_error_without_success_marker_is_failing(tmp_path):
    """最新一轮还没出成功标记就报错 ⇒ 正在失败。"""
    text = "累积: n=147\n/opt/aqsp-runner/venv/bin/python: can't open file '/x/y.py': [Errno 2] No such file or directory\n"
    p = _write(tmp_path, "h10.log", text, age_hours=1)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    assert v.status == STATUS_FAILING
    assert any("can't open file" in f for f in v.failures)
    assert "can't open file" in v.excerpt


def test_traceback_in_last_run_is_failing(tmp_path):
    text = "累积: n=1\nTraceback (most recent call last):\n  File \"a.py\", line 1\nValueError: boom\n"
    p = _write(tmp_path, "x.log", text, age_hours=1)
    v = check_job(CronJob("x", p, max_age_hours=26), _now())
    assert v.status == STATUS_FAILING
    assert "Traceback \\(most recent call last\\)" in v.failures


def test_missing_log_is_missing_not_ok(tmp_path):
    """日志不存在绝不能被当成正常 —— 这正是 #650–#692 那条主线。"""
    v = check_job(CronJob("nope", tmp_path / "absent.log", max_age_hours=26), _now())
    assert v.status == STATUS_MISSING
    assert not v.needs_alert


def test_stale_takes_priority_over_failing(tmp_path):
    """停跑比「上一轮失败」更根本：任务都没在跑，讨论上轮失败没意义。"""
    p = _write(tmp_path, "s.log", MIXED_LOG, age_hours=100)
    v = check_job(CronJob("s", p, max_age_hours=26), _now())
    assert v.status == STATUS_STALE


def test_expect_success_marker_without_any_marker_is_unknown(tmp_path):
    """声明了「每轮该有成功标记」但最近一轮既无成功也无失败 ⇒ 检测器失明。"""
    p = _write(tmp_path, "u.log", "something entirely new format\n", age_hours=1)
    v = check_job(
        CronJob("u", p, max_age_hours=26, expect_success_marker=True), _now()
    )
    assert v.status == STATUS_UNKNOWN
    assert v.needs_alert  # 失明本身要告警


def test_split_runs_without_any_marker_is_one_run():
    """没有任何开头/收尾标记时整段算一轮 —— 并让调用方看到 run_count==1，
    从而知道「这次判定只基于整段」，不是基于某一轮。"""
    text = "a\nb\nc\n"
    runs = split_runs(text, success_patterns=(), start_patterns=())
    assert len(runs) == 1
    assert len(runs[0]) == 3


def test_split_runs_groups_timestamped_block_into_one_run():
    """时间戳是**轮内行**特征，不是轮次边界。把每行时间戳当边界会让最后一轮
    只剩最后一行 —— 前面几行的失败全部看不见。"""
    text = (
        "[2026-12-09 08:00:01] start\n"
        "[2026-12-09 08:01:00] can't open file '/x.py'\n"
        "[2026-12-09 08:05:02] done\n"
    )
    runs = split_runs(text, success_patterns=(r"\] done$",))
    assert len(runs) == 1
    assert len(runs[0]) == 3
    assert any("can't open file" in line for line in runs[-1])


def test_split_runs_does_not_hide_failure_when_success_line_follows(tmp_path):
    """🔴 回归：`累积:` 与失败行同属一轮。第一版把它当轮次终点，
    于是「失败 + 紧邻成功行」被拆成两轮，最后一轮是成功 ⇒ 失败被藏起来。"""
    text = "累积: n=147\ncan't open file '/x.py': [Errno 2] No such file or directory\n累积: n=148\n"
    runs = split_runs(text)
    last = runs[-1]
    assert any("can't open file" in line for line in last), (
        "失败行必须落在最后一轮里，否则检测器会静默漏报"
    )


def test_split_runs_empty_text_returns_no_runs():
    assert split_runs("") == []
    assert split_runs("   \n\n") == []


def test_summarize_includes_all_status_keys():
    """缺任何一个状态键，调用方都会把「没统计到」当成「没有」。"""
    s = summarize([])
    for key in (STATUS_OK, STATUS_FAILING, STATUS_STALE, STATUS_MISSING, STATUS_UNKNOWN):
        assert key in s
        assert s[key] == 0


def test_summarize_counts_mixed_verdicts(tmp_path):
    ok = _write(tmp_path, "ok.log", MIXED_LOG, age_hours=1)
    bad = _write(tmp_path, "bad.log", "累积: x\nModuleNotFoundError: No module named 'y'\n", age_hours=1)
    jobs = [
        CronJob("ok", ok, max_age_hours=26),
        CronJob("bad", bad, max_age_hours=26),
        CronJob("gone", tmp_path / "gone.log", max_age_hours=26),
    ]
    s = summarize(check_jobs(jobs, _now()))
    assert s[STATUS_OK] == 1
    assert s[STATUS_FAILING] == 1
    assert s[STATUS_MISSING] == 1


def test_build_markdown_mentions_job_and_fix_hint(tmp_path):
    bad = _write(tmp_path, "bad.log", "累积: x\ncan't open file '/a/b.py': [Errno 2] No such file or directory\n", age_hours=1)
    v = check_job(CronJob("exclusion_h10", bad, max_age_hours=26), _now())
    md = build_markdown([v], threshold_hours=0.0)
    assert "exclusion_h10" in md
    assert "can't open file" in md
    # 光说坏了没用，必须带怎么修
    assert "aqsp-scheduler-current" in md


def test_empty_log_file_is_not_treated_as_ok(tmp_path):
    """空文件：存在但无内容 ⇒ 无失败特征也无成功标记。不声明 marker 时判 ok，
    但 `run_count` 必须是 0，调用方据此能看出「其实没跑」。"""
    p = _write(tmp_path, "e.log", "", age_hours=1)
    v = check_job(CronJob("e", p, max_age_hours=26), _now())
    assert v.run_count == 0
    assert v.status == STATUS_OK


# ---------------------------------------------------------------------------
# C 线：回流状态先于旧日志副本判定
# ---------------------------------------------------------------------------


def _write_state(tmp_path: Path, name: str, payload: dict) -> Path:
    state = tmp_path / ".fetch_state" / (name + ".json")
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(payload), encoding="utf-8")
    return state


def test_failed_fetch_state_hides_old_success_and_alerts(tmp_path):
    """🔴 回流中断时，上次成功拉到的旧副本不能让检测器判 ok。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=1)
    state = _write_state(tmp_path, "h10.log", {
        "ok": False, "fetched_at_epoch": _now().timestamp(),
        "remote_mtime": None, "reason": "runner unreachable",
    })
    v = check_job(
        CronJob("exclusion_h10", p, max_age_hours=26,
                expect_success_marker=True, fetch_state_path=state),
        _now(),
    )
    assert v.status == STATUS_UNKNOWN
    assert v.needs_alert
    assert "runner unreachable" in v.reason
    assert "fetch:runner unreachable" in v.signature()


def test_fresh_ok_fetch_state_allows_reading_log(tmp_path):
    """回流正常且新鲜 ⇒ 按日志内容判定（恢复后回到 ok）。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=1)
    state = _write_state(tmp_path, "h10.log", {
        "ok": True, "fetched_at_epoch": _now().timestamp(),
        "remote_mtime": None, "reason": "ok",
    })
    v = check_job(
        CronJob("exclusion_h10", p, max_age_hours=26,
                expect_success_marker=True, fetch_state_path=state),
        _now(),
    )
    assert v.status == STATUS_OK
    assert not v.needs_alert


def test_stale_fetch_state_is_unknown_not_ok(tmp_path):
    """回流本身停跑：状态虽 ok=true，但已超期 ⇒ 旧副本不可信。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=1)
    state = _write_state(tmp_path, "h10.log", {
        "ok": True, "fetched_at_epoch": _now().timestamp() - 100 * 3600,
        "remote_mtime": None, "reason": "ok",
    })
    v = check_job(
        CronJob("exclusion_h10", p, max_age_hours=26, fetch_state_path=state),
        _now(),
    )
    assert v.status == STATUS_UNKNOWN
    assert v.needs_alert
    assert "fetch:stale" in v.failures


def test_corrupt_fetch_state_fails_closed(tmp_path):
    """状态文件损坏时 fail-closed 到 unknown，不退回旧副本判 ok。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=1)
    state = _write_state(tmp_path, "h10.log", {})
    state.write_text("{not-json", encoding="utf-8")
    v = check_job(
        CronJob("exclusion_h10", p, max_age_hours=26, fetch_state_path=state),
        _now(),
    )
    assert v.status == STATUS_UNKNOWN
    assert "fetch:invalid_state" in v.failures


# ---------------------------------------------------------------------------
# C 线：停跑（stale）分级 —— 周末不刷屏，真停跑要告警
# ---------------------------------------------------------------------------


def test_stale_within_escalation_window_does_not_alert(tmp_path):
    """🔴 周末不跑必然超期（周五跑完 → 周一上午约 60h）⇒ 不能就告警。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=60)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    assert v.status == STATUS_STALE
    assert not v.stale_alert
    assert not v.needs_alert


def test_stale_beyond_escalation_window_alerts(tmp_path):
    """停跑超过 72h ＝ 数据链断了几天没人知道 ⇒ 必须升级为告警。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=100)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    assert v.status == STATUS_STALE
    assert v.stale_alert
    assert v.needs_alert
    assert "停跑线" in v.reason


def test_escalated_stale_appears_in_alert_markdown(tmp_path):
    """升级后的停跑必须进告警正文，而不是只躺在「停跑/缺失」附注里。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=100)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    md = build_markdown([v], threshold_hours=0.0)
    assert "## exclusion_h10 —— stale" in md
    assert "停跑线" in md
    assert "crontab" in md


def test_non_escalated_stale_stays_out_of_alert_section(tmp_path):
    """未升级的停跑只作展示，不进告警明细（否则周末刷屏）。"""
    p = _write(tmp_path, "h10.log", MIXED_LOG, age_hours=40)
    v = check_job(CronJob("exclusion_h10", p, max_age_hours=26), _now())
    md = build_markdown([v], threshold_hours=0.0)
    assert "## exclusion_h10 —— stale" not in md
    assert "停跑 / 缺失" in md
