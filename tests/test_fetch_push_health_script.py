"""fetch_push_health.sh 的单调性/结构契约测试（#662）。

与影子账户回流的关键差异：这份产物的价值是「最近一次状态是什么」，
所以**旧不等于该丢** —— 只要结构合法就照拉，让后端按 `date` 判 `is_today=false`
并在页面上说明。回流这一层唯一必须拦住的是「用更旧的记录覆盖更新的本地副本」。

退出码契约（best-effort，调用方只记日志不阻断）：
  0 成功（已拉取；含同日覆盖，原因码计数可能补了）
  1 连不上 runner
  2 NO_RESULT（远端缺产物 / 缺 date / 计数全缺 / 落盘校验失败）—— 不覆盖
  3 REGRESS（远端 date 早于本地已有 date）—— 不覆盖

最关键的不变量：**2 和 3 一律不覆盖本地旧文件**。
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "data" / "fetch_push_health.sh"

# 假 ssh：probe 命令（末参含 "bash -s"）回传状态行；其余调用吞掉 stdin。
_FAKE_SSH = """#!/usr/bin/env bash
cmd="${@: -1}"
if [ "${FAKE_SSH_FAIL:-0}" = "1" ]; then
  echo "ssh: connect to host port 31777: Connection refused" >&2
  cat >/dev/null 2>&1 || true
  exit 255
fi
case "$cmd" in
  *bash\\ -s*)
    cat >/dev/null 2>&1 || true
    if [ "${FAKE_PRESENT:-1}" = "0" ]; then
      echo "PRESENT=0"
    else
      echo "PRESENT=1"
      echo "DATE=${FAKE_DATE:-2026-12-05}"
      echo "HAS_COUNTS=${FAKE_HAS_COUNTS:-1}"
    fi
    ;;
  *"test -f"*)
    # #728：台账存在性探测。缺省按「不存在」—— 与真实场景一致
    # （runner 侧本改动生效前没有这个文件）。
    if [ "${FAKE_FAIL_LOG_PRESENT:-0}" = "1" ]; then echo YES; else echo NO; fi
    ;;
  *)
    cat >/dev/null 2>&1 || true
    ;;
