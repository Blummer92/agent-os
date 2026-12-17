"""Repair-specific publication admission: real owner and head contracts, no Git write."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_os_execution_service.ckr6_production.debugging import VerifiedDebuggingFailure
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_scoped_publisher import (
    PublicationBlocked, publish_verified_repair_result,
)
from agent_os_execution_service import ckr6_scoped_publisher as publisher
from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
from agent_os_execution_service.ckr_guidance_delivery import LAUNCH_BOUND
from _scheduler_coding_worker_fixtures import worker_request, verified_result
from workflow_scheduler.models import TaskMode, TaskStatus
from test_ckr6_autonomous_e2e import A, B, ISSUE, PR, REPO, registered, world  # noqa: F401

_REAL_SHARED_GIT_WRITER = publisher._publish_settled_result


@pytest.fixture
def ready(world, monkeypatch):
    approval = registered(world)
    world.cycle()
    metadata = world.host.assignment(REPO, PR)
    owner_meta = TrustedTaskMetadata(
        task_id=approval.task_id, repository=REPO,
        linked_issue_numbers=(ISSUE,), task_reference=metadata.task_reference,
        hints=dict(metadata.hints),
    )
    request = replace(
        worker_request(), task_id="task:ci-repair",
        issue_or_handoff_identity=f"issue:{ISSUE}", base_sha=A,
        operation=CodingWorkerOperation.REPAIR,
        normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
        allowed_paths=("src/b.py",), request_id="",
    )
    result = verified_result(
        request, files_inspected=("src/b.py",), files_changed=("src/b.py",),
    )
    failure = VerifiedDebuggingFailure(
        task_id=approval.task_id, repository=REPO, issue_number=ISSUE,
        task_reference=metadata.task_reference, pr_number=PR, head_sha=A,
        attempt_id="ci-9001-attempt-1",
        failed_hypothesis="The bounded code change passes CI",
        result_summary="Validation run 9001 failed: Run validation plan",
        repair_context="ci-diagnosis",
    )
    failure.validate()
    claim = {
        "workflow_id": "workflow-ci", "task_id": request.task_id,
        "owner": "system", "request_id": request.request_id,
        "repository": REPO, "pr_number": PR, "head_sha": A,
        "issue_number": ISSUE, "assignment_id": approval.task_id,
    }
    state = {
        "task": SimpleNamespace(
            action="coding-worker:repair",
            payload={"result": {"guidance_delivery": {
                "classification": LAUNCH_BOUND,
                "guidance_identity_sha256": "1" * 64,
                "launch_context_sha256": "2" * 64,
            }}},
        ),
        "failure": failure,
        "calls": [],
    }
    repository = SimpleNamespace(get_task=lambda _: state["task"])
    # Only intercept the shared Git writer. The new production admission
    # verifies real owner/head semantics and is re-invoked as before every
    # actual Git write; these tests never mutate a remote branch.
    def capture(**kwargs):
        state["calls"].append(kwargs)
        kwargs["admission"]()
        return "publisher-admitted"

    monkeypatch.setattr(publisher, "_publish_settled_result", capture)
    def run(**changes):
        args = dict(
            service=world.host, scheduler_claim=claim,
            worker_request=request, worker_result=result,
            repository=repository,
            verified_worker_readback=lambda *_: True,
            read_verified_file_bytes=lambda *_: {},
            current_publish_grant=lambda: {"authorized": True},
            read_verified_failure=lambda _: state["failure"],
            task_metadata=owner_meta,
            git_transport=SimpleNamespace(create_blob=lambda *_: None),
        )
        args.update(changes)
        return publish_verified_repair_result(**args)

    return SimpleNamespace(
        world=world, claim=claim, request=request, result=result,
        failure=failure, state=state, run=run, owner_meta=owner_meta,
    )


def test_current_original_grant_and_failed_attempt_reach_shared_writer(ready):
    assert ready.run() == "publisher-admitted"
    assert len(ready.state["calls"]) == 1
    claim = ready.state["calls"][0]
    assert claim["head"] == A
    assert claim["issue"] == ISSUE
    assert claim["admission_identity"]["failed_attempt_id"] == "ci-9001-attempt-1"
    assert claim["branch"] == "ckr6-work"
    # Existing publisher rechecks right before every Git mutation.
    claim["admission"]()


def test_missing_or_superseded_failure_never_reaches_writer(ready):
    ready.state["failure"] = None
    with pytest.raises(PublicationBlocked, match="failure-unverified"):
        ready.run()
    assert ready.state["calls"] == []


def test_head_changed_before_or_after_admission_is_refused(ready):
    assert ready.run() == "publisher-admitted"
    admitted = ready.state["calls"][0]["admission"]
    ready.world.gh.head = B
    with pytest.raises(PublicationBlocked, match="current-head-unverified"):
        admitted()


def test_wrong_scheduler_assignment_never_reaches_writer(ready):
    wrong = dict(ready.claim, assignment_id="another-assignment")
    with pytest.raises(PublicationBlocked, match="binding-mismatch"):
        ready.run(scheduler_claim=wrong)
    assert ready.state["calls"] == []


def test_mismatched_attempt_reader_never_reaches_writer(ready):
    other = replace(ready.failure, attempt_id="ci-9001-attempt-2")
    ready.state["failure"] = other
    with pytest.raises(PublicationBlocked, match="binding-mismatch"):
        ready.run()
    assert ready.state["calls"] == []


def test_advisory_only_result_is_not_a_guided_repair(ready):
    ready.state["task"].payload["result"]["guidance_delivery"] = None
    with pytest.raises(PublicationBlocked, match="guidance-unverified"):
        ready.run()
    assert ready.state["calls"] == []


def test_reader_is_mandatory_for_repair(ready):
    with pytest.raises(PublicationBlocked, match="inputs-untrusted"):
        ready.run(read_verified_failure=None)
    assert ready.state["calls"] == []


def test_no_false_publish_grant_is_inferred_from_repair_admission(ready):
    # Admission and real publication are distinct. Capture the real grant
    # callback unchanged; the existing shared Git writer must assess it.
    assert ready.run(current_publish_grant=lambda: None) == "publisher-admitted"
    assert ready.state["calls"][0]["current_publish_grant"]() is None


@pytest.mark.parametrize("grant", [None, {"authorized": True}])
def test_repair_shared_writer_refuses_missing_publish_grant_before_git(ready, monkeypatch, grant):
    """Do not stop at the admission mock: the actual common Git writer refuses."""
    monkeypatch.setattr(publisher, "_publish_settled_result", _REAL_SHARED_GIT_WRITER)
    request, result, claim = ready.request, ready.result, ready.claim
    task = ready.state["task"]
    task.id = request.task_id
    task.status = TaskStatus.COMPLETED
    task.mode = TaskMode.PRODUCTION
    task.workflow_id = claim["workflow_id"]
    task.owner = claim["owner"]
    task.idempotency_key = request.request_id
    task.payload["result"].update(
        coding_worker_request_id=request.request_id,
        coding_worker_result_id=result.result_id,
        external_write_authorized=False, parent_acceptance_verified=False,
    )
    git = Mock()
    with pytest.raises(PublicationBlocked, match="ckr6-publish-owner-grant-missing"):
        ready.run(
            verified_worker_readback=lambda *_: True,
            read_verified_file_bytes=lambda *_: {"src/b.py": ("100644", b"b = 2\\n")},
            current_publish_grant=lambda: grant, git_transport=git,
        )
    assert git.mock_calls == [], "a missing or incomplete grant must refuse before blob upload"


def test_original_task_reference_mismatch_never_reaches_writer(ready):
    from dataclasses import replace
    wrong = replace(ready.owner_meta, task_reference="unapproved repair task")
    with pytest.raises(PublicationBlocked, match="binding-mismatch"):
        ready.run(task_metadata=wrong)
    assert ready.state["calls"] == []


def test_original_task_issue_mismatch_never_reaches_writer(ready):
    from dataclasses import replace
    wrong = replace(ready.owner_meta, linked_issue_numbers=(ISSUE + 1,))
    with pytest.raises(PublicationBlocked, match="binding-mismatch"):
        ready.run(task_metadata=wrong)
    assert ready.state["calls"] == []

@pytest.mark.parametrize(("arg", "reason"), [
    ({"scheduler_claim": object()}, "inputs-untrusted"),
    ({"worker_request": object()}, "inputs-untrusted"),
    ({"worker_result": object()}, "inputs-untrusted"),
    ({"task_metadata": object()}, "inputs-untrusted"),
    ({"verified_worker_readback": None}, "inputs-untrusted"),
    ({"read_verified_file_bytes": None}, "inputs-untrusted"),
    ({"current_publish_grant": None}, "inputs-untrusted"),
    ({"read_verified_failure": None}, "inputs-untrusted"),
    ({"git_transport": object()}, "inputs-untrusted"),
])
def test_repair_publisher_rejects_each_missing_trusted_port(ready, arg, reason):
    with pytest.raises(PublicationBlocked) as exc:
        ready.run(**arg)
    assert str(exc.value) == "ckr6-repair-publish-" + reason
    assert ready.state["calls"] == []


def test_repair_publisher_uses_exact_current_failure_attempt(ready):
    read_attempts = []
    def checked(attempt):
        read_attempts.append(attempt)
        return ready.failure
    assert ready.run(read_verified_failure=checked) == "publisher-admitted"
    assert read_attempts and set(read_attempts) == {ready.failure.attempt_id}


def test_repair_publisher_rejects_invalid_owner_metadata_without_git(ready):
    with pytest.raises(PublicationBlocked) as exc:
        ready.run(task_metadata=replace(ready.owner_meta, task_reference=" "))
    assert str(exc.value) == "ckr6-repair-publish-task-metadata-invalid"
    assert ready.state["calls"] == []

@pytest.mark.parametrize("changed", [
    {"repository": "different/repository"},
    {"pr_number": PR + 1},
    {"issue_number": ISSUE + 1},
    {"head_sha": B},
    {"assignment_id": "different-owner-assignment"},
    {"task_id": "different-worker-task"},
    {"request_id": "different-worker-request"},
])
def test_repair_publisher_refuses_each_single_mismatched_claim(ready, changed):
    """Original owner claim fields cannot substitute for one another."""
    with pytest.raises(PublicationBlocked):
        ready.run(scheduler_claim={**ready.claim, **changed})
    assert ready.state["calls"] == []


@pytest.mark.parametrize("changed", [
    {"task_id": "different-approved-task"},
    {"repository": "different/repository"},
    {"issue_number": ISSUE + 1},
    {"pr_number": PR + 1},
    {"head_sha": B},
    {"attempt_id": "ci-9001-attempt-2"},
    {"task_reference": "different owner task"},
    {"hints": {"ecosystem_hints": ("javascript",)}},
    {"repair_context": "failed-pr-repair"},
])
def test_repair_publisher_refuses_each_single_changed_failure(ready, changed):
    ready.state["failure"] = replace(ready.failure, **changed)
    with pytest.raises(PublicationBlocked):
        ready.run()
    assert ready.state["calls"] == []


@pytest.mark.parametrize("field,wrong", [
    ("repository", "different/repository"),
    ("pr_number", PR + 1),
    ("issue_number", ISSUE + 1),
    ("head_sha", B),
    ("task_approval_id", "wrong-approval"),
    ("status", "denied"),
])
def test_repair_publisher_refuses_individual_changed_producer_receipt(
    ready, monkeypatch, field, wrong,
):
    original = ready.world.host.verify_coding_head
    def changed_proof(*args, **kwargs):
        proof, approval = original(*args, **kwargs)
        return replace(proof, **{field: wrong}), approval
    monkeypatch.setattr(ready.world.host, "verify_coding_head", changed_proof)
    with pytest.raises(PublicationBlocked):
        ready.run()
    assert ready.state["calls"] == []


@pytest.mark.parametrize("changed", [
    {"repository": "different/repository"},
    {"base_sha": B},
    {"issue_or_handoff_identity": "issue:999999"},
    {"allowed_paths": ("unapproved/path.py",)},
    {"task_id": "different-worker"},
])
def test_repair_publisher_refuses_individual_changed_worker_scope(ready, changed):
    wrong = replace(ready.request, request_id="", **changed)
    with pytest.raises(PublicationBlocked):
        ready.run(worker_request=wrong)
    assert ready.state["calls"] == []


@pytest.mark.parametrize("payload", [
    None,
    [],
    {"guidance_delivery": None},
    {"guidance_delivery": {}},
    {"guidance_delivery": {
        "classification": "advisory",
        "guidance_identity_sha256": "1" * 64,
        "launch_context_sha256": "2" * 64,
    }},
    {"guidance_delivery": {
        "classification": LAUNCH_BOUND,
        "guidance_identity_sha256": "1" * 63,
        "launch_context_sha256": "2" * 64,
    }},
    {"guidance_delivery": {
        "classification": LAUNCH_BOUND,
        "guidance_identity_sha256": "1" * 64,
        "launch_context_sha256": "INVALID",
    }},
])
def test_repair_publisher_refuses_corrupt_scheduler_guidance(ready, payload):
    ready.state["task"].payload["result"] = payload
    with pytest.raises(PublicationBlocked, match="guidance-unverified"):
        ready.run()
    assert ready.state["calls"] == []


def test_repair_publisher_refuses_missing_scheduler_task(ready):
    ready.state["task"] = None
    with pytest.raises(PublicationBlocked):
        ready.run()
    assert ready.state["calls"] == []


def test_repair_publisher_rechecks_failure_before_git_write(ready):
    assert ready.run() == "publisher-admitted"
    admission = ready.state["calls"][0]["admission"]
    ready.state["failure"] = None
    with pytest.raises(PublicationBlocked):
        admission()
