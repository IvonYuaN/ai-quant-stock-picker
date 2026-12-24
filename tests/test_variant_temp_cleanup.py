"""#741 变体临时库生命周期：外层 TERM / 强杀 / 并发 / 异常只清本次独占目录。

事故根因：`variant_refresh.sh` 用 `timeout --signal=TERM --kill-after=15s`
包裹 Python 分段；SIGTERM/SIGKILL 直接终止子进程，来不及执行
`TemporaryDirectory.__exit__`，于是 `/tmp/aqsp-variant-db-*` 反复残留。

不变量：
1. 临时目录归父进程（shell）所有，每次运行唯一、互不重叠；
2. 正常 / 异常 / TERM / 强杀退出后，只清本次创建的目录；
3. 并发不互删；原库、旧产物与旧快照不被清理波及。
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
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

# 透传模式：正常/异常/并发用例；收到父进程 TERM 时按外层 timeout 语义
# 先 TERM、再 KILL 转发给子进程（把 15s 宽限压到 0.3s），避免测试挂死。
# 顺便剥掉 nice（测试不需要降优先级，且少一层进程便于直接投递信号）。
_FAKE_TIMEOUT_PASSTHROUGH = """#!/usr/bin/env bash
args=("$@")
i=0
while [ "$i" -lt "${#args[@]}" ]; do
  case "${args[$i]}" in
    --foreground|--signal=*|--kill-after=*) i=$((i + 1)) ;;
    *s) i=$((i + 1)); break ;;
    *) break ;;
  esac
done
echo "remaining=${args[$((i - 1))]}" >> "$FAKE_TRACE/timeout_calls.log"
while [ "${args[$i]:-}" = "nice" ]; do
  args=("${args[@]:$((i + 1))}")
  i=0
  while [ "${args[$i]:-}" = "-n" ]; do
    args=("${args[@]:$((i + 2))}")
  done
