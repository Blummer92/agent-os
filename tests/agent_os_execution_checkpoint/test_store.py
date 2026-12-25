"""Focused tests for scripts/agent_os_execution_checkpoint/store.py.

Every test runs against an isolated tmp_path root. No git subprocess,
network, or GitHub access is used anywhere in this file or in store.py.
"""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from scripts.agent_os_execution_checkpoint import store
from scripts.agent_os_execution_checkpoint.models import (
    CheckpointStage,
    ExecutionCheckpoint,
    LifecycleState,
)
from scripts.agent_os_execution_checkpoint.mutation_intent import compute_mutation_intent_id
from scripts.agent_os_issue_acceptance.issue_operational_state import LifecycleStage

from .test_models import HEX64, make_checkpoint


def make_mutating(
    parent_id: str | None = None,
    *,
    stage: CheckpointStage = CheckpointStage.IMPLEMENTATION_COMPLETE,
    lifecycle: LifecycleStage = LifecycleStage.IMPLEMENTATION,
    execution_id: str = "exe-1",
    invocation_id: str = "inv-1",
) -> ExecutionCheckpoint:
    intent = compute_mutation_intent_id(
        repository="Blummer92/agent-os",
        issue_number=895,
        execution_id=execution_id,
        checkpoint_stage=stage.value,
        target_ref="agent/895-execution-checkpoint",
        content_digest=HEX64,
        parent_checkpoint_id=parent_id,
    )
    return make_checkpoint(
        checkpoint_stage=stage,
        lifecycle_stage=lifecycle,
        execution_id=execution_id,
        invocation_id=invocation_id,
        mutation_intent_id=intent,
        pre_read_digest=HEX64,
        post_write_digest=HEX64,
        parent_checkpoint_id=parent_id,
    )


def _place_checkpoint(
    root: Path, checkpoint: ExecutionCheckpoint, *, issue_number: int | None = None,
) -> Path:
    """Stage model-serialized bytes independently of append admission for load tests."""
    issue = checkpoint.issue_number if issue_number is None else issue_number
    directory = store.issue_store_dir(root, issue) / "checkpoints"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / store._filename_for_checkpoint_id(checkpoint.checkpoint_id)
    path.write_bytes(store.serialize_checkpoint(checkpoint))
    return path


# --- append / idempotent duplicate ------------------------------------------


def test_append_then_load_round_trips(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    outcome = store.append_checkpoint(root, checkpoint)
    assert outcome.already_present is False
    result = store.load_checkpoints(root, 895)
    assert len(result.valid) == 1
    assert result.valid[0].checkpoint.checkpoint_id == checkpoint.checkpoint_id
    assert result.quarantined == ()


def test_appending_identical_checkpoint_twice_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)
    outcome2 = store.append_checkpoint(root, checkpoint)
    assert outcome2.already_present is True
    result = store.load_checkpoints(root, 895)
    assert len(result.valid) == 1


