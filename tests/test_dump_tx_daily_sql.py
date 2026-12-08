"""`dump_tx_daily_sql.py` 的导出格式守卫。

## 为什么需要这个

这个脚本把「抓取」和「落库」拆到两台机器：prod 抓（网络通）→ 输出 SQL →
runner 导入（腾讯被 WAF 拦）。中间产物是**纯文本**，格式错位不会被任何
环节发现 —— SQL 语法合法、导入成功、行数对得上，只有列值错了。

第一版就踩了：`"...{},NULL,NULL,NULL,NULL,{!r}".format(*row)` 里
4 个字面 `NULL` 不消耗参数，最后一个 `{!r}` 拿到的是 row 的第 8 个元素
（`None`），于是 `close` 列被静默写成 NULL。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "data" / "dump_tx_daily_sql.py"

# runner 上 daily_qfq 的真实 DDL（用于验证导出的 SQL 能否真的导进去）
DDL = """
CREATE TABLE daily_qfq (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL, high REAL, low REAL,
    close_qfq REAL, volume INTEGER, amount REAL,
    open_qfq REAL, high_qfq REAL, low_qfq REAL, close REAL,
    UNIQUE(ts_code, trade_date)
)
"""


def _run_dump(tmp_path: Path, rows: list[list[str]]) -> str:
    """注入假的 fetch_range，跑 main()，返回生成的 SQL。"""
    sys.path.insert(0, str(SCRIPT.parent))
    import dump_tx_daily_sql as dump

    symbols = tmp_path / "symbols.txt"
    symbols.write_text("000001.SZ\n", encoding="utf-8")

    dump.fetch_range = lambda sym, start, end: rows  # type: ignore[assignment]

    out = tmp_path / "out.sql"
    with out.open("w", encoding="utf-8") as fh:
        orig = sys.stdout
        sys.stdout = fh
        try:
            code = dump.main(["--date", "2026-12-08", "--symbols-from", str(symbols)])
        finally:
            sys.stdout = orig
    assert code == 0
    return out.read_text(encoding="utf-8")


def test_close_column_is_written_not_null(tmp_path) -> None:
    """🔴 `close` 必须写真实值，不能被格式串错位成 NULL。"""
    sql = _run_dump(
        tmp_path,
        [["2026-12-08", "12.160", "12.190", "12.350", "12.080", "1408085.000"]],
    )

    # 直接在真 sqlite 里执行，验证列值
    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript(DDL)
    conn.executescript(sql)
    conn.commit()

    row = conn.execute(
        "SELECT ts_code, trade_date, open, high, low, close_qfq, volume, close "
        "FROM daily_qfq"
    ).fetchone()
    conn.close()

    assert row is not None, "导出的 SQL 一行都没插进去"
    ts_code, trade_date, open_, high, low, close_qfq, volume, close = row
    assert ts_code == "000001.SZ"
    assert trade_date == "20261208"
    assert open_ == pytest.approx(12.16)
    assert high == pytest.approx(12.35)
    assert low == pytest.approx(12.08)
    assert close_qfq == pytest.approx(12.19)
    assert volume == 140808500  # 主板 ×100
    assert close is not None, "🔴 close 列被写成 NULL —— 格式串错位的典型症状"
    assert close == pytest.approx(12.19)


def test_star_board_volume_not_scaled(tmp_path) -> None:
    """科创板 volume 已是「股」，不能再 ×100。"""
    sys.path.insert(0, str(SCRIPT.parent))
    import dump_tx_daily_sql as dump

    row = dump._parse_bar(
        ["2026-12-08", "8.00", "8.50", "8.80", "7.90", "8630559.000"],
        "688001.SH",
        "20261208",
    )

    assert row is not None
    assert row[6] == 8630559, "科创板 volume 不该 ×100"


def test_bar_for_other_date_is_skipped(tmp_path) -> None:
    """腾讯返回的窗口里可能夹带别的日期，只保留目标日。"""
    sys.path.insert(0, str(SCRIPT.parent))
    import dump_tx_daily_sql as dump

    assert dump._parse_bar(
        ["2026-12-07", "12.15", "12.18", "12.22", "12.02", "1234706.000"],
        "000001.SZ",
        "20261208",
    ) is None


def test_malformed_bar_does_not_crash(tmp_path) -> None:
    """字段缺失/非数值时返回 None，不能让整批中断。"""
    sys.path.insert(0, str(SCRIPT.parent))
    import dump_tx_daily_sql as dump

    assert dump._parse_bar(["2026-12-08", "x"], "000001.SZ", "20261208") is None
    assert dump._parse_bar(["2026-12-08", "1", "2", "3", "4", "bad"],
                           "000001.SZ", "20261208") is None
