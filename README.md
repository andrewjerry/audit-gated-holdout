# audit-gated-holdout

[![CI](https://github.com/andrewjerry/audit-gated-holdout/actions/workflows/ci.yml/badge.svg)](https://github.com/andrewjerry/audit-gated-holdout/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/audit-gated-holdout)](https://pypi.org/project/audit-gated-holdout/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Isolates evaluation holdout data behind single-use capability tokens, fsync'd hash-chained audit logs, append-only SQLite trial accounting, and non-bypassable promotion gates. Keeps autonomous agent loops from contaminating or p-hacking their own benchmarks.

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
        f"promoted={decision.promoted} trials={decision.trial_count} "
        f"deflated={decision.deflated_score:.4f}"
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

## Scope

Guards holdout partitions behind single-use `HoldoutAccessToken` capabilities with an `os.fsync()`-flushed, SHA-256 hash-chained JSONL audit entry written before data is returned. Records experiment trials and decisions in an append-only SQLite `ExperimentLedger` (`WAL`, `SYNCHRONOUS = FULL`, triggers blocking `UPDATE`/`DELETE`), and evaluates candidates through `PromotionGate` with trial-count deflation plus `KillSwitch` / `SafetyLimits` checks.

Model training, deployment side effects, multi-tenant RBAC, HSM-backed signing, and external WORM storage are out of scope. Same-process arbitrary code execution or direct filesystem write access to rewrite both datasets and logs is outside the threat model.

## Design Notes

- **Module boundary enforcement:** `gates.py` never imports `holdout.py` (enforced by an AST test in `tests/test_holdout.py`), and `GateDecision` is a frozen dataclass without a `promote()` method.
- **Serialized audit chain:** `_append_audit_entry()` locks chain-head reads, writes, and `fsync` under both a `threading.Lock` and `fcntl.flock(LOCK_EX)` (when available) so concurrent `unlock()` calls cannot fork the hash chain.
- **Fail-closed defaults:** Corrupt audit logs block holdout release, corrupt halt files evaluate as tripped, non-finite metrics (`NaN`/`inf`) and missing `fold_scores` are rejected, and SQLite triggers abort `UPDATE`/`DELETE` mutations on committed ledger rows.
- **Zero runtime dependencies:** Python 3.11+ standard library only.

## Related

- [`agent-boundary-guard`](https://github.com/andrewjerry/agent-boundary-guard): reusable CLI, Claude Code `PostToolUse` hook, and GitHub Action for AST-enforcing module boundaries like `gates.py` vs `holdout.py`.

## Status

Pre-1.0 (`v0.x`). APIs may change before `v1.0`.

## License

Licensed under the [Apache License 2.0](LICENSE).
