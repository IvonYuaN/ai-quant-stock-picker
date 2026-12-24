#!/usr/bin/env bash
# fetch_cron_logs.sh — 在 prod（在线服务机）上执行：单向 pull runner 的定时任务日志尾部。
#
# 背景（#740）：`check_scheduler.py` 只能回答「任务有没有被排期」，回答不了
# 「排期了但是不是每天在失败」。2026-12-01 起 runner 上 6 条 `exclusion_paper_sleeve*`
# cron 硬编码了已被替换的 release sha，每天报 `can't open file`，**连续 5 个交易日
# 空转而无人发现** —— 报错只 `>>` 追加到各自日志，`crontab -l` 看起来完全正常。
#
# 本脚本把日志**尾部**拉到 prod，交给 `scripts/monitor/check_cron_failures.py` 判定
# 并走备用通道告警。只拉尾部而不是整文件：
#   · 判定只需要「最后一轮」，而轮次边界在尾部；
#   · `data_update_3y_cron.log` 已 600KB 且只增不减，整拉会越来越慢。
# 但尾部行数要够：一轮可能几十行，`TAIL_LINES` 缺省 400 行足够覆盖最近数轮。
#
# 🔴 为什么不能只在 runner 上跑检测器：runner 上没有任何**可用的告警出口**
# （推送通道就是可能坏掉的那条），而 prod 有 `.env` 里的备用通道。
#
# 🔴 隔离回放暴露的两个失明缺口（C 线）：
# 1. 旧版每轮 `mv` 都会把本地副本 mtime 刷成「拉取时刻」。runner 停跑 100 小时，
#    prod 每天照拉旧尾部，本地副本仍是 age=0.0h ⇒ 检测器全判 ok，`stale` 永不触发。
#    现在单次 ssh 同时取远端真实 mtime（`__AQSP_MTIME__`）与 tail 内容，落盘后
#    `touch -d @<remote_mtime>` 对齐，让 stale 按远端真实更新时间生效。
# 2. 旧版单个日志回流失败时只删 .tmp、保留旧副本，退出码仍是 0；下游读到的是
#    上次成功时的旧内容 ⇒ 「旧成功掩盖新失败」。现在逐日志写
#    `${DEST_DIR}/.fetch_state/<name>.json`（ok / fetched_at_epoch / remote_mtime /
#    reason），回流中断写 ok=false，检测器据此判 unknown 并告警；恢复后写 ok=true。
#
# 退出码（best-effort 语义，调用方只记日志）：
#   0 = 拉到（或部分拉到）
#   1 = 连不上 runner（保留本地旧副本，但状态全部置为 ok=false）
#   2 = runner 上一个日志都没找到
#
# ⚠️ 本文件含中文，`$VAR` 后紧跟全角字符会让 bash 把多字节首字节吞进变量名
#    （set -u 下报 unbound variable）→ 一律写 ${VAR}。
set -euo pipefail

RUNNER_HOST="${RUNNER_HOST:-root@38.147.170.174}"
RUNNER_PORT="${RUNNER_PORT:-31777}"
RUNNER_ROOT="${RUNNER_ROOT:-/opt/aqsp-runner}"
PROJECT_ROOT="${AQSP_PROJECT_ROOT:-/opt/aqsp}"
RUNTIME_DATA_ROOT="${AQSP_RUNTIME_DATA_ROOT:-${PROJECT_ROOT}/data}"
DEST_DIR="${DEST_DIR:-${RUNTIME_DATA_ROOT}/cron_logs}"
STATE_DIR="${STATE_DIR:-${DEST_DIR}/.fetch_state}"
TAIL_LINES="${TAIL_LINES:-400}"

