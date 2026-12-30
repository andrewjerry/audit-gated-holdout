"""Adversarial and contract tests for holdout capability tokens and audit logs."""

from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import threading
from pathlib import Path

import pytest

from audit_gated_holdout import (
    DatasetPartitioner,
    HoldoutAccessError,
    HoldoutAccessToken,
    Partition,
    PartitionSpec,
    load_holdout,
    request_human_holdout_access,
    verify_audit_log,
)


def test_direct_token_construction_is_rejected() -> None:
    with pytest.raises(HoldoutAccessError):
        HoldoutAccessToken(
            operator="alice@example.com",
            reason="unauthorized attempt",
            issued_at=dt.datetime.now(dt.UTC),
        )


def test_duck_typed_fake_token_is_rejected(tmp_path: Path) -> None:
    class FakeToken:
        operator = "attacker@example.com"
        reason = "bypass"
        token_id = "0000000000000000"
        _mint = object()

    log_path = tmp_path / "access.jsonl"
    with pytest.raises(HoldoutAccessError):
        load_holdout(["secret"], FakeToken(), access_log=log_path)  # type: ignore[arg-type]
    assert not log_path.exists()


def test_blank_operator_or_reason_is_rejected() -> None:
    with pytest.raises(HoldoutAccessError):
        request_human_holdout_access("   ", "monthly check")
    with pytest.raises(HoldoutAccessError):
        request_human_holdout_access("alice@example.com", "")


def test_single_use_token_replay_is_rejected(tmp_path: Path) -> None:
    log_path = tmp_path / "access.jsonl"
    token = request_human_holdout_access("alice@example.com", "final eval")
    copied = copy.copy(token)

    data = load_holdout(("row-1", "row-2"), token, access_log=log_path, dataset_id="eval-v1")
    assert data == ("row-1", "row-2")
    assert token.is_consumed is True

    with pytest.raises(HoldoutAccessError, match="already been consumed"):
        load_holdout(("row-1", "row-2"), token, access_log=log_path, dataset_id="eval-v1")

    with pytest.raises(HoldoutAccessError, match="already been consumed"):
        load_holdout(("row-1", "row-2"), copied, access_log=log_path, dataset_id="eval-v1")


def test_audit_log_hash_chain_and_tamper_detection(tmp_path: Path) -> None:
    log_path = tmp_path / "access.jsonl"
    t1 = request_human_holdout_access("alice@example.com", "audit one")
    t2 = request_human_holdout_access("bob@example.com", "audit two")

    load_holdout([1, 2], t1, access_log=log_path, dataset_id="ds-a")
    load_holdout([3, 4], t2, access_log=log_path, dataset_id="ds-b")

    ok = verify_audit_log(log_path)
    assert ok.valid is True
    assert ok.entry_count == 2
    assert ok.error is None

    lines = log_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["operator"] = "mallory@example.com"
    lines[0] = json.dumps(tampered)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    bad = verify_audit_log(log_path)
    assert bad.valid is False
    assert bad.error is not None
    assert "entry_hash mismatch" in bad.error


def test_corrupt_audit_log_fails_closed(tmp_path: Path) -> None:
    log_path = tmp_path / "access.jsonl"
    log_path.write_text("{not-valid-json\n", encoding="utf-8")
    token = request_human_holdout_access("alice@example.com", "after corruption")

    with pytest.raises(HoldoutAccessError, match="corrupted"):
        load_holdout(["secret"], token, access_log=log_path)


def test_missing_audit_log_fails_verification(tmp_path: Path) -> None:
    result = verify_audit_log(tmp_path / "missing.jsonl")
    assert result.valid is False
    assert result.entry_count == 0


def test_partitioner_rejects_holdout_and_exposes_vault(tmp_path: Path) -> None:
    items = list(range(10))
    part = DatasetPartitioner(items, PartitionSpec(0.6, 0.2, 0.2))

    assert part.counts() == {
        Partition.TRAIN: 6,
        Partition.VALIDATION: 2,
        Partition.HOLDOUT: 2,
    }
    assert part.agent_visible() == (0, 1, 2, 3, 4, 5, 6, 7)
    assert part.agent_visible(Partition.TRAIN) == (0, 1, 2, 3, 4, 5)
    assert part.agent_visible(Partition.VALIDATION) == (6, 7)

    with pytest.raises(PermissionError, match="not agent-visible"):
        part.agent_visible(Partition.HOLDOUT)

    log_path = tmp_path / "holdout.jsonl"
    vault = part.holdout_vault(dataset_id="bench-v1", access_log=log_path)
    token = request_human_holdout_access("reviewer@example.com", "release audit")
    assert vault.unlock(token) == (8, 9)
    assert verify_audit_log(log_path).valid is True


def test_partition_spec_validation() -> None:
    with pytest.raises(ValueError):
        PartitionSpec(0.5, 0.5, 0.2)
    with pytest.raises(ValueError):
        PartitionSpec(0.0, 0.5, 0.5)
    with pytest.raises(ValueError):
        DatasetPartitioner([1, 2])


def test_gates_module_never_imports_holdout() -> None:
    gates_path = Path(__file__).resolve().parents[1] / "src" / "audit_gated_holdout" / "gates.py"
    tree = ast.parse(gates_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module)
    assert not any(
        mod == "holdout" or mod.endswith(".holdout") or ".holdout." in mod for mod in imported
    )


def test_concurrent_unlocks_preserve_hash_chain(tmp_path: Path) -> None:
    log_path = tmp_path / "concurrent_access.jsonl"
    part = DatasetPartitioner(list(range(10)), PartitionSpec(0.6, 0.2, 0.2))
    vault = part.holdout_vault(dataset_id="concurrent-eval", access_log=log_path)

    thread_count = 16
    barrier = threading.Barrier(thread_count)
    errors: list[BaseException] = []
    results: list[tuple[int, ...]] = []
    results_lock = threading.Lock()

    def worker(idx: int) -> None:
        token = request_human_holdout_access(f"reviewer-{idx}@example.com", f"check {idx}")
        try:
            barrier.wait()
            unlocked = vault.unlock(token)
            with results_lock:
                results.append(unlocked)
        except BaseException as exc:  # pragma: no cover - asserted empty
            with results_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive()

    assert errors == []
    assert len(results) == thread_count
    verification = verify_audit_log(log_path)
    assert verification.valid is True
    assert verification.entry_count == thread_count
    assert verification.error is None
