"""Tests for scripts/deploy_immutable_release.sh.

These are shell-level integration tests (no live prod/runner required):
  * bash -n syntax
  * --help exits 0
  * --dry-run exits 0 and mutates nothing under the configured releases root
  * library mode (AQSP_DEPLOY_LIB=1) unit-tests the two pure helpers that the
    PR #46 upstream script lacked:
      - assert_idle_window(): optional allowed-window rejection
      - assert_idle_before_switch(): re-checks busyness right before the
        atomic symlink switch (issue #152: a BaoTa task that starts during
        the minutes-long frontend build would run across two releases)
      - inherit_runtime_data(): release-local data/ + reports/ inheritance
"""

from __future__ import annotations

import os
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "deploy_immutable_release.sh"
PYTHON_BIN = shutil.which("python3") or "/usr/bin/python3"
NPM_BIN = shutil.which("npm") or "/usr/bin/npm"

requires_script = pytest.mark.skipif(
    not SCRIPT.exists(), reason="deploy script missing"
)


def _pgrep_shim(tmp: Path, *, match_walkforward: bool, match_bt_task: bool) -> Path:
    """Build a fake ``pgrep`` on PATH so the idle guards are hermetic.

    ``assert_idle_window`` / ``assert_idle_before_switch`` decide "busy" purely by
    ``pgrep -f`` against the **live process table** (``[a]qsp walkforward`` /
    ``[b]t_task[.]sh``). In CI that couples these tests to whatever else happens
    to run in the same runner *and* to shard ordering: any co-located test or
    stray process whose cmdline matches flips the guard and fails the
    "nothing running" cases (observed flake: test_idle_window_allows_inside_window).

    This shim replaces ``pgrep`` on PATH with a deterministic stub, so the guards
    test their *logic* (window bounds, busy detection, --force) instead of the
    ambient process table. It matches the real patterns: exit 0 (found) only when
    the corresponding pattern is enabled.
    """
    bindir = tmp / "pgrep_shim_bin"
    bindir.mkdir(parents=True, exist_ok=True)
    shim = bindir / "pgrep"
    # The script calls `pgrep -f "[a]qsp walkforward"` / `pgrep -f "[b]t_task[.]sh"`.
    # Match those exact bracketed regex args (as substrings of "$*"), then decide.
    shim.write_text(
        "#!/usr/bin/env bash\n"
        "# deterministic pgrep stub for idle-guard tests\n"
        'args="$*"\n'
        f"match_walkforward={'true' if match_walkforward else 'false'}\n"
        f"match_bt_task={'true' if match_bt_task else 'false'}\n"
        'case "$args" in\n'
        '  *"[a]qsp walkforward"*) [ "$match_walkforward" = true ] && exit 0 || exit 1 ;;\n'
        '  *"[b]t_task[.]sh"*)   [ "$match_bt_task" = true ] && exit 0 || exit 1 ;;\n'
        'esac\n'
        "exit 1\n"
    )
    shim.chmod(0o755)
    return bindir


def _run_with_pgrep_shim(bash: str, tmp: Path, *, match_walkforward: bool, match_bt_task: bool):
    """Run a bash snippet with the pgrep shim first on PATH."""
    bindir = _pgrep_shim(tmp, match_walkforward=match_walkforward, match_bt_task=match_bt_task)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    return subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env)


def _run(args, env_extra=None, cwd=None):
    env = dict(os.environ)
    env.update(env_extra or {})
    env.setdefault("AQSP_RUNTIME_PYTHON", PYTHON_BIN)
    env.setdefault("AQSP_NPM_BIN", NPM_BIN)
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )


@requires_script
def test_syntax():
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@requires_script
def test_help_exits_zero():
    r = _run(["--help"])
    assert r.returncode == 0
    assert "usage:" in r.stdout.lower()


