#!/usr/bin/env bash
# dispatch_variant_refresh.sh — 在线服务机只投递变体刷新到 runner，并拉回产物。
# 变体实验读取 runner 同步的 raw SQLite；在线服务机不加载数据库、不执行 Python 变体计算。
set -euo pipefail

RUNNER_HOST="${RUNNER_HOST:-root@38.147.170.174}"
RUNNER_PORT="${RUNNER_PORT:-31777}"
RUNNER_ROOT="${RUNNER_ROOT:-/opt/aqsp-runner}"
RUNNER_NODE_ID="${RUNNER_NODE_ID:-aqsp-runner}"
RUNNER_UNIT="${RUNNER_UNIT:-aqsp-variant-refresh-dispatched}"
DISPATCH_TIMEOUT_SECONDS="${AQSP_VARIANT_DISPATCH_TIMEOUT_SECONDS:-900}"
TRANSFER_TIMEOUT_SECONDS="${AQSP_VARIANT_TRANSFER_TIMEOUT_SECONDS:-30}"
PROJECT_ROOT="${AQSP_PROJECT_ROOT:-/opt/aqsp}"
RUNTIME_ROOT="${AQSP_RUNTIME_ROOT:-$PROJECT_ROOT}"
RUNTIME_DATA_ROOT="${AQSP_RUNTIME_DATA_ROOT:-${RUNTIME_ROOT}/data}"
LOCAL_VARIANT_ROOT="${AQSP_VARIANT_RUNTIME_ROOT:-${RUNTIME_DATA_ROOT}/runtime}"

if [ "$RUNNER_NODE_ID" != "aqsp-runner" ]; then
  echo "拒绝投递：未登记或非重计算节点 RUNNER_NODE_ID=${RUNNER_NODE_ID}" >&2
  exit 125
fi
# Bind node identity to the registered endpoint; an environment label alone is
# not evidence that an arbitrary host is the compute node.
if [ "$RUNNER_HOST" != "root@38.147.170.174" ] || [ "$RUNNER_PORT" != "31777" ]; then
  echo "拒绝投递：SSH 目标与已登记的 aqsp-runner 不一致" >&2
  exit 125
fi
case "$DISPATCH_TIMEOUT_SECONDS" in
  ''|*[!0-9]*|0)
    echo "拒绝投递：AQSP_VARIANT_DISPATCH_TIMEOUT_SECONDS 必须是正整数" >&2
    exit 125
    ;;
esac
case "$TRANSFER_TIMEOUT_SECONDS" in
  ''|*[!0-9]*|0)
    echo "拒绝投递：AQSP_VARIANT_TRANSFER_TIMEOUT_SECONDS 必须是正整数" >&2
    exit 125
    ;;
esac

command -v ssh >/dev/null 2>&1 || { echo "缺少 ssh，拒绝投递变体刷新" >&2; exit 1; }
command -v rsync >/dev/null 2>&1 || { echo "缺少 rsync，拒绝拉回变体产物" >&2; exit 1; }
command -v timeout >/dev/null 2>&1 || { echo "缺少 timeout，拒绝无界投递变体刷新" >&2; exit 125; }

SSH=(ssh -p "$RUNNER_PORT" -o BatchMode=yes -o ConnectTimeout="${RUNNER_CONNECT_TIMEOUT_SECONDS:-15}" -o ServerAliveInterval=5 -o ServerAliveCountMax=3)
RSYNC_SSH="ssh -p ${RUNNER_PORT} -o BatchMode=yes -o ConnectTimeout=${RUNNER_CONNECT_TIMEOUT_SECONDS:-15} -o ServerAliveInterval=5 -o ServerAliveCountMax=3"
REMOTE_VARIANT_ROOT="$RUNNER_ROOT/variant_run"
REMOTE_STATUS="$REMOTE_VARIANT_ROOT/variant_refresh_status.json"
REMOTE_RESULTS="$REMOTE_VARIANT_ROOT/variant_results.json"
REMOTE_CURSOR="$REMOTE_VARIANT_ROOT/variant_results_cursor.json"

# systemd --wait 将等待发生在 runner；本机只等待 SSH，不执行变体 Python。
set +e
timeout --signal=TERM --kill-after=15s "$DISPATCH_TIMEOUT_SECONDS" \
  "${SSH[@]}" "$RUNNER_HOST" \
  "RUNNER_ROOT='$RUNNER_ROOT' RUNNER_UNIT='$RUNNER_UNIT' VARIANT_ROOT='$REMOTE_VARIANT_ROOT' bash -s" <<'REMOTE'
