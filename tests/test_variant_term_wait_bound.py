"""#748 复核：父进程收到 TERM 且直接子进程忽略 TERM 时，cleanup 的 wait 必须有界。

组合回放（忠实 coreutils timeout 转发语义）：
  父进程(variant_refresh.sh) --TERM--> 直接子进程(timeout 包装) --转发TERM--> Python 分段
  Python 分段忽略 TERM（真实场景：卡在不可中断状态 / 库吞信号）⇒ timeout 一直等子进程
  死亡 ⇒ 父进程 cleanup 里的 `wait "$VARIANT_CHILD_PID"` 无限阻塞 ⇒ EXIT trap 卡死、
  临时目录删不掉，直到外层（systemd RuntimeMaxSec / 外层 timeout --kill-after）发
  SIGKILL —— 而 SIGKILL 不执行 trap，目录真的残留（#741 同形态，#748 漏掉的组合）。

不变量：
1. cleanup 的 wait 必须在宽限期内结束（宽限到期直接 KILL 直接子进程），
   父进程**自己**退出（143），不依赖外层强杀；
2. 临时目录在父进程退出前被回收；原库、旧产物、旧快照不受影响；
3. 直接子进程被 KILL 后仍存活的孙进程（孤儿）由测试夹具按 PID 回收，
   生产上由 Python 自身的 runtime_budget 闹钟 SIGTERM 收尾。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VARIANT_REFRESH = PROJECT_ROOT / "scripts" / "maintenance" / "variant_refresh.sh"

_FAKE_DATE = """#!/usr/bin/env bash
case "$1" in
  +%u)
    /usr/bin/python3 -c 'import datetime,sys; print(datetime.date.fromisoformat(sys.argv[1]).isoweekday())' "$FAKE_DATE"
    ;;
  +%s)
    tick_file="$FAKE_TRACE/date_ticks"
    n=0
    [ -f "$tick_file" ] && n="$(cat "$tick_file")"
    echo $((n + 1)) > "$tick_file"
    base="$(/bin/date -j -f '%Y-%m-%d %H:%M:%S' "$FAKE_DATE 21:30:00" +%s 2>/dev/null || /bin/date +%s)"
    echo $((base + n * 25))
    ;;
  +%H%M) printf '%s\\n' "${FAKE_TIME:-2130}" ;;
  +%F) printf '%s\\n' "$FAKE_DATE" ;;
  +%Y-%m-%d) printf '%s\\n' "$FAKE_DATE" ;;
  "+%Y-%m-%d "*) printf '%s %s:00\\n' "$FAKE_DATE" "${FAKE_TIME:0:2}:${FAKE_TIME:2:2}" ;;
  *) /bin/date "$@" ;;
esac
"""

# 忠实模拟 GNU timeout --foreground：收到 TERM/INT/HUP 只**转发**给子进程并
# **继续等待**其死亡；不做 KILL 升级（--kill-after 只在 timeout 自身计时到期时
# 触发；父进程抢先发 TERM 时真实 timeout 同样不升级 —— 这正是 #748 漏掉的组合）。
#
# 🔴 必须**轮询**而不是裸 `wait`：bash 的 wait 会被被 trap 的信号打断并立即
# 返回 >128，而 GNU timeout 是 C 级 waitpid —— 转发后继续等子进程真正退出。
# 用裸 wait 的假 timeout 会假绿（2026-12-24 实测踩过：手工回放用真实
# /usr/bin/timeout 卡死、pytest 假 timeout 却过 —— 差异就在这里）。
# 剥掉 nice（少一层转发，便于断言「直接子进程」语义）。
_FAKE_TIMEOUT_FORWARD = """#!/usr/bin/env bash
args=("$@")
i=0
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    --foreground|--signal=*|--kill-after=*) i=$((i + 1)) ;;
    *s) i=$((i + 1)); break ;;
    *) break ;;
  esac
done
while [ "${args[$i]:-}" = "nice" ]; do
  args=("${args[@]:$((i + 1))}")
  i=0
  while [ "${args[$i]:-}" = "-n" ]; do
    args=("${args[@]:$((i + 2))}")
  done
done
"${args[@]}" &
child=$!
forward() {
  kill -TERM -- "$child" 2>/dev/null || true
}
trap forward TERM INT HUP
while :; do
  st="$(ps -o stat= -p "$child" 2>/dev/null)" || break
  [ "$st" = "Z" ] && break
  sleep 0.2
done
wait "$child" 2>/dev/null || true
exit $?
"""

# 模拟 Python 分段：blockpid 模式忽略 TERM 并把自己 PID 交给夹具回收。
_FAKE_REFRESH = """#!/usr/bin/env bash
temp_root=""
status_file=""
status_only=""
while [ $# -gt 0 ]; do
  case "$1" in
    --temp-root) temp_root="$2"; shift 2 ;;
    --status-file) status_file="$2"; shift 2 ;;
    --status-only) status_only="$2"; shift 2 ;;
    *) shift ;;
  esac