# 与 `scripts/monitor/check_cron_failures.py` 的 DEFAULT_RUNNER_JOBS 一一对应。
LOG_NAMES=(
    "data_update_3y_cron.log"
    "ic_diagnosis_cron.log"
    "exclusion_sleeve.log"
    "exclusion_sleeve_h10.log"
    "exclusion_sleeve_h10_high.log"
    "exclusion_sleeve_h10_h20.log"
    "exclusion_sleeve_h10_h30.log"
    "exclusion_sleeve_h10_low.log"
)

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15 -p "${RUNNER_PORT}")

mkdir -p "${DEST_DIR}" "${STATE_DIR}"

# 逐日志回流状态：ok 必须是布尔，fetched_at_epoch 供检测器判「回流本身是否停跑」。
write_state() {
  local name="$1" ok="$2" mtime_json="$3" reason="$4"
  local ts epoch
  ts="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  epoch="$(date -u '+%s')"
  printf '{"ok":%s,"fetched_at":"%s","fetched_at_epoch":%s,"remote_mtime":%s,"reason":"%s"}\n' \
    "${ok}" "${ts}" "${epoch}" "${mtime_json}" "${reason}" \
    > "${STATE_DIR}/${name}.json"
}

if ! ssh "${SSH_OPTS[@]}" "${RUNNER_HOST}" true 2>/dev/null; then
    echo "[fetch-cron-logs] 连不上 runner ${RUNNER_HOST}:${RUNNER_PORT}，保留本地旧副本" >&2
    for name in "${LOG_NAMES[@]}"; do
        write_state "${name}" "false" "null" "runner unreachable"
    done
    exit 1
fi

fetched=0
for name in "${LOG_NAMES[@]}"; do
    remote="${RUNNER_ROOT}/logs/${name}"
    # 单次 ssh 回传 mtime + 尾部；避免两次往返之间 runner 又写日志造成错配。
    # 首行是 __AQSP_MTIME__=<epoch> 或空值，之后是 tail 原文。
    if out="$(ssh "${SSH_OPTS[@]}" "${RUNNER_HOST}" \
        "printf '__AQSP_MTIME__=%s\\n' \"\$(stat -c %Y '${remote}' 2>/dev/null || true)\"; tail -n ${TAIL_LINES} '${remote}'" \
        2>/dev/null)"; then
        mtime=""
        first="${out%%$'\n'*}"
        if [[ "${first}" == __AQSP_MTIME__=* ]]; then
            mtime="${first#__AQSP_MTIME__=}"
            if [[ "${out}" == *$'\n'* ]]; then
                out="${out#*$'\n'}"
            else
                out=""
            fi
        fi
        if [ -n "${out}" ]; then
            printf '%s\n' "${out}" > "${DEST_DIR}/${name}.tmp"
            mv "${DEST_DIR}/${name}.tmp" "${DEST_DIR}/${name}"
            # mtime 对齐远端真实写入时间，防止「每天拉取」把停跑刷成健康。
            # 用 python3 os.utime 而非 GNU touch -d，保证 macOS/Linux 一致。
            if [[ "${mtime}" =~ ^[0-9]+$ ]]; then
                python3 - "${DEST_DIR}/${name}" "${mtime}" <<'PY' 2>/dev/null || true
import os, sys
os.utime(sys.argv[1], (int(sys.argv[2]), int(sys.argv[2])))
PY
                write_state "${name}" "true" "${mtime}" "ok"
            else
                write_state "${name}" "true" "null" "ok (remote mtime unknown)"
            fi
            fetched=$((fetched + 1))
        else
            rm -f "${DEST_DIR}/${name}.tmp"
            write_state "${name}" "false" "null" "empty remote tail"
        fi
    else
        # 单个失败不拖垮整体；但必须写 ok=false，旧副本不能被当成最新状态。
        rm -f "${DEST_DIR}/${name}.tmp"
        write_state "${name}" "false" "null" "ssh tail failed"
    fi
done

echo "[fetch-cron-logs] 拉到 ${fetched}/${#LOG_NAMES[@]} 个日志 → ${DEST_DIR}"
if [ "${fetched}" -eq 0 ]; then
    exit 2
fi
exit 0
