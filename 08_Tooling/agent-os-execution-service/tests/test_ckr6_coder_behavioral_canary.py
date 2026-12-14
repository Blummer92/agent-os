"""Synthetic contract tests: never a claim about real Coder/Notion/provider access.

No test here produces a live Coder receipt. Private issuer keys, independent
provider observations, and native ChatGPT dispatch telemetry must be supplied
by an external protected host before #4338 can reach behavioral acceptance.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import hmac
import json

import pytest

from agent_os_execution_service.ckr6_coder_behavioral_canary import (
    CanaryBinding, assess_coder_canary,
)
from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome
from agent_os_execution_service.ckr_guidance_delivery import (
    ResolvedGuidance, compose_context, guidance_identity_sha256,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest

CODER_KEY = b"c" * 32
HOST_KEY = b"h" * 32
REVISION = "2026-12-11T04:19:00Z"
HOST = "Follow the authenticated issue and repository policies."
TASK = "Write the smallest behavioral regression."


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fixture():
    guidance = ResolvedGuidance(
        "LL-82", REVISION, "Prove the next dispatch.",
        "Do not equate a Stop-hook test with a native host event.",
        guidance_digest(
            "LL-82", REVISION, "Prove the next dispatch.",
            "Do not equate a Stop-hook test with a native host event.",
        ),
    )
    key = CanaryBinding(
        repository="Blummer92/agent-os", issue_number=4338, pr_number=4342,
        head_sha="a" * 40, attempt_id="coder-4338-1", lesson_id="LL-82",
        source_revision=REVISION, guidance_sha256=guidance.digest,
        source_url_sha256=_sha("https://www.notion.so/fake-reference-id"),
    )
    return key, guidance


def _signed(key: CanaryBinding, kind: str, secret: bytes, **extra):
    payload = {
        "schema_version": "agent-os-ckr6-coder-canary:v1",
        "kind": kind, **key.identity(), **extra,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return {"payload": payload, "mac": hmac.new(secret, raw, hashlib.sha256).hexdigest()}


def _observations():
    key, guidance = _fixture()
    read = _signed(
        key, "coder-original-notion-read", CODER_KEY,
        run_id="coder-run-1", read_event_id="read-1",
        source="notion-original-page", source_content_sha256=_sha("private-page-fixture"),
        content_consumed=True,
    )
    prompt = compose_context(HOST, TASK, (guidance,))
    claim = {
        "event": "advisory-guidance-composed",
        "lesson_count": 1, "context_sha256": _sha(prompt),
        "guidance_identity_sha256": guidance_identity_sha256([
            ("LL-82", REVISION, guidance.digest),
        ]),
        "selection_provenance": "verified",
    }
    qa = VerifiedEngineeringOutcome(
        assignment_id="coder-4338-1", repository=key.repository,
        issue_number=key.issue_number, pr_number=key.pr_number,
        head_sha=key.head_sha, event_id="qa-1",
        candidate={
            "lesson_application": {
                "attempt_id": key.attempt_id, "run_id": "coder-run-1",
                "lesson_id": key.lesson_id, "source_revision": key.source_revision,
                "guidance_sha256": key.guidance_sha256,
                "pre_decision_sha256": _sha("before"), "post_decision_sha256": _sha("after"),
                "changed_code_ref": (
                    f"https://github.com/{key.repository}/pull/{key.pr_number}/commits/{key.head_sha}"
                ),
                "reason_code": "guardrail-changed-test",
            },
        },
        qa_verdict="pass", qa_evidence_id="qa-run:100.1:200",
    )
    native = _signed(
        key, "native-coder-dispatch", HOST_KEY, run_id="coder-run-1",
        session_id="session-1", classification_event_id="classify-1",
        dispatch_event_id="dispatch-2", classification_seq=1, dispatch_seq=2,
        next_action="Execute bounded parent task continuation",
        user_turns_between=0, terminal_control_verified=True,
        blocked_control_verified=True,
    )
    return key, {
        "source_read_record": read, "coder_witness_key": CODER_KEY,
        "provider_claim": claim, "provider_received": [prompt],
        "selected_guidance": (guidance,), "authenticated_qa": qa,
        "host_dispatch_record": native, "native_host_key": HOST_KEY,
    }


def _assess(change=None):
    key, kwargs = _observations()
    if change:
        key, kwargs = change(key, kwargs)
    return assess_coder_canary(key, **kwargs)


def test_no_live_evidence_is_a_block_not_a_pass():
    key, _ = _fixture()
    got = assess_coder_canary(key)
    assert got["verdict"] == "blocked"
    assert [got[part] for part in (
        "coder_original_source_read", "provider_guidance_delivery",
        "independent_lesson_application", "native_coder_continuation",
    )] == ["not-verified"] * 4
    assert got["merge_authorized"] is False
    assert got["execution_authorized"] is False
    assert got["causality_inferred"] is False


def test_synthetic_complete_fixture_exercises_only_verifier_contract():
    got = _assess()
    assert got["verdict"] == "evidence-complete"
    assert got["merge_authorized"] is False
    assert got["execution_authorized"] is False
    assert got["causality_inferred"] is False


@pytest.mark.parametrize("field", [
    "repository", "issue_number", "pr_number", "head_sha", "attempt_id",
    "lesson_id", "source_revision", "guidance_sha256", "source_url_sha256",
])
def test_signed_witnesses_cannot_cross_identity_or_head(field):
    def change(key, kwargs):
        values = {"issue_number": 4340, "pr_number": 4339,
                  "head_sha": "b" * 40, "repository": "Blummer92/other",
                  "attempt_id": "another", "lesson_id": "LL-83",
                  "source_revision": "2026-12-12T00:00:00Z",
                  "guidance_sha256": "b" * 64, "source_url_sha256": "a" * 64}
        kwargs["source_read_record"]["payload"][field] = values[field]
        return key, kwargs
    got = _assess(change)
    assert got["coder_original_source_read"] == "not-verified"
    assert got["independent_lesson_application"] == "not-verified"
    assert got["verdict"] == "blocked"


@pytest.mark.parametrize("kind,field,value", [
    ("source_read_record", "content_consumed", False),
    ("source_read_record", "source", "github-card"),
    ("source_read_record", "source_content_sha256", "invalid"),
    ("source_read_record", "run_id", ""),
    ("host_dispatch_record", "user_turns_between", 1),
    ("host_dispatch_record", "user_turns_between", True),
    ("host_dispatch_record", "terminal_control_verified", False),
    ("host_dispatch_record", "blocked_control_verified", False),
    ("host_dispatch_record", "dispatch_seq", 1),
    ("host_dispatch_record", "next_action", ""),
    ("host_dispatch_record", "session_id", ""),
])
def test_claim_changes_without_new_host_signature_are_rejected(kind, field, value):
    def change(key, kwargs):
        kwargs[kind]["payload"][field] = value
        return key, kwargs
    assert _assess(change)["verdict"] == "blocked"


@pytest.mark.parametrize("field,value", [
    ("content_consumed", False), ("source", "github-card"),
    ("source_content_sha256", "not-a-hash"), ("read_event_id", ""),
])
def test_even_newly_signed_invalid_read_witness_is_rejected(field, value):
    def change(key, kwargs):
        record = dict(kwargs["source_read_record"]["payload"])
        record[field] = value
        kwargs["source_read_record"] = _signed(
            key, "coder-original-notion-read", CODER_KEY,
            **{k: v for k, v in record.items()
               if k not in key.identity() and k not in ("kind", "schema_version")},
        )
        return key, kwargs
    assert _assess(change)["coder_original_source_read"] == "not-verified"


@pytest.mark.parametrize("field,value", [
    ("user_turns_between", 1), ("terminal_control_verified", False),
    ("blocked_control_verified", False), ("dispatch_seq", 1),
    ("next_action", ""), ("run_id", "some-other-coder-run"),
])
def test_even_signed_wrong_native_event_is_rejected(field, value):
    def change(key, kwargs):
        record = dict(kwargs["host_dispatch_record"]["payload"])
        record[field] = value
        kwargs["host_dispatch_record"] = _signed(
            key, "native-coder-dispatch", HOST_KEY,
            **{k: v for k, v in record.items()
               if k not in key.identity() and k not in ("kind", "schema_version")},
        )
        return key, kwargs
    assert _assess(change)["native_coder_continuation"] == "not-verified"


@pytest.mark.parametrize("tamper", [
    "no-provider-log", "other-prompt", "duplicate-prompt", "wrong-claim",
    "altered-guidance",
])
def test_provider_delivery_requires_independent_observation(tamper):
    def change(key, kwargs):
        if tamper == "no-provider-log":
            kwargs["provider_received"] = []
        elif tamper == "other-prompt":
            kwargs["provider_received"] = ["unrelated"]
        elif tamper == "duplicate-prompt":
            kwargs["provider_received"] *= 2
        elif tamper == "wrong-claim":
            kwargs["provider_claim"]["context_sha256"] = "0" * 64
        elif tamper == "altered-guidance":
            kwargs["selected_guidance"] = (replace(kwargs["selected_guidance"][0], guardrail="changed"),)
        return key, kwargs
    assert _assess(change)["provider_guidance_delivery"] == "not-verified"


@pytest.mark.parametrize("tamper", [
    "missing-qa", "qa-fail", "wrong-pr", "wrong-head", "wrong-attempt",
    "wrong-lesson", "wrong-revision", "wrong-digest", "no-decision-change",
    "wrong-run", "unrecognized-reason", "wrong-code-reference",
])
def test_application_requires_independent_qa_bound_to_actual_changed_decision(tamper):
    def change(key, kwargs):
        qa = kwargs["authenticated_qa"]
        candidate = {"lesson_application": dict(qa.candidate["lesson_application"])}
        if tamper == "missing-qa":
            kwargs["authenticated_qa"] = None
            return key, kwargs
        if tamper == "qa-fail":
            kwargs["authenticated_qa"] = replace(qa, qa_verdict="fail")
            return key, kwargs
        if tamper == "wrong-pr":
            kwargs["authenticated_qa"] = replace(qa, pr_number=4339)
            return key, kwargs
        if tamper == "wrong-head":
            kwargs["authenticated_qa"] = replace(qa, head_sha="b" * 40)
            return key, kwargs
        values = {
            "wrong-attempt": ("attempt_id", "another"),
            "wrong-lesson": ("lesson_id", "LL-83"),
            "wrong-revision": ("source_revision", "old"),
            "wrong-digest": ("guidance_sha256", "b" * 64),
            "no-decision-change": ("post_decision_sha256", _sha("before")),
            "wrong-run": ("run_id", "other-run"),
            "unrecognized-reason": ("reason_code", "applied"),
            "wrong-code-reference": ("changed_code_ref", "https://example.com"),
        }
        name, value = values[tamper]
        candidate["lesson_application"][name] = value
        kwargs["authenticated_qa"] = replace(qa, candidate=candidate)
        return key, kwargs
    assert _assess(change)["independent_lesson_application"] == "not-verified"


def test_no_unsigned_pr_comment_can_masquerade_as_coder_read():
    def change(key, kwargs):
        kwargs["source_read_record"] = {
            "payload": kwargs["source_read_record"]["payload"],
            "mac": "0" * 64,
        }
        return key, kwargs
    assert _assess(change)["coder_original_source_read"] == "not-verified"


def test_untrusted_coder_or_host_key_cannot_verify_signature():
    def change(key, kwargs):
        kwargs["coder_witness_key"] = b"untrusted" * 8
        kwargs["native_host_key"] = b"untrusted" * 8
        return key, kwargs
    got = _assess(change)
    assert got["coder_original_source_read"] == "not-verified"
    assert got["native_coder_continuation"] == "not-verified"


@pytest.mark.parametrize("bad", ["a" * 39, "A" * 40, "not-a-sha"])
def test_binding_rejects_malformed_head(bad):
    key, _ = _fixture()
    with pytest.raises(ValueError, match="invalid-ckr6-coder-canary-binding"):
        replace(key, head_sha=bad)
