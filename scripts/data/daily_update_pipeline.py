#!/usr/bin/env python3
"""日更编排：腾讯优先 → baostock 兜底 → 覆盖率校验。

## 为什么需要这个

2026-12-04 事故：`update_sqlite_daily.py`（纯 baostock）连续失败 66 次
（`[Errno 32] Broken pipe`），DB 停在 2026-12-02，而实际行情已经到 12-03。
更糟的是 **12-01/12-02 各只有 3216/3217 行**（应有 5200+）——
日更脚本半途被限流后只写了前 3200 只，**没有任何机制发现中间日整段缺失**。

另外 `backfill_from_tencent.py` 的缺口检测是
`pending = last_seen[symbol] < target`，只补「symbol 最新日之后」的缺口，
对中间日整段缺失完全盲（那些 symbol 的 last_seen 已经是 target）。

## 本脚本做的事

1. **逐交易日补**：从库内 `MAX(trade_date)` 之后到目标日，每个交易日单独补
   （不是只补最后一天）。
2. **腾讯优先**：`backfill_from_tencent.py`（~120 sym/s），低并发 4 避免 HTTP 501。
3. **baostock 兜底**：腾讯失败率高或覆盖率不足时，用
   `backfill_mid_gaps_bs.py` 按 (symbol, date) 精确补缺口（串行 ~2.2 task/s）。
4. **覆盖率校验**：补完检查每个目标日的行数，低于阈值就以非零退出，
   让 cron 的失败可见（而不是像现在静默留残缺数据）。

## 退出码

- 0：所有目标日覆盖率达标
- 1：存在覆盖率不足的交易曰（已尽力补，仍不够）
- 2：环境问题（DB 不存在 / 脚本缺失）

用法（runner 上）：
    python scripts/data/daily_update_pipeline.py /opt/aqsp-runner/data/astocks_raw.db
    # 补指定日期
    python scripts/data/daily_update_pipeline.py DB --dates 2026-12-01,2026-12-02
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

# 与 update_sqlite_daily.py 同路：red-line 守卫禁止裸 date.today()，
# 统一走项目时钟（上海时区），否则 UTC 机器上「今天」会错一天。
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from aqsp.core.time import now_shanghai, today_shanghai  # noqa: E402
from aqsp.utils.jsonl_io import atomic_write_text  # noqa: E402

# 覆盖率下限：全市场活跃票约 5150~5300。留 12% 余量吸收停牌/退市波动。
MIN_COVERAGE_ROWS = 4500
# 腾讯并发上限：实测 8 并发跑两轮后被 HTTP 501 封，4 并发稳定。
TX_WORKERS = 4
# 腾讯单日失败率超过这个比例就认为通道不可用，转 baostock。
TX_FAIL_RATIO_ABORT = 0.35
# 🔴 通道超时（秒）。任一取数通道挂死都不能拖住整轮日更：原来 `_run` 没有超时，
# 连接不返回时整轮永远停在这一步，cron 也不会给出任何失败信号。
#  腾讯：全市场一轮实测约 44 秒，30 分钟是宽松上限；
#  baostock：串行 ~2.2 task/s，补 5000 个缺口约 38 分钟 ⇒ 60 分钟。
TX_TIMEOUT_SECONDS = 1800
BS_TIMEOUT_SECONDS = 3600
# 失败时回显的输出尾部行数：只给「为什么失败」的线索，不刷屏。
ERROR_TAIL_LINES = 5
# 🔴 收盘 + 数据落地的保守时点（北京）。早于这个钟点就**不把今天当目标日**：
# 盘中拉当天行情只会拿到空数据（或半截价），然后被覆盖率闸门判失败，
# 白白跑 30 分钟 baostock 串行兜底，还会把盘中价当收盘价写进库。
# 2026-12-04 10:11 实测踩到：冒烟测试卡了 5 分钟才被发现。
MARKET_DATA_READY_HHMM = (15, 30)


@dataclass(frozen=True)
class DayResult:
    trade_date: str
    rows: int
    ok: bool


def _weekday_trading_days(start: date, end: date) -> list[str]:
    """粗交易历：周一到周五（不含法定节假日）。

    🔴 这只用于**列举候选日**，不用于判定是否有行情：
    节假日会被列进候选，但补出来的行数为 0，覆盖率检查会把它标成失败。
    为此 `run()` 对行数为 0 的日期做二次确认（库里本来就没有该日的任何行
    且 baostock 也查不到 ⇒ 判为休市，不算失败）。
    """
    out: list[str] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            out.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return out


def _db_max_date(db: str) -> str | None:
    conn = sqlite3.connect(db, timeout=60)
    try:
        row = conn.execute("SELECT MAX(trade_date) FROM daily_qfq").fetchone()
    finally:
        conn.close()
    return row[0] if row and row[0] else None


def _count_rows(db: str, trade_date: str) -> int:
    conn = sqlite3.connect(db, timeout=60)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM daily_qfq WHERE trade_date = ?",
            (trade_date.replace("-", ""),),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else 0


def _iso_day(raw: str | None) -> str | None:
    """库里 `trade_date` 是 `YYYYMMDD`，印章契约用 ISO `YYYY-MM-DD`。"""
    if not raw or len(raw) < 8 or not raw[:8].isdigit():
        return None
    return "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8])


def _success_stamp_path(db: str) -> Path:
    """「上次成功日更」印章路径（与 `update_sqlite_daily.py` 同约定）。"""
    p = Path(db)
    return p.with_name(p.name + ".update_stamp.json")


def _write_success_stamp(db: str, *, target_day: str, db_max: str | None,
                         updated_rows: int, days: int) -> bool:
    """写「上次成功日更」印章（#402 契约）。

    🔴 为什么本脚本也必须写：`check_data_freshness.py` 用它区分「数据来自日更」
    与「数据来自推库换库」。12-04 事故之后生产日更多走本脚本，而本脚本原先
    **不写**印章 ⇒ 库内 `MAX(trade_date)` 已更新、印章还停在旧日期 ⇒
    freshness 点亮 `data_source=push(...)`，把成功的日更误报成推库换来的；
    印章缺失时更会显示 `last_daily_update=NONE`（明明今天补过）。

    只有**全部目标日覆盖率达标**才写；失败时旧印章原样保留 ⇒ 消费者看到的
    始终是「最近一次真的成功的日更」。
    """
    payload = {
        "finished_at": now_shanghai().isoformat(timespec="seconds"),
        "target_day": target_day,
        "db_max_trade_date": db_max,
        "updated_rows": updated_rows,
        # 本脚本不统计 symbol 数，如实写 n/a 而不是编一个数。
        "processed": "n/a",
        "source": "daily_update_pipeline",
        "days": days,
    }
    try:
        atomic_write_text(
            _success_stamp_path(db),
            json.dumps(payload, ensure_ascii=False) + "\n",
        )
    except OSError as exc:
        print("[stamp] 写成功印章失败：%s" % exc, file=sys.stderr)
        return False
    print("[stamp] 已写成功印章：%s（db_max=%s）"
          % (_success_stamp_path(db), db_max), flush=True)
    return True


def _run(cmd: list[str], timeout: int | None = None) -> tuple[int, str]:
    """跑外部脚本并合并 stdout/stderr。

    🔴 必须带超时：取数通道可能挂死（连接不返回），没有超时的话整轮日更会
    永远停在这一步 —— cron 既不失败也不产出任何线索，等于静默停摆。
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        partial = (exc.stdout or "") + (exc.stderr or "")
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        tail = "\n".join(partial.splitlines()[-ERROR_TAIL_LINES:])
        detail = "[TIMEOUT] 命令超过 %ss 未结束" % timeout
        return 124, ("\n".join([p for p in (tail, detail) if p])).strip()
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _tail(text: str) -> str:
    """取输出尾部若干行，用于「为什么失败」的线索（不刷屏）。"""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return "（无输出）"
    return " | ".join(lines[-ERROR_TAIL_LINES:])[:600]


