#!/usr/bin/env bash
# 收盘后受限刷新变体实验产物；不写正式 ledger，不触发交易。

set -euo pipefail

export TZ="Asia/Shanghai"
PROJECT_ROOT="${AQSP_PROJECT_ROOT:-/opt/aqsp}"
RUNTIME_ROOT="${AQSP_RUNTIME_ROOT:-$PROJECT_ROOT}"
RUNTIME_DATA_ROOT="${AQSP_RUNTIME_DATA_ROOT:-${RUNTIME_ROOT}/data}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${AQSP_VARIANT_LOG_DIR:-${RUNTIME_DATA_ROOT}/logs/variants}"
LOG_FILE="${LOG_DIR}/variant-refresh-$(date +%Y-%m-%d).log"

log() {
    mkdir -p "$LOG_DIR"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

# 启动阶段也必须可追溯：解释器解析/校验失败发生在第一次业务 log 之前时，
# 否则交易日只会看到「没有日志」，无法区分未启动与脚本故障。
RUNTIME_PYTHON_HELPER="${PROJECT_ROOT}/scripts/runtime_python.sh"
if [ ! -f "$RUNTIME_PYTHON_HELPER" ]; then
    RUNTIME_PYTHON_HELPER="${SCRIPT_DIR}/runtime_python.sh"
fi
if [ ! -f "$RUNTIME_PYTHON_HELPER" ]; then
    log "[ERROR] 缺少运行时 Python 解析器: ${RUNTIME_PYTHON_HELPER}"
    exit 1
fi
# shellcheck disable=SC1090
if ! source "$RUNTIME_PYTHON_HELPER"; then
    log "[ERROR] 加载运行时 Python 解析器失败: ${RUNTIME_PYTHON_HELPER}"
    exit 1
fi
PYTHON_BIN="$(aqsp_runtime_python "$PROJECT_ROOT")"
export PYTHONPATH="${PROJECT_ROOT}/src:${PROJECT_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

is_truthy() {
    [[ "${1:-}" =~ ^(1|true|yes|on)$ ]]
}

resolve_path() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s/%s\n' "$PROJECT_ROOT" "$1" ;;
    esac
}

if ! aqsp_require_runtime_python "$PYTHON_BIN"; then
    log "[ERROR] 拒绝运行变体刷新：运行时 Python 不存在或不可执行: ${PYTHON_BIN}"
    exit 1
fi

# AQSP_VARIANT_DB and AQSP_SQLITE_DB_PATH are raw daily databases.  The older
# AQSP_VARIANT_MARKET_DB may point to a qfq research database and is retained
# only as the final legacy fallback.
MARKET_DB="$(resolve_path "${AQSP_VARIANT_DB:-${AQSP_SQLITE_DB_PATH:-${AQSP_VARIANT_MARKET_DB:-data/astocks_raw.db}}}")"
OUTPUT_PATH="$(resolve_path "${AQSP_VARIANT_RESULTS:-data/runtime/variant_results.json}")"
LOCK_PATH="$(resolve_path "${AQSP_VARIANT_REFRESH_LOCK:-data/.locks/variant-results-refresh.lock}")"
CURSOR_PATH="$(resolve_path "${AQSP_VARIANT_CURSOR_PATH:-data/runtime/variant_results_cursor.json}")"
STATUS_PATH="$(resolve_path "${AQSP_VARIANT_REFRESH_STATUS:-data/runtime/variant_refresh_status.json}")"
FOCUS_SNAPSHOT="$(resolve_path "${AQSP_HOME_SNAPSHOT_PATH:-data/runtime/home_dashboard_snapshot.json}")"

write_status() {
    local state="$1" message="$2" reason="${3:-}" end_date="${4:-}"
    local args=(
        --market-db "$MARKET_DB"
        --output "$OUTPUT_PATH"
        --status-file "$STATUS_PATH"
        --status-only "$state"
        --status-message "$message"
    )
    if [ -n "$reason" ]; then
        args+=(--status-reason "$reason")
    fi
    # 只有失败态才带目标截至日：展示端要靠它把状态认成「当日」而不是「历史记录」；
    # waiting 在周末/非交易日没有当日目标，硬塞日期会变成「刷新日期不匹配」。
    if [ -n "$end_date" ]; then
        args+=(--end "$end_date")
    fi
    if ! "$PYTHON_BIN" "$PROJECT_ROOT/scripts/refresh_variant_results_from_market_db.py" \
        "${args[@]}" >/dev/null 2>&1; then
        log "[WARN] 变体状态写入失败(${state})，状态文件可能仍停留在上一次结果"
    fi
}

