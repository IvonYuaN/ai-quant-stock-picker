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
# 退出码（best-effort 语义，调用方只记日志）：
#   0 = 拉到（或部分拉到）
#   1 = 连不上 runner（保留本地旧副本）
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

mkdir -p "${DEST_DIR}"

if ! ssh "${SSH_OPTS[@]}" "${RUNNER_HOST}" true 2>/dev/null; then
    echo "[fetch-cron-logs] 连不上 runner ${RUNNER_HOST}:${RUNNER_PORT}，保留本地旧副本" >&2
    exit 1
fi

fetched=0
for name in "${LOG_NAMES[@]}"; do
    remote="${RUNNER_ROOT}/logs/${name}"
    # 逐个文件拉，单个失败不拖垮整体（某个任务还没产出日志是正常的）。
    if ssh "${SSH_OPTS[@]}" "${RUNNER_HOST}" \
        "test -f '${remote}' && tail -n ${TAIL_LINES} '${remote}'" \
        > "${DEST_DIR}/${name}.tmp" 2>/dev/null; then
        if [ -s "${DEST_DIR}/${name}.tmp" ]; then
            mv "${DEST_DIR}/${name}.tmp" "${DEST_DIR}/${name}"
            fetched=$((fetched + 1))
        else
            rm -f "${DEST_DIR}/${name}.tmp"
        fi
    else
        rm -f "${DEST_DIR}/${name}.tmp"
    fi
done

echo "[fetch-cron-logs] 拉到 ${fetched}/${#LOG_NAMES[@]} 个日志 → ${DEST_DIR}"
if [ "${fetched}" -eq 0 ]; then
    exit 2
fi
exit 0
