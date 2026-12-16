"""Guidance-bound coding session: the lesson is inside the launch prompt.

Fake provider/worker only: the invocation is built, never launched.
"""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service import ckr6_guidance_coding_session as session
from agent_os_execution_service.ckr6_startup_caller import StartupOutcome
from agent_os_execution_service.coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION,
    CodingWorkerOperation,
    CodingWorkerRequest,
    CodingWorkerResult,
    CodingWorkerStatus,
)

BASE_SHA = "b" * 40
FINGERPRINT = "c" * 64
GUIDANCE_TEXT = "Pin the seed before shuffling fixtures."


def make_outcome(**overrides):
    report = {
        "task_id": "task-1",
        "issue": 4310,
        "selected": [{
            "lesson_id": "LL-1",
            "source_revision": "rev-1",
            "guidance_sha256": "a" * 64,
        }],
        "dispatched": True,
    }
    values = {"admitted": True, "reason": "admitted", "output": GUIDANCE_TEXT,
              "report": report, "delivery_verified": True}
    values.update(overrides)
    return StartupOutcome(**values)


def make_request(task_id="task-1", issue_identity="issue:4310"):
    return CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id=task_id,
        repository="Blummer92/agent-os",
        issue_or_handoff_identity=issue_identity,
        base_sha=BASE_SHA,
        workspace_identity="workspace:task-1",
        operation=CodingWorkerOperation.IMPLEMENT,
        implementation_packet_source_identity="packet:source:4310",
        executor_handoff_id="executor-handoff:4310",
        allowed_paths=("08_Tooling/agent-os-execution-service",),
        forbidden_paths=(".github", "00_Governance"),
    )


def build(outcome=None, request=None, expected=None):
    outcome = outcome or make_outcome()
    return session.build_guidance_coding_session(
        outcome=outcome,
        expected_advisory_sha256=expected or session.advisory_content_digest(outcome),
        request=request or make_request(),
        implementation_packet={"goal": "wire the startup caller"},
        packet_source_fingerprint=FINGERPRINT,
        source_identity_fingerprint=FINGERPRINT,
        executable_path="/usr/local/bin/claude",
        observed_version="2.1.233",
        authenticated=True,
        working_directory="/work",
    )


def test_guidance_reaches_the_coding_worker_launch_prompt():
    built = build()
    argv = built.invocation.native_invocation.argv
    prompt = argv[2]
    assert GUIDANCE_TEXT in prompt
    assert "LL-1" in prompt
    assert "advisory" in prompt.lower()
    # Evidence is text-free: identities and digests, no guidance text.
    rendered = json.dumps(built.evidence.as_dict())
    assert GUIDANCE_TEXT not in rendered
    assert built.evidence.lesson_ids == ("LL-1",)
    assert built.evidence.base_sha == BASE_SHA


def test_digest_mismatch_refuses_before_building():
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-digest-mismatch"):
        build(expected="0" * 64)


def test_undelivered_guidance_refuses():
    outcome = make_outcome(admitted=False, output=None, reason="knowledge-not-needed")
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-not-delivered"):
        build(outcome=outcome)


def test_empty_selection_refuses():
    outcome = make_outcome()
    outcome.report["selected"] = []
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-selection-empty"):
        build(outcome=outcome)


def test_guidance_for_another_task_refuses():
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-task-mismatch"):
        build(request=make_request(task_id="other-task"))


def make_result(request, files_changed, scope_violation_paths=()):
    status = (CodingWorkerStatus.SCOPE_VIOLATION if scope_violation_paths
              else CodingWorkerStatus.COMPLETED)
    return CodingWorkerResult(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id,
        task_id=request.task_id,
        repository=request.repository,
        base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=status,
        summary="done",
        files_inspected=(),
        files_changed=files_changed,
        commands_run=(),
        tests_run=(),
        test_result_ids=(),
        diagnostic_ids=(),
        assumption_ids=(),
        unresolved_question_ids=(),
        scope_violation_paths=scope_violation_paths,
        blocked_reason_or_none=None,
        patch_identity_or_none=None,
        result_sha_or_none=None,
    )


def test_in_scope_change_has_no_violations():
    request = make_request()
    result = make_result(request, (
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/example.py",))
    assert session.check_result_scope(request, result) == ()


def test_out_of_scope_and_forbidden_changes_are_reported():
    request = make_request()
    result = make_result(request, ("README.md", ".github/workflows/ci.yml"))
    assert session.check_result_scope(request, result) == (
        "README.md", ".github/workflows/ci.yml")


def test_worker_reported_violation_is_believed():
    request = make_request()
    result = make_result(
        request,
        ("08_Tooling/agent-os-execution-service/src/agent_os_execution_service/example.py",),
        scope_violation_paths=("08_Tooling/agent-os-execution-service/secret.py",))
    assert session.check_result_scope(request, result) == (
        "08_Tooling/agent-os-execution-service/secret.py",)


def test_replaced_model_reply_fails_content_digest():
    """QA probe: replacing outcome.output passed the old selection digest."""
    expected = session.advisory_content_digest(make_outcome())
    tampered = make_outcome(output="Substituted guidance text.")
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-digest-mismatch"):
        build(outcome=tampered, expected=expected)


def test_same_task_different_issue_refuses():
    """QA probe: same task ID, different issue identity built successfully."""
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-issue-mismatch"):
        build(request=make_request(issue_identity="issue:9999"))


def test_unverified_delivery_receipt_refuses():
    outcome = make_outcome(delivery_verified=False)
    with pytest.raises(session.GuidanceSessionRefused, match="guidance-not-delivered"):
        build(outcome=outcome)


def test_evidence_binds_invocation_and_launch_prompt():
    built = build()
    assert built.evidence.invocation_id == built.invocation.native_invocation.invocation_id
    assert built.evidence.launch_prompt_sha256
    binding = session.guidance_delivery_binding(built.evidence)
    assert binding["launch_context_sha256"] == built.evidence.launch_prompt_sha256
    assert binding["guidance_identity_sha256"] == built.evidence.guidance_sha256
