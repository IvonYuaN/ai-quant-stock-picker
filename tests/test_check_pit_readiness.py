from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.monitor.check_pit_readiness import inspect_cache

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/monitor/check_pit_readiness.py"


def _cache(path: Path, rows: list[tuple[str, str, str]]) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE financials (symbol TEXT, pubDate TEXT, statDate TEXT, source TEXT)")
        conn.executemany(
            "INSERT INTO financials VALUES (?, ?, ?, ?)",
            [(symbol, pub, "2025-12-31", source) for symbol, pub, source in rows],
        )
        conn.commit()


def test_inspect_cache_blocks_missing_financial_cache(tmp_path: Path) -> None:
    result = inspect_cache(tmp_path / "missing.db", min_symbols=2)
    assert result["ready"] is False
    assert result["cache_coverage_ready"] is False
    assert "cache_missing" in result["reasons"]
    assert "cache_missing" in result["cache_coverage_reasons"]


def test_inspect_cache_blocks_empty_financial_table(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    _cache(path, [])
    result = inspect_cache(path, min_symbols=2)
    assert result["ready"] is False
    assert result["cache_coverage_ready"] is False
    assert "financial_symbol_coverage:0<2" in result["cache_coverage_reasons"]
    assert "financial_source_missing" in result["cache_coverage_reasons"]


def test_inspect_cache_does_not_treat_row_counts_as_gate_evidence(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    _cache(path, [("600000", "2026-01-01", "baostock"), ("000001", "2026-01-01", "baostock")])
    result = inspect_cache(path, min_symbols=2)
    assert result["cache_coverage_ready"] is True
    assert result["source_values"] == ["baostock"]
    assert result["ready"] is False
    assert result["gate_ready"] is False
    assert "pit_disclosure_availability_unverified" in result["gate_reasons"]
    assert "pit_historical_versions_unverified" in result["gate_reasons"]
    assert "pit_selected_universe_and_window_unverified" in result["gate_reasons"]
    assert "streaming_pit_integration_unverified" in result["gate_reasons"]


def test_cache_coverage_accepts_pandas_midnight_dates(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE financials (symbol TEXT, pubDate TEXT, statDate TEXT, source TEXT)")
        conn.execute(
            "INSERT INTO financials VALUES (?, ?, ?, ?)",
            ("600000", "2026-01-01 00:00:00", "2025-12-31 00:00:00", "baostock"),
        )
    result = inspect_cache(path, min_symbols=1)
    assert result["cache_coverage_ready"] is True
    assert result["gate_ready"] is False


def test_cli_coverage_success_requires_explicit_opt_in(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    _cache(path, [("600000", "2026-01-01", "baostock")])
    command = [sys.executable, str(SCRIPT), str(path), "--min-symbols", "1", "--json"]
    gate = subprocess.run(command, capture_output=True, text=True, check=False)
    basic = subprocess.run(command + ["--coverage-only"], capture_output=True, text=True, check=False)
    assert gate.returncode == 2
    assert json.loads(gate.stdout)["ready"] is False
    assert basic.returncode == 0
    payload = json.loads(basic.stdout)
    assert payload["cache_coverage_ready"] is True
    assert payload["ready"] is False
    assert payload["check_scope"] == "cache_coverage"


def test_cli_coverage_only_fails_when_cache_is_absent(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path / "absent.db"), "--coverage-only", "--json"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["cache_coverage_ready"] is False


@pytest.mark.parametrize(
    ("pub", "stat", "source", "reason"),
    [
        ("2026-01-01", "2025-12-31", "", "financial_source_invalid"),
        ("2026-01-01", "2025-12-31", "   ", "financial_source_invalid"),
        ("2026-01-01", "2025-12-31", " baostock ", "financial_source_invalid"),
        ("2026-01-01", "2025-12-31", "baostock'; DROP TABLE financials;--", "financial_source_invalid"),
        ("2026-02-30", "2025-12-31", "baostock", "financial_pub_date_invalid"),
        ("2026-01-01", "2025-13-01", "baostock", "financial_stat_date_invalid"),
        ("2025-12-30", "2025-12-31", "baostock", "financial_dates_out_of_order"),
    ],
)
def test_inspect_cache_rejects_invalid_rows_when_coverage_is_counted(
    tmp_path: Path, pub: str, stat: str, source: str, reason: str
) -> None:
    path = tmp_path / "cache.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE financials (symbol TEXT, pubDate TEXT, statDate TEXT, source TEXT)")
        conn.execute("INSERT INTO financials VALUES (?, ?, ?, ?)", ("600000", pub, stat, source))
    result = inspect_cache(path, min_symbols=1)
    assert result["cache_coverage_ready"] is False
    assert result["valid_financial_symbols"] == 0
    assert result["invalid_financial_rows"] == 1
    assert reason in result["cache_coverage_reasons"]


def test_inspect_cache_blocks_when_column_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE financials (symbol TEXT)")
    result = inspect_cache(path, min_symbols=1)
    assert result["cache_coverage_ready"] is False
    assert "cache_read_error:OperationalError" in result["cache_coverage_reasons"]


@pytest.mark.parametrize("minimum", [0, -1])
def test_inspect_cache_rejects_nonpositive_minimum(tmp_path: Path, minimum: int) -> None:
    with pytest.raises(ValueError, match="min_symbols must be positive"):
        inspect_cache(tmp_path / "cache.db", min_symbols=minimum)
