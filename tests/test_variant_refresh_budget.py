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

import json
import os
import re
import subprocess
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


# --- 行为级隔离回放：用假依赖跑真实 shell 主链，核对状态 / 产物日期 / 首页 ---

_FAKE_DATE = """#!/usr/bin/env bash
case "$1" in
  +%u)
    /usr/bin/python3 -c 'import datetime,sys; print(datetime.date.fromisoformat(sys.argv[1]).isoweekday())' "$FAKE_DATE"
    ;;
  +%s)
    tick_file="$FAKE_TRACE/date_ticks"
    n=0
    [ -f "$tick_file" ] && n="$(cat "$tick_file")"
    echo $((n + 1)) > "$tick_file"
    base="$(/bin/date -j -f '%Y-%m-%d %H:%M:%S' "$FAKE_DATE 21:30:00" +%s 2>/dev/null || /bin/date +%s)"
    echo $((base + n * ${FAKE_TICK_SECONDS:-25}))
    ;;
  +%H%M) printf '%s\\n' "${FAKE_TIME:-2130}" ;;
  +%F) printf '%s\\n' "$FAKE_DATE" ;;
  +%Y-%m-%d) printf '%s\\n' "$FAKE_DATE" ;;
  "+%Y-%m-%d "*) printf '%s %s:00\\n' "$FAKE_DATE" "${FAKE_TIME:0:2}:${FAKE_TIME:2:2}" ;;
  *) /bin/date "$@" ;;
esac
"""

_FAKE_TIMEOUT = """#!/usr/bin/env bash
args=("$@")
i=0
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    --foreground|--signal=*|--kill-after=*) i=$((i + 1)) ;;
    *s) i=$((i + 1)); break ;;
    *) break ;;
  esac
done
echo "remaining=${args[$((i - 1))]}" >> "$FAKE_TRACE/timeout_calls.log"
if [ "${FAKE_FORCE_TIMEOUT:-0}" = "1" ]; then
  exit 124
fi
exec "${args[@]:$i}"
"""

_FAKE_REFRESH = """#!/usr/bin/env bash
status_only=""
output=""
status_file=""
end=""
while [ $# -gt 0 ]; do
  case "$1" in
    --status-only) status_only="$2"; shift 2 ;;
    --output) output="$2"; shift 2 ;;
    --status-file) status_file="$2"; shift 2 ;;
    --end) end="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [ -n "$status_only" ]; then
  printf '{"status":"%s","end_date":"%s"}\\n' "$status_only" "$end" >> "$FAKE_TRACE/status_writes.jsonl"
  cat > "$status_file" <<EOF
{"status":"$status_only","message":"stub message","reason":"stub reason","generated_at":"$FAKE_DATE","end_date":"$end","profiles_staged":0,"profiles_total":24}
EOF
  exit 0
fi
n=0
[ -f "$FAKE_TRACE/stage_count" ] && n="$(cat "$FAKE_TRACE/stage_count")"
n=$((n + 1))
echo "$n" > "$FAKE_TRACE/stage_count"
echo "stage=$n" >> "$FAKE_TRACE/stages.log"
if [ "${FAKE_STAGE_FAIL_AT:-0}" = "$n" ]; then
  exit "${FAKE_STAGE_FAIL_RC:-124}"
fi
if [ "${FAKE_NO_PUBLISH:-0}" = "1" ]; then
  exit 0
fi
if [ "${FAKE_MISSING_DATA:-0}" = "1" ]; then
  echo "[WARN] 目标日可用标的不足" >&2
  cat > "$status_file" <<EOF
{"status":"failed","message":"目标日可用标的不足","reason":"missing_data","generated_at":"$FAKE_DATE","end_date":"","profiles_staged":0,"profiles_total":24}
EOF
  exit 2
fi
/usr/bin/python3 - "$output" "$FAKE_ARTIFACT_END" "$status_file" <<'PY'
import json
import sys

out, end, status = sys.argv[1:4]
artifact = {
    "schema_version": "v1",
    "end_date": end,
    "variants": [{"variant_id": f"v{i}"} for i in range(24)],
    "universe": {"selected_symbols": 600, "supported_symbols": 5000},
}
with open(out, "w", encoding="utf-8") as handle:
    json.dump(artifact, handle)
with open(status, "w", encoding="utf-8") as handle:
    json.dump(
        {
            "status": "completed",
            "message": "ok",
            "reason": "",
            "generated_at": end,
            "end_date": end,
            "profiles_staged": 24,
            "profiles_total": 24,
        },
        handle,
    )
PY
"""

_FAKE_CHECK = """#!/usr/bin/env bash
artifact="$1"
shift
expected=""
while [ $# -gt 0 ]; do
  case "$1" in
    --expected-end) expected="$2"; shift 2 ;;
    *) shift ;;
  esac
done
/usr/bin/python3 - "$artifact" "$expected" <<'PY'
import json
import sys

artifact = json.load(open(sys.argv[1], encoding="utf-8"))
end = artifact.get("end_date", "")
expected = sys.argv[2]
if end != expected:
    raise SystemExit(f"end_date mismatch: {end} != {expected}")
if len(artifact.get("variants", ())) < 24:
    raise SystemExit("fewer than 24 variants")
PY
"""

