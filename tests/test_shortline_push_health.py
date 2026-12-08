"""推送健康状态（`research/shortline_cloud.py`）契约测试。

为什么值得单独测：`#654` 让推荐类推送只推已过门模式之后，「今天 0 次推送」变成常态
（当前 0 个模式过门）。而原来的 `push_health.json` 只有 `ok_count`/`fail_count`，
于是三种完全不同的情况长得一模一样：

    「非盘中」 / 「无新信号」 / 「有成交但模式都不过门」 →  ok_count:0, fail_count:0

老大问「怎么不推了」时，只能去翻 stderr 日志猜。这里锁四件事：
1. 静默**不计入失败** —— 混在一起会让 `fail_count` 失去意义（一天上百次静默 = 上百次"失败"）。
2. 静默原因按**固定枚举**计数，不接受自由文本。
3. 跨天重置要清计数、但**保留结构**（原来直接赋新 dict，新增字段会被漏掉）。
4. `main()` 真的在每个静默出口调用了记录（端到端，不是"源码里出现过"）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

RESEARCH_DIR = Path(__file__).resolve().parents[1] / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import shortline_cloud as sc  # noqa: E402


@pytest.fixture()
def health(tmp_path, monkeypatch):
    path = tmp_path / "push_health.json"
    monkeypatch.setattr(sc, "HEALTH_FILE", path)
    # 🔴 `_record_health` 现在还会写跨天台账（#728）。不隔离它，测试会往仓库里的
    # 真实 `research/push_failures.jsonl` 追加行 —— 本地跑一次测试就污染生产台账。
    monkeypatch.setattr(sc, "FAIL_LOG", tmp_path / "push_failures.jsonl")
    return path


def test_skip_does_not_count_as_failure(health):
    """🔴 静默 ≠ 失败。失败要人去修通道，静默说明系统正常、只是没东西可推。"""
    sc._record_skip("no_signal")
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_count"] == 1
    assert h["fail_count"] == 0, "静默被算成了推送失败"
    assert h["ok_count"] == 0
    assert h["skip_reasons"] == {"no_signal": 1}
    assert h["last_skip_reason"] == sc.SKIP_CODES["no_signal"]
    assert h["last_skip"]


def test_skip_reasons_accumulate_by_code(health):
    for code in ("no_signal", "no_signal", "no_pushable"):
        sc._record_skip(code)
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_count"] == 3
    assert h["skip_reasons"] == {"no_signal": 2, "no_pushable": 1}


def test_unknown_skip_code_falls_back_to_other(health):
    """未知码不能静默丢弃，也不能把自由文本写进 skip_reasons。"""
    sc._record_skip("some_new_code")
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_reasons"] == {"other": 1}


def test_skip_and_failure_are_separately_counted(health):
    sc._record_skip("no_fill")
    sc._record_health(False, "send rc=1: boom")
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_count"] == 1 and h["fail_count"] == 1
    assert h["last_error"].startswith("send rc=1")


def test_successful_push_clears_last_error(health):
    sc._record_health(False, "boom")
    sc._record_health(True)
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["ok_count"] == 1 and h["fail_count"] == 1
    assert h["last_error"] == ""


def test_cross_day_reset_clears_counters_but_keeps_shape(health):
    """跨天重置要清计数，但**不能把结构一起换掉** —— `skip_reasons` 就是这么丢过一次。"""
    health.write_text(json.dumps({
        "date": "2020-01-01", "ok_count": 9, "fail_count": 3,
        "skip_count": 7, "skip_reasons": {"no_signal": 7},
    }), encoding="utf-8")
    h = sc._load_health()
    assert h["date"] != "2020-01-01"
    assert h["ok_count"] == 0 and h["fail_count"] == 0
    assert h["skip_count"] == 0 and h["skip_reasons"] == {}
    assert "skip_reasons" in h and "skip_count" in h


def test_corrupt_health_file_does_not_raise(health):
    """健康文件坏了不能反过来把推送流程打挂（它只是诊断数据）。"""
    health.write_text("{not json", encoding="utf-8")
    sc._record_skip("no_signal")
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_count"] == 1


def test_silence_reason_distinguishes_no_fill_from_no_pushable():
    """「今天真没成交」与「成交了但模式都不过门」对排查是完全不同的事。"""
    assert sc._silence_reason({}) == "no_fill"
    assert sc._silence_reason({"P1": {"bought": []}}) == "no_fill"
    assert sc._silence_reason({"P1": None}) == "no_fill"
    assert sc._silence_reason({"P1": {"bought": [{"code": "600000"}]}}) == "no_pushable"


def test_skip_codes_are_a_fixed_enum():
    """守卫：原因码必须固定 —— 自由文本会把 health JSON 变成第二份日志。"""
    assert set(sc.SKIP_CODES) == {
        "no_signal", "no_fill", "no_pushable", "duplicate",
        "detection_failed", "other"}
    assert all(isinstance(v, str) and v for v in sc.SKIP_CODES.values())


# ---------------- 端到端：main() 的静默出口真的记了原因 ----------------

def _stub_main(monkeypatch):
    monkeypatch.setattr(sc, "arena_board", lambda det: None)
    monkeypatch.setattr(sc, "arena_due_phases", lambda dry=False: [])
    # `main()` 现在会把今日结算结果透成 `stale=` —— stub 必须接住这个参数，
    # 否则测试会因 TypeError 假红（不是被测逻辑的问题，是替身过期）。
    monkeypatch.setattr(sc, "_arena_brief", lambda stale=False: "")


def test_main_records_no_signal_when_nothing_happened(health, monkeypatch):
    _stub_main(monkeypatch)
    monkeypatch.setattr(sc, "run_detection", lambda: {})
    assert sc.main(["--force"]) == 0
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_reasons"] == {"no_signal": 1}


def test_main_distinguishes_detection_failure_from_no_signal(health, monkeypatch):
    """🔴 M35：检测抛异常时 `det` 也是 `{}`，与「检测成功但没信号」同形。

    原来两者一起落到 `_record_skip("no_signal")` ⇒ 取数失败在面板上被记成
    「本轮无新触板、也无新模式信号」。cron.log 实测发生过（urllib traceback，
    网络抖动导致 detection rc=1）。取数失败被说成确实为空，与 #716 / M28–M34 同构。
    """
    _stub_main(monkeypatch)

    def _boom():
        raise RuntimeError("detection rc=1: URLError(timed out)")

    monkeypatch.setattr(sc, "run_detection", _boom)
    assert sc.main(["--force"]) == 0
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_reasons"] == {"detection_failed": 1}
    assert "no_signal" not in h["skip_reasons"], "取数失败被记成了「确实没信号」"
    assert h["fail_count"] == 0, "检测失败不该算成推送失败（通道没坏）"


def test_detection_failure_code_has_its_own_label(health, monkeypatch):
    """跨语言守卫：新码必须在前端有中文标签，否则页面印原始英文码。"""
    assert "detection_failed" in sc.SKIP_CODES
    label = sc.SKIP_CODES["detection_failed"]
    assert "未知" in label and "不等于" in label, (
        "标签必须明写「未知」并否证「没有信号」，否则读者仍会当成确实为空")
    assert label != sc.SKIP_CODES["no_signal"]


def test_main_records_no_pushable_when_all_modes_are_unproven(health, monkeypatch):
    """🔴 这条就是老大 11-25 那次静默：有成交，但全是未过门/已否证模式。"""
    _stub_main(monkeypatch)
    monkeypatch.setattr(sc, "run_detection",
                        lambda: {"new_hits": [{"code": "600000", "actionable": True}]})
    monkeypatch.setattr(sc, "today_picks",
                        lambda d: {"P1": {"bought": [{"code": "600000"}]}})
    assert sc.main(["--force"]) == 0
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["skip_reasons"] == {"no_pushable": 1}
    assert h["fail_count"] == 0, "闸门静默被算成了推送失败"


def test_health_reports_exact_exit_counts_not_log_line_count(health, monkeypatch, capsys, tmp_path):
    """`--health` 原来把「含今日日期的日志行」当 cron 触发次数 —— 那是假数字。

    卡片正文（`## 打板收盘复盘 2026-11-25`）含日期，而大量 `[cloud] …静默` 行
    根本不带日期 ⇒ 数出来既不是触发数也不是下界，无法拿来证明「系统还在跑」。
    改用健康文件里每次出口都记的三个精确计数。
    """
    monkeypatch.setattr(sc, "HERE", tmp_path)
    today = sc.datetime.now(sc.CST).strftime("%Y-%m-%d")
    # 100 行里 40 行含日期 —— 旧实现会报「cron 触发 40 次」，纯属幻觉。
    (tmp_path / "cron.log").write_text(
        "## 打板收盘复盘 %s\n" % today * 40 + "[cloud] 本轮无新增触板票，不推\n" * 60,
        encoding="utf-8")
    health.write_text(json.dumps({"date": today, "ok_count": 2, "fail_count": 1,
                                  "skip_count": 7, "skip_reasons": {},
                                  "last_attempt": "15:10", "last_skip": "15:03"}),
                      encoding="utf-8")

    assert sc.main(["--health"]) == 0
    out = capsys.readouterr().out

    assert "今日推送出口 10 次（成功 2 / 失败 1 / 静默 7）" in out, out
    assert "cron 触发" not in out, "别再拿日志行数冒充触发次数：%s" % out


# --- 跨语言守卫：Python 的 SKIP_CODES 必须在前端标签表里全部有对应 ---------


def test_every_skip_code_has_a_frontend_label():
    """新增静默原因码时，前端 `display-labels.ts` 必须同步。

    🔴 没有这条守卫的后果：Python 加一个 `no_liquidity` 码，页面会把它原样印成
    英文码（`display-labels.ts` 的未知码透传是刻意设计，不是兜底）—— 用户看到
    「no_liquidity 3」比看到「未归类 3」更糟。这是纯字符串漂移，任何单侧测试
    都查不出来，只能跨文件比对。
    """
    ts = (Path(__file__).resolve().parents[1]
          / "frontend" / "src" / "lib" / "display-labels.ts").read_text(encoding="utf-8")
    marker = "const SKIP_REASON_LABELS: LabelMap = {"
    start = ts.find(marker)
    assert start > 0, "前端缺少 SKIP_REASON_LABELS 映射表"
    block = ts[start:ts.find("};", start)]
    missing = [code for code in sc.SKIP_CODES if f"{code}:" not in block]
    assert not missing, f"前端缺这些静默原因码的中文标签：{missing}"


# --- M36：失败摘要必须可操作（错误码 + 完整修复链接） ---------------------
#
# 🔴 真实失败输出：错误码在前、「怎么修」在**尾部**。
# 按字节截断（`out[:150]`）必然把链接切掉 —— 面板上写着「推送失败」，
# 却把「怎么修」删了。下面这条是 12-08 实测抓到的 850003 原文（旧 wecom-cli
# 通道）；换 Server酱之后 `_send_error_summary` 仍要能吃下这种结构 ——
# 它现在的职责是「任何推送服务的失败 JSON 都压成一行」，不绑定某一家。

_WECOM_850003 = """{ "errcode": 850003, "errmsg": "authorization expired, hint: [1796715103286642238117919], from ip: 38.147.170.174, more info at https://open.work.weixin.qq.com/devtool/query?e=850003", "results_json": null, "help_instruction": "...", "help_message": "当前机器人「消息」使用权限已过期\\n若你是智能机器人创建者，可以[点击这里](https://work.weixin.qq.com/ai/aiHelper/authorizationList?from=chat&forceInnerBrowser=1&aibotid=33776999438284667&type=6)重新授权" }"""

# Server酱的失败体（实测格式：code 非 0 + message）
_SERVERCHAN_BADKEY = """{"code":40001,"message":"bad pushkey, \\u8bf7\\u68c0\\u67e5 key \\u662f\\u5426\\u6b63\\u786e","errno":40001,"data":{}}"""


def test_send_error_summary_keeps_errcode_and_renewal_link():
    summary = sc._send_error_summary(1, _WECOM_850003)
    assert "rc=1" in summary
    assert "errcode=850003" in summary
    assert "authorization expired" in summary
    assert "authorizationList" in summary
    assert "type=6" in summary, "续期链接被截断了"
    assert len(summary) <= 600


def test_send_error_summary_drops_useless_hint_noise():
    """`hint:` / `from ip:` 是服务端排查用的噪声，对用户没用却占几十字预算。"""
    summary = sc._send_error_summary(1, _WECOM_850003)
    assert "hint:" not in summary
    assert "38.147.170.174" not in summary


def test_send_error_summary_understands_serverchan_error_codes():
    """🔴 摘要不能只认 `errcode` —— Server酱用的是 `code`。

    只认 errcode 的实现在这里会退化成「rc=1 ｜ bad pushkey」而**丢掉 40001**，
    于是排查时看不出是「key 错」还是「限流」。
    """
    summary = sc._send_error_summary(0, _SERVERCHAN_BADKEY)
    assert "code=40001" in summary, summary
    assert "bad pushkey" in summary
    assert "SUCCESS" not in summary


def test_send_error_summary_is_empty_for_a_success_body():
    """成功响应体不能产出「错误摘要」。

    🔴 2026-12-08 在 runner 上实测：Server酱 成功体
    `{"code":0,"errno":0,"message":"SUCCESS",...}` 喂进旧实现，得到
    `'send rc=0: …{"code":0,"message":"SUCCESS"}'` —— 因为它只认**非 0** 的码，
    `parts` 里只剩 `head`，`len(parts) > 1` 不成立，于是掉进末尾的兜底分支。
    现有调用点只在失败时进来，所以线上没爆；但契约不能靠调用方守：
    将来有人拿它做「探测通道是否可用」，就会把成功读成失败。
    """
    ok_body = (
        '{"code":0,"errno":0,"data":{"pushid":54165390},'
        '"message":"SUCCESS"}'
    )
    assert sc._send_error_summary(0, ok_body) == ""


def test_send_error_summary_falls_back_to_tail_for_plain_text():
    """解析不出 JSON（traceback 之类）时保留**尾部** —— 原因通常在末尾。"""
    out = "\n".join(["Traceback (most recent call last):"] + ["  File x"] * 40
                    + ["urllib.error.URLError: <urlopen error timed out>"])
    summary = sc._send_error_summary(1, out)
    assert "URLError" in summary, "尾部的原因被丢了"
    assert len(summary) <= 600


# --- Server酱推送（2026-12-08 彻底移除企微） ------------------------------


def _fake_urlopen(payload: str, status: int = 200):
    """替身：把 payload 当作响应体返回。"""
    import io

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    return lambda req, timeout=None: _Resp(payload.encode("utf-8"))


def test_push_send_posts_to_serverchan_and_records_success(health, monkeypatch):
    """正常路径：POST 到 sctapi，`code:0` ⇒ 成功，且台账落一条 ok。"""
    seen = {}

    def _fake(req, timeout=None):
        import io
        seen["url"] = req.full_url
        seen["data"] = req.data.decode("utf-8")

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _Resp(json.dumps(
            {"code": 0, "errno": 0, "message": "SUCCESS", "pushid": "1"}).encode("utf-8"))

    monkeypatch.setenv("SERVERCHAN_SENDKEY", "SCTtest")
    monkeypatch.setattr(sc.urllib.request, "urlopen", _fake)

    assert sc.push_send("## 今日推荐 09:45\n600000 xx") is True
    assert seen["url"] == "https://sctapi.ftqq.com/SCTtest.send"
    assert "title=" in seen["data"] and "desp=" in seen["data"]
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["ok_count"] == 1 and h["fail_count"] == 0
    assert sc.failure_streak()["consecutive_fail_days"] == 0


def test_push_send_http_200_with_error_code_is_a_failure(health, monkeypatch):
    """🔴 Server酱出错时**常返 HTTP 200**，错误只在 body 的 `code` 里。

    只看 HTTP 状态码就会把「key 失效」记成「推送成功」—— 那是最糟的一种静默失败。
    """
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "SCTbad")
    monkeypatch.setattr(sc.urllib.request, "urlopen",
                        _fake_urlopen(_SERVERCHAN_BADKEY, 200))

    assert sc.push_send("## x") is False
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["fail_count"] == 1, "HTTP 200 被当成了成功"
    assert "code=40001" in h["last_error"], h["last_error"]


def test_push_send_http_error_body_is_parsed(health, monkeypatch):
    """HTTP 4xx/5xx 的响应体里也可能有可读原因，必须解析而不是只记状态码。"""
    def _raise(req, timeout=None):
        raise sc.urllib.error.HTTPError(
            req.full_url, 500, "Server Error", {},
            __import__("io").BytesIO(_SERVERCHAN_BADKEY.encode("utf-8")))

    monkeypatch.setenv("SERVERCHAN_SENDKEY", "SCTbad")
    monkeypatch.setattr(sc.urllib.request, "urlopen", _raise)

    assert sc.push_send("## x") is False
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["fail_count"] == 1
    assert "code=40001" in h["last_error"], h["last_error"]


def test_push_send_missing_sendkey_is_recorded_as_failure(health, monkeypatch, tmp_path):
    """🔴 没配置 key ⇒ **必须记失败**，不能静默返回 True。

    否则 runner 上忘了放 key，`push_health.json` 会一片干净，老大以为「没信号所以没推」。
    """
    monkeypatch.delenv("SERVERCHAN_SENDKEY", raising=False)
    monkeypatch.setattr(sc, "SENDKEY_FILE", tmp_path / "no_such_key_file")

    assert sc.push_send("## x") is False
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["fail_count"] == 1
    assert "SERVERCHAN_SENDKEY" in h["last_error"]
    assert "没有发出" in h["last_error"], "必须说清「没发出去」而不是「无需推送」"


def test_sendkey_falls_back_to_file_and_skips_comments(health, monkeypatch, tmp_path):
    """runner 上没有 `.env` ⇒ 支持一个 600 权限的单行文件（可带注释/空行）。"""
    key_file = tmp_path / "serverchan_sendkey"
    key_file.write_text("# 由部署脚本写入\n\nSCTfromfile\n", encoding="utf-8")
    monkeypatch.delenv("SERVERCHAN_SENDKEY", raising=False)
    monkeypatch.setattr(sc, "SENDKEY_FILE", key_file)
    assert sc._sendkey() == "SCTfromfile"


def test_env_sendkey_wins_over_file(monkeypatch, tmp_path):
    """环境变量优先 —— 手工覆盖/测试替身不该被文件改回去。"""
    key_file = tmp_path / "serverchan_sendkey"
    key_file.write_text("SCTfromfile\n", encoding="utf-8")
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "SCTfromenv")
    monkeypatch.setattr(sc, "SENDKEY_FILE", key_file)
    assert sc._sendkey() == "SCTfromenv"


def test_push_send_records_actionable_error(health, monkeypatch):
    """端到端：真发一次失败，`last_error` 里必须带着可诊断信息。"""
    monkeypatch.setenv("SERVERCHAN_SENDKEY", "SCTbad")
    monkeypatch.setattr(sc.urllib.request, "urlopen",
                        _fake_urlopen(_SERVERCHAN_BADKEY, 200))
    assert sc.push_send("test") is False
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["fail_count"] == 1
    assert "code=40001" in h["last_error"]


def test_no_wecom_left_in_push_path():
    """守卫：推送路径里不许再出现 `wecom-cli` 调用。

    2026-12-08 老大明确要求「彻底移除企微相关的一切」。留着 `wecom_send`
    只会让人以为还有两条通道，而实际只有一条会跑。

    ⚠️ 注释里提到历史通道是允许的（不然没人知道为什么改成 Server酱），
    但**任何可执行的字符串**（命令名 / 配置目录常量）都不许留。
    """
    src = (Path(__file__).resolve().parents[1]
           / "research" / "shortline_cloud.py").read_text(encoding="utf-8")
    assert "wecom_send" not in src, "旧的 wecom_send 还在"
    assert "WECOM_CONFIG" not in src, "企微授权目录常量还在"
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    # 只看代码行（去掉整行注释），docstring 里的历史说明允许保留
    joined = "\n".join(code)
    assert '"wecom-cli"' not in joined, "代码里还在调 wecom-cli"
    assert "WECOM_CLI_CONFIG_DIR" not in joined


# --- #728：跨天失败台账（push_health.json 每天重置，答不出「连续几天」） ----


def _log(records):
    """按 (date, ok) 序列写台账。"""
    lines = []
    for i, (d, ok) in enumerate(records):
        rec = {"date": d, "ts": "%s 10:00:00" % d, "ok": ok}
        if not ok:
            rec["error"] = "send rc=1 ｜ errcode=850003"
            rec["errcode"] = 850003
        lines.append(json.dumps(rec, ensure_ascii=False))
    sc.FAIL_LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_failure_streak_counts_days_after_last_success(health):
    """🔴 核心：`fail_days` 只算**最后一条成功之后**的失败日。

    这正是 11-25 那次的表现：连续 8 个交易日失败，但每天只看 `fail_count`
    都只是「今天 2 次」。台账把跨天的连续性变成可判读的单一数字。
    """
    _log([("2026-11-21", True), ("2026-11-24", True),
          ("2026-11-25", False), ("2026-11-26", False),
          ("2026-11-27", False), ("2026-11-28", False)])
    st = sc.failure_streak()
    assert st["known"] is True
    assert st["last_ok_date"] == "2026-11-24"
    assert st["consecutive_fail_days"] == 4
    assert st["fail_days"] == ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28"]
    assert st["errcode"] == 850003


def test_failure_streak_same_day_multiple_failures_counts_once(health):
    """一天失败 2 次（盘中 + 收盘）仍是**1 天**，不是 2 天。"""
    _log([("2026-11-24", True), ("2026-11-25", False), ("2026-11-25", False)])
    st = sc.failure_streak()
    assert st["consecutive_fail_days"] == 1
    assert st["fail_days"] == ["2026-11-25"]


def test_failure_streak_resets_after_recovery(health):
    """恢复之后必须归零 —— 否则一次故障会让 streak 永远涨下去。"""
    _log([("2026-11-25", False), ("2026-11-26", False), ("2026-11-27", True)])
    st = sc.failure_streak()
    assert st["consecutive_fail_days"] == 0, "成功之后没归零"
    assert st["last_ok_date"] == "2026-11-27"


def test_failure_streak_unknown_when_log_missing(health):
    """🔴 没有台账 ≠ 没有失败。`known=False` 必须与 `0` 可区分（三态铁律）。"""
    assert not sc.FAIL_LOG.exists()
    st = sc.failure_streak()
    assert st["known"] is False
    assert st["consecutive_fail_days"] == 0


def test_record_health_appends_both_outcomes(health):
    """成功也要落台账 —— 它是「连续失败」的断点，只记失败会让 streak 永不归零。"""
    sc._record_health(False, "send rc=1 ｜ errcode=850003")
    sc._record_health(True, "")
    recs = [json.loads(x) for x in sc.FAIL_LOG.read_text(encoding="utf-8").splitlines()]
    assert [r["ok"] for r in recs] == [False, True]
    assert recs[0]["errcode"] == 850003
    assert sc.failure_streak()["consecutive_fail_days"] == 0


def test_failure_log_records_serverchan_code_as_errcode(health):
    """🔴 换通道后错误码字段名变了：旧企微 `errcode=850003`，Server酱 `code=40001`。

    只认 `errcode=` 的实现在 2026-12-08 之后**永远取不到码**（Server酱 摘要里没有
    这个子串），于是台账 `errcode` 恒缺失 ⇒ `alert_push_channel.build_markdown()`
    的「错误码」行与 850003 分支双双失效，告警正文退化成只有一段原文。
    """
    sc._record_health(False, "send rc=0 ｜ code=40001 ｜ [AUTH]错误的Key")
    rec = json.loads(sc.FAIL_LOG.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["errcode"] == 40001, rec
    assert sc.failure_streak()["errcode"] == 40001


def test_failure_log_prefers_errcode_over_code_when_both_present(health):
    """`errcode=850003` 里也含子串 `code=850003`；两者同时出现时必须取 `errcode`。"""
    sc._record_health(False, "send rc=1 ｜ errcode=850003 ｜ code=40001")
    rec = json.loads(sc.FAIL_LOG.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["errcode"] == 850003, rec


def test_failure_log_understands_raw_json_errcode(health):
    """未重组的原始 JSON（`"errcode": 850003`）也要认 —— 台账可能被别的调用方写入。"""
    sc._record_health(False, 'send rc=1: {"errcode": 850003, "errmsg": "expired"}')
    rec = json.loads(sc.FAIL_LOG.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["errcode"] == 850003, rec


def test_failure_log_write_error_does_not_break_push(health, monkeypatch):
    """台账是辅助证据：它写不进去也不能让推送链路抛异常。"""
    def _boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sc, "_append_failure_log", _boom)
    sc._record_health(True, "")          # 不应抛
    h = json.loads(health.read_text(encoding="utf-8"))
    assert h["ok_count"] == 1, "台账失败把健康记录也带走了"


def test_failure_log_is_trimmed_to_keep_window(health):
    """窗口外的行要被裁掉（无限增长会让 runner 磁盘和 rsync 慢慢变重）。"""
    from datetime import timedelta as _td
    old = (sc.datetime.now(sc.CST) - _td(days=sc.FAIL_LOG_KEEP_DAYS + 10)).strftime("%Y-%m-%d")
    new = sc.datetime.now(sc.CST).strftime("%Y-%m-%d")
    _log([(old, False), (new, True)])
    sc._trim_failure_log()
    recs = [json.loads(x) for x in sc.FAIL_LOG.read_text(encoding="utf-8").splitlines()]
    assert [r["date"] for r in recs] == [new]


def test_health_prints_streak(health, tmp_path, monkeypatch, capsys):
    """`--health` 必须把「连续失败几天」印出来，而不只是「今天失败几次」。"""
    monkeypatch.setattr(sc, "HERE", tmp_path)
    (tmp_path / "cron.log").write_text("x\n", encoding="utf-8")
    _log([("2026-11-24", True), ("2026-11-25", False), ("2026-11-26", False)])
    assert sc.main(["--health"]) == 0
    out = capsys.readouterr().out
    assert "连续失败 2 个交易日" in out, out
    assert "errcode=850003" in out


def test_health_says_unknown_when_no_log(health, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sc, "HERE", tmp_path)
    (tmp_path / "cron.log").write_text("x\n", encoding="utf-8")
    assert sc.main(["--health"]) == 0
    out = capsys.readouterr().out
    assert "台账尚未建立" in out
    assert "不等于" in out, "必须说明「无记录」不等于「没失败」"