@requires_script
def test_dry_run_mutates_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        releases = Path(tmp) / "releases"
        r = _run(
            ["--dry-run", "--ref", "deadbeef", "--target", "prod"],
            env_extra={
                "AQSP_REPO_ROOT": str(REPO_ROOT),
                "AQSP_RELEASES_ROOT": str(releases),
            },
        )
        assert r.returncode == 0, r.stderr
        assert "[dry-run]" in r.stdout
        # dry-run must not create the releases root nor the lock dir
        assert not releases.exists(), "dry-run created releases root (mutation!)"
        assert "git-archive" in r.stdout


@requires_script
def test_idle_window_rejects_outside_window():
    # an impossible window (1 minute at midnight) must reject current time
    bash = (
        """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
AQSP_DEPLOY_ALLOWED_WINDOW="00:00-00:01"
if assert_idle_window; then
  echo ALLOWED
else
  echo REJECTED
fi
"""
        % SCRIPT
    )
    r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
    assert r.returncode != 0 or "REJECTED" in r.stdout, r.stdout + r.stderr


@requires_script
def test_idle_window_allows_inside_window():
    bash = (
        """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
AQSP_DEPLOY_ALLOWED_WINDOW="00:00-23:59"
if assert_idle_window; then
  echo ALLOWED
else
  echo REJECTED
fi
"""
        % SCRIPT
    )
    # hermetic: pretend no gate/walkforward & no bt_task is running, so this case
    # exercises the *window* logic only (independent of the live process table).
    with tempfile.TemporaryDirectory() as tmp:
        r = _run_with_pgrep_shim(
            bash, Path(tmp), match_walkforward=False, match_bt_task=False
        )
    assert r.returncode == 0, r.stderr
    assert "ALLOWED" in r.stdout


@requires_script
def test_pre_switch_guard_passes_when_nothing_running():
    bash = (
        """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
AQSP_DEPLOY_SWITCH_GRACE_SECONDS=5
assert_idle_before_switch
echo PRE_SWITCH_OK
"""
        % SCRIPT
    )
    # hermetic: pretend nothing is running so this asserts the guard *passes*
    # when idle, regardless of any real walkforward/bt_task process present.
    with tempfile.TemporaryDirectory() as tmp:
        r = _run_with_pgrep_shim(
            bash, Path(tmp), match_walkforward=False, match_bt_task=False
        )
    assert r.returncode == 0, r.stderr
    assert "PRE_SWITCH_OK" in r.stdout


@requires_script
def test_pre_switch_guard_rejects_while_baota_task_runs():
    """A busy BaoTa task must block the cut-over, not just the start-up check."""
    # hermetic: the pgrep shim reports a running bt_task.sh, so this exercises the
    # guard's busy-detection without depending on a real (racy) sleep process.
    bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
AQSP_DEPLOY_SWITCH_GRACE_SECONDS=1
if assert_idle_before_switch; then
  echo ALLOWED
else
  echo REJECTED
fi
""" % (SCRIPT,)
    with tempfile.TemporaryDirectory() as tmp:
        r = _run_with_pgrep_shim(bash, Path(tmp), match_walkforward=False, match_bt_task=True)
    assert r.returncode != 0 or "REJECTED" in r.stdout, r.stdout + r.stderr


@requires_script
def test_pre_switch_guard_force_overrides():
    # hermetic: guard would report busy (bt_task), but FORCE=true must override.
    bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
FORCE=true
AQSP_DEPLOY_SWITCH_GRACE_SECONDS=1
assert_idle_before_switch
echo FORCE_PASSED
""" % (SCRIPT,)
    with tempfile.TemporaryDirectory() as tmp:
        r = _run_with_pgrep_shim(bash, Path(tmp), match_walkforward=False, match_bt_task=True)
    assert r.returncode == 0, r.stderr
    assert "FORCE_PASSED" in r.stdout


