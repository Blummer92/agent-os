"""PR #4435 independent QA residuals F03, F04 and F07 (same-host SQLite only).

Each test reproduces a residual the independent QA probe reported at
17cc5ae5 and pins the repaired boundary. Nothing here establishes
multi-host claims, provider receipt or production authorization.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import sqlite3

import pytest
from workflow_scheduler.adapters import TaskAdapter
from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.audit.audit_logger import AuditEvent
from workflow_scheduler.execution import Executor
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus,
    WorkflowMode, WorkflowPlan, WorkflowStatus,
)
from workflow_scheduler.repository import (
    HolderTerminationAttestation, SQLiteRepository,
)

from _holder_cgroup import FakeHolderCgroup

REQ = "req-job"
BIND = {
    "classification": "launch-bound-provider-receipt-unverified",
    "guidance_identity_sha256": "a" * 64,
    "launch_context_sha256": "b" * 64,
}


# ----------------------------------------------------------------- fixtures
@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "qa4435.sqlite")


HOLDER: FakeHolderCgroup | None = None


@pytest.fixture(autouse=True)
def holder(monkeypatch, tmp_path):
    """Every claim here is bound to a holder in a disposable cgroup (Q-02)."""
    global HOLDER
    HOLDER = FakeHolderCgroup(monkeypatch, tmp_path, SQLiteRepository)
    # Terminated by default, so a recovery refusal test isolates the one
    # condition it names instead of refusing at the holder check (PR #4437
    # writer mutation lane). Tests about a live holder call HOLDER.revive().
    HOLDER.terminate()
    yield HOLDER
    HOLDER = None


def protected(db, *, status=WorkflowStatus.RUNNING, approval=ApprovalDecision.APPROVED,
              repo_cls=SQLiteRepository):
    repo = repo_cls(db)
    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=status, tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="coding-worker:fix",
        idempotency_key=REQ, mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQ}))
    if approval is not None:
        repo.create_approval_request(ApprovalRequest(
            id="ap1", task_id="job", requested_by="owner", decision=approval))
    token = repo.try_claim_execution("job", prearm_external_reconciliation=True)
    assert token
    return repo, token


def raw(db, sql, args=()):
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(sql, args)]
    return rows


def row(db, task_id="job"):
    found = raw(db, "SELECT status, payload, lease_lock, execution_claim_token "
                    "FROM tasks WHERE id=?", (task_id,))[0]
    found["payload"] = json.loads(found["payload"])
    return found


def stop_workflow(db, state):
    assert raw(db, "SELECT 1 FROM workflows WHERE workflow_id='wf'")
    with sqlite3.connect(db) as conn:
        assert conn.execute("UPDATE workflows SET status=? WHERE workflow_id='wf'",
                            (state,)).rowcount == 1


def _evidence_type():
    # Resolve at call time, exactly as the repository does: the mutation
    # harness may re-import the package after this test module loaded.
    return importlib.import_module(
        "workflow_scheduler.execution.posix_process_adapter").ContainedTerminationEvidence


def proven_termination(path=None):
    path = HOLDER.path if path is None else path
    return _evidence_type()(
        invocation_cgroup_path=path, contained=True, child_exit_observed=True,
        communication_completed=True, return_code=-9,
        populated_confirmed_clear=True, cleanup_confirmed=True)


def attestation(token, *, task_id="job", request_id=REQ, evidence=None, review="review-1"):
    return HolderTerminationAttestation(
        task_id=task_id, request_id=request_id,
        claim_token_sha256=hashlib.sha256(token.encode()).hexdigest(),
        termination_evidence=evidence or proven_termination(),
        review_evidence_identity=review)


# ---------------------------------------------- F04 guidance needs a parent
def test_guidance_record_refused_when_workflow_row_is_missing(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM workflows WHERE workflow_id='wf'")
    before = row(db)
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    assert row(db) == before
    repo.close()


# --------------------------------------- F04 atomic dispatch authorization
def test_dispatch_authorization_is_one_shot_and_keeps_the_claim(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    before = row(db)
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    # The task row is unchanged: still the reserved, held original claim.
    assert row(db) == {**before}
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is True
    # A post-authorization guidance write cannot sneak in afterwards.
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    repo.close()


def test_dispatch_authorization_without_guidance_for_not_needed_launch(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    repo.close()


@pytest.mark.parametrize("state", [
    "cancelled", "paused", "failed", "governance_blocked", "completed", "draft", "pending",
])
def test_dispatch_authorization_requires_a_running_parent(db, state):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    stop_workflow(db, state)
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is False
    assert row(db)["payload"]["external_execution_state"] == "dispatch_reserved"
    repo.close()


def test_dispatch_authorization_refused_when_workflow_row_is_missing(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM workflows WHERE workflow_id='wf'")
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    repo.close()


@pytest.mark.parametrize("decision", [
    None, ApprovalDecision.PENDING, ApprovalDecision.REJECTED,
])
def test_dispatch_authorization_requires_current_approval(db, decision):
    repo, token = protected(db, approval=decision)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    repo.close()


def test_dispatch_authorization_follows_a_newer_revoking_approval(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO approval_requests (id, task_id, requested_by, decision, created_at) "
            "VALUES ('ap2', 'job', 'owner', 'rejected', '2999-01-01T00:00:00Z')")
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    repo.close()


def test_dispatch_authorization_refuses_wrong_token_request_or_state(db):
    repo, token = protected(db)
    # Unreserved claim: no launch permit was consumed yet.
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, "other") is False
    assert repo.authorize_coding_worker_provider_dispatch("job", "req-other", token) is False
    for bad in ("", None, 7):
        assert repo.authorize_coding_worker_provider_dispatch("job", REQ, bad) is False
    payload = row(db)["payload"]
    payload["surprise"] = 1
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is False
    repo.close()


def test_cancel_committed_before_authorization_wins(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    workflow = repo.get_workflow("wf")
    workflow.mark_cancelled()
    assert repo.update_workflow(workflow) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False


def test_cancel_committed_after_authorization_is_ordered_after_launch(db):
    """LL-45: a later cancel never releases the held claim of a launched task."""
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    workflow = repo.get_workflow("wf")
    workflow.mark_cancelled()
    repo.update_workflow(workflow)
    after = row(db)
    assert after["status"] == "running" and after["lease_lock"]
    assert after["execution_claim_token"] == token
    assert repo.coding_worker_provider_dispatch_authorized("job", REQ) is True
    assert repo.has_unconfirmed_execution_claim("job", REQ, token) is True
    repo.close()


# ------------------------------------------ F03 holder-death recovery
def test_stranded_claim_without_termination_proof_is_never_released(db):
    repo, token = protected(db)
    before = row(db)
    unproven = _evidence_type()(
        invocation_cgroup_path=HOLDER.path, contained=True,
        child_exit_observed=True, communication_completed=True, return_code=None,
        populated_confirmed_clear=True, cleanup_confirmed=True)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ,
        attestation=attestation(token, evidence=unproven)) is False
    with pytest.raises(TypeError, match="^an exact HolderTerminationAttestation is required$"):
        repo.recover_stranded_coding_worker_claim(
            "job", REQ, attestation=None)
    assert row(db) == before
    repo.close()


def test_attestation_for_another_claim_cannot_release_a_live_holder(db):
    repo, token = protected(db)
    # Even with the bound holder cgroup removed, an attestation for another
    # claim, task or request never releases this one.
    before = row(db)
    stale = attestation("an-earlier-claim-token")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=stale) is False
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ,
        attestation=attestation(token, task_id="other")) is False
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ,
        attestation=attestation(token, request_id="req-other")) is False
    assert row(db) == before
    # The live holder keeps full authority over its own claim.
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    repo.close()


def test_fabricated_attestation_cannot_release_a_live_holder(db):
    """QA #4437 Q-02 B4b: an all-True attestation for a cgroup that never
    held the claim, and a correct attestation while the holder is still
    alive, both leave the live holder's claim untouched."""
    HOLDER.revive()
    repo, token = protected(db)
    before = row(db)
    forged = attestation(token, evidence=proven_termination(
        HOLDER.root + "/never-existed-12345"))
    assert repo.recover_stranded_coding_worker_claim("job", REQ, attestation=forged) is False
    # The real holder's own path, but the kernel still shows it populated.
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert row(db) == before
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    repo.close()


