"""Finite GitHub issue-comment bridge to the existing CKR6 owners (#2851).

The transport owns only low-trust envelope validation and bounded result
projection. CKR2/CKR6 materiality, lesson selection, failed-repair semantics,
and Notion reads remain with their existing owners.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, TypedDict, cast

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_preflight import RepairContext, plan_lesson_preflight
from agent_memory_context_manager.lesson_activation_bridge import _AREA_ECOSYSTEM, _LEARNING_TYPE_CAPABILITY
from agent_memory_context_manager.lesson_retrieval_orchestrator import is_complete_assessment_not_needed

from .ckr6_github_reader import (
    ALLOWED_REPOSITORY as GITHUB_REPOSITORY,
    GitHubIssueCommentReader,
    _MAX_RESPONSE_BYTES,
)
from .issue_start_lesson_preflight import (
    activate_issue_start_lesson_preflight,
    resolve_issue_start_materiality,
)
from .lesson_learning_loop import capture_lesson_candidate, propose_lesson_refinement
from .lesson_reader_composition import (
    LessonReadRouteResolution, bind_existing_lesson_catalogue, resolve_lesson_read_route,
)
from .mcp_facade import activate_agent_os_failed_repair

COMMAND_PREFIX = "/agent-os ckr6 "
MAX_COMMENT_BYTES = 16 * 1024
MAX_HINTS = 20
MAX_TEXT = 512
# #3418: lesson-candidate (CKR5 capture) and lesson-refinement (CKR7) reuse
# this ingress. Both return authority-false proposals; neither writes Notion.
OPERATIONS = frozenset({"issue-start", "failed-repair", "lesson-candidate", "lesson-refinement"})
LEARNING_OPERATIONS = {"lesson-candidate": "candidate", "lesson-refinement": "refinement"}
# Marker for the bounded CKR6 result comment posted back to the issue (#2851).
# The marker is an HTML comment (invisible in rendered view) and deliberately
# does NOT start with COMMAND_PREFIX, so the postback can never retrigger the
# ingress workflow.
CKR6_RESULT_MARKER = "<!-- agent-os-ckr6-result:v1 -->"
MAX_RESULT_COMMENT_BYTES = 16 * 1024
# Exact result-envelope fields the postback transport may carry. The CKR6
# projection stays fixed; transport metadata is added only at serialization.
RESULT_FIELDS = frozenset({
    "operation",
    "repository",
    "issue_number",
    "status",
    "retry_reentry_outcome",
    "lesson_disposition",
    "reason_codes",
    "selected_lesson_ids",
    "selected_lessons",
    "materiality_source",
    "lesson_proposal",
    "revision_proposal",
    "canonical_github_refs",
    "rejected_candidate_provenance",
    "handoff_projection",
    "substantial_hypothesis_admissible",
    "mutation_admissible",
    "blocking_attempt_id",
    # R07: a failed-repair result names the exact attempt it was produced
    # for, so a consumer can reject a result recorded for an earlier
    # attempt. Issue-start and learning results carry no attempt_id.
    "attempt_id",
    "execution_authorized",
    "github_writes_authorized",
    "merge_authorized",
    "closure_authorized",
    "side_effects_performed",
    "notion_read_performed",
    "retrieval_required",
    "recommended_escalation",
})
COMMON_FIELDS = frozenset({
    "operation", "repository", "issue_number", "task_reference",
    "ecosystem_hints", "language_hints", "library_hints",
    "capability_keywords", "target_path_hints", "canonical_rule_refs",
    "known_knowledge_refs", "specialized_knowledge_required",
})
FAILED_REPAIR_FIELDS = frozenset({
    "attempt_id", "failed_hypothesis", "result_summary", "repair_context",
})


@dataclass(frozen=True, slots=True)
class Ckr6Envelope:
    operation: str
    repository: str
    issue_number: int
    task_reference: str
    ecosystem_hints: tuple[str, ...] = ()
    language_hints: tuple[str, ...] = ()
    library_hints: tuple[str, ...] = ()
    capability_keywords: tuple[str, ...] = ()
    target_path_hints: tuple[str, ...] = ()
    canonical_rule_refs: tuple[str, ...] = ()
    known_knowledge_refs: tuple[str, ...] = ()
    specialized_knowledge_required: bool | None = None
    attempt_id: str | None = None
    failed_hypothesis: str | None = None
    result_summary: str | None = None
    repair_context: str = "failed-pr-repair"
    detail: Mapping[str, object] | None = None
    # Where the request comment lives: "issue" for an ordinary issue, "pr"
    # for a top-level PR Conversation comment. Set by envelope_from_event
    # from the event's issue record, never by the envelope JSON itself; the
    # result payload carries no target kind (RESULT_FIELDS is fixed).
    target_kind: str = "issue"


class _PreflightArgs(TypedDict):
    """Keyword arguments shared by the issue-start and failed-repair owners."""

    repository: str
    issue_number: int
    task_reference: str
    ecosystem_hints: tuple[str, ...]
    language_hints: tuple[str, ...]
    library_hints: tuple[str, ...]
    capability_keywords: tuple[str, ...]
    target_path_hints: tuple[str, ...]
    canonical_rule_refs: tuple[str, ...]
    known_knowledge_refs: tuple[str, ...]
    specialized_knowledge_required: bool | None


def _text(value: object, name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be non-empty exact text")
    if len(value) > MAX_TEXT:
        raise ValueError(f"{name} is oversized")
    return value


def _hints(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if type(value) is not list or len(value) > MAX_HINTS:
        raise ValueError(f"{name} must be a bounded list")
    return tuple(_text(item, name) for item in value)


def _specialized(value: object) -> bool | None:
    if value is None or type(value) is bool:
        return value
    raise ValueError("specialized_knowledge_required must be true, false, or null")



def _repair_context(value: object) -> str:
    context = _text(value, "repair_context")
    try:
        parsed = RepairContext(context)
    except ValueError as exc:
        raise ValueError("repair_context must be failed-pr-repair or ci-diagnosis") from exc
    if parsed is RepairContext.NONE:
        raise ValueError("failed-repair must use a repair or CI diagnosis context")
    return parsed.value


def _envelope_target(payload: Mapping[str, object]) -> tuple[str, int]:
    repository = _text(payload.get("repository"), "repository")
    if repository.count("/") != 1:
        raise ValueError("repository must use owner/name syntax")
    issue_number = payload.get("issue_number")
    if type(issue_number) is not int or issue_number < 1:
        raise ValueError("issue_number must be a positive integer")
    return repository, issue_number


def _parse_learning_envelope(payload: Mapping[str, object], operation: str) -> Ckr6Envelope:
    key = LEARNING_OPERATIONS[operation]
    allowed = {"operation", "repository", "issue_number", "task_reference", key}
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError(f"unsupported CKR6 envelope fields: {sorted(unknown)}")
    repository, issue_number = _envelope_target(payload)
    detail = payload.get(key)
    if not isinstance(detail, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return Ckr6Envelope(
        operation=operation,
        repository=repository,
        issue_number=issue_number,
        task_reference=_text(payload.get("task_reference"), "task_reference"),
        detail=detail,
    )


def parse_envelope(payload: Mapping[str, object]) -> Ckr6Envelope:
    if not isinstance(payload, Mapping):
        raise TypeError("CKR6 envelope must be a mapping")
    operation = payload.get("operation")
    if operation not in OPERATIONS:
        raise ValueError("operation must be issue-start or failed-repair")
    # OPERATIONS holds only str values, so passing the membership check proves
    # the type. The check stays first so unhashable values keep their existing
    # rejection path.
    operation = cast(str, operation)
    if operation in LEARNING_OPERATIONS:
        return _parse_learning_envelope(payload, operation)
    allowed = COMMON_FIELDS | (FAILED_REPAIR_FIELDS if operation == "failed-repair" else frozenset())
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError(f"unsupported CKR6 envelope fields: {sorted(unknown)}")
    repository, issue_number = _envelope_target(payload)
    # Hints are validated before the remaining fields, in this order, so a
    # multi-field rejection keeps reporting the same first error.
    ecosystem_hints = _hints(payload.get("ecosystem_hints", []), "ecosystem_hints")
    language_hints = _hints(payload.get("language_hints", []), "language_hints")
    library_hints = _hints(payload.get("library_hints", []), "library_hints")
    capability_keywords = _hints(payload.get("capability_keywords", []), "capability_keywords")
    target_path_hints = _hints(payload.get("target_path_hints", []), "target_path_hints")
    canonical_rule_refs = _hints(payload.get("canonical_rule_refs", []), "canonical_rule_refs")
    known_knowledge_refs = _hints(payload.get("known_knowledge_refs", []), "known_knowledge_refs")
    failed = operation == "failed-repair"
    return Ckr6Envelope(
        operation=operation,
        repository=repository,
        issue_number=issue_number,
        task_reference=_text(payload.get("task_reference"), "task_reference"),
        specialized_knowledge_required=_specialized(payload.get("specialized_knowledge_required")),
        attempt_id=_text(payload.get("attempt_id"), "attempt_id") if failed else None,
        failed_hypothesis=_text(payload.get("failed_hypothesis"), "failed_hypothesis") if failed else None,
        result_summary=_text(payload.get("result_summary"), "result_summary") if failed else None,
        repair_context=_repair_context(payload.get("repair_context", "failed-pr-repair")) if failed else "failed-pr-repair",
        ecosystem_hints=ecosystem_hints,
        language_hints=language_hints,
        library_hints=library_hints,
        capability_keywords=capability_keywords,
        target_path_hints=target_path_hints,
        canonical_rule_refs=canonical_rule_refs,
        known_knowledge_refs=known_knowledge_refs,
    )


# #2851: some GitHub write hosts (Claude Code cloud sessions) append exactly
# this attribution footer to every comment they author. It is the only
# trailing text tolerated after the JSON object; anything else still fails
# closed, so strict single-object parsing is preserved.
ATTRIBUTION_TRAILER = re.compile(
    r"\s*\n---\n_Generated by \[Claude Code\]\(https://claude\.ai/code\)_\s*"
)


def _command_payload(text: str) -> object:
    """Decode exactly one JSON object, tolerating only the known host trailer."""
    stripped = text.lstrip()
    try:
        payload, end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError("CKR6 command payload must be one JSON object") from exc
    remainder = stripped[end:]
    if remainder.strip() and ATTRIBUTION_TRAILER.fullmatch(remainder) is None:
        raise ValueError("CKR6 command payload must be one JSON object")
    return payload


# Finite, input-free rejection codes. A rejected owner request receives a
# bounded diagnostic receipt instead of silence (#2851); the receipt never
# echoes request text.
_REJECTION_CODES = (
    ("event must be a mapping", "event-malformed"),
    ("event repository identity mismatch", "repository-mismatch"),
    ("CKR6 ingress accepts issue comments only", "pull-request-comment"),
    ("comment evidence missing", "comment-missing"),
    ("comment actor is not authorized", "actor-not-authorized"),
    ("comment body missing or oversized", "comment-oversized"),
    ("comment does not use the CKR6 command envelope", "command-prefix-missing"),
    ("CKR6 command payload must be one JSON object", "payload-not-one-json-object"),
    ("CKR6 envelope must be a mapping", "payload-not-one-json-object"),
    ("operation must be", "operation-unsupported"),
    ("unsupported CKR6 envelope fields", "envelope-field-unsupported"),
    ("repository must use", "repository-invalid"),
    ("envelope repository does not match", "repository-mismatch"),
    ("issue_number must be", "issue-number-invalid"),
    ("envelope issue_number does not match", "issue-number-mismatch"),
    ("specialized_knowledge_required must be", "materiality-invalid"),
    ("repair_context must be", "repair-context-invalid"),
    ("failed-repair must use", "repair-context-invalid"),
    ("refinement receipt_refs", "refinement-receipt-refs-invalid"),
    ("refinement", "refinement-detail-invalid"),
    ("candidate", "candidate-detail-invalid"),
)


def rejection_reason(exc: BaseException) -> str:
    message = str(exc)
    for prefix, code in _REJECTION_CODES:
        if message.startswith(prefix):
            return "envelope-rejected:" + code
    if "oversized" in message:
        return "envelope-rejected:field-oversized"
    if "must be" in message:
        return "envelope-rejected:field-invalid"
    return "envelope-rejected:invalid"


def rejection_result(event: Mapping[str, object], repository: str, reason: str) -> dict[str, object]:
    """Bounded terminal result for a request the ingress could not admit."""
    issue = event.get("issue") if isinstance(event, Mapping) else None
    number = issue.get("number") if isinstance(issue, Mapping) else None
    return {
        "operation": "unknown",
        "repository": repository,
        "issue_number": number if type(number) is int and number > 0 else 0,
        "status": "rejected",
        "reason_codes": [reason],
        "selected_lesson_ids": [],
        "canonical_github_refs": [],
        "handoff_projection": {
            "known_facts": ["coding-knowledge-sufficiency:rejected"],
            "prior_decisions": [],
            "allowed_inspect_first": [],
            "stop_conditions": ["coding-knowledge:" + reason],
        },
        "retrieval_required": False,
        "notion_read_performed": False,
        "substantial_hypothesis_admissible": False,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


def envelope_from_event(
    event: Mapping[str, object], *, expected_repository: str, allowed_actor: str
) -> Ckr6Envelope:
    if not isinstance(event, Mapping):
        raise TypeError("event must be a mapping")
    repository = event.get("repository")
    issue = event.get("issue")
    comment = event.get("comment")
    if not isinstance(repository, Mapping) or repository.get("full_name") != expected_repository:
        raise ValueError("event repository identity mismatch")
    if not isinstance(issue, Mapping):
        raise ValueError("CKR6 ingress accepts issue comments only")
    # A top-level PR Conversation comment arrives as an issue_comment event
    # whose issue record carries a "pull_request" mapping; the event issue
    # number is the PR number. Only a mapping counts: any other
    # "pull_request" value is a malformed event and keeps the old rejection
    # (and its "pull-request-comment" rejection code).
    pull_request = issue.get("pull_request")
    if pull_request is not None and not isinstance(pull_request, Mapping):
        raise ValueError("CKR6 ingress accepts issue comments only")
    target_kind = "pr" if isinstance(pull_request, Mapping) else "issue"
    if not isinstance(comment, Mapping):
        raise ValueError("comment evidence missing")
    user = comment.get("user")
    if not isinstance(user, Mapping) or user.get("login") != allowed_actor:
        raise ValueError("comment actor is not authorized for CKR6 ingress")
    body = comment.get("body")
    if type(body) is not str or len(body.encode("utf-8")) > MAX_COMMENT_BYTES:
        raise ValueError("comment body missing or oversized")
    if not body.startswith(COMMAND_PREFIX):
        raise ValueError("comment does not use the CKR6 command envelope")
    payload = _command_payload(body[len(COMMAND_PREFIX):])
    if type(payload) is not dict:
        raise ValueError("CKR6 command payload must be one JSON object")
    envelope = parse_envelope(payload)
    if envelope.repository != expected_repository:
        raise ValueError("envelope repository does not match event repository")
    if envelope.issue_number != issue.get("number"):
        raise ValueError("envelope issue_number does not match event issue")
    return replace(envelope, target_kind=target_kind)


def _request(envelope: Ckr6Envelope) -> CodingKnowledgeRequest:
    return CodingKnowledgeRequest(
        task_reference=envelope.task_reference,
        ecosystem_hints=envelope.ecosystem_hints,
        language_hints=envelope.language_hints,
        library_hints=envelope.library_hints,
        capability_keywords=envelope.capability_keywords,
        target_path_hints=envelope.target_path_hints,
        canonical_rule_refs=envelope.canonical_rule_refs,
        known_knowledge_refs=envelope.known_knowledge_refs,
        specialized_knowledge_required=envelope.specialized_knowledge_required,
    )


def _with_verified_ci_paths(event: Mapping[str, object], envelope: Ckr6Envelope, github) -> Ckr6Envelope:
    """Reuse Path B's verified issue scope and comparison as preflight hints."""
    from .ckr6_card_evidence import build_issue_scope_projection, _changed_review_targets

    subject = build_issue_scope_projection(event, envelope, github)
    if subject is None or "issue_scope" not in subject:
        return envelope
    # Only the issue's required files that actually changed at this head
    # become hints. Neither the raw issue/PR text nor card output enters CKR2.
    paths = _changed_review_targets(
        github, subject["base"], subject["head"], subject["issue_scope"]["required_files"],
    )
    if not paths:
        return envelope
    merged = tuple(dict.fromkeys((*envelope.target_path_hints, *paths)))[:MAX_HINTS]
    return replace(envelope, target_path_hints=merged)