@requires_script
def test_inherit_data_copies_current_release():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        cur = base / "current"
        new = base / "new"
        (cur / "data").mkdir(parents=True)
        (cur / "reports").mkdir(parents=True)
        (cur / "data" / "f.txt").write_text("hello")
        (cur / "reports" / "r.txt").write_text("report")
        new.mkdir()
        link = base / "cur"
        link.symlink_to(cur)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
CURRENT_LINK="%s"
inherit_runtime_data "%s"
test -f "%s/data/f.txt" && test -f "%s/reports/r.txt" && echo INHERIT_OK || echo INHERIT_FAIL
""" % (SCRIPT, link, new, new, new)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert "INHERIT_OK" in r.stdout


@requires_script
def test_inherit_data_skipped_when_disabled():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        cur = base / "current"
        new = base / "new"
        (cur / "data").mkdir(parents=True)
        (cur / "data" / "f.txt").write_text("hello")
        new.mkdir()
        link = base / "cur"
        link.symlink_to(cur)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
CURRENT_LINK="%s"
INHERIT_DATA=false
inherit_runtime_data "%s"
test -f "%s/data/f.txt" && echo INHERIT_LEAK || echo INHERIT_SKIPPED
""" % (SCRIPT, link, new, new)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert "INHERIT_SKIPPED" in r.stdout


@requires_script
def test_skip_frontend_build_inherits_current_artifacts():
    """生产快速路径应从当前 release 复制制品，不在新 release 运行 npm。"""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        cur = base / "current"
        new = base / "new"
        (cur / "frontend" / "node_modules").mkdir(parents=True)
        (cur / "frontend" / "dist").mkdir(parents=True)
        (cur / "frontend" / "node_modules" / "marker.txt").write_text("deps")
        (cur / "frontend" / "dist" / "marker.txt").write_text("dist")
        (new / "frontend").mkdir(parents=True)
        link = base / "current-link"
        link.symlink_to(cur)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
CURRENT_LINK="%s"
SKIP_FRONTEND_BUILD=true
inherit_frontend_artifacts "%s"
test -f "%s/frontend/node_modules/marker.txt"
test -f "%s/frontend/dist/marker.txt"
echo FRONTEND_INHERIT_OK
""" % (SCRIPT, link, new, new, new)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "FRONTEND_INHERIT_OK" in r.stdout


def _write_dist_manifest(source: Path, *, ref: str, index_sha: str) -> None:
    """写构建助手产出的来源清单（格式见 scripts/deploy/build_frontend_dist.sh）。"""
    (source / ".aqsp-dist-manifest").write_text(
        "schema=v1\n"
        f"ref={ref}\n"
        f"index_sha256={index_sha}\n"
        "built_at=2026-12-08T03:10:00Z\n",
        encoding="utf-8",
    )


@requires_script
def test_prebuilt_frontend_dist_is_verified_and_installed_without_build():
    """预构建 dist 可在目标机校验哈希与来源后覆盖继承制品，不触发 npm/vite。"""
    commit = "a" * 40
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        cur = base / "current"
        new = base / "new"
        source = base / "uploaded-dist"
        (cur / "frontend" / "node_modules").mkdir(parents=True)
        (cur / "frontend" / "dist").mkdir(parents=True)
        (cur / "frontend" / "node_modules" / "marker.txt").write_text("deps")
        (cur / "frontend" / "dist" / "index.html").write_text("old")
        (source / "assets").mkdir(parents=True)
        (source / "index.html").write_text("verified-new")
        (source / "assets" / "app.js").write_text("bundle")
        digest = hashlib.sha256((source / "index.html").read_bytes()).hexdigest()
        _write_dist_manifest(source, ref=commit, index_sha=digest)
        (new / "frontend").mkdir(parents=True)
        link = base / "current-link"
        link.symlink_to(cur)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
CURRENT_LINK="%s"
COMMIT="%s"
SKIP_FRONTEND_BUILD=true
FRONTEND_DIST_SOURCE="%s"
FRONTEND_DIST_SHA256="%s"
inherit_frontend_artifacts "%s"
install_prebuilt_frontend_dist "%s"
test "$(cat "%s/frontend/dist/index.html")" = verified-new
test -f "%s/frontend/dist/assets/app.js"
test -f "%s/frontend/node_modules/marker.txt"
test ! -e "%s/frontend/dist/.aqsp-dist-manifest"
echo PREBUILT_FRONTEND_OK
""" % (SCRIPT, link, commit, source, digest, new, new, new, new, new, new)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "PREBUILT_FRONTEND_OK" in r.stdout
        assert "provenance ok" in r.stdout


