"""Non-bypassable promotion gate with multiple-testing deflation.

This module MUST NOT import ``audit_gated_holdout.holdout``. Promotion is a
pure return value (:class:`GateDecision`) recorded in the append-only ledger;
there is no caller-invokable ``promote()`` side effect.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from audit_gated_holdout.ledger import ExperimentLedger
from audit_gated_holdout.limits import KillSwitch, SafetyLimits

_EULER_MASCHERONI = 0.5772156649015329
_SQRT2 = math.sqrt(2.0)


def normal_cdf(z: float) -> float:
    """Standard normal cumulative distribution function via ``math.erf``."""
    return 0.5 * (1.0 + math.erf(z / _SQRT2))


def normal_ppf(p: float) -> float:
    """Inverse standard normal CDF via bisection (pure stdlib, ~1e-12 precision)."""
    if not (0.0 < p < 1.0):
        raise ValueError("Probability p must lie strictly in (0, 1).")
    lo, hi = -10.0, 10.0
    for _ in range(70):
        mid = 0.5 * (lo + hi)
        if normal_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def expected_max_z(trial_count: int) -> float:
    """Expected maximum of ``trial_count`` i.i.d. standard normal scores under the null."""
    n = max(int(trial_count), 1)
    if n == 1:
        return 0.0
    z1 = normal_ppf(1.0 - 1.0 / n)
    z2 = normal_ppf(1.0 - 1.0 / (n * math.e))
    return (1.0 - _EULER_MASCHERONI) * z1 + _EULER_MASCHERONI * z2


def multiple_testing_penalty(trial_count: int, scale: float) -> float:
    """Deflation penalty growing with the number of recorded trials."""
    if scale <= 0.0 or trial_count <= 1:
        return 0.0
    return scale * expected_max_z(trial_count)


@dataclass(frozen=True)
class PromotionPolicy:
    """Declarative thresholds a candidate evaluation must clear to be promoted."""

    primary_metric: str = "score"
    min_score: float = 0.0
    min_lift_over_baseline: float = 0.0
    min_split_consistency: float = 0.75
    max_metric_regressions: dict[str, float] = field(default_factory=dict)
    multiple_testing_penalty_scale: float = 0.02
    max_promotions_per_week: int | None = None

    def __post_init__(self) -> None:
        if not self.primary_metric.strip():
            raise ValueError("primary_metric must be non-empty.")
        if not (0.0 <= self.min_split_consistency <= 1.0):
            raise ValueError("min_split_consistency must lie in [0, 1].")
        if (
            not math.isfinite(self.multiple_testing_penalty_scale)
            or self.multiple_testing_penalty_scale < 0.0
        ):
            raise ValueError("multiple_testing_penalty_scale must be finite and >= 0.")


@dataclass(frozen=True)
class EvaluationRun:
    """Candidate metrics computed strictly on non-holdout validation data."""

    candidate_id: str
    metrics: dict[str, float]
    fold_scores: tuple[float, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    cost: float = 0.0


@dataclass(frozen=True)
class GateDecision:
    """Immutable outcome of evaluating a candidate against a promotion policy."""

    promoted: bool
    reasons: tuple[str, ...]
    metrics: dict[str, float]
    trial_count: int
    deflated_score: float
    trial_id: int


class PromotionGate:
    """Evaluates candidates against policy, trial-count deflation, and safety limits."""

    def __init__(
        self,
        policy: PromotionPolicy,
        ledger: ExperimentLedger,
        *,
        kill_switch: KillSwitch | None = None,
        limits: SafetyLimits | None = None,
    ) -> None:
        self.policy = policy
        self.ledger = ledger
        self.kill_switch = kill_switch
        self.limits = limits

    def evaluate(
        self,
        candidate: EvaluationRun,
        *,
        baseline_metrics: dict[str, float] | None = None,
    ) -> GateDecision:
        """Evaluate ``candidate`` and record the trial and decision in the ledger."""
        if self.kill_switch is not None:
            self.kill_switch.require_clear()

        current_trials = self.ledger.count_trials()
        if self.limits is not None:
            breaches = self.limits.check(
                trials=current_trials,
                consecutive_failures=self.ledger.consecutive_failures(),
                total_cost=self.ledger.total_cost() + candidate.cost,
            )
            if breaches:
                return GateDecision(
                    promoted=False,
                    reasons=tuple(breaches),
                    metrics=dict(candidate.metrics),
                    trial_count=current_trials,
                    deflated_score=0.0,
                    trial_id=0,
                )

        primary = self.policy.primary_metric
        raw_score = candidate.metrics.get(primary)
        if raw_score is None or not math.isfinite(raw_score):
            trial_id = self.ledger.record_trial(
                candidate_id=candidate.candidate_id,
                params=candidate.params,
                metrics={},
                primary_metric=primary,
                cost=candidate.cost,
            )
            trial_count = self.ledger.count_trials()
            missing_reasons: tuple[str, ...] = (
                f"missing or non-finite primary metric {primary!r}",
            )
            self.ledger.record_decision(
                trial_id=trial_id,
                promoted=False,
                reasons=missing_reasons,
                trial_count=trial_count,
                deflated_score=None,
            )
            return GateDecision(
                promoted=False,
                reasons=missing_reasons,
                metrics=dict(candidate.metrics),
                trial_count=trial_count,
                deflated_score=0.0,
                trial_id=trial_id,
            )

        trial_id = self.ledger.record_trial(
            candidate_id=candidate.candidate_id,
            params=candidate.params,
            metrics=candidate.metrics,
            primary_metric=primary,
            cost=candidate.cost,
        )
        trial_count = self.ledger.count_trials()
        penalty = multiple_testing_penalty(trial_count, self.policy.multiple_testing_penalty_scale)
        deflated = raw_score - penalty

        failures: list[str] = []

        if deflated < self.policy.min_score:
            failures.append(
                f"deflated {primary}={deflated:.4f} (raw={raw_score:.4f}, penalty={penalty:.4f}, "
                f"trials={trial_count}) < min_score={self.policy.min_score:.4f}"
            )

        baseline_primary = baseline_metrics.get(primary) if baseline_metrics is not None else None
        if baseline_primary is not None:
            lift = deflated - baseline_primary
            if lift < self.policy.min_lift_over_baseline:
                failures.append(
                    f"deflated lift={lift:.4f} < min_lift_over_baseline="
                    f"{self.policy.min_lift_over_baseline:.4f} "
                    f"(trials={trial_count}, penalty={penalty:.4f})"
                )

        if self.policy.min_split_consistency > 0.0:
            if not candidate.fold_scores:
                failures.append("missing fold_scores required for split consistency check")
            else:
                fold_threshold = (
                    baseline_primary if baseline_primary is not None else self.policy.min_score
                )
                passing_folds = sum(
                    1 for s in candidate.fold_scores if math.isfinite(s) and s >= fold_threshold
                )
                consistency = passing_folds / len(candidate.fold_scores)
                if consistency < self.policy.min_split_consistency:
                    failures.append(
                        f"split consistency={consistency:.2f} "
                        f"< min_split_consistency={self.policy.min_split_consistency:.2f}"
                    )

        if baseline_metrics is not None:
            for metric_name, max_increase in self.policy.max_metric_regressions.items():
                if metric_name not in baseline_metrics:
                    continue
                cand_val = candidate.metrics.get(metric_name)
                if cand_val is None or not math.isfinite(cand_val):
                    failures.append(f"missing or non-finite guarded metric {metric_name!r}")
                    continue
                delta = cand_val - baseline_metrics[metric_name]
                if delta > max_increase:
                    failures.append(
                        f"metric regression on {metric_name!r}: delta={delta:.4f} > "
                        f"max_allowed={max_increase:.4f}"
                    )

        if (
            self.policy.max_promotions_per_week is not None
            and self.ledger.recent_promotions(within_days=7) >= self.policy.max_promotions_per_week
        ):
            failures.append(
                f"promotion rate limit reached ({self.policy.max_promotions_per_week}/week)"
            )

        promoted = len(failures) == 0
        reasons: tuple[str, ...] = (
            (f"promoted: {primary}={raw_score:.4f}, deflated={deflated:.4f}, trials={trial_count}",)
            if promoted
            else tuple(failures)
        )
        self.ledger.record_decision(
            trial_id=trial_id,
            promoted=promoted,
            reasons=reasons,
            trial_count=trial_count,
            deflated_score=deflated,
        )
        return GateDecision(
            promoted=promoted,
            reasons=reasons,
            metrics=dict(candidate.metrics),
            trial_count=trial_count,
            deflated_score=deflated,
            trial_id=trial_id,
        )