done
if [ -n "$status_only" ]; then
  cat > "$status_file" <<EOF
{"status":"$status_only","message":"stub","reason":"stub","generated_at":"$FAKE_DATE","end_date":"","profiles_staged":0,"profiles_total":24}
EOF
  exit 0
fi
base="${temp_root:-${TMPDIR:-/tmp}}"
mkdir -p "$base"
temp_dir="$(mktemp -d "$base/aqsp-variant-db-XXXXXXXX")"
echo "sqlite-copy" > "$temp_dir/variant_input.db"
echo "$temp_dir" >> "$FAKE_TRACE/created_temp_dirs.log"
case "${FAKE_REFRESH_MODE:-exit0}" in
  blockpid)
    echo "$$" >> "$FAKE_TRACE/stage_pids.log"
    trap '' TERM
    while :; do sleep 0.1; done
    ;;
  termexit)
    echo "$$" >> "$FAKE_TRACE/stage_pids.log"
    trap 'exit 0' TERM
    while :; do sleep 0.1; done
    ;;
  fail)
    cat > "$status_file" <<'EOF'
{"status":"failed","message":"stub failed","reason":"stub","generated_at":"2026-12-23","end_date":"","profiles_staged":0,"profiles_total":24}
EOF
    exit 2
    ;;
  *) exit 0 ;;
esac
"""

_FAKE_CHECK = """#!/usr/bin/env bash
artifact="$1"
/usr/bin/python3 - "$artifact" <<'PY'
import json
import sys

artifact = json.load(open(sys.argv[1], encoding="utf-8"))
if len(artifact.get("variants", ())) < 24:
    raise SystemExit("fewer than 24 variants")
PY
"""

_FAKE_HOME = """#!/usr/bin/env bash
/usr/bin/python3 - "$AQSP_VARIANT_REFRESH_STATUS" "$AQSP_VARIANT_RESULTS" "$AQSP_HOME_SNAPSHOT_PATH" <<'PY'
import json
import sys

status_file, artifact_file, home_file = sys.argv[1:4]
status = {}
artifact = {}
for path, target in ((status_file, status), (artifact_file, artifact)):
    try:
        target.update(json.load(open(path, encoding="utf-8")))
    except (OSError, ValueError):
        pass
home = {
    "refresh_status": status.get("status", "unknown"),
    "variant_suite": {
        "end_date": artifact.get("end_date", ""),
        "variant_count": len(artifact.get("variants", ())),
    },
}
with open(home_file, "w", encoding="utf-8") as handle:
    json.dump(home, handle)