@requires_script
def test_prebuilt_frontend_dist_requires_provenance_manifest():
    """只有 sha256 没有来源清单 ⇒ 拒绝（哈希证明不了是哪个 commit 编的）。"""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        source = base / "dist"
        root = base / "release"
        source.mkdir()
        (source / "index.html").write_text("verified")
        digest = hashlib.sha256((source / "index.html").read_bytes()).hexdigest()
        (root / "frontend" / "node_modules").mkdir(parents=True)
        bash = """
set +e
export AQSP_DEPLOY_LIB=1
source "%s"
COMMIT="%s"
SKIP_FRONTEND_BUILD=true
FRONTEND_DIST_SOURCE="%s"
FRONTEND_DIST_SHA256="%s"
install_prebuilt_frontend_dist "%s"
""" % (SCRIPT, "a" * 40, source, digest, root)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode != 0
        assert "provenance manifest missing" in r.stderr


@requires_script
def test_prebuilt_frontend_dist_rejects_ref_mismatch():
    """制品来自别的 commit ⇒ 拒绝（这正是 #710 的原始事故形态）。"""
    built_from = "a" * 40
    deploying = "b" * 40
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        source = base / "dist"
        root = base / "release"
        source.mkdir()
        (source / "index.html").write_text("verified")
        digest = hashlib.sha256((source / "index.html").read_bytes()).hexdigest()
        _write_dist_manifest(source, ref=built_from, index_sha=digest)
        (root / "frontend" / "node_modules").mkdir(parents=True)
        bash = """
set +e
export AQSP_DEPLOY_LIB=1
source "%s"
COMMIT="%s"
SKIP_FRONTEND_BUILD=true
FRONTEND_DIST_SOURCE="%s"
FRONTEND_DIST_SHA256="%s"
install_prebuilt_frontend_dist "%s"
""" % (SCRIPT, deploying, source, digest, root)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode != 0
        assert built_from in r.stderr
        assert deploying in r.stderr


@requires_script
def test_prebuilt_frontend_dist_rejects_manifest_hash_disagreement():
    """清单里的 sha256 与 index.html 不一致 ⇒ 拒绝（清单被手改过）。"""
    commit = "a" * 40
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        source = base / "dist"
        root = base / "release"
        source.mkdir()
        (source / "index.html").write_text("verified")
        digest = hashlib.sha256((source / "index.html").read_bytes()).hexdigest()
        _write_dist_manifest(source, ref=commit, index_sha="c" * 64)
        (root / "frontend" / "node_modules").mkdir(parents=True)
        bash = """
set +e
export AQSP_DEPLOY_LIB=1
source "%s"
COMMIT="%s"
SKIP_FRONTEND_BUILD=true
FRONTEND_DIST_SOURCE="%s"
FRONTEND_DIST_SHA256="%s"
install_prebuilt_frontend_dist "%s"
""" % (SCRIPT, commit, source, digest, root)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode != 0
        assert "disagrees with index.html" in r.stderr


