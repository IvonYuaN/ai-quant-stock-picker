#!/usr/bin/env bash
# 构建**可溯源**的预构建前端制品（#710）。
#
# 为什么需要它
# ------------
# `deploy_immutable_release.sh --frontend-dist-source DIR --frontend-dist-sha256 H`
# 只校验「上传的 index.html 与操作者给的哈希一致」。它证明不了**这个哈希属于哪个
# commit** —— 操作者完全可以把 A 版本构建的 dist 配 B 版本的 `--ref` 发布出去，
# 全部校验通过，线上跑的却是另一套前端。
#
# 2026-12-08 实测到了这个盲区：要确认 `/tmp/aqsp-dist-deploy` 真的出自 `668532a2`，
# 只能人工去 bundle 里 grep 只有那个 commit 才有的文案。这不叫校验，叫猜测。
#
# 本脚本把「来源」变成制品的一部分：
#   1. 拒绝在**已跟踪文件有改动**的工作区构建 —— 脏树构建出的东西不对应任何 commit，
#      给它贴 ref 标签就是撒谎；
#   2. 把 `git rev-parse HEAD` 的**全 sha** 与 `index.html` 的 sha256 一起写进
#      `$OUT/.aqsp-dist-manifest`；
#   3. 校验 `index.html` 引用的本地资源都在（部分 rsync 会造成线上白屏）。
#
# `deploy_immutable_release.sh` 的 `verify_prebuilt_frontend_provenance` 会读这份
# manifest 并要求 `ref` 等于它自己解析出的 commit。两侧缺一不可。
#
# 用法
# ----
#   bash scripts/deploy/build_frontend_dist.sh --out /tmp/aqsp-dist-deploy
#   bash scripts/deploy/build_frontend_dist.sh --out /tmp/x --ref 668532a2   # 校验 HEAD
#   bash scripts/deploy/build_frontend_dist.sh --out /tmp/x --skip-typecheck
#
# 退出码：0 成功 / 1 前置条件不满足 / 2 参数错误 / 3 构建后自检失败
set -euo pipefail

PROG="$(basename "$0")"

die() {
    printf '%s: %s\n' "$PROG" "$*" >&2
    exit 1
}

argfail() {
    printf '%s: %s\n' "$PROG" "$*" >&2
    exit 2
}

usage() {
    cat <<'EOF'
构建可溯源的预构建前端制品，并在产物目录写入 .aqsp-dist-manifest。

用法:
  build_frontend_dist.sh --out DIR [--ref SHA] [--skip-typecheck]

  --out DIR         产物目录（相对路径按仓库根解析；会被清空重建）
  --ref SHA         可选。断言 HEAD 就是这个提交，不一致则拒绝构建
  --skip-typecheck  跳过 `tsc -b`（仅排查问题时用；正式制品不要加）
  --print-repo-root 打印推导出的仓库根后退出（自检用：确认从软链调用也能解析）

要求工作区**已跟踪文件无改动**（未跟踪文件不影响）。

环境变量:
  AQSP_REPO_ROOT    覆盖仓库根（默认由脚本位置推导）
EOF
}

OUT=""
REF=""
SKIP_TYPECHECK="false"
PRINT_ROOT="false"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --out) OUT="${2:?--out requires value}"; shift 2 ;;
        --ref) REF="${2:?--ref requires value}"; shift 2 ;;
        --skip-typecheck) SKIP_TYPECHECK="true"; shift ;;
        --print-repo-root) PRINT_ROOT="true"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; argfail "unknown argument: $1" ;;
    esac
done

