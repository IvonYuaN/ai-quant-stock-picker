"""#714：预构建前端制品必须拒绝来源版本不符的发布（fail-closed）。

`deploy_immutable_release.sh` 的 `--frontend-dist-sha256` 只证明 index.html 与
操作者给的哈希一致，证明不了它属于本次 `--ref` 的 commit。本测试从真实部署
脚本提取 `verify_prebuilt_frontend_provenance` / `install_prebuilt_frontend_dist`
两个函数在隔离 harness 中回放，不触碰服务器路径、不执行切链或服务重启。

注意：本测试守的是**仓库脚本本身**的校验逻辑；prod `/opt/aqsp` 工作树是否已
推进到含该函数的提交属于线上变更（#714），须单独授权，不由本测试宣称生效。
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEPLOY_SCRIPT = PROJECT_ROOT / "scripts" / "deploy" / "deploy_immutable_release.sh"
FUNCTIONS = ("verify_prebuilt_frontend_provenance", "install_prebuilt_frontend_dist")
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _extract_functions(text: str) -> str:
    blocks: list[str] = []
    for name in FUNCTIONS:
        match = re.search(
            r"^" + re.escape(name) + r"\(\) \{.*?^\}",
            text,
            re.MULTILINE | re.DOTALL,
        )
        assert match is not None, f"部署脚本缺少函数 {name}"
        blocks.append(match.group(0))
    return "\n".join(blocks)


def _harness(tmp_path: Path) -> Path:
    script = tmp_path / "harness.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'fail() { printf "FAIL: %s\\n" "$*" >&2; exit 1; }\n'
        'log() { printf "LOG: %s\\n" "$*" >&2; }\n'
        + _extract_functions(DEPLOY_SCRIPT.read_text(encoding="utf-8"))
        + '\ninstall_prebuilt_frontend_dist "$1"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _make_dist(
    tmp_path: Path,
    *,
    ref: str = COMMIT_A,
    manifest: bool = True,
    index_html: bytes = b"<html>ok</html>",
    manifest_sha: str | None = None,
) -> tuple[Path, Path]:
    source = tmp_path / "dist-source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "index.html").write_bytes(index_html)
    if manifest:
        sha = manifest_sha or hashlib.sha256(index_html).hexdigest()
        (source / ".aqsp-dist-manifest").write_text(
            f"ref={ref}\nindex_sha256={sha}\n", encoding="utf-8"
        )
    root = tmp_path / "release"
    (root / "frontend" / "node_modules").mkdir(parents=True, exist_ok=True)
    return source, root


def _run_install(
    harness: Path, source: Path, root: Path, commit: str
) -> subprocess.CompletedProcess[str]:
    env = os.environ | {
        "COMMIT": commit,
        "FRONTEND_DIST_SOURCE": str(source),
        "FRONTEND_DIST_SHA256": hashlib.sha256(
            (source / "index.html").read_bytes()
        ).hexdigest(),
        "SKIP_FRONTEND_BUILD": "true",
    }
    return subprocess.run(
        ["bash", str(harness), str(root)],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_prebuilt_dist_from_another_commit_is_rejected(tmp_path: Path) -> None:
    """A 版本构建 + B 版本 --ref 必须拒绝，且不能把 dist 装进发布目录。"""
    harness = _harness(tmp_path)
    source, root = _make_dist(tmp_path, ref=COMMIT_A)

    result = _run_install(harness, source, root, COMMIT_B)

    assert result.returncode != 0
    assert f"built from {COMMIT_A} but this deploy targets {COMMIT_B}" in result.stderr
    assert not (root / "frontend" / "dist" / "index.html").exists()


def test_prebuilt_dist_without_manifest_is_rejected(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    source, root = _make_dist(tmp_path, manifest=False)

    result = _run_install(harness, source, root, COMMIT_A)

    assert result.returncode != 0
    assert "provenance manifest missing" in result.stderr
    assert not (root / "frontend" / "dist" / "index.html").exists()


def test_prebuilt_dist_with_mismatched_index_sha_is_rejected(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    source, root = _make_dist(tmp_path, ref=COMMIT_A, manifest_sha="0" * 64)

    result = _run_install(harness, source, root, COMMIT_A)

    assert result.returncode != 0
    assert "disagrees with index.html" in result.stderr
    assert not (root / "frontend" / "dist" / "index.html").exists()


def test_prebuilt_dist_with_matching_commit_installs_without_manifest(
    tmp_path: Path,
) -> None:
    harness = _harness(tmp_path)
    source, root = _make_dist(tmp_path, ref=COMMIT_B)

    result = _run_install(harness, source, root, COMMIT_B)

    assert result.returncode == 0, result.stderr
    assert (root / "frontend" / "dist" / "index.html").read_bytes() == b"<html>ok</html>"
    assert not (root / "frontend" / "dist" / ".aqsp-dist-manifest").exists()
