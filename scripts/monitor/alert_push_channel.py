#!/usr/bin/env python3
"""推送通道连续失败告警（#728）—— 走**另一条**通道告诉老大「主通道坏了」。

为什么需要这个脚本
------------------
2026-11-25 起，runner 上的推送通道（当时是企业微信机器人）权限过期
（`errcode 850003`），**连续 8 个交易日、18 次推送全部失败**，而没有人发现。原因是：
  · 失败只写在 runner 的 `cron.log`，prod 看不到；
  · `push_health.json` 跨天重置，每天看都只是「今天失败 2 次」，像偶发；
  · 面板上 `fail_count>0` 不区分「今天抖一下」和「已经坏了一周」。

#662 补了回流、M35/M36 补了台账与可操作错误摘要，但**告警本身仍然缺失** ——
因为通知渠道就是坏的那个。所以这里必须走**别的通道**（`aqsp.notifier`
里配置的任意一条，当前 prod 可用的是 serverchan）。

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


def _load_dotenv_if_needed() -> None:
    """把 `<project>/.env` 灌进环境变量（只补**未设置**的键）。

    🔴 为什么必须自己加载：`aqsp.notifier.configured_notification_channels()` 读的是
    **`os.environ`**，而 prod 的凭证只写在 `/opt/aqsp/.env` 里。实测（12-08）：

        $ python -c "... configured_notification_channels()"
        channels: ()                       # 未加载 .env ⇒ 一条通道都没有
        $ set -a; . ./.env; set +a; python -c "..."
        channels: ('serverchan',)          # 加载后才可用

    经 `bt_task.sh` 调用时它文件头已经 `source .env`，所以平时看不出问题；
    但手工排查（`python3 scripts/monitor/alert_push_channel.py`）时环境是空的，
    脚本会走「没有可用备用通道」分支、返回 0 —— **看起来像「无需告警」，实际是
    「告警根本发不出去」**。这正是本脚本要防的那类静默失败，不能自己先犯。

    已显式导出的环境变量优先（`setdefault` 语义），免得把调用方刻意覆盖的值改回去。
    """
    env_path = Path(os.environ.get("AQSP_ENV_FILE", "").strip() or (
        Path(os.environ.get("AQSP_PROJECT_ROOT", str(_PROJECT_ROOT))).expanduser() / ".env"
    ))
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        # 读不到 .env 不是致命错 —— 后面通道为空时会明确报出来，而不是假装成功。
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ[key] = value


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
        # 🔴 字段名是 `errcode`（台账列名，跨通道沿用），但**值的来源随通道而变**：
        # 旧企微是 `errcode=850003`，Server酱 是 `code=40001`。这里印「错误码：`40001`」
        # 而不是「errcode=40001」—— 后者会让人去 Server酱 文档里找一个根本不存在的
        # `errcode` 字段。台账列名保持 `errcode` 是为了兼容已回流的历史副本。
        lines.append("- 错误码：`%s`" % st["errcode"])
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
        # 历史错误码：旧的企微机器人通道（已于 2026-12-08 移除）。台账里仍可能
        # 留着这条，照实说明「这条通道已经不在了」，别让人去找早已删掉的东西。
        lines += [
            "错误码 850003 来自**已移除的**企微机器人通道（2026-12-08 起推送改走 Server酱）。",
            "",
            "⇒ 若台账最近仍记 850003，说明 runner 上的 `shortline_cloud.py` 还是旧版，"
            "需要同步部署；新版失败码会变成 Server酱 的 `code=`。",
            "",
            "当前通道的排查：",
            "",
            "1. `python3 research/shortline_cloud.py --health` 看台账与最近错误；",
            "2. 在 runner 上确认 `SERVERCHAN_SENDKEY` 可用"
            "（环境变量或 `shortline/serverchan_sendkey`）；",
            "3. 检查 runner 上 `shortline/cron.log` 最近几轮的输出。",
        ]
    else:
        lines += [
            "1. `python3 research/shortline_cloud.py --health` 看台账与最近错误；",
            "2. 在 runner 上确认 `SERVERCHAN_SENDKEY` 可用"
            "（环境变量或 `shortline/serverchan_sendkey`）；",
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

    # 凭证在 `.env` 里，而 notifier 只读 os.environ —— 不加载就一条通道都没有。
    _load_dotenv_if_needed()

    try:
        from aqsp.notifier import configured_notification_channels
        from aqsp.notification_runtime import (
            dispatch_notification_once,
            notification_state_path,
        )
    except Exception as e:  # noqa: BLE001
        print("[alert] 无法加载通知模块: %s" % e, file=sys.stderr)
        return 1

    # 🔴 「一条备用通道都没配」必须报失败，不能当成「无需告警」返回 0。
    # 否则最坏情况是：主通道挂了 + 备用通道没配 ⇒ 脚本安静地成功退出，
    # 老大以为「没有告警就说明没事」，实际是一条告警都没发出去 ——
    # 这正是 #728 要消灭的那种静默失败。
    channels = configured_notification_channels()
    if not channels:
        print("[alert] 🔴 没有任何备用通道配置（检查 .env 的 SERVERCHAN_SENDKEY / "
              "TELEGRAM_* / BARK_URL / PUSHPLUS_TOKEN / FEISHU_WEBHOOK_URL 等）",
              file=sys.stderr)
        print("[alert] ⇒ 需要告警但发不出去。这不等于「无需告警」。", file=sys.stderr)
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
        # 走到这里说明有通道配置但 `dispatch_notification_once` 一条都没试 ——
        # 唯一原因是去重拦下（今天已经用同样 streak 发过）。那算正常。
        print("[alert] 今日已用相同 streak（%dd）告警过，跳过重发" % n)
        return 0
    if any(r.ok for r in results):
        _trim(path)
        print("[alert] 告警已送达：%s"
              % ", ".join(r.channel for r in results if r.ok))
        return 0
    print("[alert] 🔴 所有备用通道都失败，告警未送达（通道 %s）"
          % ", ".join("%s=%s" % (r.channel, r.detail) for r in results), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
