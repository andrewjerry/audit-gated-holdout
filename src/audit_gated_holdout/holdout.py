"""Capability-token holdout isolation with fsync-flushed, hash-chained audit logging.

Holdout payloads should never influence candidate selection. Access requires a
single-use ``HoldoutAccessToken`` minted via ``request_human_holdout_access``.
Before any data is returned, an ``os.fsync``-flushed, SHA-256 hash-chained JSONL
entry is appended to the audit log.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

T = TypeVar("T")

DEFAULT_ACCESS_LOG = Path("var/holdout_access.jsonl")
GENESIS_HASH = "0" * 64

# Private sentinel proving a token originated from request_human_holdout_access.
_MINT_KEY = object()
_CONSUME_LOCK = threading.Lock()
_AUDIT_LOG_LOCK = threading.Lock()
_CONSUMED_TOKEN_IDS: set[str] = set()


class HoldoutAccessError(PermissionError):
    """Raised on unauthorized, forged, replayed, or unloggable holdout access."""


@dataclass(frozen=True)
class AuditLogVerification:
    """Result of verifying a hash-chained holdout access JSONL audit log."""

    valid: bool
    entry_count: int
    head_hash: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class HoldoutAccessToken:
    """Single-use capability proving deliberate human holdout access.

    Direct construction raises :class:`HoldoutAccessError`. Always mint via
    :func:`request_human_holdout_access`.
    """

    operator: str
    reason: str
    issued_at: dt.datetime
    token_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    _mint: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._mint is not _MINT_KEY:
            raise HoldoutAccessError(
                "HoldoutAccessToken cannot be constructed directly. "
                "Use request_human_holdout_access(operator, reason)."
            )

    @property
    def is_consumed(self) -> bool:
        with _CONSUME_LOCK:
            return self.token_id in _CONSUMED_TOKEN_IDS

    def consume(self) -> None:
        """Mark this token as spent. Raises on forgery or replay."""
        _assert_genuine_token(self)
        with _CONSUME_LOCK:
            if self.token_id in _CONSUMED_TOKEN_IDS:
                raise HoldoutAccessError(
                    f"HoldoutAccessToken {self.token_id!r} has already been consumed."
                )
            _CONSUMED_TOKEN_IDS.add(self.token_id)


def _assert_genuine_token(token: object) -> HoldoutAccessToken:
    if not isinstance(token, HoldoutAccessToken) or token._mint is not _MINT_KEY:
        raise HoldoutAccessError("A valid human-minted HoldoutAccessToken is required.")
    return token


def request_human_holdout_access(operator: str, reason: str) -> HoldoutAccessToken:
    """Mint a single-use token attributable to a human operator and stated reason."""
    cleaned_operator = operator.strip()
    cleaned_reason = reason.strip()
    if not cleaned_operator or not cleaned_reason:
        raise HoldoutAccessError("Holdout access requires a non-empty operator and reason.")
    return HoldoutAccessToken(
        operator=cleaned_operator,
        reason=cleaned_reason,
        issued_at=dt.datetime.now(dt.UTC),
        _mint=_MINT_KEY,
    )


def _compute_entry_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_chain_head(path: Path) -> str:
    if not path.exists():
        return GENESIS_HASH
    raw_lines = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip() != ""
    ]
    if not raw_lines:
        return GENESIS_HASH
    try:
        last_entry = json.loads(raw_lines[-1])
    except json.JSONDecodeError as exc:
        raise HoldoutAccessError(f"Audit log head is corrupted: {exc}") from exc
    if not isinstance(last_entry, dict):
        raise HoldoutAccessError("Audit log head is missing a valid entry_hash.")
    head_hash = last_entry.get("entry_hash")
    if not isinstance(head_hash, str):
        raise HoldoutAccessError("Audit log head is missing a valid entry_hash.")
    return head_hash


def _fsync_directory(directory: Path) -> None:
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _append_audit_entry(
    log_path: str | Path,
    *,
    token: HoldoutAccessToken,
    dataset_id: str,
) -> str:
    path = Path(log_path)
    # Serialize chain-head read, append, and fsync across threads and processes.
    with _AUDIT_LOG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                prev_hash = _read_chain_head(path)
                payload: dict[str, Any] = {
                    "ts": dt.datetime.now(dt.UTC).isoformat(),
                    "event": "holdout_access",
                    "token_id": token.token_id,
                    "operator": token.operator,
                    "reason": token.reason,
                    "dataset_id": dataset_id,
                    "prev_hash": prev_hash,
                }
                entry_hash = _compute_entry_hash(payload)
                record = {**payload, "entry_hash": entry_hash}

                fh.write(
                    json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                    + "\n"
                )
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        _fsync_directory(path.parent)
    return entry_hash


def verify_audit_log(log_path: str | Path) -> AuditLogVerification:
    """Verify hash-chain integrity across every entry in a JSONL audit log."""
    path = Path(log_path)
    if not path.exists():
        return AuditLogVerification(
            valid=False,
            entry_count=0,
            head_hash=None,
            error=f"Audit log does not exist: {path}",
        )

    expected_prev = GENESIS_HASH
    count = 0
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            return AuditLogVerification(
                valid=False,
                entry_count=count,
                head_hash=expected_prev if count else None,
                error=f"Line {line_no}: invalid JSON ({exc})",
            )
        if not isinstance(record, dict):
            return AuditLogVerification(
                valid=False,
                entry_count=count,
                head_hash=expected_prev if count else None,
                error=f"Line {line_no}: entry must be a JSON object",
            )
        recorded_hash = record.get("entry_hash")
        recorded_prev = record.get("prev_hash")
        if not isinstance(recorded_hash, str) or not isinstance(recorded_prev, str):
            return AuditLogVerification(
                valid=False,
                entry_count=count,
                head_hash=expected_prev if count else None,
                error=f"Line {line_no}: missing prev_hash or entry_hash",
            )
        if not hmac.compare_digest(recorded_prev, expected_prev):
            return AuditLogVerification(
                valid=False,
                entry_count=count,
                head_hash=expected_prev if count else None,
                error=f"Line {line_no}: prev_hash mismatch",
            )
        payload = {k: v for k, v in record.items() if k != "entry_hash"}
        recomputed = _compute_entry_hash(payload)
        if not hmac.compare_digest(recorded_hash, recomputed):
            return AuditLogVerification(
                valid=False,
                entry_count=count,
                head_hash=expected_prev if count else None,
                error=f"Line {line_no}: entry_hash mismatch (tampering detected)",
            )
        expected_prev = recorded_hash
        count += 1

    return AuditLogVerification(valid=True, entry_count=count, head_hash=expected_prev)


class HoldoutVault(Generic[T]):
    """Container that releases holdout data only after consuming a token and logging access."""

    def __init__(
        self,
        payload: T,
        *,
        dataset_id: str = "default",
        access_log: str | Path = DEFAULT_ACCESS_LOG,
    ) -> None:
        self._payload = payload
        self.dataset_id = dataset_id
        self.access_log = Path(access_log)

    def unlock(self, token: HoldoutAccessToken) -> T:
        """Validate and consume ``token``, fsync an audit entry, then return the payload."""
        verified = _assert_genuine_token(token)
        verified.consume()
        _append_audit_entry(self.access_log, token=verified, dataset_id=self.dataset_id)
        return self._payload


def load_holdout(
    payload: T,
    token: HoldoutAccessToken,
    *,
    access_log: str | Path = DEFAULT_ACCESS_LOG,
    dataset_id: str = "default",
) -> T:
    """Validate and consume ``token``, append an fsync'd audit entry, then return ``payload``."""
    return HoldoutVault(payload, dataset_id=dataset_id, access_log=access_log).unlock(token)
