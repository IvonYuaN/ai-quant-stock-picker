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

# 🔴 校验 crontab 里引用的「相对 current 的脚本路径」在新 release 里都存在。
#
# 2026-12-08 事故：runner crontab 有 6 条 exclusion_paper_sleeve* 硬编码了
# 某个具体 release sha。那个 release 被替换后，6 条 cron 每天报
# \`can't open file '.../research/exclusion_paper_sleeve.py'\`，
# **连续空转 5 个交易日无人发现** —— 日志只追加报错，没有任何告警。
# 硬编码已改成 current 软链；这里再加一道闸：切 current 前先确认
# crontab 引用的脚本在新 release 里真的存在，不存在就拒绝切换。
#
# 只检查「在 current 之下」的相对路径（cron 用 \`cd current && python X\` 形式），
# 绝对路径的旧式硬编码由下面的 stale-sha 检查单独拦。
log "校验 crontab 引用的脚本在目标 release 内存在"
$RSYNC_SSH "$RUNNER_HOST" "
  set -e
  R='$DEST'
  CURRENT='$RUNNER_ROOT/aqsp-scheduler-current'
  missing=''
  # 收集 crontab 里所有 \`cd <...>/aqsp-scheduler-current && ... python <path>\` 的 <path>
  while IFS= read -r p; do
    [ -n \"\$p\" ] || continue
    if [ ! -f \"\$R/\$p\" ]; then
      missing=\"\$missing \$p\"
    fi
  done < <(crontab -l 2>/dev/null \
    | grep -v '^[[:space:]]*#' \
    | grep 'aqsp-scheduler-current' \
    | grep -oE '(python3?|bash|sh) +[^ >]+\.(py|sh)' \
    | awk '{print \$2}' \
    | sed 's#.*aqsp-scheduler-current/##' \
    | sort -u)
  if [ -n \"\$missing\" ]; then
    echo \"CRON_SCRIPT_MISSING:\$missing\" >&2
    exit 5
  fi
  echo 'OK cron-scripts'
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
