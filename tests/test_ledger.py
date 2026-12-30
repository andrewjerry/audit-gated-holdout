"""Tests for append-only SQLite ExperimentLedger."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from audit_gated_holdout import ExperimentLedger


def test_ledger_blocks_update_and_delete_triggers(tmp_path: Path) -> None:
    db_path = tmp_path / "ledger.db"
    with ExperimentLedger(db_path) as ledger:
        tid = ledger.record_trial(
            candidate_id="cand-1",
            params={"temp": 0.2},
            metrics={"score": 0.85},
            primary_metric="score",
            cost=1.5,
        )
        did = ledger.record_decision(
            trial_id=tid,
            promoted=True,
            reasons=("cleared all gates",),
            trial_count=1,
            deflated_score=0.85,
        )
        assert ledger.count_trials() == 1
        assert ledger.total_cost() == pytest.approx(1.5)
        assert ledger.get_trial(tid) is not None
        assert len(ledger.list_decisions()) == 1

    conn = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE trials SET primary_value = 999.0 WHERE id = ?", (tid,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM trials WHERE id = ?", (tid,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE decisions SET promoted = 0 WHERE id = ?", (did,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM decisions WHERE id = ?", (did,))
    finally:
        conn.close()


def test_ledger_tracks_consecutive_failures_and_promotions(tmp_path: Path) -> None:
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        t1 = ledger.record_trial(
            candidate_id="c1", params={}, metrics={"score": 0.9}, primary_metric="score"
        )
        ledger.record_decision(trial_id=t1, promoted=True, reasons=("ok",), trial_count=1)
        assert ledger.consecutive_failures() == 0
        assert ledger.recent_promotions(within_days=7) == 1

        t2 = ledger.record_trial(
            candidate_id="c2", params={}, metrics={"score": 0.5}, primary_metric="score"
        )
        ledger.record_decision(trial_id=t2, promoted=False, reasons=("low",), trial_count=2)
        t3 = ledger.record_trial(
            candidate_id="c3", params={}, metrics={"score": 0.6}, primary_metric="score"
        )
        ledger.record_decision(trial_id=t3, promoted=False, reasons=("low",), trial_count=3)
        assert ledger.consecutive_failures() == 2
