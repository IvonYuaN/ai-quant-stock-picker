#!/usr/bin/env python3
"""Refresh variant_results.json from the private market SQLite database.

This bridges the production ``daily_qfq`` market DB into the raw OHLCV schema
used by ``run_variant_suite.py``.  It is deliberately a runtime script: no
private market rows are written back to GitHub. Bounded refreshes rotate a
balanced main-board/ChiNext cohort while current research candidates are forced in.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import signal
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator

import pandas as pd

from aqsp.core.time import now_shanghai
from aqsp.utils.jsonl_io import atomic_write_text

try:
    from check_variant_results import validate_variant_payload
except ModuleNotFoundError:
    from scripts.check_variant_results import validate_variant_payload
try:
    from run_variant_suite import (
        EVOLUTION_COOLDOWN_CALENDAR_DAYS,
        VariantProfile,
        assign_variant_lifecycle,
        diversity_ranked_variants,
        generate_variant_profiles,
        load_frames,
        run_suite,
    )
except ModuleNotFoundError:
    from scripts.run_variant_suite import (
        EVOLUTION_COOLDOWN_CALENDAR_DAYS,
        VariantProfile,
        assign_variant_lifecycle,
        diversity_ranked_variants,
        generate_variant_profiles,
        load_frames,
        run_suite,
    )

CODE_PREFIXES = ("000", "001", "002", "003", "300", "600", "601", "603", "605")
EXCLUDED_NAME_MARKERS = ("ST", "*ST", "退", "PT")
DEFAULT_LOOKBACK_CALENDAR_DAYS = 180
DEFAULT_MAX_SYMBOLS = 300
DEFAULT_MAX_FILLS_PER_VARIANT = 24
DEFAULT_MAX_RUNTIME_SECONDS = 600
DEFAULT_LOCK_WAIT_SECONDS = 0.0
DEFAULT_PROFILE_BATCH_SIZE = 6
STAGING_SCHEMA_VERSION = "variant-suite-stage-v1"
MIN_LATEST_DATE_SYMBOLS = 600
SQL_CHUNK_SIZE = 80
REQUIRED_MARKET_TABLES = frozenset({"stocks", "daily_qfq"})
VARIANT_REFRESH_STATUS_SCHEMA_VERSION = "variant-refresh-status-v1"
# 与 `scripts/analysis/write_home_snapshot.py::_variant_refresh_status_error` 的
# allowed 集合保持同一套取值：**写入端能产出的状态，展示端必须都能解释**。
# 2026-11-26 之前 `--status-only` 只允许 `waiting`，于是分段超时被杀时无处落
# `timed_out`，状态文件就一直挂着上一次的 `completed` —— 页面替一次失败的刷新
# 背书（与 #684「写读各认一个根」同属假成功）。
REFRESH_STATUS_CHOICES = (
    "waiting",
    "staged",
    "completed",
    "timed_out",
    "skipped_lock",
    "rejected",
    "failed",
)


class VariantRefreshTimeout(TimeoutError):
    """Raised when the refresh exceeds its configured runtime budget."""


class VariantRefreshLocked(RuntimeError):
    """Raised when another bounded variant refresh owns the runtime lock."""


class VariantRefreshTerminated(BaseException):
    """外层 SIGTERM 中止；继承 BaseException 以绕过业务 except Exception，仍执行 finally。"""


def validate_market_db(db_path: Path) -> None:
    """Reject an empty or incompatible market database before any heavy work.

    This runs in the bounded variant hot path.  A full ``quick_check`` scans
    the whole market database and can consume the entire runtime budget on a
    small server, so integrity scanning belongs to offline maintenance rather
    than this constant-time schema preflight.
    """
    if not db_path.is_file() or db_path.stat().st_size <= 0:
        raise ValueError(f"变体市场库不可用或为空: {db_path}")
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
    except sqlite3.Error as exc:
        raise ValueError(f"变体市场库无法读取: {db_path}: {exc}") from exc
    missing = REQUIRED_MARKET_TABLES - tables
    if missing:
        raise ValueError("变体市场库缺少必要表: " + ", ".join(sorted(missing)))


def write_variant_refresh_status(
    path: Path,
    *,
    status: str,
    message: str,
    **details: object,
) -> None:
    """Persist a bounded runtime status without publishing an incomplete artifact."""
    payload = {
        "schema_version": VARIANT_REFRESH_STATUS_SCHEMA_VERSION,
        "generated_at": now_shanghai().isoformat(timespec="seconds"),
        "status": status,
        "message": message[:500],
        **{key: value for key, value in details.items() if value not in (None, "")},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        )
    except OSError:
        # Status reporting must not turn a valid isolated experiment into a failure.
        return


@dataclass(frozen=True)
class MarketSymbol:
    ts_code: str
    symbol: str
    name: str
    group: str


@dataclass(frozen=True)
class VariantUniverseBatch:
    symbols: tuple[MarketSymbol, ...]
    universe_version: str
    universe_count: int
    offset: int
    cycle_id: int

    @property
    def coverage_pct(self) -> float:
        if self.universe_count <= 0:
            return 0.0
        return round(min(1.0, len(self.symbols) / self.universe_count), 6)


def normalize_trade_date(value: str) -> str:
    raw = str(value).strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return raw[:10]


def compact_trade_date(value: str) -> str:
    return normalize_trade_date(value).replace("-", "")


def symbol_group(symbol: str) -> str:
    if symbol.startswith("300"):
        return "创业板"
    if symbol.startswith(("600", "601", "603", "605")):
        return "沪市主板"
    return "深市主板"


def is_supported_symbol(ts_code: str, name: str) -> bool:
    symbol = ts_code.split(".", 1)[0]
    if not ts_code.endswith((".SZ", ".SH")):
        return False
    if not symbol.startswith(CODE_PREFIXES):
        return False
    upper_name = str(name).upper()
    return not any(marker in upper_name for marker in EXCLUDED_NAME_MARKERS)


def load_supported_symbols(db_path: Path) -> tuple[MarketSymbol, ...]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT ts_code, name FROM stocks ORDER BY ts_code"
        ).fetchall()
    symbols = [
        MarketSymbol(
            str(ts_code),
            str(ts_code).split(".", 1)[0],
            str(name),
            symbol_group(str(ts_code).split(".", 1)[0]),
        )
        for ts_code, name in rows
        if is_supported_symbol(str(ts_code), str(name))
    ]
    return tuple(symbols)


def balanced_symbols(
    symbols: tuple[MarketSymbol, ...], max_symbols: int
) -> tuple[MarketSymbol, ...]:
    ordered = _interleaved_symbols(symbols)
    if max_symbols <= 0 or len(ordered) <= max_symbols:
        return ordered
    return ordered[:max_symbols]


def _interleaved_symbols(
    symbols: tuple[MarketSymbol, ...],
) -> tuple[MarketSymbol, ...]:
    buckets: dict[str, list[MarketSymbol]] = {
        "深市主板": [],
        "创业板": [],
        "沪市主板": [],
    }
    for item in symbols:
        buckets.setdefault(item.group, []).append(item)
    picked: list[MarketSymbol] = []
    while any(buckets.values()):
        for key in ("深市主板", "创业板", "沪市主板"):
            bucket = buckets.get(key) or []
            if bucket:
                picked.append(bucket.pop(0))
    return tuple(picked)


def select_variant_batch(
    symbols: tuple[MarketSymbol, ...],
    max_symbols: int,
    cursor_path: Path,
) -> VariantUniverseBatch:
    ordered = _interleaved_symbols(symbols)
    if not ordered:
        raise ValueError("变体刷新股票池为空")
    universe_version = _market_symbols_version(ordered)
    state = _read_variant_cursor(cursor_path)
    if state.get("universe_version") != universe_version or int(
        state.get("universe_count") or 0
    ) != len(ordered):
        offset = 0
        cycle_id = 1
    else:
        # Keep the experiment cohort stable across refreshes so generations are
        # comparable. Current candidates are injected separately below.
        offset = int(state.get("last_offset", state.get("next_offset", 0)) or 0)
        offset %= len(ordered)
        cycle_id = int(state.get("cycle_id") or 1)
    batch_size = (
        len(ordered) if max_symbols <= 0 else min(max_symbols, len(ordered) - offset)
    )
    return VariantUniverseBatch(
        symbols=ordered[offset : offset + batch_size],
        universe_version=universe_version,
        universe_count=len(ordered),
        offset=offset,
        cycle_id=cycle_id,
    )


def load_focus_cohort(path: Path | None) -> tuple[dict[str, object], ...]:
    """Read today's candidate and debate links from the bounded home snapshot."""
    if path is None:
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    candidates = payload.get("candidates") if isinstance(payload, dict) else None
    debates = payload.get("debates") if isinstance(payload, dict) else None
    if not isinstance(candidates, list):
        return ()
    debates_by_symbol = {
        str(item.get("symbol") or ""): item
        for item in debates or ()
        if isinstance(item, dict)
    }
    cohort: list[dict[str, object]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        symbol = str(candidate.get("symbol") or "").strip()
        if not symbol:
            continue
        debate = debates_by_symbol.get(symbol, {})
        cohort.append(
            {
                "symbol": symbol,
                "display_name": str(candidate.get("display_name") or symbol),
                "strategies": list(candidate.get("strategies") or ()),
                "discussion_conclusion": str(debate.get("conclusion") or ""),
                "risk_gate": str(debate.get("primary_risk_gate") or ""),
                "next_trigger": str(debate.get("next_trigger") or ""),
            }
        )
    return tuple(cohort)


def prioritize_focus_symbols(
    batch: tuple[MarketSymbol, ...],
    eligible: tuple[MarketSymbol, ...],
    focus_cohort: tuple[dict[str, object], ...],
) -> tuple[MarketSymbol, ...]:
    """Guarantee current discussed candidates enter the bounded experiment batch."""
    if not focus_cohort:
        return batch
    by_symbol = {item.symbol: item for item in eligible}
    priority = [
        by_symbol[symbol]
        for symbol in (str(item.get("symbol") or "") for item in focus_cohort)
        if symbol in by_symbol
    ]
    seen = {item.symbol for item in priority}
    combined = [*priority, *(item for item in batch if item.symbol not in seen)]
    return tuple(combined[: len(batch)])


def attach_discussion_links(
    payload: dict[str, object], focus_cohort: tuple[dict[str, object], ...]
) -> None:
    strategy_modes = {
        "ma_pullback": {"pullback", "volume_dry_pullback"},
        "low_vol_trend": {"low_vol", "trend", "defensive_range"},
        "n_rebound": {"reversion", "kdj_rebound"},
        "rps_momentum": {"relative_strength", "trend"},
        "volume_breakout": {"volume_breakout", "breakout"},
    }
    payload["focus_cohort"] = list(focus_cohort)
    variants = payload.get("variants")
    if not isinstance(variants, list):
        return
    for variant in variants:
        if not isinstance(variant, dict) or not isinstance(
            variant.get("strategy"), dict
        ):
            continue
        mode = str(variant["strategy"].get("mode") or "")
        variant["discussion_links"] = [
            item
            for item in focus_cohort
            if any(
                mode in strategy_modes.get(str(strategy), set())
                for strategy in item.get("strategies", ())
            )
        ]


def commit_variant_batch(cursor_path: Path, batch: VariantUniverseBatch) -> None:
    next_offset = batch.offset + len(batch.symbols)
    cycle_id = batch.cycle_id
    if next_offset >= batch.universe_count:
        next_offset = 0
        cycle_id += 1
    payload = {
        "universe_version": batch.universe_version,
        "universe_count": batch.universe_count,
        "batch_size": len(batch.symbols),
        "next_offset": next_offset,
        "cycle_id": cycle_id,
        "last_offset": batch.offset,
        "coverage_pct": batch.coverage_pct,
    }
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        cursor_path, json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
    )


