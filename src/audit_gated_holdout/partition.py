"""Disjoint three-way dataset partitioning that keeps holdout invisible to agents.

``DatasetPartitioner.agent_visible`` exposes ``TRAIN`` and ``VALIDATION`` only.
Requesting ``Partition.HOLDOUT`` raises :class:`PermissionError` by design; the
holdout slice can only be reached via :meth:`DatasetPartitioner.holdout_vault`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Generic, TypeVar

from audit_gated_holdout.holdout import DEFAULT_ACCESS_LOG, HoldoutVault

T = TypeVar("T")


class Partition(StrEnum):
    TRAIN = "train"
    VALIDATION = "validation"
    HOLDOUT = "holdout"


@dataclass(frozen=True)
class PartitionSpec:
    """Fractions for disjoint TRAIN / VALIDATION / HOLDOUT splits."""

    train_ratio: float = 0.6
    validation_ratio: float = 0.2
    holdout_ratio: float = 0.2

    def __post_init__(self) -> None:
        ratios = (self.train_ratio, self.validation_ratio, self.holdout_ratio)
        if any(not math.isfinite(r) or r <= 0.0 for r in ratios):
            raise ValueError("All partition ratios must be finite numbers greater than 0.")
        total = sum(ratios)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Partition ratios must sum to 1.0 (got {total:.8f}).")


class DatasetPartitioner(Generic[T]):
    """Splits an ordered sequence into disjoint TRAIN, VALIDATION, and HOLDOUT slices."""

    def __init__(self, items: Sequence[T], spec: PartitionSpec | None = None) -> None:
        self.spec = spec if spec is not None else PartitionSpec()
        frozen = tuple(items)
        n = len(frozen)
        if n < 3:
            raise ValueError("At least 3 items are required to form non-empty 3-way splits.")

        train_end = max(1, min(n - 2, int(n * self.spec.train_ratio)))
        remaining = n - train_end
        val_size = max(1, min(remaining - 1, int(n * self.spec.validation_ratio)))
        val_end = train_end + val_size

        self._train = frozen[:train_end]
        self._validation = frozen[train_end:val_end]
        self._holdout = frozen[val_end:]

    def counts(self) -> dict[Partition, int]:
        """Return item counts per partition without exposing holdout contents."""
        return {
            Partition.TRAIN: len(self._train),
            Partition.VALIDATION: len(self._validation),
            Partition.HOLDOUT: len(self._holdout),
        }

    def agent_visible(self, partition: Partition | None = None) -> tuple[T, ...]:
        """Return ``TRAIN``, ``VALIDATION``, or both combined. Rejects ``HOLDOUT``."""
        if partition is None:
            return self._train + self._validation
        if partition is Partition.TRAIN:
            return self._train
        if partition is Partition.VALIDATION:
            return self._validation
        raise PermissionError(
            f"Partition {partition!r} is not agent-visible. "
            "Use holdout_vault() with a human-minted HoldoutAccessToken instead."
        )

    def holdout_vault(
        self,
        *,
        dataset_id: str = "default",
        access_log: str | Path = DEFAULT_ACCESS_LOG,
    ) -> HoldoutVault[tuple[T, ...]]:
        """Wrap the holdout slice in an audit-gated :class:`HoldoutVault`."""
        return HoldoutVault(self._holdout, dataset_id=dataset_id, access_log=access_log)