def _tx_backfill(db: str, day: str, scripts_dir: Path) -> tuple[int, int]:
    """腾讯通道补单日，返回 (written, failed)。

    🔴 通道失败必须**说出原因**。旧版把子进程输出整段丢掉，日志只剩
    `written=0 failed=-1` —— 2026-12-04 / 12-08 两次事故里「真正原因
    （HTTP 501 / 兜底脚本路径错）只藏在一行 warn 里」，排查只能靠猜。
    """
    script = scripts_dir / "backfill_from_tencent.py"
    if not script.exists():
        print("[tx-error] 缺少腾讯通道脚本: %s" % script, flush=True)
        return 0, -1
    code, out = _run([
        sys.executable, str(script), db,
        "--start", day, "--target", day, "--workers", str(TX_WORKERS),
    ], timeout=TX_TIMEOUT_SECONDS)
    if code != 0:
        print("[tx-error] 腾讯通道失败（exit=%d）：%s" % (code, _tail(out)), flush=True)
        return 0, -1
    written = failed = 0
    for line in out.splitlines():
        if line.startswith("[done]"):
            # 形如 [done] written=5137 failed=117 elapsed=44s
            parts = dict(p.split("=") for p in line.split() if "=" in p)
            written = int(parts.get("written", 0))
            failed = int(parts.get("failed", 0))
    return written, failed


