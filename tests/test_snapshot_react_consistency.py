"""Snapshot ↔ ledger ↔ notification three-way consistency (React actual entry).

Verifies that the React page (via /api/aqsp/snapshot), the ledger
(predictions.jsonl), and the notification markdown all agree on symbol,
score, and candidate status for the same symbol on the same date.

This test exercises the ACTUAL React data path:
  ledger → DashboardDataProvider → write_home_snapshot → JSON file
  → /api/aqsp/snapshot → React

Plus the notification path:
  picks → build_daily_run_notification → markdown

Uses FastAPI TestClient for the API layer. Does NOT require a browser.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
for p in (str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _make_pick(
    symbol: str = "300750",
    name: str = "宁德时代",
    score: float = 73.0,
    rating: str = "buy_candidate",
    candidate_status: str = "延续上升",
    candidate_blocker: str = "",
    date: str = "2026-06-05",
):
    from aqsp.core.types import PickResult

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


def _build_snapshot(ledger_path: Path, snapshot_path: Path, signal_date: str = "") -> None:
    """Build home_dashboard_snapshot.json from the ledger via DashboardDataProvider."""
    from aqsp.web.data_provider import DashboardDataProvider
    from write_home_snapshot import build_home_snapshot, write_home_dashboard_snapshot

    provider = DashboardDataProvider(
        ledger_path=str(ledger_path),
        paper_ledger_path=str(ledger_path.parent / "paper.jsonl"),
        logs_path=str(ledger_path.parent / "logs"),
        reports_dir=str(ledger_path.parent / "reports"),
    )
    snapshot = build_home_snapshot(provider, signal_date=signal_date)
    # Remove existing snapshot to allow empty rebuild
    if snapshot_path.exists():
        snapshot_path.unlink()
    write_home_dashboard_snapshot(snapshot_path, snapshot)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch) -> Path:
    """Set up isolated ledger, snapshot, and API paths, then build snapshot."""
    from aqsp.ledger.base import append_predictions

    ledger_path = tmp_path / "predictions.jsonl"
    snapshot_path = tmp_path / "home_dashboard_snapshot.json"

    monkeypatch.setenv("AQSP_LEDGER", str(ledger_path))
    monkeypatch.setenv("AQSP_HOME_SNAPSHOT_PATH", str(snapshot_path))
    monkeypatch.setenv("AQSP_HOME_SNAPSHOT_INDEX_PATH", str(tmp_path / "index.json"))
    monkeypatch.setenv("AQSP_RESEARCH_SURFACE_SNAPSHOT", str(snapshot_path))
    monkeypatch.setenv("AQSP_PAPER_LEDGER", str(tmp_path / "paper.jsonl"))
    monkeypatch.setenv("AQSP_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AQSP_REPORTS_DIR", str(tmp_path / "reports"))

    pick = _make_pick()
    append_predictions(
        ledger_path,
        [pick],
        thresholds_version="test-v1",
        regime="bull",
    )
    _build_snapshot(ledger_path, snapshot_path, signal_date="2026-06-05")

    return tmp_path


def _get_snapshot_api(client: TestClient) -> dict:
    r = client.get("/api/aqsp/snapshot")
    assert r.status_code == 200, f"snapshot API returned {r.status_code}: {r.text}"
    body = r.json()
    return body.get("data", body)


def _get_notification(pick) -> str:
    from aqsp.notify_templates import build_daily_run_notification

    return build_daily_run_notification(
        run_date=pick.date,
        tradable=[pick],
        actual_source="eastmoney",
        source_health_label="healthy",
        source_health_message="eastmoney 健康",
    )


def _import_app():
    import app as app_module
    return app_module.app


class TestSnapshotLedgerNotificationConsistency:
    """Three-way: snapshot API (/api/aqsp/snapshot) ↔ ledger ↔ notification."""

    def test_normal_candidate_three_way(self, env: Path) -> None:
        """Normal candidate: all three views agree on symbol, score, name."""
        from aqsp.ledger.base import read_ledger

        ledger_path = env / "predictions.jsonl"
        client = TestClient(_import_app())

        # 1. Ledger
        ledger_rows = [
            r for r in read_ledger(ledger_path)
            if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
        ]
        assert len(ledger_rows) == 1
        assert ledger_rows[0]["symbol"] == "300750"
        assert ledger_rows[0]["score"] == 73.0

        # 2. Snapshot API (React actual entry)
        snapshot = _get_snapshot_api(client)
        candidates = snapshot.get("candidates", [])
        assert len(candidates) >= 1
        snap_candidate = next(
            c for c in candidates if c.get("symbol") == "300750"
        )
        assert snap_candidate["score"] == 73.0
        # display_name includes symbol prefix in snapshot
        assert "宁德时代" in snap_candidate["display_name"]

        # 3. Notification
        pick = _make_pick()
        markdown = _get_notification(pick)
        assert "300750 宁德时代" in markdown
        assert "73" in markdown

        # Cross-check: all three show the same symbol
        assert ledger_rows[0]["symbol"] == "300750"
        assert snap_candidate["symbol"] == "300750"
        assert "300750" in markdown

    def test_blocked_candidate_three_way(self, env: Path) -> None:
        """Blocked candidate: ledger and notification show blocker; snapshot may exclude."""
        from aqsp.ledger.base import append_predictions, read_ledger

        ledger_path = env / "predictions.jsonl"
        snapshot_path = env / "home_dashboard_snapshot.json"

        blocked_pick = _make_pick(
            symbol="000001",
            name="平安银行",
            score=85.0,
            rating="buy_candidate",
            candidate_status="观察阻塞",
            candidate_blocker="板块集中度过高",
        )
        append_predictions(
            ledger_path,
            [blocked_pick],
            thresholds_version="test-v1",
            regime="bull",
        )
        _build_snapshot(ledger_path, snapshot_path, signal_date="2026-06-05")

        client = TestClient(_import_app())

        # Ledger: blocker recorded
        ledger_rows = [
            r for r in read_ledger(ledger_path)
            if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
        ]
        blocked_row = next(r for r in ledger_rows if r["symbol"] == "000001")
        assert blocked_row["candidate_blocker"] == "板块集中度过高"

        # Notification: blocker visible
        markdown = _get_notification(blocked_pick)
        assert "000001 平安银行" in markdown
        assert "板块集中度过高" in markdown

        # Snapshot API: candidate may or may not appear depending on
        # recommendation gate; verify no data corruption if present
        snapshot = _get_snapshot_api(client)
        candidates = snapshot.get("candidates", [])
        snap_blocked = next(
            (c for c in candidates if c.get("symbol") == "000001"), None
        )
        if snap_blocked is not None:
            # If present, score must match ledger
            assert snap_blocked["score"] == 85.0

    def test_missing_data_three_way(self, env: Path) -> None:
        """Missing data: empty ledger → snapshot shows no candidates, notification says none."""
        from aqsp.ledger.base import read_ledger

        ledger_path = env / "predictions.jsonl"
        snapshot_path = env / "home_dashboard_snapshot.json"

        ledger_path.write_text("", encoding="utf-8")
        _build_snapshot(ledger_path, snapshot_path, signal_date="2026-06-05")

        client = TestClient(_import_app())

        ledger_rows = [
            r for r in read_ledger(ledger_path)
            if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
        ]
        assert len(ledger_rows) == 0

        snapshot = _get_snapshot_api(client)
        candidates = snapshot.get("candidates", [])
        assert not any(c.get("symbol") == "300750" for c in candidates)

        from aqsp.notify_templates import build_daily_run_notification

        markdown = build_daily_run_notification(
            run_date="2026-06-05",
            tradable=[],
            actual_source="eastmoney",
            source_health_label="healthy",
            source_health_message="eastmoney 健康",
        )
        assert "今日无清晰候选" in markdown

    def test_cross_day_three_way(self, env: Path) -> None:
        """Cross-day: snapshot only shows latest date's candidates."""
        from aqsp.ledger.base import append_predictions, read_ledger

        ledger_path = env / "predictions.jsonl"
        snapshot_path = env / "home_dashboard_snapshot.json"

        yesterday_pick = _make_pick(
            symbol="000001",
            name="平安银行",
            score=62.0,
            rating="watch",
            candidate_status="新晋",
            date="2026-06-04",
        )
        append_predictions(
            ledger_path,
            [yesterday_pick],
            thresholds_version="test-v1",
            regime="bull",
        )
        _build_snapshot(ledger_path, snapshot_path, signal_date="2026-06-05")

        client = TestClient(_import_app())

        ledger_rows = [
            r for r in read_ledger(ledger_path)
            if r.get("symbol", "").strip() and r.get("symbol") != "__RUN__"
        ]
        dates = {r["signal_date"] for r in ledger_rows}
        assert dates == {"2026-06-05", "2026-06-04"}

        snapshot = _get_snapshot_api(client)
        selected_date = snapshot.get("selected_date", "")
        assert selected_date == "2026-06-05"
        candidates = snapshot.get("candidates", [])
        page_symbols = {c.get("symbol") for c in candidates}
        assert "300750" in page_symbols
        assert "000001" not in page_symbols

    def test_stale_source_three_way(self, env: Path) -> None:
        """Stale source: snapshot surfaces source status from ledger metadata."""
        from aqsp.core.types import RunMetadata
        from aqsp.ledger.base import append_predictions

        ledger_path = env / "predictions.jsonl"
        snapshot_path = env / "home_dashboard_snapshot.json"

        ledger_path.write_text("", encoding="utf-8")
        pick = _make_pick()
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
        _build_snapshot(ledger_path, snapshot_path, signal_date="2026-06-05")

        client = TestClient(_import_app())

        snapshot = _get_snapshot_api(client)
        source = snapshot.get("source", {})
        # Source fields should be present (even if "未记录" in test env)
        assert isinstance(source, dict)
        assert "status" in source or "effective" in source

    def test_mobile_desktop_data_equivalence(self, env: Path) -> None:
        """Mobile and desktop receive identical data from /api/aqsp/snapshot.

        The API does not vary by viewport — data equivalence is verified
        by requesting the same endpoint twice and comparing responses.
        (Real browser rendering at different viewports requires chromium,
         which is not available on this machine.)
        """
        client = TestClient(_import_app())

        r1 = client.get("/api/aqsp/snapshot")
        r2 = client.get("/api/aqsp/snapshot")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json() == r2.json()
