"""Sanitized, non-authorizing diagnostics for one bounded Notion lesson write."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

STATES = frozenset(("blocked", "admitted", "persisted", "unchanged", "uncertain", "conflict", "unverified"))
REASONS = frozenset((
    "admission-failed", "execution-incomplete", "stale-revision-refused",
    "bounded-request-unavailable", "event-unreadable", "explicit-bounded-owner-request",
    "writer-did-not-confirm-persistence", "writer-request-binding-mismatch",
    "independent-verifier-unavailable",
    "exact-canonical-readback-confirmed", "write-or-readback-unconfirmed",
    "page-changed-before-write", "duplicate-changed-before-reuse",
    "identical-canonical-content", "direct-duplicate-reused",
    "possible-semantic-duplicate", "precheck-incomplete",
    "canonical-readback-mismatch", "provider-capability-or-read-unavailable",
    "write-receipt-target-mismatch", "protected-field-present-after-create",
    "canonical-reader-contract-invalid", "non-routine-property-changed",
    "malformed-supporting-cases", "legacy-source-link-would-be-lost",
    "event-byte-bound-exceeded", "event-invalid-structure", "event-invalid-json",
    "event-invalid-encoding", "untrusted-execution-context", "created-comment-required",
    "repository-mismatch", "ordinary-issue-request-required",
    "explicit-owner-request-required", "comment-identity-required",
    "edited-comment-refused", "finite-request-required", "update-binding-not-applicable",
    "exact-update-binding-required", "reviewed-target-lesson-mismatch",
    "canonical-owner-request-unavailable", "canonical-comment-target-mismatch",
    "canonical-owner-request-changed",
    "lesson-pr-not-merged", "lesson-approval-missing", "lesson-approval-stale",
    "create-reservation-already-exists", "create-reservation-unavailable",
    "ambiguous-lesson", "existing-lesson-requires-reviewed-update-entry",
    "incomplete-duplicate-scan", "canonical-notion-read-unavailable",
    "canonical-lessons-destination-mismatch",
))

def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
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
))

def sanitize(root: Path) -> dict:
    """Report writer claims separately from independent readback evidence.

    Untrusted/partial records never certify persistence. No diagnostic is a
    grant to retry, publish, or activate a lesson.
    """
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
    contradictory = paired and (
        (writer_status in ("persisted", "unchanged")
         and independent_status != ("verified-current-state" if writer_status == "persisted" else "no-new-write"))
        or (writer_status not in ("persisted", "unchanged")
            and independent_status in ("verified-current-state", "no-new-write"))
    )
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
    return {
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
        "persisted_state_verified": success_pair and verification.get("persisted_state_verified") is True,
        # Even matching state is not evidence of causality of THIS write.
        "write_causality_established": False,
        "safe_to_retry": False,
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
