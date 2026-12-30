"""Tests for PromotionGate, multiple-testing deflation, and fail-closed checks."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from audit_gated_holdout import (
    EvaluationRun,
    ExperimentLedger,
    KillSwitch,
    KillSwitchEngagedError,
    PromotionGate,
    PromotionPolicy,
    SafetyLimits,
    expected_max_z,
    multiple_testing_penalty,
)


def test_candidate_promotes_and_decision_is_immutable(tmp_path: Path) -> None:
    policy = PromotionPolicy(
        primary_metric="score",
        min_score=0.75,
        min_lift_over_baseline=0.02,
        min_split_consistency=0.75,
        max_metric_regressions={"error_rate": 0.01},
        multiple_testing_penalty_scale=0.02,
    )
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        gate = PromotionGate(policy, ledger)
        decision = gate.evaluate(
            EvaluationRun(
                candidate_id="cand-a",
                metrics={"score": 0.85, "error_rate": 0.02},
                fold_scores=(0.82, 0.84, 0.86, 0.88),
            ),
            baseline_metrics={"score": 0.80, "error_rate": 0.02},
        )
        assert decision.promoted is True
        assert decision.trial_count == 1
        assert not hasattr(decision, "promote")
        with pytest.raises(FrozenInstanceError):
            decision.promoted = False  # type: ignore[misc]


def test_multiple_testing_penalty_rejects_lucky_candidate_after_many_trials(
    tmp_path: Path,
) -> None:
    policy = PromotionPolicy(
        primary_metric="score",
        min_score=0.78,
        min_lift_over_baseline=0.01,
        min_split_consistency=0.75,
        multiple_testing_penalty_scale=0.03,
    )
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        for i in range(49):
            ledger.record_trial(
                candidate_id=f"noise-{i}",
                params={"idx": i},
                metrics={"score": 0.50},
                primary_metric="score",
            )
        gate = PromotionGate(policy, ledger)
        # Raw score clears min_score (0.82 > 0.78) and baseline (0.82 > 0.78),
        # but after 50 trials the deflation penalty pushes it below threshold.
        decision = gate.evaluate(
            EvaluationRun(
                candidate_id="lucky-50",
                metrics={"score": 0.82},
                fold_scores=(0.82, 0.81, 0.83, 0.82),
            ),
            baseline_metrics={"score": 0.78},
        )
        assert decision.trial_count == 50
        assert decision.promoted is False
        assert decision.deflated_score < 0.78
        assert any("deflated" in reason for reason in decision.reasons)
        assert expected_max_z(50) > expected_max_z(5)
        assert multiple_testing_penalty(50, 0.03) > multiple_testing_penalty(1, 0.03)


def test_non_finite_metric_and_missing_folds_fail_closed(tmp_path: Path) -> None:
    policy = PromotionPolicy(primary_metric="score", min_score=0.5, min_split_consistency=0.75)
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        gate = PromotionGate(policy, ledger)

        nan_decision = gate.evaluate(
            EvaluationRun(
                candidate_id="nan-cand",
                metrics={"score": float("nan")},
                fold_scores=(0.9, 0.9),
            )
        )
        assert nan_decision.promoted is False
        assert any("non-finite" in r for r in nan_decision.reasons)

        no_folds = gate.evaluate(
            EvaluationRun(candidate_id="no-folds", metrics={"score": 0.9}, fold_scores=())
        )
        assert no_folds.promoted is False
        assert any("fold_scores" in r for r in no_folds.reasons)


def test_metric_regression_and_rate_limit_reject(tmp_path: Path) -> None:
    policy = PromotionPolicy(
        primary_metric="score",
        min_score=0.7,
        min_split_consistency=0.5,
        max_metric_regressions={"latency_ms": 10.0},
        multiple_testing_penalty_scale=0.0,
        max_promotions_per_week=1,
    )
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        gate = PromotionGate(policy, ledger)

        regressed = gate.evaluate(
            EvaluationRun(
                candidate_id="slow-cand",
                metrics={"score": 0.9, "latency_ms": 150.0},
                fold_scores=(0.9, 0.9),
            ),
            baseline_metrics={"score": 0.8, "latency_ms": 100.0},
        )
        assert regressed.promoted is False
        assert any("regression" in r for r in regressed.reasons)

        first = gate.evaluate(
            EvaluationRun(
                candidate_id="good-1",
                metrics={"score": 0.9, "latency_ms": 105.0},
                fold_scores=(0.9, 0.9),
            ),
            baseline_metrics={"score": 0.8, "latency_ms": 100.0},
        )
        assert first.promoted is True

        second = gate.evaluate(
            EvaluationRun(
                candidate_id="good-2",
                metrics={"score": 0.92, "latency_ms": 102.0},
                fold_scores=(0.92, 0.91),
            ),
            baseline_metrics={"score": 0.8, "latency_ms": 100.0},
        )
        assert second.promoted is False
        assert any("rate limit" in r for r in second.reasons)


def test_tripped_kill_switch_blocks_evaluation(tmp_path: Path) -> None:
    ks = KillSwitch(tmp_path / "KILL")
    ks.trip("anomaly detected")
    policy = PromotionPolicy(primary_metric="score", min_score=0.5)
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        gate = PromotionGate(policy, ledger, kill_switch=ks)
        with pytest.raises(KillSwitchEngagedError, match="anomaly detected"):
            gate.evaluate(
                EvaluationRun(
                    candidate_id="blocked",
                    metrics={"score": 0.99},
                    fold_scores=(0.99, 0.99),
                )
            )
        assert ledger.count_trials() == 0


def test_safety_limits_block_promotion_fail_closed(tmp_path: Path) -> None:
    limits = SafetyLimits(max_trials=1, max_consecutive_failures=5, max_cost_budget=10.0)
    policy = PromotionPolicy(primary_metric="score", min_score=0.5, min_split_consistency=0.0)
    with ExperimentLedger(tmp_path / "ledger.db") as ledger:
        gate = PromotionGate(policy, ledger, limits=limits)
        first = gate.evaluate(
            EvaluationRun(candidate_id="c1", metrics={"score": 0.9}, cost=2.0),
        )
        assert first.promoted is True

        second = gate.evaluate(
            EvaluationRun(candidate_id="c2", metrics={"score": 0.95}, cost=2.0),
        )
        assert second.promoted is False
        assert any("max_trials" in r for r in second.reasons)
