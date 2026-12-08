#!/usr/bin/env bash
# fetch_push_health.sh — 在 prod（在线服务机）上执行：单向 pull runner 的推送健康状态。
#
# 背景（#662）：`#654` 让推荐类推送只推已过门模式，当前 6 个模式 0 个过门 ⇒
# 盘中「今日推荐」长期静默。静默原因只写在 runner 的 `shortline/push_health.json`，
# 面板上什么都没有 ⇒ 用户分不清「刻意静默」和「系统挂了」。本脚本补回流，
# 复用 fetch_paper_arena.sh 的单向 pull 范式（prod 主动拉，runner 无连回权限）。
#
# 消费闭环：拉到 `$DEST`（缺省 = `${RUNTIME_DATA_ROOT}/push_health.json`），
# `backend/push_health_bridge.py` 默认就读这个路径。
#
# 与影子账户回流的**关键差异**：这份产物的价值是「最近一次状态是什么」，
# 所以**旧不等于该丢**。
#   - 远端缺产物 / 结构非法       ⇒ exit 2，保留本地旧文件（不覆盖）；
#   - 远端日期**早于**本地已有日期 ⇒ exit 3，保留本地（防 runner 重装后回退）；
#   - 远端日期不晚于本地          ⇒ exit 0，仍覆盖（内容可能补了原因码计数）；
#   - 连不上 runner               ⇒ exit 1，保留本地旧文件；
#   - 其余（含很旧的记录）        ⇒ rsync 覆盖，exit 0。
# 「记录很旧」由后端按 `date` 判 `is_today=false` 并在页面上说明 ——
# 在回流这一层拦掉它，只会让页面从「最近记录是 12-05」退化成「未回流」，信息更少。
#
# 退出码是 best-effort 语义：调用方（cron / 跑批）只记日志，绝不因此阻断。
#
# 用法（在 prod 上）：
#   DRY_RUN=1 bash scripts/data/fetch_push_health.sh    # 只判定，不实际拉
#   DEST=... bash scripts/data/fetch_push_health.sh
#
# ⚠️ 本文件含中文，`$VAR` 后紧跟全角字符会让 bash 把多字节首字节吞进变量名
#    （set -u 下报 unbound variable）→ 一律写 ${VAR}。
set -euo pipefail

RUNNER_HOST="${RUNNER_HOST:-root@38.147.170.174}"
RUNNER_PORT="${RUNNER_PORT:-31777}"
RUNNER_ROOT="${RUNNER_ROOT:-/opt/aqsp-runner}"
PROJECT_ROOT="${AQSP_PROJECT_ROOT:-/opt/aqsp}"
RUNTIME_DATA_ROOT="${AQSP_RUNTIME_DATA_ROOT:-${PROJECT_ROOT}/data}"
DEST="${DEST:-${RUNTIME_DATA_ROOT}/push_health.json}"
DRY_RUN="${DRY_RUN:-0}"

EXIT_OK=0
EXIT_ENV=1
EXIT_NO_RESULT=2
EXIT_REGRESS=3

RSYNC_SSH="ssh -p ${RUNNER_PORT} -o BatchMode=yes -o ConnectTimeout=10"
REMOTE_FILE="${RUNNER_ROOT}/shortline/push_health.json"

log() {
  local msg="[$(date '+%F %T')] $*"
  echo "$msg"
}

# probe 必须 drain stdin，且只发一条命令（避免 ssh 多次往返）。
# 远端一次性回传：是否存在 + 业务日期 + 三个计数是否齐全。
probe="$(
  $RSYNC_SSH "$RUNNER_HOST" "F='$REMOTE_FILE' bash -s" <<'REMOTE' 2>/dev/null
set -u
f="${F}"
if [ ! -f "$f" ]; then
  echo "PRESENT=0"
else
  echo "PRESENT=1"
  python3 - "$f" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
if not isinstance(d, dict):
    sys.exit(0)