def test_removed_but_unbound_cgroup_cannot_release_the_claim(db):
    """A removed cgroup proves nothing about a claim it was never bound to."""
    repo, token = protected(db)
    os_path = HOLDER.root + "/other-scope"
    import os
    os.makedirs(os_path)
    os.rmdir(os_path)
    before = row(db)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token, evidence=proven_termination(os_path))) is False
    assert row(db) == before
    repo.close()


def test_claim_taken_in_the_cgroup_root_is_never_recoverable(db):
    """The cgroup v2 root can never be removed, so it never proves termination."""
    HOLDER.become("/")
    repo, token = protected(db)
    bound = raw(db, "SELECT holder_cgroup FROM coding_worker_claim_holders")[0]["holder_cgroup"]
    assert bound == HOLDER.root
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token, evidence=proven_termination(HOLDER.root))) is False
    assert row(db)["status"] == "running"
    repo.close()


def test_claim_records_the_kernel_reported_holder_cgroup(db):
    repo, token = protected(db)
    rows = raw(db, "SELECT task_id, claim_token_sha256, holder_cgroup FROM coding_worker_claim_holders")
    assert rows == [{
        "task_id": "job",
        "claim_token_sha256": hashlib.sha256(token.encode()).hexdigest(),
        "holder_cgroup": HOLDER.path,
    }]
    repo.close()


def test_token_readback_is_only_for_the_holder_or_after_its_termination(db):
    """QA #4437 Q-02: knowing the identifiers is not authority to read the token."""
    HOLDER.revive()
    repo, token = protected(db)
    read = lambda: repo.read_unconfirmed_coding_worker_claim(  # noqa: E731
        "job", REQ, workflow_id="wf", owner="owner", operation="fix")
    assert read() == token
    HOLDER.become("/agent-os/another-process")
    assert read() is None
    HOLDER.terminate()
    assert read() == token
    repo.close()


def test_claim_without_a_holder_binding_is_never_read_back(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM coding_worker_claim_holders")
    assert repo.read_unconfirmed_coding_worker_claim(
        "job", REQ, workflow_id="wf", owner="owner", operation="fix") is None
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    repo.close()


def test_holder_binding_for_another_claim_does_not_authorize(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE coding_worker_claim_holders SET claim_token_sha256=?", ("0" * 64,))
    assert repo.read_unconfirmed_coding_worker_claim(
        "job", REQ, workflow_id="wf", owner="owner", operation="fix") is None
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    repo.close()


def test_unconfirmed_claim_that_recorded_guidance_is_never_recovered(db):
    """A guidance record means a launch was prepared: never a pre-launch recovery."""
    repo, token = protected(db)
    payload = row(db)["payload"]
    payload["guidance_delivery"] = dict(BIND)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    before = row(db)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert row(db) == before
    repo.close()


@pytest.mark.parametrize("action", ["read:job", "coding-workerfix", "Coding-worker:fix"])
def test_non_coding_action_is_never_recovered_even_after_holder_death(db, action):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET action=? WHERE id='job'", (action,))
    before = row(db)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert row(db) == before
    repo.close()


def test_crashed_prelaunch_claim_is_recovered_exactly_once(db):
    repo, token = protected(db)
    proof = attestation(token)
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=proof) is True
    after = row(db)
    assert after["status"] == "governance_blocked"
    assert after["lease_lock"] is None and after["execution_claim_token"] is None
    assert after["payload"] == {
        "coding_worker_request_id": REQ,
        "error": "stranded-original-claim-recovered-after-holder-termination",
    }
    events = [e for e in repo.get_audit_log(task_id="job")
              if e["event_type"] == "task_governance_blocked"]
    assert len(events) == 1
    details = json.loads(events[0]["details"])["details"]
    assert details["reason"] == "stranded-original-claim-recovered-after-holder-termination"
    assert details["review_evidence_identity"] == "review-1"
    assert details["holder_invocation"] == HOLDER.path
    # Exactly once: a replay, the late holder and a new claim all fail.
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=proof) is False
    assert repo.reserve_coding_worker_launch("job", REQ, token) is False
    assert repo.try_claim_execution("job", prearm_external_reconciliation=True) is None
    assert len([e for e in repo.get_audit_log(task_id="job")
                if e["event_type"] == "task_governance_blocked"]) == 1
    repo.close()


def test_extra_key_payload_is_recovered_not_stranded(db):
    repo, token = protected(db)
    payload = row(db)["payload"]
    payload["surprise"] = 1
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is True
    after = row(db)
    assert after["status"] == "governance_blocked" and after["execution_claim_token"] is None
    # Unknown keys are preserved for review, never silently dropped.
    assert after["payload"]["surprise"] == 1
    events = [e for e in repo.get_audit_log(task_id="job")
              if e["event_type"] == "task_governance_blocked"]
    assert json.loads(events[0]["details"])["details"]["unexpected_payload_keys"] == ["surprise"]
    repo.close()


@pytest.mark.parametrize("authorize", [False, True])
def test_reserved_or_authorized_claims_are_never_recovered(db, authorize):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    if authorize:
        assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    before = row(db)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert row(db) == before
    repo.close()