_FAKE_HOME = """#!/usr/bin/env bash
/usr/bin/python3 - "$AQSP_VARIANT_REFRESH_STATUS" "$AQSP_VARIANT_RESULTS" "$AQSP_HOME_SNAPSHOT_PATH" <<'PY'
import json
import os
import sys

status_file, artifact_file, home_file = sys.argv[1:4]
status = {}
artifact = {}
for path, target in ((status_file, status), (artifact_file, artifact)):
    try:
        target.update(json.load(open(path, encoding="utf-8")))
    except (OSError, ValueError):
        pass
home = {
    "refresh_status": status.get("status", "unknown"),
    "refresh_end_date": status.get("end_date", ""),
    "variant_suite": {
        "end_date": artifact.get("end_date", ""),
        "variant_count": len(artifact.get("variants", ())),
    },
}
with open(home_file, "w", encoding="utf-8") as handle:
    json.dump(home, handle)
PY
"""


def _fake_command(path: Path, body: str) -> None:
    content = body if body.startswith("#!") else "#!/usr/bin/env bash\n" + body
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _sandbox(tmp_path: Path, **overrides: str) -> dict[str, Path]:
    """在 tmp_path 搭一套隔离的假依赖，跑真实 variant_refresh.sh 主链。"""
    scripts = tmp_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    trace = tmp_path / "trace"
    trace.mkdir(parents=True, exist_ok=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    runtime = tmp_path / "data" / "runtime"
    runtime.mkdir(parents=True)

    fake_python = tmp_path / "fake_python"
    _fake_command(
        fake_python,
        'if [ "${1:-}" = "-" ]; then\n'
        "  cat >/dev/null\n"
        '  case "${FAKE_TRADING_DAY:-true}" in\n'
        "    true) printf 'true\\n' ;;\n"
        "    false) printf 'false\\n' ;;\n"
        "    *) exit 1 ;;\n"
        "  esac\n"
        "  exit 0\n"
        "fi\n"
        'if [ "${1:-}" = "-c" ]; then exec /usr/bin/python3 "$@"; fi\n'
        'exec "$@"\n',
    )
    _fake_command(fake_bin / "date", _FAKE_DATE)
    _fake_command(fake_bin / "timeout", _FAKE_TIMEOUT)
    _fake_command(
        scripts / "runtime_python.sh",
        'aqsp_runtime_python() { printf "%s\\n" "$AQSP_PYTHON"; }\n'
        "aqsp_require_runtime_python() { [ -x \"$1\" ]; }\n",
    )
    _fake_command(scripts / "refresh_variant_results_from_market_db.py", _FAKE_REFRESH)
    _fake_command(scripts / "check_variant_results.py", _FAKE_CHECK)
    _fake_command(scripts / "write_home_snapshot.py", _FAKE_HOME)

    status_file = runtime / "variant_refresh_status.json"
    output_file = runtime / "variant_results.json"
    home_file = runtime / "home_dashboard_snapshot.json"
    market_db = tmp_path / "data" / "astocks_raw.db"
    market_db.write_bytes(b"sqlite-fake")

    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "TZ": "Asia/Shanghai",
        "AQSP_PROJECT_ROOT": str(tmp_path),
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path / "data"),
        "AQSP_VARIANT_LOG_DIR": str(tmp_path / "logs"),
        "AQSP_PYTHON": str(fake_python),
        "AQSP_VARIANT_ALLOW_EARLY": "true",
        "AQSP_VARIANT_REFRESH_STATUS": str(status_file),
        "AQSP_VARIANT_RESULTS": str(output_file),
        "AQSP_HOME_SNAPSHOT_PATH": str(home_file),
        "FAKE_TRACE": str(trace),
        "FAKE_DATE": "2026-12-23",
        "FAKE_TIME": "2130",
        "FAKE_TRADING_DAY": "true",
        "FAKE_ARTIFACT_END": "2026-12-23",
    }
    env.update(overrides)
    return {
        "env": env,  # type: ignore[dict-item]
        "status": status_file,
        "output": output_file,
        "home": home_file,
        "market_db": market_db,
        "trace": trace,
    }


