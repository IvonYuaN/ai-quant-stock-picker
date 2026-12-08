"""`scripts/monitor/alert_push_channel.py` 契约测试（#728）。

这个脚本存在的理由：11-25 起推送通道（当时是企业微信机器人）权限过期，
连续 8 个交易日、18 次推送全部失败，**没有人发现**。原因不是「没记录」，而是：
  · `push_health.json` 跨天重置 ⇒ 每天看都只是「今天失败 2 次」；
  · 告警渠道就是坏的那个 ⇒ 自报警是死循环。

所以这里锁三件事：
1. **三态可区分**：台账不存在 / 未达阈值 / 连续失败 —— 输出必须不同，
   且「没有台账」绝不能打印成「一切正常」。
2. 判定口径与 runner 侧 `failure_streak()` **完全一致**（同一天多次失败算一天）。
3. 真到了阈值必须走**备用通道**（`aqsp.notification_runtime`），而不是主通道。
"""
from __future__ import annotations

import importlib.util
import json
import os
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


@pytest.fixture(autouse=True)
def _isolate_dotenv(tmp_path, monkeypatch):
    """默认把所有用例的 `.env` 指到一个不存在的文件。

    🔴 为什么必须 autouse：`main()` 走到发送分支时会调 `_load_dotenv_if_needed()`，
    而它**直接写 `os.environ`**。若 `AQSP_ENV_FILE` 未设，它会去读**仓库根目录的
    真 `.env`** —— 于是 `AQSP_SOURCE=tdx_vipdoc` 之类的值被灌进 `os.environ`，
    泄漏给后续所有测试文件（12-08 实测：`test_settings.py::test_default_values`
    因此报 `- sqlite_db + tdx_vipdoc`，单独跑却是绿的）。

    需要真 `.env` 的用例自己 `monkeypatch.setenv("AQSP_ENV_FILE", ...)` 覆盖即可。
    """
    monkeypatch.setenv("AQSP_ENV_FILE", str(tmp_path / "no-dotenv-here.env"))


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


def test_markdown_explains_legacy_850003_is_from_removed_channel(mod):
    """光说「推送坏了」等于没说 —— 必须带「怎么修」。

    🔴 850003 是**已移除**的企微机器人通道的错误码（2026-12-08 起推送改走
    Server酱）。台账里还可能留着这条历史，所以文案不能装作它不存在，
    但也**不能**再让人去点早已失效的重新授权链接 —— 那是把人引到死路。
    """
    md = mod.build_markdown({
        "known": True, "last_ok_date": "2026-11-24",
        "fail_days": ["2026-11-25", "2026-11-26"],
        "consecutive_fail_days": 2,
        "last_error": "send rc=1 ｜ errcode=850003", "errcode": 850003,
    }, threshold=2)
    assert "`850003`" in md, "错误码值必须在正文里"
    # 只检查「错误码」那一行：正文里的「最近错误」代码块是台账**原文**，
    # 必须原样保留（那里出现 errcode=850003 是对的，它就是旧通道的原始报错）。
    code_lines = [ln for ln in md.splitlines() if ln.startswith("- 错误码：")]
    assert code_lines, "没有印错误码行"
    assert code_lines[0] == "- 错误码：`850003`", code_lines[0]
    assert "连续失败 2 个交易日" in md
    assert "已移除" in md, "必须说明这条通道已经不在了"
    assert "authorizationList" not in md, "别再指向早已失效的重新授权链接"
    assert "SERVERCHAN_SENDKEY" in md, "要给出当前通道的排查方向"


def test_markdown_gives_generic_steps_for_other_errors(mod):
    md = mod.build_markdown({
        "known": True, "last_ok_date": None, "fail_days": ["2026-11-25"],
        "consecutive_fail_days": 1, "last_error": "timeout", "errcode": None,
    }, threshold=1)
    assert "--health" in md
    assert "authorizationList" not in md
    assert "SERVERCHAN_SENDKEY" in md, "通用排查步骤必须指向当前通道"


def test_markdown_has_no_wecom_instructions(mod):
    """守卫：告警正文里不许再出现企微操作指令（2026-12-08 已彻底移除）。"""
    md = mod.build_markdown({
        "known": True, "last_ok_date": None, "fail_days": ["2026-11-25"],
        "consecutive_fail_days": 3, "last_error": "boom", "errcode": None,
    }, threshold=2)
    assert "wecom-cli" not in md, "还在让人去敲 wecom-cli"
    assert "work.weixin.qq.com" not in md, "还指向企微后台"


def test_alert_goes_through_backup_channel(mod, tmp_path, monkeypatch, capsys):
    """🔴 主通道就是坏的那个，告警必须走 `aqsp.notification_runtime`（备用通道）。"""
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))
    # 🔴 必须给一条**真的配好的**通道：脚本在「零通道」时会直接 return 1
    # （见 test_no_backup_channel_returns_nonzero），那是刻意设计的。
    # 不给凭证的话，这条测试测的就不是「走备用通道」，而是被那道闸门拦下。
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "dummy")

    sent: list[dict] = []

    def _fake_dispatch(md, **kw):
        sent.append({"md": md, **kw})

        class _R:
            ok = True
            channel = "serverchan"
            detail = "HTTP 200"
        return [_R()]

    import aqsp.notification_runtime as nr
    monkeypatch.setattr(nr, "dispatch_notification_once", _fake_dispatch)

    assert mod.main([]) == 0
    assert sent, "没有走备用通道发送"
    assert "`850003`" in sent[0]["md"]
    assert sent[0]["kind"] == "push_channel_down_2d", "kind 未带 streak 天数"