def _verified_issue_start_pr_context(
    event: Mapping[str, object], envelope: Ckr6Envelope, github,
) -> tuple[Ckr6Envelope, tuple]:
    """Opt-in, exact-head task hints; never trust free-form issue/PR prose.

    Empty context is safe when there is no verified scope or complete compare.
    A changed PR head raises rather than reusing stale observations.
    """
    from .ckr6_card_evidence import (
        build_issue_scope_projection, _changed_review_targets, _changed_definitions,
        _is_path, _SHA,
    )

    subject = build_issue_scope_projection(event, envelope, github)
    if subject is None or "issue_scope" not in subject:
        return envelope, ()
    base, head = subject["base"], subject["head"]
    changed = _changed_review_targets(
        github, base, head, subject["issue_scope"]["required_files"],
    )
    if not changed:
        return envelope, ()
    # Existing card definitions reader requires per-file Git blob identities.
    # Reject incomplete comparisons and never treat absent patch as AST proof.
    comparison = github.read_base_comparison(base, head)
    files = comparison.get("files") if isinstance(comparison, Mapping) else None
    if (not isinstance(comparison, Mapping) or comparison.get("truncated") is not False
            or type(files) is not list or len(files) >= 300):
        return envelope, ()
    # Review targets can be Markdown, JSON, workflows or Python. Only Python
    # paths are eligible for AST findings; unrelated rows must not veto hints.
    eligible = {path for path in changed if _is_path(path)}
    blobs: dict[str, set[str]] = {}
    seen: set[str] = set()
    for row in files:
        if not isinstance(row, Mapping):
            return envelope, ()
        path, status, blob = row.get("filename"), row.get("status"), row.get("sha")
        if type(path) is not str or path in seen or type(status) is not str:
            return envelope, ()
        seen.add(path)
        if path in changed and status not in {"added", "modified", "renamed", "copied"}:
            return envelope, ()
        if path in eligible and type(blob) is str and _SHA.fullmatch(blob):
            blobs.setdefault(path, set()).add(blob)
    # A second comparison must still contain all originally verified targets.
    # A missing/ambiguous Python blob refuses the entire optional enrichment.
    if not set(changed) <= seen or set(blobs) != eligible or any(
        len(values) != 1 for values in blobs.values()
    ):
        return envelope, ()
    findings = ()
    if blobs:
        observed, touched = _changed_definitions(
            github, envelope.repository, subject, base, blobs,
        )
        findings = tuple(item for item in observed if (
            getattr(item, "source_path", None) in blobs
            and getattr(item, "head_sha", None) == head
            and getattr(item, "blob_sha1", None) in blobs[item.source_path]
            and any(item.line_start <= line <= item.line_end
                    for line in touched.get(item.source_path, ()))
        ))
    # Refresh the authenticated PR/head binding after potentially slow reads.
    current = build_issue_scope_projection(event, envelope, github)
    if current is None or any(current.get(key) != subject.get(key)
                              for key in ("pr", "issue", "head", "base", "issue_scope")):
        raise ValueError("issue-start PR context became stale")
    merged = tuple(dict.fromkeys((*envelope.target_path_hints, *changed)))[:MAX_HINTS]
    return replace(envelope, target_path_hints=merged), findings