def _run_refresh(sandbox: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(VARIANT_REFRESH)],
        env=sandbox["env"],  # type: ignore[arg-type]
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_behavior_trading_day_publishes_artifact_date_and_home_consistently(
    tmp_path: Path,
) -> None:
    """交易日：产物 end_date=库最新交易日（非今天），状态与首页三者一致。"""
    sandbox = _sandbox(
        tmp_path,
        FAKE_DATE="2026-12-24",
        FAKE_ARTIFACT_END="2026-12-23",
    )
    result = _run_refresh(sandbox)
    assert result.returncode == 0, result.stdout + result.stderr
    status = _read_json(sandbox["status"])
    artifact = _read_json(sandbox["output"])
    home = _read_json(sandbox["home"])
    assert status["status"] == "completed"
    assert artifact["end_date"] == "2026-12-23"
    assert len(artifact["variants"]) == 24
    assert home["refresh_status"] == "completed"
    assert home["variant_suite"]["end_date"] == "2026-12-23"
    assert home["variant_suite"]["variant_count"] == 24
    assert "变体刷新和首页快照更新完成" in result.stdout


def test_behavior_non_trading_day_waits_without_running_stages(tmp_path: Path) -> None:
    """非交易日：写 waiting，不跑任何分段，不覆盖旧产物。"""
    sandbox = _sandbox(tmp_path, FAKE_TRADING_DAY="false")
    old_artifact = sandbox["output"]
    old_artifact.write_text('{"end_date":"2026-12-22","variants":[]}', encoding="utf-8")
    old_bytes = old_artifact.read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "今日非交易日，跳过变体刷新" in result.stdout
    assert _read_json(sandbox["status"])["status"] == "waiting"
    assert _read_json(sandbox["home"])["refresh_status"] == "waiting"
    assert old_artifact.read_bytes() == old_bytes
    assert not (sandbox["trace"] / "stages.log").exists()


def test_behavior_missing_data_fails_without_overwriting_previous_snapshot(
    tmp_path: Path,
) -> None:
    """缺数据：状态写 failed，旧产物与首页快照不被改写成成功。"""
    sandbox = _sandbox(tmp_path, FAKE_MISSING_DATA="1")
    sandbox["output"].write_text(
        '{"end_date":"2026-12-22","variants":[{"variant_id":"old"}]}',
        encoding="utf-8",
    )
    sandbox["home"].write_text(
        '{"refresh_status":"completed","variant_suite":{"end_date":"2026-12-22"}}',
        encoding="utf-8",
    )
    old_artifact = sandbox["output"].read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode != 0
    assert "变体分段 1 失败或超时" in result.stdout
    assert _read_json(sandbox["status"])["status"] == "failed"
    assert sandbox["output"].read_bytes() == old_artifact
    # 首页必须更新为失败状态，但不得把旧产物日期改写成新日期或冒充完成。
    home = _read_json(sandbox["home"])
    assert home["refresh_status"] == "failed"
    assert home["variant_suite"]["end_date"] == "2026-12-22"
    assert home["variant_suite"]["variant_count"] == 1


def test_behavior_stage_timeout_writes_timed_out_and_keeps_old_artifact(
    tmp_path: Path,
) -> None:
    """分段超时：落 timed_out + exit 124，旧产物与首页状态不冒充本轮完成。"""
    sandbox = _sandbox(
        tmp_path,
        FAKE_STAGE_FAIL_AT="1",
        FAKE_STAGE_FAIL_RC="124",
    )
    sandbox["output"].write_text(
        '{"end_date":"2026-12-22","variants":[{"variant_id":"old"}]}',
        encoding="utf-8",
    )
    old_artifact = sandbox["output"].read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode == 124
    assert _read_json(sandbox["status"])["status"] == "timed_out"
    assert _read_json(sandbox["home"])["refresh_status"] == "timed_out"
    assert sandbox["output"].read_bytes() == old_artifact


def test_behavior_budget_exhaustion_writes_timed_out_instead_of_stale_completed(
    tmp_path: Path,
) -> None:
    """预算耗尽：显式 timed_out + exit 124，不能留旧 completed 替失败背书。"""
    sandbox = _sandbox(tmp_path, AQSP_VARIANT_MAX_RUNTIME_SECONDS="30")
    writes = sandbox["trace"] / "status_writes.jsonl"

    result = _run_refresh(sandbox)
    assert result.returncode == 124
    assert "变体总预算已耗尽" in result.stdout
    assert _read_json(sandbox["status"])["status"] == "timed_out"
    assert _read_json(sandbox["home"])["refresh_status"] == "timed_out"
    assert any(
        json.loads(line)["status"] == "timed_out"
        for line in writes.read_text(encoding="utf-8").splitlines()
    )


def test_behavior_env_budget_is_honored_up_to_dispatch_ceiling(tmp_path: Path) -> None:
    """预算环境变量生效：低于上限按原值执行，超过上限才收紧到 840。"""
    low = _sandbox(tmp_path / "low", AQSP_VARIANT_MAX_RUNTIME_SECONDS="600")
    result = _run_refresh(low)
    assert result.returncode == 0
    assert "timeout=600s" in result.stdout
    assert "收紧为 840" not in result.stdout

    high = _sandbox(tmp_path / "high", AQSP_VARIANT_MAX_RUNTIME_SECONDS="900")
    result = _run_refresh(high)
    assert result.returncode == 0
    assert "收紧为 840 秒" in result.stdout
    assert "timeout=840s" in result.stdout
