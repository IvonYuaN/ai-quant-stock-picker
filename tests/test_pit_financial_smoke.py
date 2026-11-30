from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from scripts.runner import pit_financial_smoke


def test_symbols_from_db_is_bounded_and_read_only(tmp_path: Path) -> None:
    path = tmp_path / "raw.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE daily_qfq (ts_code TEXT, trade_date TEXT)")
        conn.executemany(
            "INSERT INTO daily_qfq VALUES (?, ?)",
            [("000001", str(i)) for i in range(250)]
            + [("600000", str(i)) for i in range(250)],
        )
        conn.commit()
    assert pit_financial_smoke._symbols_from_db(path, 1) == ["000001"]


def test_normalize_symbol_strips_sqlite_exchange_suffix() -> None:
    assert pit_financial_smoke._normalize_symbol("000001.SZ") == "000001"
    assert pit_financial_smoke._normalize_symbol("sh.600000") == "600000"


def test_run_smoke_writes_pit_rows_through_existing_cache(monkeypatch, tmp_path: Path) -> None:
    class FakeCache:
        def __init__(self, db_path):
            self.db_path = db_path
            self.saved = []

        def set_financial(self, symbol, frame, source):
            self.saved.append((symbol, frame, source))

    class FakeSource:
        def __init__(self, cache):
            assert cache.db_path == tmp_path / "cache.db"

        def fetch_financial_pit(self, symbols, start_year, end_year):
            assert symbols == ["000001"]
            return {
                "000001": pd.DataFrame(
                    {
                        "pubDate": ["2026-04-17"],
                        "statDate": ["2025-12-31"],
                    }
                )
            }

    monkeypatch.setattr(pit_financial_smoke, "BaostockSource", FakeSource)
    monkeypatch.setattr(pit_financial_smoke, "DataCache", FakeCache)
    result = pit_financial_smoke.run_smoke(
        db_path=tmp_path / "raw.db",
        cache_path=tmp_path / "cache.db",
        start_year=2025,
        end_year=2026,
        symbols=["000001"],
    )
    assert result["ready"] is True
    assert result["covered_symbols"] == 1
    assert result["financial_rows"] == 1


def test_run_smoke_rejects_unbounded_symbol_list(tmp_path: Path) -> None:
    try:
        pit_financial_smoke.run_smoke(
            db_path=tmp_path / "raw.db",
            cache_path=tmp_path / "cache.db",
            start_year=2025,
            end_year=2026,
            symbols=[str(i) for i in range(51)],
        )
    except ValueError as exc:
        assert "50" in str(exc)
    else:
        raise AssertionError("expected bounded PIT smoke guard")