def classify_envelope(envelope: Ckr6Envelope) -> dict[str, object]:
    if envelope.operation in LEARNING_OPERATIONS:
        # Capture never reads; refinement reads exactly the named lesson.
        return {
            "operation": envelope.operation,
            "repository": envelope.repository,
            "issue_number": envelope.issue_number,
            "retrieval_required": envelope.operation in ("lesson-candidate", "lesson-refinement"),
            "reason_codes": ["learning-operation:" + envelope.operation],
            "recommended_escalation": "known-reference" if envelope.operation == "lesson-refinement" else "none",
            "notion_read_performed": False,
            "execution_authorized": False,
            "github_writes_authorized": False,
            "merge_authorized": False,
            "closure_authorized": False,
            "side_effects_performed": False,
        }
    context = (
        RepairContext(envelope.repair_context)
        if envelope.operation == "failed-repair"
        else RepairContext.NONE
    )
    if envelope.operation == "failed-repair" and context is RepairContext.NONE:
        raise ValueError("failed-repair must use a repair or CI diagnosis context")
    request = _request(envelope)
    if envelope.operation == "issue-start":
        material, _ = resolve_issue_start_materiality(
            envelope.specialized_knowledge_required,
            known_knowledge_refs=envelope.known_knowledge_refs,
            library_hints=envelope.library_hints,
        )
        request = replace(request, specialized_knowledge_required=material)
    plan = plan_lesson_preflight(request, repair_context=context)
    return {
        "operation": envelope.operation,
        "repository": envelope.repository,
        "issue_number": envelope.issue_number,
        "retrieval_required": plan.retrieval_required,
        "reason_codes": list(plan.reason_codes),
        "recommended_escalation": plan.recommended_escalation.value,
        "notion_read_performed": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


# Observational-only retrieval diagnostics. They never enter the trusted result
# comment (RESULT_FIELDS is unchanged) and never influence admission. Only a
# finite reason vocabulary and bounded integer counters are ever emitted; raw
# rows, cursors, provider text and unknown exception text cannot pass the filter.
_RETRIEVAL_FINITE_REASONS = frozenset({
    "lesson-read-incomplete",
    "lesson-read-timeout",
    "lesson-read-connection-error",
    "lesson-read-runtime-error",
})
_NOTION_REASON_RE = re.compile(r"^notion-[a-z0-9-]{1,72}$")
_RETRIEVAL_COUNTERS = (
    "read_count", "observed_rows", "normalized_rows", "skipped_rows", "candidate_count",
    "best_bucket_tied_identities",
)
# #4026: optional, all-or-nothing observational counters on completed no-matches.
_NO_MATCH_COUNTERS = (
    "miss_ecosystem_rows", "miss_capability_rows", "miss_exact_library_rows",
    "miss_target_path_rows", "miss_library_hints_not_named",
)
# PR-1 (observational): HOW the CKR2 matcher chose lessons. Mechanism only,
# never relevance or verification. Closed vocabulary; any other value is
# dropped by the projection and refused by both writers.
_SELECTION_BASIS_VALUES = frozenset({
    "no-relevant-signal",
    "identity-scoped",
    "title-echo",
    "exact-library",
    "rule-ckr6-mutation-boundary",
    "generic-unique",
    "generic-tie-lexical-cut",
    "not-evaluated",
})
_OPTIONAL_BASIS_KEY = "selection_basis"
_MAX_DIAGNOSTIC_COUNTER = 10_000

# Only source-controlled Area and Learning Type names may enter this optional
# diagnostic. No caller strings, query filters, page payloads or cursors.
_TERMINAL_QUERY_BUCKETS = frozenset({
    "unobserved", "broad-or", "workspace", "title-fallback", "known-reference",
    *(f"area:{area}" for area in _AREA_ECOSYSTEM),
    *(f"type:{kind}" for kind in _LEARNING_TYPE_CAPABILITY),
    *(f"area:{area}/type:{kind}" for area in _AREA_ECOSYSTEM
      for kind in _LEARNING_TYPE_CAPABILITY),
})
_TERMINAL_PAGE_ROW_BUCKETS = frozenset({"0-24", "25", "over-25", "0-99", "100", "over-100", "unobserved"})
_TERMINAL_PAGE_HAS_MORE = frozenset({"true", "false", "invalid"})
_TERMINAL_PAGE_KEYS = frozenset({
    "terminal_page_row_count_bucket",
    "terminal_page_has_more",
    "terminal_page_cursor_present",
})
_INCOMPLETE_REASON_CODES = frozenset({
    "row-bound-exceeded",
    "page-bound-exceeded",
    "missing-cursor",
    "repeated-cursor",
    "read-budget-exceeded",
    "malformed-page",
    "malformed-pagination",
    "unknown-incomplete",
})


def retrieval_diagnostics_projection(raw: Mapping[str, object]) -> dict[str, object] | None:
    """Project existing sanitized retrieval diagnostics into a bounded form.

    Returns ``None`` when the owner produced no diagnostics. Never raises on
    malformed input: anything outside the allowlist is dropped or mapped to the
    static ``none`` / ``0`` values.
    """
    if not isinstance(raw, Mapping):
        return None
    source = raw.get("retrieval_diagnostics")
    reasons = raw.get("selection_reason_codes")
    if not isinstance(source, Mapping) and not isinstance(reasons, (list, tuple)):
        return None
    # The rest of the projector reads only a canonical Mapping. Normalize once
    # instead of repeating equivalent per-field Mapping guards.
    source = source if isinstance(source, Mapping) else {}
    reason = "none"
    for item in reasons if isinstance(reasons, (list, tuple)) else ():
        if isinstance(item, str) and (
            item in _RETRIEVAL_FINITE_REASONS or _NOTION_REASON_RE.fullmatch(item)
        ):
            reason = item
            break
    projected: dict[str, object] = {"retrieval_reason_code": reason}
    # Never trust arbitrary source values. This remains a finite code, not
    # the exception message, page data, cursor, or a provider response.
    incomplete = source.get("incomplete_reason_code")
    projected["incomplete_reason_code"] = (
        incomplete if type(incomplete) is str and incomplete in _INCOMPLETE_REASON_CODES
        else "none"
    )
    for name in _RETRIEVAL_COUNTERS:
        value = source.get(name)
        # Clamp a signed in-range integer to the minimum public value.
        # Negative, boolean, oversized and non-integer input remain zero.
        if type(value) is int and value <= _MAX_DIAGNOSTIC_COUNTER:
            projected[name] = max(0, value)
        else:
            projected[name] = 0
    # Separate actual read-executor invocations from whether a completed read
    # admitted a lesson. Do not infer provider calls from selection status.
    if {"provider_read_attempted", "provider_read_count"} <= source.keys():
        attempts = source.get("provider_read_count")
        attempted = source.get("provider_read_attempted")
        if (type(attempts) is int and 0 <= attempts <= _MAX_DIAGNOSTIC_COUNTER
                and type(attempted) is bool and attempted == (attempts > 0)):
            projected["provider_read_count"] = attempts
            projected["provider_read_attempted"] = attempted
    basis = source.get(_OPTIONAL_BASIS_KEY)
    if type(basis) is str and basis in _SELECTION_BASIS_VALUES:
        projected[_OPTIONAL_BASIS_KEY] = basis
    if (
        basis == "no-relevant-signal"
        and all(name in source for name in _NO_MATCH_COUNTERS)
    ):
        for name in _NO_MATCH_COUNTERS:
            value = source[name]
            projected[name] = (
                max(0, value) if type(value) is int and value <= _MAX_DIAGNOSTIC_COUNTER
                else 0
            )
    if "terminal_query_bucket" in source:
        value = source.get("terminal_query_bucket")
        projected["terminal_query_bucket"] = (
            value if type(value) is str and value in _TERMINAL_QUERY_BUCKETS
            else "unobserved"
        )
    # The writers only accept the triple alongside terminal_query_bucket;
    # the projection must apply the same rule, or it emits a diagnostic
    # neither export boundary will write.
    if (
        all(name in source for name in _TERMINAL_PAGE_KEYS)
        and "terminal_query_bucket" in source
    ):
        row_bucket = source["terminal_page_row_count_bucket"]
        more = source["terminal_page_has_more"]
        cursor_present = source["terminal_page_cursor_present"]
        if (
            type(row_bucket) is str and row_bucket in _TERMINAL_PAGE_ROW_BUCKETS
            and type(more) is str and more in _TERMINAL_PAGE_HAS_MORE
            and type(cursor_present) is bool
            and projected["incomplete_reason_code"] != "none"
        ):
            projected.update({
                "terminal_page_row_count_bucket": row_bucket,
                "terminal_page_has_more": more,
                "terminal_page_cursor_present": cursor_present,
            })
    return projected


def _optional_miss_counter_keys_valid(diagnostics: Mapping[str, object]) -> bool:
    """The new counters are never partial and never emitted on admission."""
    present = set(diagnostics) & set(_NO_MATCH_COUNTERS)
    return (
        not present
        or (
            present == set(_NO_MATCH_COUNTERS)
            and diagnostics.get(_OPTIONAL_BASIS_KEY) == "no-relevant-signal"
        )
    )



def _exportable_retrieval_diagnostics(
    diagnostics: Mapping[str, object] | None,
) -> dict[str, object] | None:
    """Require one exact finite schema for both observational export paths."""
    if not isinstance(diagnostics, Mapping) or not _optional_miss_counter_keys_valid(diagnostics):
        return None
    required = {"retrieval_reason_code", "incomplete_reason_code", *_RETRIEVAL_COUNTERS}
    # Exact equality to the normalized projection below enforces atomic read
    # observations; a separate partial-presence check duplicated that proof.
    if set(diagnostics) - {_OPTIONAL_BASIS_KEY, *_NO_MATCH_COUNTERS,
                            "provider_read_count", "provider_read_attempted"} not in (
        required,
        required | {"terminal_query_bucket"},
        required | {"terminal_query_bucket"} | _TERMINAL_PAGE_KEYS,
    ):
        return None
    projected = retrieval_diagnostics_projection({
        "retrieval_diagnostics": diagnostics,
        "selection_reason_codes": [diagnostics.get("retrieval_reason_code")],
    })
    return projected if projected == dict(diagnostics) else None


def write_retrieval_diagnostics_summary(
    diagnostics: Mapping[str, object] | None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Append the bounded projection to the Actions step summary, if available.

    Observational only: any failure is swallowed so it can never alter the
    already-written result, the exit status, or admission.
    """
    diagnostics = _exportable_retrieval_diagnostics(diagnostics)
    if diagnostics is None:
        return False
    target = (environ if environ is not None else os.environ).get("GITHUB_STEP_SUMMARY", "")
    if not target:
        return False
    lines = ["", "### CKR6 retrieval diagnostics (internal, observational)", ""]
    for name in (
        "retrieval_reason_code", "incomplete_reason_code", *_RETRIEVAL_COUNTERS,
        "provider_read_attempted", "provider_read_count",
        *_NO_MATCH_COUNTERS, _OPTIONAL_BASIS_KEY, "terminal_query_bucket", "terminal_page_row_count_bucket",
        "terminal_page_has_more", "terminal_page_cursor_present",
    ):
        if name not in diagnostics:
            continue
        lines.append(f"- {name}: `{diagnostics.get(name)}`")
    try:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError:
        return False
    return True


def write_retrieval_diagnostics_artifact(
    diagnostics: Mapping[str, object] | None,
    path: Path,
) -> bool:
    """Write only finite, sanitized diagnostic codes and bounded counters.

    This is separate from result.json and the trusted result comment. It never
    influences CKR6 admission, mutation, or execution status. Invalid values
    cannot be serialized or echoed, and artifact failures are non-blocking.
    """
    safe = _exportable_retrieval_diagnostics(diagnostics)
    if safe is None:
        return False
    try:
        path.write_text(
            json.dumps(safe, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return False
    return True


def _record_diagnostics(
    sink: list[dict[str, object]] | None,
    raw: Mapping[str, object],
    *,
    provider_read_count: int | None = None,
) -> None:
    if sink is None:
        return
    projected = retrieval_diagnostics_projection(raw)
    if projected is not None:
        if provider_read_count is not None:
            # The bridge counts the actual provider-reader calls, including
            # failed calls. CKR11's read_count remains an independent measure.
            bounded = (
                min(max(provider_read_count, 0), _MAX_DIAGNOSTIC_COUNTER)
                if type(provider_read_count) is int else 0
            )
            projected["provider_read_count"] = bounded
            projected["provider_read_attempted"] = bounded > 0
        sink.append(projected)


def execute_envelope(
    envelope: Ckr6Envelope,
    *,
    retrieval_required: bool,
    diagnostics_sink: list[dict[str, object]] | None = None,
    match_evidence_sink: dict[str, dict] | None = None,
    card_match_sink: dict[str, tuple[tuple[str, ...], ...]] | None = None,
    structural_findings: tuple = (),
) -> dict[str, object]:
    # Reject malformed direct callers before any provider route is resolved.
    # Previously the old zero-read route reached the downstream validator.
    if envelope.operation == "failed-repair":
        if envelope.attempt_id is None:
            raise ValueError("attempt_id must be non-empty exact text")
        if envelope.failed_hypothesis is None:
            raise TypeError("failed_hypothesis must be a string")
        if envelope.result_summary is None:
            raise TypeError("result_summary must be a string")
    # A caller cannot suppress a mandatory assessment with a stale False hint.
    required = retrieval_required or bool(classify_envelope(envelope)["retrieval_required"])
    route = resolve_lesson_read_route() if required else None
    return _execute_with_read_route(
        envelope, retrieval_required=required, route=route, diagnostics_sink=diagnostics_sink,
        match_evidence_sink=match_evidence_sink,
        structural_findings=structural_findings,
        **({"card_match_sink": card_match_sink} if card_match_sink is not None else {}),
    )


def _completed_lesson_read(raw: Mapping[str, object]) -> bool:
    """Evidence of a completed bounded lesson-read operation."""
    diagnostics = raw.get("retrieval_diagnostics")
    if not isinstance(diagnostics, Mapping):
        return False
    count = diagnostics.get("read_count")
    return (
        type(count) is int
        and count > 0
        and raw.get("lesson_retrieval_status") in ("sufficient", "not-needed")
        and diagnostics.get("incomplete_reason_code") is None
    )


def _execute_with_read_route(
    envelope: Ckr6Envelope,
    *,
    retrieval_required: bool,
    route: LessonReadRouteResolution | None,
    diagnostics_sink: list[dict[str, object]] | None = None,
    match_evidence_sink: dict[str, dict] | None = None,
    card_match_sink: dict[str, tuple[tuple[str, ...], ...]] | None = None,
    structural_findings: tuple = (),
) -> dict[str, object]:
    """Execute after trusted composition; ingress still owns route resolution."""
    if retrieval_required and (route is None or route.execute_read is None):
        if envelope.operation == "lesson-candidate":
            # Keep an explicit incomplete-catalogue hold without trusting caller rows.
            return _execute_learning(envelope, None)
        route_reason = route.reason_code if route is not None else "lesson-read-route-unavailable"
        unbound = {
            "operation": envelope.operation,
            "repository": envelope.repository,
            "issue_number": envelope.issue_number,
            "status": "manual-review",
            "reason_codes": [route_reason],
            "selected_lesson_ids": [],
            "canonical_github_refs": [],
            # The host consumes stop_conditions to know WHY it must stop; the
            # shape mirrors the canonical CKR6 fallback handoff projection.
            "handoff_projection": {
                "known_facts": ["coding-knowledge-sufficiency:manual-review"],
                "prior_decisions": [],
                "allowed_inspect_first": [],
                "stop_conditions": ["coding-knowledge:" + route_reason],
            },
            "substantial_hypothesis_admissible": False,
            "mutation_admissible": False,
            "execution_authorized": False,
            "github_writes_authorized": False,
            "merge_authorized": False,
            "closure_authorized": False,
            "side_effects_performed": False,
        }
        if envelope.operation == "failed-repair":
            # P1: the STOP result must still name the exact failed attempt so a
            # consumer can bind it (R07); reason codes are preserved unchanged.
            unbound["attempt_id"] = envelope.attempt_id
        return unbound
    reader = route.execute_read if route is not None else None
    provider_read_count = 0
    if reader is not None and diagnostics_sink is not None:
        original_reader = reader

        def observed_reader(query: Mapping[str, Any]) -> Mapping[str, Any]:
            nonlocal provider_read_count
            provider_read_count += 1
            return original_reader(query)

        reader = observed_reader
    if envelope.operation in LEARNING_OPERATIONS:
        return _execute_learning(envelope, reader)
    common: _PreflightArgs = {
        "repository": envelope.repository,
        "issue_number": envelope.issue_number,
        "task_reference": envelope.task_reference,
        "ecosystem_hints": envelope.ecosystem_hints,
        "language_hints": envelope.language_hints,
        "library_hints": envelope.library_hints,
        "capability_keywords": envelope.capability_keywords,
        "target_path_hints": envelope.target_path_hints,
        "canonical_rule_refs": envelope.canonical_rule_refs,
        "known_knowledge_refs": envelope.known_knowledge_refs,
        "specialized_knowledge_required": envelope.specialized_knowledge_required,
    }
    if envelope.operation == "issue-start":
        raw = activate_issue_start_lesson_preflight(
            **common, execute_read=reader, include_guidance_digest=True,
            **({"structural_findings": structural_findings} if structural_findings else {}),
            **({"match_evidence_sink": match_evidence_sink} if match_evidence_sink is not None else {}),
            **({"card_match_sink": card_match_sink} if card_match_sink is not None else {}),
        )
        _record_diagnostics(diagnostics_sink, raw, provider_read_count=provider_read_count)
        # The handoff_projection is the host-consumable unit: the overlay
        # instructs the host to put exactly this projection into its governed
        # context packet. It was previously computed and dropped, which left
        # the GitHub-ingress result without a consumable lesson payload.
        handoff = raw["handoff_projection"]
        if type(handoff) is not dict:
            raise TypeError("handoff_projection must be a dict")
        return {
            "operation": envelope.operation,
            "repository": envelope.repository,
            "issue_number": envelope.issue_number,
            "status": raw["lesson_retrieval_status"],
            "reason_codes": raw["selection_reason_codes"],
            "selected_lesson_ids": raw["selected_lesson_ids"],
            "selected_lessons": raw["selected_lessons"],
            "materiality_source": raw["materiality_source"],
            "retrieval_required": retrieval_required,
            "notion_read_performed": _completed_lesson_read(raw),
            "canonical_github_refs": raw["canonical_github_refs"],
            "rejected_candidate_provenance": raw["rejected_candidate_provenance"],
            "handoff_projection": handoff,
            "substantial_hypothesis_admissible": raw["substantial_hypothesis_admissible"],
            "mutation_admissible": False,
            "execution_authorized": False,
            "github_writes_authorized": False,
            "merge_authorized": False,
            "closure_authorized": False,
            "side_effects_performed": False,
        }
    # parse_envelope sets all three for every failed-repair envelope. Narrow
    # explicitly, raising exactly what the downstream owner raises today.
    if envelope.attempt_id is None:
        raise ValueError("attempt_id must be non-empty exact text")
    if envelope.failed_hypothesis is None:
        raise TypeError("failed_hypothesis must be a string")
    if envelope.result_summary is None:
        raise TypeError("result_summary must be a string")
    raw = activate_agent_os_failed_repair(
        **common,
        attempt_id=envelope.attempt_id,
        failed_hypothesis=envelope.failed_hypothesis,
        result_summary=envelope.result_summary,
        repair_context=envelope.repair_context,
        execute_read=reader,
        include_guidance_digest=True,
    )
    if not isinstance(raw, Mapping) or raw.get("attempt_id") != envelope.attempt_id:
        raise ValueError("failed-repair activation does not match the requested attempt")
    _record_diagnostics(diagnostics_sink, raw, provider_read_count=provider_read_count)
    return {
        "operation": envelope.operation,
        "repository": envelope.repository,
        "issue_number": envelope.issue_number,
        "status": raw["lesson_retrieval_status"],
        "retry_reentry_outcome": raw["retry_reentry_outcome"],
        "lesson_disposition": raw["lesson_disposition"],
        "reason_codes": raw["reason_codes"],
        # #4254: retry reason_codes are boundary codes, so carry one finite
        # assessment-basis value instead of raw (possibly provider) codes.
        "materiality_source": _failed_repair_assessment_source(envelope, raw),
        "retrieval_required": retrieval_required,
        "notion_read_performed": _completed_lesson_read(raw),
        "selected_lesson_ids": raw["selected_lesson_ids"],
        "selected_lessons": raw["selected_lessons"],
        "canonical_github_refs": raw["canonical_github_refs"],
        "mutation_admissible": raw["mutation_admissible"],
        "blocking_attempt_id": raw["blocking_attempt_id"],
        # R07: carry the exact failed attempt through the bounded result
        # projection. Without it no consumer of the result comment could
        # prove the result was produced for the current attempt.
        "attempt_id": raw["attempt_id"],
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


# Finite failed-repair assessment-basis vocabulary (#4254). Only the canonical
# complete-snapshot shape reports ``independent-assessment-complete``; trusted
# consumers admit a not-material re-entry only with that value.
FAILED_REPAIR_ASSESSMENT_COMPLETE = "independent-assessment-complete"


def _failed_repair_assessment_source(envelope: Ckr6Envelope, raw: Mapping[str, object]) -> str:
    if is_complete_assessment_not_needed(
        raw.get("lesson_retrieval_status"), raw.get("selection_reason_codes"), raw.get("selected_lesson_ids"),
    ):
        return FAILED_REPAIR_ASSESSMENT_COMPLETE
    if envelope.specialized_knowledge_required is True:
        return "caller-asserted-material"
    return "independent-assessment-required"


class _GitHubActionsTokenProvider:
    """The workflow's own repo-scoped ``github.token``, read at call time.

    The Actions runtime injects it through the step environment (never a tool
    argument, comment body, or caller field). It already exists for the
    postback step; binding it to the refinement step adds no credential,
    permission, or scope. It is never logged, stored, or returned.
    """

    def get_installation_token(self) -> str | None:
        token = os.environ.get("GITHUB_TOKEN", "")
        return token if token.strip() else None


def _receipt_comment_fetch():
    """Trusted exact-comment read for the CKR7 receipt barrier, or None.

    None means this execution surface carries no bound GitHub token; the
    refinement then stops at manual-review / receipt-read-unavailable and
    performs no Notion read. Tests substitute this seam; production binds the
    workflow's existing github.token through the bounded reader.
    """
    provider = _GitHubActionsTokenProvider()
    if provider.get_installation_token() is None:
        return None
    reader = GitHubIssueCommentReader(token_provider=provider)

    def fetch(comment_id: int) -> Mapping[str, object]:
        return reader.read_issue_comment(GITHUB_REPOSITORY, comment_id)

    return fetch


def _execute_learning(envelope: Ckr6Envelope, reader) -> dict[str, object]:
    key = "lesson_proposal" if envelope.operation == "lesson-candidate" else "revision_proposal"
    read_performed = False
    catalogue_diagnostic = None
    try:
        detail = envelope.detail
        if detail is None:
            # Same rejection the candidate/refinement parsers raise first.
            raise ValueError(f"{LEARNING_OPERATIONS[envelope.operation]} must be a mapping")
        if envelope.operation == "lesson-candidate":
            catalogue = bind_existing_lesson_catalogue(reader) if reader is not None else None

            def trusted_existing() -> tuple[list[dict], bool]:
                nonlocal read_performed, catalogue_diagnostic
                if catalogue is None:
                    catalogue_diagnostic = "catalogue-reader-unbound"
                    return [], False
                read_performed = True
                rows, complete, diagnostic = catalogue.inspect()
                if not complete:
                    catalogue_diagnostic = diagnostic
                return rows, complete

            outcome = capture_lesson_candidate(detail, read_trusted_existing=trusted_existing)
            if catalogue_diagnostic is not None:
                # The only extra public evidence is a finite, content-free code.
                # Never mistake this failed read for an accepted duplicate review.
                outcome["reason_codes"] = [*outcome["reason_codes"], catalogue_diagnostic]
        else:
            outcome = propose_lesson_refinement(detail, reader, fetch_comment=_receipt_comment_fetch())
    except (TypeError, ValueError) as exc:
        # Detail validation precedes any read. A malformed candidate or
        # refinement returns a bounded finite-code rejection, never a crash
        # into the generic ckr6-result-unavailable fallback.
        # A trusted catalogue parse can fail *after* the provider was called.
        # Such a failure must not masquerade as a pre-read envelope rejection.
        # Only expose a finite, content-free diagnostic; never echo exception
        # text, catalogue contents, or infer completeness from the attempt.
        reason = ("catalogue-post-read-invalid" if envelope.operation == "lesson-candidate"
                  and read_performed else rejection_reason(exc))
        outcome = {"status": "rejected", "reason_codes": [reason], key: None}
        # Only lesson-candidate's protected callback can set read_performed.
        read = read_performed
    else:
        # Truthful reporting: the receipt barrier can stop a refinement
        # before the known-ID lesson read happens.
        read = (read_performed if envelope.operation == "lesson-candidate"
                else bool(outcome["notion_read_performed"]))
    extra = {key: outcome[key]}
    return {
        "operation": envelope.operation,
        "repository": envelope.repository,
        "issue_number": envelope.issue_number,
        "status": outcome["status"],
        "reason_codes": outcome["reason_codes"],
        "selected_lesson_ids": [],
        "canonical_github_refs": [],
        **extra,
        "notion_read_performed": read,
        "substantial_hypothesis_admissible": False,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


def _canonical_result_json(payload: Mapping[str, object]) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


class _ResultCommentTooLarge(ValueError):
    """The exact encoded result exceeds the postback byte budget."""


_CARD_PAYLOAD_PREFIX = "<!-- agent-os-ckr6-card-data:v4 "
_CARD_V5_PREFIX = "<!-- agent-os-ckr6-card-data:v5 "
_CARD_V6_PREFIX = "<!-- agent-os-ckr6-card-data:v6 "
_CARD_V7_PREFIX = "<!-- agent-os-ckr6-card-data:v7 "
_CARD_V8_PREFIX = "<!-- agent-os-ckr6-card-data:v8 "
_CARD_PUBLIC_GUIDANCE_PREFIX = "<!-- agent-os-ckr6-card-data:v9 "
_PUBLIC_GUIDANCE_APPROVAL_ENV = "AGENT_OS_CKR6_PUBLIC_GUIDANCE_DIGESTS"
# v10: compact exact-head card that states selection timing and the strength
# of the selection basis (#4310). Historical v4-v8 bytes stay unchanged.
_CARD_V10_PREFIX = "<!-- agent-os-ckr6-card-data:v10 "
_MATCH_V7_FLAG = "AGENT_OS_CKR6_SELECTION_MATCH_V7"
_CARD_PAYLOAD_SUFFIX = " -->"
# Every known card marker is "<!-- agent-os-ckr6-card-data:v<N> "; N may grow past one digit.
_CARD_MARKER = re.compile(r"<!-- agent-os-ckr6-card-data:v[0-9]+ ")
_CARD_PROJECTION_PREFIX = "<!-- agent-os-ckr6-card-evidence:v1 "
_CARD_TECHNICAL_CI_PREFIX = "<!-- agent-os-ckr6-card-technical-ci:v1 "


def _card_visual_style(status: object, has_lessons: bool) -> tuple[str, str, str]:
    """Use GitHub's built-in colored alerts, never external badges or CSS."""
    if status == "sufficient" and has_lessons:
        return "🟢", "TIP", "Lessons selected for review. This is not a QA approval."
    if status == "not-needed":
        return "🔵", "NOTE", "No lesson was selected. Check the outcome below."
    if status == "manual-review":
        return "🟡", "WARNING", "A reviewer must assess the lesson evidence."
    if status == "rejected":
        return "🔴", "CAUTION", "The CKR6 request was rejected. No lesson approval is implied."
    if status == "unavailable-safe-fallback":
        return "🟠", "WARNING", "Lesson lookup was unavailable. Applicable lessons have not been ruled out."
    return "🟡", "WARNING", "Lesson evidence is incomplete or requires review."


_MATCH_CATEGORIES = (
    ("🧩", "Code pattern", "Compare the changed implementation with the lesson's reviewed code conditions.", frozenset({"definition-case-matched"})),
    ("📦", "Library or dependency", "Check library usage, configuration and integration against the lesson.", frozenset({"exact-library-match", "library-tie-coverage-text-match", "ecosystem-capability-match"})),
    ("🔁", "Workflow or automation", "Review ordering, retries, reconciliation and readback relevant to this workflow.", frozenset({"pr-refresh-reconciliation-text-match", "notion-writer-readback-text-match", "verified-notion-executor-outcome-match"})),
    ("🧾", "Evidence and verification", "Verify the trusted source, exact revision and supporting receipts.", frozenset({"github-rest-evidence-text-match", "executed-revision-evidence-text-match"})),
    ("🗂️", "Affected code area", "Inspect the affected files and compare them with the lesson's guidance.", frozenset({"target-path-match", "applicability-evidence-text-match"})),
    ("🔎", "Task similarity", "Check that this broad match is genuinely relevant before applying the lesson.", frozenset({"keyword-overlap"})),
)


def _lesson_match_category(codes: object, has_anchor: bool) -> tuple[str, str, str]:
    """Classify the *match evidence*, not a Notion lesson taxonomy."""
    if has_anchor:
        return _MATCH_CATEGORIES[0][:3]
    reviewed = {code for code in codes if type(code) is str} if isinstance(codes, list) else set()
    for icon, title, action, reasons in _MATCH_CATEGORIES:
        if reviewed & reasons:
            return icon, title, action
    return "📘", "Other selected guidance", "Read the selected lesson and confirm it applies to this task."


_CATALOGUE_DIAGNOSTIC_COPY = {
    # Fixed display text, not provider messages or values from a result.
    "catalogue-reader-unbound": "The trusted catalogue reader was not bound.",
    "catalogue-response-malformed": "The catalogue response was malformed.",
    "catalogue-result-budget-exceeded": "The catalogue exceeded its safe row budget.",
    "catalogue-pagination-malformed": "The catalogue pagination metadata was malformed.",
    "catalogue-pagination-incomplete": "The catalogue scan did not reach its final page.",
    "catalogue-row-malformed": "A catalogue page had invalid metadata.",
    "catalogue-row-trashed": "A trashed catalogue page requires manual review.",
    "catalogue-row-unusable": "A catalogue lesson could not be normalized.",
    "catalogue-duplicate-identity": "The catalogue contained duplicate lesson identities.",
    "catalogue-root-cause-malformed": "A catalogue lesson had malformed root-cause metadata.",
    "catalogue-provider-timeout": "The trusted catalogue request timed out.",
    "catalogue-provider-connection-error": "The trusted catalogue connection failed.",
    "catalogue-provider-unavailable": "The catalogue provider was unavailable.",
    "catalogue-reader-error": "The trusted catalogue reader failed.",
    "notion-malformed-pagination": "The Notion reader rejected malformed pagination.",
    "notion-malformed-response": "The Notion reader rejected a malformed response.",
    "notion-malformed-output": "The Notion reader rejected malformed output.",
    "notion-adapter-contract-error": "The Notion reader rejected its request contract.",
    "notion-timeout": "The Notion request timed out.",
    "notion-connection-error": "The Notion connection failed.",
    "notion-read-failure": "The Notion read failed.",
    "lesson-read-runtime-error": "The Notion read encountered an internal failure.",
}
_NOTION_HTTP_CATALOGUE_COPY = {
    "notion-http-400": "Notion rejected the request (HTTP 400). Check the configured source and query.",
    "notion-http-401": "Notion did not authenticate the reader (HTTP 401). Check its credential binding.",
    "notion-http-403": "Notion refused access (HTTP 403). Check the read integration's permission.",
    "notion-http-404": "Notion could not find or expose the source (HTTP 404). Check its binding and sharing.",
    "notion-http-429": "Notion rate-limited the read (HTTP 429). Check the provider limit before retrying.",
}


def _catalogue_diagnostic_copy(codes: object) -> str | None:
    """Only render fixed text for recognized catalogue failure codes."""
    if type(codes) is not list:
        return None
    for code in codes:
        if type(code) is not str:
            continue
        message = _CATALOGUE_DIAGNOSTIC_COPY.get(code)
        if message is not None:
            return message
        # The canonical reader emits a bounded HTTP status code, never a body.
        if re.fullmatch(r"notion-http-[1-5][0-9]{2}", code):
            return _NOTION_HTTP_CATALOGUE_COPY.get(code, f"The Notion API returned HTTP {code[-3:]}.")
    return None


def _result_card(
    payload: Mapping[str, object], *, projection: dict | None = None,
    v5: bool = False, v6: bool = False, technical_ci: dict | None = None,
    compact_header: bool = False, lifecycle: bool = False,
) -> str:
    """One compact, native GitHub Markdown card with only public-safe evidence."""
    labels = {
        "sufficient": "Applicable guidance selected",
        "not-needed": "No applicable guidance required",
        "insufficient": "More evidence needed",
        "manual-review": "Manual review needed",
        "rejected": "Request rejected",
        "unavailable-safe-fallback": "Lesson lookup unavailable",
    }
    status = payload.get("status")
    title = labels.get(status if isinstance(status, str) else "", "See the CKR6 evidence")
    selected = payload.get("selected_lesson_ids")
    ids = (
        [item for item in selected[:MAX_HINTS] if isinstance(item, str) and re.fullmatch(r"LL-[1-9][0-9]{0,9}", item)]
        if isinstance(selected, list) else []
    )
    request_id = payload.get("request_comment_id")
    request = "Request unavailable"
    if type(request_id) is int and request_id > 0:
        request = f"[Request #{request_id}](#issuecomment-{request_id})"
        if projection is not None:
            number = payload["issue_number"]
            kind = "pull" if number == projection.get("pr") else "issues"
            request = f"[Request #{request_id}](https://github.com/{GITHUB_REPOSITORY}/{kind}/{number}#issuecomment-{request_id})"
    if payload.get("operation") in ("issue-start", "failed-repair"):
        return _admission_card(
            payload, title=title, ids=ids, request=request,
            projection=projection, v5=v5, v6=v6, technical_ci=technical_ci,
            compact_header=compact_header, lifecycle=lifecycle,
        )
    icon, alert, lead = _card_visual_style(status, bool(ids))
    proposal = payload.get("lesson_proposal")
    publication = proposal.get("publication_review") if isinstance(proposal, Mapping) else None
    review_incomplete = (
        isinstance(publication, Mapping)
        and publication.get("verdict") == "human-review"
        and isinstance(publication.get("reason_codes"), list)
        and "existing-set-incomplete" in publication["reason_codes"]
    )
    catalogue_copy = (
        _catalogue_diagnostic_copy(payload.get("reason_codes"))
        if payload.get("operation") == "lesson-candidate" and review_incomplete else None
    )
    if status == "sufficient" and not ids:
        title = "Lesson selection needs review"
    return "\n".join([
        f"### {icon} CKR6 · {title}", "",
        f"> [!{alert}]", f"> {lead}", "",
        *([
            f"**Catalogue diagnostic:** {catalogue_copy}",
            "**Duplicate review:** Catalogue incomplete. No lesson was selected. "
            "The current evidence cannot establish whether the proposal is new or a duplicate.",
            "**Next step:** Check the trusted read for this failure before repeating duplicate review.",
            "",
        ] if catalogue_copy else []),
        "<details>", "<summary>📚 Lessons</summary>", "",
        *([f"- `{item}`" for item in ids] or ["No lesson IDs in this result."]),
        "", "Selection alone does not verify delivery or use.", "",
        "</details>", "",
        "<details>", "<summary>🔗 Evidence</summary>", "",
        f"{request}. This result does not grant execution or merge permission.", "",
        "</details>",
    ])


def _no_selection_display(payload: Mapping[str, object]) -> tuple[str, str, bool]:
    """Describe a completed check separately from an incomplete or failed lookup."""
    status = payload.get("status")
    codes = payload.get("reason_codes")
    reasons = codes if isinstance(codes, list) else []
    if result_proves_complete_assessment(payload):
        return "No applicable lesson found", "CKR6 completed the required lesson check and found no applicable lesson for this task.", True
    if (
        status == "not-needed" and payload.get("retrieval_required") is False
        and payload.get("notion_read_performed") is False
        and payload.get("selected_lesson_ids") == []
    ):
        return "Lesson lookup not needed", "This request did not require a lesson lookup.", False
    if "lesson-read-incomplete" in reasons:
        return "Lesson lookup incomplete", "The lesson search did not finish. CKR6 cannot confirm whether a lesson applies.", False
    if any(code in reasons for code in (
        "connector-surface-unavailable", "governed-github-route-required",
        "lesson-read-route-unavailable", "lesson-read-timeout", "lesson-read-connection-error",
    )):
        return "Lesson lookup unavailable", "CKR6 could not reach the lesson source. It has not ruled out applicable lessons.", False
    if status == "manual-review":
        return "Manual review needed", "CKR6 could not decide automatically. A reviewer needs to check the lesson evidence.", False
    if status == "unavailable-safe-fallback" or any(
        code in reasons for code in (
            "lesson-retrieval-unavailable-specialized-knowledge-required",
            "lesson-retrieval-unavailable-github-only-fallback",
        )
    ):
        return "Lesson lookup unavailable", "CKR6 could not finish checking lessons. It has not ruled out an applicable lesson.", False
    if "no-relevant-candidate" in reasons:
        return "No lesson selected", "CKR6 did not select a lesson, but has not confirmed that none applies.", False
    return "No lesson selected", "CKR6 did not select a lesson. This result does not explain why.", False


_SELECTION_REASON_COPY = {
    "applicability-evidence-text-match": "The lesson's documented applicability evidence matched this task",
    "definition-case-matched": "A reviewed code-structure condition also matched",
    "target-path-match": "A task file path matched the lesson's documented area",
    "exact-library-match": "The requested library matched this lesson",
    "ecosystem-capability-match": "The task's ecosystem and capabilities matched this lesson",
    "keyword-overlap": "A task keyword matched the lesson; verify relevance before applying it",
    "library-tie-coverage-text-match": "The lesson describes the requested library coverage behavior",
    "pr-refresh-reconciliation-text-match": "The lesson describes the requested PR refresh workflow",
    "notion-writer-readback-text-match": "The lesson covers the requested Notion write-and-readback workflow",
    "github-rest-evidence-text-match": "The lesson concerns GitHub REST evidence checks relevant to this task",
    "executed-revision-evidence-text-match": "The lesson concerns the requested executed-revision evidence check",
    "verified-notion-executor-outcome-match": "The lesson concerns verifying a Notion execution result",
}


def _selection_explanation(codes: object) -> str:
    """Translate only reviewed reason codes; never print provider-supplied prose."""
    if not isinstance(codes, list):
        return "CKR6 selected this lesson, but did not include a displayable reason"
    phrases = [
        _SELECTION_REASON_COPY[code] for code in codes
        if type(code) is str and code in _SELECTION_REASON_COPY
    ]
    return "; ".join(dict.fromkeys(phrases)) if phrases else (
        "CKR6 selected this lesson, but did not include a displayable reason"
    )



def _technical_ci_lines(snapshot: object, *, expected_head: str, expected_pr: int) -> list[str]:
    """Bounded GitHub CI evidence; never claim independent lesson QA."""
    missing = ["**Technical CI:** Exact-head workflow/job evidence not verified."]
    if (type(snapshot) is not dict or set(snapshot) != {"head", "pr", "runs"}
            or snapshot.get("head") != expected_head
            or snapshot.get("pr") != expected_pr or type(snapshot.get("runs")) is not list
            or len(snapshot["runs"]) > 2):
        return missing
    lines = ["**Technical CI (not independent QA):**"]
    allowed = {"Agent OS validation", "CKR6 mutation gate"}
    for run in snapshot["runs"]:
        if (type(run) is not dict or set(run) != {"workflow", "run_id", "attempt",
                "status", "conclusion", "job_count", "skipped_jobs", "problems"}
                or run.get("workflow") not in allowed
                or type(run.get("run_id")) is not int or run["run_id"] < 1
                or type(run.get("attempt")) is not int or run["attempt"] < 1
                or run.get("status") not in {"completed", "queued", "in_progress", "waiting", "pending", "requested"}
                or run.get("conclusion") not in {None, "success", "failure", "cancelled",
                    "skipped", "neutral", "timed_out", "action_required", "startup_failure", "stale"}
                or (run["status"] == "completed") == (run["conclusion"] is None)
                or type(run.get("job_count")) is not int or not 1 <= run["job_count"] <= 100
                or type(run.get("skipped_jobs")) is not int or not 0 <= run["skipped_jobs"] <= run["job_count"]
                or type(run.get("problems")) is not list or len(run["problems"]) > 3):
            return missing
        for job in run["problems"]:
            if (type(job) is not dict or set(job) != {"id", "name", "conclusion"}
                    or type(job.get("id")) is not int or job["id"] < 1
                    or type(job.get("name")) is not str
                    or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./():+-]{0,95}", job["name"]) is None
                    or job.get("conclusion") not in {"failure", "cancelled", "timed_out",
                        "action_required", "startup_failure"}):
                return missing
    if not snapshot["runs"]:
        return missing
    for run in snapshot["runs"]:
        url = f"https://github.com/{GITHUB_REPOSITORY}/actions/runs/{run['run_id']}"
        outcome = run["conclusion"] if run["status"] == "completed" else run["status"]
        lines.append(f"- [{run['workflow']}]({url}): {outcome}; attempt {run['attempt']}; "
                     f"{run['job_count']} jobs, {run['skipped_jobs']} skipped.")
        for job in run["problems"]:
            lines.append(f"  - [{job['name']}]({url}/job/{job['id']}): {job['conclusion']}.")
        if run["conclusion"] != "success" or run["skipped_jobs"]:
            lines.append("  - **CI action:** Inspect the linked run and address failures, "
                         "skips or incomplete checks before rechecking this exact head.")
    lines.append("Technical CI is not evidence of guidance delivery or independent QA.")
    return lines


def _admission_card(
    payload: Mapping[str, object], *, title: str, ids: list[str], request: str,
    projection: dict | None, v5: bool, v6: bool, technical_ci: dict | None = None,
    compact_header: bool = False, lifecycle: bool = False,
) -> str:
    """Separate selection, source links and QA without inventing authority."""
    if lifecycle and not (v6 and compact_header and projection is not None):
        raise ValueError("CKR6 lifecycle card requires compact exact-head evidence")
    from .ckr6_card_evidence import (
        _PUBLIC_SOURCE, render_issue_scope, render_locations,
        render_public_guidance, render_public_verification,
    )

    rows = payload.get("selected_lessons")
    lesson_rows = rows[:MAX_HINTS] if isinstance(rows, list) else []
    anchors = (projection or {}).get("anchors", ())
    lesson_lines = []
    for lesson_id in ids:
        records = [row for row in lesson_rows if isinstance(row, dict) and row.get("lesson_id") == lesson_id]
        codes = records[0].get("selection_reason_codes") if len(records) == 1 else None
        matches = [anchor for anchor in anchors if anchor["lesson"] == lesson_id]
        icon, category, next_step = _lesson_match_category(codes, bool(matches))
        source_verified = (
            v6 and (projection or {}).get("readback", {}).get(lesson_id) == "verified"
        )
        if v6 and matches and source_verified:
            first_match = matches[0]
            next_step = (
                f"Inspect verified changed line {first_match['changed_line']} "
                f"in `{first_match['path']}`; compare it with this lesson's "
                "Guardrail and What To Do Next Time in the private Notion source. "
                "A code match does not prove the guidance was followed."
            )
        elif v6:
            if source_verified:
                next_step = (
                    "Read the verified Notion lesson and compare its guardrail and "
                    "next-time instructions with this PR; no changed-code line has "
                    "been verified for the lesson."
                )
            elif matches:
                first_match = matches[0]
                next_step = (
                    "The Notion source has not been verified for this selection. "
                    f"Changed code line {first_match['changed_line']} in "
                    f"`{first_match['path']}` is verified, but its compliance with "
                    "the private lesson guidance cannot be assessed until the "
                    "source readback succeeds."
                )
            else:
                next_step = (
                    "The Notion source has not been verified for this selection. "
                    "Resolve the source readback before comparing its private "
                    "instructions with this PR; no changed-code line is verified."
                )
        why = _selection_explanation(codes)
        if v6 and projection is not None and "matches" in projection and "match_basis" not in projection:
            terms = projection["matches"].get(lesson_id)
            if terms:
                why = "The lesson's reviewed applicability matched public task signals: " + ", ".join(
                    f"`{term}`" for term in terms
                )
            elif isinstance(codes, list) and "applicability-evidence-text-match" in codes:
                why += "; specific public match details were not verified"
        match_evidence = []
        # The optional signed projection adds evidence, not a new reason.
        basis = ((projection or {}).get("match_basis", {}).get(lesson_id)
                 if v6 else None)
        if basis is not None:
            cases = ", ".join(str(case["case_index"] + 1) for case in basis["matched_cases"])
            terms = ", ".join(f"`{term}`" for term in basis["matched_terms"])
            match_evidence = [
                f"**Matched case:** {cases}", "",
                f"**Matched task terms:** {terms}", "",
            ]
            if lifecycle and len(basis["matched_cases"]) == 1 and len(basis["matched_terms"]) == 2:
                # The selector's minimum (two shared tokens in one case) is a
                # lexical overlap, not evidence that the lesson's situation applies.
                match_evidence += [
                    "**Match strength:** Minimum lexical overlap: two task terms in one "
                    "documented case. Confirm the lesson's situation applies before using "
                    "it; if it does not, record it as reviewed and not material.", "",
                ]
        lesson_lines.extend([
            f"#### {icon} Lesson {lesson_id} · {category}", "",
            f"**Why selected:** {why}.", "",
            *match_evidence,
        ])
        if projection is not None and "public_guidance" in projection:
            lesson_lines.extend(
                render_public_guidance(projection, lesson_id)
                or ["**What to check:** No approved Notion guidance is shown for this lesson.", ""]
            )
            lesson_lines.extend([
                render_public_verification(projection, lesson_id, has_changed_line=bool(matches)), "",
            ])
        else:
            lesson_lines.extend([f"**Review focus:** {next_step}", ""])
        if matches:
            first = matches[0]
            kind = "function" if first["kind"] == "function_definition" else "class"
            lesson_lines.extend([
                f"**Code evidence:** The PR changes the {kind} `{first['name']}` in"
                f" `{first['path']}`. See the verified line link under Evidence."
                " A code match does not prove the lesson was followed.", "",
            ])
        else:
            lesson_lines.extend([
                "**Code evidence:** No changed code line has been verified for this lesson.", "",
            ])

    refs = payload.get("canonical_github_refs")
    context = []
    if projection is None and isinstance(refs, list):
        for ref in refs[:MAX_HINTS]:
            if isinstance(ref, str) and _PUBLIC_SOURCE.fullmatch(ref):
                # The public-ref regex already guarantees a final kind/number pair.
                kind, number = ref.rsplit("/")[-2:]
                label = "Issue" if kind == "issues" else "PR"
                line = f"- [{label} #{number}]({ref})"
                if line not in context:
                    context.append(line)

    why_heading = "📚 Lessons and match reasons"
    proposal = []
    locations = render_locations(GITHUB_REPOSITORY, projection, ids) if projection is not None else []
    issue_context = (render_issue_scope(GITHUB_REPOSITORY, projection)
                     if projection is not None and "anchors" in projection else [])
    # A canonical selection receipt does not contain the private Notion page URL.
    # The separate verified selected-row read is optional and may fail closed.
    # Do not let a missing presentation projection masquerade as a no-match.
    # Derive source presence from authenticated typed readback, not Markdown.
    source_readback = (projection or {}).get("readback", {})
    has_verified_source = any(
        source_readback.get(lesson_id) == "verified" for lesson_id in ids
    )
    source_status = (
        "**Lesson source:** Original Notion link was not verified in this result. "
        "The selected lesson ID is not a Notion URL; a trusted selected-row "
        "readback is required."
        if v5 and ids and not has_verified_source
        else None
    )
    if not ids:
        title, explanation, complete_no_match = _no_selection_display(payload)
        lesson_lines = [explanation]
        if complete_no_match:
            proposal = [
                "A new lesson requires independently reviewed reusable evidence for this task and commit.",
                f"[Review how to propose a lesson](https://github.com/{GITHUB_REPOSITORY}/blob/main/"
                "08_Tooling/agent-os-execution-service/CKR6_GITHUB_BRIDGE.md#learning-loop-operations-3418)"
                " (instructions only; this link does not create a lesson).",
            ]

    icon, alert, lead = _card_visual_style(payload.get("status"), bool(ids))
    if payload.get("status") == "sufficient" and not ids:
        title = "Lesson selection needs review"
    qa_action = (
        "Review the changed code links against the selected lessons; a match does not prove compliance."
        if any(anchor["lesson"] in ids for anchor in anchors)
        else "Read the selected lessons and review the PR changes manually; no changed-line link was verified."
        if ids else "No lesson-specific code link is available for this result."
    )
    if v6 and ids:
        has_code_anchor = any(anchor["lesson"] in ids for anchor in anchors)
        all_sources_verified = all(
            (projection or {}).get("readback", {}).get(lesson_id) == "verified"
            for lesson_id in ids
        )
        qa_action = (
            "Resolve unverified selected-lesson source readbacks before "
            "reviewing private guidance or claiming lesson compliance."
            if not all_sources_verified else
            "Review the linked changed-code line against the verified lesson "
            "instructions in protected context; obtain independent exact-head "
            "QA before claiming compliance."
            if has_code_anchor else
            "Review the verified Notion source against the exact PR/head; "
            "obtain changed-code evidence and independent QA before claiming compliance."
        )
    # The v9 card is an actionable review handoff, not a Coder provider receipt.
    # Keep the use/QA obligation once per card; the original selected source
    # and its guardrail remain displayed per lesson above.
    application_steps = []
    if projection is not None and "public_guidance" in projection and ids:
        application_steps = [
            "**Coder handoff:** Read the approved next-time instructions and guardrails "
            "before changing code. Source verification and prompt construction "
            "do not prove the coding provider received or applied them.", "",
            "**Implementation evidence:** Explain how each selected lesson changed "
            "the approach or why it was skipped. Link the code and behavioral tests. "
            "Record the existing `agent-os-lesson-receipt:v1` with the exact CKR6 "
            "result comment ID, lesson ID, source revision, applied/skipped decision, "
            "and GitHub outcome reference. A receipt is a claim, not proof.", "",
            "**Guardrail QA:** Independent QA must evaluate the guardrail against "
            "the exact PR head and relevant tests. Only independently verified "
            "approved CKR6 fulfillment criteria establish that check; "
            "passing CI or Coder self-report does not prove application.", "",
            "**Application status:** Not verified by this selection card.", "",
        ]
    timing = [
        f"**Selection timing:** Requested for existing PR #{projection['pr']} head "
        f"`{projection['head'][:12]}`. That code existed before this selection, so "
        "this card supports review; it is not evidence of guidance before coding.", "",
    ] if lifecycle else []
    return "\n".join([
        f"### {icon} CKR6 · {title}", "",
        *timing,
        *([] if compact_header and ids else [f"> [!{alert}]", f"> {lead}", ""]),
        *([] if compact_header and ids else [
            "**Before coding:** Review the selected guidance; selection alone does not prove use."
            if ids else "**Before coding:** No lesson was selected in this result.", ""
        ]),
        "<details>", f"<summary>{why_heading}</summary>", "",
        *lesson_lines, "</details>", "",
        "<details>", "<summary>🔗 Evidence and source links</summary>", "",
        f"**CKR6 request:** {request}", "",
        *context[:4], *([""] + locations if locations else []),
        *(["", source_status] if source_status else []),
        *([""] + issue_context if issue_context else []), "", "</details>", "",
        "<details>", "<summary>🧪 QA and next steps</summary>", "",
        *(_technical_ci_lines(technical_ci, expected_head=projection["head"], expected_pr=projection["pr"])
          + [""] if v6 and projection is not None else []),
        *([
            "**Guidance delivery:** Not verified in this card. A source readback "
            "does not establish provider receipt or application.", "",
        ] if v6 and ids else []),
        "**Independent QA:** Not verified in this result. Passing CI alone does not establish lesson compliance.", "",
        *application_steps,
        f"**Next step:** {qa_action}", "",
        *proposal, "", "</details>",
    ])


def _card_result_body(
    payload: Mapping[str, object], serialized: str, *, projection: dict | None = None,
    v5: bool = False, v6: bool = False, technical_ci: dict | None = None,
    compact_header: bool | None = None, lifecycle: bool | None = None,
) -> str:
    # Standard base64 cannot terminate an HTML comment or add Markdown syntax.
    encoded = base64.b64encode(serialized.encode()).decode()
    evidence = ""
    if projection is not None:
        from .ckr6_card_evidence import validate_projection

        validate_projection(projection, payload)
        if (v5 and v6) or (v5 or v6) != ("readback" in projection):
            raise ValueError("CKR6 card version does not match its evidence")
        if v5 and "pr" in projection or v6 and "pr" not in projection:
            raise ValueError("CKR6 card evidence scope does not match its version")
        data = base64.b64encode(_canonical_result_json(projection).encode()).decode()
        evidence = "\n" + _CARD_PROJECTION_PREFIX + data + _CARD_PAYLOAD_SUFFIX
    # v6 postback technical CI is a separately encoded presentation-only
    # observation. It is never part of the selected-source MAC or result.
    if technical_ci is not None:
        if not v6 or projection is None:
            raise ValueError("CKR6 technical CI requires v6 evidence")
        if _technical_ci_lines(
            technical_ci, expected_head=projection["head"], expected_pr=projection["pr"],
        ) == ["**Technical CI:** Exact-head workflow/job evidence not verified."]:
            # An empty valid observation is allowed and explicitly unavailable.
            if not (
                type(technical_ci) is dict and technical_ci == {
                    "head": projection["head"], "pr": projection["pr"], "runs": [],
                }
            ):
                raise ValueError("CKR6 technical CI observation is invalid")
        ci_json = _canonical_result_json(technical_ci)
        if len(ci_json.encode("utf-8")) > 8192:
            raise ValueError("CKR6 technical CI observation exceeds budget")
        encoded_ci = base64.b64encode(ci_json.encode()).decode()
        evidence += "\n" + _CARD_TECHNICAL_CI_PREFIX + encoded_ci + _CARD_PAYLOAD_SUFFIX
    # Keep historical v6 bytes unchanged. New evidence needs its own marker
    # because readers compare the complete canonical rendering.
    if compact_header is None:
        # New exact-head cards state selection timing (v10, or v9 when
        # approved public guidance is present). Readers pass the historical
        # header explicitly, so v6/v7/v8 comments keep their original bytes.
        lifecycle = bool(v6 and projection is not None)
        compact_header = lifecycle or bool(projection and "public_guidance" in projection)
    marker = (
        _CARD_PUBLIC_GUIDANCE_PREFIX if projection is not None and "public_guidance" in projection else
        _CARD_V10_PREFIX if lifecycle else
        _CARD_V8_PREFIX if compact_header else
        _CARD_V7_PREFIX if v6 and projection and (
            "match_basis" in projection or "matches" in projection
        ) else
        _CARD_V6_PREFIX if v6 else _CARD_V5_PREFIX if v5 else _CARD_PAYLOAD_PREFIX
    )
    return (
        CKR6_RESULT_MARKER + "\n" + marker + encoded
        + _CARD_PAYLOAD_SUFFIX + evidence + "\n\n"
        + _result_card(payload, projection=projection, v5=v5 or v6, v6=v6,
                       technical_ci=technical_ci, compact_header=compact_header,
                       lifecycle=lifecycle)
    )


def serialize_ckr6_result_comment(
    result: Mapping[str, object], *, request_comment_id: int, presentation_card: bool = False,
    card_projection: dict | None = None, technical_ci: dict | None = None,
) -> str:
    """Serialize one bounded CKR6 result as a host-consumable issue comment.

    The comment is the machine-consumable ChatGPT boundary for the finite
    GitHub ingress (#2851): canonical compact JSON after a marker, with an
    opt-in card wrapper once readers support it. The wrapper hides the same
    public receipt, not secret data. It never starts with COMMAND_PREFIX, so the
    postback cannot retrigger the ingress workflow. Only RESULT_FIELDS are
    carried; anything else fails closed instead of being passed through.
    """
    if type(result) is not dict:
        raise TypeError("result must be a dict")
    if type(request_comment_id) is not int or request_comment_id < 1:
        raise ValueError("request_comment_id must be a positive integer")
    unknown = set(result) - RESULT_FIELDS
    if unknown:
        raise ValueError(f"result carries unexpected fields: {sorted(unknown)}")
    payload = {**result, "request_comment_id": request_comment_id}
    serialized = _canonical_result_json(payload)
    body = CKR6_RESULT_MARKER + "\n" + serialized
    if len(body.encode("utf-8")) > MAX_RESULT_COMMENT_BYTES:
        raise _ResultCommentTooLarge("serialized CKR6 result exceeds the bounded comment size")
    if not presentation_card:
        return body
    try:
        source_proof = isinstance(card_projection, dict) and "readback" in card_projection
        v6 = source_proof and "pr" in card_projection
        v5 = source_proof and not v6
        card = _card_result_body(payload, serialized, projection=card_projection, v5=v5, v6=v6, technical_ci=technical_ci)
        if len(card.encode("utf-8")) > 2 * MAX_RESULT_COMMENT_BYTES:
            print("ckr6-card: render-too-large", file=sys.stderr)
            return body
        return card
    except Exception:
        # A presentation-only import, validation, or renderer failure must not
        # prevent the original machine receipt from being posted and consumed.
        print("ckr6-card: render-unavailable", file=sys.stderr)
        return body


def parse_ckr6_result_comment(body: object) -> dict[str, object]:
    """Parse one CKR6 result comment back into its bounded payload.

    Accept the legacy two-line receipt or the canonical card wrapper. Both
    contain the same compact JSON and neither establishes provenance. A missing result comment is
    ``result-not-returned`` evidence, never an admission.
    """
    if type(body) is not str:
        raise TypeError("comment body must be str")
    prefix = CKR6_RESULT_MARKER + "\n"
    if not body.startswith(prefix):
        raise ValueError("comment is not a CKR6 result comment")
    serialized = body[len(prefix):]
    is_v5 = serialized.startswith(_CARD_V5_PREFIX)
    is_v9 = serialized.startswith(_CARD_PUBLIC_GUIDANCE_PREFIX)
    is_v10 = serialized.startswith(_CARD_V10_PREFIX)
    is_v8 = serialized.startswith(_CARD_V8_PREFIX)
    is_v7 = serialized.startswith(_CARD_V7_PREFIX)
    is_v6 = is_v10 or is_v8 or is_v7 or serialized.startswith(_CARD_V6_PREFIX)
    is_card = is_v9 or is_v5 or is_v6 or serialized.startswith(_CARD_PAYLOAD_PREFIX)
    if is_card:
        if len(body.encode("utf-8")) > 2 * MAX_RESULT_COMMENT_BYTES:
            raise ValueError("CKR6 result card exceeds the bounded comment size")
        data_line = serialized.partition("\n")[0]
        if not data_line.endswith(_CARD_PAYLOAD_SUFFIX):
            raise ValueError("CKR6 result card data is malformed")
        # Slice by the marker that introduced this card, whatever its version width.
        encoded = data_line[_CARD_MARKER.match(data_line).end():-len(_CARD_PAYLOAD_SUFFIX)]
        try:
            serialized = base64.b64decode(encoded, validate=True).decode()
        except ValueError as exc:
            raise ValueError("CKR6 result card data is malformed") from exc
        if len(prefix.encode("utf-8")) + len(serialized.encode("utf-8")) > MAX_RESULT_COMMENT_BYTES:
            raise ValueError("CKR6 result card payload exceeds the bounded comment size")
    elif body.count("\n") != 1:
        raise ValueError("CKR6 result comment must contain exactly two lines")
    try:
        payload = json.loads(serialized)
        if type(payload) is not dict or _canonical_result_json(payload) != serialized:
            raise ValueError("CKR6 result payload must be canonical compact JSON")
    except RecursionError:
        raise ValueError("CKR6 result payload nesting exceeds parser limits") from None
    projection = None
    technical_ci = None
    if is_card:
        _, _, after_payload = body.partition("\n")[2].partition("\n")
        evidence_line = after_payload.partition("\n")[0]
        if evidence_line.startswith(_CARD_PROJECTION_PREFIX) and evidence_line.endswith(_CARD_PAYLOAD_SUFFIX):
            encoded = evidence_line[len(_CARD_PROJECTION_PREFIX):-len(_CARD_PAYLOAD_SUFFIX)]
            try:
                projection = json.loads(base64.b64decode(encoded, validate=True).decode())
            except (ValueError, RecursionError) as exc:
                raise ValueError("CKR6 card evidence is malformed") from exc
        if is_v9:
            if type(projection) is not dict or "public_guidance" not in projection or "readback" not in projection:
                raise ValueError("CKR6 v9 requires approved-guidance evidence")
            is_v6 = "pr" in projection
            is_v5 = not is_v6
        elif isinstance(projection, dict) and "public_guidance" in projection:
            raise ValueError("CKR6 public guidance requires v9 marker")
        if evidence_line.startswith(_CARD_PROJECTION_PREFIX):
            next_line = after_payload.partition("\n")[2].partition("\n")[0]
            if next_line.startswith(_CARD_TECHNICAL_CI_PREFIX):
                if not is_v6 or not next_line.endswith(_CARD_PAYLOAD_SUFFIX):
                    raise ValueError("CKR6 technical CI data is malformed")
                encoded_ci = next_line[
                    len(_CARD_TECHNICAL_CI_PREFIX):-len(_CARD_PAYLOAD_SUFFIX)
                ]
                if not 0 < len(encoded_ci) <= 11000:
                    raise ValueError("CKR6 technical CI data exceeds budget")
                try:
                    decoded = base64.b64decode(encoded_ci, validate=True).decode()
                    if len(decoded.encode("utf-8")) > 8192:
                        raise ValueError("CKR6 technical CI data exceeds budget")
                    technical_ci = json.loads(decoded)
                    if _canonical_result_json(technical_ci) != decoded:
                        raise ValueError("CKR6 technical CI data is not canonical")
                except (ValueError, RecursionError, TypeError) as exc:
                    raise ValueError("CKR6 technical CI data is malformed") from exc
    if is_card:
        if (is_v5 or is_v6) and (projection is None or "readback" not in projection):
            raise ValueError("CKR6 source card requires authenticated source evidence")
        if is_v5 and isinstance(projection, dict) and "pr" in projection:
            raise ValueError("CKR6 v5 card cannot claim exact PR scope")
        if is_v6 and isinstance(projection, dict) and "pr" not in projection:
            raise ValueError("CKR6 v6 card requires exact PR scope")
        if not (is_v5 or is_v6) and isinstance(projection, dict) and "readback" in projection:
            raise ValueError("CKR6 v4 card cannot carry source evidence")
        # The presentation must be the exact canonical rendering for its wire
        # version. This rejects changed visible labels as well as tampered
        # evidence, without changing the original v4 bytes.
        expected = _card_result_body(
            payload, serialized, projection=projection, v5=is_v5, v6=is_v6,
            technical_ci=technical_ci, compact_header=is_v8 or is_v9 or is_v10,
            lifecycle=is_v10 or (is_v9 and is_v6),
        )
        if expected != body:
            raise ValueError("CKR6 result card does not match its canonical payload")
    return payload


# R07/P1: trusted, exact request/result consumption (#2425 / #2851).
#
# ``parse_ckr6_result_comment`` deliberately stays a pure syntax check: it
# proves neither who wrote a comment nor which request it answers. A host must
# consume through ``consume_ckr6_result_comment`` (one GitHub comment resource)
# or ``select_ckr6_result_comment`` (a bounded list of comment resources). Both
# take the GitHub issue-comment *record* (``id``, ``user``, ``created_at``,
# location) rather than a bare body, fail closed with ``ValueError``, and never
# authorize anything: a consumed result is evidence for the host's governed
# decision, never a repository write/merge/closure grant.
#
# Producer provenance boundary (documented limitation): the strongest check the
# GitHub comment record supports is the server-assigned author identity
# (login, numeric account id, Bot type, and the ``github-actions`` app when the
# REST record carries it) plus exact issue/repository location and creation
# order against the request. This proves the comment was posted by the GitHub
# Actions bot account; it does NOT prove WHICH workflow/job posted it. Any
# other workflow in this repository holding ``issues: write`` posts under the
# same identity, and the result carries no run identifier. Never describe this
# as per-workflow or cryptographic authentication.
CKR6_PRODUCER_LOGIN = "github-actions[bot]"
CKR6_PRODUCER_ACCOUNT_ID = 41898282
CKR6_PRODUCER_ACCOUNT_TYPE = "Bot"
CKR6_PRODUCER_APP_SLUG = "github-actions"

_AUTHORITY_FLAGS = (
    "execution_authorized",
    "github_writes_authorized",
    "merge_authorized",
    "closure_authorized",
    "side_effects_performed",
)
# Mirrors ISSUE_START_LESSON_PREFLIGHT.md "Admission signal".
_ISSUE_START_ADMITTING = frozenset({"not-needed", "sufficient"})
# Mirrors RetryReentryOutcome admitting values (failed-repair-lesson-reentry.md).
_RETRY_ADMITTING = frozenset({"consumed", "not-material"})
# Canonical activate_repair_retry_lessons._retry_outcome mapping; preserve
# blocked results as STOP evidence, including early unbound manual-review.
_RETRY_OUTCOME_BY_STATUS = {
    "sufficient": "consumed",
    "not-needed": "not-material",
    "insufficient": "unavailable-or-failed",
    "manual-review": "unavailable-or-failed",
    "unavailable-safe-fallback": "unavailable-or-failed",
}
# Operation of the bridge's bounded infrastructure fallback (_fallback_result).
_FALLBACK_OPERATION = "unknown"
_FALLBACK_REASON = "ckr6-result-unavailable"


def _expected_id(value: object, name: str) -> int:
    if type(value) is not int or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _utc(value: object, name: str) -> datetime:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{name} must be an ISO-8601 timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must carry a UTC offset")
    return parsed


def _trusted_result_body(
    comment: object,
    *,
    expected_request_comment_id: int,
    expected_request_created_at: object,
    expected_issue_number: int,
    expected_repository: str,
    expected_target_kind: str = "issue",
) -> str:
    """Return the body of a comment only if its GitHub record is trusted.

    ``expected_target_kind`` is ``"issue"`` for an ordinary issue and
    ``"pr"`` for a top-level PR Conversation comment. The REST
    ``issue_url`` stays ``/issues/N`` for both kinds, while the HTML
    location is kind-exact: ``/issues/N`` for issues, ``/pull/N`` for PRs.
    A cross-target location is refused, never coerced.
    """
    if expected_target_kind not in ("issue", "pr"):
        raise ValueError("expected_target_kind must be issue or pr")
    if not isinstance(comment, Mapping):
        raise ValueError("CKR6 result comment record must be a mapping")
    comment_id = comment.get("id")
    if type(comment_id) is not int or isinstance(comment_id, bool) or comment_id < 1:
        raise ValueError("CKR6 result comment record is missing a valid id")
    body = comment.get("body")
    if type(body) is not str:
        raise ValueError("CKR6 result comment record is missing its body")
    user = comment.get("user")
    if not isinstance(user, Mapping):
        raise ValueError("CKR6 result comment record is missing its author")
    account_id = user.get("id")
    if (
        user.get("login") != CKR6_PRODUCER_LOGIN
        or type(account_id) is not int
        or isinstance(account_id, bool)
        or account_id != CKR6_PRODUCER_ACCOUNT_ID
    ):
        raise ValueError("CKR6 result comment was not produced by the trusted producer")
    if user.get("type") is not None and user.get("type") != CKR6_PRODUCER_ACCOUNT_TYPE:
        raise ValueError("CKR6 result comment author is not a Bot account")
    app = comment.get("performed_via_github_app")
    if app is not None and (
        not isinstance(app, Mapping) or app.get("slug") != CKR6_PRODUCER_APP_SLUG
    ):
        raise ValueError("CKR6 result comment was not posted via the GitHub Actions app")
    issue_url = comment.get("issue_url")
    html_url = comment.get("html_url")
    if issue_url is None and html_url is None:
        raise ValueError("CKR6 result comment record carries no issue location")
    if issue_url is not None and issue_url != (
        f"https://api.github.com/repos/{expected_repository}/issues/{expected_issue_number}"
    ):
        raise ValueError("CKR6 result comment location does not match the pending request")
    if html_url is not None:
        # GitHub's HTML location for a PR Conversation comment is
        # /pull/N#issuecomment-ID, while its REST issue_url stays /issues/N.
        # The expected form is exact per target kind; an /issues/N HTML
        # location never satisfies a PR target, nor /pull/N an issue target.
        if expected_target_kind == "pr":
            expected_html_url = (
                f"https://github.com/{expected_repository}/pull/{expected_issue_number}"
                f"#issuecomment-{comment_id}"
            )
        else:
            expected_html_url = (
                f"https://github.com/{expected_repository}/issues/{expected_issue_number}"
                f"#issuecomment-{comment_id}"
            )
        if html_url != expected_html_url:
            raise ValueError("CKR6 result comment location does not match the pending request")
    created = _utc(comment.get("created_at"), "created_at")
    if created < _utc(expected_request_created_at, "expected_request_created_at"):
        raise ValueError("CKR6 result comment predates the pending request")
    if comment_id <= expected_request_comment_id:
        raise ValueError("CKR6 result comment predates the pending request")
    # GitHub always reports ``updated_at``; an absent value cannot prove the
    # record is unedited, so it fails closed exactly like an edited record.
    # This is the single owner of producer-record unedited proof for every
    # consumer (mutation gate, MCP host tool, model gateway, learning loop).
    updated = comment.get("updated_at")
    if updated is None or _utc(updated, "updated_at") != created:
        raise ValueError("CKR6 result comment was edited after creation")
    return body


def _check_admission_semantics(payload: Mapping[str, object], operation: str) -> None:
    status = payload.get("status")
    admissible = payload.get("substantial_hypothesis_admissible")
    mutation = payload.get("mutation_admissible")
    if operation == "issue-start":
        if type(admissible) is not bool:
            raise ValueError("CKR6 result admission flag must be a boolean")
        if mutation not in (None, False):
            raise ValueError("issue-start result must not claim mutation admission")
        if type(status) is not str:
            raise ValueError("CKR6 result status must be a string")
        # Older producers marked fallback admissible. Keep it as STOP evidence.
        if status != "unavailable-safe-fallback" and admissible != (status in _ISSUE_START_ADMITTING):
            raise ValueError("CKR6 result status contradicts its admission flag")
    elif operation == "failed-repair":
        if admissible not in (None, False):
            raise ValueError("failed-repair result must not claim first-hypothesis admission")
        if type(mutation) is not bool:
            raise ValueError("CKR6 result admission flag must be a boolean")
        if type(status) is not str or status not in _RETRY_OUTCOME_BY_STATUS:
            raise ValueError("CKR6 result status contradicts its admission flag")
        outcome = payload.get("retry_reentry_outcome")
        # An unbound read route emits manual-review without a retry outcome;
        # that explicit blocked result is still valid STOP evidence.
        unbound_stop = (
            status == "manual-review" and outcome is None and mutation is False
        )
        if outcome != _RETRY_OUTCOME_BY_STATUS[status] and not unbound_stop:
            raise ValueError("CKR6 result status contradicts its admission flag")
        if mutation and outcome not in _RETRY_ADMITTING:
            raise ValueError("CKR6 result status contradicts its admission flag")
    else:
        if admissible not in (None, False) or mutation not in (None, False):
            raise ValueError("learning result must not claim admission")


def consume_ckr6_result_comment(
    comment: object,
    *,
    expected_request_comment_id: int,
    expected_request_created_at: str,
    expected_issue_number: int,
    expected_repository: str,
    expected_operation: str,
    expected_attempt_id: str | None = None,
    expected_target_kind: str = "issue",
) -> dict[str, object]:
    """Consume one trusted CKR6 result comment as the answer to a pending request.

    ``comment`` is the GitHub issue-comment record. The producer must be the
    GitHub Actions bot account (see the provenance boundary above), located in
    the pending request's issue and created after the request. The payload must
    use only ``RESULT_FIELDS`` plus ``request_comment_id``, match the expected
    operation, carry five explicit false authority flags, keep status and
    admission flags consistent, and (failed-repair) name the exact current
    attempt. A valid blocked result is returned as STOP evidence, not rejected;
    ``ckr6_result_admits_boundary`` turns it into a decision. Raises
    ``ValueError`` otherwise. ``expected_target_kind`` is ``"issue"`` for an
    ordinary issue and ``"pr"`` for a top-level PR Conversation comment; the
    HTML location must match that kind exactly.
    """
    expected_request_comment_id = _expected_id(
        expected_request_comment_id, "expected_request_comment_id"
    )
    expected_issue_number = _expected_id(expected_issue_number, "expected_issue_number")
    if type(expected_repository) is not str or not expected_repository.strip():
        raise ValueError("expected_repository must be non-empty exact text")
    if type(expected_operation) is not str or expected_operation not in OPERATIONS:
        raise ValueError("expected_operation must be a supported CKR6 operation")
    if expected_target_kind not in ("issue", "pr"):
        raise ValueError("expected_target_kind must be issue or pr")
    if expected_attempt_id is not None and (
        type(expected_attempt_id) is not str or not expected_attempt_id.strip()
    ):
        raise ValueError("expected_attempt_id must be non-empty exact text")

    body = _trusted_result_body(
        comment,
        expected_request_comment_id=expected_request_comment_id,
        expected_request_created_at=expected_request_created_at,
        expected_issue_number=expected_issue_number,
        expected_repository=expected_repository,
        expected_target_kind=expected_target_kind,
    )
    payload = parse_ckr6_result_comment(body)
    unknown = set(payload) - RESULT_FIELDS - {"request_comment_id"}
    if unknown:
        raise ValueError("CKR6 result carries unexpected fields")

    request_comment_id = payload.get("request_comment_id")
    if type(request_comment_id) is not int or isinstance(request_comment_id, bool):
        raise ValueError("CKR6 result is missing request_comment_id")
    if request_comment_id != expected_request_comment_id:
        raise ValueError(
            "CKR6 result request_comment_id does not match the pending request"
        )
    if payload.get("issue_number") != expected_issue_number:
        raise ValueError("CKR6 result issue_number does not match the pending request")
    if payload.get("repository") != expected_repository:
        raise ValueError("CKR6 result repository does not match the pending request")
    for flag in _AUTHORITY_FLAGS:
        if payload.get(flag) is not False:
            raise ValueError("CKR6 result carries forbidden authority")

    operation = payload.get("operation")
    if operation == _FALLBACK_OPERATION:
        # The generic fallback has no attempt_id. It cannot satisfy a
        # failed-repair retry boundary, even as STOP evidence for that attempt.
        if expected_operation == "failed-repair":
            raise ValueError("CKR6 fallback cannot satisfy a failed-repair attempt")
        # For issue-start (and non-retry learning operations), a valid
        # infrastructure fallback remains explicit STOP evidence.
        if (
            payload.get("status") != "manual-review"
            or payload.get("reason_codes") != [_FALLBACK_REASON]
            or payload.get("substantial_hypothesis_admissible") is not False
            or payload.get("mutation_admissible") is not False
            or payload.get("selected_lesson_ids") != []
        ):
            raise ValueError("CKR6 fallback result is not a valid blocked result")
        return payload
    if type(operation) is not str or operation not in OPERATIONS:
        raise ValueError("CKR6 result operation is unsupported")
    if operation != expected_operation:
        raise ValueError("CKR6 result operation does not match the pending request")
    if operation == "failed-repair":
        if expected_attempt_id is None:
            raise ValueError("failed-repair result requires expected_attempt_id")
        attempt_id = payload.get("attempt_id")
        if type(attempt_id) is not str or not attempt_id.strip():
            raise ValueError("CKR6 result is missing attempt_id for the failed-repair request")
        if attempt_id != expected_attempt_id:
            raise ValueError(
                "CKR6 result attempt_id does not match the current failed attempt"
            )
    _check_admission_semantics(payload, operation)
    return payload


def select_ckr6_result_comment(
    comments: object,
    *,
    expected_request_comment_id: int,
    expected_request_created_at: str,
    expected_issue_number: int,
    expected_repository: str,
    expected_operation: str,
    expected_attempt_id: str | None = None,
    expected_target_kind: str = "issue",
) -> dict[str, object]:
    """Select the exactly-one trusted CKR6 result answering a pending request.

    Scans a bounded iterable of GitHub issue-comment records. Non-result
    comments are ignored. Candidates whose record is untrusted (wrong producer,
    location, timing, or malformed metadata) or unparsable are discarded
    BEFORE deduplication, so a forged comment can neither satisfy the request
    nor force an ambiguity. Fails closed when no trusted result answers the
    request (``result-not-returned``) or when two distinct trusted payloads
    claim it. Identical duplicates collapse to one. The selection is then bound
    through ``consume_ckr6_result_comment``. ``expected_target_kind`` is
    ``"issue"`` for an ordinary issue and ``"pr"`` for a top-level PR
    Conversation comment; the HTML location must match that kind exactly.
    """
    if comments is None or isinstance(comments, (str, bytes, Mapping)):
        raise TypeError("comments must be an iterable of comment records")
    expected_request_comment_id = _expected_id(
        expected_request_comment_id, "expected_request_comment_id"
    )
    expected_issue_number = _expected_id(expected_issue_number, "expected_issue_number")
    if expected_target_kind not in ("issue", "pr"):
        raise ValueError("expected_target_kind must be issue or pr")
    distinct: dict[str, Mapping[str, object]] = {}
    for comment in comments:
        if not isinstance(comment, Mapping):
            continue
        body = comment.get("body")
        if type(body) is not str or not body.startswith(CKR6_RESULT_MARKER + "\n"):
            continue
        try:
            _trusted_result_body(
                comment,
                expected_request_comment_id=expected_request_comment_id,
                expected_request_created_at=expected_request_created_at,
                expected_issue_number=expected_issue_number,
                expected_repository=expected_repository,
                expected_target_kind=expected_target_kind,
            )
            parsed = parse_ckr6_result_comment(body)
        except (TypeError, ValueError):
            continue
        if parsed.get("request_comment_id") != expected_request_comment_id:
            continue
        distinct[_canonical_result_json(parsed)] = comment
    if not distinct:
        raise ValueError("CKR6 result not returned for the pending request")
    if len(distinct) > 1:
        raise ValueError("ambiguous CKR6 result for the pending request")
    return consume_ckr6_result_comment(
        next(iter(distinct.values())),
        expected_request_comment_id=expected_request_comment_id,
        expected_request_created_at=expected_request_created_at,
        expected_issue_number=expected_issue_number,
        expected_repository=expected_repository,
        expected_operation=expected_operation,
        expected_attempt_id=expected_attempt_id,
        expected_target_kind=expected_target_kind,
    )



def consume_approved_public_guidance_comment(
    comment: object,
    *,
    transport: Any,
    reader: Any,
    request_body: str,
    selector_created: str,
    expected_request_comment_id: int,
    expected_request_created_at: str,
    expected_issue_number: int,
    expected_repository: str,
    expected_target_kind: str = "issue",
) -> dict[str, dict[str, str]]:
    """Read only public-approved guidance from an independently proven v9 card.

    A selected lesson without a public disclosure approval is never exposed.
    All selected lessons must have approved text or the read fails closed.
    Reading guidance is not proof it reached or changed a coding model.
    """
    payload = consume_ckr6_result_comment(
        comment,
        expected_request_comment_id=expected_request_comment_id,
        expected_request_created_at=expected_request_created_at,
        expected_issue_number=expected_issue_number,
        expected_repository=expected_repository,
        expected_operation="issue-start",
        expected_target_kind=expected_target_kind,
    )
    if payload.get("status") != "sufficient" or not ckr6_result_admits_boundary(payload):
        raise ValueError("CKR6 guidance requires an admitted sufficient result")

    body = cast(Mapping[str, Any], comment)["body"]
    lines = body.splitlines()
    if len(lines) < 3 or not lines[1].startswith(_CARD_PUBLIC_GUIDANCE_PREFIX):
        raise ValueError("CKR6 guidance was not approved for public postback")
    line = lines[2]
    if not line.startswith(_CARD_PROJECTION_PREFIX) or not line.endswith(_CARD_PAYLOAD_SUFFIX):
        raise ValueError("CKR6 public guidance projection missing")
    encoded = line[len(_CARD_PROJECTION_PREFIX):-len(_CARD_PAYLOAD_SUFFIX)]
    try:
        projection = json.loads(base64.b64decode(encoded, validate=True).decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("CKR6 public guidance projection invalid") from exc

    from .ckr6_card_evidence import validate_projection
    from .ckr6_producer_verification import verify_producer

    try:
        validate_projection(projection, payload)
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError("CKR6 public guidance selection identity invalid") from exc
    published = projection.get("public_guidance")
    selected_ids = payload.get("selected_lesson_ids")
    if (
        type(published) is not dict or type(selected_ids) is not list
        or not selected_ids or set(published) != set(selected_ids)
    ):
        raise ValueError("CKR6 public guidance does not cover all selected lessons")

    verified_comment_id = verify_producer(
        transport, reader,
        thread=expected_issue_number,
        kind=expected_target_kind,
        request_id=expected_request_comment_id,
        request_created=expected_request_created_at,
        request_body=request_body,
        selector_created=selector_created,
        expected_issue=expected_issue_number,
        expected_result=payload,
    )
    if verified_comment_id != cast(Mapping[str, Any], comment)["id"]:
        raise ValueError("CKR6 guidance producer receipt does not match comment")

    return {
        lesson_id: {
            "source_revision": next(
                item["source_revision"] for item in payload["selected_lessons"]
                if item["lesson_id"] == lesson_id
            ),
            "guidance_sha256": next(
                item["guidance_sha256"] for item in payload["selected_lessons"]
                if item["lesson_id"] == lesson_id
            ),
            "what_to_do_next_time": published[lesson_id]["what_to_do_next_time"],
            "guardrail": published[lesson_id]["guardrail"],
        }
        for lesson_id in selected_ids
    }



def result_proves_complete_assessment(payload: Mapping[str, object]) -> bool:
    """Whether a ``not-needed`` result carries completed-assessment evidence (#4254).

    Issue start: the canonical complete-snapshot reason as the only reason
    code. Failed repair (whose reason_codes are retry-boundary codes): the
    finite ``independent-assessment-complete`` basis and a not-material
    disposition. Both: an empty selection, no caller-asserted materiality,
    and no claim that the required read did not happen.
    """
    operation = payload.get("operation")
    selected = payload.get("selected_lesson_ids")
    if (
        payload.get("status") != "not-needed"
        or type(selected) is not list or selected
        or payload.get("selected_lessons") not in ([], None)
        or payload.get("retrieval_required") is not True
        or payload.get("notion_read_performed") is not True
        or payload.get("materiality_source") == "caller-asserted-material"
    ):
        return False
    if operation == "issue-start":
        codes = payload.get("reason_codes")
        return type(codes) is list and is_complete_assessment_not_needed("not-needed", codes, selected)
    if operation == "failed-repair":
        return (
            payload.get("materiality_source") == FAILED_REPAIR_ASSESSMENT_COMPLETE
            and payload.get("lesson_disposition") == "not-material"
            and payload.get("retry_reentry_outcome") == "not-material"
        )
    return False


def ckr6_result_admits_boundary(payload: Mapping[str, object]) -> bool:
    """Return True only if a CONSUMED result admits its own boundary.

    issue-start: first-hypothesis admission. failed-repair: retry mutation
    admission. Everything else (blocked, fallback, learning results) is STOP.
    This is an execution-order decision only; it grants no repository write,
    merge, or closure authority. Call it only on ``consume``/``select`` output.

    A ``sufficient`` issue-start result additionally requires a non-empty
    ``selected_lesson_ids`` list of non-blank, unique strings (T11/Q1). The
    real producer can never emit sufficient-with-empty or with duplicates --
    select_coding_knowledge returns SUFFICIENT only from a non-empty best
    bucket (an empty ranked set is INSUFFICIENT) and deduplicates identities
    before selection -- so this changes no real-traffic behavior; it closes
    the consumer gap where a forged sufficient-with-empty record admitted.
    Provider unavailability blocks admission, including legacy fallback records.

    #4254: issue start and failed-repair re-entry always require an
    independent relevance assessment, so ``not-needed`` admits only with the
    canonical completed-assessment evidence (:func:`result_proves_complete_assessment`).
    A legacy zero-read or caller-opt-out ``not-needed`` record is stale
    evidence and stays blocked.
    """
    if payload.get("status") == "unavailable-safe-fallback":
        return False
    # A sufficient finding requires proof that the independent lesson read
    # was actually required and performed. A bot comment containing only a
    # status and selected IDs is not read-integrity evidence.
    if payload.get("status") == "sufficient" and (
        payload.get("retrieval_required") is not True
        or payload.get("notion_read_performed") is not True
    ):
        return False
    if payload.get("status") == "not-needed" and not result_proves_complete_assessment(payload):
        return False
    if payload.get("operation") == "issue-start":
        if payload.get("status") == "sufficient":
            selected = payload.get("selected_lesson_ids")
            if (
                not isinstance(selected, list)
                or not selected
                or any(type(item) is not str or not item.strip() for item in selected)
                or len(set(selected)) != len(selected)
            ):
                return False
        return payload.get("substantial_hypothesis_admissible") is True
    if payload.get("operation") == "failed-repair":
        return payload.get("mutation_admissible") is True
    return False


def _fallback_result(repository: str, issue_number: int) -> dict[str, object]:
    """Bounded manual-review result when no CKR6 result evidence exists.

    The host must receive an explicit terminal signal rather than silence:
    silence would be indistinguishable from a lost result.
    """
    return {
        "operation": "unknown",
        "repository": repository,
        "issue_number": issue_number,
        "status": "manual-review",
        "reason_codes": ["ckr6-result-unavailable"],
        "selected_lesson_ids": [],
        "canonical_github_refs": [],
        "substantial_hypothesis_admissible": False,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }


def _load_result(path: str) -> dict[str, object] | None:
    text = Path(path).read_text(encoding="utf-8")
    payload = json.loads(text)
    if type(payload) is not dict:
        raise ValueError("CKR6 result payload must be one JSON object")
    unknown = set(payload) - RESULT_FIELDS
    if unknown:
        raise ValueError(f"CKR6 result carries unexpected fields: {sorted(unknown)}")
    return payload


# --- #3951 post-merge live failure: sanitized transport diagnostics ------
# Run 43340181423 (2026-11-13, first PR-conversation CKR6 request) failed
# both postback paths with a bare ``HTTP Error 403: Forbidden``: the
# transports swallowed the HTTPError body and headers, so the refusal could
# not be attributed (missing scope vs target state vs platform policy).
# Surface a bounded, sanitized diagnostic instead: status, the GitHub
# ``message`` field, and the ``X-Accepted-GitHub-Permissions`` /
# ``X-GitHub-Request-Id`` headers. Never the token, the request headers, or
# an unbounded response body.
MAX_DIAGNOSTIC_MESSAGE_CHARS = 200
_MAX_DIAGNOSTIC_BODY_BYTES = 8192
# GitHub authors the surfaced fields, but a reflected response could still
# echo caller-supplied text, so redact token-shaped substrings and strip
# control characters before anything reaches the log.
_DIAGNOSTIC_SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}"),
)