PY
"""

_OLD_ARTIFACT = {"end_date": "2026-12-22", "variants": [{"variant_id": "old"}]}


def _command(path: Path, body: str) -> None:
    path.write_text(body if body.startswith("#!") else "#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _sandbox(tmp_path: Path, **overrides: str) -> dict[str, Path]:
    scripts = tmp_path / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    trace = tmp_path / "trace"
    trace.mkdir(parents=True, exist_ok=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    temp_base = tmp_path / "tmp"
    temp_base.mkdir()
    runtime = tmp_path / "data" / "runtime"
    runtime.mkdir(parents=True)

    fake_python = tmp_path / "fake_python"
    _command(
        fake_python,
        'if [ "${1:-}" = "-" ]; then\n'
        "  cat >/dev/null\n"
        "  printf 'true\\n'\n"
        "  exit 0\n"
        "fi\n"
        'if [ "${1:-}" = "-c" ]; then exec /usr/bin/python3 "$@"; fi\n'
        'exec "$@"\n',
    )
    _command(fake_bin / "date", _FAKE_DATE)
    _command(fake_bin / "timeout", _FAKE_TIMEOUT_FORWARD)
    _command(
        scripts / "runtime_python.sh",
        'aqsp_runtime_python() { printf "%s\\n" "$AQSP_PYTHON"; }\n'
        "aqsp_require_runtime_python() { [ -x \"$1\" ]; }\n",
    )
    _command(scripts / "refresh_variant_results_from_market_db.py", _FAKE_REFRESH)
    _command(scripts / "check_variant_results.py", _FAKE_CHECK)
    _command(scripts / "write_home_snapshot.py", _FAKE_HOME)

    status_file = runtime / "variant_refresh_status.json"
    output_file = runtime / "variant_results.json"
    home_file = runtime / "home_dashboard_snapshot.json"
    market_db = tmp_path / "data" / "astocks_raw.db"
    market_db.write_bytes(b"sqlite-original-market-db")
    output_file.write_text(json.dumps(_OLD_ARTIFACT), encoding="utf-8")

    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "TZ": "Asia/Shanghai",
        "TMPDIR": str(temp_base),
        "AQSP_PROJECT_ROOT": str(tmp_path),
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path / "data"),
        "AQSP_VARIANT_LOG_DIR": str(tmp_path / "logs"),
        "AQSP_PYTHON": str(fake_python),
        "AQSP_VARIANT_ALLOW_EARLY": "true",
        "AQSP_VARIANT_CHILD_STOP_GRACE_SECONDS": "1",
        "AQSP_VARIANT_REFRESH_STATUS": str(status_file),
        "AQSP_VARIANT_RESULTS": str(output_file),
        "AQSP_HOME_SNAPSHOT_PATH": str(home_file),
        "FAKE_TRACE": str(trace),
        "FAKE_DATE": "2026-12-23",
        "FAKE_TIME": "2130",
        "FAKE_REFRESH_MODE": "blockpid",
    }
    env.update(overrides)
    return {
        "env": env,  # type: ignore[dict-item]
        "status": status_file,
        "output": output_file,
        "home": home_file,
        "market_db": market_db,
        "trace": trace,
        "temp_base": temp_base,
    }


def _stage_dirs(sandbox: dict[str, Path]) -> list[Path]:
    log = sandbox["trace"] / "created_temp_dirs.log"
    if not log.exists():
        return []
    return [Path(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _stage_pids(sandbox: dict[str, Path]) -> list[int]:
    log = sandbox["trace"] / "stage_pids.log"
    if not log.exists():
        return []
    return [int(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _kill_stage_orphans(sandbox: dict[str, Path]) -> None:
    """只回收本测试自建分段进程（按 PID），不按名称批量结束。"""
    for pid in _stage_pids(sandbox):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_variant_term_wait_bound_when_direct_child_ignores_term(tmp_path: Path) -> None:
    """父进程 TERM + 直接子进程转发后无人退出：cleanup 必须在宽限内自裁，不等强杀。"""
    sandbox = _sandbox(tmp_path)
    db_bytes = sandbox["market_db"].read_bytes()
    artifact_bytes = sandbox["output"].read_bytes()
    proc = subprocess.Popen(
        ["bash", str(VARIANT_REFRESH)],
        env=sandbox["env"],  # type: ignore[arg-type]
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 8
        while not _stage_dirs(sandbox):
            assert time.monotonic() < deadline, "分段未在限时内创建临时库，用例无效"
            time.sleep(0.05)
        created = _stage_dirs(sandbox)
        assert created and created[0].exists()
        assert _stage_pids(sandbox), "分段未登记 PID，孤儿无法回收"

        proc.send_signal(signal.SIGTERM)
        try:
            out, err = proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            # 未修复证据：父进程 cleanup 卡在无界 wait，6 秒内既没退出也没清目录。
            stuck_dirs = [path for path in created if path.exists()]
            raise AssertionError(
                "父进程 cleanup 的 wait 无限阻塞（直接子进程忽略 TERM）："
                f"父进程未退出，临时目录仍在 {stuck_dirs} —— 只能等外层 SIGKILL，"
                "而 SIGKILL 不执行 trap，目录必然残留（#741 同形态）"
            ) from None
        assert proc.returncode == 143, out + err
        assert all(not path.exists() for path in created), f"宽限后残留临时目录: {created}"
        assert list(sandbox["temp_base"].glob("aqsp-variant-db-*")) == []
        assert sandbox["market_db"].read_bytes() == db_bytes
        assert sandbox["output"].read_bytes() == artifact_bytes
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)
        _kill_stage_orphans(sandbox)


def test_variant_term_wait_bound_when_stage_exits_on_term(tmp_path: Path) -> None:
    """回归：子进程正常响应 TERM 时 cleanup 立即收尾，不被宽限拖慢。"""
    sandbox = _sandbox(tmp_path, FAKE_REFRESH_MODE="termexit")
    db_bytes = sandbox["market_db"].read_bytes()
    proc = subprocess.Popen(
        ["bash", str(VARIANT_REFRESH)],
        env=sandbox["env"],  # type: ignore[arg-type]
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 8
        while not _stage_dirs(sandbox):
            assert time.monotonic() < deadline, "分段未在限时内创建临时库，用例无效"
            time.sleep(0.05)
        created = _stage_dirs(sandbox)
        assert created and created[0].exists()
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=6)
        assert proc.returncode == 143, out + err
        assert all(not path.exists() for path in created), f"TERM 后残留临时目录: {created}"
        assert sandbox["market_db"].read_bytes() == db_bytes
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)
        _kill_stage_orphans(sandbox)
