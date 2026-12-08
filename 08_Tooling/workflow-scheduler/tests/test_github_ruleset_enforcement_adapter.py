"""Fail-closed enforcement-only operation over a mocked GitHub gateway."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import copy

import pytest

from workflow_scheduler.adapters.github_ruleset_admin_adapter import (
    REPOSITORY,
    RULESET_ID,
    mutation_prestate_sha256,
)
from workflow_scheduler.adapters.github_ruleset_enforcement_adapter import (
    GitHubRulesetEnforcementAdapter,
    VerifiedEnforcementAuthorization,
)
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.models import Task, TaskMode, TaskStatus


def prestate():
    return {
        "id": RULESET_ID, "name": "Protect main",
        "source": REPOSITORY, "source_type": "Repository",
        "target": "branch", "enforcement": "disabled",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "do_not_enforce_on_create": False,
                "required_status_checks": [{
                    "context": "agent-os/authoritative-aggregate",
                    "integration_id": 15368,
                }],
            }},
        ],
    }


def task(current):
    return Task(
        id="ruleset-enforcement",
        workflow_id="protected-admin-19123362",
        type="github-ruleset-enforcement",
        owner="GitHub Service Agent",
        action="activate_protect_main_enforcement",
        idempotency_key="ruleset-enforcement-19123362",
        mode=TaskMode.PRODUCTION,
        production_ready=True,
        status=TaskStatus.RUNNING,
        lease_lock=datetime.now(timezone.utc),
        payload={
            "action": "activate_protect_main_enforcement",
            "repository": REPOSITORY,
            "ruleset_id": RULESET_ID,
            "expected_prestate_sha256": mutation_prestate_sha256(current),
            "authorization_id": "authorized:19123362",
            "external_execution_state": "unconfirmed",
        },
    )


def unresolved_task(current):
    current_task = task(current)
    current_task.payload["external_execution_state"] = "unconfirmed"
    return current_task


def grant(current):
    return VerifiedEnforcementAuthorization(
        authorization_id="authorized:19123362",
        repository=REPOSITORY,
        ruleset_id=RULESET_ID,
        prestate_sha256=mutation_prestate_sha256(current),
        operation="activate_protect_main_enforcement",
    )


class Transport:
    def __init__(self, state):
        self.current = copy.deepcopy(state)
        self.puts = []
        self.gets = 0
        self.raise_after_put = False

    def get(self, *_):
        self.gets += 1
        return copy.deepcopy(self.current)

    def put(self, _url, _headers, body, _timeout):
        self.puts.append(copy.deepcopy(body))
        self.current.update(copy.deepcopy(body))
        if self.raise_after_put:
            raise OSError("lost mutation reply")
        return copy.deepcopy(self.current)


def adapter(state, transport, *, authorization=None, effective=True):
    bound = grant(state) if authorization is None else authorization
    return GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: bound,
        verify_effective_protection=lambda *_: effective,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=transport.get, http_put=transport.put,
    )


def _claimed(a, current):
    """Exercise the real repository claim and one-use adapter dispatch."""
    from workflow_scheduler.repository import SQLiteRepository

    repo = SQLiteRepository()
    original = replace(current, status=TaskStatus.DRAFT, lease_lock=None)
    payload = dict(original.payload)
    payload.pop("external_execution_state", None)
    original = replace(original, payload=payload)
    repo.create_task(original)
    token = repo.try_claim_execution(original.id, prearm_external_reconciliation=True)
    assert token
    claimed = repo.get_task(original.id)
    # Preserve deliberately invalid caller fields for refusal tests.
    claimed = replace(
        claimed, mode=current.mode, production_ready=current.production_ready,
        owner=current.owner, status=current.status,
        lease_lock=None if current.lease_lock is None else claimed.lease_lock,
    )
    try:
        return a.execute_claimed(claimed, repository=repo, claim_token=token)
    finally:
        repo.close()


def test_authorized_exact_transition_preserves_all_rules_and_verifies_effective_protection():
    state = prestate()
    transport = Transport(state)
    outcome = _claimed(adapter(state, transport), task(state))
    assert outcome["status"] == "success"
    assert outcome["output"]["effective_protection_verified"] is True
    assert outcome["output"]["ruleset_readback_verified"] is True
    assert transport.gets == 2 and len(transport.puts) == 1
    assert transport.puts[0] == {"enforcement": "active"}


def test_missing_authorization_is_zero_mutation():
    state = prestate()
    transport = Transport(state)
    outcome = _claimed(adapter(state, transport, authorization=False), task(state))
    assert outcome["status"] == "failure"
    assert transport.gets == 0 and transport.puts == []


def test_moved_prestate_is_zero_mutation():
    state = prestate()
    transport = Transport(state)
    transport.current["rules"].append({"type": "creation"})
    outcome = _claimed(adapter(state, transport), task(state))
    assert outcome["status"] == "failure"
    assert len(transport.puts) == 0


def test_effective_protection_failure_is_not_success():
    state = prestate()
    transport = Transport(state)
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="effective-protection"):
        _claimed(adapter(state, transport, effective=False), task(state))


def test_unknown_put_reply_reconciles_exact_readback_without_repeating_put():
    state = prestate()
    transport = Transport(state)
    transport.raise_after_put = True
    outcome = _claimed(adapter(state, transport), task(state))
    assert outcome["status"] == "success"
    assert len(transport.puts) == 1 and transport.gets == 2


def test_unknown_put_reply_without_convergence_is_failure():
    state = prestate()
    transport = Transport(state)
    transport.raise_after_put = True
    def no_write(*_):
        raise OSError("no mutation observed")
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=transport.get, http_put=no_write,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="readback"):
        _claimed(a, task(state))


@pytest.mark.parametrize("change", [
    {"mode": TaskMode.DRAFT},
    {"production_ready": False},
    {"status": TaskStatus.DRAFT},
    {"lease_lock": None},
    {"owner": "untrusted"},
])
def test_missing_production_claim_prevents_network(change):
    state = prestate()
    calls = []
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: calls.append("authorization") or grant(state),
        verify_effective_protection=lambda *_: calls.append("verification") or True,
        assert_exclusive_writer=lambda *_: calls.append("exclusive") or True,
        token="fake-test-token",
        http_get=lambda *_: calls.append("get"),
        http_put=lambda *_: calls.append("put"),
    )
    current = task(state)
    current = replace(current, **change)
    outcome = _claimed(a, current)
    assert outcome["status"] == "failure"
    assert calls == []


def test_bad_rules_or_bypass_are_rejected():
    state = prestate()
    for mutate in (
        lambda x: x.update(bypass_actors=[{"actor_type": "OrganizationRole"}]),
        lambda x: x["rules"][-1]["parameters"].update(required_status_checks=[]),
        lambda x: x["conditions"]["ref_name"].update(include=["refs/heads/other"]),
    ):
        modified = copy.deepcopy(state)
        mutate(modified)
        transport = Transport(modified)
        outcome = _claimed(adapter(modified, transport), task(modified))
        assert outcome["status"] == "failure"
        assert transport.puts == []


def test_readback_outage_after_accepted_put_is_uncertain_not_failed():
    state = prestate()
    transport = Transport(state)
    original_get = transport.get

    def fail_postwrite_get(*args):
        if transport.puts:
            raise OSError("readback unavailable after accepted mutation")
        return original_get(*args)

    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=fail_postwrite_get,
        http_put=transport.put,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="readback-unavailable"):
        _claimed(a, task(state))
    assert transport.current["enforcement"] == "active"
    assert transport.puts == [{"enforcement": "active"}]


def test_concurrent_ruleset_edit_cannot_be_overwritten():
    state = prestate()
    transport = Transport(state)
    original_put = transport.put

    def concurrent_mutation(url, headers, body, timeout):
        transport.current["rules"].append({"type": "update"})
        return original_put(url, headers, body, timeout)

    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=transport.get,
        http_put=concurrent_mutation,
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="readback-unconfirmed"):
        _claimed(a, task(state))
    assert transport.puts == [{"enforcement": "active"}]
    assert {"type": "update"} in transport.current["rules"]


def test_exclusive_writer_must_be_verified_before_mutation():
    state = prestate()
    transport = Transport(state)
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: False,
        token="fake-test-token",
        http_get=transport.get,
        http_put=transport.put,
    )
    outcome = _claimed(a, task(state))
    assert outcome["status"] == "failure"
    assert "exclusive-writer" in outcome["message"]
    assert transport.puts == []


def test_missing_explicit_credential_is_rejected():
    with pytest.raises(ValueError, match="explicit protected administrator credential"):
        GitHubRulesetEnforcementAdapter(
            read_authorization=lambda _: None,
            verify_effective_protection=lambda *_: True,
            assert_exclusive_writer=lambda *_: True,
            token=None,
        )


def test_reconcile_accepted_write_uses_no_put_and_requires_effective_protection():
    state = prestate()
    transport = Transport(state)
    transport.current["enforcement"] = "active"
    a = adapter(state, transport)
    outcome = a.reconcile(unresolved_task(state))
    assert outcome["status"] == "success"
    assert outcome["output"]["reconciled_without_mutation"] is True
    assert transport.gets == 1
    assert transport.puts == []


def test_reconcile_readback_outage_remains_uncertain_and_write_free():
    state = prestate()
    calls = []
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=lambda *_: (_ for _ in ()).throw(OSError("no readback")),
        http_put=lambda *_: calls.append("put"),
    )
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="readback-unavailable"):
        a.reconcile(unresolved_task(state))
    assert calls == []


def test_reconcile_concurrent_rule_change_stays_uncertain():
    state = prestate()
    transport = Transport(state)
    transport.current["enforcement"] = "active"
    transport.current["rules"].append({"type": "update"})
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="prestate-drift"):
        adapter(state, transport).reconcile(unresolved_task(state))
    assert transport.puts == []


def test_reconcile_not_converged_refuses_success_and_retry():
    state = prestate()
    transport = Transport(state)
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="not-converged"):
        adapter(state, transport).reconcile(unresolved_task(state))
    assert transport.puts == []


def test_reconcile_requires_independent_protection_proof():
    state = prestate()
    transport = Transport(state)
    transport.current["enforcement"] = "active"
    with pytest.raises(ExternalExecutionOutcomeUncertain, match="effective-protection"):
        adapter(state, transport, effective=False).reconcile(unresolved_task(state))
    assert transport.puts == []


def test_prearmed_ruleset_execute_and_reconcile_contract():
    state = prestate()
    transport = Transport(state)
    candidate = unresolved_task(state)
    outcome = _claimed(adapter(state, transport), candidate)
    assert outcome["status"] == "success"
    assert transport.puts == [{"enforcement": "active"}]


def test_prearmed_enforcement_claim_recovers_and_settles_atomically(tmp_path):
    import sqlite3
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.models import ApprovalDecision, ApprovalRequest, TaskStatus

    state = prestate()
    db = str(tmp_path / "enforcement-recovery.sqlite")
    repo = SQLiteRepository(db)
    candidate = replace(task(state), status=TaskStatus.DRAFT, lease_lock=None)
    repo.create_task(candidate)
    repo.create_approval_request(ApprovalRequest(
        id="enforcement-approved", task_id=candidate.id, requested_by="system",
        decision=ApprovalDecision.APPROVED,
    ))
    transport = Transport(state)
    transport.raise_after_put = True
    def fail_postwrite(*args):
        if transport.puts:
            raise OSError("simulated readback outage")
        return transport.get(*args)
    first = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda _: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token",
        http_get=fail_postwrite, http_put=transport.put,
    )
    initial = Executor(first, repo, AuditLogger(repo)).execute(repo.get_task(candidate.id))
    assert initial.blockers == ["external_execution_outcome_uncertain"]
    assert transport.puts == [{"enforcement": "active"}]
    with sqlite3.connect(db) as conn:
        claim_token = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (candidate.id,),
        ).fetchone()[0]
    repo.close()

    restarted = SQLiteRepository(db)
    recovered = adapter(state, transport)
    assert recovered.reconcile_claimed(restarted, claim_token=claim_token) is True
    assert recovered.reconcile_claimed(restarted, claim_token=claim_token) is False
    assert transport.puts == [{"enforcement": "active"}]
    saved = restarted.get_task(candidate.id)
    assert saved.status is TaskStatus.COMPLETED
    assert saved.lease_lock is None
    assert "external_execution_state" not in saved.payload
    events = restarted.get_audit_log(task_id=candidate.id)
    assert len([e for e in events if e["event_type"] == "task_completed"]) == 1
    restarted.close()


def test_unarmed_direct_execution_never_reaches_protected_transport():
    """A marker-free task must not bypass the atomic claim prearm path."""
    state = prestate()
    transport = Transport(state)
    current = task(state)
    current.payload.pop("external_execution_state")
    calls = []
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda *_: calls.append("grant") or grant(state),
        verify_effective_protection=lambda *_: calls.append("verify") or True,
        assert_exclusive_writer=lambda *_: calls.append("fence") or True,
        token="fake-test-token",
        http_get=lambda *_: calls.append("GET"),
        http_put=lambda *_: calls.append("PUT"),
    )
    outcome = a.execute(current)
    assert outcome["status"] == "failure"
    assert outcome["message"] == "enforcement-direct-dispatch-forbidden"
    assert calls == []


def test_executor_prearms_ruleset_and_normal_completion_clears_marker(tmp_path):
    """Positive path must work with real Executor and durable SQLite prearm."""
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision

    state = prestate()
    transport = Transport(state)
    repo = SQLiteRepository(str(tmp_path / "claim.sqlite"))
    current = replace(task(state), status=TaskStatus.DRAFT, lease_lock=None)
    current.payload.pop("external_execution_state")
    repo.create_task(current)
    repo.create_approval_request(ApprovalRequest(
        id="enforcement-prearm-approved", task_id=current.id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    try:
        a = adapter(state, transport)
        observed = []
        original_put = transport.put
        def assert_prearmed_then_put(*args):
            claimed = repo.get_task(current.id)
            observed.append((claimed.status, claimed.payload.get("external_execution_state")))
            return original_put(*args)
        a._transport._http_put = assert_prearmed_then_put
        outcome = Executor(a, repo, AuditLogger(repo)).execute(repo.get_task(current.id))
        saved = repo.get_task(current.id)
        assert outcome.success is True
        assert observed == [(TaskStatus.RUNNING, "dispatch_reserved")]
        assert transport.puts == [{"enforcement": "active"}]
        assert saved.status is TaskStatus.COMPLETED and saved.lease_lock is None
        assert "external_execution_state" not in saved.payload
        assert saved.payload["result"]["effective_protection_verified"] is True
    finally:
        repo.close()


def test_accepted_write_lost_readback_recovers_after_reopen_without_second_put(tmp_path):
    """Original claim, independent read-only receipt and audit settle once."""
    import sqlite3
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision

    state = prestate()
    transport = Transport(state)
    repo_path = str(tmp_path / "reconcile.sqlite")
    first = SQLiteRepository(repo_path)
    current = replace(task(state), status=TaskStatus.DRAFT, lease_lock=None)
    current.payload.pop("external_execution_state")
    first.create_task(current)
    first.create_approval_request(ApprovalRequest(
        id="enforcement-reconcile-approved", task_id=current.id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    original_get = transport.get
    def post_put_outage(*args):
        if transport.puts:
            raise OSError("test readback outage")
        return original_get(*args)
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda *_: grant(state),
        verify_effective_protection=lambda *_: True,
        assert_exclusive_writer=lambda *_: True,
        token="fake-test-token", http_get=post_put_outage, http_put=transport.put,
    )
    try:
        result = Executor(a, first, AuditLogger(first)).execute(first.get_task(current.id))
        assert result.blockers == ["external_execution_outcome_uncertain"]
        assert first.get_task(current.id).status is TaskStatus.RUNNING
    finally:
        first.close()

    with sqlite3.connect(repo_path) as conn:
        token = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (current.id,),
        ).fetchone()[0]
    reopened = SQLiteRepository(repo_path)
    try:
        a = adapter(state, transport)
        assert a.reconcile_claimed(reopened, claim_token="wrong-token") is False
        assert a.reconcile_claimed(reopened, claim_token=token) is True
        assert a.reconcile_claimed(reopened, claim_token=token) is False
        saved = reopened.get_task(current.id)
        assert saved.status is TaskStatus.COMPLETED and saved.lease_lock is None
        assert "external_execution_state" not in saved.payload
        assert transport.puts == [{"enforcement": "active"}]
        events = reopened.get_audit_log(task_id=current.id)
        assert len([ev for ev in events if ev["event_type"] == "task_completed"]) == 1
    finally:
        reopened.close()


def test_prearmed_task_without_durable_claim_cannot_reach_put():
    state = prestate()
    calls = []
    a = GitHubRulesetEnforcementAdapter(
        read_authorization=lambda *_: calls.append("grant") or grant(state),
        verify_effective_protection=lambda *_: calls.append("verify") or True,
        assert_exclusive_writer=lambda *_: calls.append("fence") or True,
        token="fake-test-token",
        http_get=lambda *_: calls.append("GET"),
        http_put=lambda *_: calls.append("PUT"),
    )
    result = a.execute(task(state))
    assert result["message"] == "enforcement-direct-dispatch-forbidden"
    assert calls == []


def test_wrong_claim_and_replay_are_write_free(tmp_path):
    from workflow_scheduler.repository import SQLiteRepository

    state = prestate()
    transport = Transport(state)
    db = str(tmp_path / "one-put.sqlite")
    repo = SQLiteRepository(db)
    original = replace(task(state), status=TaskStatus.DRAFT, lease_lock=None)
    original.payload.pop("external_execution_state")
    repo.create_task(original)
    token = repo.try_claim_execution(original.id, prearm_external_reconciliation=True)
    assert token
    claimed = repo.get_task(original.id)
    a = adapter(state, transport)
    assert a.execute_claimed(claimed, repository=repo, claim_token="wrong-token")["status"] == "failure"
    assert transport.puts == []
    assert a.execute_claimed(claimed, repository=repo, claim_token=token)["status"] == "success"
    assert transport.puts == [{"enforcement": "active"}]
    assert repo.get_task(original.id).payload["external_execution_state"] == "dispatch_reserved"
    assert a.execute_claimed(claimed, repository=repo, claim_token=token)["status"] == "failure"
    assert transport.puts == [{"enforcement": "active"}]
    repo.close()
    reopened = SQLiteRepository(db)
    try:
        b = adapter(state, transport)
        assert b.execute_claimed(claimed, repository=reopened, claim_token=token)["status"] == "failure"
        assert b.reconcile_claimed(reopened, claim_token=token) is True
        assert b.reconcile_claimed(reopened, claim_token=token) is False
        assert transport.puts == [{"enforcement": "active"}]
        events = reopened.get_audit_log(task_id=original.id)
        assert len([x for x in events if x["event_type"] == "task_completed"]) == 1
    finally:
        reopened.close()


def test_reservation_write_refusal_prevents_put_and_retains_original_claim(tmp_path):
    import sqlite3
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.audit import AuditLogger
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import ApprovalRequest, ApprovalDecision

    state = prestate()
    transport = Transport(state)
    repo = SQLiteRepository(str(tmp_path / "denied.sqlite"))
    original = replace(task(state), status=TaskStatus.DRAFT, lease_lock=None)
    original.payload.pop("external_execution_state")
    repo.create_task(original)
    repo.create_approval_request(ApprovalRequest(
        id="enforcement-denied", task_id=original.id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    with sqlite3.connect(repo.db_path) as db:
        db.execute("""
            CREATE TRIGGER deny_reservation BEFORE UPDATE ON tasks
            WHEN json_extract(NEW.payload, '$.external_execution_state') = 'dispatch_reserved'
            BEGIN SELECT RAISE(ABORT, 'reservation denied'); END
        """)
    try:
        result = Executor(adapter(state, transport), repo, AuditLogger(repo)).execute(
            repo.get_task(original.id)
        )
        assert result.blockers == ["external_execution_outcome_uncertain"]
        assert transport.puts == []
        held = repo.get_task(original.id)
        assert held.status is TaskStatus.RUNNING
        assert held.lease_lock is not None
        assert held.payload["external_execution_state"] == "unconfirmed"
    finally:
        repo.close()