def _sanitize_diagnostic_text(value: str, *, token: str, ascii_only: bool = False) -> str:
    if ascii_only:
        text = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in value)
    else:
        text = "".join(ch if ch.isprintable() else " " for ch in value)
    # Redact the exact credential first: a reflecting server could echo it
    # verbatim inside an otherwise ordinary message field.
    if token:
        text = text.replace(token, "[redacted]")
    for pattern in _DIAGNOSTIC_SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def _http_failure_diagnostics(exc: BaseException, *, token: str = "") -> str:
    """Bounded, sanitized description of a GitHub transport failure."""
    import urllib.error

    if type(exc) is not urllib.error.HTTPError:
        return type(exc).__name__
    parts = [f"HTTP {exc.code}"]
    try:
        # Bounded read: at most limit+1 bytes are consumed, and an oversized
        # body is never parsed at all.
        body = exc.read(_MAX_DIAGNOSTIC_BODY_BYTES + 1)
    except Exception:
        body = b""
    message = ""
    if isinstance(body, (bytes, bytearray)) and 0 < len(body) <= _MAX_DIAGNOSTIC_BODY_BYTES:
        try:
            payload = json.loads(bytes(body).decode("utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, Mapping) and type(payload.get("message")) is str:
            message = payload["message"]
    if message:
        parts.append(
            f"message={_sanitize_diagnostic_text(message, token=token)[:MAX_DIAGNOSTIC_MESSAGE_CHARS]!r}"
        )
    headers = getattr(exc, "headers", None)
    if headers is not None:
        for name in ("X-Accepted-GitHub-Permissions", "X-GitHub-Request-Id"):
            value = headers.get(name)
            if type(value) is str and value:
                parts.append(
                    f"{name.lower()}={_sanitize_diagnostic_text(value, token=token, ascii_only=True)[:MAX_DIAGNOSTIC_MESSAGE_CHARS]!r}"
                )
    return "; ".join(parts)


def _existing_result_comment(
    target: str, since: object, request_comment_id: int, token: str
) -> int | None:
    """Return an already-posted result comment id for this request, if any.

    Bounded to one page of comments created since the request. Lookup failure
    is not evidence of absence of work: the caller still posts, preferring a
    duplicate receipt over silence.
    """
    if type(since) is not str or not since:
        return None
    import urllib.parse
    import urllib.request

    query = urllib.parse.urlencode({"since": since, "per_page": 100})
    request = urllib.request.Request(
        f"{target}?{query}",
        method="GET",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "User-Agent": "agent-os-ckr6-bridge",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("bounded dedupe GET response exceeded limit")
            comments = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        # Lookup failure is still not evidence of absence of work: the
        # caller posts, preferring a duplicate receipt over silence. But
        # record the bounded diagnostic so a live refusal shows whether
        # the dedupe GET and the POST fail independently.
        import sys

        print(
            "CKR6 result dedupe lookup failed: "
            + _http_failure_diagnostics(exc, token=token),
            file=sys.stderr,
        )
        return None
    if type(comments) is not list:
        return None
    for item in comments:
        if not isinstance(item, Mapping) or type(item.get("id")) is not int:
            continue
        try:
            parsed = parse_ckr6_result_comment(item.get("body"))
        except (TypeError, ValueError):
            continue
        if parsed.get("request_comment_id") == request_comment_id:
            return item["id"]
    return None


def postback_result_comment(
    *,
    event: Mapping[str, object],
    repository: str,
    result: dict[str, object] | None,
    api_url: str,
    token: str,
    presentation_card: bool = False,
    card_projection: dict | None = None, technical_ci: dict | None = None,
) -> dict[str, object]:
    """Post the bounded CKR6 result comment to the originating issue.

    This closes the ``result-not-returned`` seam: the host's GitHub MCP surface
    can read issue comments, but not workflow step summaries or artifacts.
    Fail-closed: transport errors raise instead of reporting a posted result.
    The token is never logged or embedded in returned evidence.
    """
    if not isinstance(event, Mapping):
        raise TypeError("event must be a mapping")
    if type(repository) is not str or "/" not in repository or not repository.strip():
        raise ValueError("repository must use bounded owner/name syntax")
    issue = event.get("issue")
    comment = event.get("comment")
    if not isinstance(issue, Mapping) or type(issue.get("number")) is not int:
        raise ValueError("event issue number missing")
    if not isinstance(comment, Mapping) or type(comment.get("id")) is not int:
        raise ValueError("event request comment id missing")
    if type(api_url) is not str or not api_url.startswith("https://"):
        raise ValueError("api_url must be an https URL")
    if type(token) is not str or not token:
        raise ValueError("GitHub token is required for result postback")

    issue_number: int = issue["number"]
    request_comment_id: int = comment["id"]
    payload = result if result is not None else _fallback_result(repository, issue_number)
    try:
        body = serialize_ckr6_result_comment(
            payload, request_comment_id=request_comment_id, presentation_card=presentation_card,
            card_projection=card_projection, technical_ci=technical_ci,
        )
    except _ResultCommentTooLarge:
        proposal = payload.get("lesson_proposal")
        reasons = payload.get("reason_codes")
        hints = proposal.get("proposed_applicability_hints") if isinstance(proposal, dict) else None
        if (
            payload.get("operation") != "lesson-candidate"
            or not isinstance(proposal, dict)
            or not isinstance(hints, list)
            or not hints
            or not isinstance(reasons, list)
        ):
            raise
        # The Actions evidence artifact already contains the unaltered
        # result.json. Omit only the new optional field from the comment,
        # explicitly; keep the legacy draft and request correlation intact.
        bounded_proposal = {
            key: value for key, value in proposal.items()
            if key != "proposed_applicability_hints"
        }
        comment_payload = {
            **payload,
            "lesson_proposal": bounded_proposal,
            "reason_codes": [*reasons, "proposed-applicability-hints-omitted-from-comment"],
        }
        body = serialize_ckr6_result_comment(
            comment_payload, request_comment_id=request_comment_id, presentation_card=presentation_card,
            card_projection=card_projection, technical_ci=technical_ci,
        )

    import urllib.request

    target = f"{api_url.rstrip('/')}/repos/{repository}/issues/{issue_number}/comments"
    existing = _existing_result_comment(
        target, comment.get("created_at"), request_comment_id, token
    )
    if existing is not None:
        # A rerun of the same request must not post a second receipt.
        return {
            "issue_number": issue_number,
            "request_comment_id": request_comment_id,
            "posted_comment_id": existing,
            "result_status": payload["status"],
            "deduplicated": True,
        }
    request = urllib.request.Request(
        target,
        data=json.dumps({"body": body}).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "agent-os-ckr6-bridge",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            posted = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(
            "CKR6 result postback failed: " + _http_failure_diagnostics(exc, token=token)
        ) from exc
    if not isinstance(posted, Mapping) or type(posted.get("id")) is not int:
        raise RuntimeError("CKR6 result postback returned an unexpected response")
    return {
        "issue_number": issue_number,
        "request_comment_id": request_comment_id,
        "posted_comment_id": posted["id"],
        "result_status": payload["status"],
    }


def _load_event(path: str) -> Mapping[str, object]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("event payload must be an object")
    return data


def _require_public_guidance_postback_approval(
    projection: dict, trusted_payload: Mapping[str, object], approved_digests: str,
) -> None:
    """Recheck exact approved lesson digests after protected producer handoff.

    This is one focused test/mutation seam for v9 publication. The caller
    must still verify the same-job MAC and projection currency independently.
    Missing approval is safe: historical cards without guidance continue.
    """
    from .ckr6_card_evidence import public_guidance_approvals, public_guidance_is_approved

    if not public_guidance_is_approved(
        projection, trusted_payload, public_guidance_approvals(approved_digests),
    ):
        raise ValueError("CKR6 public guidance is not approved at postback")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("classify", "execute", "postback"), required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--allowed-actor", required=False, default="Blummer92")
    parser.add_argument("--output", required=False)
    parser.add_argument("--retrieval-required", choices=("true", "false"))
    parser.add_argument("--result", required=False)
    parser.add_argument("--result-card", action="store_true",
                        help="Render postback after all CKR6 consumers support hidden receipts")
    parser.add_argument("--card-evidence", help="Ephemeral public-safe presentation data for postback")
    parser.add_argument("--api-url", required=False, default="https://api.github.com")
    args = parser.parse_args()

    diagnostics: list[dict[str, object]] = []
    match_evidence: dict[str, dict] = {}

    event = _load_event(args.event)
    if args.phase == "postback":
        # The workflow job gate already admitted this event; postback needs no
        # actor re-check, only the issue/comment identity for correlation.
        result = _load_result(args.result) if args.result and Path(args.result).exists() else None
        token = os.environ.get("GITHUB_TOKEN", "")
        card_projection = None
        technical_ci = None
        if args.result_card and result is not None:
            try:
                from .ckr6_card_evidence import (
                    build_issue_scope_projection, github_reader, projection_is_current,
                    public_guidance_approvals, public_guidance_is_approved,
                    source_only_allowed, validate_projection, verify_source_projection,
                )

                envelope = envelope_from_event(
                    event, expected_repository=args.repository, allowed_actor=args.allowed_actor,
                )
                github = github_reader(args.repository, token)
                if args.card_evidence and Path(args.card_evidence).is_file():
                    evidence_bytes = Path(args.card_evidence).read_bytes()
                    if len(evidence_bytes) > 32 * 1024:
                        raise ValueError("CKR6 presentation exceeds readback budget")
                    projection = json.loads(evidence_bytes.decode("utf-8"))
                else:
                    # Postback has no lesson credential. A missing protected
                    # producer artifact cannot be replaced with fabricated
                    # Notion sources; retain public issue/PR context only.
                    projection = build_issue_scope_projection(event, envelope, github)
                if projection is not None:
                    trusted_payload = {**result, "request_comment_id": event["comment"]["id"]}
                    validate_projection(projection, trusted_payload)
                    if "matches" in projection and os.environ.get(_MATCH_V7_FLAG) != "enabled":
                        raise ValueError("CKR6 selection match presentation is not enabled")
                    if "readback" in projection:
                        if not (
                            os.environ.get("AGENT_OS_CKR6_SOURCE_V5") == "enabled"
                            and verify_source_projection(projection, trusted_payload, token)
                            and (
                                (os.environ.get("AGENT_OS_CKR6_COMBINED_V6") == "enabled"
                                 and "pr" in projection)
                                or ("pr" not in projection
                                    and source_only_allowed(event, envelope))
                            )
                        ):
                            raise ValueError("CKR6 selected-source producer proof invalid")
                    _require_public_guidance_postback_approval(
                        projection, trusted_payload,
                        os.environ.get(_PUBLIC_GUIDANCE_APPROVAL_ENV, ""),
                    )
                    if projection_is_current(event, envelope, projection, github):
                        card_projection = projection
                        if ("readback" in projection and "pr" in projection
                                and os.environ.get("AGENT_OS_CKR6_COMBINED_V6") == "enabled"):
                            from .ckr6_card_evidence import observe_exact_head_technical_ci
                            try:
                                technical_ci = observe_exact_head_technical_ci(
                                    github, args.repository, projection["pr"], projection["head"],
                                )
                            except Exception:
                                # Technical CI is optional; never discard independently
                                # verified lesson/source/code evidence if GitHub is down.
                                print("ckr6-card: technical-ci-unavailable", file=sys.stderr)
                    else:
                        print("ckr6-card: projection-stale", file=sys.stderr)
            except Exception:
                print("ckr6-card: projection-unavailable", file=sys.stderr)
        posted = postback_result_comment(
            event=event,
            repository=args.repository,
            result=result,
            api_url=args.api_url,
            token=token,
            presentation_card=args.result_card,
            card_projection=card_projection, technical_ci=technical_ci,
        )
        print(json.dumps(posted, sort_keys=True))
        return 0

    if not args.allowed_actor or not args.output:
        raise ValueError("--allowed-actor and --output are required for classify/execute")
    card_match_sink = (
        {} if args.phase == "execute" and args.card_evidence
        and os.environ.get(_MATCH_V7_FLAG) == "enabled" else None
    )
    try:
        envelope = envelope_from_event(
            event,
            expected_repository=args.repository,
            allowed_actor=args.allowed_actor,
        )
    except (TypeError, ValueError) as exc:
        # #2851: never fail silently. Classification succeeds with zero
        # retrieval, and execute writes the bounded rejection result that the
        # always-run postback returns to the originating issue.
        result = rejection_result(event, args.repository, rejection_reason(exc))
    else:
        # Errors raised below are deliberately outside the except above.
        if args.phase == "classify":
            result = classify_envelope(envelope)
        else:
            if args.retrieval_required is None:
                raise ValueError("--retrieval-required is required for execute")
            if (
                args.retrieval_required == "true"
                and envelope.operation == "failed-repair"
                and envelope.repair_context == RepairContext.CI_DIAGNOSIS.value
            ):
                from .ckr6_card_evidence import github_reader

                token = os.environ.get("GITHUB_TOKEN", "")
                if token:
                    try:
                        envelope = _with_verified_ci_paths(
                            event, envelope, github_reader(args.repository, token),
                        )
                    except (TypeError, ValueError, RuntimeError, OSError):
                        # Optional selection hints are not completeness evidence.
                        print("ckr6-retry: verified-context-unavailable", file=sys.stderr)
            issue_start_structural_findings = ()
            if (args.retrieval_required == "true" and envelope.operation == "issue-start"
                    and os.environ.get("AGENT_OS_CKR6_ISSUE_START_PR_CONTEXT") == "enabled"):
                from .ckr6_card_evidence import github_reader

                token = os.environ.get("GITHUB_TOKEN", "")
                if token:
                    try:
                        envelope, issue_start_structural_findings = _verified_issue_start_pr_context(
                            event, envelope, github_reader(args.repository, token),
                        )
                    except Exception:
                        # Advisory preflight must abstain on stale evidence,
                        # transport failure, or structural-context refusal.
                        # Do not expose provider or issue content in the log.
                        print("ckr6-issue-start: verified-context-unavailable", file=sys.stderr)
                        issue_start_structural_findings = ()
                else:
                    print("ckr6-issue-start: token-unavailable", file=sys.stderr)
            result = execute_envelope(
                envelope,
                retrieval_required=args.retrieval_required == "true",
                **({"structural_findings": issue_start_structural_findings}
                   if issue_start_structural_findings else {}),
                diagnostics_sink=diagnostics,
                **({"match_evidence_sink": match_evidence} if (
                    args.card_evidence and envelope.operation == "issue-start"
                    and os.environ.get("AGENT_OS_CKR6_SOURCE_V5") == "enabled"
                    and os.environ.get("AGENT_OS_CKR6_COMBINED_V6") == "enabled"
                ) else {}),
                **({"card_match_sink": card_match_sink} if card_match_sink is not None else {}),
            )
    Path(args.output).write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    if args.phase == "execute" and args.card_evidence and result.get("operation") in ("issue-start", "failed-repair"):
        from .ckr6_card_evidence import (
            build_projection, github_reader, public_selection_matches, public_guidance_approvals, seal_source_projection,
            source_only_allowed, source_projection_diagnostic, validate_projection,
        )

        try:
            token = os.environ.get("GITHUB_TOKEN", "")
            source_only = result.get("status") == "sufficient" and source_only_allowed(event, envelope)
            # Do not make an extra selected-row read when the source-only
            # presentation is disabled. Historical v4 PR/head evidence remains
            # on its existing path.
            if source_only and os.environ.get("AGENT_OS_CKR6_SOURCE_V5") != "enabled":
                print("ckr6-card: v5-disabled", file=sys.stderr)
            else:
                route = resolve_lesson_read_route() if result.get("status") == "sufficient" else None
                # Preserve the historical build_projection call signature for
                # default-off v6. Old v4/v5 integrations and existing test
                # injection seams continue to receive exactly six arguments.
                combined = (
                    not source_only
                    and os.environ.get("AGENT_OS_CKR6_SOURCE_V5") == "enabled"
                    and os.environ.get("AGENT_OS_CKR6_COMBINED_V6") == "enabled"
                )
                card_request = _request(envelope)
                approvals = public_guidance_approvals(os.environ.get(_PUBLIC_GUIDANCE_APPROVAL_ENV, ""))
                projection = build_projection(
                    event, envelope, card_request, result,
                    github_reader(args.repository, token), route.execute_read if route else None,
                    **({"combined_sources": True} if combined else {}),
                    **({"selection_matches": match_evidence} if combined and match_evidence else {}),
                    **({"approved_public_guidance": approvals} if approvals and (combined or source_only) else {}),
                )
                if projection is None:
                    print("ckr6-card: projection-no-verified-scope", file=sys.stderr)
                else:
                    trusted_payload = {**result, "request_comment_id": event["comment"]["id"]}
                    if "readback" in projection:
                        # This finite status observation is safe for the Actions
                        # log: it cannot include provider text, URLs or IDs.
                        print("ckr6-card: " + source_projection_diagnostic(projection), file=sys.stderr)
                        if os.environ.get("AGENT_OS_CKR6_SOURCE_V5") != "enabled":
                            raise ValueError("CKR6 v5 source presentation is not enabled")
                        if combined and envelope.operation == "issue-start" and card_match_sink is not None:
                            projection["matches"] = public_selection_matches(
                                card_request, card_match_sink, trusted_payload,
                            )
                        projection = seal_source_projection(projection, trusted_payload, token)
                    validate_projection(projection, trusted_payload)
                    Path(args.card_evidence).write_text(
                        _canonical_result_json(projection), encoding="utf-8"
                    )
        except Exception:
            # Keep unknown errors opaque and non-authorizing. Distinct known
            # statuses above are finite and never reveal provider details.
            print("ckr6-card: projection-collection-unavailable", file=sys.stderr)
    # Written after the result so diagnostics can never block or alter it.
    for item in diagnostics:
        write_retrieval_diagnostics_summary(item)
        # The trusted result was already written. This separate, sanitized
        # artifact cannot change admission or make the bridge fail.
        write_retrieval_diagnostics_artifact(
            item, Path(args.output).with_name("retrieval-diagnostics.json")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


