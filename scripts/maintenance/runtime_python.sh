#!/usr/bin/env bash
# Shared runtime selection for scheduled AQSP tasks.
# Precedence: explicit interpreter, explicit release venv, then the installed
# Vibe-Research venv, and finally the legacy .venv fallback.

aqsp_runtime_python() {
    local project_root="${1:?project root is required}"
    local configured="${AQSP_PYTHON:-}"
    local venv_dir="${AQSP_RUNTIME_VENV_DIR:-${AQSP_VIBE_VENV_DIR:-${AQSP_INTRADAY_VENV_DIR:-}}}"

    if [ -n "$configured" ]; then
        printf '%s\n' "$configured"
        return 0
    fi
    if [ -n "$venv_dir" ]; then
        printf '%s/bin/python3\n' "$venv_dir"
        return 0
    fi
    # 🔴 2026-12-08：不能只靠「按顺序猜路径」，必须**探测哪些真的存在**。
    # 事故：immutable release 里**不含 venv**（release 是不可变的，venv 在服务器上），
    # 所以 `${project_root}/.venv/bin/python3` 必然不存在。而
    # `dispatch_variant_refresh.sh` 是**直接**被 cron 调用的、不经过
    # `release_task_entrypoint.sh`（那里会 export `AQSP_RUNTIME_VENV_DIR`），
    # 于是它拿到的是上面那句无条件 `printf` 出来的死路径 ⇒
    # `aqsp_require_runtime_python` 失败 ⇒ 变体刷新连续 5 个交易日 exit=1 无人知。
    #
    # 服务器上的真实 venv 位置**因机器而异**：prod 是 `/opt/aqsp-vibe-venv`，
    # runner 是 `/opt/aqsp-runner/venv`。硬编码任何一个都会在另一台上失效。
    # 所以按「候选清单 + 存在性探测」走，全都不存在时再吐出最后一个候选 ——
    # 让 `aqsp_require_runtime_python` 报一条**指名道姓**的错误（含尝试过的路径），
    # 而不是让调用方拿着一个不存在的路径去 exec 然后得到「No such file」。
    #
    # 🔴 顺序很重要：**与 project_root 同源的相对候选排在全局绝对路径之前**。
    # `/opt/aqsp-vibe-venv` 是 prod 专用；若它在 runner 上也恰好存在（装错/残留），
    # 排在前面就会让 runner 用 prod 的解释器去跑 runner 的数据 —— 那种错配
    # 不会报错，只会静默产出不可解释的结果。相对路径天然跟 release 同源，先试它。
    #
    # 🔴🔴 `../venv` 必须基于**物理路径**拼，不能直接写
    # `${project_root}/../venv`：runner 上 `project_root` 是个 symlink
    # （`/opt/aqsp-runner/aqsp-scheduler-current` → `releases/<sha>`），而
    # **文件系统解析 `..` 是物理的、不是逻辑的** ——
    # `ls /opt/aqsp-runner/aqsp-scheduler-current/../venv` 落到
    # `/opt/aqsp-runner/releases/venv`（不存在），而不是 `/opt/aqsp-runner/venv`（存在）。
    # 2026-12-08 第一版修复就是这么写的，在 runner 上实测**仍然失败**：
    #   `解析结果: /opt/aqsp-runner/aqsp-scheduler-current/.venv/bin/python3`
    # 注意 `cd <symlink>/..` 走的是**逻辑**路径（会得到 `/opt/aqsp-runner`），
    # 与 `[ -x ]` 的行为不一致 —— 这个不一致正是坑的来源。
    #
    # 而且**层级也不同**：runner 的真实布局是
    #   `<root>/releases/<sha>`（release 物理路径）、`<root>/venv`（venv）
    # ⇒ 相对 release 是 **`../../venv`**，不是 `../venv`。
    # 两种布局都要覆盖，所以 `../venv` 与 `../../venv` 都进候选。
    local resolved_root
    resolved_root="$(cd "$project_root" 2>/dev/null && pwd -P)" || resolved_root="$project_root"
    local candidates=(
        "${project_root}/.venv-vibe-research/bin/python3"
        "${project_root}/venv/bin/python3"
        "${resolved_root}/../venv/bin/python3"
        "${resolved_root}/../../venv/bin/python3"
        "${project_root}/.venv/bin/python3"
        "/opt/aqsp-vibe-venv/bin/python3"
    )
    local candidate
    for candidate in "${candidates[@]}"; do
        if [ -x "$candidate" ]; then
            # 规范化再输出：`<release>/../venv/bin/python3` 这种带 `..` 的路径
            # 能执行，但印在日志/状态文件里极难读，也容易被当成「跑到 release 外面去了」
            # 的异常信号。`cd && pwd` 不依赖 realpath（老 coreutils 上不一定有）。
            local dir
            dir="$(cd "$(dirname "$candidate")" 2>/dev/null && pwd)" || dir=""
            if [ -n "$dir" ]; then
                printf '%s/%s\n' "$dir" "$(basename "$candidate")"
            else
                printf '%s\n' "$candidate"
            fi
            return 0
        fi
    done
    # 一个都没有：返回最后一个（`.venv`），保持「未配置时的历史默认」语义。
    printf '%s\n' "${project_root}/.venv/bin/python3"
}

aqsp_require_runtime_python() {
    local python_bin="$1"
    # 第二个参数可选：调用方通常写成 `aqsp_require_runtime_python "$PYTHON_BIN"`，
    # 但把 project_root 一起传进来才能在报错里印出**完整候选路径**。
    local project_root="${2:-}"
    if [ ! -x "$python_bin" ]; then
        echo "[ERROR] AQSP runtime Python 不存在或不可执行: ${python_bin}" >&2
        # 🔴 把**探测过的候选**一并打印：只有「不存在」三个字时，运维得自己去猜
        # 服务器上 venv 在哪（这次就是这么浪费了一整个排查循环）。
        #
        # ⚠️ 候选清单必须在这里**重新算一遍**，不能靠 `aqsp_runtime_python` 写个全局变量：
        # 调用方普遍写成 `PYTHON_BIN="$(aqsp_runtime_python ...)"`，那是个**子 shell**，
        # 里面设的变量传不回来（2026-12-08 实测：`AQSP_RUNTIME_PYTHON_TRIED` 恒为空）。
        if [ -n "$project_root" ]; then
            # 与 aqsp_runtime_python 保持一致：`../venv` 基于**物理路径**，
            # 否则打印出来的候选在 runner 上是错的（symlink 的 `..` 解析不到）。
            local resolved_root
            resolved_root="$(cd "$project_root" 2>/dev/null && pwd -P)" || resolved_root="$project_root"
            echo "[ERROR] 已尝试的候选: ${project_root}/.venv-vibe-research/bin/python3、${project_root}/venv/bin/python3、${resolved_root}/../venv/bin/python3、${resolved_root}/../../venv/bin/python3、${project_root}/.venv/bin/python3、/opt/aqsp-vibe-venv/bin/python3" >&2
        else
            echo "[ERROR] 已尝试的候选: <project>/.venv-vibe-research、<project>/venv、<release>/../venv、<release>/../../venv、<project>/.venv、/opt/aqsp-vibe-venv" >&2
        fi
        echo "[ERROR] 请设置 AQSP_PYTHON 或 AQSP_RUNTIME_VENV_DIR，并确保它与当前 release 一致" >&2
        return 1
    fi
}
