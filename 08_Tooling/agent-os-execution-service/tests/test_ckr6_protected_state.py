"""Independent local adversarial tests for the protected CKR6 state port."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from agent_os_execution_service.ckr6_production.protected_state import (
    ProtectedApprovalState,
    ProtectedStateBlocked as Blocked,
)

REPO = "Blummer92/agent-os"
PR = 4255
A, B, C, D, F = (character * 40 for character in "abcdf")
RECORD = b'acknowledged-signed-intake-record'


@pytest.fixture
def build(tmp_path):
    directory = tmp_path / "trusted"
    directory.mkdir(mode=0o700)
    db = directory / "ckr6.db"
    original = {"active": True, "record": RECORD}

    def current(record):
        return original["active"] and record == original["record"]

    state = ProtectedApprovalState(db, original_is_active=current)
    state.bootstrap()
    return state, db, original, current


def forward(*pairs):
    allowed = set(pairs)

    def compare(base, head):
        if (base, head) not in allowed:
            return {"status": "diverged", "merge_base_commit": {"sha": A}, "base_commit": {"sha": base}}
        return {"status": "ahead", "merge_base_commit": {"sha": base}, "base_commit": {"sha": base}}

    return compare


def accept(state, head, *, compare=None, reverify=None, published=None):
    state.record_published_head(
        REPO, PR, head, expected_record=RECORD,
        compare=compare or forward((A, B), (B, C), (A, C)),
        reverify_current=reverify or (lambda: True),
        verify_published=published or (lambda: True),
    )


def test_bootstrap_read_and_registration_survive_restart(build):
    state, db, original, current = build
    assert state.read_active(REPO, PR) is None
    state.publish_active(REPO, PR, RECORD)
    state.publish_active(REPO, PR, RECORD)
    restarted = ProtectedApprovalState(db, original_is_active=current)
    assert restarted.read_active(REPO, PR) == RECORD
    assert restarted.snapshot(REPO, PR).latest_accepted_head is None


def test_revoke_persists_and_cannot_restore(build):
    state, db, original, current = build
    state.publish_active(REPO, PR, RECORD)
    state.revoke(REPO, PR)
    assert state.read_active(REPO, PR) is None
    restarted = ProtectedApprovalState(db, original_is_active=current)
    assert restarted.read_active(REPO, PR) is None
    with pytest.raises(Blocked, match="ckr6-protected-revoked"):
        restarted.publish_active(REPO, PR, RECORD)
    restarted.revoke(REPO, PR)  # repeat is idempotent


def test_revoke_before_install_prevents_resurrection(build):
    state, _, _, _ = build
    state.revoke(REPO, PR)
    with pytest.raises(Blocked, match="ckr6-protected-revoked"):
        state.publish_active(REPO, PR, RECORD)


def test_changed_original_intake_fails_closed(build):
    state, db, original, current = build
    state.publish_active(REPO, PR, RECORD)
    original["active"] = False
    with pytest.raises(Blocked, match="ckr6-protected-intake-revoked"):
        state.read_active(REPO, PR)
    with pytest.raises(Blocked, match="ckr6-protected-intake-revoked"):
        state.publish_active(REPO, PR, RECORD)
    with pytest.raises(Blocked, match="ckr6-protected-intake-revoked"):
        state.record_published_head(REPO, PR, A, expected_record=RECORD,
                                    compare=forward(), reverify_current=lambda: True,
                                    verify_published=lambda: True)


def test_conflicting_record_cannot_overwrite_original(build):
    state, _, original, _ = build
    state.publish_active(REPO, PR, RECORD)
    original["record"] = b"different-active-record"
    with pytest.raises(Blocked, match="ckr6-protected-record-conflict"):
        state.publish_active(REPO, PR, original["record"])


def test_rewind_and_divergence_rejected_after_b_accepted(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    accept(state, A)
    accept(state, B, compare=forward((A, B)))
    with pytest.raises(Blocked, match="ckr6-protected-head-not-forward"):
        accept(state, A)
    with pytest.raises(Blocked, match="ckr6-protected-head-not-forward"):
        accept(state, F)
    accept(state, C, compare=forward((B, C)))
    assert state.snapshot(REPO, PR).latest_accepted_head == C


def test_duplicate_delivery_is_idempotent(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    accept(state, A)
    accept(state, A, compare=lambda *_: pytest.fail("no compare for same head"))
    assert state.snapshot(REPO, PR).latest_accepted_head == A


def test_cas_refuses_concurrent_new_accepted_head(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    accept(state, A)

    def race():
        accept(state, B, compare=forward((A, B)))
        return True

    with pytest.raises(Blocked, match="ckr6-protected-state-changed"):
        accept(state, C, compare=forward((A, C)), published=race)
    assert state.snapshot(REPO, PR).latest_accepted_head == B


def test_revoke_race_refuses_commit(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)

    def race():
        state.revoke(REPO, PR)
        return True

    with pytest.raises(Blocked, match="ckr6-protected-state-changed"):
        accept(state, A, published=race)
    assert state.read_active(REPO, PR) is None


@pytest.mark.parametrize("proof_name", ["reverify", "published"])
def test_missing_proof_refused(build, proof_name):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    kwargs = {"reverify": lambda: False} if proof_name == "reverify" else {"published": lambda: False}
    with pytest.raises(Blocked, match="ckr6-protected-publication-unverified"):
        accept(state, A, **kwargs)
    assert state.snapshot(REPO, PR).latest_accepted_head is None


def test_forged_expected_record_fails(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    with pytest.raises(Blocked, match="ckr6-protected-record-changed"):
        state.record_published_head(REPO, PR, A, expected_record=b"forged",
                                    compare=forward(), reverify_current=lambda: True,
                                    verify_published=lambda: True)


def test_store_missing_after_restart_is_not_empty_approval(build):
    state, db, _, current = build
    state.publish_active(REPO, PR, RECORD)
    db.unlink()
    with pytest.raises(Blocked, match="ckr6-protected-source-unavailable"):
        ProtectedApprovalState(db, original_is_active=current).read_active(REPO, PR)


def test_untrusted_file_permissions_refused(build):
    state, db, _, _ = build
    os.chmod(db, 0o644)
    with pytest.raises(Blocked, match="ckr6-protected-file-untrusted"):
        state.read_active(REPO, PR)


def test_corrupt_record_fails_closed(build):
    state, db, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE approvals SET record = ? WHERE repository=? AND pr_number=?", (b"tampered", REPO, PR))
    with pytest.raises(Blocked, match="ckr6-protected-record-corrupt"):
        state.read_active(REPO, PR)


def test_bad_compare_and_missing_store_guards(build):
    state, _, _, _ = build
    with pytest.raises(Blocked, match="ckr6-protected-approval-missing"):
        state.require_progression(REPO, PR, A, compare=forward())
    state.publish_active(REPO, PR, RECORD)
    accept(state, A)
    with pytest.raises(Blocked, match="ckr6-protected-progression-unavailable"):
        state.require_progression(REPO, PR, B, compare=lambda *_: (_ for _ in ()).throw(OSError("private")))
    with pytest.raises(Blocked, match="ckr6-protected-head-not-forward"):
        state.require_progression(REPO, PR, B, compare=lambda *_: {"status": "ahead", "base_commit": {"sha": A}, "merge_base_commit": {"sha": F}})


def test_init_requires_private_directory(tmp_path):
    directory = tmp_path / "untrusted"
    directory.mkdir(mode=0o755)
    with pytest.raises(Blocked, match="ckr6-protected-directory-untrusted"):
        ProtectedApprovalState(directory / "db", original_is_active=lambda r: True).bootstrap()


def test_forged_progression_proof_denied(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    accept(state, A)
    with pytest.raises(Blocked, match="ckr6-protected-head-not-forward"):
        state.require_progression(REPO, PR, B, compare=lambda *_: {"status": "ahead", "base_commit": {"sha": A}})


def test_missing_pub_proof_callback_denied(build):
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    with pytest.raises(Blocked, match="ckr6-protected-publication-unavailable"):
        state.record_published_head(
            REPO, PR, A, expected_record=RECORD,
            compare=forward(), reverify_current=None,
            verify_published=lambda: True,
        )


def test_conflicting_record_on_restart_denied(build):
    state, db, original, current = build
    state.publish_active(REPO, PR, RECORD)
    state.record_published_head(REPO, PR, A, expected_record=RECORD,
                                compare=forward(), reverify_current=lambda: True,
                                verify_published=lambda: True)
    state2 = ProtectedApprovalState(db, original_is_active=current)
    assert state2.snapshot(REPO, PR).latest_accepted_head == A
    original["active"] = False
    with pytest.raises(Blocked, match="ckr6-protected-intake-revoked"):
        state2.snapshot(REPO, PR)

def test_status_readback_supersedes_head_before_cursor_commit(build):
    """Do not advance A when B becomes live during exact-head status readback."""
    state, _, _, _ = build
    state.publish_active(REPO, PR, RECORD)
    live = {"head": A}
    calls = []

    def verify_live():
        calls.append("live")
        return live["head"] == A

    def verify_status():
        calls.append("status")
        live["head"] = B
        return True

    with pytest.raises(Blocked, match="ckr6-protected-publication-unverified"):
        state.record_published_head(
            REPO, PR, A, expected_record=RECORD,
            compare=forward(), reverify_current=verify_live,
            verify_published=verify_status,
        )
    assert calls[-1] == "live"
    assert state.snapshot(REPO, PR).latest_accepted_head is None



@pytest.mark.parametrize("source_reason,expected", [
    ("source-unavailable", "ckr6-owner-authorization-source-unavailable"),
    ("source-incomplete", "ckr6-owner-authorization-source-incomplete"),
    ("source-ambiguous", "ckr6-owner-authorization-source-ambiguous"),
    ("trusted-record-malformed", "ckr6-owner-authorization-trusted-record-malformed"),
    ("authorization-expired", "ckr6-owner-authorization-authorization-expired"),
    ("authorization-superseded", "ckr6-owner-authorization-authorization-superseded"),
    ("authorization-missing", "ckr6-owner-authorization-authorization-missing"),
    ("authorization-revoked", "ckr6-protected-intake-revoked"),
])
def test_owner_decline_only_labels_confirmed_revocation(tmp_path, monkeypatch, source_reason, expected):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from agent_os_execution_service.ckr6_production import owner_authorization as owner
    from agent_os_execution_service.execution_authorization_source import ExecutionAuthorizationSourceReason as SourceReason

    class TestOwnerTransport:
        def read_authorization_source(self, repository, issue_number):
            pytest.fail("the source classifier is simulated for this adapter test")

    approval = owner.ScopedTaskApproval(
        decision_id="local-decision", task_id="local-task", repository=REPO,
        issue_number=4254, issue_digest="d" * 64, pr_number=PR,
        head_ref="topic", base_ref="main", base_sha=A, first_head_sha=B,
        allowed_paths=("src/file.py",), approved_at="2026-12-07T12:00:00Z",
        expires_at="2026-12-07T13:00:00Z",
    )
    current = SimpleNamespace(
        status=owner.ExecutionAuthorizationSourceStatus.CURRENT,
        evidence=SimpleNamespace(authorized_at=approval.approved_at, expires_at=approval.expires_at),
    )
    source = {"result": current}
    monkeypatch.setattr(owner, "_open_record", lambda *_: approval)
    monkeypatch.setattr(owner, "reacquire_execution_authorization", lambda **_: source["result"])
    intake = owner.OwnerAuthorizedIntake(
        transport=TestOwnerTransport(), key=b"x" * 32,
        clock=lambda: datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc),
    )
    directory = tmp_path / "trusted-source"
    directory.mkdir(mode=0o700)
    state = ProtectedApprovalState(directory / "ckr6.db", original_is_active=intake.original_is_active)
    state.bootstrap()
    state.publish_active(REPO, PR, RECORD)
    reason = SourceReason(source_reason)
    source["result"] = SimpleNamespace(
        status=owner.ExecutionAuthorizationSourceStatus.BLOCKED, reason_codes=(reason,),
    )
    with pytest.raises(Blocked, match=f"^{expected}$"):
        state.snapshot(REPO, PR)
    with pytest.raises(Blocked, match=f"^{expected}$"):
        state.publish_active(REPO, PR, RECORD)
    assert state.installed(REPO, PR).latest_accepted_head is None

    if reason is not SourceReason.AUTHORIZATION_REVOKED:
        source["result"] = current
        assert state.read_active(REPO, PR) == RECORD


@pytest.mark.parametrize("verdict", [None, 0, 1, "unavailable"])
def test_non_boolean_owner_result_is_unavailable_not_revoked(tmp_path, verdict):
    tmp_path.chmod(0o700)
    state = ProtectedApprovalState(tmp_path / "ckr6.db", original_is_active=lambda _: verdict)
    state.bootstrap()
    with pytest.raises(Blocked, match="^ckr6-protected-intake-unavailable$"):
        state.publish_active(REPO, PR, RECORD)
    assert state.installed(REPO, PR) is None


def test_head_change_after_local_writer_acquisition_rolls_back_cursor(build, monkeypatch):
    state, db, _, current = build
    state.publish_active(REPO, PR, RECORD)
    live = {"head": A}
    original = state._get

    def get_after_begin(con, repository, pr_number):
        result = original(con, repository, pr_number)
        if con.in_transaction:
            live["head"] = B
        return result

    monkeypatch.setattr(state, "_get", get_after_begin)
    with pytest.raises(Blocked, match="ckr6-protected-publication-unverified"):
        state.record_published_head(
            REPO, PR, A, expected_record=RECORD, compare=forward(),
            reverify_current=lambda: live["head"] == A, verify_published=lambda: True)
    restarted = ProtectedApprovalState(db, original_is_active=current)
    assert restarted.snapshot(REPO, PR).latest_accepted_head is None



@pytest.fixture
def witnessed(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import protected_state as mod

    primary, witness_dir = tmp_path / "primary", tmp_path / "independent"
    for directory in (primary, witness_dir):
        directory.mkdir(mode=0o700)
    authority, witness = primary / "approvals.db", witness_dir / "commitments.db"
    # Filesystem independence is a provisioning invariant; simulate distinct
    # mount IDs while still exercising real SQLite transactions on both files.
    device = mod._device
    monkeypatch.setattr(mod, "_device", lambda dir: device(dir) + (dir == witness_dir))

    def reopen():
        return ProtectedApprovalState(authority, original_is_active=lambda record: record == RECORD,
                                      witness_file=witness)

    store = reopen()
    store.bootstrap()
    return store, authority, witness, reopen


def _backup_db(source, dest):
    with sqlite3.connect(source) as original, sqlite3.connect(dest) as copy:
        original.backup(copy)


def test_witnessed_registration_and_cursor_survive_restart(witnessed):
    store, _, _, reopen = witnessed
    store.publish_active(REPO, PR, RECORD)
    accept(store, A)
    accept(reopen(), B)
    assert reopen().snapshot(REPO, PR).latest_accepted_head == B


@pytest.mark.parametrize("transition", ["cursor", "revocation", "registration"])
def test_primary_restore_cannot_restore_stale_authority(witnessed, tmp_path, transition):
    store, authority, _, reopen = witnessed
    if transition != "registration":
        store.publish_active(REPO, PR, RECORD)
        accept(store, A)
    backup = tmp_path / "older.db"
    _backup_db(authority, backup)
    if transition == "cursor":
        accept(store, B)
    elif transition == "revocation":
        store.revoke(REPO, PR)
    else:
        store.publish_active(REPO, PR, RECORD)
    _backup_db(backup, authority)
    restarted = reopen()
    for operation in (restarted.snapshot, restarted.installed, restarted.read_active):
        with pytest.raises(Blocked, match="witness-mismatch"):
            operation(REPO, PR)
    with pytest.raises(Blocked, match="witness-mismatch"):
        restarted.publish_active(REPO, PR, RECORD)
    with pytest.raises(Blocked, match="witness-mismatch"):
        restarted.require_progression(REPO, PR, A, compare=forward())


def test_witness_file_loss_blocks_and_is_not_repaired(witnessed):
    store, _, witness, reopen = witnessed
    store.publish_active(REPO, PR, RECORD)
    witness.unlink()
    with pytest.raises(Blocked, match="witness-unavailable"):
        reopen().snapshot(REPO, PR)
    with pytest.raises(Blocked, match="witness-unavailable"):
        reopen().active_targets()
    with pytest.raises(Blocked):
        reopen().bootstrap()
    assert not witness.exists()


def test_interrupted_local_commit_leaves_witness_ahead_and_blocks(witnessed, monkeypatch):
    store, _, _, reopen = witnessed
    store.publish_active(REPO, PR, RECORD)
    accept(store, A)
    check = store._check_commitment

    def lose_local_commit(*args, **kwargs):
        check(*args, **kwargs)
        if "staged" in kwargs:
            raise Blocked("fixture-stop-before-local-commit")

    monkeypatch.setattr(store, "_check_commitment", lose_local_commit)
    with pytest.raises(Blocked, match="fixture-stop-before-local-commit"):
        accept(store, B)
    with pytest.raises(Blocked, match="witness-mismatch"):
        reopen().snapshot(REPO, PR)


def test_same_filesystem_witness_is_refused(tmp_path):
    with pytest.raises(Blocked, match="witness-not-independent"):
        ProtectedApprovalState(tmp_path / "approvals.db", original_is_active=lambda _: False,
                               witness_file=tmp_path / "commitments.db")


# ------------------------------------------------ retirement and paged sweep
M = "e" * 40
TID = "1" * 64


def test_retirement_is_not_revocation_and_leaves_the_sweep(build):
    state, db, original, current = build
    state.publish_active(REPO, PR, RECORD)
    assert state.active_targets() == ((REPO, PR),)
    assert state.retire(REPO, PR, merge_commit=M, terminal_id=TID) is True
    assert state.active_targets() == ()
    assert state.active_targets_page() == ((), None)
    # The original grant is untouched: retirement grants and withdraws nothing.
    assert state.read_active(REPO, PR) == RECORD
    restarted = ProtectedApprovalState(db, original_is_active=current)
    assert restarted.retired(REPO, PR) == (M, TID)
    assert restarted.active_targets() == ()


def test_retirement_rechecks_original_grant_and_does_not_hide_revoked_assignment(build):
    state, _db, original, _current = build
    state.publish_active(REPO, PR, RECORD)
    # assignment() could have succeeded before the owner revokes this grant.
    original["active"] = False
    with pytest.raises(Blocked, match="ckr6-protected-intake-revoked"):
        state.retire(REPO, PR, merge_commit=M, terminal_id=TID)
    assert state.retired(REPO, PR) is None
    assert state.active_targets() == ((REPO, PR),)


def test_retirement_is_idempotent_and_conflicts_fail_closed(build):
    state, *_ = build
    state.publish_active(REPO, PR, RECORD)
    state.retire(REPO, PR, merge_commit=M, terminal_id=TID)
    assert state.retire(REPO, PR, merge_commit=M, terminal_id=TID) is True
    with pytest.raises(Blocked, match="ckr6-protected-retirement-conflict"):
        state.retire(REPO, PR, merge_commit=M, terminal_id="2" * 64)
    with pytest.raises(Blocked, match="ckr6-protected-retirement-conflict"):
        state.retire(REPO, PR, merge_commit=F, terminal_id=TID)
    assert state.retired(REPO, PR) == (M, TID)


@pytest.mark.parametrize("setup", ["revoked", "never-installed", "revoked-before-install"])
def test_revoked_or_missing_target_cannot_be_retired(build, setup):
    state, *_ = build
    if setup != "never-installed":
        if setup == "revoked":
            state.publish_active(REPO, PR, RECORD)
        state.revoke(REPO, PR)
    with pytest.raises(Blocked, match="ckr6-protected-retirement-not-active"):
        state.retire(REPO, PR, merge_commit=M, terminal_id=TID)
    assert state.retired(REPO, PR) is None


@pytest.mark.parametrize("merge_commit, terminal_id", [
    ("E" * 40, TID), ("e" * 39, TID), (M, "x" * 64), (M, None), (None, TID),
])
def test_retirement_identity_is_validated(build, merge_commit, terminal_id):
    state, *_ = build
    state.publish_active(REPO, PR, RECORD)
    with pytest.raises(Blocked):
        state.retire(REPO, PR, merge_commit=merge_commit, terminal_id=terminal_id)


def test_deleting_a_retirement_row_only_readds_the_target(build):
    state, db, *_ = build
    state.publish_active(REPO, PR, RECORD)
    state.retire(REPO, PR, merge_commit=M, terminal_id=TID)
    with sqlite3.connect(db) as con:
        con.execute("DELETE FROM retirements")
    assert state.active_targets() == ((REPO, PR),)
    assert state.read_active(REPO, PR) == RECORD


def test_legacy_store_without_retirements_table_still_enumerates(build):
    state, db, *_ = build
    state.publish_active(REPO, PR, RECORD)
    with sqlite3.connect(db) as con:
        con.execute("DROP TABLE retirements")
    assert state.active_targets() == ((REPO, PR),)
    assert state.retired(REPO, PR) is None
    state.retire(REPO, PR, merge_commit=M, terminal_id=TID)  # created on demand
    assert state.active_targets() == ()


def test_sweep_pages_beyond_one_hundred_targets_without_global_failure(build):
    state, *_ = build
    numbers = list(range(1, 251))
    for number in numbers:
        state.publish_active(REPO, number, RECORD)
    with pytest.raises(Blocked, match="ckr6-protected-targets-oversized"):
        state.active_targets()  # the existing bounded contract is unchanged
    seen, cursor, pages = [], None, 0
    while True:
        page, cursor = state.active_targets_page(after=cursor, limit=100)
        seen.extend(number for _, number in page)
        pages += 1
        if cursor is None:
            break
    assert seen == numbers and pages == 3
    for number in numbers[:200]:
        state.retire(REPO, number, merge_commit=M, terminal_id=TID)
    state.revoke(REPO, 250)
    assert [n for _, n in state.active_targets()] == list(range(201, 250))


@pytest.mark.parametrize("after", [("other/repo", 1), (REPO, 0), [REPO, 1], (REPO,)])
def test_page_cursor_is_validated(build, after):
    state, *_ = build
    with pytest.raises(Blocked):
        state.active_targets_page(after=after)


def test_witnessed_retirement_requires_consistent_authority(witnessed, tmp_path):
    store, authority, witness, reopen = witnessed
    store.publish_active(REPO, PR, RECORD)
    snapshot = tmp_path / "primary-before-revoke.db"
    _backup_db(authority, snapshot)
    store.revoke(REPO, PR)
    # A rolled-back primary cannot turn a revoked target into a retirement.
    _backup_db(snapshot, authority)
    with pytest.raises(Blocked):
        reopen().retire(REPO, PR, merge_commit=M, terminal_id=TID)


def test_concurrent_retirements_settle_exactly_once(build):
    import threading
    state, db, original, current = build
    state.publish_active(REPO, PR, RECORD)
    results, barrier = [], threading.Barrier(4)

    def worker(identity):
        store = ProtectedApprovalState(db, original_is_active=current)
        barrier.wait()
        try:
            results.append(store.retire(REPO, PR, merge_commit=M, terminal_id=identity))
        except Blocked as exc:
            results.append(str(exc))

    threads = [threading.Thread(target=worker, args=(TID,)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [True] * 4
    assert state.retired(REPO, PR) == (M, TID)
