# audit-gated-holdout

[![CI](https://github.com/andrewjerry/audit-gated-holdout/actions/workflows/ci.yml/badge.svg)](https://github.com/andrewjerry/audit-gated-holdout/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/andrewjerry/audit-gated-holdout)](https://github.com/andrewjerry/audit-gated-holdout/releases)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

Zero-dependency Python library that isolates evaluation holdout data behind single-use capability tokens, fsync'd hash-chained audit logs, append-only SQLite trial accounting, and non-bypassable promotion gates so autonomous agent loops cannot contaminate or p-hack their own benchmarks.

## Quickstart

```bash
uv add audit-gated-holdout
# or: pip install audit-gated-holdout
```

```python
from audit_gated_holdout import (
    DatasetPartitioner,
    EvaluationRun,
    ExperimentLedger,
    PromotionGate,
    PromotionPolicy,
    request_human_holdout_access,
    verify_audit_log,
)

partitioner = DatasetPartitioner([f"sample-{i}" for i in range(10)])
visible = partitioner.agent_visible()  # TRAIN + VALIDATION only; HOLDOUT raises PermissionError

with ExperimentLedger("var/ledger.db") as ledger:
    gate = PromotionGate(PromotionPolicy(primary_metric="score", min_score=0.75), ledger)
    decision = gate.evaluate(
        EvaluationRun("candidate-v1", {"score": 0.86}, fold_scores=(0.83, 0.85, 0.87, 0.89)),
        baseline_metrics={"score": 0.80},
    )
    print(
        f"promoted={decision.promoted} trials={decision.trial_count} deflated={decision.deflated_score:.4f}"
    )

vault = partitioner.holdout_vault(dataset_id="eval-v1", access_log="var/holdout_access.jsonl")
token = request_human_holdout_access("reviewer@example.com", "release verification")
holdout = vault.unlock(token)
audit = verify_audit_log("var/holdout_access.jsonl")
print(f"holdout_count={len(holdout)} audit_valid={audit.valid} entries={audit.entry_count}")
```

Verified output from `uv run python examples/quickstart.py`:

```text
agent_visible_count=8
promoted=True trials=1 deflated_score=0.8600
holdout_count=2 audit_valid=True entries=1
```

## Scope & Non-Goals

**Does**

- Isolates evaluation holdout data behind single-use, sentinel-minted `HoldoutAccessToken` capabilities and appends an `os.fsync()`-flushed, SHA-256 hash-chained JSONL audit entry before returning holdout payloads.
- Records candidate experiment trials, evaluation metrics, and promotion decisions in an append-only SQLite `ExperimentLedger` (`WAL`, `SYNCHRONOUS = FULL`, triggers blocking `UPDATE`/`DELETE`).
- Evaluates promotion candidates through a non-bypassable `PromotionGate` with multiple-testing deflation from recorded trial counts and fail-closed `KillSwitch` / `SafetyLimits` checks.

**Does not**

- Execute model training, inference, deployment, or any external side effects when a gate returns `promoted=True`.
- Defend against an attacker with arbitrary code execution in the same Python process or direct filesystem write access to rewrite both datasets and audit logs.
- Replace distributed RBAC, HSM-backed signing, or external WORM audit storage in multi-tenant production environments.

## Design Notes

- **Module boundary enforcement:** `gates.py` never imports `holdout.py` (verified by an AST test in `tests/test_holdout.py`), and `GateDecision` is a frozen dataclass with no `promote()` method.
- **Fail-closed defaults:** Corrupt audit logs block holdout release, corrupt halt files evaluate as tripped, non-finite metrics (`NaN`/`inf`) and missing `fold_scores` are rejected, and SQLite triggers abort `UPDATE`/`DELETE` mutations on committed ledger rows.
- **Zero runtime dependencies:** Uses Python 3.11+ standard library only (`sqlite3`, `hashlib`, `hmac`, `json`, `os`, `math`, `dataclasses`, `enum`, `pathlib`, `threading`, `uuid`, `datetime`).

## Status

Active v0.x — APIs may shift before v1.0.

## License

Licensed under the [Apache License 2.0](LICENSE). Copyright 2026 Andrew Jerry.
