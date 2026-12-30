"""Executable quickstart exercising the public audit-gated-holdout API."""

from __future__ import annotations

import tempfile
from pathlib import Path

from audit_gated_holdout import (
    DatasetPartitioner,
    EvaluationRun,
    ExperimentLedger,
    KillSwitch,
    PartitionSpec,
    PromotionGate,
    PromotionPolicy,
    SafetyLimits,
    request_human_holdout_access,
    verify_audit_log,
)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        access_log = root / "holdout_access.jsonl"
        ledger_db = root / "ledger.db"
        kill_file = root / "KILL"

        dataset = [f"sample-{i}" for i in range(10)]
        partitioner = DatasetPartitioner(dataset, PartitionSpec(0.6, 0.2, 0.2))
        visible = partitioner.agent_visible()
        print(f"agent_visible_count={len(visible)}")

        policy = PromotionPolicy(
            primary_metric="score",
            min_score=0.75,
            min_lift_over_baseline=0.02,
            min_split_consistency=0.75,
            max_metric_regressions={"error_rate": 0.01},
            multiple_testing_penalty_scale=0.02,
        )
        kill_switch = KillSwitch(kill_file)
        limits = SafetyLimits(max_trials=50, max_consecutive_failures=5, max_cost_budget=100.0)

        with ExperimentLedger(ledger_db) as ledger:
            gate = PromotionGate(policy, ledger, kill_switch=kill_switch, limits=limits)
            decision = gate.evaluate(
                EvaluationRun(
                    candidate_id="candidate-v1",
                    metrics={"score": 0.86, "error_rate": 0.02},
                    fold_scores=(0.83, 0.85, 0.87, 0.89),
                    params={"temperature": 0.2},
                    cost=1.25,
                ),
                baseline_metrics={"score": 0.80, "error_rate": 0.02},
            )
            print(
                f"promoted={decision.promoted} trials={decision.trial_count} "
                f"deflated_score={decision.deflated_score:.4f}"
            )

        vault = partitioner.holdout_vault(dataset_id="eval-v1", access_log=access_log)
        token = request_human_holdout_access("reviewer@example.com", "release verification")
        holdout = vault.unlock(token)
        audit = verify_audit_log(access_log)
        print(f"holdout_count={len(holdout)} audit_valid={audit.valid} entries={audit.entry_count}")


if __name__ == "__main__":
    main()
