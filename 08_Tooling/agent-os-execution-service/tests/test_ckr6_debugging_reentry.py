"""Re-use CKR6/CKR11/gateway end to end at verified debugging failure boundaries."""
from __future__ import annotations

from dataclasses import replace

import pytest

from agent_os_execution_service.ckr6_production.debugging import (
    VerifiedDebuggingFailure, invocation_for_failure, verify_debugging_failure,
)
from agent_os_execution_service.ckr6_production.host import WorkerRefused
from test_ckr6_production_gateway import production
from test_ckr6_trusted_host import HEAD_A, HEAD_B, PR, TASK_REF, meta, publish_pr_head
from ckr_v2_fixtures import GUIDANCE


def failure(**changes):
    metadata = meta()
    record = VerifiedDebuggingFailure(
        task_id=metadata.task_id, repository=metadata.repository,
        issue_number=metadata.linked_issue_numbers[0],
        task_reference=TASK_REF, pr_number=PR, head_sha=HEAD_A,
        attempt_id="ci-red-a", failed_hypothesis="The fixture order was safe",
        result_summary="Focused pytest regression failed",
        hints=dict(metadata.hints),
    )
    return replace(record, **changes)


def test_verified_debugging_reentry_delivers_reused_guidance_to_provider(tmp_path):
    event = failure()
    with production(tmp_path, read_verified_failed_attempt=lambda attempt: event if attempt == event.attempt_id else None) as (
        service, sim, provider, clock, *_,
    ):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_A)
        outcome = host._debug_failed_repair(
            "task-1", attempt_id=event.attempt_id,
            prompt_binding="Reproduce the red test, then diagnose the fixture ordering bug.",
        )
        assert outcome.admitted and outcome.reason == "admitted"
        assert sim.posts == 2  # one issue-start, then exactly one failed-repair
        assert len(provider.prompts) == 1
        assert GUIDANCE in provider.prompts[0]
        assert event.failed_hypothesis in provider.prompts[0]
        assert event.result_summary in provider.prompts[0]
        assert "Reproduce the red test" in provider.prompts[0]
        assert host.events[-1] == ("debug-guidance-admitted", "task-1")
        again = host._debug_failed_repair(
            "task-1", attempt_id=event.attempt_id,
            prompt_binding="Reproduce the red test, then diagnose the fixture ordering bug.",
        )
        assert again.replayed and len(provider.prompts) == 1 and sim.posts == 2


@pytest.mark.parametrize("replacement", [
    {"task_id": "different-task"},
    {"issue_number": 4444},
    {"hints": {"capability_keywords": ("different",)}},
])
def test_untrusted_or_misbound_failure_is_refused_before_ckr6_post(tmp_path, replacement):
    event = failure(**replacement)
    with production(tmp_path, read_verified_failed_attempt=lambda _: event) as (
        service, sim, provider, clock, *_,
    ):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_A)
        with pytest.raises(WorkerRefused, match="failed-attempt-record-not-verified"):
            host._debug_failed_repair("task-1", attempt_id="ci-red-a", prompt_binding="Debug this.")
        assert sim.posts == 1 and provider.prompts == []


def test_missing_protected_failure_reader_never_posts_or_calls_model(tmp_path):
    with production(tmp_path) as (service, sim, provider, *_):
        # Explicitly remove the factory-installed CI reader to exercise the
        # missing-protected-reader failure, not the unregistered-attempt path.
        service.read_verified_failed_attempt = None
        host = service.host()
        host.start_task(meta())
        with pytest.raises(WorkerRefused, match="verified-failed-attempt-reader-missing"):
            host._debug_failed_repair("task-1", attempt_id="ci-red-a", prompt_binding="Debug this.")
        assert sim.posts == 1 and provider.prompts == []


def test_stale_pr_head_is_blocked_at_gateway_before_debug_request(tmp_path):
    event = failure()
    with production(tmp_path, read_verified_failed_attempt=lambda _: event) as (
        service, sim, provider, clock, *_,
    ):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_B)
        out = host._debug_failed_repair("task-1", attempt_id=event.attempt_id, prompt_binding="Debug.")
        assert not out.admitted and out.reason == "failed-attempt-record-not-verified"
        assert sim.posts == 1 and provider.prompts == []


def test_superseded_failure_after_admission_never_reaches_model(tmp_path, monkeypatch):
    current = {"event": failure()}
    with production(tmp_path, read_verified_failed_attempt=lambda _: current["event"]) as (
        service, sim, provider, clock, *_,
    ):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_A)
        issue_receipt = service.gateway._issue_receipt

        def supersede(*args, **kwargs):
            receipt = issue_receipt(*args, **kwargs)
            current["event"] = None
            return receipt

        monkeypatch.setattr(service.gateway, "_issue_receipt", supersede)
        out = host._debug_failed_repair("task-1", attempt_id="ci-red-a", prompt_binding="Debug.")
        assert not out.admitted and out.reason == "stale-failed-attempt"
        assert provider.prompts == []


def test_nonmatching_or_invalid_attempt_never_satisfies_canonical_verifier():
    event = failure()
    request = invocation_for_failure(event, "Debug.")
    # The canonical PR binder is still necessary; a fabricated read record
    # never proves PR currentness.
    assert not verify_debugging_failure(request, lambda _: event, lambda _: {})
    assert not verify_debugging_failure(
        request.with_(attempt_id="other-attempt"), lambda _: event, lambda _: {}
    )
    assert not verify_debugging_failure(request, None, lambda _: {})

def test_no_matching_lesson_stops_before_provider(tmp_path):
    event = failure()
    with production(tmp_path, rows=[], read_verified_failed_attempt=lambda _: event) as (
        service, sim, provider, clock, *_,
    ):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_A)
        out = host._debug_failed_repair("task-1", attempt_id=event.attempt_id, prompt_binding="Debug.")
        assert not out.admitted
        assert out.reason != "admitted"
        assert provider.prompts == []


def test_diagnostic_prompt_is_bound_to_current_failure():
    event = failure()
    req = invocation_for_failure(event, "Make a new hypothesis.")
    assert event.failed_hypothesis in req.prompt
    assert event.result_summary in req.prompt
    assert not verify_debugging_failure(
        req.with_(prompt="Unrelated debugging task."), lambda _: event, lambda _: {},
    )


def test_advisory_result_cannot_replay_as_authorized_scheduler_repair(tmp_path):
    """One failed attempt cannot silently turn an advisory model receipt into a repair."""
    event = failure()
    with production(
        tmp_path,
        read_verified_failed_attempt=lambda attempt: event if attempt == event.attempt_id else None,
    ) as (service, sim, provider, clock, *_):
        host = service.host()
        host.start_task(meta())
        publish_pr_head(sim, clock, HEAD_A)
        request = invocation_for_failure(event, "Reproduce the failing test.")
        advisory = service.gateway.invoke(request, require_guidance=True)
        assert advisory.admitted
        started = []
        retry = service.gateway.invoke(
            request, require_guidance=True,
            trusted_repair_runner=lambda *_: started.append(True) or "pass",
        )
        assert not retry.admitted
        assert retry.reason == "invocation-id-reuse-mismatch"
        assert started == []
        assert len(provider.prompts) == 1
        assert sim.posts == 2
