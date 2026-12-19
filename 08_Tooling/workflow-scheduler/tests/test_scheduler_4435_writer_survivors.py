"""PR #4435 writer mutation lanes: every surviving mutant at dc1aa91a, killed.

The hosted scheduler-4435-writers lanes reported 179 positive and 90
negative survivors. Each test below pins one behaviour those survivors
showed was unchecked: one perturbation of an otherwise valid held claim at
a time, exact persisted payloads and audit rows, the unbindable-input
guards, update_task's stale-write, provenance and audit paths, and the
canonical SQL each protected writer sends. Same-host SQLite only; nothing
here establishes provider receipt or production authorization.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import sqlite3
from datetime import timedelta

import pytest
from workflow_scheduler.audit.audit_logger import AuditEvent
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus,
    WorkflowMode, WorkflowPlan, WorkflowStatus,
)
from workflow_scheduler.repository import (
    HolderTerminationAttestation, SQLiteRepository,
)
from workflow_scheduler.time_utils import parse_utc_storage, utc_now, utc_storage_string

from _holder_cgroup import FakeHolderCgroup

REQ = "req-job"
BIND = {
    "classification": "launch-bound-provider-receipt-unverified",
    "guidance_identity_sha256": "a" * 64,
    "launch_context_sha256": "b" * 64,
}
UNBINDABLE = ["job"]  # truthy, not a string, and SQLite cannot bind it


# ----------------------------------------------------------------- helpers
@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "survivors.sqlite")


HOLDER: FakeHolderCgroup | None = None


@pytest.fixture(autouse=True)
def holder(monkeypatch, tmp_path):
    """Claims here are bound to a holder in a disposable cgroup (Q-02)."""
    global HOLDER
    HOLDER = FakeHolderCgroup(monkeypatch, tmp_path, SQLiteRepository)
    # Terminated by default, so a recovery refusal test isolates the one
    # condition it names instead of refusing at the holder check (PR #4437
    # writer mutation lane). Tests about a live holder call HOLDER.revive().
    HOLDER.terminate()
    yield HOLDER
    HOLDER = None


def claimed(db, *, reserve=False, guidance=False, authorize=False,
            workflow_status=WorkflowStatus.RUNNING):
    repo = SQLiteRepository(db)
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=workflow_status, tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="coding-worker:fix",
        idempotency_key=REQ, mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQ}))
    repo.create_approval_request(ApprovalRequest(
        id="ap1", task_id="job", requested_by="owner", decision=ApprovalDecision.APPROVED))
    token = repo.try_claim_execution("job", prearm_external_reconciliation=True)
    assert token
    if reserve or guidance or authorize:
        assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    if guidance:
        assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    if authorize:
        assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    return repo, token


def raw(db, sql, args=()):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


def write(db, sql, args=()):
    with sqlite3.connect(db) as conn:
        assert conn.execute(sql, args).rowcount == 1


def task_row(db, task_id="job"):
    found = raw(db, "SELECT * FROM tasks WHERE id=?", (task_id,))[0]
    found["payload"] = json.loads(found["payload"])
    return found


def set_payload(db, payload):
    write(db, "UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))


def audits(db, task_id="job"):
    rows = raw(db, "SELECT event_type, task_id, workflow_id, details FROM audit_log "
                   "WHERE task_id=? ORDER BY id", (task_id,))
    for r in rows:
        r["details"] = json.loads(r["details"])
    return rows


def read(repo, task_id="job", request_id=REQ, **kw):
    args = {"workflow_id": "wf", "owner": "owner", "operation": "fix"}
    args.update(kw)
    return repo.read_unconfirmed_coding_worker_claim(task_id, request_id, **args)


def proven_termination(path=None):
    path = HOLDER.path if path is None else path
    # Resolved at call time, as the repository does.
    evidence = importlib.import_module(
        "workflow_scheduler.execution.posix_process_adapter").ContainedTerminationEvidence
    return evidence(
        invocation_cgroup_path=path, contained=True, child_exit_observed=True,
        communication_completed=True, return_code=-9,
        populated_confirmed_clear=True, cleanup_confirmed=True)


def attestation(token, *, task_id="job", request_id=REQ):
    return HolderTerminationAttestation(
        task_id=task_id, request_id=request_id,
        claim_token_sha256=hashlib.sha256(token.encode()).hexdigest(),
        termination_evidence=proven_termination(),
        review_evidence_identity="review-1")


# ------------------------------------------ unbindable and empty inputs
@pytest.mark.parametrize("bad", [UNBINDABLE, "", None])
def test_every_protected_reader_and_writer_refuses_bad_ids_without_raising(db, bad):
    repo, token = claimed(db)
    assert read(repo, task_id=bad) is None
    assert repo.has_unconfirmed_execution_claim(bad, REQ, token) is False
    assert repo.abort_unlaunched_coding_worker_claim(bad, REQ, claim_token=token) is False
    assert repo.recover_stranded_coding_worker_claim(
        bad, REQ, attestation=attestation(token)) is False
    assert repo.coding_worker_provider_dispatch_authorized(bad, REQ) is False
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.record_coding_worker_guidance_launch(bad, REQ, token, BIND) is False
    assert repo.authorize_coding_worker_provider_dispatch(bad, REQ, token) is False
    assert task_row(db)["status"] == TaskStatus.RUNNING.value
    repo.close()


@pytest.mark.parametrize(("case", "task_id", "request_id", "bad_token"), [
    ("empty-task-id", "", REQ, None),
    ("non-string-request-id", "job", UNBINDABLE, None),
    ("truthy-non-string-token", "job", REQ, 1),
])
def test_abort_rejects_invalid_arguments_before_database_access(
    db, monkeypatch, case, task_id, request_id, bad_token,
):
    """Reject malformed recovery identity without even opening a transaction.

    In addition to preserving the held claim, the abort entrypoint must
    short-circuit malformed inputs. This catches mutant changes that combine
    independent identity guards into an AND expression and accidentally
    enter the SQLite writer on malformed input.
    """
    repo, token = claimed(db)
    before = task_row(db)
    with monkeypatch.context() as patch:
        def forbidden_connection():
            pytest.fail(f"{case}: malformed abort reached the database")
        patch.setattr(repo, "_get_connection", forbidden_connection)
        assert repo.abort_unlaunched_coding_worker_claim(
            task_id, request_id,
            claim_token=token if bad_token is None else bad_token,
        ) is False
    assert task_row(db) == before
    assert audits(db) == []
    repo.close()


# ------------------------------------------ read_unconfirmed_coding_worker_claim
def test_readback_returns_the_token_in_every_qualifying_state(db):
    repo, token = claimed(db)
    assert read(repo) == token  # unconfirmed
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert read(repo) == token  # dispatch_reserved
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    assert read(repo) == token  # dispatch_reserved with guidance delivery
    repo.close()


@pytest.mark.parametrize("column,value", [
    ("action", "coding-worker:other"),
    ("mode", TaskMode.GATE.value),
    ("production_ready", 0),
    ("status", TaskStatus.PENDING.value),
    ("lease_lock", ""),
    ("lease_lock", None),
    ("execution_claim_token", ""),
    ("execution_claim_token", b"tok"),
])
def test_readback_refuses_each_single_row_defect(db, column, value):
    repo, token = claimed(db)
    write(db, f"UPDATE tasks SET {column}=? WHERE id='job'", (value,))
    assert read(repo) is None
    repo.close()


@pytest.mark.parametrize("payload", [
    ["coding_worker_request_id", "external_execution_state"],
    {"coding_worker_request_id": REQ, "external_execution_state": "unconfirmed", "x": 1},
    {"coding_worker_request_id": "other", "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": REQ, "external_execution_state": "launched"},
])
def test_readback_refuses_each_single_payload_defect(db, payload):
    repo, _ = claimed(db)
    set_payload(db, payload)
    assert read(repo) is None
    repo.close()


def test_readback_refuses_wrong_caller_binding(db):
    repo, token = claimed(db)
    assert read(repo, workflow_id="other") is None
    assert read(repo, owner="other") is None
    assert read(repo, operation="other") is None
    assert read(repo) == token
    repo.close()


# ------------------------------------------ has_unconfirmed_execution_claim
def test_unconfirmed_check_is_true_for_both_held_external_states(db):
    repo, token = claimed(db)
    assert repo.has_unconfirmed_execution_claim("job", REQ, token) is True
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.has_unconfirmed_execution_claim("job", REQ, token) is True
    repo.close()


@pytest.mark.parametrize("column,value", [
    ("lease_lock", ""),
    ("status", TaskStatus.PENDING.value),
    ("payload", "not json"),
    ("payload", json.dumps(["external_execution_state", "coding_worker_request_id"])),
    ("payload", json.dumps({"coding_worker_request_id": REQ,
                            "external_execution_state": "launched"})),
    ("payload", json.dumps({"coding_worker_request_id": "other",
                            "external_execution_state": "unconfirmed"})),
])
def test_unconfirmed_check_refuses_each_single_defect(db, column, value):
    repo, token = claimed(db)
    write(db, f"UPDATE tasks SET {column}=? WHERE id='job'", (value,))
    assert repo.has_unconfirmed_execution_claim("job", REQ, token) is False
    repo.close()


def test_unconfirmed_check_needs_the_exact_token_and_request(db):
    repo, token = claimed(db)
    assert repo.has_unconfirmed_execution_claim("job", REQ, "other-token") is False
    assert repo.has_unconfirmed_execution_claim("job", "other", token) is False
    assert repo.has_unconfirmed_execution_claim("job", REQ, "") is False
    repo.close()


# ------------------------------------------ record_coding_worker_guidance_launch
def test_guidance_refuses_an_unexpected_payload_key(db):
    repo, token = claimed(db, reserve=True)
    set_payload(db, {"coding_worker_request_id": REQ,
                     "external_execution_state": "dispatch_reserved", "x": 1})
    before = task_row(db)
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    assert task_row(db) == before
    repo.close()


def test_guidance_refuses_another_request_and_an_unheld_claim(db):
    repo, token = claimed(db, reserve=True)
    before = task_row(db)
    assert repo.record_coding_worker_guidance_launch("job", "other", token, BIND) is False
    write(db, "UPDATE tasks SET lease_lock='' WHERE id='job'")
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    write(db, "UPDATE tasks SET lease_lock=? WHERE id='job'", (before["lease_lock"],))
    assert task_row(db) == before
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    assert task_row(db)["payload"] == {
        "coding_worker_request_id": REQ, "external_execution_state": "dispatch_reserved",
        "guidance_delivery": BIND}
    repo.close()


# ------------------------------------------ authorize_coding_worker_provider_dispatch
def test_authorization_refuses_an_empty_lease_and_an_unexpected_key(db):
    repo, token = claimed(db, reserve=True)
    write(db, "UPDATE tasks SET lease_lock='' WHERE id='job'")
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    write(db, "UPDATE tasks SET lease_lock='2026-12-19T00:00:00Z' WHERE id='job'")
    set_payload(db, {"coding_worker_request_id": REQ,
                     "external_execution_state": "dispatch_reserved", "x": 1})
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert raw(db, "SELECT * FROM coding_worker_dispatch_authorizations") == []
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is False
    repo.close()


def test_authorization_records_one_exact_row(db):
    repo, token = claimed(db, guidance=True)
    assert repo.authorize_coding_worker_provider_dispatch("job", "other", token) is False
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    rows = raw(db, "SELECT task_id, request_id, claim_token_sha256 "
                   "FROM coding_worker_dispatch_authorizations")
    assert rows == [{"task_id": "job", "request_id": REQ,
                     "claim_token_sha256": hashlib.sha256(token.encode()).hexdigest()}]
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is True
    assert repo.coding_worker_provider_dispatch_authorized("job", "other") is False
    repo.close()


# ------------------------------------------ abort_unlaunched_coding_worker_claim
@pytest.mark.parametrize("column,value", [
    ("lease_lock", ""),
    ("mode", TaskMode.GATE.value),
    ("action", "other:fix"),
    ("payload", json.dumps(["coding_worker_request_id", "external_execution_state"])),
    ("payload", json.dumps({"coding_worker_request_id": REQ,
                            "external_execution_state": "unconfirmed", "x": 1})),
])
def test_abort_refuses_each_single_defect_and_changes_nothing(db, column, value):
    repo, token = claimed(db)
    write(db, f"UPDATE tasks SET {column}=? WHERE id='job'", (value,))
    before = task_row(db)
    assert repo.abort_unlaunched_coding_worker_claim("job", REQ, claim_token=token) is False
    assert task_row(db) == before
    assert audits(db) == []
    repo.close()


def test_abort_refuses_another_request_in_its_atomic_update(db):
    repo, token = claimed(db)
    before = task_row(db)
    assert repo.abort_unlaunched_coding_worker_claim("job", "other", claim_token=token) is False
    assert task_row(db) == before
    assert audits(db) == []
    repo.close()


def test_abort_persists_the_exact_block_and_audit(db):
    repo, token = claimed(db)
    assert repo.abort_unlaunched_coding_worker_claim("job", REQ, claim_token=token) is True
    row = task_row(db)
    assert row["status"] == TaskStatus.GOVERNANCE_BLOCKED.value
    assert row["payload"] == {"coding_worker_request_id": REQ,
                              "error": "unlaunched-original-claim-blocked"}
    assert row["execution_claim_token"] is None and row["lease_lock"] is None
    [event] = audits(db)
    stamp = event["details"].pop("timestamp")
    assert stamp == row["updated_at"]
    assert event == {
        "event_type": "task_governance_blocked", "task_id": "job", "workflow_id": "wf",
        "details": {
            "__workflow_scheduler_audit_envelope_version__": 1,
            "event_type": "task_governance_blocked",
            "task_id": "job",
            "workflow_id": "wf",
            "status_before": TaskStatus.RUNNING.value,
            "status_after": TaskStatus.GOVERNANCE_BLOCKED.value,
            "details": {"reason": "unlaunched-original-claim-blocked"},
        },
    }
    assert repo.get_audit_log(task_id="job")[0]["event_type"] == "task_governance_blocked"
    repo.close()


# ------------------------------------------ recover_stranded_coding_worker_claim
def test_recovery_refuses_an_empty_lease_even_with_a_valid_attestation(db):
    repo, token = claimed(db)
    write(db, "UPDATE tasks SET lease_lock='' WHERE id='job'")
    before = task_row(db)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert task_row(db) == before
    assert audits(db) == []
    repo.close()


def test_recovery_audit_names_the_task_workflow(db):
    repo, token = claimed(db)
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is True
    [event] = audits(db)
    assert event["workflow_id"] == "wf"
    assert event["details"]["workflow_id"] == "wf"
    assert event["details"]["details"]["reason"] == (
        "stranded-original-claim-recovered-after-holder-termination")
    repo.close()


# ------------------------------------------ canonical SQL from every protected writer
_KEYWORDS = frozenset("""
    SELECT FROM WHERE AND OR NOT EXISTS IN IS NULL UPDATE SET INSERT INTO VALUES
    ORDER BY DESC ASC LIMIT CASE WHEN THEN ELSE END BEGIN IMMEDIATE COMMIT ROLLBACK
    COALESCE REPLACE
