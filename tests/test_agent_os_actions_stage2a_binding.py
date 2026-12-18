"""Stage 2A adversarial read-only binding tests, no provider or GitHub writes."""
from __future__ import annotations

import hashlib
import json

import pytest

from scripts.agent_os_actions_stage2a_binding import (
    evaluate_binding, checkout_evidence, AGENTS, SCHEMA,
)
from workflow_scheduler.models import Task, TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

SHA = "a" * 40
REPO = "Blummer92/agent-os"
XML = (b'<testsuite tests="1" errors="0" failures="0" skipped="0">'
       b'<testcase name="claim" classname="scheduler"/></testsuite>')


def run(attempt=1, sha=SHA, status="completed", conclusion="success"):
    return dict(repository=REPO, head_sha=sha, run_id=1234,
                run_attempt=attempt, event="pull_request", status=status,
                conclusion=conclusion)


def manifest(*, attempt=1, sha=SHA, xml=XML, result="pass", code=0):
    return dict(schema="agent-os-actions-qa-evidence/1",
                repository=REPO, head_sha=sha, run_id="1234",
                run_attempt=str(attempt), event="pull_request",
                junit_sha256=hashlib.sha256(xml).hexdigest(),
                tests=1, failures=0, errors=0, skipped=0,
                exit_code=code, status=result, independent_qa_verified=False,
                parent_acceptance_verified=False, external_write_authorized=False)


def scheduler(tmp_path, *, status=TaskStatus.APPROVED):
    db = SQLiteRepository(str(tmp_path / "claims.sqlite"))
    task = Task(id="task-1", workflow_id="wf-1", type="test",
                owner="owner", action="read:tests", idempotency_key="id-1",
                status=status, mode=TaskMode.GATE)
    db.create_task(task)
    return db


def check(db, **changes):
    kw = dict(scheduler=db, task_id="task-1", workflow_id="wf-1",
              expected_owner="owner", idempotency_key="id-1",
              agent="claude", expected_run={
                  key: value for key, value in run().items()
                  if key not in {"status", "conclusion"}
              }, observed_run=run(), manifest=manifest(), junit=XML)
    kw.update(changes)
    return evaluate_binding(**kw)


def assert_no_power(out):
    assert out["execution_authorized"] is False
    assert out["redispatch_authorized"] is False
    assert out["settlement_authorized"] is False
    assert out["publication_authorized"] is False
    assert out["original_owner_grant_verified"] is False
    assert out["ckr6_admission_verified"] is False
    assert out["cross_runner_atomic_claim_verified"] is False
    assert out["provider_receipt_verified"] is False
    digest = out["evidence_sha256"]
    payload = {k: v for k, v in out.items() if k != "evidence_sha256"}
    assert hashlib.sha256(json.dumps(payload, sort_keys=True,
                       separators=(",", ":")).encode()).hexdigest() == digest


def test_approved_task_and_matching_run_still_cannot_launch(tmp_path):
    db = scheduler(tmp_path)
    out = check(db)
    assert out["schema"] == SCHEMA
    assert out["disposition"] == "matched-readonly"
    assert out["run_identity_matched"] is True
    assert out["scheduler_task_observed"] is True
    assert out["qa_evidence_matched"] is True
    assert out["qa_result"] == "pass"
    assert_no_power(out)


@pytest.mark.parametrize("agent", sorted(AGENTS))
def test_all_agents_remain_nonexecuting(tmp_path, agent):
    out = check(scheduler(tmp_path), agent=agent)
    assert_no_power(out)
    if agent == "instinct":
        assert out["reason"] == "instinct-adapter-unverified"


@pytest.mark.parametrize("field,bad", [
    ("head_sha", "b" * 40), ("run_attempt", 2),
    ("run_id", 4321), ("event", "workflow_dispatch"),
    ("repository", "other/repo"),
])
def test_stale_head_wrong_run_or_duplicate_attempt_refuses(tmp_path, field, bad):
    observed = run()
    observed[field] = bad
    out = check(scheduler(tmp_path), observed_run=observed)
    expected_reason = "provider-run-invalid" if field == "repository" else "run-identity-mismatch"
    assert out["reason"] == expected_reason
    assert_no_power(out)