def test_all_channels_failing_returns_nonzero(mod, tmp_path, monkeypatch):
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))

    def _fake_dispatch(md, **kw):
        class _R:
            ok = False
            channel = "serverchan"
            detail = "HTTP 500"
        return [_R()]

    import aqsp.notification_runtime as nr
    monkeypatch.setattr(nr, "dispatch_notification_once", _fake_dispatch)
    assert mod.main([]) == 1, "告警没送达却报了成功"


def test_script_is_executable_and_has_shebang() -> None:
    assert SCRIPT.exists()
    first = SCRIPT.read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("#!"), "缺少 shebang"


# ── .env 自加载（prod 实测：不加载就一条通道都没有） ──


def test_dotenv_is_loaded_for_unset_keys(mod, tmp_path, monkeypatch):
    """`notifier` 只读 `os.environ`，凭证却在 `.env` 里。

    实测 prod：未加载时 `configured_notification_channels()` 返回 `()`，
    加载后才是 `('serverchan',)`。不自己加载 = 告警静默发不出去。

    🔴 `_load_dotenv_if_needed()` 是**直接写 `os.environ`**（这就是它的职责），
    而 `monkeypatch.setenv` 只会回滚它**自己设过**的键。被脚本顺手写进去的
    `SERVERCHAN_SENDKEY` 会**泄漏到后续所有测试**。12-08 实测：泄漏后
    `test_all_notifiers` 的 fallback 用例整片变红 —— 因为
    `_has_configured_summary_channels()` 突然为真，fallback 分支被跳过。

    解法就是先 `delenv` 一次：monkeypatch 会记下「原本不存在」，撤销时把它删掉，
    于是脚本写进去的值也被回收。
    """
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "SERVERCHAN_SENDKEY=abc123\n"
        'QUOTED="v with space"\n'
        "EMPTY=\n"
        "no_equals_here\n",
        encoding="utf-8")
    monkeypatch.setenv("AQSP_ENV_FILE", str(env_file))
    leaked = ("SERVERCHAN_SENDKEY", "QUOTED", "EMPTY")
    for key in leaked:
        monkeypatch.delenv(key, raising=False)
    # 🔴 `monkeypatch.delenv` 不够：它记的是「原本不存在」，而撤销只在
    # **键仍存在**时把它删掉 —— 实测 12-08 依然泄漏。必须显式回收。
    try:
        mod._load_dotenv_if_needed()
        assert os.environ["SERVERCHAN_SENDKEY"] == "abc123"
        assert os.environ["QUOTED"] == "v with space"
    finally:
        for key in leaked:
            os.environ.pop(key, None)


def test_dotenv_does_not_override_existing_env(mod, tmp_path, monkeypatch):
    """调用方显式导出的值优先 —— 否则测试/临时覆盖会被 .env 悄悄改回去。"""
    env_file = tmp_path / ".env"
    env_file.write_text("SERVERCHAN_SENDKEY=from_file\n", encoding="utf-8")
    monkeypatch.setenv("AQSP_ENV_FILE", str(env_file))
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "from_shell")

    mod._load_dotenv_if_needed()
    import os
    assert os.environ["SERVERCHAN_SENDKEY"] == "from_shell"


def test_missing_dotenv_is_not_fatal(mod, tmp_path, monkeypatch):
    monkeypatch.setenv("AQSP_ENV_FILE", str(tmp_path / "nope.env"))
    mod._load_dotenv_if_needed()      # 不应抛


# ── 「没有备用通道」必须报失败，不能假装无需告警 ──


def test_no_backup_channel_returns_nonzero(mod, tmp_path, monkeypatch, capsys):
    """🔴 主通道挂了 + 备用通道没配 ⇒ 必须返回 1。

    若这里返回 0，最坏情况是：一条告警都没发出去，而 cron 日志写着「成功」，
    老大以为「没有告警就说明没事」—— 正是 #728 要消灭的静默失败。
    """
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))
    # 没有任何通道凭证
    for k in ("SERVERCHAN_SENDKEY", "WECHAT_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN",
              "TELEGRAM_CHAT_ID", "BARK_URL", "PUSHPLUS_TOKEN", "FEISHU_WEBHOOK_URL",
              "DINGTALK_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "SLACK_WEBHOOK_URL",
              "GENERIC_WEBHOOK_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AQSP_ENV_FILE", str(tmp_path / "no-such.env"))

    rc = mod.main([])
    err = capsys.readouterr().err
    assert rc == 1, "没有备用通道却报了成功"
    assert "没有任何备用通道配置" in err
    assert "不等于" in err, "必须说明「发不出去」不等于「无需告警」"


def test_duplicate_alert_is_not_a_failure(mod, tmp_path, monkeypatch, capsys):
    """今天已用同样 streak 告警过 ⇒ 去重拦下，这是正常，不是失败。"""
    log = tmp_path / "push_failures.jsonl"
    _write(log, [("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    monkeypatch.setenv("AQSP_PUSH_FAIL_LOG", str(log))
    monkeypatch.setenv("AQSP_NOTIFY_STATE_PATH", str(tmp_path / "notify_state.json"))
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "dummy")

    import aqsp.notification_runtime as nr
    monkeypatch.setattr(nr, "dispatch_notification_once", lambda md, **kw: [])

    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "跳过重发" in out
