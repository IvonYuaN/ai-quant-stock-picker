#!/usr/bin/env python3
"""Check whether cached PIT financial evidence is sufficient for a gate run.

The check is intentionally read-only and never logs in to or fetches from a
remote data source.  A present baostock package is only a capability signal;
the recommendation gate requires actual cached financial rows.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
from pathlib import Path
from typing import Any


def inspect_cache(path: Path, *, min_symbols: int) -> dict[str, Any]:
    """Return a structured PIT readiness result without mutating ``path``."""
    result: dict[str, Any] = {
        "schema": "pit-readiness-v1",
        "cache_path": str(path),
        "min_symbols": min_symbols,
        "cache_present": path.is_file(),
        "financial_rows": 0,
        "financial_symbols": 0,
        "source_values": [],
        "ready": False,
        "reasons": [],
    }
    reasons: list[str] = result["reasons"]
    if not path.is_file():
        reasons.append("cache_missing")
        return result
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='financials'"
            ).fetchone()
            if table is None:
                reasons.append("financials_table_missing")
                return result
            rows, symbols = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT symbol) FROM financials"
            ).fetchone()
            sources = conn.execute(
                "SELECT DISTINCT source FROM financials "
                "WHERE source IS NOT NULL AND TRIM(source) <> '' ORDER BY source"
            ).fetchall()
    except (OSError, sqlite3.Error) as exc:
        reasons.append(f"cache_read_error:{type(exc).__name__}")
        return result

    result["financial_rows"] = int(rows or 0)
    result["financial_symbols"] = int(symbols or 0)
    result["source_values"] = [str(row[0]) for row in sources]
    if result["financial_symbols"] < min_symbols:
        reasons.append(
            f"financial_symbol_coverage:{result['financial_symbols']}<{min_symbols}"
        )
    if not result["source_values"]:
        reasons.append("financial_source_missing")
    result["ready"] = not reasons
    return result


def _baostock_available() -> bool:
    return importlib.util.find_spec("baostock") is not None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--min-symbols", type=int, default=3000)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.min_symbols <= 0:
        parser.error("--min-symbols must be positive")
    result = inspect_cache(args.cache, min_symbols=args.min_symbols)
    result["baostock_available"] = _baostock_available()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"PIT readiness: {'READY' if result['ready'] else 'BLOCKED'} "
            f"symbols={result['financial_symbols']}/{args.min_symbols} "
            f"rows={result['financial_rows']} "
            f"baostock={'yes' if result['baostock_available'] else 'no'}"
        )
        for reason in result["reasons"]:
            print(f"- {reason}")
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