# 解析自身真身再推导仓库根。
#
# 🔴 #339 的 bash 版：`BASH_SOURCE[0]` 是**调用路径**，不是真身。本脚本在
# `scripts/` 顶层有兼容软链，若从软链调用，`dirname` 得到 `scripts/`，
# `../..` 就落到仓库根**之外**。必须先把软链解开。
_SELF="${BASH_SOURCE[0]}"
while [ -L "$_SELF" ]; do
    _DIR="$(cd -P "$(dirname "$_SELF")" && pwd)"
    _SELF="$(readlink "$_SELF")"
    case "$_SELF" in
        /*) ;;
        *) _SELF="$_DIR/$_SELF" ;;
    esac
done
REPO_ROOT="${AQSP_REPO_ROOT:-$(cd -P "$(dirname "$_SELF")/../.." && pwd)}"

if [ "$PRINT_ROOT" = "true" ]; then
    printf '%s\n' "$REPO_ROOT"
    exit 0
fi

[ -n "$OUT" ] || { usage >&2; argfail "--out is required"; }

cd "$REPO_ROOT" || die "cannot enter repo root: $REPO_ROOT"

git rev-parse --git-dir >/dev/null 2>&1 || die "not a git repository: $REPO_ROOT"

# 1) 脏树拒绝构建。未跟踪文件（如 .verify-dist）不影响构建内容，只看已跟踪改动。
DIRTY="$(git status --porcelain --untracked-files=no)"
if [ -n "$DIRTY" ]; then
    printf '%s: 工作区有未提交的已跟踪改动，构建结果无法对应任何 commit：\n%s\n' \
        "$PROG" "$DIRTY" >&2
    exit 1
fi

HEAD_SHA="$(git rev-parse HEAD)"
case "$HEAD_SHA" in
    [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]*) ;;
    *) die "unexpected HEAD: $HEAD_SHA" ;;
esac

if [ -n "$REF" ]; then
    WANT_SHA="$(git rev-parse --verify "${REF}^{commit}" 2>/dev/null)" \
        || die "ref not found: $REF"
    [ "$WANT_SHA" = "$HEAD_SHA" ] || die "HEAD is $HEAD_SHA but --ref resolves to $WANT_SHA; check out the intended commit first"
fi

[ -d "$REPO_ROOT/frontend" ] || die "frontend directory missing: $REPO_ROOT/frontend"
[ -f "$REPO_ROOT/frontend/package-lock.json" ] || die "frontend package-lock.json missing"

# 2) 产物目录（绝对化，清空重建，避免上一版残留文件混进来）
mkdir -p "$OUT" || die "cannot create out dir: $OUT"
OUT_ABS="$(cd "$OUT" && pwd)"

printf '[%s] 构建源: ref=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$HEAD_SHA"
printf '[%s] 产物目录: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$OUT_ABS"

if [ "$SKIP_TYPECHECK" != "true" ]; then
    printf '[%s] 类型检查 tsc -b\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    (cd "$REPO_ROOT/frontend" && npx tsc -b) || die "tsc -b failed"
fi

printf '[%s] 构建 vite build\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
(cd "$REPO_ROOT/frontend" && npx vite build --outDir "$OUT_ABS" --emptyOutDir) \
    || die "vite build failed"

[ -f "$OUT_ABS/index.html" ] || die "build produced no index.html in $OUT_ABS"

# 3) 完整性自检：index.html 引用的本地资源必须都在。
#    部分 rsync / 中断的构建会留下一个引用齐全但文件缺失的目录 —— 线上就是白屏。
MISSING=""
while IFS= read -r ref; do
    case "$ref" in
        http://*|https://*|//*|\#*|data:*) continue ;;
    esac
    rel="${ref#/}"
    [ -n "$rel" ] || continue
    if [ ! -f "$OUT_ABS/$rel" ]; then
        MISSING="${MISSING}${rel}"$'\n'
    fi
done < <(grep -oE '(src|href)="[^"]+"' "$OUT_ABS/index.html" | sed -E 's/.*="//; s/"$//')

if [ -n "$MISSING" ]; then
    printf '%s: index.html 引用的资源缺失：\n%s' "$PROG" "$MISSING" >&2
    exit 3
fi

if command -v sha256sum >/dev/null 2>&1; then
    INDEX_SHA="$(sha256sum "$OUT_ABS/index.html" | awk '{print tolower($1)}')"
else
    INDEX_SHA="$(shasum -a 256 "$OUT_ABS/index.html" | awk '{print tolower($1)}')"
fi
case "$INDEX_SHA" in
    [0-9a-f][0-9a-f][0-9a-f][0-9a-f]*) ;;
    *) die "unexpected sha256 for index.html: $INDEX_SHA" ;;
esac

# 4) 写来源清单。key=value 而非 JSON：两侧（构建机 / 发布机）都零依赖解析。
#    🔴 这份文件会被 deploy 脚本读走并从 dist 中删除，**不会**被 nginx 当静态文件吐出。
cat > "$OUT_ABS/.aqsp-dist-manifest" <<EOF
schema=v1
ref=$HEAD_SHA
index_sha256=$INDEX_SHA
built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

printf '\n=== 可溯源制品已生成 ===\n'
printf 'ref          : %s\n' "$HEAD_SHA"
printf 'index_sha256 : %s\n' "$INDEX_SHA"
printf 'out          : %s\n' "$OUT_ABS"
printf '\n发布命令（--ref 传短 sha 即可，部署脚本会解析成全 sha 再比对）：\n'
printf '  bash scripts/deploy/deploy_immutable_release.sh --target prod --ref %s \\\n' \
    "${HEAD_SHA:0:8}"
printf '    --skip-frontend-build \\\n'
printf '    --frontend-dist-source %s \\\n' "$OUT_ABS"
printf '    --frontend-dist-sha256 %s\n' "$INDEX_SHA"