@pytest.mark.parametrize("status,conclusion,reason", [
    ("queued", None, "run-not-terminal"),
    ("in_progress", None, "run-not-terminal"),
    ("completed", "cancelled", "run-outcome-uncertain"),
    ("completed", "timed_out", "run-outcome-uncertain"),
])
def test_pending_cancelled_and_timeout_refuse(tmp_path, status, conclusion, reason):
    out = check(scheduler(tmp_path),
                observed_run=run(status=status, conclusion=conclusion))
    assert out["reason"] == reason
    assert_no_power(out)


def test_missing_scheduler_never_carries_run_into_a_claim():
    out = check(None)
    assert out["reason"] == "durable-scheduler-unavailable"
    assert_no_power(out)


def test_missing_task_and_wrong_identity_refuse(tmp_path):
    db = scheduler(tmp_path)
    assert check(db, task_id="missing")["reason"] == "scheduler-task-missing"
    assert check(db, expected_owner="other")["reason"] == "scheduler-task-identity-mismatch"
    assert check(db, idempotency_key="other")["reason"] == "scheduler-task-identity-mismatch"


def test_unapproved_task_refuses(tmp_path):
    out = check(scheduler(tmp_path, status=TaskStatus.PENDING))
    assert out["reason"] == "scheduler-task-not-approved"
    assert_no_power(out)


def test_concurrent_claim_or_uncertain_worker_never_releases_or_retries(tmp_path):
    db = scheduler(tmp_path)
    token = db.try_claim_execution("task-1", prearm_external_reconciliation=True)
    assert type(token) is str
    first = check(db)
    second = check(db, observed_run=run(attempt=2))
    assert first["reason"] == "scheduler-claim-uncertain"
    assert second["reason"] == "run-identity-mismatch"
    assert db.try_claim_execution("task-1") is None
    assert db.get_task("task-1").status is TaskStatus.RUNNING
    assert_no_power(first)
    assert_no_power(second)


def test_forged_QA_and_missing_CKR6_never_authorize(tmp_path):
    db = scheduler(tmp_path)
    forged = manifest()
    forged["independent_qa_verified"] = True
    assert check(db, manifest=forged)["reason"] == "qa-evidence-mismatch"
    assert check(db, manifest=None)["reason"] == "qa-evidence-missing"
    assert_no_power(check(db))


def test_invalid_agent_refused(tmp_path):
    with pytest.raises(ValueError, match="agent-not-registered"):
        check(scheduler(tmp_path), agent="unknown")


def test_local_adapter_readers_cannot_claim_authenticated_run(tmp_path):
    db = scheduler(tmp_path)
    out = check(db)
    assert out["provider_metadata_authenticated_here"] is False
    assert_no_power(out)


def test_test_failure_is_not_task_execution_or_task_success(tmp_path):
    failure_xml = (b'<testsuite tests="1" errors="0" failures="1" skipped="0">'
                   b'<testcase name="claim"><failure/></testcase></testsuite>')
    failure_manifest = manifest(xml=failure_xml, code=1, result="fail")
    failure_manifest["failures"] = 1
    out = check(scheduler(tmp_path), observed_run=run(conclusion="failure"),
                junit=failure_xml, manifest=failure_manifest)
    assert out["qa_result"] == "fail"
    assert out["reason"] == "qa-failed"
    assert_no_power(out)


def test_workflow_dispatch_run_identity_must_be_exact(tmp_path):
    expected = {key: value for key, value in run().items()
                if key not in {"status", "conclusion"}}
    expected["event"] = "workflow_dispatch"
    observed = run()
    observed["event"] = "workflow_dispatch"
    metadata = manifest()
    metadata["event"] = "workflow_dispatch"
    out = check(scheduler(tmp_path), expected_run=expected,
                observed_run=observed, manifest=metadata)
    assert out["run_identity_matched"] is True
    assert_no_power(out)


def test_sha_validation_blocks_untrusted_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr("subprocess.check_output", lambda *a, **k: SHA)
    a = checkout_evidence(root=tmp_path, expected_sha=SHA, run_id=6, run_attempt=2)
    assert a["reason"] == "durable-scheduler-unavailable"
    assert a["execution_authorized"] is False
    with pytest.raises(ValueError, match="stale-checkout"):
        checkout_evidence(root=tmp_path, expected_sha="b" * 40, run_id=6, run_attempt=2)
    with pytest.raises(ValueError, match="invalid-exact-head"):
        checkout_evidence(root=tmp_path, expected_sha="invalid", run_id=6, run_attempt=2)


def test_deterministic_observation(tmp_path):
    db = scheduler(tmp_path)
    assert check(db) == check(db)