@requires_script
def test_prebuilt_frontend_dist_rejects_hash_mismatch():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        source = base / "dist"
        root = base / "release"
        (source).mkdir()
        (source / "index.html").write_text("verified")
        (root / "frontend" / "node_modules").mkdir(parents=True)
        bash = """
set +e
export AQSP_DEPLOY_LIB=1
source "%s"
COMMIT="%s"
SKIP_FRONTEND_BUILD=true
FRONTEND_DIST_SOURCE="%s"
FRONTEND_DIST_SHA256="%064d"
install_prebuilt_frontend_dist "%s"
""" % (SCRIPT, "a" * 40, source, 0, root)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode != 0
        assert "SHA256 mismatch" in r.stderr


# ---- 2026-10-20 发版事故硬化：node 堆上限 + stage 确定化/复用 ----


@requires_script
def test_frontend_build_gets_node_heap_cap():
    """vite build 必须带 node 堆上限（1.6G prod 机上不设限 = OOM，事故根因）。

    用假 npm 探针抓取 NODE_OPTIONS：默认 --max-old-space-size=512；
    AQSP_DEPLOY_NODE_OPTIONS=none ⇒ 不注入。
    """
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        fake_npm = base / "npm"
        fake_npm.write_text(
            "#!/usr/bin/env bash\n"
            'echo "NODE_OPTIONS=${NODE_OPTIONS-<unset>}"\n'
            "exit 0\n"
        )
        fake_npm.chmod(0o755)
        # 假 python 桩：check_frontend_audit.py 必须“通过”
        fake_py = base / "py"
        fake_py.write_text("#!/usr/bin/env bash\nexit 0\n")
        fake_py.chmod(0o755)
        rel = base / "release"
        (rel / "frontend").mkdir(parents=True)
        (rel / "frontend" / "package-lock.json").write_text("{}")
        (rel / "scripts").mkdir(parents=True)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
FRONTEND_NODE_OPTIONS="${AQSP_DEPLOY_NODE_OPTIONS:---max-old-space-size=512}"
MIN_FRONTEND_BUILD_MEMORY_MIB="${AQSP_DEPLOY_MIN_FRONTEND_BUILD_MEMORY_MIB:-1024}"
frontend_available_memory_mib() { printf '2048\n'; }
NPM_BIN="%s"
PYTHON_BIN="%s"
build_frontend "%s"
""" % (SCRIPT, fake_npm, fake_py, rel)
        env = dict(os.environ)
        env.pop("AQSP_DEPLOY_NODE_OPTIONS", None)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "--max-old-space-size=512" in r.stdout, r.stdout

        # "none" ⇒ 不注入堆上限（但**保留**调用方环境里已有的 NODE_OPTIONS）
        env2 = dict(os.environ)
        env2["AQSP_DEPLOY_NODE_OPTIONS"] = "none"
        r2 = subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env2)
        assert r2.returncode == 0, r2.stdout + r2.stderr
        assert "--max-old-space-size" not in r2.stdout, r2.stdout
        assert "node default heap" in r2.stdout, r2.stdout


@requires_script
def test_frontend_build_fails_before_npm_when_available_memory_is_low():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        marker = base / "npm-was-run"
        fake_npm = base / "npm"
        fake_npm.write_text(f"#!/usr/bin/env bash\ntouch '{marker}'\n")
        fake_npm.chmod(0o755)
        rel = base / "release"
        (rel / "frontend").mkdir(parents=True)
        (rel / "frontend" / "package-lock.json").write_text("{}")
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
MIN_FRONTEND_BUILD_MEMORY_MIB=1024
frontend_available_memory_mib() { printf '711\n'; }
NPM_BIN="%s"
build_frontend "%s"
""" % (SCRIPT, fake_npm, rel)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode != 0, r.stdout
        assert "MemAvailable 711 MiB is below 1024 MiB" in r.stderr
        assert not marker.exists(), "npm started despite failed memory preflight"


@requires_script
def test_prod_frontend_build_is_blocked_without_explicit_override():
    """小内存生产机必须复用预构建制品，不能误跑 npm 导致整机失联。"""
    with tempfile.TemporaryDirectory() as tmp:
        error_file = Path(tmp) / "build-policy.err"
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
TARGET=prod
SKIP_FRONTEND_BUILD=false
ALLOW_PROD_FRONTEND_BUILD=false
if assert_frontend_build_policy 2>"%s"; then
    echo POLICY_LEAK
    exit 1
