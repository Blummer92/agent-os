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
import stat
import tempfile
from pathlib import Path

STATES = frozenset(("blocked", "admitted", "pending", "skipped", "persisted", "unchanged", "uncertain", "conflict", "unverified"))
# Complete finite vocabulary of writer/runner/admission/live/reservation/
# lesson-approval/catalog producers. The completeness test enumerates the
# producer literals and fails if a new code is not added here, so this list
# cannot silently drift again. ``precheck-incomplete`` and
# ``admission-failed`` were removed: neither has a producer anywhere and
# both only masked drift.
REASONS = frozenset((
    # admission / transport
    "execution-incomplete", "bounded-request-unavailable",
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
    # challenge revision / review runner (#4518; outcomes are finite
    # reason codes safe for a public aggregate, never private text)
    "challenge-dormant-state-required", "challenge-grant-scope-mismatch",
    "challenge-lesson-identity-invalid", "challenge-lesson-missing",
    "challenge-no-diff-to-publish", "challenge-owner-grant-changed",
    "challenge-owner-grant-unverified", "challenge-owner-review-unverified",
    "challenge-preview-not-current", "challenge-review-command-invalid",
    "challenge-review-missing", "challenge-review-not-approved",
    "challenge-review-revoked", "challenge-review-write-unconfirmed",
    "challenge-source-provenance-mismatch", "challenge-source-revision-stale",
    "challenge-source-unverified", "challenge-update-claim-uncertain", "challenge-update-policy-off",
    "challenge-update-readback-unconfirmed", "challenge-update-replay-conflict",
    "challenge-update-replay-readback-unconfirmed",
    "challenge-update-unavailable", "challenge-update-writer-unconfirmed",
    "challenge-independent-reader-not-distinct", "challenge-grant-invalid-transport", "challenge-grant-invalid-owner-comment", "challenge-grant-invalid-owner-command", "challenge-grant-binding-invalid", "challenge-grant-scope-invalid", "challenge-grant-owner-comment-changed", "challenge-grant-expired", "challenge-review-wrong-issue", "challenge-review-bad-issue-identity", "challenge-update-private-preview-location", "challenge-update-invalid-arguments", "challenge-update-oversized-owner-event", "challenge-update-invalid-owner-event",
    "challenge-update-reconciled",
    "independent-exact-readback-confirmed", "owner-review-verified",
    "verified-existing",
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
        # Bounded streaming read: at most one byte past the bound is ever
        # pulled into memory, so a growing file cannot exhaust the
        # diagnostic step. O_NONBLOCK + regular-file check means a FIFO
        # or device at the receipt path fails closed instead of hanging
        # the open. decode() is strict UTF-8 regardless of locale;
        # UnicodeDecodeError is a ValueError.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return {}
        with os.fdopen(fd, "rb") as source:
            raw = source.read(1_000_001)
        if len(raw) > 1_000_000:
            return {}
        value = json.loads(raw.decode())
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
# rejects 32-hex page-ID-shaped values (QA F3). Each segment is at most 32
# chars and the projected total at most 64 (longest catalog request ID is
# 41 chars), so hyphenated private text cannot ride into the public
# diagnostic verbatim (B-3). The one longer legitimate shape is the
# approved-draft ID ``pr-lesson-<pr>-<sha256>`` (lesson_approval.Proposal),
# whose digest is already public in the owner command; it is accepted only
# in that exact form.
_REQUEST_ID = re.compile(
    r"(?:[a-z0-9]{1,32}(?:-[a-z0-9]{1,32}){2,15}"
    r"|pr-lesson-[1-9][0-9]{0,4}-[0-9a-f]{64})")
_PR_LESSON_REQUEST_ID = re.compile(r"pr-lesson-[1-9][0-9]{0,4}-[0-9a-f]{64}")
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
    # B-2: a success pair must be bound to this execution and this request.
    # The workflow touches execution-started before the credential step, and
    # the runner stamps verification.json with the admitted request_id, so a
    # stale or forged verification record from another request (or a pair
    # with no execution at all) can never certify persistence. An unchanged
    # pair additionally requires an actual independent read: the producer's
    # no-read ``writer-confirmed-unchanged`` self-attestation is not
    # independent evidence and leaves the outcome uncertain.
    result_request_id = _bounded_id(result.get("request_id"), _REQUEST_ID)
    if (result_request_id is not None and len(result_request_id) > 64
            and _bounded_id(result_request_id, _PR_LESSON_REQUEST_ID) is None):
        result_request_id = None
    # No separate length check: binding requires equality with the
    # already length-bounded result_request_id.
    verification_request_id = _bounded_id(
        verification.get("request_id"), _REQUEST_ID)
    bound = (result_request_id is not None
             and verification_request_id == result_request_id)
    # Internally inconsistent pairs never certify: attempts, readback, and
    # reason codes must match the claimed outcome on both records.
    success_pair = started and paired and bound and (
        (writer_status == "persisted" and independent_status == "verified-current-state"
         and verification.get("persisted_state_verified") is True
         and verification.get("read_performed") is True
         and type(result.get("write_attempts")) is int
         and result.get("write_attempts") == 1
         and result.get("readback_verified") is True
         and result.get("reason_code") == "exact-canonical-readback-confirmed"
         and verification.get("reason_code") in (
             "independent-exact-canonical-state-confirmed",
             "independent-active-readback-and-cases-confirmed"))
        or (writer_status == "unchanged" and independent_status == "no-new-write"
            and verification.get("read_performed") is True
            and verification.get("reason_code") == "independent-reused-state-confirmed"
            and type(result.get("write_attempts")) is int
            and result.get("write_attempts") == 0
            and result.get("readback_verified") is True
            and result.get("reason_code") in (
                "identical-canonical-content", "direct-duplicate-reused"))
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
    # Preserve a bounded attempt count instead of silently nulling it: an
    # attempts=2 receipt is evidence a write may have happened twice and
    # must stay visible (and reconciliation-requiring) in the diagnostic.
    if type(attempts) is not int or not 0 <= attempts <= 1000:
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
    reconciliation_required = (
        status in ("uncertain", "unverified", "conflict", "unavailable")
        or (not success_pair and (recovered or recovery_reason != "none"
                                  or (attempts is not None and attempts >= 1))))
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
        # "not-run" only when no verification record exists at all; an
        # unknown reason from a verifier that did run is "other" (B-8).
        "independent_reason_code": _enum(
            verification.get("reason_code"), VERIFY_REASONS,
            "other" if verification else "not-run"),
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
            "request_id": result_request_id,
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
    payload = (json.dumps(sanitize(args.root), sort_keys=True, indent=2) + "\n").encode()
    # Atomic publish via a unique O_EXCL temp file in the same directory:
    # a pre-planted symlink is never followed, and a killed process never
    # leaves a partially overwritten diagnostic.
    fd, pending = tempfile.mkstemp(
        dir=args.output.parent, prefix=args.output.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as sink:
            sink.write(payload)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(pending, args.output)
    except BaseException:
        if pending is not None:
            try:
                os.unlink(pending)
            except OSError:
                pass
        raise
    dir_fd = os.open(args.output.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)

if __name__ == "__main__":
    main()