set -euo pipefail
: "${RUNNER_ROOT:?}"
: "${RUNNER_UNIT:?}"
: "${VARIANT_ROOT:?}"
RELEASE="$RUNNER_ROOT/aqsp-scheduler-current"
SCRIPT="$RELEASE/scripts/maintenance/variant_refresh.sh"
DB="$RUNNER_ROOT/data/astocks_raw.db"
[ -d "$RUNNER_ROOT" ] || { echo "runner 根目录不存在: $RUNNER_ROOT" >&2; exit 2; }
[ -x "$SCRIPT" ] || { echo "runner 变体脚本不存在或不可执行: $SCRIPT" >&2; exit 2; }
[ -s "$DB" ] || { echo "runner raw SQLite 不存在或为空: $DB" >&2; exit 2; }
mkdir -p "$VARIANT_ROOT/logs"
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "${RUNNER_UNIT}.service"; then
  echo "变体刷新已在 runner 运行，跳过重复投递: ${RUNNER_UNIT}.service"
  exit 75
fi
command -v systemd-run >/dev/null 2>&1 || {
  echo "runner 缺少 systemd-run，拒绝无界投递变体刷新" >&2
  exit 125
}
systemd-run --quiet --wait --collect --unit="$RUNNER_UNIT" \
  -p CPUQuota=100% -p MemoryMax=3G -p MemorySwapMax=0 \
  -p TasksMax=128 -p RuntimeMaxSec=900 \
  --setenv=AQSP_COMPUTE_NODE_ID=aqsp-runner \
  --setenv=AQSP_PROJECT_ROOT="$RELEASE" \
  --setenv=AQSP_RUNTIME_ROOT="$RUNNER_ROOT" \
  --setenv=AQSP_RUNTIME_DATA_ROOT="$RUNNER_ROOT/data" \
  --setenv=AQSP_VARIANT_DB="$DB" \
  --setenv=AQSP_VARIANT_RESULTS="$VARIANT_ROOT/variant_results.json" \
  --setenv=AQSP_VARIANT_REFRESH_STATUS="$VARIANT_ROOT/variant_refresh_status.json" \
  --setenv=AQSP_VARIANT_CURSOR_PATH="$VARIANT_ROOT/variant_results_cursor.json" \
  --setenv=AQSP_VARIANT_REFRESH_LOCK="$VARIANT_ROOT/variant-results-refresh.lock" \
  --setenv=AQSP_VARIANT_LOG_DIR="$VARIANT_ROOT/logs" \
  --setenv=AQSP_HOME_SNAPSHOT_PATH="$VARIANT_ROOT/home_dashboard_snapshot.json" \
  --working-directory="$RUNNER_ROOT" \
  /bin/bash "$SCRIPT"
REMOTE
REMOTE_RC=$?
set -e

# 另一轮仍在运行时，不能把其尚未完成的产物当作本轮结果拉回。
case "$REMOTE_RC" in
  75|124|137|255)
    # 超时、断连或重复投递时无法确认远端停止，不读取可能仍在变化的文件。
    exit "$REMOTE_RC"
    ;;
esac

# 状态/结果即使任务失败也尽量拉回，供首页显示 failed/timed_out，而不是沿用旧 completed。
mkdir -p "$LOCAL_VARIANT_ROOT"
TRANSFER_RC=0
for pair in \
  "$REMOTE_STATUS|$LOCAL_VARIANT_ROOT/variant_refresh_status.json" \
  "$REMOTE_RESULTS|$LOCAL_VARIANT_ROOT/variant_results.json" \
  "$REMOTE_CURSOR|$LOCAL_VARIANT_ROOT/variant_results_cursor.json"; do
  remote_path="${pair%%|*}"
  local_path="${pair#*|}"
  probe_rc=0
  timeout --signal=TERM --kill-after=2s "$TRANSFER_TIMEOUT_SECONDS" \
    "${SSH[@]}" "$RUNNER_HOST" "test -f '$remote_path'" >/dev/null 2>&1 || probe_rc=$?
  if [ "$probe_rc" -eq 0 ]; then
    tmp_path="${local_path}.dispatch.$$"
    if timeout --signal=TERM --kill-after=2s "$TRANSFER_TIMEOUT_SECONDS" \
      rsync -a -e "$RSYNC_SSH" "$RUNNER_HOST:$remote_path" "$tmp_path"; then
      mv -f -- "$tmp_path" "$local_path"
    else
      rm -f -- "$tmp_path"
      echo "警告：拉回变体产物失败: $remote_path" >&2
      TRANSFER_RC=1
    fi
  elif [ "$probe_rc" -ne 1 ]; then
    echo "警告：检查变体产物失败或超时: $remote_path" >&2
    TRANSFER_RC=1
    break
  fi
