#!/usr/bin/env bash
# dispatch_gate.sh — 在线服务机只负责把 gate 投递给计算节点。
# 该脚本不会在 aqsp-server 本地加载数据库或启动 Python 回测。
set -euo pipefail

RUNNER_HOST="${RUNNER_HOST:-root@38.147.170.174}"
RUNNER_PORT="${RUNNER_PORT:-31777}"
RUNNER_ROOT="${RUNNER_ROOT:-/opt/aqsp-runner}"
RUNNER_UNIT="${RUNNER_UNIT:-aqsp-gate-dispatched}"

command -v ssh >/dev/null 2>&1 || { echo "缺少 ssh，拒绝投递 gate" >&2; exit 1; }
SSH=(ssh -p "$RUNNER_PORT" -o BatchMode=yes -o ConnectTimeout="${RUNNER_CONNECT_TIMEOUT_SECONDS:-15}")
"${SSH[@]}" "$RUNNER_HOST" "RUNNER_ROOT='$RUNNER_ROOT' RUNNER_UNIT='$RUNNER_UNIT' bash -s" <<'REMOTE'
set -euo pipefail
: "${RUNNER_ROOT:?}"
: "${RUNNER_UNIT:?}"
RELEASE="$RUNNER_ROOT/aqsp-scheduler-current"
GATE="$RELEASE/scripts/runner/runner_gate.sh"
[ -x "$GATE" ] || { echo "runner gate 不存在或不可执行: $GATE" >&2; exit 2; }
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "${RUNNER_UNIT}.service"; then
  echo "gate 已在 runner 运行，跳过重复投递: ${RUNNER_UNIT}.service"
  exit 0
fi
command -v systemd-run >/dev/null 2>&1 || {
  echo "runner 缺少 systemd-run，拒绝无界投递 gate" >&2
  exit 3
}
systemd-run --quiet --collect --unit="$RUNNER_UNIT" \
  --setenv=AQSP_COMPUTE_NODE_ID=aqsp-runner \
  --working-directory="$RUNNER_ROOT" \
  /bin/bash "$GATE"
echo "gate 已投递到 runner: ${RUNNER_UNIT}.service"
REMOTE