def test_recovery_refused_for_non_production_or_non_coding_tasks(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET action='other:fix' WHERE id='job'")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET action='coding-worker:fix', mode='Draft' WHERE id='job'")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert row(db)["execution_claim_token"] == token
    repo.close()


def test_recovery_rolls_back_when_its_audit_cannot_be_written(db):
    repo, token = protected(db)
    before = row(db)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TRIGGER qa_fail BEFORE INSERT ON audit_log "
                     "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    HOLDER.terminate()
    with pytest.raises(sqlite3.Error):
        repo.recover_stranded_coding_worker_claim(
            "job", REQ, attestation=attestation(token))
    assert row(db) == before
    repo.close()


def test_attestation_rejects_malformed_fields(db):
    good = attestation("tok")
    for field, value in (
        ("task_id", ""), ("request_id", None), ("claim_token_sha256", "x" * 64),
        ("claim_token_sha256", "A" * 64), ("review_evidence_identity", ""),
        ("termination_evidence", object()),
    ):
        kwargs = {
            "task_id": good.task_id, "request_id": good.request_id,
            "claim_token_sha256": good.claim_token_sha256,
            "termination_evidence": good.termination_evidence,
            "review_evidence_identity": good.review_evidence_identity,
        }
        kwargs[field] = value
        with pytest.raises((TypeError, ValueError)):
            HolderTerminationAttestation(**kwargs)


# --------------------------------------- F07 composition and duplicates
class _Adapter(TaskAdapter):
    def __init__(self, arm=None, result=None):
        self.arm, self.result, self.runs = arm, result, 0

    def execute(self, task):
        self.runs += 1
        if self.arm:
            self.arm()
        return self.result or {"success": True, "output": {"ok": 1}}


def plain(db, repo_cls=SQLiteRepository):
    repo = repo_cls(db)
    repo.create_workflow(WorkflowPlan(workflow_id="wf1", title="t", created_by="system",
                                      tasks=["t1"]))
    task = Task(id="t1", workflow_id="wf1", type="test", owner="system",
                action="test_action", idempotency_key="k1")
    repo.create_task(task)
    return repo, task


def audit_types(db):
    return [r["event_type"] for r in raw(
        db, "SELECT event_type FROM audit_log WHERE task_id='t1' ORDER BY id")]


def inject(db, event):
    with sqlite3.connect(db) as conn:
        conn.execute(f"CREATE TRIGGER qa_fail BEFORE INSERT ON audit_log "
                     f"WHEN NEW.event_type='{event}' BEGIN SELECT RAISE(ABORT,'x'); END")


class _InheritingRepository(SQLiteRepository):
    """A subclass that keeps every canonical settlement writer."""


def test_subclass_settlement_with_audit_failure_stays_unsettled(db):
    repo, task = plain(db, _InheritingRepository)
    adapter = _Adapter(arm=lambda: inject(db, "task_failed"),
                       result={"success": False, "error": "boom", "is_transient": False})
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(task)
    assert result.success is False and result.blockers == ["audit_persistence_failed"]
    saved = row(db, "t1")
    assert saved["status"] == "running" and saved["lease_lock"]
    assert "task_failed" not in audit_types(db)
    repo.close()


def test_subclass_success_is_settled_atomically_with_its_audit(db):
    repo, task = plain(db, _InheritingRepository)
    result = Executor(_Adapter(), repo, AuditLogger(repository=repo)).execute(task)
    assert result.success is True
    assert row(db, "t1")["status"] == "completed"
    assert audit_types(db).count("task_completed") == 1
    repo.close()


class _NarrowWriterRepository(SQLiteRepository):
    """A pre-F07 double whose writer cannot carry the transition audit."""

    def update_claimed_task(self, task, token, *, approval_request=None):  # pragma: no cover
        return super().update_claimed_task(task, token, approval_request=approval_request)


class _ReplacedAuditInternalRepository(SQLiteRepository):
    @staticmethod
    def _insert_event(cursor, event_type, task_id, workflow_id, details):  # pragma: no cover
        return None


@pytest.mark.parametrize("repo_cls", [_NarrowWriterRepository, _ReplacedAuditInternalRepository])
def test_repository_breaking_the_atomic_writer_contract_is_refused_before_the_adapter(db, repo_cls):
    repo, task = plain(db, repo_cls)
    adapter = _Adapter()
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(task)
    assert result.blockers == ["audit_configuration_invalid"]
    assert adapter.runs == 0
    assert row(db, "t1")["status"] == "draft" and row(db, "t1")["lease_lock"] is None
    repo.close()


class _AuditDroppingRepository(SQLiteRepository):
    """QA #4437 Q-03 H1: accepts the audit keywords and silently drops them."""

    def update_claimed_task(self, task, token, **options):  # pragma: no cover
        options.pop("audit_events", None)
        options.pop("completion_audit", None)
        return super().update_claimed_task(task, token, **options)

    def update_task(self, task, **options):  # pragma: no cover
        options.pop("audit_events", None)
        return super().update_task(task, **options)


class _FakeTrueRepository(SQLiteRepository):
    """QA #4437 Q-03 H1: reports a settlement it never wrote."""

    def update_claimed_task(self, task, token, **options):  # pragma: no cover
        return True


@pytest.mark.parametrize("repo_cls", [_AuditDroppingRepository, _FakeTrueRepository])
def test_overridden_settlement_writer_is_refused_before_the_adapter(db, repo_cls):
    """Q-03: a writer override is never classified atomic, whatever it accepts."""
    repo, task = plain(db, repo_cls)
    adapter = _Adapter()
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(task)
    assert result.blockers == ["audit_configuration_invalid"] and adapter.runs == 0
    assert row(db, "t1")["status"] == "draft" and row(db, "t1")["lease_lock"] is None
    assert audit_types(db) == []
    repo.close()


@pytest.mark.parametrize("writer", ["update_claimed_task", "update_task"])
def test_instance_shadowed_settlement_writer_is_refused_before_the_adapter(db, writer):
    """Q-03: an instance attribute shadowing a writer is refused like a subclass."""
    repo, task = plain(db)
    canonical = getattr(repo, writer)
    setattr(repo, writer, lambda *a, **k: canonical(*a, **{
        key: value for key, value in k.items()
        if key not in ("audit_events", "completion_audit")}))
    adapter = _Adapter()
    result = Executor(adapter, repo, AuditLogger(repository=repo)).execute(task)
    assert result.blockers == ["audit_configuration_invalid"] and adapter.runs == 0
    assert row(db, "t1")["status"] == "draft"
    repo.close()


@pytest.mark.parametrize("method", ["log_task_completed", "log_task_failed", "_log"])
def test_audit_logger_instance_shadow_is_refused_before_the_adapter(db, method):
    """Q-03 / Q-12 F12: a shadowed logger method cannot strand or forge audit."""
    repo, task = plain(db)
    logger = AuditLogger(repository=repo)
    setattr(logger, method, lambda *a, **k: None)
    adapter = _Adapter()
    result = Executor(adapter, repo, logger).execute(task)
    assert result.blockers == ["audit_configuration_invalid"] and adapter.runs == 0
    assert row(db, "t1")["status"] == "draft" and row(db, "t1")["lease_lock"] is None
    repo.close()