esac
exit 0
"""


def _setup(tmp_path: Path, *, date: str = "2026-12-05", present: str = "1",
           has_counts: str = "1", ssh_fail: str = "0",
           local_date: str = "2026-12-04",
           remote_body: str | None = None) -> tuple[dict[str, str], Path, Path]:
    """搭假 ssh/rsync 沙箱，返回 (env, 本地旧产物, 远端新产物)。"""
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    ssh = fake_bin / "ssh"
    ssh.write_text(_FAKE_SSH, encoding="utf-8")
    ssh.chmod(0o755)
    (fake_bin / "rsync").write_text(
        "#!/usr/bin/env bash\n"
        "# 参数形如: -a -e 'ssh ...' host:/remote/file /dest/tmp\n"
        "args=()\n"
        "for a in \"$@\"; do case \"$a\" in -*) ;; *) args+=(\"$a\") ;; esac; done\n"
        "src=\"${args[${#args[@]}-2]}\"\n"
        "dst=\"${args[${#args[@]}-1]}\"\n"
        "[ -n \"$dst\" ] || exit 1\n"
        "# #728：台账与健康状态是两个不同的远端文件，按源分流。\n"
        "case \"$src\" in\n"
        "  *push_failures.jsonl) cp \"${FAKE_FAIL_LOG:-/nonexistent}\" \"$dst\" 2>/dev/null || exit 1 ;;\n"
        "  *) cp \"${FAKE_REMOTE_FILE:-/nonexistent}\" \"$dst\" 2>/dev/null || exit 1 ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8")
    (fake_bin / "rsync").chmod(0o755)

    dest_dir = tmp_path / "data"
    dest_dir.mkdir()
    dest = dest_dir / "push_health.json"
    dest.write_text(json.dumps({
        "date": local_date, "ok_count": 1, "fail_count": 0, "skip_count": 1,
        "skip_reasons": {"no_signal": 1},
    }), encoding="utf-8")

    remote = tmp_path / "remote" / "push_health.json"
    remote.parent.mkdir()
    if remote_body is None:
        remote.write_text(json.dumps({
            "date": date, "ok_count": 4, "fail_count": 0, "skip_count": 6,
            "skip_reasons": {"no_pushable": 6},
        }), encoding="utf-8")
    else:
        remote.write_text(remote_body, encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "PATH": f"{fake_bin}:{env['PATH']}",
        "DEST": str(dest),
        "FAKE_REMOTE_FILE": str(remote),
        "FAKE_PRESENT": present,
        "FAKE_DATE": date,
        "FAKE_HAS_COUNTS": has_counts,
        "FAKE_SSH_FAIL": ssh_fail,
        "RUNNER_HOST": "root@fake",
    })
    return env, dest, remote


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True,
                          text=True, timeout=30)


def test_newer_date_is_pulled(tmp_path: Path) -> None:
    env, dest, _ = _setup(tmp_path)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(dest.read_text(encoding="utf-8"))
    assert data["date"] == "2026-12-05"
    assert data["skip_reasons"] == {"no_pushable": 6}


def test_same_date_is_still_overwritten(tmp_path: Path) -> None:
    """同一天多次回流：原因码计数会累加，必须让新内容进来。"""
    env, dest, _ = _setup(tmp_path, date="2026-12-04", local_date="2026-12-04")
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(dest.read_text(encoding="utf-8"))["skip_count"] == 6


def test_older_date_never_overwrites_local(tmp_path: Path) -> None:
    """🔴 核心：远端比本地旧 ⇒ exit 3，本地原封不动（runner 换机时防回退）。"""
    env, dest, _ = _setup(tmp_path, date="2026-12-01", local_date="2026-12-04")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 3, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_missing_remote_preserves_local(tmp_path: Path) -> None:
    env, dest, _ = _setup(tmp_path, present="0")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_missing_date_preserves_local(tmp_path: Path) -> None:
    env, dest, _ = _setup(tmp_path, date="")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_missing_counts_preserves_local(tmp_path: Path) -> None:
    """没有计数就没有可展示的东西 —— 不覆盖本地那份可读的旧记录。"""
    env, dest, _ = _setup(tmp_path, has_counts="0")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_corrupt_remote_body_preserves_local(tmp_path: Path) -> None:
    """probe 说合法、落盘后发现 JSON 坏了 ⇒ exit 2，本地旧文件不动。"""
    env, dest, _ = _setup(tmp_path, remote_body="{broken")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_runner_unreachable_preserves_local(tmp_path: Path) -> None:
    env, dest, _ = _setup(tmp_path, ssh_fail="1")
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_dry_run_does_not_touch_local(tmp_path: Path) -> None:
    env, dest, _ = _setup(tmp_path)
    env["DRY_RUN"] = "1"
    before = dest.read_text(encoding="utf-8")
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert dest.read_text(encoding="utf-8") == before


def test_script_is_linked_from_scripts_root() -> None:
    """`scripts/` 顶层是符号链接约定（跑批按顶层路径找脚本）。"""
    link = PROJECT_ROOT / "scripts" / "fetch_push_health.sh"
    assert link.exists(), "缺少 scripts/fetch_push_health.sh 符号链接"
    assert link.resolve() == SCRIPT.resolve()


# --- #728：顺带回流跨天失败台账 -------------------------------------------


def test_fail_log_is_pulled_when_present(tmp_path: Path) -> None:
    """台账是「连续坏了几天」的唯一来源，必须一起回流到 prod。"""
    env, _dest, _remote = _setup(tmp_path)
    log_src = tmp_path / "remote" / "push_failures.jsonl"
    log_src.write_text(
        json.dumps({"date": "2026-11-25", "ok": False, "errcode": 850003}) + "\n"
        + json.dumps({"date": "2026-11-26", "ok": False, "errcode": 850003}) + "\n",
        encoding="utf-8")
    dest_log = tmp_path / "data" / "push_failures.jsonl"
    env["FAIL_LOG_DEST"] = str(dest_log)
    env["FAKE_FAIL_LOG"] = str(log_src)
    env["FAKE_FAIL_LOG_PRESENT"] = "1"

    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert dest_log.exists(), "台账没被回流"
    assert len(dest_log.read_text(encoding="utf-8").strip().splitlines()) == 2


def test_missing_fail_log_does_not_fail_the_run(tmp_path: Path) -> None:
    """🔴 runner 上还没有台账（本改动首次部署前）不是失败。

    若这里改成非零退出，每次回流都会被标红 —— 红点失去信息量，
    真正的「连不上 runner」反而被淹没。
    """
    env, _dest, _remote = _setup(tmp_path)
    env["FAIL_LOG_DEST"] = str(tmp_path / "data" / "push_failures.jsonl")
    env["FAKE_FAIL_LOG_PRESENT"] = "0"

    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "尚未生成" in r.stdout
    assert not (tmp_path / "data" / "push_failures.jsonl").exists()


def test_dry_run_skips_fail_log(tmp_path: Path) -> None:
    env, _dest, _remote = _setup(tmp_path)
    env["DRY_RUN"] = "1"
    dest_log = tmp_path / "data" / "push_failures.jsonl"
    env["FAIL_LOG_DEST"] = str(dest_log)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not dest_log.exists()
