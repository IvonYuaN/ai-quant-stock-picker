#!/usr/bin/env python3
"""推送通道连续失败告警（#728）—— 走**另一条**通道告诉老大「主通道坏了」。

为什么需要这个脚本
------------------
2026-11-25 起，runner 上的企业微信机器人「消息」权限过期（`errcode 850003`），
**连续 8 个交易日、18 次推送全部失败**，而没有人发现。原因是：
  · 失败只写在 runner 的 `cron.log`，prod 看不到；
  · `push_health.json` 跨天重置，每天看都只是「今天失败 2 次」，像偶发；
  · 面板上 `fail_count>0` 不区分「今天抖一下」和「已经坏了一周」。

#662 补了回流、M35/M36 补了台账与可操作错误摘要，但**告警本身仍然缺失** ——
因为通知渠道（企微机器人）就是坏的那个。所以这里必须走**别的通道**
（serverchan / 企业微信 webhook / telegram / bark / pushplus，见 `aqsp.notifier`）。

设计要点
--------
1. **只读 prod 侧回流产物**，不 ssh、不检测、不推送业务内容。
2. **三态必须可区分**：台账不存在 / 有台账但未连续失败 / 连续失败 —— 三者输出不同，
   且「台账不存在」绝不打印成「一切正常」。
3. **不重复骚扰**：同一天同一 streak 只告警一次（`AQSP_NOTIFY_STATE_PATH` 去重，
   `kind` 里带上 streak 天数，天数变化才会再发）。
4. 退出码：0 = 无需告警或告警已送达；1 = 需要告警但所有通道都失败。
   调用方（cron）按 best-effort 处理，不因它阻断别的事。

用法::

    python3 scripts/monitor/alert_push_channel.py            # 正常检查
    python3 scripts/monitor/alert_push_channel.py --dry-run  # 只判定并打印，不发
    python3 scripts/monitor/alert_push_channel.py --threshold 2
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

DEFAULT_THRESHOLD = 2   # 连续 2 个交易日失败就值得看一眼（1 天可能只是抖动）
KEEP_DAYS = 120


def _runtime_data_root() -> Path:
    """与 `fetch_push_health.sh` / `push_health_bridge._path` 同源的解析规则。"""
    raw = os.environ.get("AQSP_RUNTIME_DATA_ROOT", "").strip()
    if raw:
        p = Path(raw).expanduser()
        if p.is_absolute():
            return p
    return Path(os.environ.get("AQSP_PROJECT_ROOT", str(_PROJECT_ROOT))).expanduser() / "data"


def _fail_log_path() -> Path:
    raw = os.environ.get("AQSP_PUSH_FAIL_LOG", "").strip()
    if raw:
        return Path(raw).expanduser()
    return _runtime_data_root() / "push_failures.jsonl"


def read_streak(path: Path) -> dict:
    """从台账算连续失败天数。

    🔴 与 `research/shortline_cloud.failure_streak()` **同一口径**：只看最后一条
    成功之后的失败日，同一天多次失败算一天。两边必须一致，否则 prod 告警和 runner
    面板会各说各话（这边说「坏了 3 天」、页面说「2 天」）。
    """
    out = {
        "known": False,
        "last_ok_date": None,
        "fail_days": [],
        "consecutive_fail_days": 0,
        "last_error": "",
        "errcode": None,
        "source": str(path),
    }
    if not path.exists():
        return out
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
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


def build_markdown(st: dict, threshold: int) -> str:
    """告警正文。**必须**带上「怎么修」—— 光说「推送坏了」等于没说（M36 同理）。"""
    n = st["consecutive_fail_days"]
    lines = [
        "# ⚠️ 短线推送通道连续失败 %d 个交易日" % n,
        "",
        "- 连续失败天数：**%d**（阈值 %d）" % (n, threshold),
        "- 失败区间：%s ~ %s" % (st["fail_days"][0], st["fail_days"][-1]),
        "- 上次成功：%s" % (st["last_ok_date"] or "台账起点（窗口内无成功记录）"),
    ]
    if st.get("errcode"):
        lines.append("- 错误码：`errcode=%s`" % st["errcode"])
    if st.get("last_error"):
        lines += ["", "**最近错误**：", "", "```", st["last_error"][:500], "```"]
    lines += [
        "",
        "## 影响",
        "",
        "盘中「今日推荐」与收盘复盘**都没有送达**。注意：当前闸门下 0 个模式过门，"
        "盘中本来也可能静默 —— 但收盘复盘**每天必定尝试推送一次**，所以连续多日"
        "失败一定是通道问题，不是「没信号」。",
        "",
        "## 怎么办",
        "",
    ]
    if st.get("errcode") == 850003:
        lines += [
            "企微智能机器人的「消息」使用权限**有有效期**，到期需创建者重新授权：",
            "",
            "https://work.weixin.qq.com/ai/aiHelper/authorizationList"
            "?from=chat&forceInnerBrowser=1&aibotid=33776999438284667&type=6",
            "",
            "（链接带时效，失效时重新触发一次发送即可在 `help_message` 里取到新的。）",
        ]
    else:
        lines += [
            "1. `python3 research/shortline_cloud.py --health` 看台账与最近错误；",
            "2. `wecom-cli identity whoami` 确认授权文件还在；",
            "3. 检查 runner 上 `shortline/cron.log` 最近几轮的输出。",
        ]
    lines += ["", "---", "", "> 本告警走**备用通道**发送（主通道就是坏的那个）。"]
    return "\n".join(lines)


def _trim(path: Path) -> None:
    """裁剪台账（与 runner 侧同窗口）。防止 prod 副本无限增长。"""
    try:
        from aqsp.core.time import now_shanghai
    except Exception:  # noqa: BLE001
        return
    cutoff = (now_shanghai() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    kept = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            d = str(json.loads(line).get("date") or "")
        except (ValueError, json.JSONDecodeError):
            continue
        if d >= cutoff:
            kept.append(line)
    if len(kept) == len(lines):
        return
    try:
        path.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD,
                    help="连续失败多少个交易日触发告警（默认 %d）" % DEFAULT_THRESHOLD)
    ap.add_argument("--dry-run", action="store_true", help="只判定并打印，不发送")
    args = ap.parse_args(argv)

    path = _fail_log_path()
    st = read_streak(path)

    # ── 三态必须可区分 ──
    if not st["known"]:
        print("[alert] 台账不存在或为空：%s" % path)
        print("[alert] ⇒ 「没有台账」不等于「推送正常」，本次不判定（不告警也不宣称健康）")
        return 0

    n = st["consecutive_fail_days"]
    print("[alert] 连续失败 %d 天（阈值 %d）；上次成功 %s；台账 %d 行来源 %s"
          % (n, args.threshold, st["last_ok_date"] or "—",
             len(st["fail_days"]), path))

    if n < max(args.threshold, 1):
        print("[alert] 未达阈值，不告警")
        return 0

    md = build_markdown(st, args.threshold)
    if args.dry_run:
        print("[alert] DRY-RUN（未发送）\n---\n%s" % md)
        return 0

    try:
        from aqsp.notification_runtime import (
            dispatch_notification_once,
            notification_state_path,
        )
    except Exception as e:  # noqa: BLE001
        print("[alert] 无法加载通知模块: %s" % e, file=sys.stderr)
        return 1

    # `kind` 带上 streak 天数：同一天重复跑不会重发，但天数增加时会再发一次
    # （否则「坏了 2 天」告过警后，「坏了 5 天」就没人提了）。
    kind = "push_channel_down_%dd" % n
    mode = os.environ.get("AQSP_NOTIFY_MODE", "summary").strip().lower() or "summary"
    results = dispatch_notification_once(
        md,
        mode=mode,
        prefix="alert push-channel",
        kind=kind,
        state_path=notification_state_path("data/notify_state.json"),
    )
    if not results:
        # 全被去重拦下，或没有任何通道配置 —— 两者都不是「告警已送达」。
        print("[alert] 未发送（已告警过或没有可用备用通道）")
        return 0
    if any(r.ok for r in results):
        _trim(path)
        return 0
    print("[alert] 🔴 所有备用通道都失败，告警未送达", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