def test_canonical_store_and_logger_stay_atomic(db):
    """Q-03 oracle: the exact canonical composition still settles atomically."""
    repo, task = plain(db)
    result = Executor(_Adapter(), repo, AuditLogger(repository=repo)).execute(task)
    assert result.success is True
    assert row(db, "t1")["status"] == "completed"
    assert audit_types(db).count("task_completed") == 1
    repo.close()


class _LoggerSubclass(AuditLogger):
    pass


@pytest.mark.parametrize("make_logger", [
    lambda repo: _LoggerSubclass(repository=repo),
    lambda repo: AuditLogger(repository=None),
    lambda repo: AuditLogger(repository=SQLiteRepository(":memory:")),
])
def test_subclass_repository_with_mismatched_logger_is_refused(db, make_logger):
    repo, task = plain(db, _InheritingRepository)
    adapter = _Adapter()
    result = Executor(adapter, repo, make_logger(repo)).execute(task)
    assert result.blockers == ["audit_configuration_invalid"] and adapter.runs == 0
    repo.close()


def _event(event_type, status_after="failed"):
    return AuditEvent(timestamp="2026-01-01T00:00:00Z", event_type=event_type,
                      task_id="t1", workflow_id="wf1", status_before="running",
                      status_after=status_after, details={})


@pytest.mark.parametrize("events", [
    ("task_failed", "task_failed"),
    ("retry_exhausted", "retry_exhausted", "task_failed"),
    ("task_failed", "retry_exhausted"),
    ("adapter_result_invalid", "task_failed"),
    ("retry_exhausted",),
])
def test_duplicate_or_unsupported_audit_sequences_are_refused_unsettled(db, events):
    repo, _ = plain(db)
    token = repo.try_claim_execution("t1")
    task = repo.get_task("t1")
    task.mark_failed(error="x")
    with pytest.raises(ValueError):
        repo.update_claimed_task(task, token, audit_events=tuple(_event(e) for e in events))
    assert row(db, "t1")["status"] == "running"
    assert audit_types(db) == []
    repo.close()


@pytest.mark.parametrize("events", [
    ("task_failed",), ("retry_exhausted", "task_failed"), ("adapter_result_invalid",),
])
def test_supported_failure_audit_sequences_still_settle(db, events):
    repo, _ = plain(db)
    token = repo.try_claim_execution("t1")
    task = repo.get_task("t1")
    task.mark_failed(error="x")
    assert repo.update_claimed_task(
        task, token, audit_events=tuple(_event(e) for e in events)) is True
    assert audit_types(db) == list(events)
    repo.close()


# ------------------------------- F06 strengthening for the changed writers
def idle(repo):
    """A refused writer must not leave its IMMEDIATE transaction open."""
    return repo._get_connection().in_transaction is False


def test_authorization_records_exact_identity_and_closes_every_refusal(db):
    repo, token = protected(db)
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert idle(repo)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    for args in (("job", REQ, "other"), ("job", "req-other", token), ("", REQ, token),
                 ("job", "", token), ("missing", REQ, token)):
        assert repo.authorize_coding_worker_provider_dispatch(*args) is False
        assert idle(repo)
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    assert idle(repo)
    rows = raw(db, "SELECT * FROM coding_worker_dispatch_authorizations")
    assert len(rows) == 1
    assert rows[0]["task_id"] == "job" and rows[0]["request_id"] == REQ
    assert rows[0]["claim_token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert rows[0]["authorized_at"]
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert idle(repo)
    assert repo.coding_worker_provider_dispatch_authorized("job", "req-other") is False
    assert repo.coding_worker_provider_dispatch_authorized("job", "") is False
    assert repo.coding_worker_provider_dispatch_authorized("", REQ) is False
    repo.close()


@pytest.mark.parametrize("payload", [
    {"coding_worker_request_id": REQ, "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": REQ, "external_execution_state": "dispatch_reserved",
     "guidance_delivery": BIND, "extra": 1},
    {"coding_worker_request_id": REQ, "external_execution_state": "DISPATCH_RESERVED"},
    {"external_execution_state": "dispatch_reserved"},
    {"coding_worker_request_id": REQ},
    [], "text", None,
])
def test_authorization_refuses_every_noncanonical_payload(db, payload):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is False
    assert idle(repo)
    assert raw(db, "SELECT * FROM coding_worker_dispatch_authorizations") == []
    repo.close()


def test_authorization_with_recorded_guidance_is_accepted(db):
    repo, token = protected(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    repo.close()


def test_guidance_refusals_close_their_transaction(db):
    repo, token = protected(db)
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    assert idle(repo)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    stop_workflow(db, "cancelled")
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    assert idle(repo)
    repo.close()


def test_recovery_audit_carries_the_exact_envelope(db):
    repo, token = protected(db)
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is True
    assert idle(repo)
    [event] = [e for e in repo.get_audit_log(task_id="job")
               if e["event_type"] == "task_governance_blocked"]
    assert event["workflow_id"] == "wf"
    envelope = json.loads(event["details"])
    assert envelope == {
        "__workflow_scheduler_audit_envelope_version__": 1,
        "timestamp": envelope["timestamp"],
        "event_type": "task_governance_blocked",
        "task_id": "job",
        "workflow_id": "wf",
        "status_before": "running",
        "status_after": "governance_blocked",
        "details": {
            "reason": "stranded-original-claim-recovered-after-holder-termination",
            "review_evidence_identity": "review-1",
            "holder_invocation": HOLDER.path,
            "unexpected_payload_keys": [],
        },
    }
    assert envelope["timestamp"]
    repo.close()


def test_recovery_lists_several_unexpected_keys_in_order(db):
    repo, token = protected(db)
    payload = dict(row(db)["payload"], zeta=1, alpha=2)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    HOLDER.terminate()
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is True
    [event] = [e for e in repo.get_audit_log(task_id="job")
               if e["event_type"] == "task_governance_blocked"]
    assert json.loads(event["details"])["details"]["unexpected_payload_keys"] == ["alpha", "zeta"]
    assert row(db)["payload"]["zeta"] == 1 and row(db)["payload"]["alpha"] == 2
    repo.close()


@pytest.mark.parametrize("payload", [
    {"coding_worker_request_id": REQ, "external_execution_state": "unconfirmed",
     "guidance_delivery": BIND},
    {"coding_worker_request_id": "req-other", "external_execution_state": "unconfirmed"},
    {"external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": REQ},
    [], "text",
])
def test_recovery_refuses_noncanonical_payloads_and_closes(db, payload):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload=? WHERE id='job'", (json.dumps(payload),))
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert idle(repo)
    assert row(db)["execution_claim_token"] == token
    repo.close()


def test_recovery_refuses_unparseable_payload_and_closes(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET payload='{not json' WHERE id='job'")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert idle(repo)
    repo.close()


@pytest.mark.parametrize("task_id,request_id", [("", REQ), ("job", ""), ("missing", REQ)])
def test_recovery_refuses_missing_identity_and_closes(db, task_id, request_id):
    repo, token = protected(db)
    proof = attestation(token, task_id=task_id or "x", request_id=request_id or "y")
    assert repo.recover_stranded_coding_worker_claim(
        task_id, request_id, attestation=proof) is False
    assert idle(repo)
    assert row(db)["execution_claim_token"] == token
    repo.close()


def test_recovery_refusals_for_unproven_or_released_claims_close(db):
    repo, token = protected(db)
    unproven = _evidence_type()(
        invocation_cgroup_path=HOLDER.path, contained=True,
        child_exit_observed=True, communication_completed=True, return_code=0,
        populated_confirmed_clear=False, cleanup_confirmed=True)
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token, evidence=unproven)) is False
    assert idle(repo)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET lease_lock=NULL WHERE id='job'")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert idle(repo)
    repo.close()


def test_recovery_reports_failure_when_its_update_is_silently_ignored(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TRIGGER ignore_recovery BEFORE UPDATE ON tasks "
                     "WHEN NEW.id='job' BEGIN SELECT RAISE(IGNORE); END")
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert idle(repo)
    assert row(db)["execution_claim_token"] == token
    assert not [e for e in repo.get_audit_log(task_id="job")
                if e["event_type"] == "task_governance_blocked"]
    repo.close()


def test_recovery_refuses_a_claim_that_already_holds_a_dispatch_authorization(db):
    """Defense in depth: a recorded authorization means the provider may run."""
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO coding_worker_dispatch_authorizations "
            "(task_id, request_id, claim_token_sha256, authorized_at) VALUES (?, ?, ?, ?)",
            ("job", REQ, hashlib.sha256(token.encode()).hexdigest(), "2026-12-19T00:00:00Z"))
    assert repo.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is False
    assert idle(repo)
    assert row(db)["execution_claim_token"] == token
    repo.close()


