"""`scripts/monitor/alert_push_channel.py` 契约测试（#728）。

这个脚本存在的理由：11-25 起企微机器人权限过期，连续 8 个交易日、18 次推送
全部失败，**没有人发现**。原因不是「没记录」，而是：
  · `push_health.json` 跨天重置 ⇒ 每天看都只是「今天失败 2 次」；
  · 告警渠道（企微机器人）就是坏的那个 ⇒ 自报警是死循环。

所以这里锁三件事：
1. **三态可区分**：台账不存在 / 未达阈值 / 连续失败 —— 输出必须不同，
   且「没有台账」绝不能打印成「一切正常」。
2. 判定口径与 runner 侧 `failure_streak()` **完全一致**（同一天多次失败算一天）。
3. 真到了阈值必须走**备用通道**（`aqsp.notification_runtime`），而不是企微机器人。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "monitor" / "alert_push_channel.py"


def _load():
    spec = importlib.util.spec_from_file_location("alert_push_channel", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def mod():
    return _load()


def _write(path: Path, records: list[tuple[str, bool]]) -> None:
    lines = []
    for d, ok in records:
        rec = {"date": d, "ts": "%s 10:00:00" % d, "ok": ok}
        if not ok:
            rec["error"] = "send rc=1 ｜ errcode=850003 ｜ authorization expired"
            rec["errcode"] = 850003
        lines.append(json.dumps(rec, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── 判定口径 ──


def test_streak_counts_only_after_last_success(mod, tmp_path):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-21", True), ("2026-11-24", True),
                 ("2026-11-25", False), ("2026-11-26", False), ("2026-11-27", False)])
    st = mod.read_streak(log)
    assert st["known"] is True
    assert st["last_ok_date"] == "2026-11-24"
    assert st["consecutive_fail_days"] == 3
    assert st["errcode"] == 850003


def test_streak_same_day_counts_once(mod, tmp_path):
    """一天盘中+收盘各失败一次，仍是 1 天。与 runner 侧 `failure_streak` 同口径。"""
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-25", False)])
    assert mod.read_streak(log)["consecutive_fail_days"] == 1


def test_streak_resets_after_recovery(mod, tmp_path):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-25", False), ("2026-11-26", False), ("2026-11-27", True)])
    st = mod.read_streak(log)
    assert st["consecutive_fail_days"] == 0
    assert st["last_ok_date"] == "2026-11-27"


def test_streak_unknown_when_missing(mod, tmp_path):
    st = mod.read_streak(tmp_path / "nope.jsonl")
    assert st["known"] is False
    assert st["consecutive_fail_days"] == 0


def test_streak_skips_corrupt_lines(mod, tmp_path):
    """坏行不能让整个判定炸掉，也不能被当成失败日。"""
    log = tmp_path / "push_failures.jsonl"
    log.write_text('{broken\n' + json.dumps(
        {"date": "2026-11-24", "ok": True}) + "\n", encoding="utf-8")
    st = mod.read_streak(log)
    assert st["known"] is True
    assert st["consecutive_fail_days"] == 0


def test_streak_matches_runner_side(mod, tmp_path):
    """🔴 两边口径必须一致，否则 prod 告警和 runner 面板会各说各话。"""
    research = PROJECT_ROOT / "research"
    if str(research) not in sys.path:
        sys.path.insert(0, str(research))
    import shortline_cloud as sc  # noqa: E402

    recs = [("2026-11-21", True), ("2026-11-24", True),
            ("2026-11-25", False), ("2026-11-25", False),
            ("2026-11-26", False), ("2026-11-27", True), ("2026-11-28", False)]
    log = tmp_path / "push_failures.jsonl"
    _write(log, recs)

    st_prod = mod.read_streak(log)
    original = sc.FAIL_LOG
    try:
        sc.FAIL_LOG = log
        st_runner = sc.failure_streak()
    finally:
        sc.FAIL_LOG = original

    for key in ("last_ok_date", "fail_days", "consecutive_fail_days", "errcode"):
        assert st_prod[key] == st_runner[key], "口径漂移：%s" % key


# ── 三态输出 ──


def test_missing_log_is_not_reported_as_healthy(mod, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(tmp_path / "nope.jsonl"))
    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "不等于" in out, "「没有台账」被说成了「推送正常」：%s" % out
    assert "不告警" in out


def test_below_threshold_does_not_alert(mod, tmp_path, monkeypatch, capsys):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    assert mod.main(["--threshold", "2"]) == 0
    out = capsys.readouterr().out
    assert "未达阈值" in out


def test_dry_run_prints_but_does_not_send(mod, tmp_path, monkeypatch, capsys):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    assert mod.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out
    assert "连续失败 2 个交易日" in out


# ── 告警内容与通道 ──


def test_markdown_carries_renewal_link_for_850003(mod):
    """光说「推送坏了」等于没说 —— 必须带「怎么修」。"""
    md = mod.build_markdown({
        "known": True, "last_ok_date": "2026-11-24",
        "fail_days": ["2026-11-25", "2026-11-26"],
        "consecutive_fail_days": 2,
        "last_error": "send rc=1 ｜ errcode=850003", "errcode": 850003,
    }, threshold=2)
    assert "errcode=850003" in md
    assert "authorizationList" in md
    assert "连续失败 2 个交易日" in md


def test_markdown_gives_generic_steps_for_other_errors(mod):
    md = mod.build_markdown({
        "known": True, "last_ok_date": None, "fail_days": ["2026-11-25"],
        "consecutive_fail_days": 1, "last_error": "timeout", "errcode": None,
    }, threshold=1)
    assert "--health" in md
    assert "authorizationList" not in md


def test_alert_goes_through_backup_channel(mod, tmp_path, monkeypatch, capsys):
    """🔴 主通道就是坏的那个，告警必须走 `aqsp.notification_runtime`（备用通道）。"""
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))

    sent: list[dict] = []

    def _fake_dispatch(md, **kw):
        sent.append({"md": md, **kw})

        class _R:
            ok = True
        return [_R()]

    import aqsp.notification_runtime as nr
    monkeypatch.setattr(nr, "dispatch_notification_once", _fake_dispatch)

    assert mod.main([]) == 0
    assert sent, "没有走备用通道发送"
    assert "errcode=850003" in sent[0]["md"]
    assert sent[0]["kind"] == "push_channel_down_2d", "kind 未带 streak 天数"


def test_all_channels_failing_returns_nonzero(mod, tmp_path, monkeypatch):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))

    def _fake_dispatch(md, **kw):
        class _R:
            ok = False
        return [_R()]

    import aqsp.notification_runtime as nr
    monkeypatch.setattr(nr, "dispatch_notification_once", _fake_dispatch)
    assert mod.main([]) == 1, "告警没送达却报了成功"


def test_script_is_executable_and_has_shebang() -> None:
    assert SCRIPT.exists()
    first = SCRIPT.read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("#!"), "缺少 shebang"