done
"${args[@]:$i}" &
child=$!
on_term() {
  kill -TERM "$child" 2>/dev/null || true
  sleep 0.3
  kill -KILL "$child" 2>/dev/null || true
  wait "$child" 2>/dev/null || true
  exit 143
}
trap on_term TERM INT HUP
wait "$child"
"""

# 信号模式：按真实外层 timeout 语义直接对子进程先 TERM、再 KILL，等待压到毫秒级。
_FAKE_TIMEOUT_SIGNAL = """#!/usr/bin/env bash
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
"${args[@]:$i}" &
child=$!
sleep "${FAKE_TERM_DELAY:-0.4}"
kill -TERM "$child" 2>/dev/null || true
sleep "${FAKE_KILL_DELAY:-0.4}"
kill -KILL "$child" 2>/dev/null || true
wait "$child" 2>/dev/null || true
exit 124
"""

# 模拟 Python 分段：在 TMPDIR / --temp-root 下建 aqsp-variant-db-* 临时库。
# 被 TERM/KILL 时不会执行 finally（trap '' TERM 模拟硬杀路径）。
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
  echo "$status_only" >> "$FAKE_TRACE/status_writes.log"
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
  fail)
    cat > "$status_file" <<'EOF'
{"status":"failed","message":"stub failed","reason":"stub","generated_at":"2026-12-23","end_date":"","profiles_staged":0,"profiles_total":24}
EOF
    exit 2
    ;;
  block)
    trap '' TERM
    while :; do sleep 0.1; done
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
import os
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
    "refresh_end_date": status.get("end_date", ""),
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
_OLD_HOME = {
    "refresh_status": "completed",
    "variant_suite": {"end_date": "2026-12-22", "variant_count": 1},
}


def _command(path: Path, body: str) -> None:
    path.write_text(body if body.startswith("#!") else "#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _sandbox(tmp_path: Path, *, timeout_body: str = _FAKE_TIMEOUT_PASSTHROUGH, **overrides: str) -> dict[str, Path]:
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
    _command(fake_bin / "timeout", timeout_body)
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
    home_file.write_text(json.dumps(_OLD_HOME), encoding="utf-8")

    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "TZ": "Asia/Shanghai",
        "TMPDIR": str(temp_base),
        "AQSP_PROJECT_ROOT": str(tmp_path),
        "AQSP_RUNTIME_DATA_ROOT": str(tmp_path / "data"),
        "AQSP_VARIANT_LOG_DIR": str(tmp_path / "logs"),
        "AQSP_PYTHON": str(fake_python),
        "AQSP_VARIANT_ALLOW_EARLY": "true",
        "AQSP_VARIANT_REFRESH_STATUS": str(status_file),
        "AQSP_VARIANT_RESULTS": str(output_file),
        "AQSP_HOME_SNAPSHOT_PATH": str(home_file),
        "FAKE_TRACE": str(trace),
        "FAKE_DATE": "2026-12-23",
        "FAKE_TIME": "2130",
        "FAKE_REFRESH_MODE": "exit0",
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


def _start_refresh(sandbox: dict[str, Path]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", str(VARIANT_REFRESH)],
        env=sandbox["env"],  # type: ignore[arg-type]
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _run_refresh(sandbox: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(VARIANT_REFRESH)],
        env=sandbox["env"],  # type: ignore[arg-type]
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def _created_temp_dirs(sandbox: dict[str, Path]) -> list[Path]:
    log = sandbox["trace"] / "created_temp_dirs.log"
    if not log.exists():
        return []
    return [Path(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_variant_temp_cleanup_when_stage_killed_by_term_then_kill(tmp_path: Path) -> None:
    """外层 TERM → KILL：本次临时目录必须被父进程回收，原库与旧产物不变。"""
    sandbox = _sandbox(
        tmp_path,
        timeout_body=_FAKE_TIMEOUT_SIGNAL,
        FAKE_REFRESH_MODE="block",
        FAKE_TERM_DELAY="0.4",
        FAKE_KILL_DELAY="0.4",
    )
    db_bytes = sandbox["market_db"].read_bytes()
    artifact_bytes = sandbox["output"].read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode == 124, result.stdout + result.stderr
    created = _created_temp_dirs(sandbox)
    assert created, "分段没有创建临时库，用例无效"
    assert all(not path.exists() for path in created), f"强杀后残留临时目录: {created}"
    assert list(sandbox["temp_base"].glob("aqsp-variant-db-*")) == []
    assert sandbox["market_db"].read_bytes() == db_bytes
    assert sandbox["output"].read_bytes() == artifact_bytes
    # 超时态按既有契约刷新首页状态，但旧产物的日期与变体数不得被改写。
    home = json.loads(sandbox["home"].read_text(encoding="utf-8"))
    assert home["refresh_status"] == "timed_out"
    assert home["variant_suite"] == _OLD_HOME["variant_suite"]
    assert json.loads(sandbox["status"].read_text(encoding="utf-8"))["status"] == "timed_out"


def test_variant_temp_cleanup_when_stage_exits_normally(tmp_path: Path) -> None:
    """正常结束：临时目录清理，旧产物与旧快照不因清理动作受损。"""
    sandbox = _sandbox(tmp_path, FAKE_REFRESH_MODE="exit0")
    db_bytes = sandbox["market_db"].read_bytes()
    artifact_bytes = sandbox["output"].read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode == 0, result.stdout + result.stderr
    created = _created_temp_dirs(sandbox)
    assert created and all(not path.exists() for path in created)
    assert list(sandbox["temp_base"].glob("aqsp-variant-db-*")) == []
    assert sandbox["market_db"].read_bytes() == db_bytes
    assert sandbox["output"].read_bytes() == artifact_bytes


def test_variant_temp_cleanup_when_stage_raises_exception(tmp_path: Path) -> None:
    """分段异常退出：临时目录清理，状态写 failed，原库与旧产物不变。"""
    sandbox = _sandbox(tmp_path, FAKE_REFRESH_MODE="fail")
    db_bytes = sandbox["market_db"].read_bytes()
    artifact_bytes = sandbox["output"].read_bytes()

    result = _run_refresh(sandbox)
    assert result.returncode == 2, result.stdout + result.stderr
    created = _created_temp_dirs(sandbox)
    assert created and all(not path.exists() for path in created)
    assert list(sandbox["temp_base"].glob("aqsp-variant-db-*")) == []
    assert sandbox["market_db"].read_bytes() == db_bytes
    assert sandbox["output"].read_bytes() == artifact_bytes
    assert json.loads(sandbox["status"].read_text(encoding="utf-8"))["status"] == "failed"


def test_variant_temp_cleanup_when_parent_receives_term(tmp_path: Path) -> None:
    """父进程自身收到 TERM：先终止并等待子进程，再清理本次独占目录。"""
    sandbox = _sandbox(tmp_path, FAKE_REFRESH_MODE="block")
    proc = _start_refresh(sandbox)
    try:
        deadline = time.monotonic() + 5
        while not (sandbox["trace"] / "created_temp_dirs.log").exists():
            assert time.monotonic() < deadline, "分段未在限时内创建临时库"
            time.sleep(0.05)
        created = _created_temp_dirs(sandbox)
        assert created and created[0].exists()
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)
    assert proc.returncode == 143, out + err
    assert all(not path.exists() for path in created), f"父进程 TERM 后残留: {created}"
    # 子进程写过的旧产物不受清理影响；清理只针对本次独占临时根目录。
    assert json.loads(sandbox["output"].read_text(encoding="utf-8")) == _OLD_ARTIFACT


def test_variant_temp_cleanup_when_two_refreshes_run_concurrently(tmp_path: Path) -> None:
    """并发：两个运行各自独占根目录，先退出者不删后退出者的临时库。"""
    first = _sandbox(tmp_path / "first", FAKE_REFRESH_MODE="block")
    second = _sandbox(tmp_path / "second", FAKE_REFRESH_MODE="block")
    p1 = _start_refresh(first)
    p2 = _start_refresh(second)
    try:
        deadline = time.monotonic() + 5
        while not (
            (first["trace"] / "created_temp_dirs.log").exists()
            and (second["trace"] / "created_temp_dirs.log").exists()
        ):
            assert time.monotonic() < deadline, "并发分段未都在限时内创建临时库"
            time.sleep(0.05)
        dirs1 = _created_temp_dirs(first)
        dirs2 = _created_temp_dirs(second)
        assert dirs1 and dirs2 and dirs1[0] != dirs2[0]
        assert dirs1[0].exists() and dirs2[0].exists()

        p1.send_signal(signal.SIGTERM)
        out1, err1 = p1.communicate(timeout=10)
        assert p1.returncode == 143, out1 + err1
        assert not dirs1[0].exists(), "先退出者的临时目录未清理"
        assert dirs2[0].exists(), "先退出者误删了仍在运行的并发目录"
        assert (dirs2[0] / "variant_input.db").read_bytes().strip() == b"sqlite-copy"

        p2.send_signal(signal.SIGTERM)
        out2, err2 = p2.communicate(timeout=10)
        assert p2.returncode == 143, out2 + err2
        assert not dirs2[0].exists()
    finally:
        for proc in (p1, p2):
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
    assert first["market_db"].read_bytes() == b"sqlite-original-market-db"
    assert second["market_db"].read_bytes() == b"sqlite-original-market-db"
    assert json.loads(first["output"].read_text(encoding="utf-8")) == _OLD_ARTIFACT
    assert json.loads(second["output"].read_text(encoding="utf-8")) == _OLD_ARTIFACT


def test_refresh_sigterm_cleanup_removes_python_tempdir(tmp_path: Path) -> None:
    """Python 自身收到 SIGTERM：走 with/finally 清理 TemporaryDirectory。"""
    code = (
        "import os, signal, sys, tempfile\n"
        "from pathlib import Path\n"
        "from scripts.refresh_variant_results_from_market_db import "
        "sigterm_cleanup, VariantRefreshTerminated\n"
        "try:\n"
        "    with sigterm_cleanup(), "
        "tempfile.TemporaryDirectory(prefix='aqsp-variant-db-', dir=sys.argv[1]) as d:\n"
        "        p = Path(d) / 'variant_input.db'\n"
        "        p.write_text('copy')\n"
        "        print(p, flush=True)\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "except VariantRefreshTerminated:\n"
        "    print('terminated', flush=True)\n"
        "    raise SystemExit(143)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 143, result.stdout + result.stderr
    assert "terminated" in result.stdout
    assert list(tmp_path.glob("aqsp-variant-db-*")) == []


def test_refresh_main_sigterm_removes_owned_tempdir(tmp_path: Path) -> None:
    """真实 main() 收到 SIGTERM：临时 SQLite 副本与锁一起清理，旧产物不变。"""
    market_db = tmp_path / "market.db"
    with sqlite3.connect(market_db) as conn:
        conn.execute("CREATE TABLE stocks (ts_code TEXT PRIMARY KEY, name TEXT)")
        conn.execute(
            """CREATE TABLE daily_qfq (
                ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL,
                close REAL, volume INTEGER, amount REAL
            )"""
        )
        codes = [f"{i:06d}.SZ" for i in range(1, 601)]
        conn.executemany("INSERT INTO stocks VALUES (?, ?)", [(c, "测试股") for c in codes])
        conn.executemany(
            "INSERT INTO daily_qfq VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (c, day, 10.0, 10.5, 9.5, 10.2, 1000, 10200.0)
                for c in codes
                for day in ("20261222", "20261223")
            ],
        )

    temp_root = tmp_path / "temp_root"
    temp_root.mkdir()
    output = tmp_path / "variant_results.json"
    output.write_text(json.dumps(_OLD_ARTIFACT), encoding="utf-8")
    status = tmp_path / "variant_refresh_status.json"
    ready = tmp_path / "ready"
    wrapper = tmp_path / "run_refresh.py"
    wrapper.write_text(
        "import os, time\n"
        "from pathlib import Path\n"
        "import scripts.refresh_variant_results_from_market_db as m\n"
        "_orig = m.run_suite\n"
        "def _slow(*args, **kwargs):\n"
        "    Path(os.environ['AQSP_TEST_READY']).write_text('ready', encoding='utf-8')\n"
        "    time.sleep(20)\n"
        "    return _orig(*args, **kwargs)\n"
        "m.run_suite = _slow\n"
        "try:\n"
        "    raise SystemExit(m.main())\n"
        "except m.VariantRefreshTerminated:\n"
        "    raise SystemExit(143)\n",
        encoding="utf-8",
    )
    env = os.environ | {
        "PYTHONPATH": f"{PROJECT_ROOT / 'src'}:{PROJECT_ROOT}",
        "TMPDIR": str(temp_root),
        "AQSP_VARIANT_TEMP_ROOT": str(temp_root),
        "AQSP_TEST_READY": str(ready),
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            str(wrapper),
            "--market-db",
            str(market_db),
            "--output",
            str(output),
            "--status-file",
            str(status),
            "--temp-root",
            str(temp_root),
            "--max-symbols",
            "600",
            "--max-runtime-seconds",
            "0",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,  # type: ignore[arg-type]
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists():
            assert proc.poll() is None, "分段未进入 run_suite 就退出"
            assert time.monotonic() < deadline, "分段未在限时内进入 run_suite"
            time.sleep(0.05)
        created = list(temp_root.glob("aqsp-variant-db-*"))
        assert len(created) == 1, f"临时库未在独占根目录内创建: {created}"
        assert (created[0] / "variant_input.db").exists()
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)
    assert proc.returncode == 143, out + err
    assert list(temp_root.glob("aqsp-variant-db-*")) == []
    assert output.read_bytes() == json.dumps(_OLD_ARTIFACT).encode("utf-8")
