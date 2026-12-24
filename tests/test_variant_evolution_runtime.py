import os
import sqlite3
import subprocess
from datetime import date
from pathlib import Path

import pandas as pd

from aqsp.data.sqlite_db_source import SqliteDbSource
from scripts.refresh_sqlite_batch import _persist_target_snapshot, _refresh_universe
from scripts.refresh_variant_results_from_market_db import (
    MarketSymbol,
    attach_discussion_links,
    commit_variant_batch,
    evolution_profiles,
    prioritize_focus_symbols,
    select_variant_batch,
)
from scripts.run_variant_suite import (
    VariantProfile,
    _current_holding_technical_evidence,
    assign_variant_lifecycle,
)


def _profile() -> VariantProfile:
    return VariantProfile(
        variant_id="trend_base",
        label="趋势基线",
        lookback=20,
        entry_return_pct=1.5,
        max_bias_pct=10.0,
        mode="trend",
        max_positions=3,
        position_weight=1 / 3,
        hypothesis="趋势延续",
    )


def test_refresh_universe_uses_latest_available_day_when_database_is_stale(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "stale.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE stocks (ts_code TEXT PRIMARY KEY, name TEXT)")
        conn.execute(
            "CREATE TABLE daily_qfq (ts_code TEXT, trade_date TEXT, amount REAL)"
        )
        conn.executemany(
            "INSERT INTO stocks VALUES (?, ?)",
            [("000001.SZ", "平安银行"), ("600000.SH", "浦发银行")],
        )
        conn.executemany(
            "INSERT INTO daily_qfq VALUES (?, ?, ?)",
            [("000001.SZ", "20260812", 1.0), ("600000.SH", "20260812", 1.0)],
        )
        conn.execute("INSERT INTO daily_qfq VALUES ('000001.SZ', '20260813', 1.0)")

    result = _refresh_universe(
        SqliteDbSource(db_path=db_path, cache=None),
        universe_limit=0,
        reference_day=date(2026, 8, 13),
    )

    assert result == ["600000", "000001"]


def test_target_snapshot_persists_prices_with_decimal_precision(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE stocks (ts_code TEXT PRIMARY KEY, name TEXT)")
        conn.execute(
            """CREATE TABLE daily_qfq (
                ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL,
                close_qfq REAL, volume INTEGER, amount REAL, close REAL,
                UNIQUE(ts_code, trade_date)
            )"""
        )
        conn.execute("INSERT INTO stocks VALUES ('600000.SH', '浦发银行')")

    inserted_symbols = _persist_target_snapshot(
        db_path=db_path,
        target_day=date(2026, 8, 14),
        snapshot=pd.DataFrame(
            [
                {
                    "symbol": "600000",
                    "name": "浦发银行",
                    "open": 12.31,
                    "high": 12.66,
                    "low": 12.22,
                    "close": 12.58,
                    "volume": 1000,
                    "amount": 12580.5,
                }
            ]
        ),
        eligible_symbols={"600000"},
    )

    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT open, high, low, close, amount FROM daily_qfq"
        ).fetchone()
    assert inserted_symbols == ["600000"]
    assert row == (12.31, 12.66, 12.22, 12.58, 12580.5)