fi
grep -Fq "production frontend build is disabled" "%s"
SKIP_FRONTEND_BUILD=true
assert_frontend_build_policy
ALLOW_PROD_FRONTEND_BUILD=true
SKIP_FRONTEND_BUILD=false
assert_frontend_build_policy
echo POLICY_GUARD_OK
""" % (SCRIPT, error_file, error_file)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "POLICY_GUARD_OK" in r.stdout


@requires_script
def test_stage_dir_is_deterministic_per_commit():
    """stage 路径按 commit 确定化 ⇒ 失败产物可被下次部署复用。"""
    bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
RELEASES_ROOT="/opt/aqsp-releases"
a="$(stage_dir_for "abc123")"
b="$(stage_dir_for "abc123")"
c="$(stage_dir_for "def456")"
test "$a" = "$b" && test "$a" != "$c" && echo STAGE_DET_OK || echo STAGE_DET_FAIL
""" % (SCRIPT,)
    r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "STAGE_DET_OK" in r.stdout


@requires_script
def test_stage_reuse_requires_complete_frontend_artifacts():
    """只有 node_modules + dist 齐全的 stage 才算可复用；残缺 stage 必须重建。"""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        empty = base / "empty"
        empty.mkdir()
        partial = base / "partial"
        (partial / "frontend" / "node_modules").mkdir(parents=True)
        complete = base / "complete"
        (complete / "frontend" / "node_modules").mkdir(parents=True)
        (complete / "frontend" / "dist").mkdir(parents=True)
        bash = """
set -e
export AQSP_DEPLOY_LIB=1
source "%s"
if stage_is_reusable "%s"; then echo EMPTY_REUSABLE; else echo EMPTY_NOT_REUSABLE; fi
if stage_is_reusable "%s"; then echo PARTIAL_REUSABLE; else echo PARTIAL_NOT_REUSABLE; fi
if stage_is_reusable "%s"; then echo COMPLETE_REUSABLE; else echo COMPLETE_NOT_REUSABLE; fi
""" % (SCRIPT, empty, partial, complete)
        r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "EMPTY_NOT_REUSABLE" in r.stdout, r.stdout
        assert "PARTIAL_NOT_REUSABLE" in r.stdout, r.stdout
        assert "COMPLETE_REUSABLE" in r.stdout, r.stdout


@requires_script
def test_cleanup_keeps_stage_on_failure_and_removes_on_success(tmp_path):
    """失败必须**保留** stage 产物（重跑可复用）；成功路径必须清掉。

    行为级单测（不搭 git/npm 假桩）：源码脚本后直接调 cleanup()，
    显式传 rc ⇒ 不依赖 $? 的时序，CI/本地结果一致。
    """
    stage = tmp_path / ".stage-abc"
    stage.mkdir()
    bash = """
export AQSP_DEPLOY_LIB=1
source "%s"
set +e
STAGE_DIR="%s"
cleanup 1
[ -d "$STAGE_DIR" ] && echo KEPT || echo DELETED
""" % (SCRIPT, stage)
    r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True)
    assert "KEPT" in r.stdout, r.stdout + r.stderr
    assert "kept for reuse" in r.stdout, r.stdout + r.stderr

    stage2 = tmp_path / ".stage-def"
    stage2.mkdir()
    bash2 = """
export AQSP_DEPLOY_LIB=1
source "%s"
set +e
STAGE_DIR="%s"
cleanup 0
[ -d "$STAGE_DIR" ] && echo KEPT || echo DELETED
""" % (SCRIPT, stage2)
    r2 = subprocess.run(["bash", "-c", bash2], capture_output=True, text=True)
    assert "DELETED" in r2.stdout, r2.stdout + r2.stderr


