"""Tests for scripts/deploy/build_frontend_dist.sh (#710).

只测**拒绝路径**：本机是编排机不是算力机，不在这里跑 npm/vite。
真正构建一次由发布流程在需要时做；这里守的是「什么情况下绝不能产出制品」：

  * 脏树（已跟踪文件有改动）⇒ 构建结果不对应任何 commit，贴 ref 标签就是撒谎
  * `--ref` 与 HEAD 不一致 ⇒ 明确拒绝，而不是默默按 HEAD 构建
  * 不在 git 仓库里 ⇒ 无从溯源
  * 缺 `frontend/package-lock.json` ⇒ 依赖不可复现
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "deploy" / "build_frontend_dist.sh"
DEPLOY_SCRIPT = REPO_ROOT / "scripts" / "deploy" / "deploy_immutable_release.sh"

requires_script = pytest.mark.skipif(
    not SCRIPT.exists(), reason="build helper missing"
)
requires_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git not available"
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "aqsp-test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "aqsp-test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _run(args, *, root: Path | None = None):
    env = {**os.environ, **_GIT_ENV}
    if root is not None:
        env["AQSP_REPO_ROOT"] = str(root)
    return subprocess.run(
        ["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **_GIT_ENV},
    )


def _init_repo(root: Path) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "tracked.txt").write_text("v1\n", encoding="utf-8")
    _git(root, "add", "tracked.txt")
    _git(root, "commit", "-q", "-m", "init")
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@requires_script
def test_manifest_fields_match_deploy_reader():
    """跨文件守卫：构建助手写的字段名，必须与 deploy 校验读的逐字一致。

    两侧各自单测都绿，也不能证明它们对接得上 —— 改一边字段名，另一侧会在
    **发布时**才 fail-closed 炸掉。仓库已有同类守卫（#684 的 `_path` 一致性、
    SKIP_CODES 跨语言标签），这里照做。
    """
    build_src = SCRIPT.read_text(encoding="utf-8")
    deploy_src = DEPLOY_SCRIPT.read_text(encoding="utf-8")

    # 写侧：`cat > "$OUT_ABS/.aqsp-dist-manifest" <<EOF ... EOF` 里的 `key=`
    heredoc = re.search(
        r'cat > "\$OUT_ABS/\.aqsp-dist-manifest" <<EOF\n(.*?)\nEOF',
        build_src,
        re.S,
    )
    assert heredoc, "构建助手的 manifest heredoc 找不到（格式被改过？）"
    written = set(re.findall(r"^([a-z_][a-z0-9_]*)=", heredoc.group(1), re.M))

    # 读侧：`sed -n 's/^key=//p'` 里的 `key`
    read = set(re.findall(r"sed -n 's/\^([a-z_][a-z0-9_]*)=//p'", deploy_src))

    # 必备的两个字段两侧都要有；写侧多出的（schema/built_at）读侧不必读。
    for key in ("ref", "index_sha256"):
        assert key in written, f"构建助手不再写 {key}"
        assert key in read, f"deploy 不再读 {key}"
    assert "ref" in written and "ref" in read


@requires_script
def test_repo_root_resolves_through_top_level_symlink():
    """从 `scripts/` 顶层软链调用时，仓库根仍须解析到仓库根（#339 的 bash 版）。

    `BASH_SOURCE[0]` 是**调用路径**不是真身：软链调用时 `dirname` 得到 `scripts/`，
    直接 `../..` 会落到仓库根之外。脚本必须先解开软链再推导。
    """
    link = REPO_ROOT / "scripts" / "build_frontend_dist.sh"
    assert link.is_symlink(), "顶层兼容软链缺失（约定见 scripts/deploy_immutable_release.sh）"
    assert link.resolve() == SCRIPT.resolve()
    r = subprocess.run(
        ["bash", str(link), "--print-repo-root"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == str(REPO_ROOT.resolve()), r.stdout


@requires_script
def test_requires_out():
    r = _run([])
    assert r.returncode == 2
    assert "--out is required" in r.stderr


@requires_script
def test_unknown_argument_is_usage_error():
    r = _run(["--out", "/tmp/x", "--nope"])
    assert r.returncode == 2
    assert "unknown argument" in r.stderr


@requires_script
@requires_git
def test_refuses_outside_git_repository():
    with tempfile.TemporaryDirectory() as tmp:
        r = _run(["--out", str(Path(tmp) / "dist")], root=Path(tmp))
        assert r.returncode == 1
        assert "not a git repository" in r.stderr


@requires_script
@requires_git
def test_refuses_dirty_tracked_tree():
    """已跟踪文件有改动 ⇒ 拒绝。否则制品无法对应任何 commit。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        _init_repo(root)
        (root / "tracked.txt").write_text("v2-uncommitted\n", encoding="utf-8")
        r = _run(["--out", str(Path(tmp) / "dist")], root=root)
        assert r.returncode == 1
        assert "未提交的已跟踪改动" in r.stderr
        assert "tracked.txt" in r.stderr
        # 拒绝发生在构建之前：产物目录不该被建出来
        assert not (Path(tmp) / "dist").exists()


@requires_script
@requires_git
def test_untracked_files_do_not_block_build():
    """未跟踪文件不影响构建内容，不该被当成脏树。

    用一个缺 frontend/ 的仓库验证：通过了脏树检查，才会停在下一道守卫上。
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        _init_repo(root)
        (root / "scratch.log").write_text("noise\n", encoding="utf-8")
        r = _run(["--out", str(Path(tmp) / "dist")], root=root)
        assert r.returncode == 1
        assert "frontend directory missing" in r.stderr
        assert "未提交的已跟踪改动" not in r.stderr


@requires_script
@requires_git
def test_rejects_ref_that_is_not_head():
    """`--ref` 能解析但指向别的提交 ⇒ 拒绝，而不是默默按 HEAD 构建。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        older = _init_repo(root)
        (root / "tracked.txt").write_text("v2\n", encoding="utf-8")
        _git(root, "add", "tracked.txt")
        _git(root, "commit", "-q", "-m", "second")
        r = _run(["--out", str(Path(tmp) / "dist"), "--ref", older], root=root)
        assert r.returncode == 1
        assert "check out the intended commit first" in r.stderr
        assert older in r.stderr


@requires_script
@requires_git
def test_rejects_unresolvable_ref():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        _init_repo(root)
        r = _run(["--out", str(Path(tmp) / "dist"), "--ref", "0" * 40], root=root)
        assert r.returncode == 1
        assert "ref not found" in r.stderr


@requires_script
@requires_git
def test_refuses_without_package_lock():
    """缺 package-lock.json ⇒ 依赖不可复现，拒绝。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "repo"
        _init_repo(root)
        (root / "frontend").mkdir()
        (root / "frontend" / "package.json").write_text("{}", encoding="utf-8")
        r = _run(["--out", str(Path(tmp) / "dist")], root=root)
        assert r.returncode == 1
        assert "package-lock.json missing" in r.stderr