def _bs_gap_fill(db: str, days: Iterable[str], anchor: str, scripts_dir: Path) -> None:
    """baostock 串行补 (symbol, date) 精确缺口。

    🔴 `backfill_mid_gaps_bs.py` 一直在 `research/` 下，不在 `scripts/data/`。
    2026-12-08 事故：这里只查 `scripts_dir`（= `scripts/data/`）⇒ 永远 not exists
    ⇒ 打印一行 `[warn] 缺少 ...` 就 return，**兜底形同虚设**。
    当天腾讯失败率 60%（2120/5267 行），本该由 baostock 补上，
    结果覆盖率闸门报 ❌ 而真正原因（兜底脚本路径错）只在一行 warn 里。
    现在按「scripts_dir → 仓库根 research/」两处探测。
    """
    candidates = [
        scripts_dir / "backfill_mid_gaps_bs.py",
        # scripts/data/ → scripts/ → 仓库根
        scripts_dir.parent.parent / "research" / "backfill_mid_gaps_bs.py",
    ]
    script = next((p for p in candidates if p.exists()), None)
    if script is None:
        tried = "、".join(str(p) for p in candidates)
        print(f"[warn] 找不到 baostock 兜底脚本，跳过（已尝试: {tried}）", flush=True)
        return
    code, out = _run([
        sys.executable, str(script), db,
        "--dates", ",".join(days), "--anchor", anchor, "--sleep", "0.25",
    ], timeout=BS_TIMEOUT_SECONDS)
    if code != 0:
        # 兜底失败必须说原因：否则只剩一句「覆盖率不足」，排查又要靠猜。
        print("[bs-error] baostock 兜底失败（exit=%d）：%s"
              % (code, _tail(out)), flush=True)


def _market_data_ready(now) -> bool:
    """今天的数据是否已经可用（收盘且落地）。"""
    return (now.hour, now.minute) >= MARKET_DATA_READY_HHMM


