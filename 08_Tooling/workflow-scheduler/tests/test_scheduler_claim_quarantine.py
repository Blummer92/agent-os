"""Quarantine of a reserved coding-worker claim whose holder stopped without a receipt."""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import sqlite3

import pytest
from workflow_scheduler.execution.posix_process_adapter import PosixProcessAdapterError
from workflow_scheduler.repository import (
    HolderTerminationAttestation, SQLiteRepository, current_holder_cgroup,
)

from _holder_cgroup import FakeHolderCgroup
from _scheduler_fixtures import (
    BIND, REQ, claim_coding_worker, coding_worker_task, noncanonical, raw, schema,
    traced, write,
)

UNIT = "agent-os-ckr6-reconcile.service"


@pytest.fixture
def holder(monkeypatch, tmp_path):
    return FakeHolderCgroup(monkeypatch, tmp_path, SQLiteRepository, "/system.slice/" + UNIT)


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "claims.sqlite")


def service_evidence(path, **changes):
    evidence = importlib.import_module(
        "workflow_scheduler.execution.posix_process_adapter").ServiceInvocationTerminationEvidence
    return evidence(**{**dict(
        invocation_cgroup_path=path, unit_name=UNIT, active_state="inactive",
        main_process_exited=True), **changes})


def attest(token, evidence, **changes):
    return HolderTerminationAttestation(**{**dict(
        task_id="job", request_id=REQ, claim_token_sha256=hashlib.sha256(token.encode()).hexdigest(),
        termination_evidence=evidence, review_evidence_identity="review-7"), **changes})


def claimed(db, **chain):
    repo = SQLiteRepository(db)
    coding_worker_task(repo)
    return repo, claim_coding_worker(repo, **chain)


def state(db):
    task = raw(db, "SELECT status, payload, lease_lock, execution_claim_token FROM tasks WHERE id='job'")[0]
    return task, raw(db, "SELECT * FROM audit_log WHERE event_type='task_governance_blocked'")


def quarantine(repo, attestation, *, request_id=REQ, receipt_absent=True, **unsettled):
    return repo.quarantine_unreceipted_coding_worker_claim(
        "job", request_id, attestation=attestation, receipt_absent=receipt_absent, **unsettled)


@pytest.mark.parametrize("chain, authorized", [
    (dict(reserve=True), False),
    (dict(guidance=True), False),
    (dict(guidance=True, authorize=True), True),
    (dict(authorize=True), True),
])
def test_a_reserved_claim_ends_once_as_an_unknown_provider_outcome(db, holder, chain, authorized):
    repo, token = claimed(db, **chain)
    holder.terminate()
    proof = attest(token, service_evidence(holder.path))
    assert quarantine(repo, proof) is True
    task, events = state(db)
    payload = json.loads(task["payload"])
    assert (task["status"], task["lease_lock"], task["execution_claim_token"]) == (
        "governance_blocked", None, None)
    assert payload["error"] == "provider-outcome-unknown"
    assert payload["coding_worker_request_id"] == REQ and "external_execution_state" not in payload
    assert payload.get("guidance_delivery") == (BIND if chain.get("guidance") else None)
    assert [json.loads(event["details"])["details"] for event in events] == [{
        "reason": "provider-outcome-unknown", "provider_dispatch_authorized": authorized,
        "review_evidence_identity": "review-7", "holder_invocation": holder.path}]
    # A repeat changes nothing, and nothing can claim the task again.
    assert quarantine(repo, proof) is False
    assert repo.try_claim_execution("job", prearm_external_reconciliation=True) is None
    assert state(db) == (task, events)
    repo.close()