# --------------------------- F06 negative lane: claimed settlement writer
def claimed(db):
    repo, _ = plain(db)
    token = repo.try_claim_execution("t1")
    return repo, token, repo.get_task("t1")


def ev(event_type="task_failed", status_after="failed", **changes):
    fields = dict(timestamp="2026-01-01T00:00:00Z", event_type=event_type,
                  task_id="t1", workflow_id="wf1", status_before="running",
                  status_after=status_after, details={})
    fields.update(changes)
    return AuditEvent(**fields)


def test_audit_events_must_be_a_nonempty_tuple(db):
    repo, token, task = claimed(db)
    task.mark_failed(error="x")
    for events in ([ev()], ()):
        with pytest.raises(ValueError, match="^At least one exact audit event required$"):
            repo.update_claimed_task(task, token, audit_events=events)
    assert row(db, "t1")["status"] == "running" and idle(repo)
    repo.close()


def test_running_target_status_has_no_atomic_audit(db):
    repo, token, task = claimed(db)
    with pytest.raises(ValueError, match="^Unsupported atomic audit target status$"):
        repo.update_claimed_task(task, token, audit_events=(ev(status_after="running"),))
    repo.close()


@pytest.mark.parametrize("forged", [
    {"timestamp": ""}, {"timestamp": 5}, {"event_type": ""}, {"event_type": 5},
    {"details": []}, {"task_id": "other"}, {"workflow_id": "other"},
    {"status_after": "completed"}, {"event_type": "task_completed"},
])
def test_each_forged_event_field_is_refused_unsettled(db, forged):
    repo, token, task = claimed(db)
    task.mark_failed(error="x")
    with pytest.raises(ValueError, match="^Task and transition audit mismatch$"):
        repo.update_claimed_task(task, token, audit_events=(ev(**forged),))
    assert row(db, "t1")["status"] == "running" and audit_types(db) == []
    repo.close()


def test_non_event_objects_are_refused(db):
    repo, token, task = claimed(db)
    task.mark_failed(error="x")
    with pytest.raises(ValueError, match="^Task and transition audit mismatch$"):
        repo.update_claimed_task(task, token, audit_events=({"event_type": "task_failed"},))
    repo.close()


def test_duplicate_sequence_message_is_specific(db):
    repo, token, task = claimed(db)
    task.mark_failed(error="x")
    with pytest.raises(ValueError, match="^Duplicate or unsupported transition audit sequence$"):
        repo.update_claimed_task(task, token, audit_events=(ev(), ev()))
    repo.close()


def test_completed_status_accepts_its_single_audit_event(db):
    repo, token, task = claimed(db)
    task.mark_completed(result={"ok": 1})
    assert repo.update_claimed_task(
        task, token, audit_events=(ev("task_completed", "completed"),)) is True
    assert audit_types(db) == ["task_completed"]
    [stored] = [json.loads(e["details"]) for e in repo.get_audit_log(task_id="t1")]
    assert stored["event_type"] == "task_completed" and stored["task_id"] == "t1"
    assert stored["workflow_id"] == "wf1" and stored["status_after"] == "completed"
    repo.close()


def test_choosing_both_audit_modes_is_refused(db):
    repo, token, task = claimed(db)
    task.mark_completed(result={"ok": 1})
    with pytest.raises(ValueError, match="^Choose exactly one audit write mode$"):
        repo.update_claimed_task(
            task, token, audit_events=(ev("task_completed", "completed"),),
            completion_audit=ev("task_completed", "completed", details={"result": {"ok": 1}}))
    repo.close()


def _completion(**changes):
    fields = dict(event_type="task_completed", status_after="completed",
                  details={"result": {"ok": 1}})
    fields.update(changes)
    return ev(**fields)


@pytest.mark.parametrize("forged", [
    {"event_type": "task_failed"}, {"task_id": "other"}, {"workflow_id": "other"},
    {"status_before": "pending"}, {"status_after": "failed"}, {"details": {"result": {}}},
])
def test_each_forged_completion_audit_field_is_refused(db, forged):
    repo, token, task = claimed(db)
    task.mark_completed(result={"ok": 1})
    with pytest.raises(ValueError, match="^completion audit does not match claimed task$"):
        repo.update_claimed_task(task, token, completion_audit=_completion(**forged))
    assert row(db, "t1")["status"] == "running"
    repo.close()


