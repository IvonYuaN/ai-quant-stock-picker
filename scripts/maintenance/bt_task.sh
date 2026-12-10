#!/usr/bin/env bash
# 宝塔面板计划任务统一入口。
# 用法:
#   /bin/bash /opt/aqsp/scripts/bt_task.sh daily
#   /bin/bash /opt/aqsp/scripts/bt_task.sh intraday
#   /bin/bash /opt/aqsp/scripts/bt_task.sh midday
#   /bin/bash /opt/aqsp/scripts/bt_task.sh coldstart
#   /bin/bash /opt/aqsp/scripts/bt_task.sh walkforward-gate
#   /bin/bash /opt/aqsp/scripts/bt_task.sh runner-sync
#   /bin/bash /opt/aqsp/scripts/bt_task.sh monitor
#   /bin/bash /opt/aqsp/scripts/bt_task.sh news
#   /bin/bash /opt/aqsp/scripts/bt_task.sh status

set -euo pipefail

PROJECT_ROOT="${AQSP_PROJECT_ROOT:-/opt/aqsp}"
RUNTIME_ROOT="${AQSP_RUNTIME_ROOT:-$PROJECT_ROOT}"
RUNTIME_DATA_ROOT="${AQSP_RUNTIME_DATA_ROOT:-${RUNTIME_ROOT}/data}"
INITIAL_PROJECT_ROOT="$PROJECT_ROOT"
if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck disable=SC1090
    source "${PROJECT_ROOT}/.env"
    set +a
    # .env may configure the runtime, but must not redirect this checkout.
    PROJECT_ROOT="$INITIAL_PROJECT_ROOT"
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_PYTHON_HELPER="${PROJECT_ROOT}/scripts/runtime_python.sh"
if [ ! -f "$RUNTIME_PYTHON_HELPER" ] && [ -f "${SCRIPT_DIR}/runtime_python.sh" ]; then
    RUNTIME_PYTHON_HELPER="${SCRIPT_DIR}/runtime_python.sh"
fi
if [ ! -f "$RUNTIME_PYTHON_HELPER" ]; then
    echo "[ERROR] 缺少运行时 Python 解析器: ${RUNTIME_PYTHON_HELPER}" >&2
    exit 1
fi
# shellcheck disable=SC1090
source "$RUNTIME_PYTHON_HELPER"
ACTION="${1:-}"
LOG_DIR="${AQSP_BT_LOGS_DIR:-${RUNTIME_DATA_ROOT}/logs/bt}"
RUN_LOG="${LOG_DIR}/bt-${ACTION}-$(date +%Y-%m-%d).log"
BRANCH="${AQSP_GIT_BRANCH:-main}"
REMOTE="${AQSP_GIT_REMOTE:-origin}"
LOCK_DIR="${AQSP_RUNTIME_LOCK_DIR:-${RUNTIME_DATA_ROOT}/.locks}"
STATE_DIR="${AQSP_RUNTIME_STATE_DIR:-${RUNTIME_DATA_ROOT}/.state}"
GIT_SYNC_LOCK_FILE="${LOCK_DIR}/server-git-sync.lock"
GIT_SYNC_LOCK_INFO_FILE="${GIT_SYNC_LOCK_FILE}/meta.env"
GIT_SYNC_WAIT_SECONDS="${AQSP_GIT_SYNC_WAIT_SECONDS:-180}"
GIT_LOCK_STALE_MINUTES="${AQSP_GIT_LOCK_STALE_MINUTES:-30}"
export AQSP_RUNTIME_PYTHON="$(aqsp_runtime_python "$PROJECT_ROOT")"

log() {
    mkdir -p "$LOG_DIR"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$RUN_LOG"
}