def test_append_rejects_non_execution_checkpoint(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        store.append_checkpoint(tmp_path, {"not": "a checkpoint"})


# --- HEAD pointer -------------------------------------------------------


def test_head_reflects_last_append_and_is_reconstructable_hint(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    cp1 = make_checkpoint()
    store.append_checkpoint(root, cp1)
    assert store.read_head(root, 895) == cp1.checkpoint_id

    cp2 = make_mutating(parent_id=cp1.checkpoint_id)
    store.append_checkpoint(root, cp2)
    assert store.read_head(root, 895) == cp2.checkpoint_id


def test_stale_head_hint_is_never_checkpoint_evidence(tmp_path: Path) -> None:
    genesis = make_checkpoint()
    child = make_mutating(parent_id=genesis.checkpoint_id)
    store.append_checkpoint(tmp_path, genesis)
    store.append_checkpoint(tmp_path, child)
    (store.issue_store_dir(tmp_path, 895) / "HEAD").write_text(
        genesis.checkpoint_id + "\n", encoding="utf-8",
    )

    result = store.load_checkpoints(tmp_path, 895)
    assert tuple(item.checkpoint for item in result.valid) == (genesis, child)
    assert result.quarantined == ()
    assert store.load_checkpoint_by_id(tmp_path, 895, child.checkpoint_id) == child


def test_read_head_returns_none_when_absent(tmp_path: Path) -> None:
    assert store.read_head(tmp_path / "agent-os-checkpoints", 895) is None


# --- tamper detection / quarantine (never raises for one bad file) --------


def test_tampered_record_is_quarantined_not_raised(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)

    checkpoints_dir = store.issue_store_dir(root, 895) / "checkpoints"
    path = next(checkpoints_dir.glob("*.json"))
    original = path.read_bytes()
    path.write_bytes(original.replace(b"passed", b"failed"))

    result = store.load_checkpoints(root, 895)
    assert result.valid == ()
    assert len(result.quarantined) == 1
    assert "invalid" in result.quarantined[0].reason


def test_lifecycle_state_tampering_is_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)

    path = next(
        (store.issue_store_dir(root, 895) / "checkpoints").glob("*.json")
    )
    original = path.read_bytes()
    tampered = original.replace(
        b'"lifecycle_state":"active"',
        b'"lifecycle_state":"interrupted"',
    )
    assert tampered != original
    path.write_bytes(tampered)

    result = store.load_checkpoints(root, 895)
    assert result.valid == ()
    assert checkpoint.checkpoint_id in result.quarantined_checkpoint_ids
    assert [entry.reason for entry in result.quarantined] == [
        "invalid: checkpoint_id does not match checkpoint content"
    ]


def test_filename_hex_mismatch_is_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    cp1 = make_checkpoint()
    cp2 = make_mutating(parent_id=cp1.checkpoint_id)
    store.append_checkpoint(root, cp1)
    store.append_checkpoint(root, cp2)

    checkpoints_dir = store.issue_store_dir(root, 895) / "checkpoints"
    files = sorted(checkpoints_dir.glob("*.json"))
    # Swap the two files' names, so each file's content no longer matches
    # its own filename's embedded checkpoint_id.
    a_bytes, b_bytes = files[0].read_bytes(), files[1].read_bytes()
    files[0].write_bytes(b_bytes)
    files[1].write_bytes(a_bytes)

    result = store.load_checkpoints(root, 895)
    assert result.valid == ()
    assert len(result.quarantined) == 2
    assert all("filename does not match" in q.reason for q in result.quarantined)


def test_descendant_of_quarantined_checkpoint_is_also_quarantined(tmp_path: Path) -> None:
    """A checkpoint whose parent has been directly quarantined (via
    write_quarantine_record) must itself be reported as quarantined, even
    though its own file content is untampered and independently valid."""

    root = tmp_path / "agent-os-checkpoints"
    cp1 = make_checkpoint()
    cp2 = make_mutating(parent_id=cp1.checkpoint_id)
    store.append_checkpoint(root, cp1)
    store.append_checkpoint(root, cp2)

    store.write_quarantine_record(root, 895, cp1.checkpoint_id, "manually quarantined for testing")

    result = store.load_checkpoints(root, 895)
    assert result.valid == ()
    assert cp1.checkpoint_id in result.quarantined_checkpoint_ids
    assert cp2.checkpoint_id in result.quarantined_checkpoint_ids
    reasons = {q.checkpoint_id: q.reason for q in result.quarantined if q.checkpoint_id}
    assert "descendant of a quarantined checkpoint" in reasons.get(cp2.checkpoint_id, "")
    assert reasons.get(cp1.checkpoint_id) == "previously quarantined"



def test_missing_parent_is_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    missing = f"agent-os.execution-checkpoint:{'f' * 64}"
    child = make_mutating(parent_id=missing)
    with pytest.raises(store.CheckpointStoreIntegrityConflict) as refused:
        store.append_checkpoint(root, child)
    assert str(refused.value) == "missing parent checkpoint"
    assert not (store.issue_store_dir(root, 895) / "checkpoints" /
                store._filename_for_checkpoint_id(child.checkpoint_id)).exists()
    _place_checkpoint(root, child)

    result = store.load_checkpoints(root, 895)

    assert result.valid == ()
    assert child.checkpoint_id in result.quarantined_checkpoint_ids
    assert [item.reason for item in result.quarantined] == ["missing parent checkpoint"]


def test_cross_execution_parent_is_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    parent = make_checkpoint()
    child = make_mutating(
        parent_id=parent.checkpoint_id,
        execution_id="exe-2",
        invocation_id="inv-2",
    )
    store.append_checkpoint(root, parent)
    with pytest.raises(store.CheckpointStoreIntegrityConflict) as refused:
        store.append_checkpoint(root, child)
    assert str(refused.value) == "parent belongs to a different execution_id"
    assert not (store.issue_store_dir(root, 895) / "checkpoints" /
                store._filename_for_checkpoint_id(child.checkpoint_id)).exists()
    _place_checkpoint(root, child)

    result = store.load_checkpoints(root, 895)

    assert tuple(item.checkpoint for item in result.valid) == (parent,)
    assert child.checkpoint_id in result.quarantined_checkpoint_ids
    assert [item.reason for item in result.quarantined] == ["parent belongs to a different execution_id"]


def test_reordered_stage_is_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    parent = make_mutating(
        stage=CheckpointStage.COMMITTED,
        lifecycle=LifecycleStage.IMPLEMENTATION,
    )
    child = make_mutating(
        parent_id=parent.checkpoint_id,
        stage=CheckpointStage.IMPLEMENTATION_COMPLETE,
        lifecycle=LifecycleStage.IMPLEMENTATION,
        invocation_id="inv-2",
    )
    store.append_checkpoint(root, parent)
    with pytest.raises(store.CheckpointStoreIntegrityConflict) as refused:
        store.append_checkpoint(root, child)
    assert str(refused.value) == "checkpoint stage order moves backward without invalidation"
    assert not (store.issue_store_dir(root, 895) / "checkpoints" /
                store._filename_for_checkpoint_id(child.checkpoint_id)).exists()
    _place_checkpoint(root, child)

    result = store.load_checkpoints(root, 895)

    assert tuple(item.checkpoint for item in result.valid) == (parent,)
    assert child.checkpoint_id in result.quarantined_checkpoint_ids
    assert [item.reason for item in result.quarantined] == ["checkpoint stage order moves backward without invalidation"]


def test_forked_chain_children_are_quarantined(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    parent = make_checkpoint()
    child_a = make_mutating(
        parent_id=parent.checkpoint_id,
        invocation_id="inv-a",
    )
    child_b = make_mutating(
        parent_id=parent.checkpoint_id,
        invocation_id="inv-b",
    )
    store.append_checkpoint(root, parent)
    store.append_checkpoint(root, child_a)
    _place_checkpoint(root, child_b)  # Model a pre-existing invalid store, not a valid append.

    result = store.load_checkpoints(root, 895)

    assert tuple(item.checkpoint for item in result.valid) == (parent,)
    assert child_a.checkpoint_id in result.quarantined_checkpoint_ids
    assert child_b.checkpoint_id in result.quarantined_checkpoint_ids
    assert sum(
        "forked execution chain" in item.reason
        for item in result.quarantined
    ) == 2


def test_multiple_genesis_records_for_one_execution_are_quarantined(
    tmp_path: Path,
) -> None:
    root = tmp_path / "agent-os-checkpoints"
    first = make_checkpoint(invocation_id="inv-a")
    second = make_checkpoint(invocation_id="inv-b")
    store.append_checkpoint(root, first)
    _place_checkpoint(root, second)  # Model a pre-existing invalid store, not a valid append.

    result = store.load_checkpoints(root, 895)

    assert result.valid == ()
    assert first.checkpoint_id in result.quarantined_checkpoint_ids
    assert second.checkpoint_id in result.quarantined_checkpoint_ids


def test_tampered_parent_quarantines_valid_descendant(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    parent = make_checkpoint()
    child = make_mutating(parent_id=parent.checkpoint_id)
    store.append_checkpoint(root, parent)
    store.append_checkpoint(root, child)

    parent_path = (
        store.issue_store_dir(root, 895)
        / "checkpoints"
        / store._filename_for_checkpoint_id(parent.checkpoint_id)
    )
    parent_path.write_bytes(
        parent_path.read_bytes().replace(
            b'"stage_status":"passed"',
            b'"stage_status":"failed"',
        )
    )

    result = store.load_checkpoints(root, 895)

    assert result.valid == ()
    assert parent.checkpoint_id in result.quarantined_checkpoint_ids
    assert child.checkpoint_id in result.quarantined_checkpoint_ids


def test_write_quarantine_record_is_additive_and_original_untouched(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)
    before = (store.issue_store_dir(root, 895) / "checkpoints" / store._filename_for_checkpoint_id(checkpoint.checkpoint_id)).read_bytes()

    store.write_quarantine_record(root, 895, checkpoint.checkpoint_id, "manual quarantine for testing")

    after = (store.issue_store_dir(root, 895) / "checkpoints" / store._filename_for_checkpoint_id(checkpoint.checkpoint_id)).read_bytes()
    assert before == after

    result = store.load_checkpoints(root, 895)
    assert result.valid == ()
    assert checkpoint.checkpoint_id in result.quarantined_checkpoint_ids


# --- capacity enforcement ----------------------------------------------------


def test_capacity_exceeded_refuses_new_write_but_not_idempotent_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MAX_RECORDS_PER_ISSUE", 1)
    root = tmp_path / "agent-os-checkpoints"
    cp1 = make_checkpoint()
    store.append_checkpoint(root, cp1)

    cp2 = make_mutating(parent_id=cp1.checkpoint_id)
    with pytest.raises(store.CheckpointStoreCapacityExceeded):
        store.append_checkpoint(root, cp2)

    # Re-appending the already-present record is still accepted (idempotent).
    outcome = store.append_checkpoint(root, cp1)
    assert outcome.already_present is True


def test_capacity_exceeded_by_bytes_refuses_new_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MAX_BYTES_PER_ISSUE", 1)
    root = tmp_path / "agent-os-checkpoints"
    with pytest.raises(store.CheckpointStoreCapacityExceeded):
        store.append_checkpoint(root, make_checkpoint())


# --- integrity conflict (content-addressed path holding different bytes) --


def test_integrity_conflict_when_content_addressed_path_disagrees(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)

    checkpoints_dir = store.issue_store_dir(root, 895) / "checkpoints"
    path = next(checkpoints_dir.glob("*.json"))
    path.write_bytes(b"not the real content, but same filename")

    with pytest.raises(store.CheckpointStoreIntegrityConflict):
        store.append_checkpoint(root, checkpoint)


# --- store availability ------------------------------------------------------


def test_store_is_available_for_a_fresh_writable_directory(tmp_path: Path) -> None:
    assert store.store_is_available(tmp_path / "agent-os-checkpoints") is True


def test_store_is_available_false_when_root_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "agent-os-checkpoints"
    blocker.write_text("not a directory")
    assert store.store_is_available(blocker) is False


# --- retention ----------------------------------------------------------


def test_retention_cutoff_terminal_is_thirty_days() -> None:
    now = 1_000_000.0
    cutoff = store.retention_cutoff_epoch_seconds(terminal=True, now=now)
    assert now - cutoff == pytest.approx(30 * 24 * 60 * 60)


def test_retention_cutoff_non_terminal_is_fourteen_days() -> None:
    now = 1_000_000.0
    cutoff = store.retention_cutoff_epoch_seconds(terminal=False, now=now)
    assert now - cutoff == pytest.approx(14 * 24 * 60 * 60)


# --- symlink rejection --------------------------------------------------


def test_append_rejects_symlinked_issue_directory(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    root.mkdir()
    real_target = tmp_path / "elsewhere"
    real_target.mkdir()
    (root / "issue-895").symlink_to(real_target)

    with pytest.raises(store.CheckpointStoreUnavailable):
        store.append_checkpoint(root, make_checkpoint())


def test_head_failure_leaves_no_residue_and_later_append_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "agent-os-checkpoints"
    first = make_checkpoint()
    second = make_mutating(parent_id=first.checkpoint_id)

    real_replace = store.os.replace
    failed_once = False

    def fail_first_head_replace(source: object, destination: object) -> None:
        nonlocal failed_once
        if not failed_once and Path(destination).name == "HEAD":
            failed_once = True
            raise OSError("simulated HEAD replacement failure")
        real_replace(source, destination)

    monkeypatch.setattr(store.os, "replace", fail_first_head_replace)

    first_outcome = store.append_checkpoint(root, first)
    assert first_outcome.already_present is False
    issue_dir = store.issue_store_dir(root, 895)
    assert not tuple(issue_dir.glob(".tmp-head-*"))

    second_outcome = store.append_checkpoint(root, second)
    assert second_outcome.already_present is False
    assert store.read_head(root, 895) == second.checkpoint_id
    assert not tuple(issue_dir.glob(".tmp-head-*"))


@pytest.mark.parametrize("corruption", ["unreadable", "changed-reason", "changed-target"])
def test_corrupt_quarantine_record_cannot_restore_checkpoint_trust(
    tmp_path: Path, corruption: str,
) -> None:
    root = tmp_path / "agent-os-checkpoints"
    revoked = make_checkpoint()
    unrelated = make_checkpoint(execution_id="exe-unrelated")
    another_issue = make_checkpoint(issue_number=896)
    for checkpoint in (revoked, unrelated, another_issue):
        store.append_checkpoint(root, checkpoint)
    path = store.write_quarantine_record(
        root, 895, revoked.checkpoint_id, "manual quarantine for testing",
    )
    original = path.read_bytes()
    if corruption == "unreadable":
        damaged = b"{not valid json"
    elif corruption == "changed-reason":
        damaged = original.replace(
            b"manual quarantine for testing", b"changed quarantine reason",
        )
    else:
        damaged = original.replace(
            revoked.checkpoint_id.encode("ascii"),
            ("agent-os.execution-checkpoint:" + "0" * 64).encode("ascii"),
        )
    assert damaged != original
    path.write_bytes(damaged)

    # The target cannot be authenticated, so no record for this issue can
    # safely be admitted as non-revoked. Read, lookup and append must refuse.
    with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
        store.load_checkpoints(root, 895)
    with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
        store.load_checkpoint_by_id(root, 895, revoked.checkpoint_id)
    with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
        store.load_checkpoint_by_id(root, 895, unrelated.checkpoint_id)
    with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
        store.append_checkpoint(root, make_mutating(parent_id=revoked.checkpoint_id))
    with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
        store.append_checkpoint(root, unrelated)

    # Other issue stores are unaffected. Restoring an authentic revocation
    # recovers unrelated records without reviving the quarantined checkpoint.
    assert store.load_checkpoint_by_id(root, 896, another_issue.checkpoint_id) == another_issue
    path.write_bytes(original)
    recovered = store.load_checkpoints(root, 895)
    assert revoked.checkpoint_id in recovered.quarantined_checkpoint_ids
    assert revoked not in (item.checkpoint for item in recovered.valid)
    assert unrelated in (item.checkpoint for item in recovered.valid)


def test_quarantined_checkpoint_cannot_be_reappended_as_success(tmp_path: Path) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    store.append_checkpoint(root, checkpoint)
    store.write_quarantine_record(root, 895, checkpoint.checkpoint_id, "revoked")
    with pytest.raises(store.CheckpointStoreIntegrityConflict, match="checkpoint is quarantined"):
        store.append_checkpoint(root, checkpoint)
    with pytest.raises(store.CheckpointQuarantined):
        store.load_checkpoint_by_id(root, 895, checkpoint.checkpoint_id)


def test_quarantine_cannot_poison_a_future_checkpoint(tmp_path: Path) -> None:
    checkpoint = make_checkpoint()

    with pytest.raises(store.CheckpointNotFound) as refused:
        store.write_quarantine_record(
            tmp_path, 895, checkpoint.checkpoint_id, "no target yet",
        )
    assert str(refused.value) == "quarantine target checkpoint does not exist"

    store.append_checkpoint(tmp_path, checkpoint)
    result = store.load_checkpoints(tmp_path, 895)
    assert tuple(item.checkpoint for item in result.valid) == (checkpoint,)
    assert result.quarantined == ()
    assert result.quarantined_checkpoint_ids == frozenset()


def test_inflight_temporary_checkpoint_is_not_visible_or_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(store, "MAX_RECORDS_PER_ISSUE", 1)
    checkpoint = make_checkpoint()
    directory = store.issue_store_dir(tmp_path, 895) / "checkpoints"
    directory.mkdir(parents=True)
    staging = directory / ".tmp-123.json"
    staging.write_bytes(b"unfinished write")

    result = store.load_checkpoints(tmp_path, 895)
    assert result.valid == ()
    assert result.quarantined == ()
    assert result.quarantined_checkpoint_ids == frozenset()
    store.append_checkpoint(tmp_path, checkpoint)
    assert store.load_checkpoint_by_id(tmp_path, 895, checkpoint.checkpoint_id) == checkpoint
    assert staging.read_bytes() == b"unfinished write"


@pytest.mark.parametrize("recompute_identity", [False, True])
def test_payload_issue_number_mutation_rejected(
    tmp_path: Path, recompute_identity: bool,
) -> None:
    original = make_checkpoint(issue_number=123)
    mutated = make_checkpoint(issue_number=124)
    if recompute_identity:
        assert mutated.checkpoint_id != original.checkpoint_id
        path = _place_checkpoint(tmp_path, mutated, issue_number=123)
        reason = "checkpoint issue_number does not match store issue_number"
        expected_id = mutated.checkpoint_id
    else:
        path = _place_checkpoint(tmp_path, original)
        payload = path.read_bytes().replace(b'"issue_number":123', b'"issue_number":124')
        assert payload != path.read_bytes()
        path.write_bytes(payload)
        reason = "invalid: checkpoint_id does not match checkpoint content"
        expected_id = original.checkpoint_id

    result = store.load_checkpoints(tmp_path, 123)
    assert result.valid == ()
    assert result.quarantined == (store.QuarantinedEntry(expected_id, path, reason),)
    assert result.quarantined_checkpoint_ids == frozenset({expected_id})


def test_copied_checkpoint_cannot_parent_a_different_issue(tmp_path: Path) -> None:
    parent = make_checkpoint(issue_number=123)
    child = make_checkpoint(issue_number=124, parent_checkpoint_id=parent.checkpoint_id)
    path = _place_checkpoint(tmp_path, parent, issue_number=124)

    result = store.load_checkpoints(tmp_path, 124)
    assert result.valid == ()
    assert result.quarantined == (
        store.QuarantinedEntry(
            parent.checkpoint_id, path, "checkpoint issue_number does not match store issue_number",
        ),
    )
    with pytest.raises(store.CheckpointStoreIntegrityConflict) as refused:
        store.append_checkpoint(tmp_path, child)
    assert str(refused.value) == "descendant of a quarantined checkpoint"


def test_durability_orders_directory_sync_after_immutable_and_hint_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    real_link, real_replace, real_sync = store.os.link, store.os.replace, store.os.fsync

    def record_link(src: str, dst: str) -> None:
        real_link(src, dst)
        events.append("link")

    def record_replace(src: str, dst: str) -> None:
        real_replace(src, dst)
        events.append("replace")

    def record_sync(fd: int) -> None:
        real_sync(fd)
        events.append("dir-sync" if stat.S_ISDIR(store.os.fstat(fd).st_mode) else "file-sync")

    monkeypatch.setattr(store.os, "link", record_link)
    monkeypatch.setattr(store.os, "replace", record_replace)
    monkeypatch.setattr(store.os, "fsync", record_sync)

    issue_dir = store.issue_store_dir(tmp_path, 895)
    (issue_dir / "checkpoints").mkdir(parents=True)
    store.append_checkpoint(tmp_path, make_checkpoint())

    publication = events.index("link")
    assert events[publication - 1:] == ["file-sync", "link", "dir-sync", "file-sync", "replace", "dir-sync"]


def test_concurrent_identical_publish_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    payload = store.serialize_checkpoint(checkpoint)
    injected = False

    def competing_identical_publish(source: object, destination: object, **_options) -> None:
        nonlocal injected
        assert not injected
        injected = True
        (store.issue_store_dir(root, checkpoint.issue_number) / "checkpoints" / destination).write_bytes(payload)
        raise FileExistsError("simulated concurrent identical writer")

    monkeypatch.setattr(store.os, "link", competing_identical_publish)

    outcome = store.append_checkpoint(root, checkpoint)

    assert outcome.already_present is True
    assert outcome.path.read_bytes() == payload


def test_concurrent_different_publish_never_overwrites_existing_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "agent-os-checkpoints"
    checkpoint = make_checkpoint()
    competing_payload = b"competing writer content"
    published_path: Path | None = None

    def competing_different_publish(source: object, destination: object, **_options) -> None:
        nonlocal published_path
        published_path = store.issue_store_dir(root, checkpoint.issue_number) / "checkpoints" / destination
        published_path.write_bytes(competing_payload)
        raise FileExistsError("simulated concurrent different writer")

    monkeypatch.setattr(store.os, "link", competing_different_publish)

    with pytest.raises(store.CheckpointStoreIntegrityConflict):
        store.append_checkpoint(root, checkpoint)

    assert published_path is not None
    assert published_path.read_bytes() == competing_payload


# --- exact checkpoint_id lookup (#1304) --------------------------------------


def test_load_checkpoint_by_id_returns_the_exact_match(tmp_path: Path) -> None:
    checkpoint = make_checkpoint()
    store.append_checkpoint(tmp_path, checkpoint)
    loaded = store.load_checkpoint_by_id(tmp_path, checkpoint.issue_number, checkpoint.checkpoint_id)
    assert loaded == checkpoint


def test_load_checkpoint_by_id_selects_among_multiple_records(tmp_path: Path) -> None:
    genesis = make_checkpoint()
    store.append_checkpoint(tmp_path, genesis)
    child = make_mutating(genesis.checkpoint_id)
    store.append_checkpoint(tmp_path, child)

    assert store.load_checkpoint_by_id(
        tmp_path, genesis.issue_number, genesis.checkpoint_id
    ) == genesis
    assert store.load_checkpoint_by_id(
        tmp_path, child.issue_number, child.checkpoint_id
    ) == child


def test_load_checkpoint_by_id_fails_closed_when_missing(tmp_path: Path) -> None:
    checkpoint = make_checkpoint()
    store.append_checkpoint(tmp_path, checkpoint)
    with pytest.raises(store.CheckpointNotFound):
        store.load_checkpoint_by_id(
            tmp_path, checkpoint.issue_number, "agent-os.execution-checkpoint:" + "0" * 64
        )


def test_load_checkpoint_by_id_fails_closed_when_quarantined(tmp_path: Path) -> None:
    checkpoint = make_checkpoint()
    outcome = store.append_checkpoint(tmp_path, checkpoint)
    outcome.path.write_bytes(b'{"tampered": true}')
    with pytest.raises(store.CheckpointQuarantined):
        store.load_checkpoint_by_id(tmp_path, checkpoint.issue_number, checkpoint.checkpoint_id)


def test_load_checkpoint_by_id_rejects_empty_id(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        store.load_checkpoint_by_id(tmp_path, 895, "")


def test_capacity_is_shared_by_concurrent_appenders(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event, Lock

    monkeypatch.setattr(store, "MAX_RECORDS_PER_ISSUE", 1)
    original = store._existing_records_footprint
    ready, second, guard = Barrier(2), Event(), Lock()
    observed = []

    def sample(directory):
        result = original(directory)
        with guard:
            observed.append(result)
            index = len(observed)
        if index == 1:
            second.wait(timeout=0.5)
        else:
            second.set()
        return result

    monkeypatch.setattr(store, "_existing_records_footprint", sample)

    def append(checkpoint):
        ready.wait(timeout=2)
        try:
            return store.append_checkpoint(tmp_path, checkpoint).already_present
        except store.CheckpointStoreCapacityExceeded:
            return "capacity"

    first = make_checkpoint()
    # Competing independent executions both admit one valid genesis; the
    # check under test is serialized capacity, not same-execution fork refusal.
    second_checkpoint = make_checkpoint(source_sha="8" * 40, execution_id="exe-2")
    assert first.checkpoint_id != second_checkpoint.checkpoint_id
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(append, [first, second_checkpoint]))
    assert outcomes.count(False) == outcomes.count("capacity") == 1
    assert len(observed) == 2 and observed[0][0] == 0 and observed[1][0] == 1


def test_exact_load_cannot_follow_a_checkpoint_record_symlink(tmp_path):
    checkpoint = make_checkpoint()
    saved = store.append_checkpoint(tmp_path / "trusted", checkpoint)
    external = tmp_path / "untrusted.json"
    saved.path.rename(external)
    saved.path.symlink_to(external)
    with pytest.raises(store.CheckpointQuarantined):
        store.load_checkpoint_by_id(tmp_path / "trusted", checkpoint.issue_number, checkpoint.checkpoint_id)
    assert external.read_bytes() == store.serialize_checkpoint(checkpoint)



@pytest.mark.parametrize("fork", [False, True], ids=["genesis", "child"])
def test_append_refuses_competing_checkpoint_without_losing_the_accepted_chain(
    tmp_path: Path, fork: bool,
) -> None:
    if fork:
        parent = make_checkpoint()
        store.append_checkpoint(tmp_path, parent)
        first = make_mutating(parent.checkpoint_id)
        competitor = make_mutating(parent.checkpoint_id, invocation_id="inv-2")
        expected = (parent, first)
        reason = "forked execution chain"
    else:
        first = make_checkpoint()
        competitor = make_checkpoint(invocation_id="inv-2")
        expected = (first,)
        reason = "execution chain must contain exactly one genesis checkpoint"
    store.append_checkpoint(tmp_path, first)
    assert store.append_checkpoint(tmp_path, first).already_present
    with pytest.raises(store.CheckpointStoreIntegrityConflict, match=reason):
        store.append_checkpoint(tmp_path, competitor)
    loaded = store.load_checkpoints(tmp_path, first.issue_number)
    assert tuple(entry.checkpoint for entry in loaded.valid) == expected
    assert loaded.quarantined == ()


@pytest.mark.parametrize("corrupt", [False, True], ids=["intact", "corrupt"])
def test_missing_checkpoints_directory_does_not_hide_quarantine(
    tmp_path: Path, corrupt: bool,
) -> None:
    checkpoint = make_checkpoint()
    published = store.append_checkpoint(tmp_path, checkpoint)
    record = store.write_quarantine_record(tmp_path, checkpoint.issue_number, checkpoint.checkpoint_id, "revoked")
    published.path.unlink()
    published.path.parent.rmdir()
    if corrupt:
        record.write_bytes(b"not a quarantine record")
        with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
            store.load_checkpoints(tmp_path, checkpoint.issue_number)
        with pytest.raises(store.CheckpointStoreUnavailable, match="malformed quarantine record"):
            store.append_checkpoint(tmp_path, checkpoint)
    else:
        loaded = store.load_checkpoints(tmp_path, checkpoint.issue_number)
        assert loaded.valid == ()
        assert loaded.quarantined_checkpoint_ids == frozenset({checkpoint.checkpoint_id})
        with pytest.raises(store.CheckpointQuarantined):
            store.load_checkpoint_by_id(tmp_path, checkpoint.issue_number, checkpoint.checkpoint_id)
        with pytest.raises(store.CheckpointStoreIntegrityConflict, match="checkpoint is quarantined"):
            store.append_checkpoint(tmp_path, checkpoint)
    assert not published.path.parent.exists()


def test_first_publications_sync_parent_directory_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "new-store"
    checkpoint = make_checkpoint()
    issue_dir = store.issue_store_dir(root, checkpoint.issue_number)
    events = []
    real_sync = store._sync_directory
    real_link = store.os.link

    def sync(directory):
        real_sync(directory)
        events.append(("sync", directory))

    def link(source, target):
        real_link(source, target)
        events.append(("link", Path(target).parent))

    monkeypatch.setattr(store, "_sync_directory", sync)
    monkeypatch.setattr(store.os, "link", link)
    store.append_checkpoint(root, checkpoint)
    publish = events.index(("link", issue_dir / "checkpoints"))
    assert [directory for kind, directory in events[:publish] if kind == "sync"] == [tmp_path, root, issue_dir]
    assert events[publish + 1] == ("sync", issue_dir / "checkpoints")
    events.clear()
    store.write_quarantine_record(root, checkpoint.issue_number, checkpoint.checkpoint_id, "revoked")
    assert events.index(("sync", issue_dir)) < events.index(("link", issue_dir / "quarantine"))
    assert events[-1] == ("sync", issue_dir / "quarantine")


def test_concurrent_conflicting_appends_cannot_both_publish(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    contestants = (make_checkpoint(), make_checkpoint(invocation_id="inv-2"))
    ready = Barrier(2, timeout=5)

    def publish(checkpoint):
        ready.wait()
        try:
            store.append_checkpoint(tmp_path, checkpoint)
        except store.CheckpointStoreIntegrityConflict as exc:
            return str(exc)
        return "published"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, contestants))
    assert sorted(results) == [
        "execution chain must contain exactly one genesis checkpoint", "published",
    ]
    state = store.load_checkpoints(tmp_path, contestants[0].issue_number)
    assert tuple(entry.checkpoint for entry in state.valid) == (contestants[results.index("published")],)
    assert state.quarantined == ()


def test_failed_parent_sync_refuses_publication_and_retains_recovery_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "new-store"
    first = make_checkpoint()
    issue_dir = store.issue_store_dir(root, first.issue_number)
    real_sync = store._sync_directory

    def fail_at_issue_parent(directory):
        if directory == root:
            raise OSError("directory sync failed")
        return real_sync(directory)

    with monkeypatch.context() as setup_failure:
        setup_failure.setattr(store, "_sync_directory", fail_at_issue_parent)
        with pytest.raises(store.CheckpointStoreUnavailable, match="unable to prepare durable directory"):
            store.append_checkpoint(root, first)
    assert not (issue_dir / "checkpoints").exists()
    assert store.read_head(root, first.issue_number) is None
    assert store.append_checkpoint(root, first).already_present is False
    second = make_checkpoint(execution_id="independent-execution")
    assert store.append_checkpoint(root, second).already_present is False
    assert {x.checkpoint for x in store.load_checkpoints(root, first.issue_number).valid} == {first, second}


# Mutation campaign regressions for the descriptor-pinned directory walk.
# These assertions exercise the real filesystem and descriptor lifetime,
# not merely whether a high-level checkpoint round trip succeeds.


def test_secure_directory_open_creates_private_nested_directories_and_closes_fd(
    tmp_path: Path,
) -> None:
    import os

    directory = tmp_path / "nested" / "checkpoints"
    assert not directory.exists()
    with store._open_directory(directory, create=True) as fd:
        assert os.path.samestat(os.fstat(fd), directory.stat())
        assert stat.S_ISDIR(os.fstat(fd).st_mode)
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(directory.parent.stat().st_mode) == 0o700
    with pytest.raises(OSError):
        os.fstat(fd)


def test_secure_directory_open_never_creates_missing_parent_on_read(tmp_path: Path) -> None:
    directory = tmp_path / "missing" / "records"
    with pytest.raises(FileNotFoundError):
        with store._open_directory(directory, create=False):
            pytest.fail("missing checkpoint directory unexpectedly opened")
    assert not directory.parent.exists()


@pytest.mark.parametrize("target_kind", ["file", "directory"])
def test_secure_directory_open_refuses_symlink_components(tmp_path: Path, target_kind: str) -> None:
    target = tmp_path / "real-target"
    if target_kind == "file":
        target.write_text("unsafe target", encoding="utf-8")
    else:
        target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=(target_kind == "directory"))
    with pytest.raises(store.CheckpointStoreUnavailable):
        with store._open_directory(link / "hidden", create=True):
            pytest.fail("symlink component was followed")
    assert not (target / "hidden").exists()


def test_secure_directory_open_rejects_parent_traversal(tmp_path: Path) -> None:
    path = tmp_path / ".." / "external"
    with pytest.raises(
        store.CheckpointStoreUnavailable, match="refusing parent traversal",
    ):
        with store._open_directory(path, create=True):
            pytest.fail("parent traversal was allowed")


def test_secure_directory_open_uses_dir_fd_and_nofollow_for_every_component(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    child = tmp_path / "secure" / "records"
    child.mkdir(parents=True)
    recorded = []
    original = os.open

    def observed_open(name, flags, *args, **kwargs):
        recorded.append((name, flags, kwargs.get("dir_fd")))
        return original(name, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store.os, "open", observed_open)
        with store._open_directory(child) as fd:
            assert os.path.samestat(os.fstat(fd), child.stat())
    assert len(recorded) >= 3
    assert recorded[0][2] is None
    assert all(not (flags & (os.O_WRONLY | os.O_RDWR)) for _, flags, _ in recorded)
    assert all(flags & os.O_DIRECTORY for _, flags, _ in recorded)
    assert all(flags & os.O_NOFOLLOW for _, flags, _ in recorded)
    assert all(dir_fd is not None for _, _, dir_fd in recorded[1:])