print("DATE=" + str(d.get("date") or ""))
counts = [d.get(k) for k in ("ok_count", "fail_count", "skip_count")]
print("HAS_COUNTS=1" if any(isinstance(c, int) and not isinstance(c, bool) for c in counts) else "HAS_COUNTS=0")
PY
fi
REMOTE
)" || {
  log "❌ 无法连接 runner（${RUNNER_HOST}:${RUNNER_PORT}）；保留本地旧产物"
  exit "$EXIT_ENV"
}

field() { printf '%s\n' "$probe" | sed -n "s/^$1=//p" | head -1; }
PRESENT="$(field PRESENT)"
R_DATE="$(field DATE)"
HAS_COUNTS="$(field HAS_COUNTS)"

log "远端 ${RUNNER_HOST}:${REMOTE_FILE}"
log "  PRESENT=${PRESENT} date=${R_DATE:-—} has_counts=${HAS_COUNTS:-—}"

# ── 1) 存在性 / 结构 ──
if [ "$PRESENT" != "1" ]; then
  log "判定：NO_RESULT —— runner 无产物，保留本地旧文件"
  exit "$EXIT_NO_RESULT"
fi
if [ -z "$R_DATE" ] || [ "$HAS_COUNTS" != "1" ]; then
  # 没有日期就无法判断这份数字属于哪一天；没有计数就没有可展示的东西。
  # 两种情况都 fail-closed，不覆盖本地（本地可能还有一份可读的旧记录）。
  log "判定：NO_RESULT —— 产物缺 date 或计数全缺，fail-closed 不覆盖"
  exit "$EXIT_NO_RESULT"
fi

# ── 2) 单调性：不允许用更旧的记录覆盖更新的本地副本 ──
# runner 重装/换机时 push_health.json 会从零开始（当天日期、计数归零）。
# 那种情况日期并不会倒退，但「本地有更新的日期」必须优先保留。
if [ -f "$DEST" ]; then
  L_DATE="$(python3 - "$DEST" <<'PY' 2>/dev/null || true
import json, sys
try:
    print(str(json.load(open(sys.argv[1], encoding="utf-8")).get("date") or ""))
except Exception:
    print("")
PY
)"
  if [ -n "$L_DATE" ] && [[ "$R_DATE" < "$L_DATE" ]]; then
    log "判定：REGRESS —— 远端 ${R_DATE} 早于本地 ${L_DATE}，保留本地"
    exit "$EXIT_REGRESS"
  fi
  log "  本地已有 date=${L_DATE:-—}"
fi

if [ "$DRY_RUN" = "1" ]; then
  log "DRY_RUN=1，判定 OK（date=${R_DATE}），未实际拉取"
  exit 0
fi

# ── 3) 拉取：先下到临时文件，校验后再原子替换 ──
mkdir -p "$(dirname "$DEST")"
TMP="${DEST}.tmp.$$"
trap 'rm -f "$TMP"' EXIT
if ! rsync -a -e "$RSYNC_SSH" "${RUNNER_HOST}:${REMOTE_FILE}" "$TMP"; then
  log "❌ rsync 失败；保留本地旧产物"
  exit "$EXIT_ENV"
fi
# 落盘后再验一次，防「传输中途 runner 重写了文件」
if ! python3 - "$TMP" <<'PY' >/dev/null 2>&1
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
assert isinstance(d, dict), "object"
assert d.get("date"), "date"
assert any(isinstance(d.get(k), int) and not isinstance(d.get(k), bool)
           for k in ("ok_count", "fail_count", "skip_count")), "counts"
PY
then
  log "❌ 拉取产物校验失败；保留本地旧产物"
  exit "$EXIT_NO_RESULT"
fi
mv -f "$TMP" "$DEST"
trap - EXIT
log "✅ 推送健康状态回流完成：${REMOTE_FILE} → ${DEST}（date=${R_DATE}）"
exit "$EXIT_OK"
