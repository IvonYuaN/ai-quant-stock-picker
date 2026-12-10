"""变体刷新总预算必须装得下「凑够 24 个变体」所需的段数。

事故背景（2026-12-08 / 12-09 连续两晚 exit=124）：

* `variant_refresh.sh` 把 `MAX_RUNTIME_SECONDS` **双向钳死**在 480 秒
  （小于则「提升为 480」、大于则「收紧为 480」），于是环境变量完全失效 ——
  12-08 把预算调到 900 也没用。
* 单段（600 票 × 4 个 profile）实测约 90 秒，6 段 ≈ 540 秒 > 480 秒
  ⇒ 第 5 段必然 `exit=124`，日志停在 `profiles=16/24`。
* `check_variant_results.py` 要求 ≥ 24 个变体才算合格产物
  ⇒ 「永远差一段、永远发不出去」。

这里守住三条不变量：

1. 默认预算 × 默认段数 必须装得下 `MIN_PUBLISHED_VARIANTS`；
2. 预算**只能被上界收紧**，不能被无条件钳回某个固定值；
3. 预算上限必须**小于**投递侧的 900 秒（`RuntimeMaxSec` / `DISPATCH_TIMEOUT_SECONDS`），
   否则 runner 还没收尾就被 systemd 掐掉。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VARIANT_REFRESH = PROJECT_ROOT / "scripts" / "maintenance" / "variant_refresh.sh"
DISPATCH = PROJECT_ROOT / "scripts" / "runner" / "dispatch_variant_refresh.sh"
CHECK_RESULTS = PROJECT_ROOT / "scripts" / "check_variant_results.py"

# 单段实测耗时（秒）：600 票 × 4 个 profile，12-08/12-09 两晚都是 22:30:14→22:37:59
# 跑完 4 段，即约 90 秒/段。取 90 作为估算基准，只用于校验默认值是否装得下。
OBSERVED_SECONDS_PER_STAGE = 90


def _shell_default(text: str, name: str) -> int:
    """读 `VAR="${ENV:-N}"` 形式的默认值。

    🔴 `name` 是**变量名**（`MAX_RUNTIME_CEILING_SECONDS`），不是环境变量名
    （`AQSP_VARIANT_MAX_RUNTIME_CEILING_SECONDS`）—— 两者不同名，用环境变量名去找
    永远匹配不到，而报错只会说「默认值缺失」，看起来像文件写错了。
    """
    pattern = r'^' + re.escape(name) + r'="\$\{[A-Z0-9_]+:-(\d+)\}"'
    match = re.search(pattern, text, re.MULTILINE)
    assert match is not None, f"{name} 的默认值缺失"
    return int(match.group(1))


@pytest.fixture(scope="module")
def variant_text() -> str:
    # 🔴 必须 `.read_text()`，不能用 `Path` 对象 —— 传 Path 时
    # `re.search` 会抛 TypeError 而不是断言失败，报错方向完全跑偏。
    return VARIANT_REFRESH.read_text(encoding="utf-8")


def test_default_budget_fits_all_default_stages(variant_text: str) -> None:
    """🔴 只看「预算 × 段数 vs 实测耗时」，**不看** profile 数 × 段数。

    两个约束是独立的：
      * 产物合格性：`profiles × batches >= 24`（由下面的
        `test_profile_batch_times_stages_covers_min_variants` 守）
      * 时间可行性：`budget > batches × 单段实测耗时`（由本条守）

    它们曾经**同时**不成立：4 profile × 6 段 = 24（数量够）但 6 × 90s = 540s > 480s 预算
    ⇒ 永远在第 5 段被 `timeout` 砍掉。所以这里不能把 profile 数乘进时间估算 ——
    一个 4-profile 段和一个 6-profile 段的耗时并不成比例（选股阶段才是大头），
    乘进去只会得到一个自己发明的、和实测无关的数。
    """
    budget = _shell_default(variant_text, "MAX_RUNTIME_SECONDS")
    batches = _shell_default(variant_text, "MAX_STAGE_BATCHES")

    required = batches * OBSERVED_SECONDS_PER_STAGE
    assert budget > required, (
        f"默认预算 {budget}s 装不下 {batches} 段 × {OBSERVED_SECONDS_PER_STAGE}s "
        f"= {required}s —— 最后几段必然 exit=124"
    )


def test_profile_batch_times_stages_covers_min_variants(variant_text: str) -> None:
    """默认 profile 批次 × 段数必须凑够 `check_variant_results.py` 的 24 个门槛。"""

    batches = _shell_default(variant_text, "MAX_STAGE_BATCHES")
    profiles = _shell_default(variant_text, "PROFILE_BATCH_SIZE")
    shell_min = re.search(
        r"^MIN_PUBLISHED_VARIANTS=(\d+)", variant_text, re.MULTILINE
    )
    assert shell_min is not None
    minimum = int(shell_min.group(1))

    assert profiles * batches >= minimum, (
        f"默认 {profiles} profile × {batches} 段 = {profiles * batches} "
        f"< {minimum} —— 产物永远过不了契约校验"
    )


def test_budget_is_not_clamped_back_to_a_fixed_value(variant_text: str) -> None:
    """🔴 双向钳死会让环境变量彻底失效，这条守的是「别退回去」。"""

    # 旧实现的两句原样文本，任何一句回来都说明钳死复活了。
    assert "不足以完成四段发布，提升为 480 秒" not in variant_text
    assert "秒过长，收紧为 480 秒" not in variant_text
    # 收紧动作必须只受上界变量约束，不能出现「无条件赋回某个字面量」。
    clamp_block = variant_text.split("MAX_RUNTIME_SECONDS\" -gt", 1)
    assert len(clamp_block) == 2, "缺少「超过上限才收紧」的分支"
    tail = clamp_block[1].split("fi", 1)[0]
    assert "MAX_RUNTIME_CEILING_SECONDS" in tail


def test_budget_ceiling_stays_below_dispatch_timeout(
    variant_text: str,
) -> None:
    ceiling = _shell_default(variant_text, "MAX_RUNTIME_CEILING_SECONDS")
    dispatch_text = DISPATCH.read_text(encoding="utf-8")

    runtime_max = re.search(r"RuntimeMaxSec=(\d+)", dispatch_text)
    assert runtime_max is not None, "投递侧缺少 RuntimeMaxSec"
    dispatch_timeout = _shell_default(dispatch_text, "DISPATCH_TIMEOUT_SECONDS")

    assert ceiling < int(runtime_max.group(1)), (
        f"runner 侧预算上限 {ceiling}s 必须小于 RuntimeMaxSec "
        f"{runtime_max.group(1)}s，否则没时间写状态/刷快照"
    )
    assert ceiling < dispatch_timeout, (
        f"runner 侧预算上限 {ceiling}s 必须小于投递超时 {dispatch_timeout}s"
    )


def test_contract_check_uses_artifact_end_date_not_today(variant_text: str) -> None:
    """🔴 `--expected-end` 必须是**产物自己的 end_date**，不能是 `date +%F`。

    12-10 真机探针实测：4 段跑完、24 个变体、600 只票全齐，`variant_results.json`
    里的 `end_date` 是 `2026-12-09`（库里最新交易日），而脚本拿 `date +%F`
    = `2026-12-10` 去校验 ⇒ `ValueError: end_date mismatch`，整轮被判失败。
    """
    # 只看**实际执行行**（排除注释），注释里提到旧写法是说明，不是违规。
    executable = [
        line
        for line in variant_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert not any("--expected-end \"$(date" in line for line in executable), (
        "契约校验不能拿「今天」当 expected_end —— 产物用的是库里最新交易日"
    )
    assert any('--expected-end "$artifact_end"' in line for line in executable)
    # 产物 end_date 必须真的从产物里读，不能是常量。
    assert 'json.load(open(sys.argv[1]' in variant_text


def test_budget_exhaustion_writes_timed_out_status(variant_text: str) -> None:
    """预算耗尽只 `break` 会让状态文件停在上一轮 completed —— 等于替失败背书。"""

    loop = variant_text.split("for batch_index in", 1)[1].split("done", 1)[0]
    exhaust = loop.split("总预算已耗尽", 1)
    assert len(exhaust) == 2, "预算耗尽分支缺失"
    body = exhaust[1].split("fi", 1)[0]
    assert 'write_status "timed_out"' in body
    assert "exit 124" in body


def test_variant_threshold_matches_shell_assumption() -> None:
    """shell 里写死的 24 必须与校验脚本的默认门槛一致，否则两边各说各话。"""

    check_text = CHECK_RESULTS.read_text(encoding="utf-8")
    match = re.search(r"^DEFAULT_MIN_VARIANTS\s*=\s*(\d+)", check_text, re.MULTILINE)
    assert match is not None
    variant_text = VARIANT_REFRESH.read_text(encoding="utf-8")
    shell_min = re.search(r"^MIN_PUBLISHED_VARIANTS=(\d+)", variant_text, re.MULTILINE)
    assert shell_min is not None
    assert int(shell_min.group(1)) == int(match.group(1))
