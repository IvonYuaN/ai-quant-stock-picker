#!/usr/bin/env python3
"""Fetch a bounded PIT financial sample on the compute node.

This is a controlled cache warm-up/evidence tool.  It never changes thresholds,
does not run a backtest, and refuses an unbounded symbol list.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

BaostockSource = None
DataCache = None


def _runtime_dependencies():
    global BaostockSource, DataCache
    if BaostockSource is None or DataCache is None:
        from aqsp.data.baostock_source import BaostockSource as _BaostockSource
        from aqsp.data.cache import DataCache as _DataCache

        BaostockSource = _BaostockSource
        DataCache = _DataCache
    return BaostockSource, DataCache



def _normalize_symbol(symbol: str) -> str:
    """Normalize SQLite symbols to Baostock's six digit code input."""
    value = str(symbol).strip()
    if value.startswith(("sh.", "sz.", "bj.")):
        value = value.split(".", 1)[1]
    elif "." in value:
        value = value.split(".", 1)[0]
    return value


def _symbols_from_db(path: Path, limit: int) -> list[str]:
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT ts_code FROM daily_qfq GROUP BY ts_code "
            "HAVING COUNT(*) >= 250 ORDER BY ts_code LIMIT ?",
            (limit,),
        ).fetchall()
    return [str(row[0]) for row in rows]


def run_smoke(
    *,
    db_path: Path,
    cache_path: Path,
    start_year: int,
    end_year: int,
    symbols: list[str],
) -> dict[str, object]:
    if not symbols:
        raise ValueError("symbols must not be empty")
    if len(symbols) > 50:
        raise ValueError("pit smoke refuses more than 50 symbols")
    if start_year > end_year:
        raise ValueError("start_year must be <= end_year")

    source_class, cache_class = _runtime_dependencies()
    normalized_symbols = [_normalize_symbol(symbol) for symbol in symbols]
    cache = cache_class(cache_path)
    source = source_class(cache=cache)
    frames = source.fetch_financial_pit(normalized_symbols, start_year, end_year)
    for symbol, frame in frames.items():
        cache.set_financial(symbol, frame, source="baostock")
    rows = sum(len(frame) for frame in frames.values())
    pub_dates = [
        str(value)[:10]
        for frame in frames.values()
        for value in frame.get("pubDate", []).tolist()
        if str(value).strip()
    ]
    stat_dates = [
        str(value)[:10]
        for frame in frames.values()
        for value in frame.get("statDate", []).tolist()
        if str(value).strip()
    ]
    return {
        "schema": "pit-financial-smoke-v1",
        "generated_at": datetime.fromtimestamp(time.time(), tz=timezone.utc)
        .astimezone()
        .isoformat(),
        "cache_path": str(cache_path),
        "requested_symbols": len(symbols),
        "covered_symbols": len(frames),
        "financial_rows": rows,
        "pub_date_min": min(pub_dates) if pub_dates else None,
        "pub_date_max": max(pub_dates) if pub_dates else None,
        "stat_date_min": min(stat_dates) if stat_dates else None,
        "stat_date_max": max(stat_dates) if stat_dates else None,
        "source": "baostock",
        "ready": bool(frames and rows and pub_dates and stat_dates),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-symbols", type=int, default=10)
    parser.add_argument("--symbols", default="")
    parser.add_argument("--start-year", type=int, default=2024)
    parser.add_argument("--end-year", type=int, default=2026)
    args = parser.parse_args(argv)
    if not 1 <= args.max_symbols <= 50:
        parser.error("--max-symbols must be between 1 and 50")
    symbols = [item.strip() for item in args.symbols.split(",") if item.strip()]
    if not symbols:
        symbols = _symbols_from_db(args.db, args.max_symbols)
    result = run_smoke(
        db_path=args.db,
        cache_path=args.cache,
        start_year=args.start_year,
        end_year=args.end_year,
        symbols=symbols[: args.max_symbols],
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