def _read_variant_cursor(cursor_path: Path) -> dict[str, object]:
    try:
        payload = json.loads(cursor_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _market_symbols_version(symbols: tuple[MarketSymbol, ...]) -> str:
    digest = hashlib.sha256(
        "\n".join(item.ts_code for item in symbols).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest}"


def latest_trade_date(db_path: Path, symbols: tuple[MarketSymbol, ...]) -> str:
    """Return the newest date with a usable cross-section for publication.

    ``daily_qfq`` is indexed by ``(ts_code, trade_date)``.  Looking only at
    each symbol's newest row lets a partial importer advance the whole suite
    to a date that contains too few symbols.  Read a bounded recent history
    per probe through that index and require enough concurrent symbols for the
    600-symbol experiment batch.
    """
    coverage: dict[str, set[str]] = {}
    required_symbols = min(MIN_LATEST_DATE_SYMBOLS, len(symbols))
    with sqlite3.connect(db_path) as conn:
        for item in symbols:
            rows = conn.execute(
                """
                SELECT trade_date
                FROM daily_qfq
                WHERE ts_code = ?
                ORDER BY trade_date DESC
                LIMIT 16
                """,
                (item.ts_code,),
            ).fetchall()
            for (raw_date,) in rows:
                if raw_date:
                    normalized = normalize_trade_date(str(raw_date))
                    coverage.setdefault(normalized, set()).add(item.ts_code)
    eligible_dates = [
        candidate
        for candidate, present_symbols in coverage.items()
        if len(present_symbols) >= required_symbols
    ]
    if not eligible_dates:
        raise ValueError("daily_qfq 没有交易日期")
    return max(eligible_dates)


def symbols_with_data_at_date(
    db_path: Path, symbols: tuple[MarketSymbol, ...], end: str
) -> tuple[MarketSymbol, ...]:
    """Keep only symbols present on the selected cross-section date."""
    end_raw = compact_trade_date(end)
    available: set[str] = set()
    with sqlite3.connect(db_path) as conn:
        for chunk in _chunks(tuple(item.ts_code for item in symbols), SQL_CHUNK_SIZE):
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT DISTINCT ts_code FROM daily_qfq WHERE trade_date = ? AND ts_code IN ({placeholders})",
                (end_raw, *chunk),
            ).fetchall()
            available.update(str(row[0]) for row in rows)
    return tuple(item for item in symbols if item.ts_code in available)