def _failing_curl_shim(tmp: Path) -> Path:
    """curl 恒失败（模拟公网子检查失败），其余命令不受影响。"""
    bindir = tmp / "bin-failcurl"
    bindir.mkdir(exist_ok=True)
    curl = bindir / "curl"
    curl.write_text("#!/bin/sh\nexit 22\n")
    curl.chmod(0o755)
    return bindir


def _success_python_shim(tmp: Path) -> Path:
    """python 恒成功（snapshot/headless 检查假装通过），隔离出「只有 curl 失败」的场景。"""
    bindir = tmp / "bin-okpython"
    bindir.mkdir(exist_ok=True)
    py = bindir / "py"
    py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(0o755)
    return bindir


@requires_script
def test_public_route_curl_failure_propagates(tmp_path):
    """#499: curl 子检查失败必须让 check_public_routes 返回非 0，不能被后续成功命令吞掉。

    旧实现在 `if ! check_public_routes` 上下文里 errexit 被关闭，curl 失败后继续往下，
    最后一条 headless 成功 ⇒ 函数整体返回 0 ⇒ 部署打印 "verified"。这里把
    curl 设成失败、python 设成成功，精确复现这个「最后一条成功掩盖前面失败」的形状。
    """
    curl_bin = _failing_curl_shim(tmp_path)
    py_bin = _success_python_shim(tmp_path)
    env = dict(os.environ)
    env["PATH"] = f"{curl_bin}{os.pathsep}{py_bin}{os.pathsep}{env.get('PATH', '')}"
    bash = """
export AQSP_DEPLOY_LIB=1
export AQSP_RUNTIME_PYTHON="%s/py"
source "%s"
export CHECK_URL="https://example.invalid"
export TARGET="prod"
export SKIP_PUBLIC_CHECK="false"
export EXPECTED_VARIANT_END="2026-11-24"
RELEASE_DIR="%s"
# 关键：用 `if ! fn` 调用，和部署主流程一致——这会让 bash 关闭函数内的 errexit。
if ! check_public_routes; then
    echo PROPAGATED_FAILURE
else
    echo SWALLOWED_RETURNED_ZERO
fi
""" % (py_bin, SCRIPT, tmp_path)
    r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PROPAGATED_FAILURE" in r.stdout, (
        "curl 失败被后续成功命令吞掉：check_public_routes 返回 0 会误导部署打印 verified\n"
        + r.stdout + r.stderr
    )
    assert "public route check failed" in (r.stdout + r.stderr), r.stdout + r.stderr


def _success_curl_shim(tmp: Path) -> Path:
    """curl 恒成功，隔离出「只有 python 阶段失败」的场景。"""
    bindir = tmp / "bin-okcurl"
    bindir.mkdir(exist_ok=True)
    curl = bindir / "curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    curl.chmod(0o755)
    return bindir


def _python_shim_failing_on(tmp: Path, marker: str) -> Path:
    """python shim：命令行含 marker 时返回非 0，否则成功。

    用于精确触发某个子检查阶段失败：
    - marker="api/aqsp/snapshot"  → snapshot 契约检查
    - marker="headless_dashboard_check.py" → 无头页面检查
    """
    # bindir 名不能含 marker：shim 路径会作为 $0 出现在命令行，
    # 若路径含 marker，$0 就会被 for 循环匹配到，导致 snapshot 阶段误失败。
    bindir = tmp / f"bin-pyfail-{len(tmp.name)}-{len(marker)}"
    bindir.mkdir(exist_ok=True)
    py = bindir / "py"
    # 用 grep 判断参数；heredoc 走 stdin，命令行参数含 URL/脚本名，足够区分。
    py.write_text(
        "#!/bin/sh\n"
        f'for arg in "$@"; do\n'
        f'  case "$arg" in *{marker}*) echo SHIM_FAIL:$arg >&2; exit 9 ;; esac\n'
        "done\n"
        "exit 0\n"
    )
    py.chmod(0o755)
    return bindir


