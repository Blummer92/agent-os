"""Fail-closed *assessment* of a CKR6 -> Coder behavioral canary (#4338/#4340).

This is not a launcher, Notion client, QA issuer, or native-host dispatcher.
The protected host must supply independently acquired, private observations:
- an HMAC-authenticated Coder-side original-Notion-page read witness;
- a provider-side prompt observation, checked by the existing guidance verifier;
- a result from the existing AuthenticatedQAOutcomeReader;
- an HMAC-authenticated *native* host dispatch witness.

No GitHub result card, synthetic Stop-hook test, or completed CI job may
substitute for those observations. This module never records lesson text.
An "evidence-complete" return is a contract assessment, not proof that any
given public GitHub workflow performed a live ChatGPT/Coder invocation.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import re
from typing import Any, Mapping, Sequence

from .ckr_guidance_delivery import (ResolvedGuidance, guidance_identity_sha256, verify_guidance_delivery)
from .ckr6_production.qa_attestation import AuthenticatedQAOutcomeReader
from .ckr6_model_gateway.contract import canonical_json
from .ckr6_production.learning import VerifiedEngineeringOutcome

_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")
_NONEMPTY = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_SCHEMA = "agent-os-ckr6-coder-canary:v1"
_APPLICATION_CODES = frozenset({
    "guardrail-changed-test",
    "guardrail-changed-implementation",
    "next-time-changed-test",
    "next-time-changed-implementation",
})
_SOURCE_FIELDS = frozenset({
    "run_id", "read_event_id", "source", "source_content_sha256",
    "content_consumed",
})
_PROVIDER_FIELDS = frozenset({
    "run_id", "provider_event_id", "context_sha256", "guidance_identity_sha256",
})
_HOST_FIELDS = frozenset({
    "run_id", "session_id", "classification_event_id", "dispatch_event_id",
    "classification_seq", "dispatch_seq", "next_action", "user_turns_between",
    "terminal_control_verified", "blocked_control_verified", "host_product",
})


def _hex64(value: object) -> bool:
    return type(value) is str and _SHA64.fullmatch(value) is not None


def _event_id(value: object) -> bool:
    return type(value) is str and _NONEMPTY.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class CanaryBinding:
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    attempt_id: str
    lesson_id: str
    source_revision: str
    guidance_sha256: str
    source_url_sha256: str

    def __post_init__(self) -> None:
        if (type(self.repository) is not str or _REPOSITORY.fullmatch(self.repository) is None
                or type(self.issue_number) is not int or self.issue_number < 1
                or type(self.pr_number) is not int or self.pr_number < 1
                or type(self.head_sha) is not str or _SHA40.fullmatch(self.head_sha) is None
                or not _event_id(self.attempt_id) or not _event_id(self.lesson_id)
                or type(self.source_revision) is not str or not self.source_revision
                or not _hex64(self.guidance_sha256) or not _hex64(self.source_url_sha256)):
            raise ValueError("invalid-ckr6-coder-canary-binding")

    def identity(self) -> dict[str, object]:
        return {
            "repository": self.repository,
            "issue_number": self.issue_number,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "attempt_id": self.attempt_id,
            "lesson_id": self.lesson_id,
            "source_revision": self.source_revision,
            "guidance_sha256": self.guidance_sha256,
            "source_url_sha256": self.source_url_sha256,
        }


def _authenticated(
    record: object, secret: object, binding: CanaryBinding,
    kind: str, additional_fields: frozenset[str],
) -> Mapping[str, Any] | None:
    """Only protected host signatures on exact, bounded identity may attest events.

    Keys MUST originate from distinct trusted issuers outside the PR checkout.
    A digest, GitHub comment, link, or caller-authored fixture is not an issuer.
    """
    if (type(secret) is not bytes or len(secret) < 32
            or type(record) is not dict or set(record) != {"payload", "mac"}
            or type(record["payload"]) is not dict or not _hex64(record["mac"])):
        return None
    payload = record["payload"]
    expected = {"schema_version": _SCHEMA, "kind": kind, **binding.identity()}
    if set(payload) != set(expected) | additional_fields:
        return None
    if any(type(payload.get(k)) is not type(v) or payload[k] != v for k, v in expected.items()):
        return None
    try:
        raw = canonical_json(payload).encode("utf-8")
        if len(raw) > 8192:
            return None
        mac = hmac.new(secret, raw, hashlib.sha256).hexdigest()
        return payload if hmac.compare_digest(mac, record["mac"]) else None
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def _source_read(record: object, secret: object, key: CanaryBinding) -> Mapping[str, Any] | None:
    observed = _authenticated(record, secret, key, "coder-original-notion-read", _SOURCE_FIELDS)
    if (observed is None or observed.get("source") != "notion-original-page"
            or observed.get("content_consumed") is not True
            or not _hex64(observed.get("source_content_sha256"))
            or not _event_id(observed.get("run_id"))
            or not _event_id(observed.get("read_event_id"))):
        return None
    return observed


def _application(
    key: CanaryBinding, reader: object, assignment_id: object,
    source: Mapping[str, Any] | None,
) -> bool:
    # A worker-constructed VerifiedEngineeringOutcome is not an attestation.
    # Invoke the protected authenticated reader here so signatures and the live
    # exact-head independent run/job are verified on *every* assessment.
    if (source is None or type(reader) is not AuthenticatedQAOutcomeReader
            or not _event_id(assignment_id) or assignment_id != key.attempt_id):
        return False
    try:
        outcome = reader(assignment_id)
    except Exception:
        return False
    if (type(outcome) is not VerifiedEngineeringOutcome
            or outcome.assignment_id != assignment_id
            or outcome.repository != key.repository
            or outcome.issue_number != key.issue_number
            or outcome.pr_number != key.pr_number
            or outcome.head_sha != key.head_sha
            or outcome.qa_verdict != "pass"
            or type(outcome.qa_evidence_id) is not str
            or not outcome.qa_evidence_id.startswith("qa-run:")
            or type(outcome.candidate) is not dict):
        return False
    lesson_use = outcome.candidate.get("lesson_application")
    if type(lesson_use) is not dict or set(lesson_use) != {
        "attempt_id", "run_id", "lesson_id", "source_revision", "guidance_sha256",
        "pre_decision_sha256", "post_decision_sha256", "changed_code_ref", "reason_code",
    }:
        return False
    if (lesson_use["attempt_id"] != key.attempt_id
            or lesson_use["run_id"] != source["run_id"]
            or lesson_use["lesson_id"] != key.lesson_id
            or lesson_use["source_revision"] != key.source_revision
            or lesson_use["guidance_sha256"] != key.guidance_sha256
            or not _hex64(lesson_use["pre_decision_sha256"])
            or not _hex64(lesson_use["post_decision_sha256"])
            or lesson_use["pre_decision_sha256"] == lesson_use["post_decision_sha256"]
            or type(lesson_use["reason_code"]) is not str
            or lesson_use["reason_code"] not in _APPLICATION_CODES):
        return False
    return lesson_use["changed_code_ref"] == (
        f"https://github.com/{key.repository}/pull/{key.pr_number}/commits/{key.head_sha}"
    )


def _provider_delivery(
    record: object, secret: object, key: CanaryBinding,
    source: Mapping[str, Any] | None, claim: object,
    received: object, guidance: Sequence[ResolvedGuidance],
) -> bool:
    if source is None:
        return False
    observed = _authenticated(record, secret, key, "provider-received", _PROVIDER_FIELDS)
    if (observed is None or observed.get("run_id") != source["run_id"]
            or not _event_id(observed.get("provider_event_id"))
            or not _hex64(observed.get("context_sha256"))
            or not _hex64(observed.get("guidance_identity_sha256"))
            or type(claim) is not dict
            or observed["context_sha256"] != claim.get("context_sha256")):
        return False
    selected = guidance_identity_sha256(
        [(g.lesson_id, g.source_revision, g.digest) for g in guidance]
    )
    return (observed["guidance_identity_sha256"] == selected
            and verify_guidance_delivery(claim, received, guidance) is None)


def _native_continuation(
    record: object, secret: object, key: CanaryBinding, source: Mapping[str, Any] | None,
) -> bool:
    observed = _authenticated(record, secret, key, "native-coder-dispatch", _HOST_FIELDS)
    if observed is None or source is None:
        return False
    return (
        observed.get("host_product") == "chatgpt-coder"
        and _event_id(observed.get("run_id"))
        and (source is None or observed["run_id"] == source["run_id"])
        and _event_id(observed.get("session_id"))
        and _event_id(observed.get("classification_event_id"))
        and _event_id(observed.get("dispatch_event_id"))
        and observed["classification_event_id"] != observed["dispatch_event_id"]
        and type(observed.get("classification_seq")) is int
        and type(observed.get("dispatch_seq")) is int
        and 0 < observed["classification_seq"] < observed["dispatch_seq"]
        and type(observed.get("next_action")) is str
        and bool(observed["next_action"].strip())
        and observed.get("user_turns_between") == 0
        and type(observed.get("user_turns_between")) is int
        and observed.get("terminal_control_verified") is True
        and observed.get("blocked_control_verified") is True
    )


def assess_coder_canary(
    key: CanaryBinding, *, source_read_record: object = None,
    coder_witness_key: object = None, provider_claim: object = None,
    provider_received: object = None, provider_delivery_record: object = None,
    provider_witness_key: object = None,
    selected_guidance: Sequence[ResolvedGuidance] = (),
    qa_reader: AuthenticatedQAOutcomeReader | None = None,
    qa_assignment_id: str | None = None,
    host_dispatch_record: object = None, native_host_key: object = None,
) -> dict[str, object]:
    """Produce a text-free, non-authorizing, four-boundary acceptance assessment.

    Pass only an AuthenticatedQAOutcomeReader installed by the protected host.
    Provider observations must be signed by the independent receiving boundary,
    never generated from the gateway composition claim. The host witness must
    be signed by actual ChatGPT Coder, not the Claude Stop fixture. Private
    signer keys must come from independent protected issuers.
    """
    if type(key) is not CanaryBinding:
        raise TypeError("canary-binding-required")
    source = _source_read(source_read_record, coder_witness_key, key)
    valid_guidance = (
        type(selected_guidance) in (tuple, list)
        and len(selected_guidance) == 1
        and type(selected_guidance[0]) is ResolvedGuidance
        and (selected_guidance[0].lesson_id, selected_guidance[0].source_revision,
             selected_guidance[0].digest) == (
                 key.lesson_id, key.source_revision, key.guidance_sha256)
    )
    witness_keys_distinct = (
        type(coder_witness_key) is bytes
        and type(provider_witness_key) is bytes
        and type(native_host_key) is bytes
        and len({coder_witness_key, provider_witness_key, native_host_key}) == 3
    )
    delivered = bool(valid_guidance and witness_keys_distinct and _provider_delivery(
        provider_delivery_record, provider_witness_key, key, source,
        provider_claim, provider_received, selected_guidance,
    ))
    applied = _application(key, qa_reader, qa_assignment_id, source)
    continued = bool(witness_keys_distinct and _native_continuation(
        host_dispatch_record, native_host_key, key, source,
    ))
    states = {
        "coder_original_source_read": "verified" if source is not None else "not-verified",
        "provider_guidance_delivery": "verified" if delivered else "not-verified",
        "independent_lesson_application": "verified" if applied else "not-verified",
        "native_coder_continuation": "verified" if continued else "not-verified",
    }
    return {
        "schema_version": _SCHEMA,
        "repository": key.repository,
        "issue_number": key.issue_number,
        "pr_number": key.pr_number,
        "head_sha": key.head_sha,
        "attempt_id": key.attempt_id,
        **states,
        "verdict": "evidence-complete" if all(x == "verified" for x in states.values()) else "blocked",
        "merge_authorized": False,
        "execution_authorized": False,
        "causality_inferred": False,
    }
