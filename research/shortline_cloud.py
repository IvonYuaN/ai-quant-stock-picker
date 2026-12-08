#!/usr/bin/env python3
"""云端一条龙：盘中检测 + 多模式推荐 → 手机推送（runner 上跑，本地不开机也工作）。

流程（cron 每 3 分钟触发一次）：
  1) 跑同目录 shortline_signal.py --once → JSON（K线核实几板/昨涨停 + 腾讯实时价 + A/B格）
  2) 取 new_hits（增量去重，防刷屏）
  3) 到点跑影子账户各时点（09:27 竞价 / 10:00 超跌 / 14:45 尾盘），
     把**每个模式推荐了什么**一并推进卡片 —— 推荐与记账同源，不另造一份口径
  4) 组 markdown → Server酱 HTTPS POST 推到手机
  5) 交易时段守卫：周一~五 09:15~11:30 / 13:00~15:05 CST，午休/盘后静默
  6) 15:05 用 --recap 推当日收盘复盘

🔴 历史坑（2026-11-23 修）：P3/P4/P5 一直在记账，但卡片只渲染打板那一段，
   ⇒ 老大看到的推送「永远只有打板」，而账本里竞价/超跌早就买了。
   现在时点信号落 `state/picks_<date>.json`，任何一张卡都带「今日各模式」全貌。

推送走 **Server酱**（`SERVERCHAN_SENDKEY` → `https://sctapi.ftqq.com/<key>.send`）。
🔴 2026-12-08：彻底移除企业微信（`wecom-cli` 机器人）—— 那条通道要维护授权目录、
权限还有有效期（850003 一过期就静默失败 8 个交易日），且告警没法走同一个坏通道。

用法：
  python3 shortline_cloud.py              # 盘中检测+推（无新增且无新模式信号时静默）
  python3 shortline_cloud.py --recap      # 收盘复盘（跳过时段守卫）
  python3 shortline_cloud.py --force      # 跳过时段守卫（手工补跑，会真实推送）
  python3 shortline_cloud.py --dry-run    # 只检测+看卡片，绝不推送（验证用，防骚扰）
  python3 shortline_cloud.py --health     # 只看推送健康状态（不检测/不联网/不推送）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))                 # 同目录模块（paper_* / mode_card）可直接 import
import mode_card  # noqa: E402  (sys.path 注入后才可导入)

SIGNAL_PY = HERE / "shortline_signal.py"
# Server酱 SendKey 的兜底文件（runner 上没有 `.env`，见 `_sendkey()`）。
# 部署脚本写 600 权限、单行 key；不入库。
SENDKEY_FILE = HERE / "serverchan_sendkey"
DB = "/opt/aqsp-runner/data/astocks_raw.db"
CST = timezone(timedelta(hours=8))


def run_detection() -> dict:
    """直接跑同目录检测器（runner 本地，无 ssh），读回 JSON。"""
    tmp = HERE / ("_signal_%s.json" % datetime.now(CST).strftime("%Y%m%d"))
    env = dict(os.environ)
    env["OMP_NUM_THREADS"] = "1"
    cmd = [sys.executable, str(SIGNAL_PY), "--db", DB, "--once", "--json", str(tmp)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=150, env=env)
    if p.returncode != 0:
        raise RuntimeError("detection rc=%d: %s" % (p.returncode, (p.stderr or p.stdout)[:400]))
    return json.loads(tmp.read_text(encoding="utf-8"))


# ---------------- 影子账户多策略（arena） ----------------
STATE_DIR = HERE / "state"
# (phase, 起始分钟, 结束分钟, 说明) —— 北京时间；每个时点每天只跑一次（marker 文件锁）
ARENA_WINDOWS = (
    ("auction", 9 * 60 + 26, 9 * 60 + 40, "竞价抢筹"),
    ("morning", 10 * 60 + 0, 10 * 60 + 15, "超跌反抽"),
    ("late", 14 * 60 + 45, 14 * 60 + 58, "尾盘惯性"),
    ("close", 15 * 60 + 5, 15 * 60 + 57, "收盘结算"),   # 兜底：recap 挂了也能结算
)


def _sleeve_tag(st: dict) -> str:
    """sleeve 摘要里的「样本」两三个字（纯函数）。

    🔴 `n` 是**已结算**笔数，也就是 t 检验的样本量。打板 sleeve 是 T+1，
    买入当天结算不了，于是出现「P1 0笔」却明明持着 7 只票的场面 ——
    老大看到这一行只会以为打板什么都没干。持仓数必须一起印。
    """
    tag = "%d笔" % st.get("n", 0)
    if st.get("positions"):
        tag += "(%d持)" % st["positions"]
    return tag


def _arena_brief(stale: bool = False) -> str:
    """推送卡片里的影子账户摘要（净值 + **可推模式**的样本 + 真实敞口构成）。

    🔴 2026-11-25（老大「我只需要有用的」）：原来这里逐条列六个模式的笔数，
    而六个模式全是 `⏳未过门` / `❌已否证` —— `P1 5笔(6持) 超t-` 既不是推荐，
    也不构成任何判断依据（t 值还缺失）。与 #654 同一道闸：只列可推模式。

    两个细节：
    - 全部不可推时**不写「尚无信号」**：那是假陈述（明明有 388 笔成交），
      只是「有成交但模式都不过门」。空就留空。
    - 净值和敞口构成照旧保留：那是真实风险，不是模式成绩。
    - 🔴 `stale=True`（今日收盘结算失败）时，净值必须显式标注「上次结果」 ——
      GOAL 的红线是「刷新失败不得静默沿用旧值」。卡片日期是今天，净值却可能是
      上次的，两件事摆在一起而不说明，就是在拿旧数字冒充今天。
    """
    try:
        import paper_ledger as pl
        ov = pl.overview(pl.load())
        parts = []
        for sid in sorted(ov["sleeves"]):
            if not mode_card.is_pushable(sid):
                continue
            st = ov["sleeves"][sid]
            if st["n"] == 0 and st["positions"] == 0:
                continue
            t = "超t%.1f" % st["t_exc"] if st["t_exc"] is not None else "超t-"
            parts.append("%s %s %s" % (sid, _sleeve_tag(st), t))
        line = "\n> 影子账户 ¥%.0f(%+.2f%%)" % (ov["total_nav"], ov["total_ret_pct"])
        if stale:
            line += "（今日结算失败，净值/敞口为上次结果）"
        if parts:
            line += " " + " ｜ ".join(parts)
        return line + _exposure_line(ov.get("mix") or {})
    except Exception as e:
        return "\n> 影子账户摘要失败: %s" % str(e)[:80]


def _exposure_line(mix: dict) -> str:
    """敞口构成一行（纯函数，便于单测）。

    🔴 为什么必须印在卡片上：`max_positions` 只管「今天买几个」，不管总敞口，
    所以名义 6 个 sleeve 里 3 个打板（50%），实际持仓市值是 66%+。
    这个数每天变化、且只有把持仓摊开才算得出来 —— 不印出来就只能靠人肉核对，
    等于「分析做了但决策者看不到」。重复持仓同理：P1/P6 同日常常买完全相同的票。
    """
    total = float(mix.get("total") or 0.0)
    if total <= 0:
        return ""
    # 🔴 2026-11-25：这里原来硬编码「（P1+P2+P6）」。打板袖的**权威定义**在
    # `paper_ledger.BOARD_SIDS`（`board_pct` 就是按它算的）—— 标签写死一份，
    # 常量改了标签就开始撒谎，而且没人会想到去改卡片里的一句话。
    # 现在从常量派生：口径只有一处。
    import paper_ledger as pl
    # 常量取不到就不印括号 —— 不拿一个写死的标签顶上去（那又回到硬编码）。
    board_label = "+".join(getattr(pl, "BOARD_SIDS", ()) or ())
    txt = "\n> 敞口 ¥%.0f，打板占 %.0f%%%s" % (
        total, float(mix.get("board_pct") or 0),
        "（%s）" % board_label if board_label else "")
    dups = mix.get("dups") or {}
    if dups:
        head = sorted(dups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:3]
        txt += " ｜ 重复 %d 只（%s）" % (
            len(dups), " ".join("%s:%s" % (c, "/".join(ss)) for c, ss in head))
    doubled = mix.get("doubled") or {}
    if doubled:
        c, ss = sorted(doubled.items())[0]
        txt += " ｜ 单袖双份 %d 只（%s@%s）" % (len(doubled), c, "/".join(ss))
    return txt


def arena_board(det: dict) -> None:
    """盘中：把打板检测结果记进 P1（二板）/P2（首板）。"""
    try:
        import paper_scan
        today = datetime.now(CST).strftime("%Y-%m-%d")
        res = paper_scan.run_phase("board", today, det)
        sleeves = res.get("sleeves") or {}
        got = {sid: len(r.get("bought", [])) for sid, r in sleeves.items()}
        # 🔴 同其他时点一样落 picks：推荐卡片从 picks 渲染，
        # 不落这里打板新票就永远不出现在「今日推荐」里（老大 11-23 点名的病根）。
        record_picks(today, "board", sleeves)
        print("[arena] board ingest %s" % json.dumps(got, ensure_ascii=False), file=sys.stderr)
    except Exception as e:
        print("[arena] board 记账失败: %s" % e, file=sys.stderr)


def due_phases(hm: int, weekday: int, done: set[str]) -> list[str]:
    """纯函数：给定「当天第几分钟 + 星期几 + 已完成集合」，返回该跑的时点。

    抽出来是为了能单测时点窗口（cron 每 3 分钟一跳，跨窗口边界最容易漏跑）。
    """
    if weekday >= 5:
        return []
    return [p for p, lo, hi, _label in ARENA_WINDOWS if lo <= hm <= hi and p not in done]


def picks_path(date: str) -> Path:
    return STATE_DIR / ("picks_%s.json" % date)


def record_picks(date: str, phase: str, sleeves: dict) -> dict:
    """把本时点各模式的推荐落盘，供后续卡片复用。

    🔴 为什么要落盘：打板卡片每 3 分钟一张，如果每张只写「打板」，
    老大永远看不到 09:27 竞价、10:00 超跌推荐了什么 —— 而账本其实已经买了。
    落一份当天的 picks，任何时刻的卡片都能带出全貌。

    🔴 `bought` 必须**累积**，不能覆盖（11-23 修）：打板 phase 每 3 分钟一轮，
    早上 09:35 买满 5 只之后，后续每一轮的 `bought` 都是空列表。
    原来直接 `cur[sid] = {... "bought": []}` ⇒ 把早上的买入记录抹掉，
    于是 14:12 的卡片只剩 P3/P4 —— 和「只推打板、其他模式完全没有」是
    同一类 bug 的镜像版：账本买了，卡片没字，且不报错、不失败、测试也不红。

    合并规则：按 `code` 去重累积（同一天同一只票只列一次）；
    `at` 保留**首次**推荐时间（推荐时点应是它第一次出现）；
    `signals` 累加（当天总共冒出多少信号）；`skipped` 用最新一轮（原因更近）。
    """
    p = picks_path(date)
    try:
        cur = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        cur = {}
    now_hm = datetime.now(CST).strftime("%H:%M")
    for sid, r in (sleeves or {}).items():
        prev = cur.get(sid) or {}
        merged = list(prev.get("bought") or [])
        seen = {str(b.get("code")) for b in merged}
        for b in (r.get("bought") or []):
            c = str(b.get("code"))
            if c not in seen:
                merged.append(b)
                seen.add(c)
        cur[sid] = {
            "name": r.get("name") or prev.get("name", ""),
            "phase": phase,
            "at": prev.get("at") or now_hm,
            "signals": int(prev.get("signals") or 0) + int(r.get("signals") or 0),
            "bought": merged,
            "skipped": list(r.get("skipped") or []),
        }
    try:
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        print("[arena] picks 落盘失败: %s" % e, file=sys.stderr)
    return cur


def today_picks(date: str | None = None) -> dict:
    p = picks_path(date or datetime.now(CST).strftime("%Y-%m-%d"))
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def backfill_picks_from_ledger(date: str, led: dict | None = None) -> dict:
    """从账本反推某个交易日的 picks（补齐本改动上线前的时点）。

    为什么要它：`picks_<date>.json` 是今天才有的新文件。09:27 竞价、10:00 超跌
    在改动上线前就买完了，账本里有仓、picks 文件里没有 ⇒ 当天剩下的卡片
    「今日各模式」是空的，等于没修。账本是权威，从它反推是唯一不猜的办法。

    不推断「为什么没买」以外的任何东西：`unfunded_why` 是 ingest 当时写下的原文。
    """
    if led is None:
        import paper_ledger as pl
        led = pl.load()
    import paper_strategies as ps
    out = {}
    for sid, s in (led.get("sleeves") or {}).items():
        pos = [p for p in (s.get("positions") or []) if p.get("buy_date") == date]
        if not pos:
            continue
        bought = [{"code": p["code"], "name": p.get("name", ""),
                   "price": p.get("buy_price"), "shares": p.get("shares"),
                   "note": p.get("note", "")} for p in pos if p.get("funded")]
        skipped = [{"code": p["code"], "why": p.get("unfunded_why", "")}
                   for p in pos if not p.get("funded")]
        spec = ps.STRATEGIES.get(sid) or {}
        out[sid] = {"name": spec.get("name", sid), "phase": pos[0].get("phase", ""),
                    "at": "backfill", "signals": len(pos),
                    "bought": bought, "skipped": skipped}
    if out:
        picks_path(date).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    return out


def done_phases(date: str) -> set[str]:
    """当天已跑过的时点（以 marker 为准，跨进程/跨重启都认）。

    只靠内存里的 `ran` 不够：marker 是历史事实（比如本改动上线前 09:27 已经跑过），
    不读 marker 就会把「已经买过」的模式在卡片上写成「未到点」。
    """
    return {p for p, _lo, _hi, _lb in ARENA_WINDOWS
            if (STATE_DIR / ("phase_%s_%s.done" % (date, p))).exists()}


def pending_modes(done: set[str], picks: dict | None = None) -> list[tuple[str, str]]:
    """还没到时点的模式 —— 卡片写「未到 14:45」，而不是装作今天没有这个模式。

    `picks` 里已有的模式一律不算 pending：账本说它已经跑过了，
    哪怕 marker 因为历史原因丢了也不能倒着写「未到点」。
    """
    import paper_strategies as ps
    have = set((picks or {}).keys())
    out = []
    for phase, _lo, _hi, _label in ARENA_WINDOWS:
        if phase in done or phase == "close":
            continue
        for sid, _spec in ps.by_phase(phase):
            if sid in have:
                continue
            out.append((sid, mode_card.PHASE_CLOCK.get(phase, phase)))
    return out


def arena_due_phases(dry: bool = False) -> list[tuple[str, dict]]:
    """按时点跑 auction/morning/late/close，每个时点当天只跑一次。

    返回**本次真的跑出来的** [(phase, sleeves)]，交给调用方组卡片。
    返回空列表 = 这一跳没有新模式信号 ⇒ 上层按 fail-closed 静默。
    """
    now = datetime.now(CST)
    if now.weekday() >= 5:
        return []
    hm = now.hour * 60 + now.minute
    today = now.strftime("%Y-%m-%d")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    done = done_phases(today)
    ran: list[tuple[str, dict]] = []
    label_of = dict((p, lb) for p, _lo, _hi, lb in ARENA_WINDOWS)
    for phase in due_phases(hm, now.weekday(), done):
        marker = STATE_DIR / ("phase_%s_%s.done" % (today, phase))
        if phase == "close":
            if not dry:
                arena_close()
            continue
        try:
            import paper_scan
            res = paper_scan.run_phase(phase, today, dry=dry)
            sleeves = res.get("sleeves") or {}
            if not dry:
                marker.write_text(json.dumps(res, ensure_ascii=False)[:2000], encoding="utf-8")
                record_picks(today, phase, sleeves)
            brief = {sid: {"sig": r.get("signals"), "buy": len(r.get("bought", []))}
                     for sid, r in sleeves.items()}
            print("[arena] %s(%s)%s %s" % (phase, label_of[phase],
                                           " [dry]" if dry else "",
                                           json.dumps(brief, ensure_ascii=False)),
                  file=sys.stderr)
            if sleeves:
                ran.append((phase, sleeves))
        except Exception as e:
            print("[arena] %s 失败: %s" % (phase, e), file=sys.stderr)
    return ran



def arena_close(force: bool = False) -> bool:
    """收盘：落快照 → 全部 sleeve 结算 → 记净值 → 刷新报告。幂等，靠 marker 去重。

    返回**本次账本是否可用**：`True` = 今日已结算（或此前已成功结算过）；
    `False` = 结算抛异常 ⇒ 账本还是上次的结果。调用方必须把它透到卡片上 ——
    否则「刷新失败」会静默沿用旧净值，而在 15:00 的卡上看起来就是今天的数。
    """
    today = datetime.now(CST).strftime("%Y-%m-%d")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    marker = STATE_DIR / ("phase_%s_close.done" % today)
    if marker.exists() and not force:
        return True
    try:
        import paper_scan
        res = paper_scan.run_phase("close", today)
        closed = res.get("closed", [])
        print("[arena] close 结算 %d 笔 %s" % (len(closed), res.get("note", "")), file=sys.stderr)
        for c in closed[:20]:
            print("   %s %s %+.1f%% %s" % (c["sleeve"], c["code"], c["ret_pct"], c["reason"]),
                  file=sys.stderr)
        marker.write_text(json.dumps({"phase": "close", "at": datetime.now(CST).isoformat()}),
                          encoding="utf-8")
        refresh_report()
        refresh_export()
        return True
    except Exception as e:
        print("[arena] close 失败: %s" % e, file=sys.stderr)
        return False


def refresh_report() -> None:
    try:
        import paper_report
        Path(paper_report.OUT).write_text(paper_report.render(), encoding="utf-8")
        print("[arena] 报告已刷新 %s" % paper_report.OUT, file=sys.stderr)
    except Exception as e:
        print("[arena] 报告刷新失败: %s" % e, file=sys.stderr)


def refresh_export() -> None:
    """导出前端 payload（`paper_arena_api.json`）。

    与报告一起在收盘后刷新：两边的数字必须来自同一份账本，
    否则前端和 HTML 报告会各说一套（这类分叉比数字难看更糟）。
    """
    try:
        import paper_export
        text = json.dumps(paper_export.build_payload(), ensure_ascii=False, indent=2)
        Path(paper_export.OUT).write_text(text, encoding="utf-8")
        print("[arena] 前端产物已刷新 %s" % paper_export.OUT, file=sys.stderr)
    except Exception as e:
        print("[arena] 前端产物刷新失败: %s" % e, file=sys.stderr)


HEALTH_FILE = HERE / "push_health.json"   # 推送健康状态（只写本地，区分"无信号"vs"推送失败"）

# 静默原因码（**固定枚举**）。只允许这些值进 push_health.json ——
# 自由文本会把这份 JSON 撑成第二份日志，而且没法按类计数。
#
# 🔴 2026-11-25：`#654` 让推荐类推送只推已过门模式之后，「今天 0 次推送」
# 变成常态（当前 0 个模式过门）。而原来的 push_health.json 只有
# `ok_count`/`fail_count` —— 「非盘中」「无新信号」「有成交但模式都不过门」
# 三种情况全是 `ok_count:0, fail_count:0`，**完全不可区分**。
# 老大问「怎么不推了」时，我自己都得去翻 stderr 日志猜。
SKIP_CODES = {
    "no_signal": "本轮无新触板、也无新模式信号",
    "no_fill": "今日无成交",
    "no_pushable": "有成交，但模式全部未过门/已否证",
    "duplicate": "内容与上次推送相同",
    "detection_failed": "本轮检测取数失败，信号未知（不等于没有信号）",
    "other": "未归类",
}


def _load_health() -> dict:
    """读当日健康状态；跨天自动重置。

    🔴 跨天重置必须**保留结构、清空计数**（原来直接赋一个新 dict，新增字段
    会被漏掉 —— `skip_reasons` 就是这么丢的）。
    """
    try:
        h = json.loads(HEALTH_FILE.read_text(encoding="utf-8")) if HEALTH_FILE.exists() else {}
    except (OSError, json.JSONDecodeError):
        h = {}
    today = datetime.now(CST).strftime("%Y-%m-%d")
    if h.get("date") != today:
        h = {"date": today}
    h.setdefault("ok_count", 0)
    h.setdefault("fail_count", 0)
    h.setdefault("skip_count", 0)
    h.setdefault("skip_reasons", {})
    return h


def _save_health(h: dict) -> None:
    HEALTH_FILE.write_text(json.dumps(h, ensure_ascii=False, indent=2), encoding="utf-8")


def _send_error_summary(rc: int, out: str) -> str:
    """把一次推送失败压成一行**带可操作信息**的错误摘要。

    🔴 为什么不能直接 `out[:150]`：失败信息里「是什么错」在前、**「怎么修」在后**。
    按字节截断必然把后半段切掉。实测（旧的 wecom-cli 通道）850003 只留下
    `…more info at https://open.work.`，而真正的「权限已过期，点这里续期」整段没了。
    结果是面板上写着「推送失败」，却把「怎么修」删了（M36）。

    所以：能解析出 JSON 就按 `code`/`errcode` + `message`/`errmsg` + `info` 重组；
    解析不出来（traceback、urllib 异常之类的纯文本）才退回截断，并**保留尾部** ——
    异常类型/原因通常在末尾，头部多是重复的路径。
    """
    head = "send rc=%d" % rc
    try:
        start = out.index("{")
        doc = json.loads(out[start:])
    except (ValueError, json.JSONDecodeError):
        doc = None
    if isinstance(doc, dict):
        # 🔴 先判「这段 body 到底是不是失败」。Server酱 成功体是
        # `{"code":0,"errno":0,"message":"SUCCESS",...}`；若不先判，下面只认
        # **非 0** 的码 ⇒ `parts` 里只剩 `head` 一项，`len(parts) > 1` 不成立，
        # 于是掉进末尾的兜底分支，把一段**成功**的 body 当成错误摘要返回
        # （2026-12-08 在 runner 上实测到 `'send rc=0: …{"code":0,"message":"SUCCESS"}'`）。
        # 虽然现有调用点只在失败时进来，但契约不能靠调用方守 ——
        # 将来有人复用它做「探测通道是否可用」，就会把成功读成失败。
        nonzero = [
            doc.get(k)
            for k in ("code", "errcode", "errno")
            if isinstance(doc.get(k), int)
            and not isinstance(doc.get(k), bool)
            and doc.get(k) != 0
        ]
        if not nonzero:
            return ""
        parts = [head]
        # 不同推送服务的失败码字段名不同（serverchan 用 code/errno，
        # 旧 wecom-cli 用 errcode）。**逐个都认**，否则摘要会漏掉真正的错误码。
        for key in ("code", "errcode", "errno"):
            val = doc.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val != 0:
                parts.append("%s=%d" % (key, val))
                break
        for key in ("message", "errmsg", "info"):
            val = doc.get(key)
            if isinstance(val, str) and val.strip():
                # `hint: [...]` / `from ip:` / `more info at <url>` 是服务端排查用的
                # 噪声（企微最典型），对用户毫无用处却占几十字预算 —— 去掉，
                # 把预算留给真正可操作的 help_message 链接。
                cleaned = re.sub(r",?\s*hint:\s*\[[^\]]*\]", "", val)
                cleaned = re.sub(r",?\s*from ip:\s*\S+", "", cleaned)
                cleaned = re.sub(r",?\s*more info at\s*https?://\S+", "", cleaned)
                cleaned = " ".join(cleaned.replace("\\n", " ").split())
                if cleaned and cleaned.upper() != "SUCCESS":
                    parts.append(cleaned[:120])
                    break
        help_msg = doc.get("help_message")
        if isinstance(help_msg, str) and help_msg.strip():
            # help_message 自带换行与 markdown 链接。压成单行便于页面展示，
            # 但**链接必须完整** —— 截断到一半的 URL 比没有更糟（会点进 404）。
            flat = " ".join(help_msg.replace("\\n", " ").split())
            links = re.findall(r"\((https?://[^)\s]+)\)", help_msg)
            if links:
                url = links[0]
                # 先按「不含链接」的正文压，再整段接上链接：这样链接永远完整，
                # 被牺牲的是正文（它只是说明，链接才是可操作的东西）。
                lead = flat.split("[")[0].strip() or "见下方链接"
                parts.append("提示：%s %s" % (lead[:80], url))
            else:
                parts.append("提示：" + flat[:160])
        if len(parts) > 1:
            return " ｜ ".join(parts)[:600]
    text = " ".join(out.split())
    return ("%s: …%s" % (head, text[-260:]))[:600] if text else head


def _record_health(ok: bool, reason: str = "") -> None:
    """记录每次推送尝试结果。连续失败说明授权/通道坏了；无推送尝试=今天没信号。"""
    h = _load_health()
    h["last_attempt"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    if ok:
        h["ok_count"] = int(h.get("ok_count") or 0) + 1
        h["last_ok"] = h["last_attempt"]
        h["last_error"] = ""
    else:
        h["fail_count"] = int(h.get("fail_count") or 0) + 1
        # 🔴 上限从 200 放宽到 600：`_send_error_summary` 要装下 errcode + errmsg +
        # **完整的** help_message 链接。这不是「多记日志」，是让失败**可操作** ——
        # 半截 URL 比没有更糟。
        h["last_error"] = reason[:600]
    _save_health(h)
    # 🔴 跨天台账必须**单独**记（见 FAIL_LOG 注释）：`push_health.json` 每天重置，
    # 「连续几天失败」这个问题在它里面根本没有答案。
    #
    # 🔴 这里**必须**自己吞异常，不能指望 `_append_failure_log` 内部那个 `except OSError`：
    # 台账是辅助证据，而推送是主链路。只要台账这一行出任何问题（磁盘满、权限、
    # 甚至哪天有人往里面加了一个会抛别的异常的分支），都不能让「推送成功」变成
    # 「推送抛异常」—— 那会把一个纯观测功能变成故障源。
    try:
        _append_failure_log(ok, reason)
    except Exception as e:  # noqa: BLE001
        print("[cloud] 失败台账记录失败（不影响推送结果）: %s" % e, file=sys.stderr)


# ---------------- 跨天失败台账（#728） ----------------
# 🔴 为什么不能只靠 `push_health.json`：它跨天会**重置**（`_load_health` 见日期不同就
# 换新 dict），`fail_count` 永远是「今天失败了几次」。而 11-25 那次企微机器人授权过期，
# 连续 8 个交易日、18 次失败全部只存在于 runner 的 `cron.log` —— 因为
#   · 每天看 `push_health.json` 都只是「今天失败 2 次」，看起来像偶发；
#   · 没有任何程序去数「连续第几天了」；
#   · 面板上 `fail_count>0` 不区分「今天抖了一下」和「已经坏了一周」。
# 这两个结论对老大的行动完全不同：前者可以忽略，后者必须去后台续期。
#
# 所以另开一份**只追加**的台账：每次推送尝试落一行，跨天累积。它回答的是
# `push_health.json` 结构上答不出的问题 —— 「连续失败天数」。
#
# 为什么不是往 push_health 里加个 `consecutive_fail_days` 字段：那个字段一旦跨天
# 重置就被清掉，等于没记。累积量必须存在**不重置**的地方。
FAIL_LOG = HERE / "push_failures.jsonl"
# 台账保留天数。只为回答「最近是否连续失败」，历史本身没有分析价值；
# 无限增长会让 runner 磁盘和回流的 rsync 慢慢变重。
FAIL_LOG_KEEP_DAYS = 120


def _append_failure_log(ok: bool, reason: str) -> None:
    """追加一条推送尝试记录（**成功也记** —— 它是「连续失败」的断点）。

    🔴 成功必须记：判断「连续失败」靠的是**最后一条成功的日期**。若只记失败，
    恢复之后台账里全是失败行，`consecutive_fail_days` 会一直涨，永远告警。

    写失败一律吞掉异常：台账是辅助证据，不能因为它坏掉而让推送链路报错。
    """
    now = datetime.now(CST)
    rec = {
        "date": now.strftime("%Y-%m-%d"),
        "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": bool(ok),
    }
    if not ok:
        rec["error"] = (reason or "")[:600]
        # 🔴 错误码字段名随通道而变：旧企微是 `errcode=850003`，Server酱 是
        # `code=40001`。只认 `errcode` 的实现在 2026-12-08 换通道后会**永远取不到码**
        # （摘要里根本没有 `errcode=` 这个子串），于是台账里 `errcode` 恒缺失、
        # `alert_push_channel.build_markdown()` 的「错误码」行与 850003 分支双双失效 ——
        # 告警正文退化成只有一段 `last_error` 原文。两个名字都要认。
        # 注意 `errcode` 必须排在 `code` 前面：`errcode=850003` 里也含子串 `code=850003`，
        # 顺序反了虽然数值相同，但字段名会记错（将来若两者同时出现就会取错）。
        #
        # 第三种形态是**未重组的原始 JSON**（`"errcode": 850003`）。理论上摘要总是先过
        # `_send_error_summary()`，但台账可能被别的调用方写入，也兼容一下 —— 两种写法
        # 数值相同，只是分隔符不同（`=` vs `": "`）。
        m = (
            re.search(r"\berrcode=(\d+)", reason or "")
            or re.search(r'"errcode"\s*:\s*(\d+)', reason or "")
            or re.search(r"\bcode=(\d+)", reason or "")
            or re.search(r'"code"\s*:\s*(\d+)', reason or "")
        )
        if m:
            rec["errcode"] = int(m.group(1))
    try:
        with FAIL_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _trim_failure_log(now)
    except OSError as e:
        print("[cloud] 失败台账写入失败（不影响推送）: %s" % e, file=sys.stderr)


def _trim_failure_log(now: datetime | None = None) -> None:
    """把台账裁到最近 FAIL_LOG_KEEP_DAYS 天，窗口外的行整行丢弃。"""
    now = now or datetime.now(CST)
    cutoff = (now - timedelta(days=FAIL_LOG_KEEP_DAYS)).strftime("%Y-%m-%d")
    try:
        lines = FAIL_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    kept: list[str] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            d = str(json.loads(line).get("date") or "")
        except (ValueError, json.JSONDecodeError):
            continue          # 坏行直接丢（台账不是审计凭证，不需要保真到坏行）
        if d >= cutoff:
            kept.append(line)
    if len(kept) == len(lines):
        return
    try:
        FAIL_LOG.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    except OSError:
        pass


def failure_streak() -> dict:
    """从台账算「连续失败天数」—— `push_health.json` 结构上答不出的那个问题。

    返回::

        {"known": True,
         "last_ok_date": "2026-11-24" | None,
         "fail_days": ["2026-11-25", ...],   # 最后一条成功之后的失败日（升序）
         "consecutive_fail_days": 8,
         "last_error": "...",                # 最后一条失败的错误摘要
         "errcode": 850003 | None}

    🔴 「台账不存在」≠「没有失败」：前者 `consecutive_fail_days=0` 但 `known=False`，
    调用方必须区分 —— 不能把「没有数据」说成「一切正常」（本仓三态铁律）。
    """
    out: dict = {
        "known": False,
        "last_ok_date": None,
        "fail_days": [],
        "consecutive_fail_days": 0,
        "last_error": "",
        "errcode": None,
    }
    if not FAIL_LOG.exists():
        return out
    try:
        lines = FAIL_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    recs: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except (ValueError, json.JSONDecodeError):
            continue
        if isinstance(d, dict) and d.get("date"):
            recs.append(d)
    if not recs:
        return out
    out["known"] = True
    # 最后一条成功 = 断点。它之后的失败日才算「连续」。
    last_ok_idx = -1
    for i, r in enumerate(recs):
        if r.get("ok"):
            last_ok_idx = i
    if last_ok_idx >= 0:
        out["last_ok_date"] = str(recs[last_ok_idx].get("date") or "")
    tail = [r for r in recs[last_ok_idx + 1:] if not r.get("ok")]
    fail_days: list[str] = []
    for r in tail:
        d = str(r.get("date") or "")
        if d and (not fail_days or fail_days[-1] != d):
            fail_days.append(d)
    out["fail_days"] = fail_days
    out["consecutive_fail_days"] = len(fail_days)
    if tail:
        out["last_error"] = str(tail[-1].get("error") or "")
        out["errcode"] = tail[-1].get("errcode")
    return out


def _record_skip(code: str) -> None:
    """记一次「刻意不推」及其原因。

    🔴 与「推送失败」严格分开：失败说明通道坏了、要人去修；静默说明系统正常、
    只是没有值得推的东西。混在一起会让 `fail_count` 失去意义 ——
    一天上百次静默会变成「上百次推送失败」，然后这个数字就没人看了。
    """
    if code not in SKIP_CODES:
        print("[cloud] 未知静默原因码 %r，按 other 记" % code, file=sys.stderr)
        code = "other"
    h = _load_health()
    h["skip_count"] = int(h.get("skip_count") or 0) + 1
    reasons = dict(h.get("skip_reasons") or {})
    reasons[code] = int(reasons.get(code) or 0) + 1
    h["skip_reasons"] = reasons
    h["last_skip"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    h["last_skip_reason"] = SKIP_CODES[code]
    _save_health(h)


def _silence_reason(picks: dict) -> str:
    """推荐卡为空时，区分「今天真没成交」与「成交了但模式都不过门」。

    🔴 两者对老大是同一件事（没收到推送），对排查是完全不同的事：
    前者说明信号端/成交端没动，后者说明系统正常跑、只是没有过门的策略。
    """
    n_fill = sum(len((r or {}).get("bought") or []) for r in (picks or {}).values())
    return "no_pushable" if n_fill else "no_fill"


def _sendkey() -> str:
    """取 Server酱 SendKey：环境变量优先，其次同目录 `serverchan_sendkey` 文件。

    🔴 runner 上**没有 `.env`**（实测），也没有 `aqsp` 包 —— 所以不能走
    `aqsp.notifier`。key 只能从这两处取：cron 的显式环境，或一个 600 权限的
    单行文件（由部署脚本放进去，不入库）。

    取不到时**返回空串**，由调用方记成失败（`_record_health(False, ...)`）。
    绝不能静默当成功 —— 那正是 #728 要消灭的那类失败。
    """
    key = (os.environ.get("SERVERCHAN_SENDKEY") or "").strip()
    if key:
        return key
    try:
        key = SENDKEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    # 文件里允许带注释行/空行（部署时手写容易带），只取第一段非空非注释。
    for line in key.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return ""


def _push_title(md: str) -> str:
    """从卡片正文取一个推送标题（Server酱在通知栏只显示 title）。

    取第一个 markdown 标题；没有就退到首行前 40 字。**不去猜内容** ——
    标题只负责让人在通知栏认出「是哪条」，正文才是全部信息。
    """
    for line in md.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            return line.lstrip("#").strip()[:48] or "短线推送"
        return line[:48]
    return "短线推送"


def push_send(md: str) -> bool:
    """把卡片推到老大手机 —— 走 **Server酱**（`https://sctapi.ftqq.com/<key>.send`）。

    🔴 2026-12-08 起彻底不用企业微信：原来的 `wecom-cli` 机器人通道要维护授权
    目录，权限还有有效期（850003 一过期就静默失败 8 个交易日），而告警又不能
    走同一个坏掉的通道（自报警死循环）。Server酱只要一个 key、一条 HTTPS POST，
    失败有明确 JSON 错误码，最省心。

    这里**不 import `aqsp`**：runner 上没有这个包（实测）。只用标准库，
    runner 的 `venv` 里连 `requests` 都不必依赖。
    """
    key = _sendkey()
    if not key:
        msg = ("未配置 SERVERCHAN_SENDKEY：环境变量为空，且 %s 不存在。"
               "推送**没有发出**（这不是「无需推送」）。" % SENDKEY_FILE.name)
        print("[cloud] %s" % msg, file=sys.stderr)
        _record_health(False, msg)
        return False

    title = _push_title(md)
    body = md
    data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
    url = "https://sctapi.ftqq.com/%s.send" % key
    rc, out = 0, ""
    try:
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            out = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        rc = e.code
        try:
            out = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            out = str(e)
    except Exception as e:  # noqa: BLE001  (URLError / timeout / ssl …)
        rc = 1
        out = "%s: %s" % (type(e).__name__, e)

    ok = False
    if rc == 0:
        try:
            doc = json.loads(out[out.index("{"):])
        except (ValueError, json.JSONDecodeError):
            doc = None
        # 🔴 Server酱的成功判据是 `code == 0`。**不能只看 HTTP 200** ——
        # 它出错时也常返 200，错误只在 body 里（`code` 非 0）。
        ok = isinstance(doc, dict) and doc.get("code") == 0
    if not ok:
        print("[cloud] serverchan send rc=%d: %s" % (rc, out[:300]), file=sys.stderr)
        _record_health(False, _send_error_summary(rc, out))
        return False
    _record_health(True, "")
    return True


# ---------------- 推送去重（跨进程） ----------------
# 🔴 2026-11-24 老大点名「一直在推送重复的内容」。
# 根因**不是**渲染错，是去重只在**单次进程内**有效：cron 每 3 分钟起一个新进程，
# `det["new_hits"]` 每轮从零重算 ⇒ 同一批票永远被判成「新增」，同一张卡片反复推。
# 实测 09:45 / 09:48 / 09:51 / 09:54 四张卡片正文逐字相同，只有时间戳在变。
# 修法：把「今天已推过的代码」+「上一张卡片指纹」落盘，跨进程判重。
PUSH_STATE = STATE_DIR          # 与 picks_<date>.json 同目录，收工一眼看全


def card_fingerprint(md: str) -> str:
    """卡片指纹：**剥掉首行时间戳**后取 sha256。

    时间戳（`## 今日推荐 09:45`）每轮必变，算进指纹里就永远不同 ⇒ 去重必然失效。
    只剥首行，不剥正文里的 `##` 小标题，免得把真正的结构差异一起抹平。
    """
    lines = md.splitlines()
    if lines and re.match(r"^##\s.*\d{1,2}:\d{2}", lines[0]):
        lines = lines[1:]
    return hashlib.sha256("\n".join(lines).strip().encode("utf-8")).hexdigest()


def push_state_path(date: str) -> Path:
    return PUSH_STATE / ("push_%s.json" % date)


def load_push_state(date: str) -> dict:
    p = push_state_path(date)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_push_state(date: str, st: dict) -> None:
    try:
        PUSH_STATE.mkdir(parents=True, exist_ok=True)
        push_state_path(date).write_text(
            json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        # 落盘失败只影响去重，不能因此不推真信号
        print("[cloud] 推送状态落盘失败（不影响本轮）: %s" % e, file=sys.stderr)


def decide_push(state: dict, kind: str, md: str, codes, force: bool = False):
    """返回 (是否推送, 原因)。**纯函数**：只读 state，由调用方落盘。

    判据顺序（先强后弱）：
      1. force ⇒ 推（手工补跑）
      2. 出现**今天还没推过的代码** ⇒ 推（真·新增信息）
      3. 卡片指纹与上次不同 ⇒ 推（内容确实变了）
      4. 否则 ⇒ 不推 —— 这就是刷屏的来源
    """
    if force:
        return True, "force"
    seen = set(state.get("codes") or [])
    fresh = [c for c in codes if c and c not in seen]
    if fresh:
        return True, "新增 %d 只" % len(fresh)
    if card_fingerprint(md) != (state.get("hashes") or {}).get(kind):
        return True, "内容变化"
    return False, "内容与上次相同"


def _row(h: dict) -> str:
    """一行打板信号。20cm 票显式打标：

    🔴 回测过门那批（B 格 +1.37%/t19.2）用的是 `load_main_board` 的**纯主板**池，
    实盘检测池从 11-19 起混入创业板 20cm（老大拍板纳入）。两边的止损/涨停幅度、
    样本来源都不同，所以卡片必须把 20cm 标出来 —— 否则账本里一笔 20cm 的盈亏
    会被当成「主板假设被验证/被证伪」，那是错误的归因。
    """
    lim = float(h.get("board_lim") or 0.10)
    tag = "·20cm" if lim >= 0.15 else ""
    return "%s %s %7.2f %s板%s %s" % (
        h["code"], h.get("name", "")[:4], h["price"], h["board"], tag, h.get("strategy", ""))


def build_markdown(det: dict) -> str:
    """打板段（不是整张卡）：代码 名称 现价 几板 策略。new_hits 增量去重防刷屏。

    口径说明与「今日各模式」尾部由 `mode_card.render_card` 统一补，
    这里不自己写 footer —— 两张卡各写一套说明，迟早说岔。

    🔴 #666：**不在推送路径，也没有 `is_pushable` 闸门**。盘中出口是
    `main()` → `mode_card.render_picks_only(picks)`（自带闸门）。本函数渲染的
    `_row()` 行尾带 `T+1兑现·炸板-X%` 等策略执行口径，而 P1/P2/P6 已全部否证
    （按可成交的「摸板即买」口径收益为负）。

    **谁要把它接回推送路径（或照着写一个类似的），必须先自己加 `is_pushable`
    判断，否则重演 #654** —— 把已否证策略当推荐推出去。留着它只为手工排查时
    更直观（有 池N只 / 新增 vs 观察 两栏），不是给用户看的。
    `tests/test_shortline_cloud_schedule.py::test_push_path_never_uses_ungated_build_markdown`
    用源码断言锁住这条接线。
    """
    now = datetime.now(CST).strftime("%H:%M")
    new = det.get("new_hits", [])
    act = [h for h in new if h.get("actionable")]
    obs = [h for h in new if not h.get("actionable")]
    L = ["## 打板盘中 %s 池%d只" % (now, det.get("pool", 0))]
    # 🔴 11-25：「可买」有歧义（会被读成「该买」），改成「新增触板」只描述事实。
    # 注意**不能反过来说「买不到」**：B 格 = 开盘没顶死 + 盘中摸板 ⇒ 盘中确实能排队买进；
    # 被否证的原因是按可成交口径收益为负，不是买不到。
    L.append("✅ 新增触板: " + ("\n" + "\n".join(_row(h) for h in act) if act else "无"))
    if obs:
        L.append("⚪ 一字观察(排不进):")
        L.extend(_row(h) for h in obs)
    return "\n".join(L)


# 复盘卡每栏最多列几只。与 `mode_card.MAX_ROWS` 同一个理由：
# 手机通知/详情页一屏约 20 行，超了要滑屏才看得完，等于没推。
MAX_RECAP_ROWS = 8


def _recap_row(h: dict) -> str:
    """复盘行：只印**当日触板事实**，不印策略的执行口径。

    🔴 2026-11-25（老大原话「失效的通知完全没必要出现 还影响视觉 我只需要有用的」）：
    复盘行原来直接复用 `_row()`，行尾带着 `T+1兑现·炸板-5%` —— 那是 P1/P2/P6
    的**执行计划**，而这三个模式已全部否证（按可成交的「摸板即买」口径收益为负）。
    卡片自称「当日触板事实」，却每行都挂一条已否证的执行指令，读者只会记住后半句。

    ⇒ 复盘行只留可核验的盘口事实：代码 / 名称 / 现价 / 几板 / 是否一字 / 封单。

    为什么不直接改 `_row()`：`_row()` 现在只被 `build_markdown()` 用，而
    `build_markdown()` **已经不在推送路径上了**（盘中出口是
    `mode_card.render_picks_only`，自带 `is_pushable` 闸门），只剩手工排查会调它。
    改 `_row()` 的语义会让那张排查卡跟着变，排查时看到的和线上不一致 ——
    所以复盘行另起一个函数，两个口径各自独立。
    """
    lim = float(h.get("board_lim") or 0.10)
    tag = "·20cm" if lim >= 0.15 else ""
    # 一字与否是盘口事实（开盘就顶死），不属于策略判断，A 格行必须保留。
    word = " 一字" if not h.get("actionable") else ""
    # 封单同样只印事实：`seal_tag` 缺失时用金额兜底，两者都缺就**不印这一列**。
    # ⚠️ 别把这条和 `seal_level` 的「封单0」搞混：后者是 bid1_vol=0 的**真实判断**
    # （真的没有封单），所以照印；这里管的是「这次没取到」，那就不该编一个 0 出来。
    seal = str(h.get("seal_tag") or "").strip()
    if not seal and h.get("seal_amt_wan") is not None:
        seal = "封单%.0f万" % float(h["seal_amt_wan"])
    return "%s %s %7.2f %s板%s%s%s" % (
        h["code"], h.get("name", "")[:4], h["price"], h["board"], tag, word,
        (" " + seal) if seal else "")


def _recap_rows(hits: list, max_rows: int = MAX_RECAP_ROWS) -> list[str]:
    """一栏触板票：按封单金额降序取前 N，其余折成「还有 N 只」。

    🔴 为什么必须截断：`mode_card.MAX_ROWS` 的注释早就写明「一屏大概 20 行，
    超了老大要滑屏才看得完，等于没推」。而复盘卡原来把 B 格**全列** ——
    2026-11-25 实测当天 B 格 **20 只** + A 格 5 只，一条消息 30 行，
    正好踩在同一个坑上（盘中卡片守了，复盘卡漏了）。

    按封单降序：封单厚度才是「排不排得进 / 封得牢不牢」的关键信息，
    小封单的票次日溢价本来就存疑，放在「还有 N 只」里不损失判断依据。
    """
    ordered = sorted(hits, key=lambda h: -(float(h.get("seal_amt_wan") or 0)))
    rows = [_recap_row(h) for h in ordered[:max_rows]]
    if len(ordered) > max_rows:
        rows.append("　 …还有 %d 只（按封单降序取前 %d）"
                    % (len(ordered) - max_rows, max_rows))
    return rows


def build_recap(det: dict) -> str:
    all_hits = det.get("all_hits", [])
    b = [h for h in all_hits if h.get("actionable")]
    a = [h for h in all_hits if not h.get("actionable")]
    L = ["## 打板收盘复盘 %s" % datetime.now(CST).strftime("%Y-%m-%d")]
    # 🔴 2026-11-25：原写「封二板 B格…」，但行里既有 1 板也有 5 板（`board_now` =
    # 库内连板数 + 今日再封），标题与数据自相矛盾；而卡片自己的免责句写的是
    # 「当日触板事实」—— 标题改用同一个词，读者才不会以为这是一张「二板名单」。
    L.append("今日触板 B格(盘中可排进) %d 只 / 一字 A格(排不进) %d 只"
             % (len(b), len(a)))
    if b:
        L.append("⚪ B格(盘中可排进):")
        L.extend(_recap_rows(b))
    if a:
        L.append("⚪ A格:")
        L.extend(_recap_rows(a))
    if not all_hits:
        L.append("（当日无触板票）")
    # 🔴 11-25：这句原来是**行动建议**（「明日 watchlist = 上述涨停票次日再盯二板；
    # 只做B格·T+1收兑现」），而 P1/P2/P6 已全部否证 —— 按真正可成交的「摸板即买」
    # 口径算四个高度全为负（首板 −0.94%/t−16.5 … 4板+ −2.80%/t−8.0，
    # 见 `executable_entry_probe.py`）。复盘段保留「当日触板」这个事实，
    # 但不再把否证策略写成明日计划。
    L.append("> 上述为当日触板事实；二板接力已否证，不作次日买入依据")
    # 🔴 2026-11-25：闸门让盘中静默成为常态，但静默不带正证据 —— 老大分不清
    # 「今天没有可信推荐」和「推送链路坏了」。只在 0 个模式过门时补一行解释，
    # 有推荐时返回空串（有推荐就不用解释「为什么没有」）。
    gate = mode_card.render_gate_line()
    if gate:
        L.append(gate)
    # 六模式结算段：收盘复盘不能又只讲打板。
    # 读账本当天 sell_date 的真实成交，0 结算写「未结算」不写 0% 超额。
    try:
        import paper_ledger as pl
        today = datetime.now(CST).strftime("%Y-%m-%d")
        # 🔴 结算段可能返回空串（一个可推模式都没有，见 mode_card.is_pushable）——
        # 判空再 append，否则会在卡片末尾留一行空行。
        seg = mode_card.render_settlement_card(pl.load(), today)
        if seg:
            L.append("\n" + seg)
    except Exception as e:
        print("[cloud] 结算段渲染失败: %s" % e, file=sys.stderr)
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--recap", action="store_true", help="收盘复盘（跳过时段守卫）")
    ap.add_argument("--force", action="store_true", help="跳过时段守卫（手工补跑，会真实推送）")
    ap.add_argument("--dry-run", action="store_true", help="只检测+打印卡片，绝不调用推送（验证用）")
    ap.add_argument("--health", action="store_true", help="只看推送健康状态（不检测/不推送）")
    ap.add_argument("--backfill-picks", action="store_true",
                    help="从账本反推当日 picks 落盘（补齐本改动上线前的时点；不检测不推送）")
    args = ap.parse_args(argv)

    if args.backfill_picks:
        today = datetime.now(CST).strftime("%Y-%m-%d")
        got = backfill_picks_from_ledger(today)
        print("[cloud] picks 回填 %s: %s" % (
            today, json.dumps({k: {"buy": len(v["bought"]), "sig": v["signals"]}
                               for k, v in got.items()}, ensure_ascii=False)))
        return 0

    if args.health:
        today = datetime.now(CST).strftime("%Y-%m-%d")
        if HEALTH_FILE.exists():
            print(HEALTH_FILE.read_text(encoding="utf-8"))
        else:
            print("推送记录：今日无")
        # 🔴 「今天 0 次推送」本身不是结论 —— 必须说清是哪种静默。
        h = _load_health()
        if h.get("skip_reasons"):
            print("\n今日静默 %d 次：%s" % (
                h.get("skip_count") or 0,
                " / ".join("%s %d" % (SKIP_CODES.get(k, k), v)
                           for k, v in sorted(h["skip_reasons"].items()))))
        if h.get("fail_count"):
            print("⚠️ 今日推送失败 %d 次，最近错误：%s" % (
                h["fail_count"], h.get("last_error") or "（未记录）"))
        # 🔴 2026-11-25：原来这里数「含今日日期的日志行」冒充 cron 触发次数 ——
        # 卡片正文（`## 打板收盘复盘 2026-11-25`）也含日期，而大量 `[cloud] …静默`
        # 行根本不带日期 ⇒ 数出来既不是触发数也不是下界，是个假数字。
        # 真正的活动证据就在健康文件里：三个计数每次出口都会记，精确且口径一致。
        ok, fail, skip = (int(h.get(k) or 0) for k in ("ok_count", "fail_count", "skip_count"))
        last = h.get("last_attempt") or h.get("last_skip") or "无"
        print("\n今日推送出口 %d 次（成功 %d / 失败 %d / 静默 %d）；最近: %s"
              % (ok + fail + skip, ok, fail, skip, last))
        # cron.log 只用来确认文件存在 —— 不再拿行数冒充触发次数。
        if not (HERE / "cron.log").exists():
            print("⚠️ cron.log 不存在：无法核对 cron 是否真的在跑")
        # 🔴 「今天失败 N 次」不回答「坏了多久」。11-25 那次授权过期连续 8 个交易日，
        # 每天看到的都只是「今天失败 2 次」，看起来像偶发 —— streak 就是补这个缺口。
        st = failure_streak()
        if not st["known"]:
            print("\n连续失败：台账尚未建立（push_failures.jsonl 不存在或为空）"
                  "—— 「无记录」不等于「没失败」")
        elif st["consecutive_fail_days"]:
            print("\n🔴 连续失败 %d 个交易日（自 %s 起未成功过）：%s ~ %s"
                  % (st["consecutive_fail_days"],
                     st["last_ok_date"] or "台账起点",
                     st["fail_days"][0], st["fail_days"][-1]))
            if st.get("errcode"):
                print("   错误码：errcode=%s" % st["errcode"])
            if st.get("last_error"):
                print("   最近错误：%s" % st["last_error"])
        else:
            print("\n连续失败：0（最近一次推送尝试已成功%s）"
                  % ("，上次成功 " + st["last_ok_date"] if st["last_ok_date"] else ""))
        return 0

    if not (args.force or args.recap or args.dry_run):
        now = datetime.now(CST)
        hm = now.hour * 60 + now.minute
        in_trading = now.weekday() < 5 and (
            (9 * 60 + 15) <= hm <= (11 * 60 + 30) or (13 * 60) <= hm <= (15 * 60 + 5))
        if not in_trading:
            print("[cloud] 非盘中 %s，静默" % now.strftime("%Y-%m-%d %H:%M"), file=sys.stderr)
            return 0

    # 收盘复盘：先结算影子账户（快照+平仓+净值），再组卡片。
    # 🔴 `arena_close()` 失败时**必须**把账本标成 stale —— 它内部吞掉异常，
    # 不返回值的话卡片会照常印出旧净值，看起来就是今天的（GOAL：刷新失败不得静默沿用旧值）。
    close_ok = True
    if args.recap and not args.dry_run:
        close_ok = arena_close()

    det = {}
    detection_error = ""
    try:
        det = run_detection()
    except Exception as e:
        # 🔴 这里必须留一个标记。下面 `not det.get("new_hits")` 对「异常后 det 仍是 {}」
        # 和「检测成功但确实没有新信号」是**同一个表达式**，两者会一起落到
        # `_record_skip("no_signal")`。于是网络抖动取数失败，在健康面板上被记成
        # 「本轮无新触板、也无新模式信号」—— 取数失败被说成确实没信号，
        # 与 #716 / M28–M34 同构。cron.log 实测已发生过（urllib traceback）。
        detection_error = str(e)[:150]
        print("[cloud] 检测失败（继续跑 arena 时点）: %s" % e, file=sys.stderr)

    ran_phases: list[tuple[str, dict]] = []
    ledger_line = ""
    if not args.recap:
        if det and not args.dry_run:
            arena_board(det)          # P1/P2/P6 打板接力记账
        ran_phases = arena_due_phases(dry=args.dry_run)   # P3/P4/P5 到点记账
    ledger_line = _arena_brief(stale=not close_ok)

    if args.recap:
        if not det:
            print("[cloud] 收盘复盘需要检测结果，本轮跳过", file=sys.stderr)
            return 0
        today = datetime.now(CST).strftime("%Y-%m-%d")
        picks = today_picks(today)
        md = build_recap(det)
        footer = mode_card.render_daily_footer(picks, pending=pending_modes(done_phases(today), picks))
        if footer:
            md += "\n\n" + footer
        md += ledger_line
    else:
        if not det.get("new_hits") and not ran_phases:
            # 🔴 检测抛异常时 `det` 也是 `{}`，与「检测成功但没有新信号」同形。
            # 必须先判异常，否则取数失败会被记成「确实没信号」（见 detection_error 处注释）。
            if detection_error:
                _record_skip("detection_failed")
                print("[cloud] 检测失败且本轮无时点信号，按「信号未知」静默（不是没有信号）",
                      file=sys.stderr)
            else:
                _record_skip("no_signal")
                print("[cloud] 本轮既无新增触板、也无新模式信号，不推", file=sys.stderr)
            return 0
        # 🔴 2026-11-23 老大点名：「通知太多废话，还是只通知打板其他策略完全没有」。
        # 触发仍靠新信号，但推送内容换成**六模式今天买了什么**——
        # 之前只有打板票 + 一行笔数 + 口径长句 + 账本摘要，其他模式全被压成「P3 2笔」。
        # 不印口径、不印账本摘要：那些是文档不是推荐。
        today = datetime.now(CST).strftime("%Y-%m-%d")
        picks = today_picks(today)
        body = mode_card.render_picks_only(picks)
        if not body:
            # 🔴 11-25：卡片只推过门模式（mode_card.PUSHABLE_STATES）。
            # 「不推」必须留下正证据，区分两种情况 —— 否则老大问「怎么没通知了」时，
            # 我自己都分不清是没信号、没成交、还是模式全不过门。
            code = _silence_reason(picks)
            _record_skip(code)
            n_fill = sum(len((r or {}).get("bought") or []) for r in picks.values())
            n_ok = sum(1 for s in mode_card.STRATEGIES if mode_card.is_pushable(s))
            if n_fill:
                print("[cloud] %d 笔成交全落在未过门/已否证模式上，按「只推过门」静默"
                      "（过门 %d/%d）" % (n_fill, n_ok, len(mode_card.STRATEGIES)),
                      file=sys.stderr)
            else:
                print("[cloud] 今日无成交，静默", file=sys.stderr)
            return 0
        md = "## 今日推荐 %s\n%s" % (datetime.now(CST).strftime("%H:%M"), body)

    if args.dry_run:
        print("[cloud] DRY-RUN（未推送）\n---\n%s" % md)
        return 0

    # 🔴 跨进程去重（11-24 修刷屏，详见 decide_push 上方注释）
    day = datetime.now(CST).strftime("%Y-%m-%d")
    kind = "recap" if args.recap else "intraday"
    codes = [str(it.get("code")) for rec in (picks or {}).values()
             for it in (rec.get("bought") or [])]
    state = load_push_state(day)
    go, why = decide_push(state, kind, md, codes, force=args.force)
    if not go:
        state["n_skipped"] = int(state.get("n_skipped") or 0) + 1
        save_push_state(day, state)
        _record_skip("duplicate")
        print("[cloud] 跳过推送：%s（今日累计跳过 %d 次）" % (why, state["n_skipped"]),
              file=sys.stderr)
        return 0

    ok = push_send(md)
    print("[cloud] push %s（%s）\n---\n%s" % ("OK" if ok else "FAIL", why, md))
    if ok:
        state["codes"] = sorted(set(state.get("codes") or []) | {c for c in codes if c})
        state.setdefault("hashes", {})[kind] = card_fingerprint(md)
        state["last_push_at"] = datetime.now(CST).strftime("%H:%M")
        state["n_skipped"] = 0
        save_push_state(day, state)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
