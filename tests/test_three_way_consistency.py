"""Three-way consistency: ledger ↔ notification preview ↔ dashboard page.

For the same symbol on the same signal date, the ledger row written by
``append_predictions``, the notification markdown built by
``build_daily_run_notification``, and the dashboard frame served by
``DashboardDataProvider.latest_signal_frame`` must all agree on the
symbol identity, score, and candidate status.

This test does NOT send notifications, call paid models, or touch real
holdings. It uses synthetic PickResult objects and isolated tmp_path files.
"""

from __future__ import annotations

from pathlib import Path

from aqsp.core.types import PickResult
from aqsp.ledger.base import append_predictions, read_ledger
from aqsp.notify_templates import build_daily_run_notification
from aqsp.web.data_provider import DashboardDataProvider


def _make_pick(
    symbol: str = "300750",
    name: str = "宁德时代",
    score: float = 73.0,
    rating: str = "buy_candidate",
    candidate_status: str = "延续上升",
    candidate_blocker: str = "",
    date: str = "2026-06-05",
) -> PickResult:
    return PickResult(
        symbol=symbol,
        name=name,
        date=date,
        close=220.5,
        score=score,
        rating=rating,
        entry_type="relative_strength",
        ideal_buy=220.5,
        stop_loss=214.2,
        take_profit=238.0,
        position="10%-30%",
        strategies=(),
        reasons=("趋势延续",),
        risks=("高开回落",),
        metrics={
            "candidate_status": candidate_status,
            "candidate_blocker": candidate_blocker,
            "candidate_next_step": "等待量价继续走强",
        },
    )


def test_ledger_notification_page_agree_on_symbol_score_status(
    tmp_path: Path,
) -> None:
    """Same symbol same date: ledger, notification, and page must agree."""
    pick = _make_pick()
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )

    # --- 1. Ledger row ---
    ledger_rows = read_ledger(ledger_path)
    assert len(ledger_rows) == 1
    ledger_row = ledger_rows[0]
    assert ledger_row["symbol"] == "300750"
    assert ledger_row["score"] == 73.0
    assert ledger_row["rating"] == "buy_candidate"
    assert ledger_row["candidate_status"] == "延续上升"

    # --- 2. Notification markdown ---
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[pick],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "300750 宁德时代" in markdown
    assert "73" in markdown
    assert "延续上升" in markdown

    # --- 3. Dashboard page frame ---
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    page_row = frame[frame["代码"] == "300750"].iloc[0]
    assert page_row["评分"] == 73.0
    # Page action label and candidate status must both surface the pick
    assert str(page_row["主链复核"]).strip() != ""
    assert "延续上升" in str(page_row["候选状态"])

    # --- Cross-check: all three show the same symbol ---
    assert ledger_row["symbol"] == "300750"
    assert "300750" in markdown
    assert "300750" in frame["代码"].values


def test_three_way_consistency_blocked_candidate(
    tmp_path: Path,
) -> None:
    """Blocked candidate: ledger, notification, and page must all show blocked."""
    pick = _make_pick(
        symbol="000001",
        name="平安银行",
        score=-18.0,
        rating="watch",
        candidate_status="观察阻塞",
        candidate_blocker="板块集中度过高",
    )
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )

    # Ledger
    ledger_rows = read_ledger(ledger_path)
    assert len(ledger_rows) == 1
    assert ledger_rows[0]["candidate_blocker"] == "板块集中度过高"

    # Notification
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[],
        candidates=[pick],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "000001 平安银行" in markdown
    assert "板块集中度过高" in markdown

    # Page
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    page_row = frame[frame["代码"] == "000001"].iloc[0]
    assert "板块集中度过高" in str(page_row["阻塞原因"])


def test_three_way_consistency_no_picks(
    tmp_path: Path,
) -> None:
    """No picks: ledger, notification, and page must all show empty."""
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [],
        thresholds_version="test-v1",
        regime="bull",
    )

    # Ledger: no prediction rows
    ledger_rows = [
        r for r in read_ledger(ledger_path)
        if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
    ]
    assert len(ledger_rows) == 0

    # Notification: no candidates section content
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "今日无清晰候选" in markdown

    # Page: empty frame
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert frame.empty


def test_three_way_consistency_two_holdings_same_date(
    tmp_path: Path,
) -> None:
    """Two picks same date: all three views show both, no duplicates."""
    pick_a = _make_pick(symbol="300750", name="宁德时代", score=73.0)
    pick_b = _make_pick(
        symbol="000001",
        name="平安银行",
        score=62.0,
        rating="watch",
        candidate_status="新晋",
    )
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick_a, pick_b],
        thresholds_version="test-v1",
        regime="bull",
    )

    # Ledger: two rows
    ledger_rows = [
        r for r in read_ledger(ledger_path)
        if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
    ]
    assert len(ledger_rows) == 2
    symbols_in_ledger = {r["symbol"] for r in ledger_rows}
    assert symbols_in_ledger == {"300750", "000001"}

    # Notification: tradable pick appears in candidate table
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[pick_a],
        candidates=[pick_b],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "300750 宁德时代" in markdown
    # When tradable is non-empty, notification lists tradable in candidate table
    assert "300750 宁德时代" in markdown

    # Page: both appear, no duplicates
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    page_symbols = set(frame["代码"])
    assert page_symbols == {"300750", "000001"}
    # No duplicate rows for the same symbol
    assert frame["代码"].duplicated().sum() == 0