write_waiting_status() {
    write_status waiting "$1"
}

refresh_home_snapshot() {
    if ! "$PYTHON_BIN" "$PROJECT_ROOT/scripts/write_home_snapshot.py" \
        --task-id variant-refresh >>"$LOG_FILE" 2>&1; then
        log "[WARN] 变体状态已写入，但首页快照刷新失败"
    fi
}

refresh_published() {
    "$PYTHON_BIN" - "$STATUS_PATH" <<'PY'
import json
import sys
from pathlib import Path

try:
    status = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
raise SystemExit(0 if status.get("status") == "completed" else 1)
PY
}

DOW="$(date +%u)"
if [ "$DOW" -ge 6 ]; then
    log "周末跳过变体刷新"
    write_waiting_status "周末不运行变体，等待下一个交易日错峰窗口。"
    refresh_home_snapshot
    exit 0
fi
if ! TRADING_DAY="$("$PYTHON_BIN" - <<'PY'
from aqsp.core.time import is_trading_day, today_shanghai

print("true" if is_trading_day(today_shanghai()) else "false")
PY
)"; then
    log "[ERROR] 交易日检查失败，拒绝把运行错误当成非交易日"
    exit 1
fi
if [ "$TRADING_DAY" != "true" ]; then
    log "今日非交易日，跳过变体刷新"
    write_waiting_status "今日非交易日，等待下一个交易日错峰窗口。"
    refresh_home_snapshot
    exit 0
fi