def _python_shim_failing_on_call(tmp: Path, call_index: int) -> Path:
    """python shim：第 N 次调用返回非 0（用于 expected_end 解析阶段，参数无特征）。"""
    bindir = tmp / f"bin-pyfailcall-{call_index}"
    bindir.mkdir(exist_ok=True)
    py = bindir / "py"
    counter = bindir / ".count"
    py.write_text(
        "#!/bin/sh\n"
        f'c=0; [ -f "{counter}" ] && c=$(cat "{counter}")\n'
        f'c=$((c+1)); echo "$c" > "{counter}"\n'
        f'[ "$c" -eq {call_index} ] && exit 9\n'
        "exit 0\n"
    )
    py.chmod(0o755)
    return bindir


def _run_public_check(env: dict, py_bin: Path, tmp_path: Path):
    """按部署主流程的 `if ! fn` 方式调用，返回 CompletedProcess。"""
    bash = """
export AQSP_DEPLOY_LIB=1
export AQSP_RUNTIME_PYTHON="%s/py"
source "%s"
export CHECK_URL="https://example.invalid"
export TARGET="prod"
export SKIP_PUBLIC_CHECK="false"
export EXPECTED_VARIANT_END="2026-11-24"
RELEASE_DIR="%s"
if ! check_public_routes; then
    echo PROPAGATED_FAILURE
else
    echo SWALLOWED_RETURNED_ZERO
fi
""" % (py_bin, SCRIPT, tmp_path)
    return subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env)


@requires_script
@pytest.mark.parametrize(
    "marker, expect_log, case",
    [
        ("api/aqsp/snapshot", "snapshot contract check failed", "snapshot"),
        ("headless_dashboard_check.py", "public headless check failed", "headless"),
    ],
)
def test_public_route_python_subchecks_propagate(tmp_path, marker, expect_log, case):
    """#499: snapshot 契约 / headless 子检查失败也必须传播，不能被后续成功命令吞掉。"""
    curl_bin = _success_curl_shim(tmp_path)
    py_bin = _python_shim_failing_on(tmp_path, marker)
    env = dict(os.environ)
    env["PATH"] = f"{curl_bin}{os.pathsep}{py_bin}{os.pathsep}{env.get('PATH', '')}"
    r = _run_public_check(env, py_bin, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "PROPAGATED_FAILURE" in r.stdout, f"{case}: 失败被吞掉\n{out}"
    assert expect_log in out, f"{case}: 缺少失败日志\n{out}"


@requires_script
def test_public_route_expected_end_failure_propagates(tmp_path):
    """#499: expected_variant_end 解析失败必须传播（第 1 次 python 调用失败）。"""
    # 让 EXPECTED_VARIANT_END 为空，才会走解析分支；第 1 次 python 调用即解析。
    curl_bin = _success_curl_shim(tmp_path)
    py_bin = _python_shim_failing_on_call(tmp_path, 1)
    env = dict(os.environ)
    env["PATH"] = f"{curl_bin}{os.pathsep}{py_bin}{os.pathsep}{env.get('PATH', '')}"
    bash = """
export AQSP_DEPLOY_LIB=1
export AQSP_RUNTIME_PYTHON="%s/py"
source "%s"
export CHECK_URL="https://example.invalid"
export TARGET="prod"
export SKIP_PUBLIC_CHECK="false"
export EXPECTED_VARIANT_END=""
RELEASE_DIR="%s"
if ! check_public_routes; then echo PROPAGATED_FAILURE; else echo SWALLOWED_RETURNED_ZERO; fi
""" % (py_bin, SCRIPT, tmp_path)
    r = subprocess.run(["bash", "-c", bash], capture_output=True, text=True, env=env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert "PROPAGATED_FAILURE" in r.stdout, f"解析失败被吞掉\n{out}"
    assert "expected_variant_end resolution failed" in out, out
