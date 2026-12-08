"""`scripts/runtime_python.sh` 的解释器选择与报错守卫。

## 为什么有这个文件

2026-12-08 发现变体刷新（`dispatch_variant_refresh.sh`）**连续 5 个交易日
（12-01 ~ 12-07）exit=1**，而运维从 cron 日志里只看到「退出码 1」，完全不知道原因。

根因是 `runtime_python.sh` 的一段「按顺序猜路径」：

```sh
if [ -x "${project_root}/.venv-vibe-research/bin/python3" ]; then ...
printf '%s\n' "${project_root}/.venv/bin/python3"     # ← 无条件吐死路径
```

immutable release 里**不含 venv**（release 不可变，venv 在服务器上），所以
`${project_root}/.venv/bin/python3` 必然不存在。而 `dispatch_variant_refresh.sh`
是被 cron **直接**调用的、不经过 `release_task_entrypoint.sh`（那里会
`export AQSP_RUNTIME_VENV_DIR=/opt/aqsp-vibe-venv`），于是它拿到死路径 ⇒
`aqsp_require_runtime_python` 失败 ⇒ 整轮变体刷新不跑。

两台的 venv 位置还不一样：prod 是 `/opt/aqsp-vibe-venv`，runner 是
`/opt/aqsp-runner/venv`。**硬编码任何一个都会在另一台上失效**，所以必须探测。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HELPER = PROJECT_ROOT / "scripts" / "runtime_python.sh"


def _run(snippet: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """在干净的 bash 里 source helper 再跑一段脚本（不带本机已有环境变量）。"""
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/tmp"}
    if env_extra:
        env.update(env_extra)
    script = 'set -u\nsource "%s"\n%s' % (HELPER, snippet)
    return subprocess.run(
        ["/bin/bash", "-c", script], capture_output=True, text=True, env=env
    )


def _make_venv(root: Path, rel: str = ".venv") -> Path:
    """在 root/rel/bin 下造一个可执行的 python3 假件。"""
    bin_dir = root / rel / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    py = bin_dir / "python3"
    py.write_text("#!/bin/sh\necho fake\n", encoding="utf-8")
    py.chmod(0o755)
    return py


def test_explicit_aqsp_python_wins(tmp_path):
    """显式 `AQSP_PYTHON` 最高优先 —— 这是运维手动纠偏的唯一入口。"""
    _make_venv(tmp_path)  # 即使有 .venv 也要让位
    proc = _run(
        'aqsp_runtime_python "%s"' % tmp_path, {"AQSP_PYTHON": "/custom/python3"}
    )
    assert proc.stdout.strip() == "/custom/python3"


def test_explicit_venv_dir_wins_over_probing(tmp_path):
    """`AQSP_RUNTIME_VENV_DIR`（entrypoint 导出的那个）也要优先于探测。"""
    _make_venv(tmp_path)
    proc = _run(
        'aqsp_runtime_python "%s"' % tmp_path,
        {"AQSP_RUNTIME_VENV_DIR": "/opt/some-venv"},
    )
    assert proc.stdout.strip() == "/opt/some-venv/bin/python3"


def test_probes_project_local_venv_when_no_env(tmp_path):
    """无任何环境变量时，要**探测到真实存在**的 venv，而不是吐一个死路径。"""
    expected = _make_venv(tmp_path)
    proc = _run('aqsp_runtime_python "%s"' % tmp_path)
    assert proc.stdout.strip() == str(expected)


def test_probes_vibe_research_venv_first(tmp_path):
    """`.venv-vibe-research` 排在 `.venv` 之前（历史优先序不能丢）。"""
    _make_venv(tmp_path, ".venv")
    expected = _make_venv(tmp_path, ".venv-vibe-research")
    proc = _run('aqsp_runtime_python "%s"' % tmp_path)
    assert proc.stdout.strip() == str(expected)


def test_probes_shared_vibe_venv_used_by_dispatch_path(tmp_path):
    """🔴 事故的直接守卫：release 里没有 venv、但机器上有 `/opt/aqsp-vibe-venv`。

    `dispatch_variant_refresh.sh` 正是这个形态（它不经过 entrypoint，
    所以 `AQSP_RUNTIME_VENV_DIR` 根本没被导出）。这里把候选清单里的
    「机器级共享 venv」显式列出来，防止有人把它从清单里删掉。
    """
    source = HELPER.read_text(encoding="utf-8")
    assert "/opt/aqsp-vibe-venv/bin/python3" in source, (
        "候选清单里必须有机器级共享 venv —— prod 的 venv 只在这里，"
        "release 目录里没有"
    )
    assert "${project_root}/venv/bin/python3" in source, (
        "runner 的 venv 在 /opt/aqsp-runner/venv，相对 release 是 ../venv；"
        "候选清单要覆盖它"
    )


def test_require_reports_all_tried_candidates(tmp_path):
    """报错必须列出**试过的候选**。

    只有「不存在或不可执行: X」时，运维还得自己去猜服务器上 venv 在哪 ——
    这次就是这么浪费了一整个排查循环的。
    """
    missing = tmp_path / ".venv" / "bin" / "python3"
    proc = _run(
        'aqsp_require_runtime_python "%s" "%s"' % (missing, tmp_path)
    )
    assert proc.returncode == 1
    assert "不存在或不可执行" in proc.stderr
    assert "已尝试的候选" in proc.stderr, proc.stderr
    # 必须真的把路径印出来，不能只说「都试过了」
    assert str(tmp_path / ".venv-vibe-research" / "bin" / "python3") in proc.stderr
    assert "/opt/aqsp-vibe-venv/bin/python3" in proc.stderr


def test_require_without_project_root_still_prints_placeholder(tmp_path):
    """老调用方只传一个参数时，也不能什么都不说。"""
    proc = _run('aqsp_require_runtime_python "%s"' % (tmp_path / "nope"))
    assert proc.returncode == 1
    assert "已尝试的候选" in proc.stderr


def test_require_passes_for_existing_interpreter(tmp_path):
    py = _make_venv(tmp_path)
    proc = _run('aqsp_require_runtime_python "%s" "%s"' % (py, tmp_path))
    assert proc.returncode == 0
    assert proc.stderr == ""


def test_sibling_venv_wins_over_release_local_venv(tmp_path):
    """🔴 与 project_root **同源**的兄弟 venv 必须排在 release 内的 `.venv` 之前。

    场景：runner 上 `project_root=/opt/aqsp-runner/aqsp-scheduler-current`，
    真实 venv 在 `/opt/aqsp-runner/venv`（相对 release 是 `../venv`）。
    immutable release 里**没有** venv，所以 `<release>/.venv` 是死路径；
    但如果将来有人往 release 里塞了一个残缺的 `.venv`，顺序错了就会命中它。

    这里用 tmp 目录模拟「release 在子目录、venv 在父目录」的真实布局。
    """
    root = tmp_path / "aqsp-runner"
    release = root / "aqsp-scheduler-current"
    release.mkdir(parents=True)
    expected = root / "venv" / "bin" / "python3"
    expected.parent.mkdir(parents=True)
    expected.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    expected.chmod(0o755)
    # 同时在 release 内也放一个 .venv，确认兄弟 venv 仍然优先
    decoy = release / ".venv" / "bin" / "python3"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    decoy.chmod(0o755)

    proc = _run('aqsp_runtime_python "%s"' % release)
    assert proc.stdout.strip() == str(expected), proc.stdout


def test_symlinked_project_root_resolves_sibling_venv(tmp_path):
    """🔴🔴 runner 的**真实**布局：`project_root` 是个 symlink。

    `/opt/aqsp-runner/aqsp-scheduler-current` → `releases/<sha>`，
    而真实 venv 在 `/opt/aqsp-runner/venv`（相对 **symlink 本身** 是 `../venv`）。

    坑在于：**文件系统解析 `..` 是物理的，不是逻辑的**。
    `[ -x "/opt/aqsp-runner/aqsp-scheduler-current/../venv/bin/python3" ]`
    实际查的是 `/opt/aqsp-runner/releases/venv/bin/python3`（不存在），
    而不是 `/opt/aqsp-runner/venv/bin/python3`（存在）。

    （`cd <symlink>/..` 却走**逻辑**路径 —— 这个不一致正是坑的来源，
    第一版修复就是照 `cd` 的直觉写的，在 runner 上实测仍然失败：
        `解析结果: /opt/aqsp-runner/aqsp-scheduler-current/.venv/bin/python3`）
    """
    root = tmp_path / "aqsp-runner"
    releases = root / "releases"
    real_release = releases / "fc54fea720ffbece11a8b0b23352adf2e2bf1265"
    real_release.mkdir(parents=True)
    current = root / "aqsp-scheduler-current"
    current.symlink_to(real_release)

    expected = root / "venv" / "bin" / "python3"
    expected.parent.mkdir(parents=True)
    expected.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    expected.chmod(0o755)

    proc = _run('aqsp_runtime_python "%s"' % current)
    assert proc.stdout.strip() == str(expected), (
        "symlink 的 `..` 必须按**物理**路径解析到 %s，实际拿到: %s"
        % (expected, proc.stdout.strip())
    )


def test_runner_layout_resolves_sibling_venv(tmp_path):
    """runner 形态的端到端复现：`<root>/aqsp-scheduler-current` + `<root>/venv`。

    这是 2026-12-01~12-07 连续 5 个交易日失败的那个布局 —— 修复前它返回
    `<release>/.venv/bin/python3`（不存在），修复后必须返回 `<root>/venv/bin/python3`。
    """
    root = tmp_path / "aqsp-runner"
    release = root / "aqsp-scheduler-current"
    release.mkdir(parents=True)
    venv_py = root / "venv" / "bin" / "python3"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    venv_py.chmod(0o755)

    proc = _run('aqsp_runtime_python "%s"' % release)
    assert proc.stdout.strip() == str(venv_py), proc.stdout
    assert not proc.stdout.strip().startswith(str(release)), (
        "不能返回 release 内部的 .venv —— immutable release 里根本没有 venv"
    )