def copy_market_rows(
    *,
    source_db: Path,
    target_db: Path,
    symbols: tuple[MarketSymbol, ...],
    start: str,
    end: str,
    sql_chunk_size: int = SQL_CHUNK_SIZE,
) -> tuple[str, ...]:
    if sql_chunk_size < 1:
        raise ValueError("sql_chunk_size must be positive")
    target_db.parent.mkdir(parents=True, exist_ok=True)
    by_ts_code = {item.ts_code: item for item in symbols}
    chunks = list(_chunks(tuple(by_ts_code), sql_chunk_size))
    frames: list[pd.DataFrame] = []
    start_raw = compact_trade_date(start)
    end_raw = compact_trade_date(end)
    with sqlite3.connect(source_db) as conn:
        for chunk in chunks:
            placeholders = ",".join("?" for _ in chunk)
            query = f"""
                SELECT ts_code, trade_date, open, high, low, close, volume, amount
                FROM daily_qfq
                WHERE ts_code IN ({placeholders})
                  AND trade_date BETWEEN ? AND ?
                ORDER BY ts_code, trade_date
            """
            frames.append(
                pd.read_sql_query(query, conn, params=(*chunk, start_raw, end_raw))
            )
    frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if frame.empty:
        raise ValueError("market DB 在目标窗口没有可用日线")
    frame["symbol"] = frame["ts_code"].map(lambda value: by_ts_code[str(value)].symbol)
    frame["name"] = frame["ts_code"].map(lambda value: by_ts_code[str(value)].name)
    frame["date"] = frame["trade_date"].map(normalize_trade_date)
    numeric_columns = ("open", "high", "low", "close", "volume", "amount")
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    frame = frame.sort_values(["symbol", "date"]).reset_index(drop=True)
    prev_close = frame.groupby("symbol", sort=False)["close"].shift(1)
    frame["limit_up"] = (prev_close * 1.10).round(4).fillna(0.0)
    frame["limit_down"] = (prev_close * 0.90).round(4).fillna(0.0)
    frame["suspended"] = 0
    frame["price_mode"] = "raw"
    frame["workload"] = "historical"
    selected_symbols = tuple(sorted(frame.loc[frame["date"] == end, "symbol"].unique()))
    if not selected_symbols:
        raise ValueError(f"目标日 {end} 没有任何过滤后标的")
    columns = [
        "symbol",
        "date",
        "name",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "suspended",
        "limit_up",
        "limit_down",
        "price_mode",
        "workload",
    ]
    with sqlite3.connect(target_db) as conn:
        conn.execute("DROP TABLE IF EXISTS ohlcv")
        frame[columns].to_sql("ohlcv", conn, index=False, if_exists="replace")
        conn.execute("CREATE INDEX idx_ohlcv_symbol_date ON ohlcv(symbol, date)")
        conn.execute("CREATE INDEX idx_ohlcv_date ON ohlcv(date)")
    return selected_symbols


