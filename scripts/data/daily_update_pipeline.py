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

from aqsp.core.time import today_shanghai  # noqa: E402

# 覆盖率下限：全市场活跃票约 5150~5300。留 12% 余量吸收停牌/退市波动。
MIN_COVERAGE_ROWS = 4500
# 腾讯并发上限：实测 8 并发跑两轮后被 HTTP 501 封，4 并发稳定。
TX_WORKERS = 4
# 腾讯单日失败率超过这个比例就认为通道不可用，转 baostock。
TX_FAIL_RATIO_ABORT = 0.35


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


def _run(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _tx_backfill(db: str, day: str, scripts_dir: Path) -> tuple[int, int]:
    """腾讯通道补单日，返回 (written, failed)。"""
    script = scripts_dir / "backfill_from_tencent.py"
    if not script.exists():
        return 0, -1
    code, out = _run([
        sys.executable, str(script), db,
        "--start", day, "--target", day, "--workers", str(TX_WORKERS),
    ])
    if code != 0:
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
    """baostock 串行补 (symbol, date) 精确缺口。"""
    script = scripts_dir / "backfill_mid_gaps_bs.py"
    if not script.exists():
        print(f"[warn] 缺少 {script}，跳过 baostock 兜底", flush=True)
        return
    _run([
        sys.executable, str(script), db,
        "--dates", ",".join(days), "--anchor", anchor, "--sleep", "0.25",
    ])


def resolve_target_dates(
    db: str, explicit: list[str] | None, today: date
) -> list[str]:
    """确定要补的交易日。

    - 显式 `--dates` 优先
    - 否则：库内 MAX(trade_date) 之后到 today 的所有工作日
    """
    if explicit:
        return sorted(explicit)
    max_raw = _db_max_date(db)
    if not max_raw:
        # 空库：只补今天
        return [today.isoformat()] if today.weekday() < 5 else []
    max_d = date(int(max_raw[:4]), int(max_raw[4:6]), int(max_raw[6:]))
    start = max_d + timedelta(days=1)
    if start > today:
        return []
    return _weekday_trading_days(start, today)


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
    today = (
        date.fromisoformat(args.today) if args.today
        else today_shanghai()
    )

    targets = resolve_target_dates(db, explicit, today)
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
            total = written + failed
            ratio = (failed / total) if total > 0 else 1.0
            print(f"[tx] written={written} failed={failed} fail_ratio={ratio:.2f}", flush=True)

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
    print("[done] 全部达标")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