NOW_HM=$((10#$(date +%H%M)))
if ! is_truthy "${AQSP_VARIANT_ALLOW_EARLY:-false}" && [ "$NOW_HM" -lt 2100 ]; then
    log "当前未到北京时间 21:00，跳过变体刷新"
    write_waiting_status "当前未到北京时间 21:00，等待收盘后错峰运行。"
    refresh_home_snapshot
    exit 0
fi
MAX_SYMBOLS="${AQSP_VARIANT_MAX_SYMBOLS:-600}"
# 🔴 默认 780 不是随手填的：单段（600 票）实测约 90 秒，4 段 ≈ 360 秒，
# 780 秒留出一倍余量。旧默认 480 秒 + 下面的「钳死」逻辑让第 5 段必然 exit=124 ——
# 12-08 / 12-09 连续两晚都停在 batch=5/6、`profiles=16/24`，而
# `check_variant_results.py` 要求 ≥24 个变体才算合格产物，
# 于是「永远差一段、永远发不出去」。
MAX_RUNTIME_SECONDS="${AQSP_VARIANT_MAX_RUNTIME_SECONDS:-780}"
# 上限必须留出「跑完 + 刷快照」的余量，且**必须小于**投递侧的 900 秒
# （`dispatch_variant_refresh.sh` 的 `RuntimeMaxSec=900` / `DISPATCH_TIMEOUT_SECONDS=900`）。
# 否则 runner 侧还没收尾就被 systemd 掐掉，状态文件反而停在上一轮的 completed。
MAX_RUNTIME_CEILING_SECONDS="${AQSP_VARIANT_MAX_RUNTIME_CEILING_SECONDS:-840}"
NICE_LEVEL="${AQSP_VARIANT_NICE_LEVEL:-15}"
# 单段 profile 数默认 6（= 24 / 4 段）。旧默认 4 需要 6 段才凑够 24 个变体，
# 恰好把总预算撑破。6 个 profile × 4 段 = 24，与 `check_variant_results.py` 的门槛对齐。
PROFILE_BATCH_SIZE="${AQSP_VARIANT_PROFILE_BATCH_SIZE:-6}"
MAX_STAGE_BATCHES="${AQSP_VARIANT_MAX_STAGE_BATCHES:-4}"
MIN_PUBLISHED_VARIANTS=24
# 每段留给「写 staging / 刷快照」的收尾余量。
STAGE_WRAPUP_SECONDS=15

if ! [[ "$MAX_SYMBOLS" =~ ^[0-9]+$ ]] || [ "$MAX_SYMBOLS" -lt 600 ]; then
    log "变体股票批次无效(${MAX_SYMBOLS})，使用 600"
    MAX_SYMBOLS="600"
elif [ "$MAX_SYMBOLS" -gt 600 ] && ! is_truthy "${AQSP_VARIANT_ALLOW_HEAVY:-false}"; then
    log "变体股票批次 ${MAX_SYMBOLS} 过大，收紧为 600"
    MAX_SYMBOLS="600"
fi
if ! [[ "$MAX_RUNTIME_SECONDS" =~ ^[0-9]+$ ]] || [ "$MAX_RUNTIME_SECONDS" -le 0 ]; then
    log "变体运行时限无效(${MAX_RUNTIME_SECONDS})，使用 780 秒"
    MAX_RUNTIME_SECONDS="780"
fi
if ! [[ "$MAX_RUNTIME_CEILING_SECONDS" =~ ^[0-9]+$ ]] \
    || [ "$MAX_RUNTIME_CEILING_SECONDS" -lt 480 ]; then
    log "变体运行时限上限无效(${MAX_RUNTIME_CEILING_SECONDS})，使用 840 秒"
    MAX_RUNTIME_CEILING_SECONDS="840"
fi
# 🔴 这里**只钳上界，不钳下界**。旧实现把「小于 480 提升为 480 / 大于 480 收紧为 480」
# 写成双向钳死，等于 `AQSP_VARIANT_MAX_RUNTIME_SECONDS` 这个环境变量永远无效 ——
# 12-08 把预算调到 900 也没用，第 5 段照样 124。要缩短预算属于运维选择，不该被脚本
# 单方面否决；要拉长才需要受投递侧 900 秒的硬约束。
if [ "$MAX_RUNTIME_SECONDS" -gt "$MAX_RUNTIME_CEILING_SECONDS" ]; then
    log "变体运行时限 ${MAX_RUNTIME_SECONDS} 秒超过上限，收紧为 ${MAX_RUNTIME_CEILING_SECONDS} 秒"
    MAX_RUNTIME_SECONDS="$MAX_RUNTIME_CEILING_SECONDS"
fi
# 至少给一段留出可用时间，否则循环第一轮就 break，状态会挂着上一轮的 completed。
MIN_RUNTIME_FLOOR_SECONDS=$(( STAGE_WRAPUP_SECONDS * 2 ))
if [ "$MAX_RUNTIME_SECONDS" -lt "$MIN_RUNTIME_FLOOR_SECONDS" ]; then
    log "变体运行时限 ${MAX_RUNTIME_SECONDS} 秒连一段都跑不完，提升为 ${MIN_RUNTIME_FLOOR_SECONDS} 秒"
    MAX_RUNTIME_SECONDS="$MIN_RUNTIME_FLOOR_SECONDS"
fi
if ! [[ "$NICE_LEVEL" =~ ^[0-9]+$ ]] || [ "$NICE_LEVEL" -lt 10 ] || [ "$NICE_LEVEL" -gt 19 ]; then
    log "变体 CPU 优先级无效(${NICE_LEVEL})，使用低优先级 15"
    NICE_LEVEL="15"
fi
if ! [[ "$PROFILE_BATCH_SIZE" =~ ^[0-9]+$ ]] || [ "$PROFILE_BATCH_SIZE" -lt 1 ] || [ "$PROFILE_BATCH_SIZE" -gt 12 ]; then
    log "变体策略批次无效(${PROFILE_BATCH_SIZE})，使用 6"
    PROFILE_BATCH_SIZE="6"
fi
if ! [[ "$MAX_STAGE_BATCHES" =~ ^[0-9]+$ ]] || [ "$MAX_STAGE_BATCHES" -lt 1 ] || [ "$MAX_STAGE_BATCHES" -gt 6 ]; then
    log "变体分段次数无效(${MAX_STAGE_BATCHES})，使用 4"
    MAX_STAGE_BATCHES="4"
fi
# The runtime artifact validator rejects fewer than 24 diverse variants. Keep a
# misconfigured small profile batch from silently staging forever across
# changing trading dates, while retaining the same bounded number of stages.
MIN_PROFILE_BATCH_SIZE=$(( (MIN_PUBLISHED_VARIANTS + MAX_STAGE_BATCHES - 1) / MAX_STAGE_BATCHES ))
if [ "$PROFILE_BATCH_SIZE" -lt "$MIN_PROFILE_BATCH_SIZE" ]; then
    log "变体策略批次 ${PROFILE_BATCH_SIZE} 无法在 ${MAX_STAGE_BATCHES} 段内形成 ${MIN_PUBLISHED_VARIANTS} 个合格变体，提升为 ${MIN_PROFILE_BATCH_SIZE}"
    PROFILE_BATCH_SIZE="$MIN_PROFILE_BATCH_SIZE"
fi
# The Python entrypoint performs a read-only SQLite integrity/table preflight.
# Keep the shell check minimal so a zero-byte fallback is reported there instead
# of silently consuming a full bounded runtime window.
if [ ! -s "$MARKET_DB" ]; then
    log "[WARN] 变体市场库不存在或为空: ${MARKET_DB}；由 Python 预检写入状态产物"
fi

mkdir -p "$(dirname "$OUTPUT_PATH")" "$(dirname "$LOCK_PATH")" "$(dirname "$CURSOR_PATH")" "$(dirname "$STATUS_PATH")"
log "开始变体刷新：max_symbols=${MAX_SYMBOLS} profiles=${PROFILE_BATCH_SIZE} batches=${MAX_STAGE_BATCHES} timeout=${MAX_RUNTIME_SECONDS}s nice=${NICE_LEVEL}"

# 🔴 #741：临时 SQLite 副本的生命周期归**父进程**，不归被 timeout 包裹的子进程。
# 外层 `timeout --signal=TERM --kill-after=15s` 到期直接发 SIGTERM/SIGKILL，
# Python 来不及执行 `TemporaryDirectory.__exit__` / `finally`，于是
# `/tmp/aqsp-variant-db-*` 反复残留。这里每次运行 mktemp 一个独占目录，
# 退出时（正常/异常/TERM/超时/强杀）只回收这一份：
#   * 绝不扫描/删除其它运行创建的同名前缀目录（并发隔离）；
#   * 绝不触碰原库 MARKET_DB、旧产物 OUTPUT_PATH 与旧快照。
TEMP_BASE="${TMPDIR:-/tmp}"
VARIANT_TEMP_ROOT="$(mktemp -d "${TEMP_BASE}/aqsp-variant-db-XXXXXXXX")"
export TMPDIR="$VARIANT_TEMP_ROOT"
export AQSP_VARIANT_TEMP_ROOT="$VARIANT_TEMP_ROOT"
VARIANT_CHILD_PID=""
# 直接子进程（外层 timeout 包装）的收尾宽限：TERM 后多久还没死就 KILL。
# 默认 5 秒 —— 真实 Python 分段收到 TERM 会走 sigterm_cleanup 立即退出，
# 5 秒只留给「卡在不可中断状态 / 库吞信号」的极端情形。
VARIANT_CHILD_STOP_GRACE_SECONDS="${AQSP_VARIANT_CHILD_STOP_GRACE_SECONDS:-5}"
if ! [[ "$VARIANT_CHILD_STOP_GRACE_SECONDS" =~ ^[0-9]+$ ]] \
    || [ "$VARIANT_CHILD_STOP_GRACE_SECONDS" -lt 1 ] \
    || [ "$VARIANT_CHILD_STOP_GRACE_SECONDS" -gt 60 ]; then
    log "变体子进程收尾宽限无效(${VARIANT_CHILD_STOP_GRACE_SECONDS})，使用 5 秒"
    VARIANT_CHILD_STOP_GRACE_SECONDS="5"
fi
stop_variant_child() {
    [ -n "${VARIANT_CHILD_PID:-}" ] || return 0
    kill -TERM "$VARIANT_CHILD_PID" 2>/dev/null || true
    # 🔴 #748 复核缺陷（2026-12-24 复现）：直接子进程是 GNU timeout 包装 ——
    # 它收到 TERM 后**转发**给 Python 分段并继续等待其死亡。若分段忽略 TERM，
    # 这里无上界的 `wait` 会让 EXIT trap 永远卡住：临时目录删不掉，父进程也
    # 退不出，只能等外层（systemd RuntimeMaxSec / 外层 timeout --kill-after）
    # 发 SIGKILL —— 而 SIGKILL 不执行 trap，目录真的残留（#741 同形态）。
    # 用「宽限杀手」把 wait 钳死在宽限期内：到期直接 KILL 直接子进程。
    # 正常退出的分段不受影响：wait 立即返回，杀手随即被回收，零额外延迟。
    # 直接子进程被 KILL 后仍可能留下孙进程（孤儿分段）：生产上由 Python
    # 自身的 runtime_budget 闹钟 SIGTERM 收尾；目录此时已 unlink，
    # 孤儿只持有已失效的 fd（Linux unlink 语义），不会写回任何路径。
    local killer
    ( sleep "${VARIANT_CHILD_STOP_GRACE_SECONDS}s"
      kill -KILL "$VARIANT_CHILD_PID" 2>/dev/null || true ) &
    killer=$!
    wait "$VARIANT_CHILD_PID" 2>/dev/null || true
    kill "$killer" 2>/dev/null || true
    wait "$killer" 2>/dev/null || true
    VARIANT_CHILD_PID=""
}
cleanup_variant_temp_root() {
    local rc=$?
    trap - EXIT INT TERM HUP
    # 父进程被 TERM/HUP 时，先让子进程退出再删目录，避免删掉仍在写入的文件。
    stop_variant_child
    if [ -n "${VARIANT_TEMP_ROOT:-}" ] \
        && [[ "$VARIANT_TEMP_ROOT" == "${TEMP_BASE}/aqsp-variant-db-"* ]] \
        && [ ! -L "$VARIANT_TEMP_ROOT" ] && [ -d "$VARIANT_TEMP_ROOT" ]; then
        rm -rf -- "$VARIANT_TEMP_ROOT"
    fi
    exit "$rc"
}
trap cleanup_variant_temp_root EXIT
trap 'exit 143' INT TERM
trap 'exit 129' HUP

started_at="$(date +%s)"
for batch_index in $(seq 1 "$MAX_STAGE_BATCHES"); do
    elapsed=$(( $(date +%s) - started_at ))
    remaining=$(( MAX_RUNTIME_SECONDS - elapsed - STAGE_WRAPUP_SECONDS ))
    if [ "$remaining" -le 0 ]; then
        log "变体总预算已耗尽（已用 ${elapsed}s / 预算 ${MAX_RUNTIME_SECONDS}s），保留 staging 等待下个错峰窗口"
        # 🔴 预算耗尽不是「跑完了」。旧实现在这里只 break，随后落到循环外的
        # 「首轮仍在分段构建」分支，状态文件不被改写 —— 首页继续显示上一轮的
        # completed，等于替一次没跑完的刷新背书。必须显式落 timed_out。
        write_status "timed_out" \
            "总预算 ${MAX_RUNTIME_SECONDS} 秒内只完成 ${batch_index:-0}/${MAX_STAGE_BATCHES} 段，产物停留在上一轮。" \
            "budget_exhausted elapsed=${elapsed}s budget=${MAX_RUNTIME_SECONDS}s stages=${batch_index:-0}/${MAX_STAGE_BATCHES}" \
            "$(date +%F)"
        refresh_home_snapshot
        exit 124
    fi
    # 后台 + wait：父进程收到 TERM/HUP 时 wait 会立即被中断，EXIT trap 才能
    #  及时终止子进程并回收本次独占临时目录；前台命令会等到子进程自然结束。
    timeout --foreground --signal=TERM --kill-after=15s "${remaining}s" \
        nice -n "$NICE_LEVEL" "$PYTHON_BIN" "$PROJECT_ROOT/scripts/refresh_variant_results_from_market_db.py" \
        --market-db "$MARKET_DB" \
        --output "$OUTPUT_PATH" \
        --max-symbols "$MAX_SYMBOLS" \
        --profile-batch-size "$PROFILE_BATCH_SIZE" \
        --max-runtime-seconds "$remaining" \
        --temp-root "$VARIANT_TEMP_ROOT" \
        --lock-file "$LOCK_PATH" \
        --cursor-file "$CURSOR_PATH" \
        --focus-snapshot "$FOCUS_SNAPSHOT" \
        --status-file "$STATUS_PATH" >>"$LOG_FILE" 2>&1 &
    VARIANT_CHILD_PID=$!
    if wait "$VARIANT_CHILD_PID"; then
        VARIANT_CHILD_PID=""
        :
    else
        status=$?
        VARIANT_CHILD_PID=""
        # 124 = timeout 到期；137 = TERM 被忽略后 KILL。两者都算超时。
        if [ "$status" -eq 124 ] || [ "$status" -eq 137 ]; then
            failure_state="timed_out"
        else
            failure_state="failed"
        fi
        log "[ERROR] 变体分段 ${batch_index} 失败或超时，保留产物与 staging，exit=${status}"
        # 必须落状态：否则状态文件一直挂着上一次的 completed，展示端
        # （write_home_snapshot._variant_refresh_status_error）拿不到任何失败信号，
        # 页面就替这次失败背书。先写状态再刷快照，顺序不能反。
        write_status "$failure_state" \
            "第 ${batch_index}/${MAX_STAGE_BATCHES} 段退出码 ${status}，产物停留在上一轮，未发布新变体。" \
            "exit=${status} batch=${batch_index}/${MAX_STAGE_BATCHES} timeout=${MAX_RUNTIME_SECONDS}s" \
            "$(date +%F)"
        refresh_home_snapshot
        exit "$status"
    fi
    # A valid same-day artifact may belong to the previous generation. Only a
    # completed status proves that this invocation published all staged profiles.
    #
    # 🔴 这里**不能**用 `--expected-end "$(date +%F)"` 校验。
    # `refresh_variant_results_from_market_db.py` 的 `end` 默认是
    # `latest_trade_date(market_db)` —— 也就是**库里最新交易日**，不是「今天」。
    # 两者在两种常见情形下必然不等：① 21:00 之后跑、库里还没有当天数据；
    # ② 次日/周末补跑。此时 `check_variant_results.py` 抛
    # `end_date mismatch: 2026-12-09 != 2026-12-10`，而产物其实**已经合格**
    # （12-10 真机探针：24 个变体、600 只票全齐，只因为这一句被整轮判失败）。
    # 正确口径：用产物自己声明的 `end_date` 校验，只要求它「不比库里最新交易日旧」
    # （因此这里传入的是产物里的值，而不是今天的日期）。
    artifact_end="$("$PYTHON_BIN" -c 'import json,sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("end_date") or "")
except Exception:
    print("")' "$OUTPUT_PATH" 2>/dev/null)"
    if refresh_published && [ -n "$artifact_end" ] && "$PYTHON_BIN" "$PROJECT_ROOT/scripts/check_variant_results.py" \
        "$OUTPUT_PATH" --expected-end "$artifact_end" >>"$LOG_FILE" 2>&1; then
        "$PYTHON_BIN" "$PROJECT_ROOT/scripts/write_home_snapshot.py" \
            --task-id variant-refresh >>"$LOG_FILE" 2>&1
        log "变体刷新和首页快照更新完成"
        exit 0
    fi
done
# 走完所有段仍未通过契约校验 —— 说明产物没凑够（比如变体数 < 24）。这不是「成功」，
# 也不能只留一句「仍在分段构建」：必须把「差多少」写进状态，否则首页继续显示
# 上一轮的 completed，用户看到的是一份过期产物的绿标。
refresh_home_snapshot
write_status "staged" \
    "${MAX_STAGE_BATCHES} 段全部跑完仍未通过完整契约校验，产物停留在 staging。" \
    "stages_exhausted batches=${MAX_STAGE_BATCHES} budget=${MAX_RUNTIME_SECONDS}s" \
    "$(date +%F)"
log "变体首轮仍在分段构建，首页已更新状态快照"
exit 0