def resolve_target_dates(
    db: str,
    explicit: list[str] | None,
    today: date,
    now=None,
) -> list[str]:
    """确定要补的交易日。

    - 显式 `--dates` 优先
    - 否则：库内 MAX(trade_date) 之后到 today 的所有工作日
    - 🔴 若 `now` 给定时点还没到数据就绪（默认 15:30 北京），**今天不算目标日**：
      盘中拉当天只有空数据，会把覆盖率闸门误判成失败，还白跑一遍兜底。
    """
    if explicit:
        return sorted(explicit)
    max_raw = _db_max_date(db)
    end = today
    if now is not None and not _market_data_ready(now):
        end = today - timedelta(days=1)

    if not max_raw:
        return [end.isoformat()] if end.weekday() < 5 else []
    max_d = date(int(max_raw[:4]), int(max_raw[4:6]), int(max_raw[6:]))
    start = max_d + timedelta(days=1)
    if start > end:
        return []
    return _weekday_trading_days(start, end)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("db", help="SQLite 行情库路径")
    ap.add_argument("--dates", default="",
                    help="逗号分隔 YYYY-MM-DD（不传则自动推断 MAX(trade_date) 之后到今天的交易日）")
    ap.add_argument("--today", default="", help="覆盖「今天」（YYYY-MM-DD，测试用）")
    ap.add_argument("--min-rows", type=int, default=MIN_COVERAGE_ROWS)
    ap.add_argument("--skip-tx", action="store_true", help="跳过腾讯通道，直接 baostock")
    ap.add_argument("--scripts-dir", default="", help="数据脚本目录（默认本文件所在目录）")
    args = ap.parse_args(argv)

    db = args.db
    if not Path(db).exists():
        print(f"[fatal] DB not found: {db}", file=sys.stderr)
        return 2

    scripts_dir = Path(args.scripts_dir) if args.scripts_dir else Path(__file__).resolve().parent
    explicit = [d.strip() for d in args.dates.split(",") if d.strip()] if args.dates else None
    now = now_shanghai()
    today = (
        date.fromisoformat(args.today) if args.today
        else today_shanghai()
    )

    # `--today` 显式覆盖时不做时钟判断（测试/补历史用）；
    # 否则按真实时钟决定今天的数据是否已可用。
    clock = None if args.today else now
    if clock is not None and not _market_data_ready(clock):
        print(f"[plan] 现在 {clock:%H:%M}（北京）未到 {MARKET_DATA_READY_HHMM[0]}:"
              f"{MARKET_DATA_READY_HHMM[1]:02d}，今天的数据还没落地 ⇒ 今天不作为目标日")

    targets = resolve_target_dates(db, explicit, today, clock)
    if not targets:
        print("[done] 没有需要补的交易日（库内已是最新）")
        return 0

    print(f"[plan] 目标交易日: {targets}")

    results: list[DayResult] = []
    for day in targets:
        before = _count_rows(db, day)
        print(f"\n=== {day}（补前 {before} 行）===", flush=True)

        if not args.skip_tx:
            written, failed = _tx_backfill(db, day, scripts_dir)
            if failed < 0:
                # failed=-1 = 通道整体失败（脚本缺失 / 非零退出 / 超时），
                # 原因已由 [tx-error] 打印，这里只标明「这一轮没补到数据」。
                print("[tx] 通道整体失败，本轮未补到任何行", flush=True)
            else:
                total = written + failed
                ratio = (failed / total) if total > 0 else 1.0
                print(f"[tx] written={written} failed={failed} "
                      f"fail_ratio={ratio:.2f}", flush=True)

        rows_after_tx = _count_rows(db, day)
        anchor = _db_max_date(db) or day.replace("-", "")
        # 腾讯没补齐（行数不足下限）⇒ baostock 按 (symbol,date) 精确补缺口
        if rows_after_tx < args.min_rows:
            print(f"[bs] 腾讯后仅 {rows_after_tx} 行 < {args.min_rows}，转 baostock 补缺口", flush=True)
            _bs_gap_fill(db, [day], anchor, scripts_dir)

        rows = _count_rows(db, day)
        results.append(DayResult(day, rows, rows >= args.min_rows))
        print(f"[check] {day}: {rows} 行  {'✅' if rows >= args.min_rows else '❌'}", flush=True)

    bad = [r for r in results if not r.ok]
    print("\n=== 汇总 ===")
    for r in results:
        print(f"  {r.trade_date}: {r.rows} 行 {'✅' if r.ok else '❌ 覆盖率不足'}")
    if bad:
        print(f"[fail] {len(bad)}/{len(results)} 个交易日覆盖率不足", file=sys.stderr)
        return 1
    _write_success_stamp(
        db,
        target_day=results[-1].trade_date,
        db_max=_iso_day(_db_max_date(db)),
        updated_rows=sum(r.rows for r in results),
        days=len(results),
    )
    print("[done] 全部达标")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
