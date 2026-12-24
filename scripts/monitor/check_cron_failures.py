#!/usr/bin/env python3
"""检查定时任务的「日志里最近一轮是否失败」，失败则走备用通道告警（#740）。

与 `check_scheduler.py` 的分工
------------------------------
· `check_scheduler.py`：**有没有排期**（读 crontab）。
· 本脚本：**排期了但是不是在失败**（读日志最后一轮）。

两者缺一不可。2026-12-01 起 6 条 exclusion cron 连续 5 个交易日 `can't open file`
而无人发现，就是因为只有前者、没有后者。

用法::

    # 用默认任务清单（覆盖 runner 上的 data/ic/exclusion 六条）
    python3 scripts/monitor/check_cron_failures.py --dry-run

    # 只看指定日志
    python3 scripts/monitor/check_cron_failures.py \\
        --job "exclusion_h10:/opt/aqsp-runner/logs/exclusion_sleeve_h10.log:24" \\
        --dry-run

    # 真发告警（需要 .env 里有备用通道）
    python3 scripts/monitor/check_cron_failures.py

`--job` 格式：`label:log_path:max_age_hours[:expect_success_marker]`

退出码
------
0 = 无需告警，或告警已送达（含「已用相同签名发过」）
1 = 需要告警但所有备用通道都失败，或环境不足以判定
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

def _resolve_project_root() -> Path:
    """定位仓库根：先看 `AQSP_PROJECT_ROOT`，再按脚本位置向上找 `pyproject.toml`。

    🔴 不能直接 `parents[2]`：脚本被复制到 `/tmp` 做排查时会 `IndexError`
    （`/tmp/x.py` 只有 1 个 parent）。排查场景恰恰是最需要它工作的时候。
    """
    env_root = os.environ.get("AQSP_PROJECT_ROOT", "").strip()
    if env_root:
        p = Path(env_root).expanduser()
        if p.is_dir():
            return p.resolve()
    here = Path(__file__).resolve()
    for cand in (here.parent, *here.parents):
        if (cand / "pyproject.toml").is_file():
            return cand
    # 再退一层：<root>/scripts/monitor/x.py
    parents = here.parents
    return parents[2] if len(parents) > 2 else here.parent


_PROJECT_ROOT = _resolve_project_root()
if str(_PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT / "src"))

from aqsp.core.time import now_shanghai  # noqa: E402
from aqsp.monitor.cron_failure_watch import (  # noqa: E402
    STATUS_FAILING,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_STALE,
    STATUS_UNKNOWN,
    CronJob,
    build_markdown,
    check_jobs,
    summarize,
)

# runner 上的默认清单。每条都对应 crontab 里一条真实条目，`max_age_hours` 按
# 「工作日每天跑一次」留 24h + 余量；周末不跑时会被判 stale —— 所以调用方
# 应在周末用 `--skip-weekend` 或在 prod 侧只在交易日跑。
DEFAULT_RUNNER_JOBS: tuple[tuple[str, str, float], ...] = (
    ("data_update_3y", "/opt/aqsp-runner/logs/data_update_3y_cron.log", 26.0),
    ("ic_diagnosis", "/opt/aqsp-runner/logs/ic_diagnosis_cron.log", 26.0),
    ("exclusion_sleeve", "/opt/aqsp-runner/logs/exclusion_sleeve.log", 26.0),
    ("exclusion_h10", "/opt/aqsp-runner/logs/exclusion_sleeve_h10.log", 26.0),
    ("exclusion_h10_high", "/opt/aqsp-runner/logs/exclusion_sleeve_h10_high.log", 26.0),
    ("exclusion_h10_h20", "/opt/aqsp-runner/logs/exclusion_sleeve_h10_h20.log", 26.0),
    ("exclusion_h10_h30", "/opt/aqsp-runner/logs/exclusion_sleeve_h10_h30.log", 26.0),
    ("exclusion_h10_low", "/opt/aqsp-runner/logs/exclusion_sleeve_h10_low.log", 26.0),
)


def _parse_job(spec: str) -> CronJob:
    """`label:path:max_age[:expect_success_marker]`。path 里可能有冒号（少见），
    所以从右往左切最多 3 段。"""
    parts = spec.rsplit(":", 3)
    if len(parts) < 3:
        raise ValueError("--job 需要 label:path:max_age_hours，实际: %r" % spec)
    label, path, max_age = parts[0], parts[1], parts[2]
    expect = len(parts) == 4 and parts[3] in {"1", "true", "yes"}
    try:
        age = float(max_age)
    except ValueError as exc:
        raise ValueError("max_age_hours 不是数字: %r" % max_age) from exc
    return CronJob(label=label, log_path=Path(path), max_age_hours=age,
                   expect_success_marker=expect)


def _default_jobs() -> list[CronJob]:
    """默认清单：优先读**回流到本机**的日志副本，回落到 runner 绝对路径。

    🔴 为什么必须支持本地副本：检测器在 prod 上跑（prod 才有可用的备用告警通道），
    而日志在 runner 上。`scripts/data/fetch_cron_logs.sh` 会把尾部拉到
    `${AQSP_RUNTIME_DATA_ROOT}/cron_logs/`，本函数优先读那里。
    直接读 runner 绝对路径只在「在 runner 上本机跑」时成立。
    """
    local_root = os.environ.get("AQSP_CRON_LOG_ROOT", "").strip()
    if not local_root:
        data_root = Path(
            os.environ.get("AQSP_RUNTIME_DATA_ROOT", "").strip()
            or Path(os.environ.get("AQSP_PROJECT_ROOT", str(_PROJECT_ROOT))).expanduser()
            / "data"
        )
        local_root = str(data_root / "cron_logs")
    local_dir = Path(local_root)
    state_dir = local_dir / ".fetch_state"

    jobs: list[CronJob] = []
    for label, path, age in DEFAULT_RUNNER_JOBS:
        remote = Path(path)
        local = local_dir / remote.name
        # 本地副本存在就用它 —— 它才是「prod 能看到的最新状态」。
        # 同时绑定 `fetch_cron_logs.sh` 写的逐日志回流状态：回流中断/停跑时
        # 判 unknown，不让上次成功拉到的旧副本掩盖真实故障。
        # 仅对仓库内能核实的收尾行声明成功标记（`exclusion_paper_sleeve.py`
        # 与 `exclusion_paper_sleeve_h10.py` 均打印 `累积: ... t=`），
        # 让输出格式变更的失明进入 unknown 告警；其余 4 条日志的收尾格式
        # 无仓库证据，不盲猜，避免误报（仍由 fetch_state 与 stale 保护）。
        jobs.append(CronJob(
            label=label,
            log_path=local if local.exists() else remote,
            max_age_hours=age,
            expect_success_marker=label in {"exclusion_sleeve", "exclusion_h10"},
            fetch_state_path=(state_dir / (remote.name + ".json"))
            if local.exists() else None,
        ))
    return jobs


def notification_kind(verdicts: list) -> str:
    """告警去重 kind：只由「需要告警的任务集合」决定，定长且无尾部截断。

    同一批失败无论何时重复判定都得到同一个 kind ⇒ `reserve_notification` 不会
    重复发；任一任务新增/恢复/改变失败特征 ⇒ kind 改变 ⇒ 新告警必达。
    """
    sig_payload = "|".join(sorted(v.signature() for v in verdicts if v.needs_alert))
    return "cron_failures_" + hashlib.sha256(
        sig_payload.encode("utf-8")
    ).hexdigest()[:16]


def _load_dotenv_if_needed() -> None:
    """把 `.env` 灌进环境变量（只补未设置的键）。

    与 `alert_push_channel.py` 同一理由：`aqsp.notifier` 只读 `os.environ`，
    而凭证在 `.env` 里。不加载就一条通道都没有 ⇒ 会走「发不出去」分支。
    """
    env_path = Path(
        os.environ.get("AQSP_ENV_FILE", "").strip()
        or Path(os.environ.get("AQSP_PROJECT_ROOT", str(_PROJECT_ROOT))).expanduser() / ".env"
    )
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job", action="append", default=None,
                    help="label:log_path:max_age_hours[:expect_success_marker]，可重复")
    ap.add_argument("--dry-run", action="store_true", help="只判定并打印，不发送")
    ap.add_argument("--allow-missing", action="store_true",
                    help="把「日志不存在」当作正常（仅用于尚未首次运行的任务）")
    ap.add_argument("--quiet-ok", action="store_true", help="正常时不打印明细")
    args = ap.parse_args(argv)

    try:
        jobs = [_parse_job(s) for s in args.job] if args.job else _default_jobs()
    except ValueError as exc:
        print("[cron-watch] 参数错误: %s" % exc, file=sys.stderr)
        return 1

    if not jobs:
        print("[cron-watch] 没有可检查的任务（--job 为空且默认清单为空）", file=sys.stderr)
        return 1

    verdicts = check_jobs(jobs, now_shanghai())
    counts = summarize(verdicts)

    for v in verdicts:
        if args.quiet_ok and v.status == STATUS_OK:
            continue
        age = "—" if v.age_hours is None else "%.1fh" % v.age_hours
        print("[cron-watch] %-22s %-8s age=%-8s runs=%-3d %s"
              % (v.label, v.status, age, v.run_count, v.reason))
        if v.excerpt:
            for line in v.excerpt.splitlines()[:3]:
                print("             | %s" % line)

    print("[cron-watch] 汇总: ok=%d failing=%d unknown=%d stale=%d missing=%d"
          % (counts[STATUS_OK], counts[STATUS_FAILING], counts[STATUS_UNKNOWN],
             counts[STATUS_STALE], counts[STATUS_MISSING]))
    stale_alerts = [v for v in verdicts
                    if v.status == STATUS_STALE and v.stale_alert]
    if stale_alerts:
        print("[cron-watch] 其中 %d 个任务停跑已超阈值（按事故告警）：%s"
              % (len(stale_alerts), "、".join(v.label for v in stale_alerts)))

    actionable = [v for v in verdicts if v.needs_alert]
    if args.allow_missing:
        actionable = [v for v in actionable if v.status != STATUS_MISSING]
    if not actionable:
        print("[cron-watch] 无需告警")
        return 0

    md = build_markdown(verdicts, threshold_hours=0.0)
    if args.dry_run:
        print("[cron-watch] DRY-RUN（未发送）\n---\n%s" % md)
        return 0

    _load_dotenv_if_needed()

    try:
        from aqsp.notification_runtime import (
            dispatch_notification_once,
            notification_state_path,
        )
        from aqsp.notifier import configured_notification_channels
    except Exception as exc:  # noqa: BLE001
        print("[cron-watch] 无法加载通知模块: %s" % exc, file=sys.stderr)
        return 1

    if not configured_notification_channels():
        print("[cron-watch] 🔴 没有任何备用通道配置（SERVERCHAN_SENDKEY / BARK_URL / "
              "TELEGRAM_* 等）", file=sys.stderr)
        print("[cron-watch] ⇒ 需要告警但发不出去。这不等于「无需告警」。", file=sys.stderr)
        return 1

    kind = notification_kind(verdicts)
    mode = os.environ.get("AQSP_NOTIFY_MODE", "summary").strip().lower() or "summary"
    results = dispatch_notification_once(
        md,
        mode=mode,
        prefix="alert cron-failures",
        kind=kind,
        state_path=notification_state_path("data/notify_state.json"),
    )
    if not results:
        print("[cron-watch] 今日已用相同签名告警过，跳过重发")
        return 0
    if any(r.ok for r in results):
        print("[cron-watch] 告警已送达：%s"
              % ", ".join(r.channel for r in results if r.ok))
        return 0
    print("[cron-watch] 🔴 所有备用通道都失败，告警未送达（%s）"
          % ", ".join("%s=%s" % (r.channel, r.detail) for r in results),
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