done

# 首页快照由 prod 读取已拉回的私有产物生成；不在 runner 侧把快照当生产证据。
if [ -f "$LOCAL_VARIANT_ROOT/variant_refresh_status.json" ] && [ -x "$PROJECT_ROOT/scripts/runtime_python.sh" ]; then
  # 仅刷新展示快照，失败不覆盖变体任务原始退出码。
  # shellcheck disable=SC1090
  source "$PROJECT_ROOT/scripts/runtime_python.sh"
  PYTHON_BIN="$(aqsp_runtime_python "$PROJECT_ROOT")"
  if aqsp_require_runtime_python "$PYTHON_BIN" "$PROJECT_ROOT"; then
    AQSP_RUN_TASK_ID=variant-refresh "$PYTHON_BIN" "$PROJECT_ROOT/scripts/write_home_snapshot.py" --task-id variant-refresh >/dev/null 2>&1 || true
  else
    # 🔴 2026-12-08：这里原来什么都不说 —— `aqsp_require_runtime_python` 的报错走 stderr，
    # 但本脚本由 cron 直接调用，整段 stderr 会被吞进宝塔 wrapper 的日志里，
    # 而 `exit "$TRANSFER_RC"` 又只留一个「退出码 1」。结果变体刷新连续 5 个交易日
    # 失败（12-01~12-07），运维只看到「exit=1」，无法判断是投递失败、产物缺失
    # 还是解释器不可用（#693 的同一形态：**跑了但失败，原因不可见**）。
    # 首页快照刷新失败**不改退出码**（它不是主产物），但必须说出来。
    echo "警告：首页快照未刷新 —— 运行时 Python 不可用: $PYTHON_BIN" >&2
  fi
fi

if [ "$REMOTE_RC" -ne 0 ]; then
  # 🔴 远端任务失败时，本脚本此前只 `exit "$REMOTE_RC"`，**不带任何原因**。
  # 远端 stderr 被 `timeout ... ssh` 的管道吞掉，cron 日志里只剩「退出码 1」。
  # 现在把远端退出码与「产物是否拉回」一起说清楚 —— 排查时第一步要能区分
  # 「远端没跑」和「跑了但产物没生成」。
  echo "变体刷新失败：远端退出码 ${REMOTE_RC}（产物拉回状态 TRANSFER_RC=${TRANSFER_RC}）" >&2
  # 🔴 还要把**远端的日志尾部**带回来。`variant_refresh.sh` 的 `log()` 会把真正的
  # 根因（比如「运行时 Python 不存在或不可执行: …」）写进 runner 的
  # `${REMOTE_VARIANT_ROOT}/logs/variant-refresh-<date>.log`，但 prod 这边看不到 ——
  # 2026-12-01~12-07 那 5 天，根因**一直在日志里**，只是没人会上 runner 去看。
  # 拉不回日志不算失败（诊断信息，不能盖掉真实退出码）。
  remote_log="${REMOTE_VARIANT_ROOT}/logs/variant-refresh-$(date +%Y-%m-%d).log"
  log_tail="$(timeout --signal=TERM --kill-after=2s "$TRANSFER_TIMEOUT_SECONDS" \
    "${SSH[@]}" "$RUNNER_HOST" "tail -n 15 '$remote_log' 2>/dev/null" 2>/dev/null)" || log_tail=""
  if [ -n "$log_tail" ]; then
    echo "  —— runner 日志尾部（${remote_log}）——" >&2
    printf '%s\n' "$log_tail" >&2
  else
    echo "  （未能取回 runner 日志 ${remote_log} —— 需登录 runner 查看）" >&2
  fi
  if [ "$TRANSFER_RC" -ne 0 ]; then
    echo "  且部分产物未能拉回，本地状态文件可能仍是上一轮的值 —— 首页可能显示过期的 completed。" >&2
  fi
  exit "$REMOTE_RC"
fi
if [ "$TRANSFER_RC" -ne 0 ]; then
  echo "变体刷新：远端成功但产物拉回失败（TRANSFER_RC=${TRANSFER_RC}）—— 本地状态未更新。" >&2
fi
exit "$TRANSFER_RC"
