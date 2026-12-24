"""定时任务「配置了但每天在失败」的检测（#740）。

为什么需要这个模块
------------------
`check_scheduler.py` 能回答「这个任务有没有被排期」，但**回答不了「它跑成功了吗」**。
2026-12-01 起，runner 上 6 条 `exclusion_paper_sleeve*` cron 硬编码了某个已被替换的
release sha，每天报 `can't open file ...`，**连续空转 5 个交易日没有任何告警** ——
因为：

  · 报错只 `>>` 追加到各自日志，没人读；
  · crontab 本身完全正常（`crontab -l` 看不出任何问题）；
  · 没有任何机制把「日志里出现了失败」变成「有人知道」。

而且这类日志是**只追加不轮转**的：修复之后旧报错行仍然留在文件里，`grep` 一下
永远能看到 `can't open file`。所以本模块的核心不是「日志里有没有报错」，而是
**「最近一次运行有没有报错」** —— 必须按运行轮次切分，而不是整文件扫描。

三态（与 #650–#692 的数据诚实性同构，缺一不可）
------------------------------------------------
1. `missing` —— 日志文件不存在。可能是任务从未跑过，也可能是日志路径配错。
   **不能**当成「正常」。
2. `stale` —— 文件在，但 mtime 超出该任务的期望周期。任务停了。
3. `failing` —— 最近一轮运行里有失败特征。
4. `ok` —— 最近一轮运行无失败特征。

另有一个独立维度 `unknown`：任务声明了「每轮都该打印某条成功标记」，但最近一轮
里既没有成功标记也没有失败特征 —— 说明**输出格式变了**，检测器失明了；
或 `fetch_cron_logs.sh` 的逐日志回流状态为 `ok=false` / 回流本身已超期 ——
说明旧副本不能代表最新状态。这两种都必须单列，不能并入 `ok`
（否则检测器自己就成了静默失败源）。

设计要点
--------
1. **纯读**：不 ssh、不执行任务、不改任何东西。日志与回流状态由调用方准备好路径。
2. **按轮次切分**：`split_runs()` 用「成功标记」或「时间戳行」把追加日志切成多轮，
   只看最后一轮。没有轮次标记时退化为「整个文件算一轮」并明确报出来。
3. **失败特征可配**：默认覆盖 Python traceback、`can't open file`、
   `No such file or directory`、`command not found`、`ModuleNotFoundError` 等
   实际踩过的坑（每一条都有出处，见 `DEFAULT_FAILURE_PATTERNS`）。
4. **不重复骚扰**：与 `alert_push_channel.py` 同一套去重（`kind` 里带失败签名）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import re
from pathlib import Path
from typing import Iterable, Sequence

# 每条都有实际出处 —— 不要凭想象加，加了只会制造噪音。
DEFAULT_FAILURE_PATTERNS: tuple[str, ...] = (
    # 2026-12-01~12-07 exclusion cron 空转 5 个交易日的原样报错
    r"can't open file",
    # 同类：脚本被 GC / 路径配错 / release 切换
    r"No such file or directory",
    # Python 未捕获异常
    r"Traceback \(most recent call last\)",
    # 依赖缺失（venv 用错解释器）
    r"ModuleNotFoundError",
    r"ImportError",
    # shell 层
    r"command not found",
    r"Permission denied",
    # 明确的应用层失败标记（本项目脚本的既有约定）
    r"\[ERROR\]",
    r"\[FATAL\]",
    # 数据链路失败（#693 变体刷新连续 5 日失败的原样形态）
    r"DataError",
    r"FreshnessError",
)

# 「这一轮开始了」的标记行。有了它，切轮就不必靠「失败→成功」猜顺序。
#
# 🔴 为什么必须有它：真实日志一轮的开头是 `DB 最新可记录: <日期>（T）…`，
# 而上一轮失败时**不会**打印这一行（进程直接崩在 import 阶段），
# 于是「失败行 + 下一轮开头行 + 成功收尾行」会黏成一轮，把失败算进最新一轮。
# 有了开头行，失败行自然被切进它自己那一轮。
#
# 🔴 这里**故意不放**通用时间戳正则。日志里几乎每行都带时间戳，把它当开头行
# 等于「每行一轮」，而最后一轮就只剩最后一行 —— 前面几行的失败全部看不见。
# 时间戳只在「同一轮内」出现，是轮内行的特征，不是轮次边界的特征。
DEFAULT_RUN_START_PATTERNS: tuple[str, ...] = (
    r"^DB 最新",
    r"^={3,}",  # 分隔线式轮次头
    r"^--- .* ---$",
)

# 「这一轮跑成功了」的正向证据。**必须**是该任务每轮结束时打印的**收尾行**。
#
# 🔴 不要把「过程行」放进来。`累积:` 是每轮输出的一段，但它和失败行同属一轮
# （2026-12-10 实测：`累积:` → 两行 `can't open file` → 下一轮 `累积:`），
# 拿它当轮次结束标记会把「失败 + 紧邻的成功行」错误地拆成两轮，把失败藏起来。
# 收尾行 = 该轮最后一行，出现它才说明这一轮走到了终点。
DEFAULT_SUCCESS_PATTERNS: tuple[str, ...] = (
    r"\[ok\]",
    r"\[OK\]",
    r"\[export\]",
    r"^累积:.*t=",  # exclusion 系脚本的最终汇总行（带 t 值即结尾）
)

# 一轮的开头标记：带日期的行。`split_runs()` 在找不到成功标记时用它兜底。
_RUN_HEADER_RE = re.compile(
    r"^\s*\[?\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", re.MULTILINE
)

STATUS_MISSING = "missing"
STATUS_STALE = "stale"
STATUS_FAILING = "failing"
STATUS_OK = "ok"
STATUS_UNKNOWN = "unknown"


@dataclass(frozen=True)
class CronJob:
    """一个待检测的定时任务。

    `label` 只用于输出；`log_path` 是**调用方**解析好的绝对路径（本模块不猜路径）。
    `max_age_hours` 是该任务的期望周期上限：超过就判 `stale`。
    """

    label: str
    log_path: Path
    max_age_hours: float
    expect_success_marker: bool = False
    # 回流状态文件（`fetch_cron_logs.sh` 写）；存在时优先于旧日志副本判定，
    # 防止「回流中断」被上次成功拉到的旧副本掩盖。
    fetch_state_path: Path | None = None
    # 停跑超过这个小时数才升级为告警（`stale` 状态本身只用于展示）。
    #
    # 🔴 为什么要有第二级阈值：这些任务按工作日跑（`max_age_hours=26`），
    # 周末不跑就会自然「超期」。若 26h 一到就告警，周末必然刷屏 ⇒ 真告警被噪声淹没。
    # 72h 覆盖「周五跑完 → 周一上午」的正常间隔（≤64h），连续 3 天没更新才升级。
    stale_alert_after_hours: float = 72.0
    failure_patterns: tuple[str, ...] = DEFAULT_FAILURE_PATTERNS
    success_patterns: tuple[str, ...] = DEFAULT_SUCCESS_PATTERNS
    start_patterns: tuple[str, ...] = DEFAULT_RUN_START_PATTERNS


@dataclass
class JobVerdict:
    label: str
    status: str
    log_path: str
    age_hours: float | None = None
    run_lines: int = 0
    run_count: int = 0
    failures: list[str] = field(default_factory=list)
    # 失败原文片段，给人看的
    excerpt: str = ""
    reason: str = ""
    # `stale` 是否已升级为告警（停跑超过 `stale_alert_after_hours`）。
    stale_alert: bool = False

    @property
    def needs_alert(self) -> bool:
        """`unknown` 也要告警 —— 检测器失明本身就是故障。

        `stale` 平时只用于展示（周末不跑必然超期），但停跑超过
        `stale_alert_after_hours` 就是真事故（数据链断了几天没人知道），
        必须升级为告警。
        """
        if self.stale_alert:
            return True
        return self.status in {STATUS_FAILING, STATUS_UNKNOWN}

    def signature(self) -> str:
        """去重签名：同一任务同一状态同一批失败特征只告警一次。"""
        return "%s:%s:%s" % (self.label, self.status, ",".join(sorted(self.failures)))


def _compile(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(p) for p in patterns]


def lines_iter(text: str) -> list[str]:
    """单独抽出便于测试替换；保持与 `str.splitlines()` 一致。"""
    return text.splitlines()


def split_runs(
    text: str,
    success_patterns: Sequence[str] = DEFAULT_SUCCESS_PATTERNS,
    failure_patterns: Sequence[str] = DEFAULT_FAILURE_PATTERNS,
    start_patterns: Sequence[str] = DEFAULT_RUN_START_PATTERNS,
) -> list[list[str]]:
    """把只追加的日志切成「运行轮次」。

    🔴 这是本模块的关键。日志是 `>>` 追加的，修复后的成功输出**不会**删除
    之前的报错行。整文件 `grep can't open file` 永远命中，于是只能看「最后一轮」。
    实测（2026-12-10）`exclusion_sleeve_h10.log` 8 行里第 4、5 行是 12-07 的报错，
    第 6–8 行是 12-09 的成功 —— 只看最后一轮才是正确判读。

    切分策略：
      1. **开头行**（`DEFAULT_RUN_START_PATTERNS`）出现 ⇒ 先收掉上一轮、开新轮。
         这是最可靠的边界：每轮开头一行，不多不少。
      2. **收尾行**（`DEFAULT_SUCCESS_PATTERNS`）出现 ⇒ 本轮结束。
      3. 两条都没命中 ⇒ 整个文本算一轮。

    🔴 踩过的三个坑（都让检测器**静默漏报**，比不检测更糟）：
      · 把 `累积:`（过程行）当轮次终点 ⇒「失败 + 紧邻的成功行」被拆成两轮，
        最后一轮是成功，失败被藏起来。
      · 只靠「失败→成功」猜边界 ⇒ 失败轮后紧跟下一轮的 `DB 最新…` 开头行，
        整段黏成一轮，失败又被算进最新一轮。
      · 把每行时间戳都当开头行 ⇒ 每行一轮，最后一轮只剩最后一行，
        前面几行的失败全部看不见。
    """
    if not text.strip():
        return []
    succ = _compile(success_patterns)
    start = _compile(start_patterns)
    runs: list[list[str]] = []
    current: list[str] = []
    for line in lines_iter(text):
        if current and any(p.search(line) for p in start):
            runs.append(current)
            current = []
        current.append(line)
        if any(p.search(line) for p in succ):
            runs.append(current)
            current = []
    if current:
        # 尾部残留（最新一轮尚未出现收尾行）必须单独成轮 ——
        # 那正是「正在失败」的现场。
        runs.append(current)
    return runs


def _check_fetch_state(job: CronJob, now: datetime) -> JobVerdict | None:
    """核对回流状态；返回非 None 时**直接**作为判定，不读旧日志副本。

    C 线隔离回放暴露的两类失明：
      · 回流中断时只保留旧副本 ⇒ 上次成功的旧内容把新失败掩盖成 ok；
      · 回流本身停跑但旧副本还在 ⇒ 旧内容仍被当成「今天健康」。
    两者都必须判 `unknown`（独立一态，needs_alert=True），而不是 ok 或 stale。
    状态文件不存在时返回 None（兼容直接在日志所在机器判定的场景）。
    """
    state_path = job.fetch_state_path
    if state_path is None or not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return JobVerdict(
            label=job.label,
            status=STATUS_UNKNOWN,
            log_path=str(job.log_path),
            failures=["fetch:invalid_state"],
            reason="回流状态文件损坏：%s" % exc,
        )
    if not isinstance(state, dict):
        return JobVerdict(
            label=job.label,
            status=STATUS_UNKNOWN,
            log_path=str(job.log_path),
            failures=["fetch:invalid_state"],
            reason="回流状态文件格式非法",
        )
    if state.get("ok") is not True:
        reason = str(state.get("reason") or "unknown fetch failure")
        return JobVerdict(
            label=job.label,
            status=STATUS_UNKNOWN,
            log_path=str(job.log_path),
            failures=["fetch:%s" % reason],
            reason="回流中断，旧副本不能代表最新状态：%s" % reason,
        )
    epoch = state.get("fetched_at_epoch")
    if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
        age_hours = max(0.0, (now.timestamp() - float(epoch)) / 3600.0)
        if age_hours > job.max_age_hours:
            return JobVerdict(
                label=job.label,
                status=STATUS_UNKNOWN,
                log_path=str(job.log_path),
                age_hours=age_hours,
                failures=["fetch:stale"],
                reason="回流已 %.1fh 未发生（上限 %.1fh）：旧副本不可信"
                % (age_hours, job.max_age_hours),
            )
    return None


def check_job(job: CronJob, now: datetime) -> JobVerdict:
    """判定单个任务。`now` 必须由调用方传入（禁止裸 `datetime.now()`）。"""
    fetch_verdict = _check_fetch_state(job, now)
    if fetch_verdict is not None:
        return fetch_verdict
    path = job.log_path
    if not path.exists():
        return JobVerdict(
            label=job.label,
            status=STATUS_MISSING,
            log_path=str(path),
            reason="日志不存在：任务从未运行，或日志路径配错",
        )

    try:
        age_hours = max(0.0, (now.timestamp() - path.stat().st_mtime) / 3600.0)
    except OSError as exc:
        return JobVerdict(
            label=job.label,
            status=STATUS_UNKNOWN,
            log_path=str(path),
            reason="无法读取 mtime: %s" % exc,
        )

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return JobVerdict(
            label=job.label,
            status=STATUS_UNKNOWN,
            log_path=str(path),
            age_hours=age_hours,
            reason="无法读取日志: %s" % exc,
        )

    runs = split_runs(text, job.success_patterns, job.failure_patterns,
                      job.start_patterns)
    last_run = runs[-1] if runs else []

    # stale 优先于 failing：任务根本没在跑时，讨论「上一轮失败」没有意义。
    if age_hours > job.max_age_hours:
        escalate = age_hours > job.stale_alert_after_hours
        reason = "日志 %.1fh 未更新（上限 %.1fh）：任务可能已停跑" % (
            age_hours, job.max_age_hours)
        if escalate:
            reason += "；已超过 %.1fh 停跑线，按事故告警" % job.stale_alert_after_hours
        return JobVerdict(
            label=job.label,
            status=STATUS_STALE,
            log_path=str(path),
            age_hours=age_hours,
            run_lines=len(last_run),
            run_count=len(runs),
            reason=reason,
            stale_alert=escalate,
        )

    fail_res = _compile(job.failure_patterns)
    hits: list[str] = []
    excerpt_lines: list[str] = []
    for line in last_run:
        matched = [p.pattern for p in fail_res if p.search(line)]
        if matched:
            hits.extend(matched)
            excerpt_lines.append(line.strip())

    if hits:
        return JobVerdict(
            label=job.label,
            status=STATUS_FAILING,
            log_path=str(path),
            age_hours=age_hours,
            run_lines=len(last_run),
            run_count=len(runs),
            failures=sorted(set(hits)),
            excerpt="\n".join(excerpt_lines[:8]),
            reason="最近一轮运行含失败特征",
        )

    if job.expect_success_marker:
        succ_res = _compile(job.success_patterns)
        # 🔴 必须逐行匹配：`DEFAULT_SUCCESS_PATTERNS` 含 `^` 行首锚定，
        # 对整段 last_text 做 search 时只有第一行能命中等价锚点，
        # 第二行的 `累积: ... t=` 收尾行会被漏掉 ⇒ 开 marker 后全判 unknown（失明）。
        if not any(p.search(line) for line in last_run for p in succ_res):
            return JobVerdict(
                label=job.label,
                status=STATUS_UNKNOWN,
                log_path=str(path),
                age_hours=age_hours,
                run_lines=len(last_run),
                run_count=len(runs),
                reason="最近一轮既无成功标记也无失败特征：输出格式可能已变，检测器失明",
            )

    return JobVerdict(
        label=job.label,
        status=STATUS_OK,
        log_path=str(path),
        age_hours=age_hours,
        run_lines=len(last_run),
        run_count=len(runs),
        reason="最近一轮运行正常",
    )


def check_jobs(jobs: Sequence[CronJob], now: datetime) -> list[JobVerdict]:
    return [check_job(job, now) for job in jobs]


def summarize(verdicts: Sequence[JobVerdict]) -> dict[str, int]:
    """按状态计数。**必须**包含全部五种状态键，缺任何一个都让调用方误以为「没有」。"""
    out = {
        STATUS_OK: 0,
        STATUS_FAILING: 0,
        STATUS_STALE: 0,
        STATUS_MISSING: 0,
        STATUS_UNKNOWN: 0,
    }
    for v in verdicts:
        out[v.status] = out.get(v.status, 0) + 1
    return out


def build_markdown(verdicts: Sequence[JobVerdict], threshold_hours: float) -> str:
    """告警正文。必须带「哪个任务、错在哪、怎么修」。"""
    bad = [v for v in verdicts if v.needs_alert]
    # 已升级为告警的 stale 已经在上面的明细里，这里只列「仅展示、不告警」的停跑项。
    stale = [v for v in verdicts
             if v.status == STATUS_STALE and not v.stale_alert]
    missing = [v for v in verdicts if v.status == STATUS_MISSING]
    counts = summarize(verdicts)

    lines = [
        "# ⚠️ 定时任务异常 %d 个" % len(bad),
        "",
        "| 状态 | 数量 |",
        "| --- | --- |",
        "| 失败 | %d |" % counts[STATUS_FAILING],
        "| 失明（无法判定） | %d |" % counts[STATUS_UNKNOWN],
        "| 停跑（超期未更新） | %d |" % counts[STATUS_STALE],
        "| 日志缺失 | %d |" % counts[STATUS_MISSING],
        "| 正常 | %d |" % counts[STATUS_OK],
        "",
    ]
    for v in bad:
        lines += [
            "## %s —— %s" % (v.label, v.status),
            "",
            "- 日志：`%s`" % v.log_path,
            "- 原因：%s" % v.reason,
        ]
        if v.age_hours is not None:
            lines.append("- 最近更新：%.1f 小时前" % v.age_hours)
        if v.run_count:
            lines.append("- 日志共 %d 轮，本次只看最后一轮（%d 行）"
                         % (v.run_count, v.run_lines))
        if v.failures:
            lines.append("- 命中特征：%s" % "、".join("`%s`" % f for f in v.failures))
        if v.excerpt:
            lines += ["", "```", v.excerpt[:800], "```"]
        lines.append("")

    if stale or missing:
        lines += ["## 停跑 / 缺失", ""]
        for v in stale + missing:
            lines.append("- `%s`：%s" % (v.label, v.reason))
        lines.append("")

    lines += [
        "## 为什么这个告警重要",
        "",
        "crontab 配置正确**不等于**任务在成功运行。2026-12-01 起 6 条 exclusion cron",
        "每天报 `can't open file`，连续 5 个交易日空转，`crontab -l` 却完全正常 ——",
        "没有任何机制把「日志里的失败」变成「有人知道」。",
        "",
        "## 怎么办",
        "",
        "1. 先看上面引用的日志原文，判断是路径 / 依赖 / 数据问题；",
        "2. 路径类（`can't open file`、`No such file or directory`）：确认 cron 用的是",
        "   `aqsp-scheduler-current` 软链而不是写死的 release sha；",
        "3. 依赖类（`ModuleNotFoundError`）：确认 cron 用的是正确的 venv 解释器；",
        "4. 数据类（`DataError` / `FreshnessError`）：先看数据新鲜度再谈任务本身；",
        "5. 修完手工跑一次，确认最后一轮无失败特征。",
        "6. 停跑类（stale）：确认 crontab 条目还在、`aqsp-scheduler-current` 软链已更新、",
        "   机器负载没有把任务挤掉（看 runner 的 load1 与任务被杀记录）。",
        "",
        "---",
        "",
        "> 本告警只读日志，不改任何配置；按「最近一轮运行」判定，",
        "> 历史报错行不会导致误报。",
    ]
    return "\n".join(lines)


def default_stale_cutoff_hours(default: float = 48.0) -> timedelta:
    return timedelta(hours=default)