def test_variant_refresh_logs_runtime_python_failure_before_exit(tmp_path: Path) -> None:
    script = Path(__file__).parents[1] / "scripts" / "variant_refresh.sh"
    log_dir = tmp_path / "logs"
    env = os.environ.copy()
    env.update(
        {
            "AQSP_PROJECT_ROOT": str(tmp_path),
            "AQSP_RUNTIME_ROOT": str(tmp_path),
            "AQSP_VARIANT_LOG_DIR": str(log_dir),
            "AQSP_PYTHON": str(tmp_path / "missing-python"),
        }
    )

    result = subprocess.run(
        ["bash", str(script)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    # The shell expands the date in the real path; inspect the single emitted file
    # without depending on the host timezone used by pytest.
    files = list(log_dir.glob("variant-refresh-*.log"))
    assert result.returncode == 1
    assert len(files) == 1
    assert "运行时 Python 不存在或不可执行" in files[0].read_text(encoding="utf-8")


def test_variant_refresh_rejects_runtime_import_failure() -> None:
    script = (Path(__file__).parents[1] / "scripts" / "variant_refresh.sh").read_text(
        encoding="utf-8"
    )

    assert 'export PYTHONPATH="${PROJECT_ROOT}/src:${PROJECT_ROOT}' in script
    assert "交易日检查失败，拒绝把运行错误当成非交易日" in script


def test_variant_refresh_validates_contract_against_artifact_end_date() -> None:
    """契约校验用产物自己的 end_date，不能拿「今天」当截止日。

    产物 end 取自库里最新交易日，21:00 后库里还没当天数据或次日/周末补跑时
    `$(date +%F)` 必然错配，把合格产物整轮判失败（#693 续修）。
    """
    script = (Path(__file__).parents[1] / "scripts" / "variant_refresh.sh").read_text(
        encoding="utf-8"
    )

    assert 'status.get("status") == "completed"' in script
    assert "if refresh_published &&" in script
    assert '"$OUTPUT_PATH" --expected-end "$artifact_end"' in script
    executable = [
        line for line in script.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert not any('--expected-end "$(date' in line for line in executable)


def test_variant_refresh_records_failure_status_before_refreshing_snapshot() -> None:
    """分段失败必须落 `timed_out`/`failed` 状态，且**先写状态再刷快照**。

    否则状态文件一直挂着上一次的 `completed`，展示端拿不到失败信号，页面就替
    一次失败的刷新背书。2026-11-23 / 11-25 两次 `exit=124` 都是这个下场：
    产物停在 11-20，状态却写「已通过完整契约校验」。
    """
    script = (Path(__file__).parents[1] / "scripts" / "variant_refresh.sh").read_text(
        encoding="utf-8"
    )

    assert 'failure_state="timed_out"' in script, "124/137 必须判成超时"
    assert 'write_status "$failure_state"' in script, "失败分支必须落状态"
    # 顺序不能反：先刷快照会把旧状态一起写进快照
    failure_block = script.split("变体分段 ${batch_index} 失败或超时")[1]
    assert failure_block.index("write_status") < failure_block.index(
        "refresh_home_snapshot"
    )
    # 目标截至日不能漏：前端只有拿到它才把状态认成「当日」而不是「历史记录」
    assert '"$(date +%F)"' in failure_block.split("refresh_home_snapshot")[0]


def test_variant_refresh_uses_budget_fitting_profile_batches_within_single_run() -> None:
    """默认 6 profile × 4 段凑够 24 变体，且总预算装得下 4 段（#693 续修）。"""
    script = (Path(__file__).parents[1] / "scripts" / "variant_refresh.sh").read_text(
        encoding="utf-8"
    )

    assert 'PROFILE_BATCH_SIZE="${AQSP_VARIANT_PROFILE_BATCH_SIZE:-6}"' in script
    assert 'MAX_STAGE_BATCHES="${AQSP_VARIANT_MAX_STAGE_BATCHES:-4}"' in script
    assert '"$MAX_STAGE_BATCHES" -gt 6' in script


def test_current_holding_evidence_tolerates_sparse_historical_volume() -> None:
    dates = pd.date_range("2026-06-15", periods=41, freq="B").strftime("%Y-%m-%d")
    frame = pd.DataFrame(
        {
            "date": dates,
            "volume": [None, *([1000.0] * 39), 1200.0],
            "volume_ratio": [None] * 41,
            "ret": [5.0] * 41,
            "bias": [2.0] * 41,
            "macd_hist": [0.1] * 41,
            "kdj_j": [55.0] * 41,
            "atr_pct": [3.0] * 41,
            "close": [10.5] * 41,
        }
    )

    evidence = _current_holding_technical_evidence(
        [{"symbol": "600228", "quantity": 100}],
        {"600228": frame},
        _profile(),
        dates[-1],
        {"600228": "返利科技"},
    )

    assert evidence[0]["volume_ratio"] == 1.2


def test_variant_lifecycle_eliminates_negative_result_when_samples_sufficient() -> None:
    results = [
        {
            "variant_id": "loser",
            "rank": 5,
            "return_pct": -3.0,
            "independent_signal_days": 35,
            "strategy": {
                "entry_return_pct": 1.0,
                "max_bias_pct": 10.0,
                "max_positions": 4,
            },
        }
    ]

    assign_variant_lifecycle(results)

    assert results[0]["lifecycle_status"] == "淘汰"
    assert results[0]["next_generation"]["max_positions"] == 3


def test_variant_lifecycle_enforces_cooldown_after_evolution() -> None:
    results = [
        {
            "variant_id": "loser__g2",
            "generation": 2,
            "parent_variant_id": "loser",
            "rank": 5,
            "return_pct": -3.0,
            "independent_signal_days": 35,
            "holdings_date": "2026-08-14",
            "strategy": {
                "entry_return_pct": 1.0,
                "max_bias_pct": 10.0,
                "max_positions": 4,
                "evolved_on": "2026-08-14",
            },
        }
    ]

    assign_variant_lifecycle(results)

    assert results[0]["lifecycle_status"] == "冷却观察"
    assert results[0]["next_generation"] == {}


def test_variant_evolution_replaces_eliminated_parent_in_next_generation() -> None:
    previous = {
        "variants": [
            {
                "variant_id": "trend_base",
                "label": "趋势基线",
                "generation": 1,
                "lifecycle_status": "淘汰",
                "strategy": {
                    "id": "trend_base",
                    "lookback_days": 20,
                    "entry_return_pct": 1.5,
                    "max_bias_pct": 10.0,
                    "mode": "trend",
                    "max_positions": 3,
                    "hypothesis": "趋势延续",
                },
                "next_generation": {
                    "generation": 2,
                    "entry_return_pct": 2.0,
                    "max_bias_pct": 9.0,
                    "max_positions": 2,
                },
            }
        ]
    }

    evolved = evolution_profiles((_profile(),), previous)

    assert evolved[0].variant_id == "trend_base__g2"
    assert evolved[0].parent_variant_id == "trend_base"
    assert evolved[0].max_bias_pct == 9.0


def test_variant_evolution_does_not_mutate_again_on_same_evidence_date() -> None:
    previous = {
        "end_date": "2026-08-14",
        "variants": [
            {
                "variant_id": "trend_base__g2",
                "label": "趋势基线·第2代",
                "generation": 2,
                "parent_variant_id": "trend_base",
                "lifecycle_status": "淘汰",
                "strategy": {
                    "id": "trend_base__g2",
                    "lookback_days": 20,
                    "entry_return_pct": 2.0,
                    "max_bias_pct": 9.0,
                    "mode": "trend",
                    "max_positions": 2,
                    "hypothesis": "趋势延续",
                },
                "next_generation": {"generation": 3, "max_positions": 2},
            }
        ],
    }

    evolved = evolution_profiles((_profile(),), previous)

    assert evolved[0].variant_id == "trend_base__g2"
    assert evolved[0].generation == 2
    assert evolved[0].evolved_on == "2026-08-14"


def test_variant_evolution_replaces_existing_generation_suffix() -> None:
    previous = {
        "variants": [
            {
                "variant_id": "trend_base",
                "label": "趋势基线·第1代·第2代",
                "generation": 2,
                "lifecycle_status": "晋级验证",
                "strategy": {
                    "id": "trend_base",
                    "lookback_days": 20,
                    "entry_return_pct": 1.5,
                    "max_bias_pct": 10.0,
                    "mode": "trend",
                    "max_positions": 3,
                    "hypothesis": "趋势延续",
                },
            }
        ]
    }

    evolved = evolution_profiles((_profile(),), previous)

    assert evolved[0].label == "趋势基线·第2代"


def test_variant_batch_keeps_same_experiment_cohort_after_publish(
    tmp_path: Path,
) -> None:
    symbols = tuple(
        MarketSymbol(f"{index:06d}.SZ", f"{index:06d}", str(index), "深市主板")
        for index in range(9)
    )
    cursor = tmp_path / "cursor.json"

    first = select_variant_batch(symbols, 3, cursor)
    commit_variant_batch(cursor, first)
    second = select_variant_batch(symbols, 3, cursor)

    assert second.offset == first.offset == 0
    assert second.symbols == first.symbols
    assert second.coverage_pct == 0.333333


def test_variant_batch_forces_discussed_candidates_into_bounded_pool() -> None:
    eligible = tuple(
        MarketSymbol(f"{index:06d}.SZ", f"{index:06d}", str(index), "深市主板")
        for index in range(5)
    )
    batch = eligible[:3]

    selected = prioritize_focus_symbols(
        batch,
        eligible,
        ({"symbol": "000004", "strategies": ["ma_pullback"]},),
    )

    assert [item.symbol for item in selected] == ["000004", "000000", "000001"]


def test_variant_discussion_links_only_matching_strategy_modes() -> None:
    payload: dict[str, object] = {
        "variants": [
            {"strategy": {"mode": "pullback"}},
            {"strategy": {"mode": "volume_breakout"}},
        ]
    }
    cohort = (
        {
            "symbol": "000001",
            "display_name": "000001 平安银行",
            "strategies": ["ma_pullback"],
            "risk_gate": "跌破防守位失效",
        },
    )

    attach_discussion_links(payload, cohort)

    variants = payload["variants"]
    assert isinstance(variants, list)
    assert variants[0]["discussion_links"][0]["symbol"] == "000001"
    assert variants[1]["discussion_links"] == []