def test_completion_audit_refuses_non_events_and_non_completed_tasks(db):
    repo, token, task = claimed(db)
    task.mark_completed(result={"ok": 1})
    with pytest.raises(ValueError, match="^completion audit does not match claimed task$"):
        repo.update_claimed_task(task, token, completion_audit={"event_type": "task_completed"})
    failed = repo.get_task("t1")
    failed.mark_failed(error="x")
    with pytest.raises(ValueError, match="^completion audit does not match claimed task$"):
        repo.update_claimed_task(failed, token, completion_audit=_completion())
    repo.close()


def _pending(task, **overrides):
    task.approval_required = True
    task.mark_approval_pending()
    fields = dict(id="ap-new", task_id="t1", requested_by="system",
                  decision=ApprovalDecision.PENDING)
    fields.update(overrides)
    return ApprovalRequest(**fields)


@pytest.mark.parametrize("break_one", ["task_id", "decision", "approval_required", "status"])
def test_each_broken_claimed_approval_field_is_refused(db, break_one):
    repo, token, task = claimed(db)
    approval = _pending(task)
    if break_one == "task_id":
        approval = ApprovalRequest(id="ap-new", task_id="other", requested_by="system",
                                   decision=ApprovalDecision.PENDING)
    elif break_one == "decision":
        approval = ApprovalRequest(id="ap-new", task_id="t1", requested_by="system",
                                   decision=ApprovalDecision.APPROVED)
    elif break_one == "approval_required":
        task.approval_required = False
    else:
        task.status = TaskStatus.FAILED
    with pytest.raises(ValueError, match="^Claimed approval does not match the pending task$"):
        repo.update_claimed_task(task, token, approval_request=approval)
    repo.close()


def test_claimed_deferral_refuses_a_second_request_and_writes_workflow_wait(db):
    repo, token, task = claimed(db)
    task._require_running_workflow = True
    approval = _pending(task)
    events = (ev("approval_requested", "approval_pending"),)
    assert repo.update_claimed_task(task, token, approval_request=approval,
                                    audit_events=events) is True
    assert raw(db, "SELECT workflow_wait FROM approval_requests WHERE id='ap-new'") == [
        {"workflow_wait": 1}]
    repo.close()


def test_claimed_deferral_without_workflow_requirement_records_no_wait(db):
    repo, token, task = claimed(db)
    approval = _pending(task)
    assert repo.update_claimed_task(task, token, approval_request=approval,
                                    audit_events=(ev("approval_requested", "approval_pending"),))
    assert raw(db, "SELECT workflow_wait FROM approval_requests WHERE id='ap-new'") == [
        {"workflow_wait": 0}]
    repo.close()


def test_claimed_deferral_with_an_existing_request_is_refused_atomically(db):
    repo, token, task = claimed(db)
    repo.create_approval_request(ApprovalRequest(
        id="ap-old", task_id="t1", requested_by="system", decision=ApprovalDecision.PENDING))
    approval = _pending(task)
    assert repo.update_claimed_task(task, token, approval_request=approval,
                                    audit_events=(ev("approval_requested", "approval_pending"),)
                                    ) is False
    assert idle(repo)
    assert raw(db, "SELECT id FROM approval_requests") == [{"id": "ap-old"}]
    assert row(db, "t1")["status"] == "running" and audit_types(db) == []
    repo.close()


def test_claimed_retry_persists_schedule_and_snapshot(db):
    repo, token, task = claimed(db)
    task.mark_failed(error="x", is_transient=True)
    task.schedule_retry(30)
    assert repo.update_claimed_task(
        task, token, audit_events=(ev("retry_scheduled", "retry_scheduled"),)) is True
    stored = raw(db, "SELECT next_retry_at, updated_at, status FROM tasks WHERE id='t1'")[0]
    assert stored["next_retry_at"] and stored["status"] == "retry_scheduled"
    assert task._repository_snapshot == ("retry_scheduled", stored["updated_at"])
    reloaded = repo.get_task("t1")
    assert reloaded.next_retry_at is not None
    assert abs((reloaded.next_retry_at - task.next_retry_at).total_seconds()) < 1
    repo.close()


# --------------------------------- QA 4424 (Dec 19) findings at the stack tip
def delete_workflow(db):
    with sqlite3.connect(db) as conn:
        assert conn.execute("DELETE FROM workflows WHERE workflow_id='wf'").rowcount == 1


def test_reservation_refused_when_workflow_row_is_deleted_after_claim(db):
    """QA 4424 E4: a missing parent is not an active parent."""
    repo, token = protected(db)
    delete_workflow(db)
    before = row(db)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is False
    assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is False
    assert row(db) == before
    assert before["payload"]["external_execution_state"] == "unconfirmed"
    assert repo._get_connection().in_transaction is False
    repo.close()


@pytest.mark.parametrize("state", ["draft", "pending", "running"])
def test_reservation_still_permitted_under_an_active_parent(db, state):
    repo, token = protected(db)
    stop_workflow(db, state)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    assert row(db)["payload"]["external_execution_state"] == "dispatch_reserved"
    repo.close()


@pytest.mark.parametrize("state", ["paused", "cancelled", "completed", "failed"])
def test_reservation_refused_under_a_stopped_parent(db, state):
    repo, token = protected(db)
    stop_workflow(db, state)
    assert repo.reserve_coding_worker_launch("job", REQ, token) is False
    assert row(db)["payload"]["external_execution_state"] == "unconfirmed"
    repo.close()


def _ordinary(db):
    repo = SQLiteRepository(db)
    repo.create_task(Task(
        id="plain", workflow_id="standalone", type="test", owner="owner",
        action="read:test", idempotency_key="plain"))
    token = repo.try_claim_execution("plain")
    assert token
    return repo, token


def test_released_claim_is_claimable_again_not_stranded_running(db):
    """QA 4424 D3: release must not leave an unclaimable RUNNING task."""
    repo, token = _ordinary(db)
    assert repo.release_execution_claim("plain", "wrong") is False
    assert repo.get_task("plain").status is TaskStatus.RUNNING
    assert repo.release_execution_claim("plain", token) is True
    released = repo.get_task("plain")
    assert released.status is TaskStatus.PENDING
    assert released.lease_lock is None
    assert raw(db, "SELECT execution_claim_token FROM tasks WHERE id='plain'")[0][
        "execution_claim_token"] is None
    assert repo.release_execution_claim("plain", token) is False
    again = repo.try_claim_execution("plain")
    assert again and again != token
    assert repo.get_task("plain").status is TaskStatus.RUNNING
    assert repo.release_execution_claim("plain", token) is False
    assert repo._get_connection().in_transaction is False
    repo.close()


@pytest.mark.parametrize("token", [None, "", 7, b"tok"])
def test_release_refuses_malformed_tokens_without_writing(db, token):
    repo, real = _ordinary(db)
    assert repo.release_execution_claim("plain", token) is False
    assert repo.get_task("plain").status is TaskStatus.RUNNING
    assert repo.release_execution_claim("plain", real) is True
    repo.close()


