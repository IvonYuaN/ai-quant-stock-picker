#!/usr/bin/env python3
"""Inspect basic PIT cache coverage while keeping the formal gate fail-closed.

The cache contains no proven disclosure availability time or historical version
lineage, and the streaming gate currently skips PIT financials.  Counts alone
cannot establish that selected symbols and the historical window are covered.
This read-only check therefore cannot declare formal PIT gate readiness.
"""

from __future__ import annotations

import argparse
from datetime import date
import importlib.util
import json
import sqlite3
from pathlib import Path
from typing import Any

# The current financial importer only writes Baostock data. New source names
# require an explicit provenance review before they can count toward coverage.
_ALLOWED_FINANCIAL_SOURCES = frozenset({"baostock"})
_GATE_REASONS = (
    "pit_disclosure_availability_unverified",
    "pit_historical_versions_unverified",
    "pit_selected_universe_and_window_unverified",
    "streaming_pit_integration_unverified",
)


def _iso_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    # DataCache serializes pandas dates as midnight timestamps. Accept that
    # exact representation without pretending it records disclosure time.
    if len(value) == 19 and value.endswith(" 00:00:00"):
        value = value[:10]
    if len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def inspect_cache(path: Path, *, min_symbols: int) -> dict[str, Any]:
    """Return basic cache coverage and separate, fail-closed gate readiness.

    ``ready`` and ``gate_ready`` refer to formal gate readiness. The legacy
    field names remain available, but ``ready`` can no longer imply success
    based solely on row counts. ``cache_coverage_ready`` is only a basic cache
    integrity and aggregate coverage observation, not a PIT proof.
    """
    if min_symbols <= 0:
        raise ValueError("min_symbols must be positive")
    coverage_reasons: list[str] = []
    gate_reasons = list(_GATE_REASONS)
    result: dict[str, Any] = {
        "schema": "pit-readiness-v2",
        "cache_path": str(path),
        "min_symbols": min_symbols,
        "cache_present": path.is_file(),
        "financial_rows": 0,
        "financial_symbols": 0,
        "valid_financial_symbols": 0,
        "invalid_financial_rows": 0,
        "source_values": [],
        "cache_coverage_ready": False,
        "cache_coverage_reasons": coverage_reasons,
        "gate_ready": False,
        "gate_reasons": gate_reasons,
        "ready": False,
        "reasons": [],
    }
    if not path.is_file():
        coverage_reasons.append("cache_missing")
    else:
        try:
            # URI escapes special path characters so '?' and '#' cannot alter
            # the read-only SQLite URI or point to a different local file.
            uri = path.resolve().as_uri() + "?mode=ro"
            with sqlite3.connect(uri, uri=True) as conn:
                table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='financials'"
                ).fetchone()
                if table is None:
                    coverage_reasons.append("financials_table_missing")
                else:
                    _inspect_rows(conn, result, coverage_reasons)
        except (OSError, sqlite3.Error, ValueError) as exc:
            coverage_reasons.append(f"cache_read_error:{type(exc).__name__}")
    result["cache_coverage_ready"] = not coverage_reasons
    result["reasons"] = coverage_reasons + gate_reasons
    return result


def _inspect_rows(
    conn: sqlite3.Connection, result: dict[str, Any], reasons: list[str]
) -> None:
    """Stream rows without loading the entire financial table into memory."""
    symbols: set[str] = set()
    valid_symbols: set[str] = set()
    sources: set[str] = set()
    invalid_kinds: set[str] = set()
    rows = 0
    invalid_rows = 0
    for symbol, pub_date, stat_date, source in conn.execute(
        "SELECT symbol, pubDate, statDate, source FROM financials"
    ):
        rows += 1
        normalized_symbol = str(symbol or "").strip()
        normalized_source = str(source or "").strip()
        if normalized_symbol:
            symbols.add(normalized_symbol)
        if normalized_source:
            sources.add(normalized_source)
        invalid: set[str] = set()
        if not normalized_symbol:
            invalid.add("financial_symbol_missing")
        if not isinstance(source, str) or source not in _ALLOWED_FINANCIAL_SOURCES:
            invalid.add("financial_source_invalid")
        published = _iso_date(pub_date)
        stated = _iso_date(stat_date)
        if published is None:
            invalid.add("financial_pub_date_invalid")
        if stated is None:
            invalid.add("financial_stat_date_invalid")
        if published and stated and stated > published:
            invalid.add("financial_dates_out_of_order")
        if invalid:
            invalid_rows += 1
            invalid_kinds.update(invalid)
        else:
            valid_symbols.add(normalized_symbol)
    result["financial_rows"] = rows
    result["financial_symbols"] = len(symbols)
    result["valid_financial_symbols"] = len(valid_symbols)
    result["invalid_financial_rows"] = invalid_rows
    result["source_values"] = sorted(sources)
    if len(valid_symbols) < result["min_symbols"]:
        reasons.append(
            f"financial_symbol_coverage:{len(valid_symbols)}<{result['min_symbols']}"
        )
    if not sources:
        reasons.append("financial_source_missing")
    reasons.extend(sorted(invalid_kinds))


def _baostock_available() -> bool:
    return importlib.util.find_spec("baostock") is not None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--min-symbols", type=int, default=3000)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--coverage-only", action="store_true",
        help="check basic cache coverage only; success does not establish gate readiness",
    )
    args = parser.parse_args(argv)
    if args.min_symbols <= 0:
        parser.error("--min-symbols must be positive")
    result = inspect_cache(args.cache, min_symbols=args.min_symbols)
    result["baostock_available"] = _baostock_available()
    result["check_scope"] = "cache_coverage" if args.coverage_only else "formal_gate"
    passed = result["cache_coverage_ready"] if args.coverage_only else result["ready"]
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"PIT {result['check_scope']}: {'READY' if passed else 'BLOCKED'} "
            f"valid_symbols={result['valid_financial_symbols']}/{args.min_symbols} "
            f"rows={result['financial_rows']} "
            f"baostock={'yes' if result['baostock_available'] else 'no'}"
        )
        reasons = result["cache_coverage_reasons"] if args.coverage_only else result["reasons"]
        for reason in reasons:
            print(f"- {reason}")
        if args.coverage_only:
            print("Basic coverage only; formal PIT gate readiness remains blocked.")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
