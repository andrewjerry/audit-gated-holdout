"""Append-only SQLite experiment ledger with trial accounting.

Uses WAL mode, ``SYNCHRONOUS = FULL``, and SQLite triggers to block ``UPDATE``
and ``DELETE`` on committed trial and decision records. Recording every trial
gives promotion gates an honest trial count for multiple-testing deflation.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trials (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ts             TEXT NOT NULL,
    candidate_id   TEXT NOT NULL,
    params_json    TEXT NOT NULL,
    metrics_json   TEXT NOT NULL,
    primary_metric TEXT NOT NULL,
    primary_value  REAL NOT NULL,
    cost           REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS decisions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ts             TEXT NOT NULL,
    trial_id       INTEGER NOT NULL,
    promoted       INTEGER NOT NULL CHECK (promoted IN (0, 1)),
    reasons_json   TEXT NOT NULL,
    trial_count    INTEGER NOT NULL,
    deflated_score REAL,
    FOREIGN KEY (trial_id) REFERENCES trials(id)
);

CREATE TRIGGER IF NOT EXISTS trials_no_update
BEFORE UPDATE ON trials
BEGIN
    SELECT RAISE(ABORT, 'trials table is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trials_no_delete
BEFORE DELETE ON trials
BEGIN
    SELECT RAISE(ABORT, 'trials table is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_update
BEFORE UPDATE ON decisions
BEGIN
    SELECT RAISE(ABORT, 'decisions table is append-only');
END;

CREATE TRIGGER IF NOT EXISTS decisions_no_delete
BEFORE DELETE ON decisions
BEGIN
    SELECT RAISE(ABORT, 'decisions table is append-only');
END;
"""


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


class ExperimentLedger:
    """Append-only SQLite store for candidate trials and promotion decisions."""

    def __init__(self, db_path: str | Path = "var/ledger.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA synchronous = FULL;")
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ExperimentLedger:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def count_trials(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM trials").fetchone()
        return int(row[0])

    def total_cost(self) -> float:
        row = self._conn.execute("SELECT COALESCE(SUM(cost), 0.0) FROM trials").fetchone()
        return float(row[0])

    def consecutive_failures(self) -> int:
        """Count trailing rejected decisions since the most recent promotion."""
        rows = self._conn.execute("SELECT promoted FROM decisions ORDER BY id DESC").fetchall()
        failures = 0
        for row in rows:
            if int(row[0]) == 1:
                break
            failures += 1
        return failures

    def record_trial(
        self,
        *,
        candidate_id: str,
        params: dict[str, Any],
        metrics: dict[str, float],
        primary_metric: str,
        cost: float = 0.0,
    ) -> int:
        cur = self._conn.execute(
            "INSERT INTO trials "
            "(ts, candidate_id, params_json, metrics_json, primary_metric, primary_value, cost) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                _utc_now(),
                candidate_id,
                json.dumps(params, sort_keys=True),
                json.dumps(metrics, sort_keys=True),
                primary_metric,
                float(metrics.get(primary_metric, 0.0)),
                float(cost),
            ),
        )
        self._conn.commit()
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return a row id for inserted trial.")
        return int(cur.lastrowid)

    def get_trial(self, trial_id: int) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
        if row is None:
            return None
        record = dict(row)
        record["params"] = json.loads(record.pop("params_json"))
        record["metrics"] = json.loads(record.pop("metrics_json"))
        return record

    def record_decision(
        self,
        *,
        trial_id: int,
        promoted: bool,
        reasons: Sequence[str],
        trial_count: int,
        deflated_score: float | None = None,
    ) -> int:
        cur = self._conn.execute(
            "INSERT INTO decisions "
            "(ts, trial_id, promoted, reasons_json, trial_count, deflated_score) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                _utc_now(),
                trial_id,
                1 if promoted else 0,
                json.dumps(list(reasons)),
                int(trial_count),
                deflated_score,
            ),
        )
        self._conn.commit()
        if cur.lastrowid is None:
            raise RuntimeError("SQLite did not return a row id for inserted decision.")
        return int(cur.lastrowid)

    def list_decisions(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT d.*, t.candidate_id, t.primary_metric, t.primary_value "
            "FROM decisions d JOIN trials t ON t.id = d.trial_id "
            "ORDER BY d.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            record["promoted"] = bool(record["promoted"])
            record["reasons"] = json.loads(record.pop("reasons_json"))
            results.append(record)
        return results

    def recent_promotions(self, within_days: int = 7) -> int:
        cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=within_days)).isoformat()
        row = self._conn.execute(
            "SELECT COUNT(*) FROM decisions WHERE promoted = 1 AND ts >= ?",
            (cutoff,),
        ).fetchone()
        return int(row[0])