def test_release_keeps_a_non_running_status_while_clearing_the_claim(db):
    repo, token = _ordinary(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET status='retry_scheduled' WHERE id='plain'")
    assert repo.release_execution_claim("plain", token) is True
    assert repo.get_task("plain").status is TaskStatus.RETRY_SCHEDULED
    assert repo.get_task("plain").lease_lock is None
    repo.close()


def test_external_claim_is_never_released_generically(db):
    repo, token = protected(db)
    assert repo.release_execution_claim("job", token) is False
    after = row(db)
    assert after["status"] == "running" and after["execution_claim_token"] == token
    repo.close()


@pytest.mark.parametrize("token", [None, ""])
def test_claim_helper_refuses_empty_or_missing_tokens(db, token):
    """QA 4424 N-3: the shared helper itself rejects a None/empty token."""
    repo, _ = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET execution_claim_token=NULL WHERE id='job'")
        conn.row_factory = sqlite3.Row
        held = conn.execute(
            "SELECT status, execution_claim_token, lease_lock FROM tasks WHERE id='job'"
        ).fetchone()
    from workflow_scheduler.repository import sqlite_repository
    assert sqlite_repository._holds_original_execution_claim(held, token) is False
    repo.close()


def test_stranded_claim_in_a_cancelled_workflow_is_recovered_behind_attestation(db):
    """QA 4424 X1: claim held, workflow cancelled, holder lost, restart."""
    repo, token = protected(db)
    stop_workflow(db, "cancelled")
    repo.close()
    restarted = SQLiteRepository(db)
    assert restarted.try_claim_execution("job") is None
    HOLDER.terminate()
    assert restarted.recover_stranded_coding_worker_claim(
        "job", REQ, attestation=attestation(token)) is True
    assert row(db)["status"] == "governance_blocked"
    assert row(db)["execution_claim_token"] is None
    restarted.close()


# ----------------------- owner policy: one coding-worker identity (QA 4424 N-1)
def _worker_task(task_id="w", idem="req-w", req="req-w", wf="wf"):
    return Task(id=task_id, workflow_id=wf, type="test", owner="owner",
                action="coding-worker:fix", idempotency_key=idem,
                mode=TaskMode.PRODUCTION, production_ready=True,
                payload={"coding_worker_request_id": req})


@pytest.mark.parametrize("req", ["other-request", None, 7, ""])
def test_coding_worker_task_with_a_different_request_id_is_refused(db, req):
    repo = SQLiteRepository(db)
    with pytest.raises(ValueError, match="request ID must equal the task idempotency key"):
        repo.create_task(_worker_task(req=req))
    assert repo.get_task("w") is None
    assert repo._get_connection().in_transaction is False
    repo.close()


class _StrSubclass(str):
    pass


@pytest.mark.parametrize("identity", [7, True, 7.0, _StrSubclass("req-w")])
def test_non_string_coding_worker_identity_is_refused_at_registration(db, identity):
    """QA #4437 Q-08 (I05-I08): an equal non-string identity used to register,
    claim, and then strand RUNNING because every protected writer refused it."""
    repo = SQLiteRepository(db)
    with pytest.raises(ValueError, match="request ID must be an exact string"):
        repo.create_task(_worker_task(idem=identity, req=identity))
    assert raw(db, "SELECT id FROM tasks") == []
    assert repo._get_connection().in_transaction is False
    repo.close()


class _PayloadSubclass(dict):
    pass


def test_dict_subclass_payload_cannot_bypass_the_identity_rule(db):
    """QA #4437 Q-12 F3: a dict-subclass payload is checked like a dict."""
    repo = SQLiteRepository(db)
    task = _worker_task(req="other-request")
    task.payload = _PayloadSubclass(task.payload)
    with pytest.raises(ValueError, match="request ID must equal"):
        repo.create_task(task)
    assert raw(db, "SELECT id FROM tasks") == []
    repo.close()


def test_mismatched_workflow_registration_commits_nothing(db):
    repo = SQLiteRepository(db)
    plan = WorkflowPlan(workflow_id="wf2", title="t", created_by="owner",
                        mode=WorkflowMode.PRODUCTION, tasks=["ok", "bad"])
    with pytest.raises(ValueError, match="request ID must equal"):
        repo.create_workflow_with_tasks(plan, [
            _worker_task("ok", "r-ok", "r-ok", wf="wf2"),
            _worker_task("bad", "r-bad", "r-other", wf="wf2"),
        ])
    assert repo.get_workflow("wf2") is None
    assert repo.get_task("ok") is None and repo.get_task("bad") is None
    repo.close()


def test_matching_identity_and_ordinary_tasks_are_accepted(db):
    repo = SQLiteRepository(db)
    repo.create_task(_worker_task())
    assert repo.get_task("w").idempotency_key == "req-w"
    repo.create_task(Task(id="plain", workflow_id="wf", type="test", owner="owner",
                          action="read:test", idempotency_key="plain",
                          payload={"note": "no coding-worker request"}))
    assert repo.get_task("plain") is not None
    repo.close()


def test_legacy_mismatched_row_cannot_reserve_but_matching_row_can(db):
    repo, token = protected(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET idempotency_key='legacy' WHERE id='job'")
    assert repo.reserve_coding_worker_launch("job", REQ, token) is False
    assert row(db)["payload"]["external_execution_state"] == "unconfirmed"
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET idempotency_key=? WHERE id='job'", (REQ,))
    assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    repo.close()


# Empty identity (independent Linux QA P2): "" == "" satisfied the one-identity
# rule, claimed, then every protected writer refused the empty request ID,
# stranding the task RUNNING with no exit.
def test_empty_coding_worker_identity_is_refused_at_create_task(db):
    repo = SQLiteRepository(db)
    # 1. Registering the empty identity is refused.
    with pytest.raises(ValueError, match="request ID must be non-empty"):
        repo.create_task(_worker_task(idem="", req=""))
    # 2. Nothing was committed: no task row, no audit row, no open transaction.
    actual_tasks = raw(db, "SELECT id FROM tasks")
    assert actual_tasks == [], f"expected no task rows, got {actual_tasks}"
    actual_audit = raw(db, "SELECT id FROM audit_log")
    assert actual_audit == [], f"expected no audit rows, got {actual_audit}"
    assert repo._get_connection().in_transaction is False
    repo.close()


def test_empty_identity_workflow_registration_commits_nothing(db):
    repo = SQLiteRepository(db)
    plan = WorkflowPlan(workflow_id="wf2", title="t", created_by="owner",
                        mode=WorkflowMode.PRODUCTION, tasks=["ok", "bad"])
    # 1. One empty-identity task refuses the whole registration.
    with pytest.raises(ValueError, match="request ID must be non-empty"):
        repo.create_workflow_with_tasks(plan, [
            _worker_task("ok", "r-ok", "r-ok", wf="wf2"),
            _worker_task("bad", "", "", wf="wf2"),
        ])
    # 2. Workflow, both tasks and the creation audit are all absent.
    assert repo.get_workflow("wf2") is None, "workflow must not be committed"
    assert repo.get_task("ok") is None, "valid sibling task must not be committed"
    assert repo.get_task("bad") is None, "empty-identity task must not be committed"
    actual_audit = raw(db, "SELECT id FROM audit_log")
    assert actual_audit == [], f"expected no audit rows, got {actual_audit}"
    repo.close()


def test_nonempty_identity_still_registers_claims_and_reserves(db):
    repo, token = protected(db)
    # The ordinary protected path is unchanged by the empty-identity refusal.
    actual_reserved = repo.reserve_coding_worker_launch("job", REQ, token)
    assert actual_reserved is True, "non-empty identity must still reserve"
    repo.close()


def test_whitespace_identity_behaviour_is_unchanged(db):
    # Characterization only: whitespace-only identity was a separate P3
    # owner call in the QA. This pins current behaviour (accepted, exactly
    # like any other non-empty ID) so a future decision changes it on
    # purpose, not as a side effect of the empty-identity fix.
    repo = SQLiteRepository(db)
    repo.create_task(_worker_task(idem=" ", req=" "))
    actual = repo.get_task("w")
    assert actual is not None and actual.idempotency_key == " ", \
        "whitespace identity is currently accepted unchanged"
    repo.close()


def test_legacy_empty_identity_row_has_one_audited_abort_exit(db):
    repo, token = protected(db)
    # 1. Simulate a row registered before the empty identity was refused:
    #    claimed and pre-armed, but naming the empty request.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE tasks SET idempotency_key='', payload=? WHERE id='job'",
            (json.dumps({"coding_worker_request_id": "",
                         "external_execution_state": "unconfirmed"}),))
    # 2. It can never have authorized a launch: reservation refuses "".
    assert repo.reserve_coding_worker_launch("job", "", token) is False, \
        "empty identity must never reserve a launch"
    # 3. The abort exit still requires the exact original claim token.
    assert repo.abort_unlaunched_coding_worker_claim(
        "job", "", claim_token="wrong-token") is False, \
        "abort with a wrong token must be refused"
    assert row(db)["status"] == "running", "refused abort must change nothing"
    # 4. With the token, abort is the one audited exit from the trap.
    actual_aborted = repo.abort_unlaunched_coding_worker_claim(
        "job", "", claim_token=token)
    assert actual_aborted is True, "legacy empty-identity row must be abortable"
    after = row(db)
    assert after["status"] == "governance_blocked", \
        f"expected governance_blocked, got {after['status']}"
    assert after["lease_lock"] is None and after["execution_claim_token"] is None
    events = [e for e in repo.get_audit_log(task_id="job")
              if e["event_type"] == "task_governance_blocked"]
    assert len(events) == 1, f"expected one abort audit event, got {len(events)}"
    # 5. Exactly once: a replay refuses.
    assert repo.abort_unlaunched_coding_worker_claim(
        "job", "", claim_token=token) is False
    repo.close()


def test_empty_request_id_abort_never_matches_a_normal_row(db):
    repo, token = protected(db)
    # "" matches only an empty-payload row; a normal claim is untouched.
    for bad_request_id in ("", None, 7):
        actual = repo.abort_unlaunched_coding_worker_claim(
            "job", bad_request_id, claim_token=token)
        assert actual is False, \
            f"abort with request_id={bad_request_id!r} must be refused"
    assert row(db)["status"] == "running"
    assert row(db)["execution_claim_token"] == token
    repo.close()


# Abort guard survivors (positive mutmut lane at c66a01ae: 828/831, the 3
# survivors all or->and in this guard). The claim-token type/non-empty
# checks were removed from the outer guard because
# _holds_original_execution_claim enforces the identical predicate in the
# same transaction; the tests below pin that the refusal still happens,
# and that the remaining task/request checks are load-bearing against
# crafted legacy rows the conditional UPDATE would otherwise match.
def test_abort_refuses_empty_task_id_even_for_a_crafted_empty_id_row(db):
    repo, token = protected(db)
    # 1. Craft a claimed row whose id is the empty string.
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET id='' WHERE id='job'")
    # 2. An empty task ID is refused even though the UPDATE would match it.
    actual = repo.abort_unlaunched_coding_worker_claim(
        "", REQ, claim_token=token)
    assert actual is False, "abort with empty task_id must be refused"
    # 3. The crafted row is untouched and unaudited.
    crafted = raw(db, "SELECT status, execution_claim_token FROM tasks WHERE id=''")
    assert crafted[0]["status"] == "running", \
        f"expected crafted row still running, got {crafted[0]['status']}"
    assert crafted[0]["execution_claim_token"] == token
    assert raw(db, "SELECT id FROM audit_log WHERE task_id=''") == [], \
        "refused abort must write no audit row"
    repo.close()


def test_abort_refuses_empty_token_even_for_a_crafted_empty_token_row(db):
    repo, token = protected(db)
    # 1. Craft a claimed row whose stored claim token is empty: the token
    #    is holder proof, so an empty presented token must never match it.
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET execution_claim_token='' WHERE id='job'")
    # 2. Empty and non-string presented tokens are refused, without raising.
    for bad_token in ("", None, 7, ["job"]):
        actual = repo.abort_unlaunched_coding_worker_claim(
            "job", REQ, claim_token=bad_token)
        assert actual is False, \
            f"abort with claim_token={bad_token!r} must be refused"
    # 3. The crafted row is untouched.
    assert row(db)["status"] == "running"
    assert row(db)["execution_claim_token"] == ""
    repo.close()


def test_abort_refuses_nonstring_request_id_for_a_json_number_payload(db):
    repo, token = protected(db)
    # 1. Craft a payload whose request ID is a JSON number: json_extract
    #    returns the integer 7, which SQL equality would match against a
    #    presented integer request_id if the type check were absent.
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE tasks SET payload=? WHERE id='job'",
            (json.dumps({"coding_worker_request_id": 7,
                         "external_execution_state": "unconfirmed"}),))
    # 2. Non-string request IDs are refused, without raising.
    for bad_request_id in (7, True, b"req-job", ["req-job"]):
        actual = repo.abort_unlaunched_coding_worker_claim(
            "job", bad_request_id, claim_token=token)
        assert actual is False, \
            f"abort with request_id={bad_request_id!r} must be refused"
    # 3. The crafted row is untouched.
    assert row(db)["status"] == "running"
    assert row(db)["execution_claim_token"] == token
    repo.close()
