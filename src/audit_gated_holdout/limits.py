"""Fail-closed kill switch and operational safety limits for autonomous loops."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_KILL_FILE = Path("var/KILL")


class KillSwitchEngagedError(RuntimeError):
    """Raised when an operation is attempted while the kill switch is tripped."""


class KillSwitch:
    """File-backed and programmatic kill switch.

    Persisting the halt file allows an external operator or watchdog process to
    halt an autonomous evaluation loop across restarts. Corrupt or unreadable
    halt files fail closed and are treated as tripped.
    """

    def __init__(self, path: str | Path = DEFAULT_KILL_FILE) -> None:
        self.path = Path(path)
        self._tripped_reason: str | None = None
        self._tripped_at: str | None = None

    def trip(self, reason: str = "manual") -> None:
        """Engage the kill switch with a reason and UTC timestamp."""
        cleaned = reason.strip() or "manual"
        ts = dt.datetime.now(dt.UTC).isoformat()
        self._tripped_reason = cleaned
        self._tripped_at = ts

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"reason": cleaned, "ts": ts}, sort_keys=True)
        with self.path.open("w", encoding="utf-8") as fh:
            fh.write(payload + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def reset(self) -> None:
        """Clear both the programmatic flag and the halt file."""
        self._tripped_reason = None
        self._tripped_at = None
        self.path.unlink(missing_ok=True)

    def is_tripped(self) -> bool:
        """Return True if tripped programmatically or if the halt file exists."""
        return self._tripped_reason is not None or self.path.exists()

    def status(self) -> dict[str, str] | None:
        """Return reason and timestamp when tripped, or None when clear."""
        if self._tripped_reason is not None:
            return {
                "reason": self._tripped_reason,
                "ts": self._tripped_at or "",
            }
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"reason": "unreadable halt file (fail-closed)", "ts": ""}
        if not isinstance(data, dict):
            return {"reason": "invalid halt file payload (fail-closed)", "ts": ""}
        return {
            "reason": str(data.get("reason", "halt file present")),
            "ts": str(data.get("ts", "")),
        }

    def require_clear(self) -> None:
        """Raise :class:`KillSwitchEngagedError` if the kill switch is tripped."""
        info = self.status()
        if info is not None:
            raise KillSwitchEngagedError(f"Kill switch engaged: {info['reason']}")


@dataclass(frozen=True)
class SafetyLimits:
    """Hard bounds preventing runaway trial counts, failure loops, or spend."""

    max_trials: int = 100
    max_consecutive_failures: int = 10
    max_cost_budget: float = 1000.0

    def __post_init__(self) -> None:
        if self.max_trials < 1:
            raise ValueError("max_trials must be >= 1.")
        if self.max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures must be >= 1.")
        if not math.isfinite(self.max_cost_budget) or self.max_cost_budget < 0.0:
            raise ValueError("max_cost_budget must be finite and >= 0.")

    def check(
        self,
        *,
        trials: int,
        consecutive_failures: int,
        total_cost: float,
    ) -> list[str]:
        """Return descriptions of any breached safety limits."""
        breaches: list[str] = []
        if trials >= self.max_trials:
            breaches.append(
                f"safety limit reached: trials={trials} >= max_trials={self.max_trials}"
            )
        if consecutive_failures >= self.max_consecutive_failures:
            breaches.append(
                f"safety limit reached: consecutive_failures={consecutive_failures} "
                f">= max_consecutive_failures={self.max_consecutive_failures}"
            )
        if not math.isfinite(total_cost) or total_cost > self.max_cost_budget:
            breaches.append(
                f"safety limit reached: total_cost={total_cost:.4f} "
                f"> max_cost_budget={self.max_cost_budget:.4f}"
            )
        return breaches
