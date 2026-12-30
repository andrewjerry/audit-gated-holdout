"""Tests for KillSwitch and SafetyLimits."""

from __future__ import annotations

from pathlib import Path

import pytest

from audit_gated_holdout import KillSwitch, KillSwitchEngagedError, SafetyLimits


def test_kill_switch_trip_status_and_reset(tmp_path: Path) -> None:
    halt_file = tmp_path / "KILL"
    ks = KillSwitch(halt_file)
    assert ks.is_tripped() is False
    assert ks.status() is None
    ks.require_clear()

    ks.trip("operator halt")
    assert ks.is_tripped() is True
    info = ks.status()
    assert info is not None
    assert info["reason"] == "operator halt"
    assert info["ts"] != ""

    with pytest.raises(KillSwitchEngagedError):
        ks.require_clear()

    # Cross-process view sees the same halt file.
    ks_other = KillSwitch(halt_file)
    assert ks_other.is_tripped() is True
    with pytest.raises(KillSwitchEngagedError, match="operator halt"):
        ks_other.require_clear()

    ks.reset()
    assert ks.is_tripped() is False
    assert ks_other.is_tripped() is False


def test_corrupt_halt_file_fails_closed(tmp_path: Path) -> None:
    halt_file = tmp_path / "KILL"
    halt_file.write_text("not-json", encoding="utf-8")
    ks = KillSwitch(halt_file)
    assert ks.is_tripped() is True
    info = ks.status()
    assert info is not None
    assert "fail-closed" in info["reason"]
    with pytest.raises(KillSwitchEngagedError):
        ks.require_clear()


def test_safety_limits_checks() -> None:
    limits = SafetyLimits(max_trials=5, max_consecutive_failures=3, max_cost_budget=25.0)
    assert limits.check(trials=2, consecutive_failures=1, total_cost=10.0) == []

    breaches = limits.check(trials=5, consecutive_failures=3, total_cost=30.0)
    assert len(breaches) == 3

    with pytest.raises(ValueError):
        SafetyLimits(max_trials=0)
    with pytest.raises(ValueError):
        SafetyLimits(max_consecutive_failures=0)
    with pytest.raises(ValueError):
        SafetyLimits(max_cost_budget=-1.0)
