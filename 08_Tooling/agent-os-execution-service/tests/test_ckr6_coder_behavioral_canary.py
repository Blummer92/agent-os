"""Offline adversarial contract tests, not live Coder/Notion/ChatGPT receipts.

The QA record below is a signed synthetic fixture passed through the REAL
AuthenticatedQAOutcomeReader and its exact-head readback checks. It is not
independent production QA; no private source text is published.
"""
from __future__ import annotations

from dataclasses import replace
from copy import deepcopy
import hashlib
import hmac
import json

import pytest

from agent_os_execution_service.ckr6_coder_behavioral_canary import CanaryBinding, assess_coder_canary
from agent_os_execution_service.ckr_guidance_delivery import (
    ResolvedGuidance, compose_context, guidance_identity_sha256,
)
from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome
from agent_os_execution_service.ckr6_production.qa_attestation import (
    AuthenticatedQAOutcomeReader, qa_outcome_schema_version,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

CODER_KEY = b"c" * 32
PROVIDER_KEY = b"p" * 32
HOST_KEY = b"h" * 32
QA_KEY = b"q" * 32
REVISION = "2026-12-11T04:19:00Z"
HOST = "Follow authenticated policy."
TASK = "Write the smallest behavioral regression."


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sign(payload, secret):
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    return {"payload": deepcopy(payload), "mac": hmac.new(secret, raw, hashlib.sha256).hexdigest()}


def _witness(key, kind, secret, **extra):
    return _sign({
        "schema_version": "agent-os-ckr6-coder-canary:v1",
        "kind": kind, **key.identity(), **extra,
    }, secret)


def _qa_reader(key, qa, *, live_head=None, signed_override=None, job_ok=True):
    candidate = dict(qa.candidate)
    reference = f"https://github.com/{qa.repository}/pull/{qa.pr_number}/commits/{qa.head_sha}"
    candidate["evidence_refs"] = [reference]
    signed = signed_override or _sign({
        "schema_version": qa_outcome_schema_version(), "assignment_id": qa.assignment_id,
        "repository": qa.repository, "issue_number": qa.issue_number,
        "pr_number": qa.pr_number, "head_sha": qa.head_sha,
        "event_id": qa.event_id, "qa_workflow_id": 123,
        "qa_run_id": 456, "qa_run_attempt": 1, "qa_job_id": 789,
        "candidate": candidate, "verdict": qa.qa_verdict,
    }, QA_KEY)
    run = {"id": 456, "workflow_id": 123, "run_attempt": 1, "head_sha": qa.head_sha,
           "repository": {"full_name": qa.repository},
           "head_repository": {"full_name": qa.repository},
           "status": "completed", "conclusion": "success"}
    job = {"id": 789, "run_id": 456, "head_sha": qa.head_sha,
           "name": "Independent QA", "status": "completed",
           "conclusion": "success" if job_ok else "failure"}
    authorized = {
        "assignment_id": qa.assignment_id, "repository": qa.repository,
        "issue_number": qa.issue_number, "pr_number": qa.pr_number,
        "head_sha": qa.head_sha,
    }
    return AuthenticatedQAOutcomeReader(
        read_signed_record=lambda _: deepcopy(signed),
        read_run=lambda _: deepcopy(run),
        read_job=lambda _: deepcopy(job),
        read_current_head=lambda _: key.head_sha if live_head is None else live_head,
        read_authorized_task=lambda _: deepcopy(authorized),
        read_live_linked_issue=lambda _: key.issue_number,
        qa_key=QA_KEY, trusted_workflow_id=123,
        trusted_job_name="Independent QA", expected_repository=key.repository,
    )


def _case():
    advice, guardrail = "Prove the next dispatch.", "Do not confuse modeled Stop with native Coder."
    guidance = ResolvedGuidance("LL-82", REVISION, advice, guardrail,
                                guidance_digest("LL-82", REVISION, advice, guardrail))
    key = CanaryBinding(
        repository="Blummer92/agent-os", issue_number=4338, pr_number=4342,
        head_sha="a" * 40, attempt_id="coder-run-1", lesson_id="LL-82",
        source_revision=REVISION, guidance_sha256=guidance.digest,
        source_url_sha256=_sha("https://www.notion.so/not-a-real-page"),
    )
    source = _witness(
        key, "coder-original-notion-read", CODER_KEY,
        run_id="coder-run-1", read_event_id="notion-read-1",
        source="notion-original-page", source_content_sha256=_sha("offline-fixture"),
        content_consumed=True,
    )
    prompt = compose_context(HOST, TASK, (guidance,))
    identity = guidance_identity_sha256([(guidance.lesson_id, guidance.source_revision, guidance.digest)])
    claim = {
        "event": "advisory-guidance-composed", "lesson_count": 1,
        "context_sha256": _sha(prompt), "guidance_identity_sha256": identity,
        "selection_provenance": "verified",
    }
    provider = _witness(
        key, "provider-received", PROVIDER_KEY, run_id="coder-run-1",
        provider_event_id="provider-call-1", context_sha256=_sha(prompt),
        guidance_identity_sha256=identity,
    )
    application = {
        "attempt_id": key.attempt_id, "run_id": "coder-run-1",
        "lesson_id": key.lesson_id, "source_revision": key.source_revision,
        "guidance_sha256": key.guidance_sha256,
        "pre_decision_sha256": _sha("before"), "post_decision_sha256": _sha("after"),
        "changed_code_ref": f"https://github.com/{key.repository}/pull/{key.pr_number}/commits/{key.head_sha}",
        "reason_code": "guardrail-changed-test",
    }
    qa = VerifiedEngineeringOutcome(
        assignment_id=key.attempt_id, repository=key.repository,
        issue_number=key.issue_number, pr_number=key.pr_number,
        head_sha=key.head_sha, event_id="independent-qa-1",
        candidate={"lesson_application": application},
        qa_verdict="pass", qa_evidence_id="qa-run:456.1:789",
    )
    host = _witness(
        key, "native-coder-dispatch", HOST_KEY,
        run_id="coder-run-1", session_id="session-1",
        classification_event_id="classify-1", dispatch_event_id="dispatch-2",
        classification_seq=1, dispatch_seq=2,
        next_action="Continue bounded parent task", user_turns_between=0,
        terminal_control_verified=True, blocked_control_verified=True,
        host_product="chatgpt-coder",
    )
    kwargs = {
        "source_read_record": source, "coder_witness_key": CODER_KEY,
        "provider_claim": claim, "provider_received": [prompt],
        "provider_delivery_record": provider, "provider_witness_key": PROVIDER_KEY,
        "selected_guidance": (guidance,), "qa_reader": _qa_reader(key, qa),
        "qa_assignment_id": key.attempt_id,
        "host_dispatch_record": host, "native_host_key": HOST_KEY,
    }
    return key, kwargs, qa


def _assess(modify=None):
    key, kwargs, qa = _case()
    if modify:
        modify(key, kwargs, qa)
    return assess_coder_canary(key, **kwargs)


def test_no_evidence_blocks_all_four_boundaries():
    key, _, _ = _case()
    got = assess_coder_canary(key)
    assert got["verdict"] == "blocked"
    assert all(got[k] == "not-verified" for k in (
        "coder_original_source_read", "provider_guidance_delivery",
        "independent_lesson_application", "native_coder_continuation",
    ))
    assert got["merge_authorized"] is False
    assert got["execution_authorized"] is False
    assert got["causality_inferred"] is False


def test_synthetic_four_witness_contract_is_satisfiable_without_merge_authority():
    got = _assess()
    assert got["verdict"] == "evidence-complete"
    assert all(got[k] == "verified" for k in (
        "coder_original_source_read", "provider_guidance_delivery",
        "independent_lesson_application", "native_coder_continuation",
    ))
    assert got["merge_authorized"] is False
    assert got["causality_inferred"] is False


@pytest.mark.parametrize("field,other", [
    ("repository", "Blummer92/wrong"), ("issue_number", 4340),
    ("pr_number", 4339), ("head_sha", "b" * 40),
    ("attempt_id", "wrong-run"), ("lesson_id", "LL-81"),
    ("source_revision", "old-revision"), ("guidance_sha256", "b" * 64),
    ("source_url_sha256", "b" * 64),
])
def test_mutated_signed_source_identity_without_original_mac_is_rejected(field, other):
    def change(key, kw, qa):
        kw["source_read_record"]["payload"][field] = other
    got = _assess(change)
    assert got["coder_original_source_read"] == "not-verified"
    assert got["independent_lesson_application"] == "not-verified"
    assert got["verdict"] == "blocked"


@pytest.mark.parametrize("field,value", [
    ("content_consumed", False), ("source", "github-card"),
    ("source_content_sha256", "invalid"), ("run_id", ""),
])
def test_invalid_even_resigned_original_page_read_is_not_accepted(field, value):
    def change(key, kw, qa):
        raw = dict(kw["source_read_record"]["payload"])
        raw[field] = value
        kw["source_read_record"] = _sign(raw, CODER_KEY)
    assert _assess(change)["coder_original_source_read"] == "not-verified"


@pytest.mark.parametrize("field,value", [
    ("run_id", "unrelated-run"), ("provider_event_id", ""),
    ("context_sha256", "b" * 64), ("guidance_identity_sha256", "b" * 64),
])
def test_signed_provider_receipt_must_be_run_and_guidance_bound(field, value):
    def change(key, kw, qa):
        raw = dict(kw["provider_delivery_record"]["payload"])
        raw[field] = value
        kw["provider_delivery_record"] = _sign(raw, PROVIDER_KEY)
    assert _assess(change)["provider_guidance_delivery"] == "not-verified"


@pytest.mark.parametrize("failure", [
    "no-provider-witness", "forged-mac", "missing-provider-log",
    "wrong-provider-prompt", "replayed-prompt", "changed-claim",
    "altered-guidance", "reused-signing-secret",
])
def test_delivery_requires_actual_independent_receipt(failure):
    def change(key, kw, qa):
        if failure == "no-provider-witness":
            kw["provider_delivery_record"] = None
        elif failure == "forged-mac":
            kw["provider_delivery_record"]["mac"] = "0" * 64
        elif failure == "missing-provider-log":
            kw["provider_received"] = []
        elif failure == "wrong-provider-prompt":
            kw["provider_received"] = ["unrelated"]
        elif failure == "replayed-prompt":
            kw["provider_received"] *= 2
        elif failure == "changed-claim":
            kw["provider_claim"]["context_sha256"] = "b" * 64
        elif failure == "altered-guidance":
            kw["selected_guidance"] = (replace(kw["selected_guidance"][0], guardrail="altered"),)
        else:
            kw["provider_witness_key"] = CODER_KEY
    assert _assess(change)["provider_guidance_delivery"] == "not-verified"


@pytest.mark.parametrize("failure", [
    "missing-qa", "bad-qa-head", "qa-job-failed", "wrong-assignment",
    "qa-fail", "wrong-pr", "wrong-head", "wrong-lesson", "wrong-revision",
    "wrong-digest", "unchanged-decision", "wrong-run", "wrong-reason",
    "wrong-code-link",
])
def test_authenticated_application_requires_exact_provenance_and_changed_decision(failure):
    def change(key, kw, qa):
        if failure == "missing-qa":
            kw["qa_reader"] = None
            return
        if failure == "bad-qa-head":
            kw["qa_reader"] = _qa_reader(key, qa, live_head="b" * 40)
            return
        if failure == "qa-job-failed":
            kw["qa_reader"] = _qa_reader(key, qa, job_ok=False)
            return
        if failure == "wrong-assignment":
            kw["qa_assignment_id"] = "other-run"
            return
        if failure == "qa-fail":
            kw["qa_reader"] = _qa_reader(key, replace(qa, qa_verdict="fail"))
            return
        if failure == "wrong-pr":
            kw["qa_reader"] = _qa_reader(key, replace(qa, pr_number=4339))
            return
        if failure == "wrong-head":
            kw["qa_reader"] = _qa_reader(key, replace(qa, head_sha="b" * 40))
            return
        candidate = deepcopy(qa.candidate)
        field, value = {
            "wrong-lesson": ("lesson_id", "LL-81"),
            "wrong-revision": ("source_revision", "old"),
            "wrong-digest": ("guidance_sha256", "b" * 64),
            "unchanged-decision": ("post_decision_sha256", _sha("before")),
            "wrong-run": ("run_id", "other-run"),
            "wrong-reason": ("reason_code", "applied"),
            "wrong-code-link": ("changed_code_ref", "https://example.invalid"),
        }[failure]
        candidate["lesson_application"][field] = value
        kw["qa_reader"] = _qa_reader(key, replace(qa, candidate=candidate))
    assert _assess(change)["independent_lesson_application"] == "not-verified"


@pytest.mark.parametrize("field,value", [
    ("host_product", "claude-stop-hook"), ("user_turns_between", 1),
    ("user_turns_between", True), ("terminal_control_verified", False),
    ("blocked_control_verified", False), ("classification_seq", 2),
    ("dispatch_seq", 1), ("next_action", ""), ("session_id", ""),
    ("run_id", "other-run"), ("classification_event_id", "dispatch-2"),
])
def test_authenticated_native_continuation_requires_real_host_order_and_controls(field, value):
    def change(key, kw, qa):
        raw = dict(kw["host_dispatch_record"]["payload"])
        raw[field] = value
        kw["host_dispatch_record"] = _sign(raw, HOST_KEY)
    assert _assess(change)["native_coder_continuation"] == "not-verified"


def test_host_claim_without_valid_mac_does_not_count():
    def change(key, kw, qa):
        kw["host_dispatch_record"]["mac"] = "0" * 64
    assert _assess(change)["native_coder_continuation"] == "not-verified"


@pytest.mark.parametrize("bad", ["a" * 39, "A" * 40, "not-a-sha"])
def test_head_id_requires_exact_lowercase_sha(bad):
    key, _, _ = _case()
    with pytest.raises(ValueError, match="invalid-ckr6-coder-canary-binding"):
        replace(key, head_sha=bad)