""".split())
_QUOTED = re.compile(r"'(?:[^']|'')*'")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _noncanonical(statement):
    """Words that break the one SQL spelling: KEYWORDS upper, identifiers lower."""
    bad = []
    for word in _WORD.findall(_QUOTED.sub("''", statement)):
        wanted = word.upper() if word.upper() in _KEYWORDS else word.lower()
        if word != wanted:
            bad.append(word)
    return bad


def _traced(repo, call):
    sent = []
    conn = repo._get_connection()
    conn.set_trace_callback(sent.append)
    try:
        call()
    finally:
        conn.set_trace_callback(None)
    assert sent, "the writer sent no SQL"
    return sent


def _assert_canonical(sent):
    offenders = {s: _noncanonical(s) for s in sent if _noncanonical(s)}
    assert offenders == {}


def test_coding_worker_writers_send_canonical_sql(db):
    repo, token = claimed(db)
    _assert_canonical(_traced(repo, lambda: read(repo)))
    _assert_canonical(_traced(
        repo, lambda: repo.has_unconfirmed_execution_claim("job", REQ, token)))
    sent = _traced(repo, lambda: repo.reserve_coding_worker_launch("job", REQ, token))
    assert any(s.startswith("BEGIN IMMEDIATE") for s in sent)
    assert any(s.startswith("UPDATE tasks SET payload") for s in sent)
    _assert_canonical(sent)
    assert task_row(db)["payload"]["external_execution_state"] == "dispatch_reserved"
    _assert_canonical(_traced(
        repo, lambda: repo.record_coding_worker_guidance_launch("job", REQ, token, BIND)))
    _assert_canonical(_traced(
        repo, lambda: repo.authorize_coding_worker_provider_dispatch("job", REQ, token)))
    _assert_canonical(_traced(
        repo, lambda: repo.coding_worker_provider_dispatch_authorized("job", REQ)))
    sent = _traced(repo, lambda: repo.settle_unconfirmed_execution(
        "job", REQ, claim_token=token, success=True, output={"proof": True}))
    assert any(s.startswith("UPDATE tasks SET status") for s in sent)
    _assert_canonical(sent)
    assert task_row(db)["status"] == "completed"
    repo.close()


@pytest.mark.parametrize("defect", ["wrong-token", "released"])
def test_reserve_refuses_an_unheld_claim_before_reading_its_payload(db, defect):
    """PR #4437 mutation lane: an unheld claim is refused before its payload is
    parsed, so even an unparseable payload cannot raise out of the refusal."""
    repo, token = claimed(db)
    write(db, "UPDATE tasks SET payload='not json' WHERE id='job'")
    if defect == "released":
        write(db, "UPDATE tasks SET lease_lock=NULL WHERE id='job'")
    candidate = "wrong-token" if defect == "wrong-token" else token
    assert repo.reserve_coding_worker_launch("job", REQ, candidate) is False
    assert repo._get_connection().in_transaction is False
    repo.close()


def test_prearmed_claim_sends_canonical_sql(db):
    repo = SQLiteRepository(db)
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=WorkflowStatus.RUNNING, tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="coding-worker:fix",
        idempotency_key=REQ, mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQ}))
    sent = _traced(repo, lambda: repo.try_claim_execution(
        "job", prearm_external_reconciliation=True))
    assert any(s.startswith("INSERT OR REPLACE INTO coding_worker_claim_holders") for s in sent)
    _assert_canonical(sent)
    repo.close()


def test_claim_ending_writers_send_canonical_sql(db, tmp_path):
    repo, token = claimed(db)
    sent = _traced(repo, lambda: repo.abort_unlaunched_coding_worker_claim(
        "job", REQ, claim_token=token))
    assert any(s.startswith("BEGIN IMMEDIATE") for s in sent)
    _assert_canonical(sent)
    repo.close()
    other = str(tmp_path / "recover.sqlite")
    repo, token = claimed(other)
    sent = _traced(repo, lambda: repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)))
    assert any(s.startswith("BEGIN IMMEDIATE") for s in sent)
    _assert_canonical(sent)
    repo.close()


def test_the_canonical_check_catches_a_respelled_statement():
    assert _noncanonical("select status FROM tasks WHERE id = 'Job'") == ["select"]
    assert _noncanonical("SELECT STATUS FROM tasks") == ["STATUS"]
    assert _noncanonical("SELECT status FROM tasks WHERE id = 'JOB'") == []


# ------------------------------------------ update_task (unclaimed writes)
def ordinary(db, *, workflow_status=WorkflowStatus.RUNNING):
    repo = SQLiteRepository(db)
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=workflow_status, tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="run",
        idempotency_key="job", status=TaskStatus.PENDING, payload={"n": 1}))
    return repo


def audit_event(task, event_type, *, status_before=TaskStatus.PENDING.value, **over):
    fields = dict(
        timestamp=utc_storage_string(utc_now()), event_type=event_type, task_id=task.id,
        workflow_id=task.workflow_id, status_before=status_before,
        status_after=task.status.value, details={"why": event_type})
    fields.update(over)
    return AuditEvent(**fields)


def test_update_task_persists_every_written_field_and_returns_true(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    lease = utc_now().replace(microsecond=0)
    retry_at = lease + timedelta(minutes=5)
    task.status = TaskStatus.RETRY_SCHEDULED
    task.payload = {"n": 2, "note": "kept"}
    task.lease_lock = lease
    task.next_retry_at = retry_at
    task.retry_count = 1
    assert repo.update_task(task) is True
    row = task_row(db)
    assert row["status"] == TaskStatus.RETRY_SCHEDULED.value
    assert row["payload"] == {"n": 2, "note": "kept"}
    assert row["lease_lock"] == utc_storage_string(lease)
    assert row["next_retry_at"] == utc_storage_string(retry_at)
    assert row["retry_count"] == 1
    assert task.updated_at == parse_utc_storage(row["updated_at"])
    assert task._repository_snapshot == (TaskStatus.RETRY_SCHEDULED.value, row["updated_at"])
    repo.close()


def test_update_task_accepts_a_fresh_object_and_clears_optional_times(db):
    repo = ordinary(db)
    fresh = Task(id="job", workflow_id="wf", type="test", owner="owner", action="run",
                 idempotency_key="job", status=TaskStatus.QUEUED, payload={"n": 3})
    assert not hasattr(fresh, "_repository_snapshot")
    assert repo.update_task(fresh) is True
    row = task_row(db)
    assert (row["status"], row["payload"], row["lease_lock"], row["next_retry_at"]) == (
        TaskStatus.QUEUED.value, {"n": 3}, None, None)
    repo.close()


def test_update_task_refuses_a_stale_object_and_its_own_snapshot_stays_usable(db):
    repo = ordinary(db)
    first = repo.get_task("job")
    first.status = TaskStatus.QUEUED
    assert repo.update_task(first) is True
    first.status = TaskStatus.APPROVED
    assert repo.update_task(first) is True  # its own remembered snapshot still matches
    other = repo.get_task("job")
    other.payload = {"n": 9}
    assert repo.update_task(other) is True
    first.payload = {"n": 1}
    assert repo.update_task(first) is False  # stale after another writer
    assert task_row(db)["payload"] == {"n": 9}
    repo.close()


def test_update_task_moves_the_stamp_forward_past_the_stored_one(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    stored = task_row(db)["updated_at"]
    task.updated_at = parse_utc_storage(stored) - timedelta(days=1)
    task.status = TaskStatus.QUEUED
    assert repo.update_task(task) is True
    assert parse_utc_storage(task_row(db)["updated_at"]) > parse_utc_storage(stored)
    repo.close()


def test_update_task_refuses_a_claimed_task(db):
    repo = ordinary(db)
    assert repo.try_claim_execution("job")
    task = repo.get_task("job")
    task.payload = {"n": 5}
    assert repo.update_task(task) is False
    assert task_row(db)["payload"] == {"n": 1}
    repo.close()


def test_update_task_requiring_a_running_workflow(db):
    repo = ordinary(db, workflow_status=WorkflowStatus.PAUSED)
    task = repo.get_task("job")
    task.status = TaskStatus.QUEUED
    task._require_running_workflow = True
    assert repo.update_task(task) is False
    assert task_row(db)["status"] == TaskStatus.PENDING.value
    write(db, "UPDATE workflows SET status='running' WHERE workflow_id='wf'")
    task = repo.get_task("job")
    task.status = TaskStatus.QUEUED
    task._require_running_workflow = True  # not approval pending: no provenance write
    assert repo.update_task(task) is True
    assert task_row(db)["status"] == TaskStatus.QUEUED.value
    repo.close()


def test_update_task_rejects_an_approval_for_another_task_by_exact_message(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.status = TaskStatus.APPROVAL_PENDING
    with pytest.raises(ValueError, match=r"^Approval request belongs to a different task$"):
        repo.update_task(task, approval_request=ApprovalRequest(
            id="ap", task_id="other", requested_by="owner"))
    assert raw(db, "SELECT * FROM approval_requests") == []
    repo.close()


def test_update_task_publishes_its_approval_with_workflow_provenance(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.status = TaskStatus.APPROVAL_PENDING
    task._require_running_workflow = True
    assert repo.update_task(task, approval_request=ApprovalRequest(
        id="ap", task_id="job", requested_by="owner")) is True
    assert raw(db, "SELECT id, task_id, decision, workflow_wait FROM approval_requests") == [
        {"id": "ap", "task_id": "job", "decision": "pending", "workflow_wait": 1}]
    repo.close()


def test_update_task_approval_without_workflow_requirement_sets_no_provenance(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.status = TaskStatus.APPROVAL_PENDING
    assert not hasattr(task, "_require_running_workflow")
    assert repo.update_task(task, approval_request=ApprovalRequest(
        id="ap", task_id="job", requested_by="owner")) is True
    assert raw(db, "SELECT id, workflow_wait FROM approval_requests") == [
        {"id": "ap", "workflow_wait": 0}]
    repo.close()


def test_update_task_refuses_provenance_without_a_pending_request(db):
    repo = ordinary(db)
    repo.create_approval_request(ApprovalRequest(
        id="old", task_id="job", requested_by="owner", decision=ApprovalDecision.REJECTED))
    task = repo.get_task("job")
    task.status = TaskStatus.APPROVAL_PENDING
    task._require_running_workflow = True
    assert repo.update_task(task) is False
    assert task_row(db)["status"] == TaskStatus.PENDING.value
    assert raw(db, "SELECT workflow_wait FROM approval_requests") == [{"workflow_wait": 0}]
    repo.close()


def test_update_task_writes_its_exact_transition_audit(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.status = TaskStatus.GOVERNANCE_BLOCKED
    event = audit_event(task, "governance_blocked")
    assert repo.update_task(task, audit_events=(event,)) is True
    assert audits(db) == [{
        "event_type": "governance_blocked", "task_id": "job", "workflow_id": "wf",
        "details": event.to_record_details(),
    }]
    repo.close()


def test_update_task_audit_keeps_its_explicit_workflow_identity(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.workflow_id = "other-wf"  # disagrees with the persisted row
    task.status = TaskStatus.GOVERNANCE_BLOCKED
    with pytest.raises(ValueError, match="identities disagree"):
        repo.update_task(task, audit_events=(audit_event(task, "governance_blocked"),))
    assert task_row(db)["status"] == TaskStatus.PENDING.value
    assert audits(db) == []
    repo.close()


def test_transition_audit_type_check_runs_before_membership(db):
    repo = ordinary(db)
    task = repo.get_task("job")
    task.status = TaskStatus.GOVERNANCE_BLOCKED
    for bad in (["governance_blocked"], ""):
        with pytest.raises(ValueError, match="^Task and transition audit mismatch$"):
            repo.update_task(task, audit_events=(audit_event(task, bad),))
    assert task_row(db)["status"] == TaskStatus.PENDING.value
    repo.close()


# ------------------------------------------ update_claimed_task
def test_claimed_completion_audit_keeps_its_explicit_workflow_identity(db):
    repo = ordinary(db)
    token = repo.try_claim_execution("job")
    task = repo.get_task("job")
    task.workflow_id = "other-wf"
    task.status = TaskStatus.COMPLETED
    task.payload = {"n": 1, "result": {"ok": True}}
    completion = audit_event(task, "task_completed", status_before=TaskStatus.RUNNING.value,
                             details={"result": {"ok": True}})
    with pytest.raises(ValueError, match="identities disagree"):
        repo.update_claimed_task(task, token, completion_audit=completion)
    assert task_row(db)["execution_claim_token"] == token
    repo.close()


def test_claimed_transition_audit_keeps_its_explicit_workflow_identity(db):
    repo = ordinary(db)
    token = repo.try_claim_execution("job")
    task = repo.get_task("job")
    task.workflow_id = "other-wf"
    task.status = TaskStatus.FAILED
    with pytest.raises(ValueError, match="identities disagree"):
        repo.update_claimed_task(task, token, audit_events=(audit_event(
            task, "task_failed", status_before=TaskStatus.RUNNING.value),))
    assert task_row(db)["execution_claim_token"] == token
    repo.close()


def test_settlement_and_release_writers_send_canonical_sql(db, tmp_path):
    repo = ordinary(db)
    token = repo.try_claim_execution("job")
    task = repo.get_task("job")
    task.status = TaskStatus.APPROVAL_PENDING
    task.approval_required = True
    sent = _traced(repo, lambda: repo.update_claimed_task(
        task, token, approval_request=ApprovalRequest(
            id="ap", task_id="job", requested_by="owner")))
    assert any("LIMIT 1" in s for s in sent)
    _assert_canonical(sent)
    task = repo.get_task("job")
    task.status = TaskStatus.GOVERNANCE_BLOCKED
    task._require_running_workflow = True
    _assert_canonical(_traced(repo, lambda: repo.update_task(
        task, audit_events=(audit_event(task, "governance_blocked",
                                        status_before=TaskStatus.APPROVAL_PENDING.value),))))
    repo.close()
    other = str(tmp_path / "release.sqlite")
    repo = ordinary(other)
    token = repo.try_claim_execution("job")
    sent = _traced(repo, lambda: repo.release_execution_claim("job", token))
    assert any(s.startswith("UPDATE tasks SET lease_lock = NULL") for s in sent)
    _assert_canonical(sent)
    repo.close()