def _chunks(values: tuple[str, ...], size: int) -> Iterable[tuple[str, ...]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def compact_variant_fills(payload: dict[str, object], max_fills: int) -> None:
    if max_fills < 0:
        return
    variants = payload.get("variants")
    if not isinstance(variants, list):
        return
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        fills = variant.get("fills")
        if isinstance(fills, list) and len(fills) > max_fills:
            variant["fills"] = fills[-max_fills:]
            variant["fills_compacted"] = True
            variant["fills_retained"] = max_fills


def load_qualified_artifact(output_path: Path) -> dict[str, object] | None:
    """Return the last complete artifact, never an unchecked JSON file."""
    try:
        payload = json.loads(output_path.read_text(encoding="utf-8"))
        validate_variant_payload(payload, path=str(output_path))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def evolution_profiles(
    base_profiles: tuple[VariantProfile, ...],
    previous: dict[str, object] | None,
) -> tuple[VariantProfile, ...]:
    """Carry the prior generation forward and replace only audited losers."""
    raw_variants = previous.get("variants") if isinstance(previous, dict) else None
    if not isinstance(raw_variants, list) or len(raw_variants) != len(base_profiles):
        return base_profiles
    evolved: list[VariantProfile] = []
    previous_end = str(previous.get("end_date") or "") if previous else ""
    for item in raw_variants:
        if not isinstance(item, dict) or not isinstance(item.get("strategy"), dict):
            return base_profiles
        strategy = item["strategy"]
        variant_id = str(item.get("variant_id") or strategy.get("id") or "").strip()
        if not variant_id:
            return base_profiles
        generation = int(item.get("generation") or strategy.get("generation") or 1)
        parent_variant_id = str(item.get("parent_variant_id") or "").strip()
        evolved_on = str(strategy.get("evolved_on") or "").strip()
        if not evolved_on and parent_variant_id:
            evolved_on = previous_end
        entry_return_pct = float(strategy.get("entry_return_pct") or 0.0)
        max_bias_pct = float(strategy.get("max_bias_pct") or 0.0)
        max_positions = int(strategy.get("max_positions") or 3)
        cooldown_complete = _evolution_cooldown_complete(evolved_on, previous_end)
        if (
            item.get("lifecycle_status") == "淘汰"
            and cooldown_complete
            and isinstance(item.get("next_generation"), dict)
        ):
            proposal = item["next_generation"]
            parent_variant_id = variant_id
            generation = int(proposal.get("generation") or generation + 1)
            variant_id = f"{parent_variant_id}__g{generation}"
            entry_return_pct = float(
                proposal.get("entry_return_pct") or entry_return_pct
            )
            max_bias_pct = float(proposal.get("max_bias_pct") or max_bias_pct)
            max_positions = int(proposal.get("max_positions") or max_positions)
            evolved_on = str(proposal.get("evolved_on") or previous_end)
        base_label = re.sub(r"(?:·第\d+代)+$", "", str(item.get("label") or variant_id))
        evolved.append(
            VariantProfile(
                variant_id=variant_id,
                label=f"{base_label}·第{generation}代",
                lookback=int(strategy.get("lookback_days") or 20),
                entry_return_pct=entry_return_pct,
                max_bias_pct=max_bias_pct,
                mode=str(strategy.get("mode") or "trend"),
                max_positions=max_positions,
                position_weight=min(0.5, 1.0 / max_positions),
                hypothesis=str(strategy.get("hypothesis") or "待验证策略假设"),
                generation=generation,
                parent_variant_id=parent_variant_id,
                evolved_on=evolved_on,
            )
        )
    if len({profile.variant_id for profile in evolved}) != len(evolved):
        return base_profiles
    return tuple(evolved)


def _evolution_cooldown_complete(evolved_on: str, evidence_end: str) -> bool:
    if not evolved_on:
        return True
    try:
        elapsed = (
            date.fromisoformat(evidence_end) - date.fromisoformat(evolved_on)
        ).days
    except ValueError:
        return False
    return elapsed >= EVOLUTION_COOLDOWN_CALENDAR_DAYS


def _stage_is_compatible(
    payload: object,
    *,
    start: str,
    end: str,
    symbols: tuple[str, ...],
) -> bool:
    if not isinstance(payload, dict):
        return False
    return (
        payload.get("schema_version") == STAGING_SCHEMA_VERSION
        and payload.get("start_date") == start
        and payload.get("end_date") == end
        and payload.get("symbols") == list(symbols)
    )


def load_variant_stage(
    stage_path: Path,
    *,
    start: str,
    end: str,
    symbols: tuple[str, ...],
) -> dict[str, object]:
    """Load only a same-input staged batch; stale work is never mixed in."""
    try:
        payload = json.loads(stage_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return (
        payload
        if _stage_is_compatible(payload, start=start, end=end, symbols=symbols)
        else {}
    )


def staged_variants(payload: dict[str, object]) -> dict[str, dict[str, object]]:
    values = payload.get("variants")
    if not isinstance(values, list):
        return {}
    return {
        item["variant_id"]: item
        for item in values
        if isinstance(item, dict) and isinstance(item.get("variant_id"), str)
    }


def select_profile_batch(
    profiles: tuple[VariantProfile, ...],
    completed_ids: set[str],
    batch_size: int,
) -> tuple[VariantProfile, ...]:
    if batch_size < 1:
        raise ValueError("profile_batch_size must be positive")
    pending = [
        profile for profile in profiles if profile.variant_id not in completed_ids
    ]
    return tuple(pending[:batch_size])


def make_stage_payload(
    *,
    start: str,
    end: str,
    symbols: tuple[str, ...],
    all_profile_ids: tuple[str, ...],
    variants: dict[str, dict[str, object]],
) -> dict[str, object]:
    return {
        "schema_version": STAGING_SCHEMA_VERSION,
        "start_date": start,
        "end_date": end,
        "symbols": list(symbols),
        "profile_ids": list(all_profile_ids),
        "completed_variant_ids": sorted(variants),
        "variants": [variants[key] for key in sorted(variants)],
    }


def merge_stage_into_payload(
    payload: dict[str, object], variants: dict[str, dict[str, object]]
) -> None:
    ranked = diversity_ranked_variants(list(variants.values()))
    assign_variant_lifecycle(ranked)
    payload["variants"] = ranked
    optimization = payload.get("optimization")
    if not isinstance(optimization, dict):
        optimization = {}
        payload["optimization"] = optimization
    optimization["variant_count"] = len(ranked)
    optimization["unique_strategy_signatures"] = len(
        {str(item.get("strategy_signature") or "") for item in ranked}
    )
    optimization["unique_holding_signatures"] = len(
        {str(item.get("holdings_signature") or "") for item in ranked}
    )
    optimization["selected_variant_id"] = (
        str(ranked[0].get("variant_id") or "") if ranked else ""
    )


def preserved_artifact_detail(previous: dict[str, object] | None) -> str:
    if previous is None:
        return "no qualified prior artifact"
    variants = previous.get("variants")
    count = len(variants) if isinstance(variants, list) else 0
    return (
        f"preserved qualified artifact end={previous.get('end_date')} variants={count}"
    )


@contextlib.contextmanager
def refresh_lock(lock_path: Path, wait_seconds: float) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, wait_seconds)
    with lock_path.open("a+", encoding="utf-8") as handle:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise VariantRefreshLocked(
                        f"variant refresh already running: {lock_path}"
                    ) from exc
                time.sleep(0.25)
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()} started_at={time.time():.0f}\n")
        handle.flush()
        try:
            yield
        finally:
            handle.seek(0)
            handle.truncate()
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def sigterm_cleanup() -> Iterator[None]:
    """把外层 SIGTERM 转成异常，让 TemporaryDirectory / 锁的 finally 正常执行。

    #741：仅靠父进程回收临时根目录覆盖 SIGKILL；子进程直接收到 TERM 时
    （例如手工 kill 或 systemd 未发整组信号）也应当自己清理临时 SQLite。
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _raise_terminated(_signum: int, _frame: Any) -> None:
        raise VariantRefreshTerminated("variant refresh interrupted by SIGTERM")

    previous_handler = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _raise_terminated)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


@contextlib.contextmanager
def runtime_budget(seconds: int) -> Iterator[None]:
    if seconds <= 0 or not hasattr(signal, "setitimer"):
        yield
        return

    def _raise_timeout(_signum: int, _frame: Any) -> None:
        raise VariantRefreshTimeout(
            f"variant refresh timed out after {seconds} seconds"
        )

    previous_handler = signal.getsignal(signal.SIGALRM)
    signal.signal(signal.SIGALRM, _raise_timeout)
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous_handler)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market-db", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--temp-db", type=Path)
    parser.add_argument(
        "--temp-root",
        type=Path,
        help="本次运行独占的临时根目录（由父进程创建并回收）。",
    )
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument(
        "--lookback-calendar-days", type=int, default=DEFAULT_LOOKBACK_CALENDAR_DAYS
    )
    parser.add_argument("--max-symbols", type=int, default=DEFAULT_MAX_SYMBOLS)
    parser.add_argument(
        "--max-fills-per-variant", type=int, default=DEFAULT_MAX_FILLS_PER_VARIANT
    )
    parser.add_argument(
        "--max-runtime-seconds", type=int, default=DEFAULT_MAX_RUNTIME_SECONDS
    )
    parser.add_argument("--lock-file", type=Path)
    parser.add_argument("--cursor-file", type=Path)
    parser.add_argument("--focus-snapshot", type=Path)
    parser.add_argument("--staging-file", type=Path)
    parser.add_argument("--status-file", type=Path)
    parser.add_argument(
        "--status-only",
        choices=REFRESH_STATUS_CHOICES,
        help="只写运行状态，不读取市场数据或执行变体计算。",
    )
    parser.add_argument("--status-message", default="")
    parser.add_argument("--status-reason", default="")
    parser.add_argument(
        "--profile-batch-size", type=int, default=DEFAULT_PROFILE_BATCH_SIZE
    )
    parser.add_argument("--sql-chunk-size", type=int, default=SQL_CHUNK_SIZE)
    parser.add_argument(
        "--lock-wait-seconds", type=float, default=DEFAULT_LOCK_WAIT_SECONDS
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    sql_chunk_size = int(getattr(args, "sql_chunk_size", SQL_CHUNK_SIZE))
    lock_path = getattr(args, "lock_file", None) or args.output.with_name(
        f".{args.output.name}.refresh.lock"
    )
    cursor_path = getattr(args, "cursor_file", None) or args.output.with_name(
        f".{args.output.name}.universe_cursor.json"
    )
    stage_path = getattr(args, "staging_file", None) or args.output.with_name(
        f".{args.output.name}.staging.json"
    )
    status_path = getattr(args, "status_file", None) or args.output.with_name(
        "variant_refresh_status.json"
    )
    status_only = str(getattr(args, "status_only", "") or "").strip()
    if status_only:
        write_variant_refresh_status(
            status_path,
            status=status_only,
            message=str(getattr(args, "status_message", "") or "")
            or "等待下一个错峰运行窗口。",
            # 展示端优先读 reason（`reason or message`）；空串会被
            # write_variant_refresh_status 过滤掉，不会污染正常状态。
            reason=str(getattr(args, "status_reason", "") or ""),
            # 目标截至日必须带上：`research-validation-context.ts` 只有在
            # refresh_end_date == selected_date 时才把状态翻成「当日验证本轮超时」，
            # 缺了它只会退化成「进度待核实」——失败照样被藏起来。
            end_date=str(getattr(args, "end", "") or ""),
        )
        return 0
    previous = load_qualified_artifact(args.output)
    try:
        with (
            sigterm_cleanup(),
            refresh_lock(lock_path, args.lock_wait_seconds),
            runtime_budget(args.max_runtime_seconds),
        ):
            if sql_chunk_size < 1:
                raise ValueError("sql_chunk_size must be positive")
            validate_market_db(args.market_db)
            supported = load_supported_symbols(args.market_db)
            end = args.end or latest_trade_date(args.market_db, supported)
            eligible_symbols = symbols_with_data_at_date(args.market_db, supported, end)
            if len(eligible_symbols) < MIN_LATEST_DATE_SYMBOLS:
                raise ValueError(f"目标日 {end} 可用标的不足: {len(eligible_symbols)}")
            start = (
                args.start
                or (
                    date.fromisoformat(end)
                    - timedelta(days=args.lookback_calendar_days)
                ).isoformat()
            )
            batch = select_variant_batch(
                eligible_symbols, args.max_symbols, cursor_path
            )
            focus_cohort = load_focus_cohort(getattr(args, "focus_snapshot", None))
            selected = prioritize_focus_symbols(
                batch.symbols, eligible_symbols, focus_cohort
            )
            selected_symbols = tuple(item.symbol for item in selected)
            if args.temp_db:
                temp_db = args.temp_db
                selected_symbols = copy_market_rows(
                    source_db=args.market_db,
                    target_db=temp_db,
                    symbols=selected,
                    start=start,
                    end=end,
                    sql_chunk_size=sql_chunk_size,
                )
                temp_db_context = contextlib.nullcontext(temp_db)
            else:
                env_temp_root = os.environ.get("AQSP_VARIANT_TEMP_ROOT", "")
                temp_root = getattr(args, "temp_root", None) or (
                    Path(env_temp_root) if env_temp_root else None
                )
                if temp_root is not None and not temp_root.is_dir():
                    raise ValueError(f"临时根目录不存在或不可写: {temp_root}")
                temp_db_context = tempfile.TemporaryDirectory(
                    prefix="aqsp-variant-db-", dir=temp_root
                )
            with temp_db_context as temporary:
                if args.temp_db:
                    run_db = temp_db
                else:
                    run_db = Path(temporary) / "variant_input.db"
                    selected_symbols = copy_market_rows(
                        source_db=args.market_db,
                        target_db=run_db,
                        symbols=selected,
                        start=start,
                        end=end,
                        sql_chunk_size=sql_chunk_size,
                    )
                stage = load_variant_stage(
                    stage_path,
                    start=start,
                    end=end,
                    symbols=selected_symbols,
                )
                all_profiles = evolution_profiles(
                    generate_variant_profiles(
                        load_frames(run_db, selected_symbols, start, end)
                    ),
                    previous,
                )
                staged = staged_variants(stage)
                profile_batch = select_profile_batch(
                    all_profiles,
                    set(staged),
                    int(
                        getattr(args, "profile_batch_size", DEFAULT_PROFILE_BATCH_SIZE)
                    ),
                )
                if not profile_batch:
                    raise ValueError("当前股票批次已完成但未形成合格变体产物")
                payload = run_suite(
                    run_db,
                    selected_symbols,
                    start,
                    end,
                    profile_batch,
                )
            compact_variant_fills(payload, args.max_fills_per_variant)
            for item in payload["variants"]:
                if isinstance(item, dict) and isinstance(item.get("variant_id"), str):
                    staged[item["variant_id"]] = item
            stage_payload = make_stage_payload(
                start=start,
                end=end,
                symbols=selected_symbols,
                all_profile_ids=tuple(profile.variant_id for profile in all_profiles),
                variants=staged,
            )
            stage_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                stage_path,
                json.dumps(stage_payload, ensure_ascii=False, indent=2) + "\n",
            )
            merge_stage_into_payload(payload, staged)
            attach_discussion_links(payload, focus_cohort)
            payload["universe"] = {
                "market_db": str(args.market_db),
                "supported_symbols": len(eligible_symbols),
                "selected_symbols": len(selected_symbols),
                "filters": "沪市主板+深市主板+创业板；排除 ST/*ST/PT/退市/科创/北交/B股",
                "batch_active": args.max_symbols > 0 and len(supported) > len(selected),
                "batch_id": f"{batch.cycle_id}:{batch.offset}",
                "batch_size": len(selected),
                "cycle_id": batch.cycle_id,
                "coverage_pct": batch.coverage_pct,
            }
            try:
                validate_variant_payload(
                    payload,
                    path=str(args.output),
                    expected_end=end,
                )
            except ValueError as exc:
                write_variant_refresh_status(
                    status_path,
                    status="staged",
                    message="变体分段构建中，等待下一错峰窗口继续。",
                    profiles_staged=len(staged),
                    profiles_total=len(all_profiles),
                    selected_symbols=len(selected_symbols),
                    end_date=end,
                    reason=str(exc),
                )
                print(
                    "variant_results staged: "
                    f"profiles={len(staged)}/{len(all_profiles)} "
                    f"published_variants={len(payload['variants'])} "
                    f"reason={exc}",
                    flush=True,
                )
                return 0
            args.output.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                args.output, json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            )
            commit_variant_batch(cursor_path, batch)
            write_variant_refresh_status(
                status_path,
                status="completed",
                message="变体结果已通过完整契约校验。",
                profiles_staged=len(payload["variants"]),
                profiles_total=len(all_profiles),
                selected_symbols=len(selected_symbols),
                end_date=payload["end_date"],
            )
            print(
                "variant_results refreshed: "
                f"schema={payload['schema_version']} variants={len(payload['variants'])} "
                f"symbols={len(selected_symbols)} batch={batch.cycle_id}:{batch.offset} "
                f"end={payload['end_date']} output={args.output}"
            )
            return 0
    except VariantRefreshTimeout as exc:
        write_variant_refresh_status(
            status_path,
            status="timed_out",
            message="变体分段达到运行预算，保留 staging 等待下一错峰窗口。",
            reason=str(exc),
        )
        print(
            f"variant_results refresh timeout: {exc}; "
            f"{preserved_artifact_detail(previous)}",
            flush=True,
        )
        return 124
    except VariantRefreshLocked as exc:
        write_variant_refresh_status(
            status_path,
            status="skipped_lock",
            message="已有变体任务占用资源锁，本次未重复运行。",
            reason=str(exc),
        )
        print(f"variant_results refresh skipped_lock: {exc}", flush=True)
        return 0
    except ValueError as exc:
        write_variant_refresh_status(
            status_path,
            status="rejected",
            message="变体输入或结果契约未通过，未发布半成品。",
            reason=str(exc),
        )
        print(
            f"variant_results refresh rejected: {exc}; "
            f"{preserved_artifact_detail(previous)}",
            flush=True,
        )
        return 1
    except Exception as exc:
        write_variant_refresh_status(
            status_path,
            status="failed",
            message="变体刷新异常，未发布半成品。",
            reason=f"{type(exc).__name__}: {exc}",
        )
        print(
            f"variant_results refresh failed: {type(exc).__name__}: {exc}; "
            f"{preserved_artifact_detail(previous)}",
            flush=True,
        )
        return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VariantRefreshTerminated:
        raise SystemExit(128 + int(signal.SIGTERM))