@pytest.mark.parametrize("wrong", [
    dict(evidence=dict(active_state="activating")),
    dict(evidence=dict(active_state="active")),
    dict(evidence=dict(main_process_exited=False)),
    dict(evidence=dict(unit_name="agent-os-ckr6-qa-sweep.service")),
    dict(evidence=dict(invocation_cgroup_path="/other/" + UNIT)),
    dict(attestation=dict(task_id="job-2")),
    dict(attestation=dict(request_id="req-other")),
    dict(attestation=dict(claim_token_sha256="0" * 64)),
    dict(request_id="req-other"),
    dict(receipt_absent=False), dict(receipt_absent=1), dict(receipt_absent=None),
])
def test_any_unproven_binding_leaves_the_claim_held(db, holder, wrong):
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    before = state(db)
    evidence = service_evidence(holder.path, **wrong.get("evidence", {}))
    assert quarantine(
        repo, attest(token, evidence, **wrong.get("attestation", {})),
        request_id=wrong.get("request_id", REQ),
        receipt_absent=wrong.get("receipt_absent", True)) is False
    assert state(db) == before
    repo.close()


def test_a_live_holder_cgroup_overrules_the_service_manager(db, holder):
    repo, token = claimed(db, authorize=True)
    before = state(db)
    assert quarantine(repo, attest(token, service_evidence(holder.path))) is False
    assert state(db) == before
    repo.close()


def test_a_task_with_an_altered_request_is_refused(db, holder):
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    write(db, "UPDATE tasks SET payload=json_set(payload,'$.coding_worker_request_id','other') WHERE id='job'")
    assert quarantine(repo, attest(token, service_evidence(holder.path))) is False
    repo.close()


def test_an_unreserved_claim_belongs_to_stranded_recovery_only(db, holder):
    repo, token = claimed(db)
    holder.terminate()
    proof = attest(token, service_evidence(holder.path))
    assert quarantine(repo, proof) is False
    assert repo.recover_stranded_coding_worker_claim("job", REQ, attestation=proof) is True
    assert quarantine(repo, proof) is False
    assert len(state(db)[1]) == 1
    repo.close()


def test_a_failed_audit_write_rolls_the_quarantine_back(db, holder):
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    before = state(db)
    schema(db, "CREATE TRIGGER fail BEFORE INSERT ON audit_log BEGIN SELECT RAISE(ABORT, 'injected'); END")
    with pytest.raises(sqlite3.Error):
        quarantine(repo, attest(token, service_evidence(holder.path)))
    assert state(db) == before
    repo.close()


def test_only_the_two_exact_evidence_types_are_accepted(db, holder):
    proof = attest("tok", service_evidence(holder.path))

    class Forged(type(proof.termination_evidence)):
        pass

    forged = Forged(invocation_cgroup_path=holder.path, unit_name=UNIT,
                    active_state="inactive", main_process_exited=True)
    for value in (forged, object(), None):
        with pytest.raises(TypeError):
            attest("tok", value)
    repo = SQLiteRepository(db)
    with pytest.raises(TypeError, match=r"^an exact HolderTerminationAttestation is required$"):
        quarantine(repo, object())
    repo.close()


@pytest.mark.parametrize("changes", [
    dict(unit_name=""), dict(active_state=None), dict(invocation_cgroup_path=""),
    dict(invocation_cgroup_path="/" + "x" * 1024), dict(main_process_exited=1),
])
def test_malformed_service_evidence_is_refused(changes):
    with pytest.raises(PosixProcessAdapterError, match="must be"):
        service_evidence("/sys/fs/cgroup/system.slice/" + UNIT, **changes)



@pytest.mark.parametrize(("task_id", "request_id"), [
    ("", REQ),
    ("job", ""),
    (["job"], REQ),
    ("job", [REQ]),
])
def test_quarantine_refuses_malformed_identity_before_database_access(
    db, holder, monkeypatch, task_id, request_id,
):
    """An invalid identity must not enter the protected SQLite transaction."""
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    proof = attest(token, service_evidence(holder.path))
    before = state(db)
    with monkeypatch.context() as patch:
        def forbidden_connection():
            pytest.fail("malformed quarantine identity reached the database")
        patch.setattr(repo, "_get_connection", forbidden_connection)
        assert repo.quarantine_unreceipted_coding_worker_claim(
            task_id, request_id, attestation=proof, receipt_absent=True,
        ) is False
    assert state(db) == before
    repo.close()


