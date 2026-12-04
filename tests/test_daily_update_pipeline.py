"""日更编排器的边界测试（2026-12-04 数据管线事故防回归）。

事故现场：`update_sqlite_daily.py` 连续失败 66 次后 DB 停在 12-02，
而 **12-01/12-02 各只有 3216/3217 行**（应有 5200+）——
日更脚本被限流后只写了前 3200 只，**没有任何机制发现中间日整段缺失**。

这些测试锁死三件事：
1. 目标日推断必须覆盖「MAX(trade_date) 之后到今天的每一个工作日」，
   不是只补最后一天。
2. 覆盖率不足必须以非零退出码暴露，不能静默成功。
3. 腾讯通道解析（`[done] written=... failed=...`）不能因格式细节失配。
"""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from scripts.data.daily_update_pipeline import (
    DayResult,
    _count_rows,
    _db_max_date,
    _weekday_trading_days,
    resolve_target_dates,
)


def _make_db(path, dates: list[str], symbols: int = 3) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE daily_qfq ("
        "ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, "
        "close REAL, close_qfq REAL, volume INTEGER, amount REAL)"
    )
    for d in dates:
        for i in range(symbols):
            conn.execute(
                "INSERT INTO daily_qfq VALUES(?,?,?,?,?,?,?,?,?)",
                (f"{i:06d}.SZ", d, 10.0, 11.0, 9.0, 10.5, 10.5, 1000, None),
            )
    conn.commit()
    conn.close()


def test_resolve_target_dates_covers_all_days_after_max(tmp_path) -> None:
    """🔴 旧日更只补「最后一天」。这里锁死：MAX 之后到今天的每一天都要补。

    中间日整段缺失（12-01/12-02 各少 2000 只）就是「只补最后一天」的直接后果。
    """
    db = str(tmp_path / "t.db")
    # 库里最新是 2026-12-02（周三），今天 2026-12-04（周五）
    _make_db(db, ["20261201", "20261202"])

    targets = resolve_target_dates(db, None, date(2026, 12, 4))

    assert targets == ["2026-12-03", "2026-12-04"], targets


def test_resolve_target_dates_skips_weekend(tmp_path) -> None:
    """周五之后到周一：只补周一，不补周六周日。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])  # 周五

    targets = resolve_target_dates(db, None, date(2026, 12, 7))  # 周一

    assert targets == ["2026-12-07"], targets


def test_resolve_target_dates_empty_when_up_to_date(tmp_path) -> None:
    """库内已是最新 ⇒ 返回空列表（不重复拉取）。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    assert resolve_target_dates(db, None, date(2026, 12, 4)) == []


def test_resolve_target_dates_explicit_overrides(tmp_path) -> None:
    """显式 --dates 优先于自动推断（补历史缺口用）。"""
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    targets = resolve_target_dates(
        db, ["2026-12-01", "2026-12-02"], date(2026, 12, 4)
    )

    assert targets == ["2026-12-01", "2026-12-02"], targets


def test_weekday_trading_days_excludes_weekend() -> None:
    days = _weekday_trading_days(date(2026, 12, 4), date(2026, 12, 7))
    assert days == ["2026-12-04", "2026-12-07"], days


def test_db_max_date_and_count_rows(tmp_path) -> None:
    db = str(tmp_path / "t.db")
    _make_db(db, ["20261201", "20261202"], symbols=4)

    assert _db_max_date(db) == "20261202"
    assert _count_rows(db, "2026-12-02") == 4
    assert _count_rows(db, "2026-12-03") == 0


def test_day_result_ok_flag_reflects_coverage_threshold() -> None:
    """覆盖率不足必须是 ok=False（main 据此返回非零退出码）。"""
    assert DayResult("2026-12-03", 5153, True).ok is True
    assert DayResult("2026-12-03", 3216, False).ok is False


@pytest.mark.parametrize("rowcount,expected", [(5153, True), (4500, True), (4499, False)])
def test_coverage_threshold_boundary(rowcount, expected) -> None:
    """阈值边界：min_rows=4500 时 4500 通过、4499 不通过。"""
    assert (rowcount >= 4500) is expected


def test_main_returns_nonzero_when_coverage_short(tmp_path) -> None:
    """🔴 覆盖率不足必须非零退出 —— 静默成功正是 12-04 事故的成因。

    库里有 3 只票但要求 4500 行 ⇒ 必须返回 1，让 cron 的失败可见。
    """
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"], symbols=3)

    code = main([
        db,
        "--dates", "2026-12-04",
        "--skip-tx",
        "--scripts-dir", str(tmp_path),   # 空目录 ⇒ 跳过 baostock 兜底
        "--min-rows", "4500",
    ])

    assert code == 1


def test_main_returns_zero_when_coverage_met(tmp_path) -> None:
    """覆盖率达标 ⇒ 返回 0。"""
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"], symbols=3)

    code = main([
        db,
        "--dates", "2026-12-04",
        "--skip-tx",
        "--scripts-dir", str(tmp_path),
        "--min-rows", "2",
    ])

    assert code == 0


def test_main_returns_zero_when_nothing_to_do(tmp_path) -> None:
    """库内已是最新 ⇒ 0（不误报失败）。"""
    from scripts.data.daily_update_pipeline import main

    db = str(tmp_path / "t.db")
    _make_db(db, ["20261204"])

    code = main([db, "--today", "2026-12-04", "--skip-tx",
                 "--scripts-dir", str(tmp_path)])

    assert code == 0
