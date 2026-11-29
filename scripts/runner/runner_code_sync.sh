#!/usr/bin/env bash
# runner_code_sync.sh — 只把 immutable release 的代码同步到 runner。
#
# 这个入口不触碰 runner 的 data/、reports/ 或 gate cache，也不启动任何
# walk-forward。它用于在资源门禁或修复脚本更新后，安全更新 runner current。
# 根目录 data/ 使用锚定排除规则；不能写成 --exclude data/，否则会误伤
# src/aqsp/data/ 代码包。
set -euo pipefail

RUNNER_HOST="${RUNNER_HOST:-root@38.147.170.174}"
RUNNER_PORT="${RUNNER_PORT:-31777}"
RUNNER_ROOT="${RUNNER_ROOT:-/opt/aqsp-runner}"
RELEASE_LINK="${RELEASE_LINK:-/opt/aqsp-releases/aqsp-scheduler-current}"

RSYNC_SSH="ssh -p ${RUNNER_PORT} -o StrictHostKeyChecking=accept-new -o BatchMode=yes"
log() { printf '[code-sync %s] %s\n' "$(date '+%F %T')" "$*"; }

command -v rsync >/dev/null 2>&1 || { echo "缺少 rsync" >&2; exit 1; }
[ -L "$RELEASE_LINK" ] || { echo "当前 release 不是软链：$RELEASE_LINK" >&2; exit 1; }
SOURCE="$(readlink -f "$RELEASE_LINK")"
[ -d "$SOURCE" ] || { echo "release 不存在：$SOURCE" >&2; exit 1; }
SHA="$(basename "$SOURCE")"
case "$SHA" in
  ''|*[!0-9a-fA-F]*) echo "release SHA 非法：$SHA" >&2; exit 1 ;;
esac
DEST="$RUNNER_ROOT/releases/$SHA"

log "同步代码 release=$SHA → $RUNNER_HOST:$DEST"
$RSYNC_SSH "$RUNNER_HOST" "mkdir -p '$DEST'"

# 只排除传输根目录的运行时目录；src/aqsp/data/ 必须保留。
rsync -aP --delete -e "$RSYNC_SSH" \
  --exclude='/.git/' \
  --exclude='/data/' \
  --exclude='/reports/' \
  --exclude='/frontend/node_modules/' \
  --exclude='/frontend/dist/' \
  --exclude='/**/__pycache__/' \
  --exclude='*.pyc' \
  "$SOURCE/" "$RUNNER_HOST:$DEST/"

log "校验目标 release 完整性"
$RSYNC_SSH "$RUNNER_HOST" "
  set -e
  R='$DEST'
  for sub in src/aqsp/data src/aqsp/strategies src/aqsp/core scripts/runner; do
    [ -d \"\$R/\$sub\" ] || { echo \"MISSING:\$sub\" >&2; exit 3; }
  done
  n=\$(find \"\$R/src\" -name '*.py' -type f | wc -l)
  [ \"\$n\" -ge 200 ] || { echo \"TOO_FEW_PY:\$n\" >&2; exit 4; }
  echo \"OK py=\$n\"
"

# 只有完整性校验通过后才切 current；rollback/current 都用临时软链原子替换。
$RSYNC_SSH "$RUNNER_HOST" "
  set -e
  CURRENT='$RUNNER_ROOT/aqsp-scheduler-current'
  ROLLBACK='$RUNNER_ROOT/aqsp-scheduler-rollback'
  DEST='$DEST'
  if [ -L \"\$CURRENT\" ]; then
    OLD=\$(readlink -f \"\$CURRENT\" || true)
    if [ -n \"\$OLD\" ] && [ \"\$OLD\" != \"\$DEST\" ] && [ -d \"\$OLD\" ]; then
      ln -sfn \"\$OLD\" \"\${ROLLBACK}.tmp\"
      mv -Tf \"\${ROLLBACK}.tmp\" \"\$ROLLBACK\"
    fi
  fi
  ln -sfn \"\$DEST\" \"\${CURRENT}.tmp\"
  mv -Tf \"\${CURRENT}.tmp\" \"\$CURRENT\"
  printf '%s\\n' '$SHA' > '$RUNNER_ROOT/RELEASE_SHA.tmp'
  mv -Tf '$RUNNER_ROOT/RELEASE_SHA.tmp' '$RUNNER_ROOT/RELEASE_SHA'
  printf 'current=%s sha=%s\\n' \"\$(readlink -f \"\$CURRENT\")\" \"\$(cat '$RUNNER_ROOT/RELEASE_SHA')\"
"
log "完成：runner current=$DEST；未同步运行时数据，未启动任务"