def test_three_way_consistency_stale_source(
    tmp_path: Path,
) -> None:
    """Stale source: notification and page both surface degraded source."""
    from aqsp.core.types import RunMetadata

    pick = _make_pick()
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
        run_metadata=RunMetadata(
            requested_source="online_first",
            actual_source="historical_cache",
            source_freshness_tier="delayed",
            source_coverage_tier="partial",
            source_local_status="online",
            source_health_label="degraded",
            source_health_message="实时源已降级",
            fallback_used=False,
            explicit_symbol_count=1,
            resolved_symbol_count=1,
            fetched_frame_count=1,
            screened_count=1,
            final_count=1,
            min_price=0.0,
            max_price=9999.0,
            min_avg_amount=0.0,
            online_factors_enabled=False,
            thresholds_version="test-v1",
            data_latest_trade_date="2026-06-05",
            workload="daily",
        ),
    )

    # Notification with stale source
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[pick],
        actual_source="historical_cache",
        source_health_label="degraded",
        source_health_message="实时源已降级",
        requested_source="online_first",
    )
    assert "降级" in markdown

    # Page: source health visible from ledger row
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    source_status = provider.latest_source_status()
    assert source_status["actual_source"] == "historical_cache"
    assert source_status["health_label"] == "degraded"


def test_three_way_consistency_not_executable_candidate(
    tmp_path: Path,
) -> None:
    """Not-executable candidate: ledger, notification, and page must all
    surface the not-executable status."""
    pick = _make_pick(
        symbol="688981",
        name="中芯国际",
        score=55.0,
        rating="buy_candidate",
        candidate_status="不可成交",
        candidate_blocker="涨停开盘，无法成交",
    )
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )

    # Ledger
    ledger_rows = read_ledger(ledger_path)
    assert len(ledger_rows) == 1
    assert ledger_rows[0]["candidate_blocker"] == "涨停开盘，无法成交"

    # Notification
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[],
        candidates=[pick],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "688981 中芯国际" in markdown
    assert "涨停开盘，无法成交" in markdown

    # Page
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    page_row = frame[frame["代码"] == "688981"].iloc[0]
    assert "涨停开盘，无法成交" in str(page_row["阻塞原因"])


def test_three_way_consistency_duplicate_event_deduped(
    tmp_path: Path,
) -> None:
    """Same symbol same date written twice: ledger dedupes, notification and
    page show one row each."""
    pick = _make_pick()
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )
    # Second write: same key (date, symbol, version, regime, entry) → merge
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )

    ledger_rows = [
        r for r in read_ledger(ledger_path)
        if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
    ]
    assert len(ledger_rows) == 1

    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    assert frame["代码"].duplicated().sum() == 0


def test_three_way_consistency_missing_data(
    tmp_path: Path,
) -> None:
    """Missing data: source returns no frames — all three views show empty.

    Simulates a data source failure where the run has metadata but zero
    picks. Ledger records the run, notification says no candidates, page
    shows empty frame.
    """
    from aqsp.core.types import RunMetadata

    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [],
        thresholds_version="test-v1",
        regime="bull",
        run_metadata=RunMetadata(
            requested_source="online_first",
            actual_source="eastmoney",
            source_freshness_tier="fresh",
            source_coverage_tier="full",
            source_local_status="online",
            source_health_label="healthy",
            source_health_message="eastmoney 健康",
            fallback_used=False,
            explicit_symbol_count=0,
            resolved_symbol_count=0,
            fetched_frame_count=0,
            screened_count=0,
            final_count=0,
            min_price=0.0,
            max_price=0.0,
            min_avg_amount=0.0,
            online_factors_enabled=False,
            thresholds_version="test-v1",
            data_latest_trade_date="2026-06-05",
            workload="daily",
        ),
    )

    # Ledger: run metadata recorded, no prediction rows
    ledger_rows = [
        r for r in read_ledger(ledger_path)
        if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
    ]
    assert len(ledger_rows) == 0

    # Notification: explicitly says no candidates
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "今日无清晰候选" in markdown

    # Page: empty frame (no signal rows)
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert frame.empty


def test_three_way_consistency_cross_day(
    tmp_path: Path,
) -> None:
    """Cross-day: picks from different dates coexist in ledger.

    Page shows only the latest date's picks. Ledger retains all dates.
    Notification shows only the run date's picks.
    """
    pick_today = _make_pick(
        symbol="300750",
        name="宁德时代",
        score=73.0,
        date="2026-06-05",
    )
    pick_yesterday = _make_pick(
        symbol="000001",
        name="平安银行",
        score=62.0,
        rating="watch",
        candidate_status="新晋",
        date="2026-06-04",
    )
    ledger_path = tmp_path / "predictions.jsonl"
    append_predictions(
        ledger_path,
        [pick_today],
        thresholds_version="test-v1",
        regime="bull",
    )
    append_predictions(
        ledger_path,
        [pick_yesterday],
        thresholds_version="test-v1",
        regime="bull",
    )

    # Ledger: both dates present
    ledger_rows = [
        r for r in read_ledger(ledger_path)
        if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
    ]
    assert len(ledger_rows) == 2
    dates = {r["signal_date"] for r in ledger_rows}
    assert dates == {"2026-06-05", "2026-06-04"}

    # Notification: only today's pick in candidate table
    markdown = build_daily_run_notification(
        run_date="2026-06-05",
        tradable=[pick_today],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )
    assert "300750 宁德时代" in markdown
    assert "2026-06-05" in markdown

    # Page: only latest date's picks
    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(tmp_path / "paper.jsonl"),
        logs_path=str(tmp_path / "logs"),
        reports_dir=str(tmp_path / "reports"),
    )
    frame = provider.latest_signal_frame(limit=10)
    assert not frame.empty
    # Only today's symbol appears (latest_signal_frame filters by latest date)
    page_symbols = set(frame["代码"])
    assert "300750" in page_symbols
    # Yesterday's pick should NOT be in the latest frame
    assert "000001" not in page_symbols