usage() {
    cat <<'EOF'
Usage: bt_task.sh <daily|intraday|midday|coldstart|walkforward-gate|runner-sync|monitor|news|event-data|status|data-refresh|variant-refresh|fetch-runner-artifacts>

BT panel examples:
  /bin/bash /opt/aqsp/scripts/bt_task.sh intraday
  /bin/bash /opt/aqsp/scripts/bt_task.sh daily
  /bin/bash /opt/aqsp/scripts/bt_task.sh midday
  /bin/bash /opt/aqsp/scripts/bt_task.sh coldstart
  /bin/bash /opt/aqsp/scripts/bt_task.sh data-refresh
  /bin/bash /opt/aqsp/scripts/bt_task.sh variant-refresh
  /bin/bash /opt/aqsp/scripts/bt_task.sh walkforward-gate
  /bin/bash /opt/aqsp/scripts/bt_task.sh monitor
  /bin/bash /opt/aqsp/scripts/bt_task.sh news

Recommended BT schedule (Asia/Shanghai):
  news      08:35 Mon-Fri trading days only; 09:05 Sat/Sun
  intraday  every 10 min; script gates 09:35-11:30 / 13:05-14:57, Mon-Fri
  midday    12:05 Mon-Fri
  daily     18:00 Mon-Fri
  coldstart 19:40 Mon-Fri
  data-refresh 15:35 Mon-Fri; bounded raw daily data refresh
  fetch-runner-artifacts 15:40 daily; pull runner-only artifacts (paper arena, push health)
  variant-refresh 22:30 Mon-Fri; bounded isolated experiment refresh
  walkforward-gate manual/legacy trigger; only dispatches to runner, never computes locally
  runner-sync 00:30 Sat; push prod code+data to compute node (30min before runner's Fri 17:00 UTC gate)
  monitor   every 15 min
  status    manual only

Notes:
  "正常跳过/互斥保护" means another AQSP task is still running or the market
  window is closed. It is not a failed run.

Optional env:
  AQSP_RUNNER_TIMEOUT_SECONDS=5400   # 主链路最长 90 分钟
  AQSP_MONITOR_TIMEOUT_SECONDS=600   # 监控最长 10 分钟
  AQSP_LOCK_STALE_MINUTES=360        # 无活跃 PID 时，6 小时后视为陈旧锁
EOF
}

if [ -z "$ACTION" ]; then
    usage >&2
    exit 2
fi

sync_code_only() {
    if [ "${AQSP_IMMUTABLE_RELEASE:-false}" = "true" ]; then
        log "immutable release 运行模式：跳过 Git fetch/pull"
        return 0
    fi
    (
        release_git_sync_lock() {
            rm -f "$GIT_SYNC_LOCK_INFO_FILE"
            rmdir "$GIT_SYNC_LOCK_FILE" 2>/dev/null || true
        }

        git_lock_age_minutes() {
            local path="$1"
            local now_epoch mtime
            now_epoch="$(date +%s)"
            mtime="$(stat -c %Y "$path" 2>/dev/null || stat -f %m "$path")"
            echo $(( (now_epoch - mtime) / 60 ))
        }

        load_git_sync_lock_info() {
            if [ -f "$GIT_SYNC_LOCK_INFO_FILE" ]; then
                # shellcheck disable=SC1090
                . "$GIT_SYNC_LOCK_INFO_FILE"
            fi
        }

        git_sync_lock_is_stale() {
            if [ ! -d "$GIT_SYNC_LOCK_FILE" ]; then
                return 1
            fi
            local age_minutes pid=""
            age_minutes="$(git_lock_age_minutes "$GIT_SYNC_LOCK_FILE")"
            load_git_sync_lock_info
            pid="${GIT_SYNC_LOCK_PID:-}"
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
                return 1
            fi
            [ "$age_minutes" -ge "$GIT_LOCK_STALE_MINUTES" ]
        }

        acquire_git_sync_lock() {
            mkdir -p "$LOCK_DIR"
            local waited=0
            while ! mkdir "$GIT_SYNC_LOCK_FILE" 2>/dev/null; do
                if git_sync_lock_is_stale; then
                    stale_age="$(git_lock_age_minutes "$GIT_SYNC_LOCK_FILE")"
                    load_git_sync_lock_info
                    log "检测到陈旧 Git 同步锁，自动回收 runner=${GIT_SYNC_LOCK_RUNNER:-unknown} pid=${GIT_SYNC_LOCK_PID:-unknown} age=${stale_age}min started_at=${GIT_SYNC_LOCK_STARTED_AT:-unknown}"
                    rm -rf -- "$GIT_SYNC_LOCK_FILE"
                    continue
                fi
                if [ "$waited" -eq 0 ]; then
                    load_git_sync_lock_info
                    log "Git 同步进行中，等待释放 runner=${GIT_SYNC_LOCK_RUNNER:-unknown} pid=${GIT_SYNC_LOCK_PID:-unknown} started_at=${GIT_SYNC_LOCK_STARTED_AT:-unknown}"
                fi
                if [ "$waited" -ge "$GIT_SYNC_WAIT_SECONDS" ]; then
                    log "等待 Git 同步锁超时 ${GIT_SYNC_WAIT_SECONDS}s，取消本次同步"
                    return 1
                fi
                sleep 2
                waited=$((waited + 2))
            done
            {
                printf 'GIT_SYNC_LOCK_PID=%q\n' "$$"
                printf 'GIT_SYNC_LOCK_RUNNER=%q\n' "bt_task:${ACTION}"
                printf 'GIT_SYNC_LOCK_STARTED_AT=%q\n' "$(date '+%Y-%m-%d %H:%M:%S')"
            } >"$GIT_SYNC_LOCK_INFO_FILE"
            return 0
        }

managed_overlay_allows_dirty_state() {
            local dirty_tracked="$1"
            DIRTY_TRACKED_TEXT="$dirty_tracked" \
            RUNTIME_OVERLAY_MANIFEST_PATH="${AQSP_RUNTIME_OVERLAY_MANIFEST:-${STATE_DIR}/runtime-sync-overlay.json}" \
            python3 - <<'PY'
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

project_root = Path.cwd().resolve()
manifest_path = Path(os.environ["RUNTIME_OVERLAY_MANIFEST_PATH"]).resolve()
if not manifest_path.exists():
    raise SystemExit(1)

try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(1)

managed_raw = manifest.get("managed_files")
expected_hashes = manifest.get("file_hashes")
if not isinstance(managed_raw, list) or not managed_raw:
    raise SystemExit(1)
if not isinstance(expected_hashes, dict):
    raise SystemExit(1)

managed = set()
for raw_path in managed_raw:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SystemExit(1)
    relative = Path(raw_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise SystemExit(1)
    if relative.as_posix() != raw_path:
        raise SystemExit(1)
    managed.add(raw_path)

dirty_lines = [
    line.rstrip("\n")
    for line in os.environ.get("DIRTY_TRACKED_TEXT", "").splitlines()
    if line.strip()
]
if not dirty_lines:
    raise SystemExit(1)

for line in dirty_lines:
    if len(line) < 4:
        raise SystemExit(1)
    status = line[:2]
    path = line[3:].strip()
    if path not in managed:
        raise SystemExit(1)
    if not any(ch == "M" for ch in status) or any(
        ch not in {" ", "M"} for ch in status
    ):
        raise SystemExit(1)
    expected_hash = str(expected_hashes.get(path) or "").strip()
    if len(expected_hash) != 64 or any(
        ch not in "0123456789abcdefABCDEF" for ch in expected_hash
    ):
        raise SystemExit(1)
    file_path = (project_root / path).resolve()
    try:
        file_path.relative_to(project_root)
    except ValueError:
        raise SystemExit(1)
    if not file_path.is_file():
        raise SystemExit(1)
    if hashlib.sha256(file_path.read_bytes()).hexdigest() != expected_hash:
        raise SystemExit(1)

print(len(dirty_lines))
PY
        }

        acquire_git_sync_lock || exit 1
        trap 'release_git_sync_lock' EXIT

        cd "$PROJECT_ROOT"
        log "开始同步代码: ${REMOTE}/${BRANCH}"

        git update-index --refresh >/dev/null 2>&1 || true
        dirty_tracked="$(git status --porcelain --untracked-files=no)"
        if [ -n "$dirty_tracked" ]; then
            if overlay_match_count="$(managed_overlay_allows_dirty_state "$dirty_tracked" 2>/dev/null)"; then
                log "检测到受控 runtime overlay，跳过 Git 同步后继续运行 count=${overlay_match_count}"
                log "本次跳过 Git fetch/pull；等待仓库回归 clean 后再恢复自动同步"
                return 0
            fi
            log "检测到受 Git 管理的本地修改，拒绝自动覆盖："
            printf '%s\n' "$dirty_tracked" | tee -a "$RUN_LOG"
            exit 1
        fi

        set +e
        git fetch "$REMOTE" "$BRANCH" 2>&1 | tee -a "$RUN_LOG"
        git_fetch_exit_code=${PIPESTATUS[0]}
        set -e
        if [ "$git_fetch_exit_code" -ne 0 ]; then
            log "Git fetch 失败，退出码: ${git_fetch_exit_code}"
            exit "$git_fetch_exit_code"
        fi
        local_head="$(git rev-parse HEAD)"
        remote_head="$(git rev-parse "${REMOTE}/${BRANCH}")"
        if [ "$local_head" != "$remote_head" ]; then
            set +e
            git pull --ff-only "$REMOTE" "$BRANCH" 2>&1 | tee -a "$RUN_LOG"
            git_pull_exit_code=${PIPESTATUS[0]}
            set -e
            if [ "$git_pull_exit_code" -ne 0 ]; then
                log "Git pull 失败，退出码: ${git_pull_exit_code}"
                exit "$git_pull_exit_code"
            fi
        else
            log "代码已是最新"
        fi
    )
}

is_truthy() {
    local value
    value="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
    [[ "$value" =~ ^(1|true|yes|on)$ ]]
}

is_market_trading_day() {
    local python_bin="${AQSP_RUNTIME_PYTHON}"
    local target_date="${AQSP_TRADING_DAY_OVERRIDE_DATE:-}"
    if [ ! -x "$python_bin" ]; then
        log "[ERROR] Python 可执行文件不存在，无法检查交易日: $python_bin"
        exit 1
    fi
    PYTHONPATH="${PROJECT_ROOT}/src:${PROJECT_ROOT}:${PYTHONPATH:-}" "$python_bin" - "$target_date" <<'AQSP_CALENDAR_PY'
import sys
from datetime import date

from aqsp.core.time import is_trading_day, today_shanghai

raw = sys.argv[1].strip()
target = date.fromisoformat(raw) if raw else today_shanghai()
raise SystemExit(0 if is_trading_day(target) else 1)
AQSP_CALENDAR_PY
}

skip_non_trading_day() {
    if ! is_market_trading_day; then
        log "今日非交易日，跳过 ${ACTION} 任务"
        exit 0
    fi
}

is_calendar_weekend() {
    local python_bin="${AQSP_RUNTIME_PYTHON}"
    local target_date="${AQSP_TRADING_DAY_OVERRIDE_DATE:-}"
    PYTHONPATH="${PROJECT_ROOT}/src:${PROJECT_ROOT}:${PYTHONPATH:-}" "$python_bin" - "$target_date" <<'AQSP_WEEKEND_PY'
import sys
from datetime import date

from aqsp.core.time import today_shanghai

raw = sys.argv[1].strip()
target = date.fromisoformat(raw) if raw else today_shanghai()
raise SystemExit(0 if target.isoweekday() >= 6 else 1)
AQSP_WEEKEND_PY
}

skip_weekday_market_holiday() {
    if is_calendar_weekend; then
        return 0
    fi
    skip_non_trading_day
}

should_bridge_intraday_to_midday() {
    if ! is_truthy "${AQSP_INTRADAY_MIDDAY_BRIDGE:-true}"; then
        return 1
    fi
    local dow now_hm marker_dir marker_file
    dow="$(date +%u)"
    if [ "$dow" -ge 6 ]; then
        return 1
    fi
    if ! is_market_trading_day; then
        return 1
    fi
    now_hm=$((10#$(date +%H%M)))
    if ! { [ "$now_hm" -ge 1135 ] && [ "$now_hm" -le 1230 ]; }; then
        return 1
    fi
    marker_dir="${STATE_DIR}"
    marker_file="${marker_dir}/midday-$(date +%Y-%m-%d).done"
    if [ -f "$marker_file" ]; then
        return 1
    fi
    mkdir -p "$marker_dir"
    export AQSP_MIDDAY_MARKER_FILE="$marker_file"
    return 0
}

run_script() {
    local script_path="$1"
    shift || true
    if [ ! -f "$script_path" ]; then
        log "[ERROR] 脚本不存在: $script_path"
        exit 1
    fi
    log "开始运行: $script_path $*"
    set +e
    /bin/bash "$script_path" "$@" 2>&1 | tee -a "$RUN_LOG"
    local runner_exit_code=${PIPESTATUS[0]}
    set -e
    if [ "$runner_exit_code" -ne 0 ]; then
        log "任务执行失败，退出码: ${runner_exit_code}: ${script_path}"
    fi
    return "$runner_exit_code"
}

# best-effort 变体：脚本用**退出码表达判定结果**（不是失败）时用它。
#
# 🔴 为什么需要：`fetch_paper_arena.sh` / `fetch_push_health.sh` 用 exit 2/3 表示
# 「runner 无产物」「远端比本地旧」—— 这些是**正常判定**，不是故障。若走
# `run_script`（`set -e` 下 return 非零），整个 cron 条目会被宝塔标红，
# 久而久之「红」就失去信息量，真正的失败反而被淹没。
# 真故障（连不上 runner / rsync 失败）仍以 `[WARN]` 行写进日志，供 monitor 抓。
run_best_effort_script() {
    local script_path="$1"
    shift || true
    if [ ! -f "$script_path" ]; then
        log "[ERROR] 脚本不存在: $script_path"
        return 0
    fi
    log "开始运行（best-effort）: $script_path $*"
    set +e
    /bin/bash "$script_path" "$@" 2>&1 | tee -a "$RUN_LOG"
    local runner_exit_code=${PIPESTATUS[0]}
    set -e
    if [ "$runner_exit_code" -ne 0 ]; then
        log "[WARN] best-effort 脚本退出码 ${runner_exit_code}（判定结果，不阻断）: ${script_path}"
    fi
    return 0
}

run_best_effort_cmd() {
    # 与 run_best_effort_script 同语义，但接受**任意命令**（不是 .sh 文件）。
    #
    # 🔴 为什么不能直接复用 run_best_effort_script：它硬编码 `/bin/bash "$script_path"`。
    # 传一个 .py 进去会被 bash 当脚本读 —— 报语法错，而错误被 best-effort 吞掉，
    # 表现成「跑过了但什么都没发生」，比直接失败更难查。
    #
    # 用途：#728 的告警脚本是 Python（要 import aqsp.notifier 走备用通道），
    # 它退出码 1 表示「需要告警但所有通道都失败」—— 该记 WARN，不该阻断回流任务。
    local cmd_desc="$1"
    shift
    log "开始运行（best-effort）: $cmd_desc"
    set +e
    "$@" 2>&1 | tee -a "$RUN_LOG"
    local cmd_exit_code=${PIPESTATUS[0]}
    set -e
    if [ "$cmd_exit_code" -ne 0 ]; then
        log "[WARN] best-effort 命令退出码 ${cmd_exit_code}（不阻断）: ${cmd_desc}"
    fi
    return 0
}

run_python_script() {
    local script_path="$1"
    shift || true
    if [ ! -f "$script_path" ]; then
        log "[ERROR] 脚本不存在: $script_path"
        exit 1
    fi
    local python_bin="${AQSP_RUNTIME_PYTHON}"
    if ! aqsp_require_runtime_python "$python_bin"; then
        log "[ERROR] 拒绝使用非 release Python 运行任务: ${python_bin}"
        return 1
    fi
    log "开始运行: ${python_bin} ${script_path} $*"
    set +e
    "$python_bin" "$script_path" "$@" 2>&1 | tee -a "$RUN_LOG"
    local runner_exit_code=${PIPESTATUS[0]}
    set -e
    if [ "$runner_exit_code" -ne 0 ]; then
        log "任务执行失败，退出码: ${runner_exit_code}: ${script_path}"
    fi
    return "$runner_exit_code"
}

run_synced_task_with_result() {
    local result_file="${STATE_DIR}/sync-${ACTION}-$(date +%Y%m%d%H%M%S)-$$.env"
    rm -f "$result_file"
    SYNC_TASK_STATUS="unknown"
    SYNC_TASK_SKIPPED="false"
    export AQSP_SYNC_RESULT_FILE="$result_file"
    local sync_exit_code=0
    run_script "${PROJECT_ROOT}/scripts/server_sync_and_run.sh" || sync_exit_code=$?
    unset AQSP_SYNC_RESULT_FILE
    local status="unknown"
    local result_exit_code=""
    if [ -f "$result_file" ]; then
        # shellcheck disable=SC1090
        . "$result_file"
        result_exit_code="${exit_code:-}"
        rm -f "$result_file"
    fi
    SYNC_TASK_STATUS="$status"
    if [ "$sync_exit_code" -eq 0 ] && [ "$status" = "completed" ]; then
        return 0
    fi
    if [ "$sync_exit_code" -eq 0 ] && [ "$status" = "skipped_lock" ]; then
        SYNC_TASK_SKIPPED="true"
        log "同步任务因主链路互斥正常跳过，不写入完成标记"
        return 0
    fi
    log "同步任务未成功完成 status=${status} exit_code=${result_exit_code:-${sync_exit_code:-1}}"
    if [ "$sync_exit_code" -ne 0 ]; then
        return "$sync_exit_code"
    fi
    return 1
}

if [ "${AQSP_IMMUTABLE_RELEASE:-false}" != "true" ] && [ ! -d "${PROJECT_ROOT}/.git" ]; then
    echo "Git repo not found: ${PROJECT_ROOT}" >&2
    exit 1
fi

export AQSP_PROJECT_ROOT="$PROJECT_ROOT"
export TZ="${TZ:-Asia/Shanghai}"

case "$ACTION" in
    daily)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="daily"
        export AQSP_RUNNER_SCRIPT=scripts/daily_pipeline.sh
        run_script "${PROJECT_ROOT}/scripts/server_sync_and_run.sh"
        ;;
    intraday)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="intraday"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        export AQSP_INTRADAY_NOTIFY="${AQSP_INTRADAY_NOTIFY:-false}"
        if should_bridge_intraday_to_midday; then
            export AQSP_RUN_TASK_ID="midday"
            export AQSP_NOTIFY="false"
            export AQSP_GATE_NOTIFY="false"
            export AQSP_INTRADAY_NOTIFY="${AQSP_INTRADAY_NOTIFY:-false}"
            export AQSP_RUNNER_SCRIPT=scripts/midday_refresh.sh
            if run_synced_task_with_result; then
                if [ "$SYNC_TASK_SKIPPED" = "true" ]; then
                    log "午盘桥接因已有主链路运行而跳过，不写完成标记；后续定时仍可重试"
                    exit 0
                else
                    touch "$AQSP_MIDDAY_MARKER_FILE"
                    log "午盘桥接已完成，今日不再重复触发"
                    exit 0
                fi
            else
                # A failed bridge must not be retried by every 10-minute
                # intraday tick. The dedicated 12:05 midday task remains the
                # retry path and does not consult this bridge marker.
                touch "$AQSP_MIDDAY_MARKER_FILE"
                log "午盘桥接失败，今日不再重复桥接；12:05 午盘任务仍会独立重试"
                exit 1
            fi
        fi
        # A no-op must not acquire the shared runner lock (e.g. the 22:30
        # variant refresh). Bridge first; both scan entries share one window.
        # shellcheck disable=SC1090
        source "$(dirname "$RUNTIME_PYTHON_HELPER")/intraday_window.sh"
        if ! aqsp_intraday_window_open; then
            log "当前不在盘中刷新时段，跳过（未进入主链路互斥锁）"
            exit 0
        fi
        export AQSP_RUNNER_SCRIPT=scripts/intraday_refresh.sh
        run_synced_task_with_result
        ;;
    midday)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="midday"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        export AQSP_INTRADAY_NOTIFY="${AQSP_INTRADAY_NOTIFY:-false}"
        export AQSP_RUNNER_SCRIPT=scripts/midday_refresh.sh
        if run_synced_task_with_result; then
            if [ "$SYNC_TASK_SKIPPED" = "true" ]; then
                log "午盘任务因已有主链路运行而跳过，不写完成标记；后续定时仍可重试"
            else
                marker_file="${AQSP_MIDDAY_MARKER_FILE:-${STATE_DIR}/midday-$(date +%Y-%m-%d).done}"
                mkdir -p "$(dirname "$marker_file")"
                touch "$marker_file"
            fi
        else
            log "午盘任务未真实执行，不写完成标记；后续定时仍可重试"
            exit 1
        fi
        ;;
    coldstart)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="coldstart"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        run_script "${PROJECT_ROOT}/scripts/coldstart_daily.sh"
        ;;
    data-refresh)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="data_refresh"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        # 回填指数日线（沪深300 等 universe-pool 指数）到 raw sqlite，供
        # walkforward 基准/regime 解析真实指数数据。best-effort：腾讯瞬时
        # 故障不阻断主股票数据刷新，下次 data-refresh 自动增量补齐。
        run_python_script "${PROJECT_ROOT}/scripts/backfill_index_to_sqlite.py" \
            --db "${AQSP_SQLITE_DB_PATH:-${AQSP_VARIANT_DB:-/opt/market-data/astocks_raw.db}}" \
            || log "指数日线回填未完成，将在下次 data-refresh 重试"
        run_python_script "${PROJECT_ROOT}/scripts/refresh_sqlite_batch.py" \
            --db "${AQSP_SQLITE_DB_PATH:-${AQSP_VARIANT_DB:-/opt/market-data/astocks_raw.db}}" \
            --state "${STATE_DIR}/sqlite-refresh-cursor.json" \
            --batch-size "${AQSP_DATA_REFRESH_BATCH_SIZE:-120}" \
            --universe-limit "${AQSP_DATA_REFRESH_UNIVERSE_LIMIT:-0}" \
            --min-amount "${AQSP_MIN_AVG_AMOUNT:-50000000}" \
            --query-timeout-seconds "${AQSP_DATA_QUERY_TIMEOUT_SECONDS:-4}" \
            --max-runtime-seconds "${AQSP_DATA_REFRESH_MAX_RUNTIME_SECONDS:-480}" \
            --batches "${AQSP_DATA_REFRESH_BATCHES:-0}"
        ;;
    variant-refresh)
        skip_non_trading_day
        export AQSP_RUN_TASK_ID="variant_refresh"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        # 变体刷新属于离线计算：在线服务机只投递到已登记 runner，
        # runner 完成后由同一入口拉回状态/产物并刷新 prod 首页快照。
        run_script "${PROJECT_ROOT}/scripts/runner/dispatch_variant_refresh.sh"
        ;;
    walkforward-gate)
        export AQSP_RUN_TASK_ID="walkforward_gate"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="${AQSP_WALKFORWARD_GATE_NOTIFY:-false}"
        sync_code_only
        # 重型 gate 只能在 runner 执行。在线服务机只投递异步 transient service，
        # 不在本机加载数据库、不等待回测，也不把前端节点当计算节点。
        run_script "${PROJECT_ROOT}/scripts/runner/dispatch_gate.sh"
        ;;
    runner-sync)
        # prod→runner 单向同步（代码 + raw sqlite + gate 快照），周六盘后运行。
        # 此前该脚本纯手动、无任何调度方，runner 3y 库停在 20260918，
        # 生产 gate 被 blocked_cutoff 守卫秒退（整改路线图 P0 #2）。
        # 脚本自带新鲜度探针：落后超过 AQSP_SYNC_STALE_DAYS（默认 7 天）时
        # 输出 [ALERT][runner_sync] 告警行供 monitors 捕捉。
        export AQSP_RUN_TASK_ID="runner_sync"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        run_script "${PROJECT_ROOT}/scripts/runner_sync.sh"
        ;;
    monitor)
        skip_weekday_market_holiday
        export AQSP_RUN_TASK_ID="monitor"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        run_script "${PROJECT_ROOT}/scripts/server_monitor.sh"
        ;;
    news)
        skip_weekday_market_holiday
        export AQSP_RUN_TASK_ID="news"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        run_script "${PROJECT_ROOT}/scripts/news_catalysts.sh"
        ;;
    event-data)
        skip_weekday_market_holiday
        export AQSP_RUN_TASK_ID="event_data"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        # 盘前把「事件 / 风险面」数据源刷进 pit_cache/*.csv，供 EventCalendar.from_cache 消费。
        # best-effort：单源失败不阻断其余源，故失败只记日志、不拖垮整个计划任务。
        run_script "${PROJECT_ROOT}/scripts/preload_event_data.sh" \
            || log "事件数据预加载未全部成功，将在下次 event-data 重试"
        ;;
    status)
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        run_script "${PROJECT_ROOT}/scripts/server_status.sh"
        ;;
    fetch-runner-artifacts)
        # prod→runner 单向回流：把 runner 上**只存在于那台机器**的产物拉回 prod。
        #
        # 🔴 为什么必须在 prod 侧定时跑：runner 无连回 prod 的权限
        # （`Permission denied (publickey)`），只能 prod 主动拉。此前这两个产物
        # 要么完全没回流（push_health，#662 之前面板上是 404），要么靠手工补。
        #
        # 交易日照常跑（15:35 收盘后），非交易日也跑 —— 这两份产物描述的是
        # 「最近一次状态」，周末拉一次能让页面上的 `age_hours` 保持可信，
        # 且脚本自带日期单调性守卫（远端更旧不覆盖），重复拉无副作用。
        export AQSP_RUN_TASK_ID="fetch_runner_artifacts"
        export AQSP_NOTIFY="false"
        export AQSP_GATE_NOTIFY="false"
        sync_code_only
        # 两个脚本都用 exit 2/3 表达「无产物 / 远端更旧」这类判定，走 best-effort。
        run_best_effort_script "${PROJECT_ROOT}/scripts/fetch_paper_arena.sh"
        run_best_effort_script "${PROJECT_ROOT}/scripts/fetch_push_health.sh"
        # 🔴 回流**之后**立刻检查推送通道是否连续失败（#728）。
        #
        # 为什么必须在这里、而不是让老大去看面板：11-25 起当时的推送通道（企微机器人）
        # 权限过期，连续 8 个交易日、18 次推送全部失败而无人发现 —— 因为失败只躺在
        # runner 的 cron.log 里，而唯一会「主动通知」的渠道正是坏掉的那个。
        # 这个脚本走**备用通道**（serverchan / telegram / bark / pushplus 等，
        # 见 `aqsp.notifier`），与主通道解耦，主通道全挂时它仍然能送出去。
        #
        # 用 run_best_effort_cmd 而非 run_python_script：它退出码 1 表示
        # 「需要告警但所有备用通道都失败」，那是真故障，值得记 WARN；
        # 但不该让一条告警把整晚的批处理染红。
        run_best_effort_cmd "alert_push_channel.py" \
            "${PYTHON_BIN:-python3}" \
            "${PROJECT_ROOT}/scripts/monitor/alert_push_channel.py"
        # 🔴 再检查「排期了但每天在失败」的任务（#740）。
        #
        # 与上面的 alert_push_channel.py 是**两类不同的故障**：
        #   · alert_push_channel：推送通道坏了（有台账，看连续失败天数）；
        #   · check_cron_failures：别的定时任务在空转（看日志最后一轮有没有报错）。
        # 2026-12-01 起 6 条 exclusion cron 每天 `can't open file`，连续 5 个交易日
        # 无人发现 —— `crontab -l` 完全正常，报错只躺在 runner 的日志里。
        #
        # 先拉日志尾部（best-effort：连不上 runner 时 exit 1，保留本地旧副本），
        # 再判定。`--allow-missing` 是因为某些任务可能尚未首次产出日志，
        # 「还没有日志」和「日志里有失败」是两回事。
        run_best_effort_script "${PROJECT_ROOT}/scripts/data/fetch_cron_logs.sh"
        run_best_effort_cmd "check_cron_failures.py" \
            "${PYTHON_BIN:-python3}" \
            "${PROJECT_ROOT}/scripts/monitor/check_cron_failures.py" \
            --allow-missing --quiet-ok
        ;;    help|-h|--help)
        usage
        ;;
    *)
        usage >&2
        exit 2
        ;;
esac

find "$LOG_DIR" -name "bt-*.log" -mtime +30 -delete 2>/dev/null || true
