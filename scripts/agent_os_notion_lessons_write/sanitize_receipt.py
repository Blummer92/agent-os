"""Sanitized, non-authorizing diagnostics for one bounded Notion lesson write.

Phase A/B (writer observability): the reason allowlists below are complete
for every finite code the lessons-write producers can emit, so a known
pre-write refusal no longer collapses to ``other`` (the Dec 10-11 failure
mode: 25 writer codes were indistinguishable from an unknown cause).
Unknown codes still fail closed to ``other`` / ``not-run``; no arbitrary
exception text, secret, page ID, or private text is ever projected.

Reason categories (mission taxonomy, documentation only -- the finite code
itself is the evidence): admission, transport, identity, schema, duplicate,
prewrite-refusal, reservation, provider-uncertain, readback, verification,
recovery, incomplete/interrupted.

A schema-v2 additive ``correlation`` block (bounded identifiers and
fail-closed outcome flags) so one diagnostic is attributable to exactly one
owner command inside the existing artifact retention window. Durable
publication beyond that window (issue-comment postback, retention change)
is proposal-only: it needs separate owner words for the workflow edit and
any permission expansion, and is deliberately not implemented here.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

STATES = frozenset(("blocked", "admitted", "persisted", "unchanged", "uncertain", "conflict", "unverified"))
# Complete finite vocabulary of writer/runner/admission/live/reservation/
# lesson-approval/catalog producers. The completeness test enumerates the
# producer literals and fails if a new code is not added here, so this list
# cannot silently drift again. ``precheck-incomplete`` was removed: it had
# no producer anywhere and only masked drift.
REASONS = frozenset((
    # admission / transport
    "admission-failed", "execution-incomplete", "bounded-request-unavailable",
    "event-unreadable", "explicit-bounded-owner-request",
    "event-byte-bound-exceeded", "event-invalid-structure", "event-invalid-json",
    "event-invalid-encoding", "untrusted-execution-context", "created-comment-required",
    "repository-mismatch", "ordinary-issue-request-required",
    "explicit-owner-request-required", "comment-identity-required",
    "edited-comment-refused", "finite-request-required", "update-binding-not-applicable",
    "exact-update-binding-required", "canonical-owner-request-unavailable",
    "canonical-comment-target-mismatch", "canonical-owner-request-changed",
    "qa-github-read-unavailable", "invalid-notion-identity",
    # lesson approval (pre-credential refusals)
    "lesson-pr-not-merged", "lesson-approval-missing", "lesson-approval-stale",
    "lesson-edit-invalid", "lesson-edit-missing", "lesson-evidence-invalid",
    "lesson-pr-not-ready", "lesson-proposal-invalid",
    # reviewed catalog validation
    "reviewed-request-unknown", "reviewed-entry-shape-required",
    "reviewed-field-value-invalid", "reviewed-target-lesson-id-invalid",
    "reviewed-narrative-fields-required", "reviewed-target-lesson-mismatch",
    "protected-activation-field-refused", "qa-draft-create-only",
    # identity / schema / page shape (pre-write refusals)
    "ambiguous-lesson", "ambiguous-duplicate-scan", "incomplete-reconciliation",
    "query-identity-mismatch", "page-identity-mismatch", "page-destination-mismatch",
    "lesson-identity-changed", "finite-lesson-identity-required",
    "inactive-page", "inactive-data-source", "malformed-page",
    "malformed-page-properties", "incomplete-page-property",
    "page-property-type-mismatch", "page-revision-required",
    "non-text-lesson-content", "inconsistent-page-text",
    "schema-destination-mismatch", "live-schema-drift",
    "descriptive-option-not-in-live-schema", "update-target-missing",
    "canonical-lessons-destination-mismatch", "canonical-notion-read-unavailable",
    "provider-capability-or-read-unavailable",
    # duplicate handling (pre-write refusals / reuse)
    "incomplete-duplicate-scan", "malformed-duplicate-source-state",
    "malformed-duplicate-title", "possible-semantic-duplicate",
    "duplicate-changed-before-reuse", "direct-duplicate-reused",
    "identical-canonical-content", "existing-lesson-requires-reviewed-update-entry",
    "lesson-appeared-before-create", "create-only-duplicate-scan",
    # content-preservation guards (#4384 legacy Supporting Cases family)
    "malformed-supporting-cases", "legacy-source-link-would-be-lost",
    "supporting-evidence-would-be-lost",
    # reservation (zero Notion attempts when refused here)
    "create-reservation-already-exists", "create-reservation-unavailable",
    "create-reservation-already-consumed", "create-reservation-request-mismatch",
    "create-reservation-required", "create-reservation-context-incomplete",
    "create-reservation-commit-unavailable", "create-reservation-credential-unavailable",
    "create-reservation-invalid", "create-reservation-not-applicable",
    "create-reservation-unconfirmed", "existing-notion-credential-unavailable",
    "novel-create-protected-context-required", "novel-create-content-invalid",
    "novel-create-only",
    # provider-uncertain / readback / verification
    "stale-revision-refused", "page-changed-before-write",
    "exact-canonical-readback-confirmed", "write-or-readback-unconfirmed",
    "notion-write-outcome-unconfirmed", "canonical-readback-mismatch",
    "write-receipt-target-mismatch", "protected-field-present-after-create",
    "canonical-reader-contract-invalid", "non-routine-property-changed",
    "writer-did-not-confirm-persistence", "writer-request-binding-mismatch",
    "independent-verifier-unavailable",
))

# Create-recovery detail (writer.py): bounded, never a success claim.
RECOVERY_REASONS = frozenset((
    "recovery-not-visible", "recovery-ambiguous", "recovery-incomplete",
    "recovery-identity-invalid", "recovery-unavailable",
))

STAGES = frozenset((
    "transport", "admission", "current-request", "execution", "verification",
))

def _read(path: Path) -> dict:
    try:
        if path.stat().st_size > 1_000_000:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return value if type(value) is dict else {}

def _enum(value: object, allowed: frozenset[str], fallback: str) -> str:
    return value if type(value) is str and value in allowed else fallback

VERIFY_STATES = frozenset(("verified-current-state", "no-new-write", "unverified"))
VERIFY_REASONS = frozenset((
    "independent-verifier-unavailable", "writer-request-binding-mismatch",
    "writer-did-not-confirm-persistence", "writer-confirmed-unchanged",
    "independent-reused-state-confirmed", "independent-exact-canonical-state-confirmed",
    "invalid-writer-result", "invalid-unchanged-receipt", "writer-receipt-incomplete",
    "writer-receipt-identity-invalid", "independent-source-mismatch",
    "independent-read-unavailable", "independent-page-identity-invalid",
    "independent-revision-mismatch", "independent-lesson-id-invalid",
    "independent-lesson-id-mismatch", "independent-content-mismatch",
    "independent-content-invalid", "independent-draft-state-invalid",
    "independent-reader-contract-invalid", "independent-active-state-invalid",
    "independent-active-relevance-invalid", "independent-page-currentness-unverified",
    "active-readback-source-mismatch", "active-readback-context-invalid",
    "readback-source-invalid", "dormant-readback-context-invalid",
    "independent-active-readback-and-cases-confirmed",
    # Previously collapsed to the misleading fallback ``not-run`` although
    # verification had run and refused.
    "novel-create-independent-context-invalid", "active-readback-receipt-required",
    "novel-verification-invalid",
))

# Catalog request IDs are hyphenated slugs; requiring >=2 hyphens also
# rejects 32-hex page-ID-shaped values (QA F3).
_REQUEST_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+){2,15}")
_LESSON_ID = re.compile(r"LL-[1-9][0-9]{0,8}")
_HEAD_SHA = re.compile(r"[0-9a-f]{40}")
_DIGITS = re.compile(r"[1-9][0-9]{0,18}")

def _bounded_id(value: object, pattern: re.Pattern[str]) -> str | None:
    """Project an identifier only when it exactly matches its public shape."""
    return value if type(value) is str and pattern.fullmatch(value) else None

def _bounded_int(value: object, maximum: int) -> int | None:
    if type(value) is int and 1 <= value <= maximum:
        return value
    return None

def _env_int(environ: dict, name: str, maximum: int) -> int | None:
    raw = environ.get(name)
    if type(raw) is str and _DIGITS.fullmatch(raw):
        return _bounded_int(int(raw), maximum)
    return None

def sanitize(root: Path, environ: dict | None = None) -> dict:
    """Report writer claims separately from independent readback evidence.

    Untrusted/partial records never certify persistence. No diagnostic is a
    grant to retry, publish, or activate a lesson. Deterministic and
    idempotent: the same inputs always produce the same diagnostic, so a
    duplicate delivery changes nothing.
    """
    env = os.environ if environ is None else environ
    started = (root / "execution-started").exists()
    present = (root / "result.json").is_file()
    result = _read(root / "result.json" if present else root / "admission.json")
    verification = _read(root / "verification.json")
    writer_status = _enum(result.get("status"), STATES, "unavailable")
    independent_status = _enum(verification.get("status"), VERIFY_STATES, "not-run")
    paired = present and bool(result) and bool(verification)
    success_pair = paired and (
        (writer_status == "persisted" and independent_status == "verified-current-state"
         and verification.get("persisted_state_verified") is True)
        or (writer_status == "unchanged" and independent_status == "no-new-write")
    )
    # Missing or mismatched independent confirmation for a writer success is
    # already handled by the success_pair check below. Only a *non-success*
    # writer paired with independent success is a separate contradiction.
    contradictory = (paired and writer_status not in ("persisted", "unchanged")
                     and independent_status in ("verified-current-state", "no-new-write"))
    incomplete = started and (
        not present or not result or writer_status in ("admitted", "unavailable")
    )
    uncertain = incomplete or contradictory or (
        writer_status in ("persisted", "unchanged") and not success_pair
    )
    attempts = result.get("write_attempts")
    if type(attempts) is not int or attempts not in (0, 1):
        attempts = None
    # A prewritten one-attempt reservation means "may have written", not
    # "provider invoked". Never derive an actual attempt count from a marker.
    if incomplete:
        attempts = None
    status = "uncertain" if uncertain else writer_status
    persisted_verified = success_pair and verification.get("persisted_state_verified") is True
    recovery_reason = _enum(result.get("recovery_reason"), RECOVERY_REASONS, "none")
    recovered = (result.get("create_receipt_recovered") is True
                 or result.get("update_receipt_recovered") is True)
    # QA F5: a recovered/ambiguous recovery signal on a non-success outcome
    # must not coexist with reconciliation_required=false.
    # status is uncertain whenever uncertain is true; retaining both
    # branches duplicated a condition without changing the result.
    reconciliation_required = (status == "uncertain"
                               or (not success_pair and (recovered or recovery_reason != "none")))
    return {
        # Top-level version stays 1: the workflow summary step (not editable
        # without a separate owner word) rejects any other value. The v2
        # correlation block is additive and versioned inside itself.
        "schema_version": 1,
        "execution_started": started,
        "execution_receipt_present": present and bool(result),
        "writer_status": writer_status,
        "writer_reason_code": _enum(result.get("reason_code"), REASONS, "other"),
        "status": status,
        "reason_code": (
            "execution-incomplete" if incomplete else
            "write-or-readback-unconfirmed" if uncertain else
            _enum(result.get("reason_code"), REASONS, "other")
        ),
        "write_attempts": attempts,
        "provider_attempt_confirmed": False,
        "readback_verified": result.get("readback_verified") is True and success_pair,
        "independent_state": independent_status,
        "independent_reason_code": _enum(verification.get("reason_code"), VERIFY_REASONS, "not-run"),
        "persisted_state_verified": persisted_verified,
        # Even matching state is not evidence of causality of THIS write.
        "write_causality_established": False,
        "recovery_reason": recovery_reason,
        "create_receipt_recovered": result.get("create_receipt_recovered") is True,
        "update_receipt_recovered": result.get("update_receipt_recovered") is True,
        "create_reservation_acquired": result.get("create_reservation_acquired") is True,
        "reconciliation_required": reconciliation_required,
        "publication_authorized": False,
        "activation_authorized": False,
        "safe_to_retry": False,
        # Additive schema-v2 correlation: bounded public identifiers only.
        # Malformed/private-shaped values are dropped (null), never echoed.
        # ``provider_attempt_confirmed`` is never inferred from the
        # provisional receipt or the execution-started marker.
        "correlation": {
            "schema_version": 2,
            "request_id": _bounded_id(result.get("request_id"), _REQUEST_ID),
            "lesson_id": _bounded_id(result.get("lesson_id"), _LESSON_ID),
            "comment_id": _bounded_int(result.get("comment_id"), 10**18),
            "run_id": _env_int(env, "GITHUB_RUN_ID", 10**18),
            "run_attempt": _env_int(env, "GITHUB_RUN_ATTEMPT", 1000),
            "head_sha": _bounded_id(env.get("GITHUB_SHA"), _HEAD_SHA),
            "execution_stage": _enum(result.get("stage"), STAGES, "unknown"),
            "execution_started": started,
            "receipt_exists": present and bool(result),
            "provider_attempt_confirmed": False,
            "persisted_state_verified": persisted_verified,
            "write_causality_established": False,
            "reconciliation_required": reconciliation_required,
            "safe_to_retry": False,
        },
    }

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sanitize(args.root), sort_keys=True, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