def test_quarantine_audit_matches_the_exact_task_workflow_and_write_stamp(db, holder):
    """The durable audit envelope must identify the one row actually blocked."""
    repo, token = claimed(db, guidance=True, authorize=True)
    holder.terminate()
    assert quarantine(repo, attest(token, service_evidence(holder.path))) is True
    [event] = raw(
        db, "SELECT event_type, task_id, workflow_id, details FROM audit_log "
            "WHERE event_type = 'task_governance_blocked'",
    )
    [task] = raw(db, "SELECT status, updated_at FROM tasks WHERE id='job'")
    envelope = json.loads(event["details"])
    assert (event["event_type"], event["task_id"], event["workflow_id"]) == (
        "task_governance_blocked", "job", "wf",
    )
    assert (envelope["event_type"], envelope["task_id"], envelope["workflow_id"]) == (
        "task_governance_blocked", "job", "wf",
    )
    assert envelope["timestamp"] == task["updated_at"]
    assert envelope["status_before"] == "running"
    assert envelope["status_after"] == task["status"] == "governance_blocked"
    assert envelope["details"]["reason"] == "provider-outcome-unknown"
    assert envelope["details"]["provider_dispatch_authorized"] is True
    repo.close()


def test_quarantine_uses_the_existing_canonical_sql_spelling(db, holder):
    """Apply the same SQL spelling contract enforced for other writers."""
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    outcome, statements = traced(
        repo, lambda: quarantine(repo, attest(token, service_evidence(holder.path))),
    )
    assert outcome is True
    assert any(statement.startswith("BEGIN IMMEDIATE") for statement in statements)
    assert any(statement.startswith("UPDATE tasks SET status") for statement in statements)
    assert noncanonical(statements) == {}
    repo.close()


def test_a_claim_in_the_root_cgroup_is_reported_as_unrecoverable(holder):
    assert current_holder_cgroup() == holder.path
    holder.become("/")
    assert current_holder_cgroup() is None


@pytest.mark.parametrize("chain, authorized", [(dict(guidance=True), False), (dict(authorize=True), True)])
def test_an_unsettleable_result_ends_once_under_its_own_reason(db, holder, chain, authorized):
    """A receipt that settlement can no longer accept is not an unknown provider outcome."""
    repo, token = claimed(db, **chain)
    holder.terminate()
    proof = attest(token, service_evidence(holder.path))
    assert quarantine(repo, proof, receipt_absent=False, result_unsettled=True) is True
    task, events = state(db)
    payload = json.loads(task["payload"])
    assert (task["status"], task["lease_lock"], task["execution_claim_token"]) == (
        "governance_blocked", None, None)
    assert payload["error"] == "worker-result-not-settled" and "external_execution_state" not in payload
    assert [json.loads(event["details"])["details"] for event in events] == [{
        "reason": "worker-result-not-settled", "provider_dispatch_authorized": authorized,
        "review_evidence_identity": "review-7", "holder_invocation": holder.path}]
    assert quarantine(repo, proof, receipt_absent=False, result_unsettled=True) is False
    assert state(db) == (task, events)
    repo.close()


@pytest.mark.parametrize("receipt_absent, result_unsettled", [
    (True, True), (False, False), (False, 1), (1, False), (1, True), (0, True), (None, True), (True, 0),
])
def test_exactly_one_receipt_statement_must_be_true(db, holder, receipt_absent, result_unsettled):
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    before = state(db)
    assert quarantine(repo, attest(token, service_evidence(holder.path)), receipt_absent=receipt_absent,
                      result_unsettled=result_unsettled) is False
    assert state(db) == before
    repo.close()


def test_an_unsettleable_result_still_needs_the_holder_to_be_gone(db, holder):
    repo, token = claimed(db, authorize=True)
    before = state(db)
    assert quarantine(repo, attest(token, service_evidence(holder.path)),
                      receipt_absent=False, result_unsettled=True) is False
    assert state(db) == before
    repo.close()


def test_an_unreadable_cgroup_is_not_a_removed_one(db, holder, monkeypatch):
    repo, token = claimed(db, authorize=True)
    holder.terminate()
    before = state(db)
    real = os.lstat

    def denied(path, *args, **kwargs):
        if path == holder.path:
            raise PermissionError(13, "denied")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", denied)
        assert quarantine(repo, attest(token, service_evidence(holder.path))) is False
    assert state(db) == before
    repo.close()
