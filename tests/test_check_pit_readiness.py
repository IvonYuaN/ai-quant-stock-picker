from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts.monitor.check_pit_readiness import inspect_cache


def _cache(path: Path, rows: list[tuple[str, str]]) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE financials (symbol TEXT, pubDate TEXT, source TEXT)"
        )
        conn.executemany("INSERT INTO financials VALUES (?, ?, ?)", rows)
        conn.commit()


def test_inspect_cache_blocks_missing_financial_cache(tmp_path: Path) -> None:
    result = inspect_cache(tmp_path / "missing.db", min_symbols=2)
    assert result["ready"] is False
    assert result["reasons"] == ["cache_missing"]


def test_inspect_cache_blocks_empty_financial_table(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    _cache(path, [])
    result = inspect_cache(path, min_symbols=2)
    assert result["ready"] is False
    assert "financial_symbol_coverage:0<2" in result["reasons"]
    assert "financial_source_missing" in result["reasons"]


def test_inspect_cache_accepts_source_covered_financial_rows(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    _cache(path, [("600000", "2026-01-01", "baostock"), ("000001", "2026-01-01", "baostock")])
    result = inspect_cache(path, min_symbols=2)
    assert result["ready"] is True
    assert result["source_values"] == ["baostock"]
