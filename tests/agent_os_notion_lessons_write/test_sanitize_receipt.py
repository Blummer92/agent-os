"""Writer-observability acceptance tests: allowlists, correlation, reconcile.

Synthetic fixtures only; no network, no Notion, no GitHub.
"""
from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
from types import SimpleNamespace
import sys
from pathlib import Path

import pytest

from scripts.agent_os_notion_lessons_write import reconcile as reconcile_module
from scripts.agent_os_notion_lessons_write import sanitize_receipt
from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.reconcile import CLASSIFICATIONS, reconcile
from scripts.agent_os_notion_lessons_write.runner import _bounded_reason
from scripts.agent_os_notion_lessons_write.sanitize_receipt import (
    REASONS, RECOVERY_REASONS, VERIFY_REASONS, _read, sanitize,
)

# Inspect the imported package, including a scratch/mutmut instrumented copy.
PKG = Path(reconcile_module.__file__).resolve().parent
CANARY = "CANARY-private-secret-page-id-123e4567-e89b-12d3-a456-426614174000"
ENV = {"GITHUB_RUN_ID": "123456789", "GITHUB_RUN_ATTEMPT": "1",
       "GITHUB_SHA": "a" * 40}
FP = "b" * 64
REV = "2026-12-21T00:00:00.000Z"
REV_LATER = "2026-12-22T00:00:00.000Z"


def write_root(tmp_path, result=None, verification=None, started=False,
               admission=None, raw_result=None, raw_verification=None):
    if started:
        (tmp_path / "execution-started").write_text("", encoding="utf-8")
    if raw_result is not None:
        (tmp_path / "result.json").write_text(raw_result, encoding="utf-8")
    elif result is not None:
        (tmp_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
    if admission is not None:
        (tmp_path / "admission.json").write_text(json.dumps(admission), encoding="utf-8")
    if raw_verification is not None:
        (tmp_path / "verification.json").write_text(raw_verification, encoding="utf-8")
    elif verification is not None:
        (tmp_path / "verification.json").write_text(json.dumps(verification), encoding="utf-8")
    return tmp_path


def blocked(code="live-schema-drift", **extra):
    base = {"status": "blocked", "reason_code": code, "write_attempts": 0,
            "readback_verified": False, "request_id": "v57-ll-031-20261209",
            "lesson_id": "LL-31", "comment_id": 7930466138, "stage": "execution"}
    base.update(extra)
    return base


# --- Completeness: producer literals must all survive (anti-drift) ---


def _production_nodes(tree):
    """Walk production AST nodes, not mutmut's synthetic variant bodies.

    Mutmut copies each instrumented function into an original implementation
    (x_<name>__mutmut_orig) and many x_<name>__mutmut_<N> candidates.
    Candidate literals are *not* producer reason codes. Keep the original
    implementation in the inventory, including during mutation tests, while
    the runtime tests independently exercise each selected candidate.
    """
    pending = [tree]
    while pending:
        node = pending.pop()
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and "__mutmut_" in node.name
                and not node.name.endswith("__mutmut_orig")):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


# Every package module is partitioned exactly once: diagnostic producers
# route reason codes through sanitize_receipt's allowlists; non-diagnostic
# modules never reach the public diagnostic, and their codes are
# snapshot-asserted so a new code (or a new module) fails this test until
# it is consciously classified. The mutmut instrumented copy contains the
# whole package, so the partition holds there too.
DIAGNOSTIC_PRODUCERS = frozenset((
    "writer.py", "live.py", "create_reservation.py", "admission.py",
    "lesson_approval.py", "verify_live_write.py", "runner.py",
    "catalog.py", "sanitize_receipt.py",
))
NON_DIAGNOSTIC_CODES = {
    # The protected challenge reviewer has a separate private finite-code
    # receipt; these modules never feed the public Notion Actions sanitizer.
    # Exact snapshots retain the anti-drift assertion instead of weakening it.
    "challenge_revision.py": frozenset((
        "challenge-dormant-state-required",
        "challenge-grant-scope-mismatch",
        "challenge-lesson-identity-invalid",
        "challenge-lesson-missing",
        "challenge-no-diff-to-publish",
        "challenge-owner-grant-changed",
        "challenge-owner-grant-unverified",
        "challenge-owner-review-unverified",
        "challenge-preview-not-current",
        "challenge-review-command-invalid",
        "challenge-review-missing",
        "challenge-review-not-approved",
        "challenge-review-revoked",
        "challenge-review-write-unconfirmed",
        "challenge-source-provenance-mismatch",
        "challenge-source-revision-stale",
        "challenge-source-unverified",
        "challenge-update-claim-conflict",
        "challenge-update-replay-conflict",
        "challenge-update-replay-readback-unconfirmed",
    )),
    "challenge_review_runner.py": frozenset((
        "challenge-update-policy-off",
        "challenge-update-unavailable",
        "owner-review-verified",
    )),
    "__init__.py": frozenset(),
    "activation_intent.py": frozenset(),
    # Prints to the owner's terminal; never part of the sanitized receipt.
    "activation_witness.py": frozenset(("activation-reader-unavailable",)),
    "auto_publish.py": frozenset((
        "auto-context-untrusted", "auto-create-digest-unverified",
        "auto-draft-defaults-unverified", "auto-enrollment-invalid",
        "auto-entry-not-create", "auto-main-moved",
        "auto-reader-contract-invalid", "auto-repository-unverified",
        "auto-reviewed-content-duplicate", "auto-staged-create-not-admitted",
        "execution-incomplete", "independent-readback-unconfirmed",
        "reviewed-main-enrollment",
    )),
    "learning_connection.py": frozenset((
        "learning-grant-unverified", "learning-proposal-invalid",
        "learning-publication-config-invalid",
        "learning-publication-defaults-unverified",
        "learning-publication-not-admitted",
        "learning-publication-source-invalid",
        "learning-publication-source-mismatch",
        "learning-publication-switch-invalid",
        "learning-qualification-metadata-invalid",
        "learning-qualification-shape-invalid", "learning-stage-invalid",
    )),
    # Answers the publisher only; its reasons never leave the ports.
    "publication_ports.py": frozenset((
        "staged-learning-unavailable", "staged-review-unverified",
        "standing-policy-expired", "standing-policy-invalid")),
    "learning_journal_ipc.py": frozenset((
        "learning-journal-key-invalid", "learning-journal-keys-unverified",
        "learning-journal-message-invalid",
        "learning-journal-message-unbounded",
        "learning-journal-operation-invalid",
        "learning-journal-socket-invalid",
        "learning-journal-stage-unverified",
    )),
    "protected_publisher.py": frozenset((
        "canonical-lessons-destination-mismatch",
        "learning-recovery-cursor-untrusted",
        "novel-review-source-unavailable",
    )),
    "publisher_service.py": frozenset(),
    "qa_readiness.py": frozenset(),
    "qa_v2_assignment_readback.py": frozenset(),
    "reconcile.py": frozenset((
        "ambiguous-identity", "archived-page-present",
        "complete-canonical-query-empty", "content-mismatch",
        "content-unverified", "credential-unavailable",
        "exact-content-confirmed", "incomplete-query",
        "invalid-expected-identity", "later-revision-present",
        "multiple-matches", "read-timeout", "read-unavailable",
        "reconciliation-not-authorized", "revision-differs-content-equal",
    )),
    "relevance_qualification.py": frozenset(),
    "reviewed_enrollment.py": frozenset(),
}


def _codes_in(tree):
    """Finite reason literals in every producer form: exception/outcome
    calls (plain or attribute), reason_code/recovery_reason keywords,
    dict-literal entries, and subscript assignments."""
    codes = set()
    for node in _production_nodes(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fname = node.func.attr
            else:
                fname = None
            if fname in ("WriteBlocked", "ValueError") and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and type(arg.value) is str:
                    codes.add(arg.value)
            elif fname in ("_outcome", "_require_complete_query") \
                    and len(node.args) >= 2:
                arg = node.args[1]
                if isinstance(arg, ast.Constant) and type(arg.value) is str:
                    codes.add(arg.value)
            elif fname == "_unverified" and node.args:
                for sub in ast.walk(node.args[0]):
                    if isinstance(sub, ast.Constant) and type(sub.value) is str:
                        codes.add(sub.value)
        if isinstance(node, ast.keyword) \
                and node.arg in ("reason_code", "recovery_reason"):
            for sub in ast.walk(node.value):
                if isinstance(sub, ast.Constant) and type(sub.value) is str:
                    codes.add(sub.value)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) \
                        and key.value in ("reason_code", "recovery_reason"):
                    for sub in ast.walk(value):
                        if isinstance(sub, ast.Constant) \
                                and type(sub.value) is str:
                            codes.add(sub.value)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) \
                else [node.target]
            for target in targets:
                if (isinstance(target, ast.Subscript)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value in ("reason_code",
                                                   "recovery_reason")
                        and node.value is not None):
                    for sub in ast.walk(node.value):
                        if isinstance(sub, ast.Constant) \
                                and type(sub.value) is str:
                            codes.add(sub.value)
    # Every finite reason code is hyphenated; this drops status/phase
    # literals swept up from conditional expressions.
    return frozenset(code for code in codes if "-" in code)


def test_every_producer_reason_literal_is_allowlisted():
    actual_files = frozenset(path.name for path in PKG.glob("*.py"))
    assert DIAGNOSTIC_PRODUCERS | frozenset(NON_DIAGNOSTIC_CODES) == actual_files
    assert not DIAGNOSTIC_PRODUCERS & frozenset(NON_DIAGNOSTIC_CODES)
    diagnostic = frozenset().union(*(
        _codes_in(ast.parse((PKG / name).read_text(encoding="utf-8")))
        for name in sorted(DIAGNOSTIC_PRODUCERS)))
    assert len(diagnostic) > 90  # enumeration really ran
    allowed = REASONS | VERIFY_REASONS | RECOVERY_REASONS
    # Exact both ways: no unallowlisted producer code, no dead allowlist
    # entry masking drift.
    assert diagnostic == allowed, (
        sorted(diagnostic - allowed), sorted(allowed - diagnostic))
    for name, snapshot in sorted(NON_DIAGNOSTIC_CODES.items()):
        enumerated = _codes_in(
            ast.parse((PKG / name).read_text(encoding="utf-8")))
        assert enumerated == snapshot, (name, sorted(enumerated ^ snapshot))


def test_dead_precheck_code_removed_and_unknown_fails_closed(tmp_path):
    assert "precheck-incomplete" not in REASONS
    assert "admission-failed" not in REASONS
    diag = sanitize(write_root(tmp_path, blocked("precheck-incomplete")), ENV)
    assert diag["writer_reason_code"] == "other"
    assert diag["reason_code"] == "other"


# --- Acceptance A ---

@pytest.mark.parametrize("code", [
    # the 25 writer codes that collapsed to "other" in Dec 10-11
    "ambiguous-duplicate-scan", "descriptive-option-not-in-live-schema",
    "inactive-data-source", "inactive-page", "incomplete-page-property",
    "incomplete-reconciliation", "inconsistent-page-text",
    "lesson-appeared-before-create", "lesson-identity-changed",
    "live-schema-drift", "malformed-duplicate-source-state",
    "malformed-duplicate-title", "malformed-page", "malformed-page-properties",
    "non-text-lesson-content", "page-destination-mismatch",
    "page-identity-mismatch", "page-property-type-mismatch",
    "page-revision-required", "protected-activation-field-refused",
    "qa-draft-create-only", "query-identity-mismatch",
    "schema-destination-mismatch", "supporting-evidence-would-be-lost",
    "update-target-missing",
    # live / reservation / admission / approval / catalog families
    "create-only-duplicate-scan", "create-reservation-already-consumed",
    "create-reservation-unconfirmed", "finite-lesson-identity-required",
    "invalid-notion-identity", "lesson-edit-invalid", "lesson-pr-not-ready",
    "reviewed-request-unknown", "notion-write-outcome-unconfirmed",
])
def test_known_codes_survive_sanitization(tmp_path, code):
    diag = sanitize(write_root(tmp_path, blocked(code)), ENV)
    assert diag["writer_reason_code"] == code
    assert diag["reason_code"] == code
    assert diag["status"] == "blocked"
    assert diag["write_attempts"] == 0
    assert diag["safe_to_retry"] is False
    assert diag["reconciliation_required"] is False


@pytest.mark.parametrize("code", [
    "novel-create-independent-context-invalid", "active-readback-receipt-required",
])
def test_verifier_refusals_do_not_collapse_to_not_run(tmp_path, code):
    diag = sanitize(write_root(
        tmp_path, blocked(),
        {"status": "unverified", "reason_code": code,
         "persisted_state_verified": False}), ENV)
    assert diag["independent_reason_code"] == code
    assert diag["independent_state"] == "unverified"


def test_unknown_code_generic_and_sensitive_never_public(tmp_path):
    result = blocked(CANARY, page_id=CANARY, title=CANARY, error=CANARY,
                     request_id=CANARY, lesson_id=CANARY, comment_id=CANARY)
    diag = sanitize(write_root(tmp_path, result,
                               {"status": "unverified", "reason_code": CANARY}), ENV)
    assert diag["writer_reason_code"] == "other"
    # Verification ran and produced an unknown reason: "other", not "not-run".
    assert diag["independent_reason_code"] == "other"
    assert CANARY not in json.dumps(diag)
    assert "page_id" not in json.dumps(diag)
    assert diag["correlation"]["request_id"] is None
    assert diag["correlation"]["lesson_id"] is None
    assert diag["correlation"]["comment_id"] is None


def test_recovery_reason_and_flags_projected_safely(tmp_path):
    result = blocked("write-or-readback-unconfirmed", status="uncertain",
                     write_attempts=1, recovery_reason="recovery-ambiguous",
                     create_receipt_recovered=True,
                     update_receipt_recovered="yes",
                     create_reservation_acquired=True)
    diag = sanitize(write_root(tmp_path, result, started=True), ENV)
    assert diag["recovery_reason"] == "recovery-ambiguous"
    assert diag["create_receipt_recovered"] is True
    assert diag["update_receipt_recovered"] is False  # strict bool only
    assert diag["create_reservation_acquired"] is True
    assert diag["status"] == "uncertain"
    assert diag["reconciliation_required"] is True
    assert diag["provider_attempt_confirmed"] is False
    assert diag["correlation"]["provider_attempt_confirmed"] is False


def test_unknown_recovery_reason_fails_closed(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(recovery_reason=CANARY)), ENV)
    assert diag["recovery_reason"] == "none"
    assert CANARY not in json.dumps(diag)


def test_missing_receipt_is_not_zero_write_success(tmp_path):
    diag = sanitize(write_root(tmp_path, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "execution-incomplete"
    assert diag["write_attempts"] is None
    assert diag["persisted_state_verified"] is False
    assert diag["safe_to_retry"] is False
    assert diag["correlation"]["receipt_exists"] is False
    assert diag["correlation"]["execution_started"] is True
    assert diag["reconciliation_required"] is True


def test_interrupted_provisional_receipt_not_safe_retry(tmp_path):
    provisional = {"status": "uncertain", "reason_code": "execution-incomplete",
                   "write_attempts": 1, "request_id": "v57-ll-031-20261209",
                   "comment_id": 42, "stage": "current-request"}
    diag = sanitize(write_root(tmp_path, provisional, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["safe_to_retry"] is False
    assert diag["provider_attempt_confirmed"] is False  # never inferred
    assert diag["correlation"]["provider_attempt_confirmed"] is False
    assert diag["correlation"]["execution_stage"] == "current-request"
    assert diag["correlation"]["comment_id"] == 42


def test_persistence_requires_independent_verification(tmp_path):
    persisted = blocked("exact-canonical-readback-confirmed", status="persisted",
                        write_attempts=1, readback_verified=True)
    diag = sanitize(write_root(tmp_path, persisted), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["readback_verified"] is False
    assert diag["write_causality_established"] is False


def test_diagnostic_creates_no_authority(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked()), ENV)
    assert diag["safe_to_retry"] is False
    assert diag["publication_authorized"] is False
    assert diag["activation_authorized"] is False
    assert diag["write_causality_established"] is False
    assert diag["correlation"]["safe_to_retry"] is False


# --- Acceptance B: correlation producer ---

def test_success_pair_correlation_block(tmp_path):
    persisted = blocked("exact-canonical-readback-confirmed", status="persisted",
                        write_attempts=1, readback_verified=True)
    verification = {"status": "verified-current-state",
                    "reason_code": "independent-exact-canonical-state-confirmed",
                    "persisted_state_verified": True, "read_performed": True,
                    "request_id": "v57-ll-031-20261209"}
    diag = sanitize(write_root(tmp_path, persisted, verification, started=True), ENV)
    assert diag["schema_version"] == 1  # summary-step gate; v2 is inside correlation
    assert diag["status"] == "persisted"
    assert diag["persisted_state_verified"] is True
    assert diag["readback_verified"] is True
    assert diag["reconciliation_required"] is False
    assert diag["correlation"] == {
        "schema_version": 2,
        "request_id": "v57-ll-031-20261209", "lesson_id": "LL-31",
        "comment_id": 7930466138, "run_id": 123456789, "run_attempt": 1,
        "head_sha": "a" * 40, "execution_stage": "execution",
        "execution_started": True, "receipt_exists": True,
        "provider_attempt_confirmed": False,
        "persisted_state_verified": True,
        "write_causality_established": False,
        "reconciliation_required": False, "safe_to_retry": False,
    }


def test_unchanged_success_pair(tmp_path):
    unchanged = blocked("identical-canonical-content", status="unchanged",
                        readback_verified=True)
    verification = {"status": "no-new-write",
                    "reason_code": "independent-reused-state-confirmed",
                    "persisted_state_verified": False, "read_performed": True,
                    "request_id": "v57-ll-031-20261209"}
    diag = sanitize(write_root(tmp_path, unchanged, verification, started=True), ENV)
    assert diag["status"] == "unchanged"
    assert diag["persisted_state_verified"] is False
    assert diag["readback_verified"] is True
    assert diag["reconciliation_required"] is False


def test_prewrite_refusal_stage_and_zero_attempts(tmp_path):
    diag = sanitize(write_root(
        tmp_path, blocked("lesson-approval-missing", stage="current-request")), ENV)
    assert diag["reason_code"] == "lesson-approval-missing"
    assert diag["write_attempts"] == 0
    assert diag["correlation"]["execution_stage"] == "current-request"
    assert diag["reconciliation_required"] is False


def test_stale_conflict_survives(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(
        "stale-revision-refused", status="conflict")), ENV)
    assert diag["status"] == "conflict"
    assert diag["reason_code"] == "stale-revision-refused"
    assert diag["safe_to_retry"] is False


@pytest.mark.parametrize("raw", ["", "{", '{"status": "persisted"', "[1,2]", "null", '"x"'])
def test_missing_truncated_malformed_receipt_fails_closed(tmp_path, raw):
    diag = sanitize(write_root(tmp_path, raw_result=raw, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "execution-incomplete"
    assert diag["write_attempts"] is None
    assert diag["persisted_state_verified"] is False
    assert diag["safe_to_retry"] is False


def test_malformed_verification_fails_closed(tmp_path):
    persisted = blocked("exact-canonical-readback-confirmed", status="persisted",
                        write_attempts=1, readback_verified=True)
    diag = sanitize(write_root(tmp_path, persisted, raw_verification="{broken",
                               started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["independent_state"] == "not-run"


def test_contradictory_pair_is_uncertain(tmp_path):
    diag = sanitize(write_root(
        tmp_path, blocked(),
        {"status": "verified-current-state",
         "reason_code": "independent-exact-canonical-state-confirmed",
         "persisted_state_verified": True}, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "write-or-readback-unconfirmed"
    assert diag["writer_reason_code"] == "live-schema-drift"  # cause preserved
    assert diag["persisted_state_verified"] is False
    assert diag["reconciliation_required"] is True


def test_killed_after_start_no_receipt(tmp_path):
    diag = sanitize(write_root(tmp_path, started=True), {})
    assert diag["correlation"]["run_id"] is None
    assert diag["correlation"]["head_sha"] is None
    assert diag["correlation"]["execution_stage"] == "unknown"
    assert diag["status"] == "uncertain"


def test_provider_timeout_uncertain(tmp_path):
    result = blocked("notion-write-outcome-unconfirmed", status="uncertain",
                     write_attempts=1, recovery_reason="recovery-not-visible")
    diag = sanitize(write_root(tmp_path, result, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["writer_reason_code"] == "notion-write-outcome-unconfirmed"
    assert diag["recovery_reason"] == "recovery-not-visible"
    assert diag["safe_to_retry"] is False
    assert diag["reconciliation_required"] is True


def test_duplicate_delivery_idempotent(tmp_path):
    root = write_root(tmp_path, blocked(), started=True)
    first = sanitize(root, ENV)
    second = sanitize(root, ENV)
    assert first == second


@pytest.mark.parametrize("env", [
    {"GITHUB_RUN_ID": CANARY, "GITHUB_RUN_ATTEMPT": "0", "GITHUB_SHA": "xyz"},
    {"GITHUB_RUN_ID": "12x", "GITHUB_RUN_ATTEMPT": "1001", "GITHUB_SHA": "A" * 40},
    {"GITHUB_RUN_ID": "-5", "GITHUB_RUN_ATTEMPT": "", "GITHUB_SHA": "a" * 39},
    {"GITHUB_RUN_ID": "9" * 25, "GITHUB_RUN_ATTEMPT": "1.5", "GITHUB_SHA": "g" * 40},
])
def test_private_or_malformed_env_injection_dropped(tmp_path, env):
    diag = sanitize(write_root(tmp_path, blocked()), env)
    assert diag["correlation"]["run_id"] is None
    assert diag["correlation"]["run_attempt"] is None
    assert diag["correlation"]["head_sha"] is None
    assert CANARY not in json.dumps(diag)


@pytest.mark.parametrize("value", [True, 0, -1, 10**19, 1.5, "42"])
def test_comment_id_strict_shape(tmp_path, value):
    diag = sanitize(write_root(tmp_path, blocked(comment_id=value)), ENV)
    assert diag["correlation"]["comment_id"] is None


@pytest.mark.parametrize("value", ["LL-0", "ll-31", "LL-31x", "LL-", 31, None])
def test_lesson_id_strict_shape(tmp_path, value):
    diag = sanitize(write_root(tmp_path, blocked(lesson_id=value)), ENV)
    assert diag["correlation"]["lesson_id"] is None


def test_unauthorized_publication_attempt_gets_no_authority(tmp_path):
    result = blocked(publication_authorized=True, activation_authorized=True,
                     safe_to_retry=True, write_causality_established=True,
                     provider_attempt_confirmed=True)
    diag = sanitize(write_root(tmp_path, result), ENV)
    assert diag["publication_authorized"] is False
    assert diag["activation_authorized"] is False
    assert diag["safe_to_retry"] is False
    assert diag["write_causality_established"] is False
    assert diag["provider_attempt_confirmed"] is False


def test_admission_fallback_when_not_started(tmp_path):
    admission = {"status": "admitted", "reason_code": "explicit-bounded-owner-request",
                 "request_id": "v57-ll-031-20261209", "comment_id": 7,
                 "stage": "admission", "write_attempts": 0}
    diag = sanitize(write_root(tmp_path, admission=admission), ENV)
    assert diag["status"] == "admitted"
    assert diag["correlation"]["receipt_exists"] is False
    assert diag["correlation"]["execution_stage"] == "admission"
    assert diag["correlation"]["comment_id"] == 7


def test_attempts_strict_int(tmp_path):
    for value in (True, -1, "1", None, 1001, 1.5):
        diag = sanitize(write_root(tmp_path, blocked(write_attempts=value)), ENV)
        assert diag["write_attempts"] is None, value
    # Bounded counts above 1 are preserved, never silently nulled (B-4).
    for value in (0, 1, 2, 1000):
        diag = sanitize(write_root(tmp_path, blocked(write_attempts=value)), ENV)
        assert diag["write_attempts"] == value


# --- Runner bounded reason ---

@pytest.mark.parametrize("code", [
    "lesson-edit-invalid", "lesson-edit-missing", "lesson-evidence-invalid",
    "lesson-pr-not-ready", "lesson-proposal-invalid",
    "create-reservation-context-incomplete",
    "existing-notion-credential-unavailable",
    "novel-create-protected-context-required", "novel-create-content-invalid",
    "invalid-notion-identity", "lesson-approval-missing",
])
def test_runner_known_admission_reasons_survive(code):
    assert _bounded_reason(WriteBlocked(code)) == code


@pytest.mark.parametrize("exc", [
    WriteBlocked(CANARY), WriteBlocked(), WriteBlocked("a", "b"),
    WriteBlocked(123),
])
def test_runner_unknown_reason_bounded(exc):
    assert _bounded_reason(exc) == "bounded-request-unavailable"


# --- Acceptance C: reconcile ---

class FakeClient:
    """Records every call; only the read method exists on the happy path."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def query_by_lesson_id(self, lesson_id):
        self.calls.append(("query_by_lesson_id", lesson_id))
        if self.error is not None:
            raise self.error
        return self.result

    def __getattr__(self, name):
        def forbidden(*args, **kwargs):
            self.calls.append((name, args))
            raise AssertionError(f"mutation path called: {name}")
        return forbidden


def page(fingerprint=FP, revision=REV, lesson_id="LL-31", identity_valid=True):
    return {"lesson_id": lesson_id, "revision": revision,
            "content_fingerprint": fingerprint, "identity_valid": identity_valid}


def query(pages, **extra):
    base = {"complete": True, "canonical": True, "authorized": True,
            "evidence": "complete-canonical-query", "has_more": False,
            "next_cursor": None, "pages": pages}
    base.update(extra)
    return base


EXPECTED = {"lesson_id": "LL-31", "content_fingerprint": FP,
            "expected_revision": REV}


def run_reconcile(client, expected=EXPECTED, **kwargs):
    kwargs.setdefault("authorized", True)
    outcome = reconcile(expected, client, **kwargs)
    assert outcome["classification"] in CLASSIFICATIONS
    assert outcome["safe_to_retry"] is False
    assert outcome["write_authorized"] is False
    assert outcome["publication_authorized"] is False
    assert outcome["activation_authorized"] is False
    assert CANARY not in json.dumps(outcome)
    # Read-only enforcement: the only call ever made is the bounded read.
    assert all(call[0] == "query_by_lesson_id" for call in client.calls)
    return outcome


def test_reconcile_present_exact():
    client = FakeClient(query([page()]))
    outcome = run_reconcile(client)
    assert outcome["classification"] == "PRESENT_EXACT"
    assert outcome["match_count"] == 1
    assert outcome["read_performed"] is True
    assert client.calls == [("query_by_lesson_id", "LL-31")]


def test_reconcile_present_exact_without_expected_revision():
    expected = {"lesson_id": "LL-31", "content_fingerprint": FP}
    outcome = run_reconcile(FakeClient(query([page(revision=REV_LATER)])), expected)
    assert outcome["classification"] == "PRESENT_EXACT"


def test_reconcile_present_revised_later_edit():
    outcome = run_reconcile(FakeClient(query([
        page(fingerprint="c" * 64, revision=REV_LATER)])))
    assert outcome["classification"] == "PRESENT_REVISED"
    assert outcome["reason_code"] == "later-revision-present"


def test_reconcile_present_revised_same_content_other_revision():
    outcome = run_reconcile(FakeClient(query([
        page(revision="2026-12-20T00:00:00.000Z")])))
    assert outcome["classification"] == "PRESENT_REVISED"
    assert outcome["reason_code"] == "revision-differs-content-equal"


def test_reconcile_present_mismatch():
    outcome = run_reconcile(FakeClient(query([page(fingerprint="c" * 64)])))
    assert outcome["classification"] == "PRESENT_MISMATCH"
    assert outcome["match_count"] == 1


def test_reconcile_absent_verified_only_complete_canonical():
    outcome = run_reconcile(FakeClient(query([])))
    assert outcome["classification"] == "ABSENT_VERIFIED"
    assert outcome["match_count"] == 0


@pytest.mark.parametrize("extra", [
    {"complete": False}, {"canonical": False}, {"authorized": False},
    {"evidence": "partial"}, {"evidence": None}, {"complete": "yes"},
])
def test_reconcile_empty_without_complete_evidence_is_unverified(extra):
    outcome = run_reconcile(FakeClient(query([], **extra)))
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["classification"] != "ABSENT_VERIFIED"


def test_reconcile_ambiguous_multiple():
    outcome = run_reconcile(FakeClient(query([page(), page()])))
    assert outcome["classification"] == "AMBIGUOUS"
    assert outcome["match_count"] == 2


@pytest.mark.parametrize("bad_page", [
    page(identity_valid=False), page(lesson_id="LL-32"), {"lesson_id": "LL-31"},
    "not-a-page", None,
])
def test_reconcile_ambiguous_identity(bad_page):
    outcome = run_reconcile(FakeClient(query([bad_page])))
    assert outcome["classification"] == "AMBIGUOUS"


@pytest.mark.parametrize("error,reason", [
    (TimeoutError(CANARY), "read-timeout"),
    (RuntimeError(CANARY), "read-unavailable"),
    (PermissionError(CANARY), "read-unavailable"),
])
def test_reconcile_read_failure_unverified_never_absent(error, reason):
    outcome = run_reconcile(FakeClient(error=error))
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["reason_code"] == reason
    assert outcome["read_performed"] is True


@pytest.mark.parametrize("result", [
    None, [], "x", {}, {"pages": "x"}, {"pages": [page()] * 101},
    {"pages": None},
])
def test_reconcile_malformed_query_unverified(result):
    outcome = run_reconcile(FakeClient(result))
    assert outcome["classification"] == "UNVERIFIED"


def test_reconcile_unauthorized_no_read():
    client = FakeClient(query([]))
    outcome = run_reconcile(client, authorized=False)
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["reason_code"] == "reconciliation-not-authorized"
    assert outcome["read_performed"] is False
    assert client.calls == []


def test_reconcile_missing_credential_no_read():
    client = FakeClient(query([]))
    outcome = run_reconcile(client, credential_present=False)
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["reason_code"] == "credential-unavailable"
    assert client.calls == []


@pytest.mark.parametrize("expected", [
    None, [], {}, {"lesson_id": "LL-0", "content_fingerprint": FP},
    {"lesson_id": "LL-31", "content_fingerprint": "xyz"},
    {"lesson_id": "LL-31", "content_fingerprint": FP, "expected_revision": "soon"},
    {"lesson_id": CANARY, "content_fingerprint": FP},
])
def test_reconcile_invalid_expected_no_read(expected):
    client = FakeClient(query([]))
    outcome = run_reconcile(client, expected)
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["reason_code"] == "invalid-expected-identity"
    assert client.calls == []


@pytest.mark.parametrize("bad_page", [
    page(fingerprint="xyz"), page(revision="soon"), page(fingerprint=None),
])
def test_reconcile_present_but_content_unverified(bad_page):
    outcome = run_reconcile(FakeClient(query([bad_page])))
    assert outcome["classification"] == "UNVERIFIED"
    assert outcome["reason_code"] == "content-unverified"


def test_reconcile_module_has_no_mutation_surface():
    tree = ast.parse(Path(reconcile_module.__file__).read_text(encoding="utf-8"))
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    forbidden = {"create", "update", "delete", "post", "patch", "put",
                 "reserve_create", "reserve", "retry", "activate", "publish"}
    assert not (called & forbidden), called & forbidden
    imported = {alias.name for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names}
    assert not ({"writer", "live", "urllib", "requests"} & imported)


# --- Exact-shape assertions (mutation hardening) ---

def _expected_outcome(classification, reason, lesson_id="LL-31",
                      match_count=None, read_performed=False):
    return {"classification": classification, "reason_code": reason,
            "lesson_id": lesson_id, "match_count": match_count,
            "read_performed": read_performed, "write_authorized": False,
            "publication_authorized": False, "activation_authorized": False,
            "safe_to_retry": False}


@pytest.mark.parametrize("client,kwargs,expected", [
    (FakeClient(query([page()])), {},
     _expected_outcome("PRESENT_EXACT", "exact-content-confirmed", match_count=1, read_performed=True)),
    (FakeClient(query([page(fingerprint="c" * 64, revision=REV_LATER)])), {},
     _expected_outcome("PRESENT_REVISED", "later-revision-present", match_count=1, read_performed=True)),
    (FakeClient(query([page(revision="2026-12-20T00:00:00.000Z")])), {},
     _expected_outcome("PRESENT_REVISED", "revision-differs-content-equal", match_count=1, read_performed=True)),
    (FakeClient(query([page(fingerprint="c" * 64)])), {},
     _expected_outcome("PRESENT_MISMATCH", "content-mismatch", match_count=1, read_performed=True)),
    (FakeClient(query([])), {},
     _expected_outcome("ABSENT_VERIFIED", "complete-canonical-query-empty", match_count=0, read_performed=True)),
    (FakeClient(query([], complete=False)), {},
     _expected_outcome("UNVERIFIED", "incomplete-query", match_count=0, read_performed=True)),
    (FakeClient(query([page(), page()])), {},
     _expected_outcome("AMBIGUOUS", "multiple-matches", match_count=2, read_performed=True)),
    (FakeClient(query([page(identity_valid=False)])), {},
     _expected_outcome("AMBIGUOUS", "ambiguous-identity", match_count=1, read_performed=True)),
    (FakeClient(error=TimeoutError("x")), {},
     _expected_outcome("UNVERIFIED", "read-timeout", read_performed=True)),
    (FakeClient(error=RuntimeError("x")), {},
     _expected_outcome("UNVERIFIED", "read-unavailable", read_performed=True)),
    (FakeClient(None), {},
     _expected_outcome("UNVERIFIED", "incomplete-query", read_performed=True)),
    (FakeClient({"pages": "x"}), {},
     _expected_outcome("UNVERIFIED", "incomplete-query", read_performed=True)),
    (FakeClient(query([page(fingerprint="xyz")])), {},
     _expected_outcome("UNVERIFIED", "content-unverified", match_count=1, read_performed=True)),
    (FakeClient(query([])), {"authorized": False},
     _expected_outcome("UNVERIFIED", "reconciliation-not-authorized")),
    (FakeClient(query([])), {"credential_present": False},
     _expected_outcome("UNVERIFIED", "credential-unavailable")),
])
def test_reconcile_exact_outcome_dicts(client, kwargs, expected):
    assert run_reconcile(client, **kwargs) == expected


def test_reconcile_default_is_unauthorized_and_exactly_100_pages():
    client = FakeClient(query([]))
    assert reconcile(EXPECTED, client) == _expected_outcome(
        "UNVERIFIED", "reconciliation-not-authorized")
    assert client.calls == []
    outcome = run_reconcile(FakeClient(query([page()] * 100)))
    assert outcome == _expected_outcome(
        "AMBIGUOUS", "multiple-matches", match_count=100, read_performed=True)


def test_reconcile_invalid_revision_keeps_lesson_id():
    client = FakeClient(query([]))
    expected = {"lesson_id": "LL-31", "content_fingerprint": FP,
                "expected_revision": "soon"}
    assert run_reconcile(client, expected) == _expected_outcome(
        "UNVERIFIED", "invalid-expected-identity")
    assert client.calls == []


def test_sanitize_exact_blocked_dict(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(
        update_receipt_recovered=True, comment_id=10**18)),
        {"GITHUB_RUN_ID": str(10**18), "GITHUB_RUN_ATTEMPT": "1000",
         "GITHUB_SHA": "a" * 40})
    assert diag == {
        "schema_version": 1, "execution_started": False,
        "execution_receipt_present": True, "writer_status": "blocked",
        "writer_reason_code": "live-schema-drift", "status": "blocked",
        "reason_code": "live-schema-drift", "write_attempts": 0,
        "provider_attempt_confirmed": False, "readback_verified": False,
        "independent_state": "not-run", "independent_reason_code": "not-run",
        "persisted_state_verified": False,
        "write_causality_established": False, "recovery_reason": "none",
        "create_receipt_recovered": False, "update_receipt_recovered": True,
        "create_reservation_acquired": False,
        "reconciliation_required": True, "publication_authorized": False,
        "activation_authorized": False, "safe_to_retry": False,
        "correlation": {
            "schema_version": 2, "request_id": "v57-ll-031-20261209",
            "lesson_id": "LL-31", "comment_id": 10**18, "run_id": 10**18,
            "run_attempt": 1000, "head_sha": "a" * 40,
            "execution_stage": "execution", "execution_started": False,
            "receipt_exists": True, "provider_attempt_confirmed": False,
            "persisted_state_verified": False,
            "write_causality_established": False,
            "reconciliation_required": True, "safe_to_retry": False,
        },
    }


def test_sanitize_unavailable_writer_status_exact(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(status="bogus")), ENV)
    assert diag["writer_status"] == "unavailable"
    assert diag["status"] == "unavailable"
    assert diag["execution_started"] is False
    assert diag["execution_receipt_present"] is True


def test_sanitize_started_admitted_or_unavailable_is_incomplete(tmp_path):
    for status in ("admitted", "unavailable", "bogus"):
        diag = sanitize(write_root(
            tmp_path, blocked(status=status), started=True), ENV)
        assert diag["status"] == "uncertain", status
        assert diag["reason_code"] == "execution-incomplete", status
        assert diag["write_attempts"] is None, status


def test_sanitize_unchanged_without_verification_uncertain(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(
        "identical-canonical-content", status="unchanged",
        readback_verified=True), started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "write-or-readback-unconfirmed"


@pytest.mark.parametrize("writer,indep", [
    ("persisted", "no-new-write"), ("unchanged", "verified-current-state"),
    ("blocked", "no-new-write"), ("blocked", "verified-current-state"),
    ("conflict", "verified-current-state"),
])
def test_sanitize_contradictory_matrix(tmp_path, writer, indep):
    diag = sanitize(write_root(
        tmp_path, blocked(status=writer, write_attempts=1),
        {"status": indep, "reason_code": "independent-content-mismatch",
         "persisted_state_verified": True}, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["reconciliation_required"] is True


def test_sanitize_verification_without_result_not_paired(tmp_path):
    diag = sanitize(write_root(
        tmp_path,
        verification={"status": "verified-current-state",
                      "reason_code": "independent-exact-canonical-state-confirmed",
                      "persisted_state_verified": True},
        admission={"status": "admitted",
                   "reason_code": "explicit-bounded-owner-request",
                   "write_attempts": 0}), ENV)
    assert diag["persisted_state_verified"] is False
    assert diag["execution_receipt_present"] is False
    assert diag["correlation"]["receipt_exists"] is False


def test_sanitize_default_environ_from_os(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "777")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    diag = sanitize(write_root(tmp_path, blocked()))
    assert diag["correlation"]["run_id"] == 777
    assert diag["correlation"]["run_attempt"] == 2
    assert diag["correlation"]["head_sha"] == "b" * 40


def test_sanitize_main_writes_diagnostic(tmp_path):
    from scripts.agent_os_notion_lessons_write.sanitize_receipt import main
    import sys
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "out" / "public-diagnostic.json"
    argv = sys.argv
    try:
        sys.argv = ["sanitize_receipt", "--root", str(root),
                    "--output", str(output)]
        main()
    finally:
        sys.argv = argv
    diag = json.loads(output.read_text(encoding="utf-8"))
    assert diag["writer_reason_code"] == "live-schema-drift"
    assert diag["correlation"]["schema_version"] == 2
    assert diag["safe_to_retry"] is False


def test_sanitize_admission_persisted_claim_not_paired(tmp_path):
    diag = sanitize(write_root(
        tmp_path,
        verification={"status": "verified-current-state",
                      "reason_code": "independent-exact-canonical-state-confirmed",
                      "persisted_state_verified": True},
        admission=blocked("exact-canonical-readback-confirmed",
                          status="persisted", write_attempts=1,
                          readback_verified=True)), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False


def test_sanitize_empty_result_with_verification_not_contradictory(tmp_path):
    diag = sanitize(write_root(
        tmp_path, raw_result="{}",
        verification={"status": "verified-current-state",
                      "reason_code": "independent-exact-canonical-state-confirmed",
                      "persisted_state_verified": True}), ENV)
    assert diag["status"] == "unavailable"
    assert diag["writer_status"] == "unavailable"
    assert diag["execution_receipt_present"] is False


def test_sanitize_started_no_result_admission_blocked_incomplete(tmp_path):
    diag = sanitize(write_root(tmp_path, admission=blocked(),
                               started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "execution-incomplete"
    assert diag["write_attempts"] is None


def test_sanitize_id_bounds_exact(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(comment_id=10**18 + 1)),
                    {"GITHUB_RUN_ID": str(10**18 + 1),
                     "GITHUB_RUN_ATTEMPT": "1001", "GITHUB_SHA": "a" * 40})
    assert diag["correlation"]["comment_id"] is None
    assert diag["correlation"]["run_id"] is None
    assert diag["correlation"]["run_attempt"] is None


def test_sanitize_main_exact_output_and_cli_contract(tmp_path, monkeypatch, capsys):
    from scripts.agent_os_notion_lessons_write.sanitize_receipt import main
    import sys
    monkeypatch.setenv("GITHUB_RUN_ID", "555")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "a" / "b" / "c" / "public-diagnostic.json"
    argv = sys.argv
    try:
        for _ in range(2):  # nested parents + exist_ok on rerun
            sys.argv = ["sanitize_receipt", "--root", str(root),
                        "--output", str(output)]
            main()
        expected = json.dumps(sanitize(root), sort_keys=True, indent=2) + "\n"
        assert output.read_text(encoding="utf-8") == expected
        for bad in (["sanitize_receipt", "--output", str(output)],
                    ["sanitize_receipt", "--root", str(root)]):
            sys.argv = bad
            with pytest.raises(SystemExit):
                main()
        sys.argv = ["sanitize_receipt", "--help"]
        with pytest.raises(SystemExit):
            main()
        assert "Sanitized, non-authorizing diagnostics" in capsys.readouterr().out
    finally:
        sys.argv = argv


# --- Independent QA regressions (track5 F1-F5) ---

def test_qa_f1_blocked_plus_unverified_preserves_status_and_reason(tmp_path):
    # The shape every pre-write refusal produces; kills mutmut_84 (in->not in
    # on the contradictory clause), which flipped this to uncertain.
    root = write_root(tmp_path, result=blocked("ambiguous-lesson"),
                      verification={"status": "unverified",
                                    "reason_code": "writer-did-not-confirm-persistence"},
                      started=True)
    diag = sanitize(root, ENV)
    assert diag["status"] == "blocked"
    assert diag["reason_code"] == "ambiguous-lesson"
    assert diag["writer_status"] == "blocked"
    assert diag["safe_to_retry"] is False


@pytest.mark.parametrize("writer_status,verify_status,expected_status", [
    ("blocked", "unverified", "blocked"),
    ("conflict", "unverified", "conflict"),
    ("uncertain", "unverified", "uncertain"),
    ("persisted", "unverified", "uncertain"),
    ("unchanged", "unverified", "uncertain"),
    ("blocked", "verified-current-state", "uncertain"),
    ("blocked", "no-new-write", "uncertain"),
])
def test_qa_f1_status_matrix(tmp_path, writer_status, verify_status, expected_status):
    root = write_root(tmp_path,
                      result={"status": writer_status, "reason_code": "ambiguous-lesson"},
                      verification={"status": verify_status,
                                    "reason_code": "writer-did-not-confirm-persistence",
                                    "persisted_state_verified": True},
                      started=True)
    assert sanitize(root, ENV)["status"] == expected_status


def test_qa_f3_page_id_shaped_request_id_dropped(tmp_path):
    root = write_root(tmp_path, result=blocked(request_id="123e4567e89b12d3a456426614174000"))
    assert sanitize(root, ENV)["correlation"]["request_id"] is None
    (tmp_path / "b").mkdir(exist_ok=True)
    root2 = write_root(tmp_path / "b", result=blocked())
    assert sanitize(root2, ENV)["correlation"]["request_id"] == "v57-ll-031-20261209"


def test_qa_f4_deeply_nested_and_oversized_receipt_fails_closed(tmp_path):
    deep = "[" * 50000 + "]" * 50000
    root = write_root(tmp_path, raw_result=deep, started=True)
    diag = sanitize(root, ENV)
    assert diag["safe_to_retry"] is False
    assert diag["status"] == "uncertain"
    (tmp_path / "big").mkdir()
    root2 = write_root(tmp_path / "big", raw_result='{"status":"blocked","pad":"' + "x" * 1_100_000 + '"}')
    assert sanitize(root2, ENV)["writer_status"] == "unavailable"


def test_qa_f5_recovered_flag_requires_reconciliation(tmp_path):
    root = write_root(tmp_path, result=blocked(
        create_receipt_recovered=True, recovery_reason="recovery-ambiguous"))
    diag = sanitize(root, ENV)
    assert diag["reconciliation_required"] is True
    assert diag["correlation"]["reconciliation_required"] is True
    assert diag["safe_to_retry"] is False


def test_qa_f2_archived_page_never_present_exact():
    archived = page(); archived["archived"] = True
    outcome = run_reconcile(FakeClient(query([archived])))
    assert outcome["classification"] == "PRESENT_MISMATCH"
    assert outcome["reason_code"] == "archived-page-present"
    trashed = page(); trashed["in_trash"] = True
    assert run_reconcile(FakeClient(query([trashed])))["classification"] == "PRESENT_MISMATCH"


def test_qa_f2_revision_parsed_not_lexicographic():
    # Same instant, different format, same fingerprint -> EXACT not REVISED.
    same = page(revision="2026-12-21T00:00:00Z")
    assert run_reconcile(FakeClient(query([same])))["classification"] == "PRESENT_EXACT"
    # Later fractional revision, different fingerprint -> REVISED not MISMATCH.
    later = page(fingerprint="c" * 64, revision="2026-12-21T00:00:00.500Z")
    expected = {"lesson_id": "LL-31", "content_fingerprint": FP,
                "expected_revision": "2026-12-21T00:00:00Z"}
    assert run_reconcile(FakeClient(query([later])), expected)["classification"] == "PRESENT_REVISED"
    # Impossible date fails closed, never REVISED/EXACT.
    bad = page(revision="2026-99-99T99:99:99Z")
    assert run_reconcile(FakeClient(query([bad])))["classification"] == "UNVERIFIED"


# --- Mutation evidence regressions: independent trust boundaries ---

def test_revision_parser_returns_utc_aware_timestamp():
    from datetime import datetime, timezone
    from scripts.agent_os_notion_lessons_write.reconcile import _revision
    for raw in ("2026-12-21T00:00:00Z", "2026-12-21T00:00:00.500Z"):
        parsed = _revision(raw)
        assert parsed is not None
        assert parsed.tzinfo is timezone.utc
        assert parsed.utcoffset().total_seconds() == 0


@pytest.mark.parametrize("writer_status,verification", [
    ("persisted", {"status": "verified-current-state",
                   "persisted_state_verified": True, "read_performed": True,
                   "request_id": "v57-ll-031-20261209",
                   "reason_code": "independent-exact-canonical-state-confirmed"}),
    ("unchanged", {"status": "no-new-write",
                   "persisted_state_verified": False, "read_performed": True,
                   "request_id": "v57-ll-031-20261209",
                   "reason_code": "independent-reused-state-confirmed"}),
])
def test_matching_success_never_claims_contradiction(tmp_path, writer_status, verification):
    root = write_root(tmp_path, result=blocked(
        status=writer_status,
        reason_code=("exact-canonical-readback-confirmed"
                     if writer_status == "persisted"
                     else "identical-canonical-content"),
        write_attempts=1 if writer_status == "persisted" else 0,
        readback_verified=True), verification=verification, started=True)
    diagnostic = sanitize(root, ENV)
    assert diagnostic["status"] == writer_status
    assert diagnostic["reconciliation_required"] is False


@pytest.mark.parametrize("recovered", [False, True])
def test_create_recovery_signal_controls_reconciliation(tmp_path, recovered):
    root = write_root(tmp_path, result=blocked(
        create_receipt_recovered=recovered, update_receipt_recovered=False,
        recovery_reason=None))
    diag = sanitize(root, ENV)
    assert diag["status"] == "blocked"
    assert diag["create_receipt_recovered"] is recovered
    assert diag["reconciliation_required"] is recovered
    assert diag["correlation"]["reconciliation_required"] is recovered


def test_explicit_uncertain_writer_requires_reconciliation_without_other_signals(tmp_path):
    diag = sanitize(write_root(tmp_path, result=blocked(
        status="uncertain", create_receipt_recovered=False,
        update_receipt_recovered=False)), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reconciliation_required"] is True


# --- B-1: completeness evidence required for every classification ---

@pytest.mark.parametrize("pages,match_count", [
    ([], 0), ([page()], 1), ([page(), page()], 2),
    ([page(identity_valid=False)], 1),
])
@pytest.mark.parametrize("extra", [
    {"complete": False}, {"complete": "yes"}, {"complete": None},
    {"canonical": False}, {"canonical": 1},
    {"authorized": False}, {"authorized": "true"},
    {"evidence": "partial"}, {"evidence": None},
    {"has_more": True}, {"has_more": None}, {"has_more": 0},
    {"next_cursor": "cursor-2"}, {"next_cursor": ""}, {"next_cursor": False},
])
def test_reconcile_incomplete_evidence_never_classifies(pages, match_count, extra):
    # Incomplete/paginated evidence is UNVERIFIED even with an exact page,
    # duplicates, or ambiguous identity -- never PRESENT_*/ABSENT/AMBIGUOUS.
    outcome = run_reconcile(FakeClient(query(pages, **extra)))
    assert outcome == _expected_outcome(
        "UNVERIFIED", "incomplete-query", match_count=match_count,
        read_performed=True)


@pytest.mark.parametrize("missing", [
    "complete", "canonical", "authorized", "evidence", "has_more",
    "next_cursor",
])
def test_reconcile_missing_completeness_field_is_unverified(missing):
    result = query([page()])
    del result[missing]
    outcome = run_reconcile(FakeClient(result))
    assert outcome == _expected_outcome(
        "UNVERIFIED", "incomplete-query", match_count=1, read_performed=True)


# --- B-7: archived/in_trash strict bool; revision format equivalence ---

@pytest.mark.parametrize("flag", ["archived", "in_trash"])
def test_reconcile_archived_or_trashed_exact_outcome(flag):
    # Adopted non-runner proposed test: exact dict for the archived branch.
    archived_page = page()
    archived_page[flag] = True
    outcome = run_reconcile(FakeClient(query([archived_page])))
    assert outcome == _expected_outcome(
        "PRESENT_MISMATCH", "archived-page-present", match_count=1,
        read_performed=True)


@pytest.mark.parametrize("flag", ["archived", "in_trash"])
@pytest.mark.parametrize("value", [1, 0, "true", "false", [], [True]])
def test_reconcile_non_bool_archive_flag_fails_closed(flag, value):
    bad_page = page()
    bad_page[flag] = value
    outcome = run_reconcile(FakeClient(query([bad_page])))
    assert outcome == _expected_outcome(
        "UNVERIFIED", "content-unverified", match_count=1,
        read_performed=True)


@pytest.mark.parametrize("flag", ["archived", "in_trash"])
@pytest.mark.parametrize("value", [False, None])
def test_reconcile_false_archive_flag_still_exact(flag, value):
    ok_page = page()
    ok_page[flag] = value
    outcome = run_reconcile(FakeClient(query([ok_page])))
    assert outcome == _expected_outcome(
        "PRESENT_EXACT", "exact-content-confirmed", match_count=1,
        read_performed=True)


@pytest.mark.parametrize("revision", [
    "2026-12-21T00:00:00Z", "2026-12-21T00:00:00.000Z",
    "2026-12-21T00:00:00+00:00", "2026-12-21T00:00:00.000+00:00",
    "2026-12-21T00:00:00.0Z", "2026-12-21T00:00:00.000000Z",
    "2026-12-21T00:00:00.000000+00:00",
])
def test_reconcile_equivalent_revision_formats_are_exact(revision):
    outcome = run_reconcile(FakeClient(query([page(revision=revision)])))
    assert outcome == _expected_outcome(
        "PRESENT_EXACT", "exact-content-confirmed", match_count=1,
        read_performed=True)


@pytest.mark.parametrize("revision", [
    "2026-12-21T00:00:00",            # naive
    "2026-12-21T01:00:00+01:00",      # same instant, non-UTC offset
    "2026-12-21T00:00:00-00:00",
    "2026-12-21T00:00:00.0000000Z",   # 7 fractional digits
    "2026-12-21t00:00:00z",
    "2026-13-21T00:00:00Z",           # impossible month
    "2026-12-21T25:00:00Z",           # impossible hour
    "2026-02-30T00:00:00Z",           # impossible day
])
def test_reconcile_invalid_revision_formats_fail_closed(revision):
    outcome = run_reconcile(FakeClient(query([page(revision=revision)])))
    assert outcome == _expected_outcome(
        "UNVERIFIED", "content-unverified", match_count=1,
        read_performed=True)


def test_reconcile_fractional_digits_order_by_instant():
    # .5 (one digit) is later than .000; .000001 is later than .000000.
    later = page(fingerprint="c" * 64, revision="2026-12-21T00:00:00.5+00:00")
    assert run_reconcile(FakeClient(query([later]))) == _expected_outcome(
        "PRESENT_REVISED", "later-revision-present", match_count=1,
        read_performed=True)
    expected = {"lesson_id": "LL-31", "content_fingerprint": FP,
                "expected_revision": "2026-12-21T00:00:00.000000Z"}
    micro = page(fingerprint="c" * 64, revision="2026-12-21T00:00:00.000001Z")
    assert run_reconcile(FakeClient(query([micro])), expected) == \
        _expected_outcome("PRESENT_REVISED", "later-revision-present",
                          match_count=1, read_performed=True)


def test_reconcile_future_revision_is_revised_never_exact():
    # Documented semantics: a future-dated revision is a later revision.
    future = page(fingerprint="c" * 64, revision="2999-01-01T00:00:00Z")
    assert run_reconcile(FakeClient(query([future]))) == _expected_outcome(
        "PRESENT_REVISED", "later-revision-present", match_count=1,
        read_performed=True)
    future_same = page(revision="2999-01-01T00:00:00+00:00")
    assert run_reconcile(FakeClient(query([future_same]))) == \
        _expected_outcome("PRESENT_REVISED", "later-revision-present",
                          match_count=1, read_performed=True)


def test_revision_parser_equivalent_instants():
    from datetime import datetime, timezone
    from scripts.agent_os_notion_lessons_write.reconcile import _revision
    instant = datetime(2026, 12, 21, tzinfo=timezone.utc)
    for raw in ("2026-12-21T00:00:00Z", "2026-12-21T00:00:00+00:00",
                "2026-12-21T00:00:00.000Z", "2026-12-21T00:00:00.0+00:00"):
        parsed = _revision(raw)
        assert parsed == instant, raw
        assert parsed.tzinfo is timezone.utc, raw
    assert _revision("2026-12-21T00:00:00.5Z").microsecond == 500000
    assert _revision("2026-12-21T00:00:00.000001Z").microsecond == 1
    for raw in ("2026-12-21T00:00:00", "2026-12-21T01:00:00+01:00",
                "2026-02-30T00:00:00Z", None, 123, ""):
        assert _revision(raw) is None, raw


# --- B-2: success pair binding (started + request + independent read) ---

def _persisted_result(**extra):
    return blocked("exact-canonical-readback-confirmed", status="persisted",
                   write_attempts=1, readback_verified=True, **extra)


def _verified_record(**extra):
    record = {"status": "verified-current-state",
              "reason_code": "independent-exact-canonical-state-confirmed",
              "persisted_state_verified": True, "read_performed": True,
              "request_id": "v57-ll-031-20261209"}
    record.update(extra)
    return record


def _unchanged_result(**extra):
    return blocked("identical-canonical-content", status="unchanged",
                   readback_verified=True, **extra)


def _reused_record(**extra):
    record = {"status": "no-new-write",
              "reason_code": "independent-reused-state-confirmed",
              "persisted_state_verified": False, "read_performed": True,
              "request_id": "v57-ll-031-20261209"}
    record.update(extra)
    return record


@pytest.mark.parametrize("result,record", [
    (_persisted_result(), _verified_record()),
    (_unchanged_result(), _reused_record()),
])
def test_success_pair_requires_execution_started(tmp_path, result, record):
    diag = sanitize(write_root(tmp_path, result, record, started=False), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["readback_verified"] is False
    assert diag["reconciliation_required"] is True
    assert diag["execution_started"] is False


@pytest.mark.parametrize("result,record", [
    (_persisted_result(), _verified_record(request_id="v57-ll-999-20261209")),
    (_persisted_result(), _verified_record(request_id=None)),
    (_persisted_result(), _verified_record(request_id=CANARY)),
    (_unchanged_result(), _reused_record(request_id="other-request-id-1")),
    (_unchanged_result(), _reused_record(request_id=None)),
    (_persisted_result(request_id=None), _verified_record()),
    (_persisted_result(request_id=CANARY), _verified_record()),
])
def test_success_pair_requires_request_binding(tmp_path, result, record):
    diag = sanitize(write_root(tmp_path, result, record, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["readback_verified"] is False
    assert diag["reconciliation_required"] is True
    assert CANARY not in json.dumps(diag)


def test_unchanged_writer_self_attestation_is_not_independent(tmp_path):
    # Producer's no-read writer-confirmed-unchanged must not certify.
    record = _reused_record(reason_code="writer-confirmed-unchanged",
                            read_performed=False)
    diag = sanitize(write_root(tmp_path, _unchanged_result(), record,
                               started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["reason_code"] == "write-or-readback-unconfirmed"
    assert diag["independent_state"] == "no-new-write"
    assert diag["independent_reason_code"] == "writer-confirmed-unchanged"
    assert diag["readback_verified"] is False
    assert diag["persisted_state_verified"] is False
    assert diag["reconciliation_required"] is True


@pytest.mark.parametrize("record", [
    _reused_record(read_performed=False),
    _reused_record(read_performed="yes"),
    _reused_record(reason_code="independent-exact-canonical-state-confirmed"),
    _verified_record(read_performed=False),
    _verified_record(persisted_state_verified=False),
    _verified_record(persisted_state_verified="yes"),
])
def test_success_pair_requires_independent_read_evidence(tmp_path, record):
    result = (_unchanged_result() if record["status"] == "no-new-write"
              else _persisted_result())
    diag = sanitize(write_root(tmp_path, result, record, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["reconciliation_required"] is True


def test_bound_success_pairs_exact_status(tmp_path):
    diag = sanitize(write_root(tmp_path, _persisted_result(),
                               _verified_record(), started=True), ENV)
    assert (diag["status"], diag["persisted_state_verified"],
            diag["readback_verified"], diag["reconciliation_required"]) == \
        ("persisted", True, True, False)
    diag = sanitize(write_root(tmp_path, _unchanged_result(),
                               _reused_record(), started=True), ENV)
    assert (diag["status"], diag["persisted_state_verified"],
            diag["readback_verified"], diag["reconciliation_required"]) == \
        ("unchanged", False, True, False)


@pytest.mark.parametrize("result,record", [
    ({**_persisted_result(), "write_attempts": 0}, _verified_record()),
    ({**_persisted_result(), "write_attempts": 2}, _verified_record()),
    ({**_persisted_result(), "write_attempts": True}, _verified_record()),
    ({**_persisted_result(), "readback_verified": False}, _verified_record()),
    ({**_persisted_result(), "reason_code": "identical-canonical-content"},
     _verified_record()),
    (_persisted_result(),
     _verified_record(reason_code="writer-confirmed-unchanged")),
    ({**_unchanged_result(), "write_attempts": 1}, _reused_record()),
    ({**_unchanged_result(), "readback_verified": False}, _reused_record()),
    ({**_unchanged_result(),
      "reason_code": "exact-canonical-readback-confirmed"}, _reused_record()),
])
def test_inconsistent_success_pair_never_certifies(tmp_path, result, record):
    diag = sanitize(write_root(tmp_path, result, record, started=True), ENV)
    assert diag["status"] == "uncertain"
    assert diag["persisted_state_verified"] is False
    assert diag["readback_verified"] is False
    assert diag["reconciliation_required"] is True


@pytest.mark.parametrize("result,record", [
    (_persisted_result(), _verified_record(
        reason_code="independent-active-readback-and-cases-confirmed")),
    ({**_unchanged_result(), "reason_code": "direct-duplicate-reused"},
     _reused_record()),
])
def test_success_pair_reason_variants_certify(tmp_path, result, record):
    diag = sanitize(write_root(tmp_path, result, record, started=True), ENV)
    assert diag["status"] == result["status"]
    assert diag["reconciliation_required"] is False


# --- B-3: request_id length bounds; C-11 identifier boundaries ---

@pytest.mark.parametrize("request_id,expected", [
    ("a" * 32 + "-" + "b" * 29 + "-c", "a" * 32 + "-" + "b" * 29 + "-c"),  # 64
    ("a" * 32 + "-" + "b" * 30 + "-c", None),                              # 65
    ("a" * 33 + "-b-c", None),                                             # segment 33
    ("a" * 32 + "-b-c", "a" * 32 + "-b-c"),                                # segment 32
    ("-".join(["a"] * 16), "-".join(["a"] * 16)),                          # 16 segments
    ("-".join(["a"] * 17), None),                                          # 17 segments
    ("a-b", None),                                                         # 2 segments
    ("a-b-c", "a-b-c"),                                                    # 3 segments
    ("-a-b-c", None), ("a-b-c-", None), ("a--b-c", None),
    ("A-b-c", None), ("a_b-c-d", None), ("a.b-c-d", None),
    ("ll-new-merge-is-not-acceptance-2026-10-29",
     "ll-new-merge-is-not-acceptance-2026-10-29"),  # longest catalog ID, 41
    ("pr-lesson-4465-" + "a" * 64, "pr-lesson-4465-" + "a" * 64),
    ("pr-lesson-1-" + "0123456789abcdef" * 4,
     "pr-lesson-1-" + "0123456789abcdef" * 4),
    ("pr-lesson-4465-" + "a" * 63, None),
    ("pr-lesson-4465-" + "a" * 65, None),
    ("pr-lesson-0-" + "a" * 64, None),
    ("pr-lesson-123456-" + "a" * 64, None),
    ("pr-lesson-4465-" + "A" * 64, None),
    ("xx-lesson-4465-" + "a" * 64, None),
    # Prefix alone does not exempt the length bound (review M-1).
    ("pr-lesson-" + "-".join(["x" * 32] * 14), None),
])
def test_request_id_length_and_segment_bounds(tmp_path, request_id, expected):
    diag = sanitize(write_root(tmp_path, blocked(request_id=request_id)), ENV)
    assert diag["correlation"]["request_id"] == expected


@pytest.mark.parametrize("lesson_id,expected", [
    ("LL-1", "LL-1"), ("LL-123456789", "LL-123456789"),
    ("LL-1234567890", None), ("LL-01", None),
])
def test_lesson_id_boundaries(tmp_path, lesson_id, expected):
    diag = sanitize(write_root(tmp_path, blocked(lesson_id=lesson_id)), ENV)
    assert diag["correlation"]["lesson_id"] == expected


@pytest.mark.parametrize("comment_id,expected", [
    (1, 1), (10**18, 10**18), (10**18 + 1, None), (0, None),
])
def test_comment_id_boundaries(tmp_path, comment_id, expected):
    diag = sanitize(write_root(tmp_path, blocked(comment_id=comment_id)), ENV)
    assert diag["correlation"]["comment_id"] == expected


def test_uppercase_fingerprint_and_head_sha_dropped(tmp_path):
    outcome = run_reconcile(
        FakeClient(query([page()])),
        {"lesson_id": "LL-31", "content_fingerprint": "B" * 64,
         "expected_revision": REV})
    assert outcome == _expected_outcome(
        "UNVERIFIED", "invalid-expected-identity", lesson_id=None)
    diag = sanitize(write_root(tmp_path, blocked()),
                    {"GITHUB_SHA": "A" * 40, "GITHUB_RUN_ID": "1",
                     "GITHUB_RUN_ATTEMPT": "1"})
    assert diag["correlation"]["head_sha"] is None


# --- B-4: reconciliation_required coverage ---

@pytest.mark.parametrize("result,expected_status", [
    (blocked(status="unverified"), "unverified"),
    (blocked("stale-revision-refused", status="conflict"), "conflict"),
    (blocked(status="bogus"), "unavailable"),
    (blocked(write_attempts=1), "blocked"),
    (blocked(write_attempts=2), "blocked"),
    (blocked(write_attempts=1000), "blocked"),
])
def test_reconciliation_required_for_uncertain_outcomes(
        tmp_path, result, expected_status):
    diag = sanitize(write_root(tmp_path, result), ENV)
    assert diag["status"] == expected_status
    assert diag["reconciliation_required"] is True
    assert diag["correlation"]["reconciliation_required"] is True


def test_attempts_two_preserved_and_reconciliation_required(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(write_attempts=2)), ENV)
    assert diag["write_attempts"] == 2
    assert diag["reconciliation_required"] is True


def test_blocked_zero_attempts_no_reconciliation(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(write_attempts=0)), ENV)
    assert diag["status"] == "blocked"
    assert diag["reconciliation_required"] is False


# --- B-8: bounded read, unknown verifier reason, atomic main output ---

def _sized_json(path, total):
    overhead = len('{"k":""}')
    path.write_text('{"k":"' + "x" * (total - overhead) + '"}',
                    encoding="utf-8")
    assert path.stat().st_size == total
    return path


def test_read_size_boundary_is_exactly_one_million(tmp_path):
    # Adopted non-runner proposed test: exactly 1,000,000 read, +1 refused.
    accepted = _read(_sized_json(tmp_path / "at.json", 1_000_000))
    assert len(accepted["k"]) == 1_000_000 - len('{"k":""}')
    assert _read(_sized_json(tmp_path / "over.json", 1_000_001)) == {}


def test_read_is_bounded_streaming_contract():
    # Resource-bound contract: _read must request at most bound+1 bytes in
    # binary mode. On a regular file an unbounded read is output-identical,
    # so this recording reader is the only way to observe the bound (the
    # FIFO/growing-file hazard it prevents is not reproducible with a
    # regular file); flagged as implementation-shape by design.
    calls = []

    class Reader:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            calls.append(size)
            return b'{"status": "blocked"}'

    import os as _os
    import stat as _stat
    real_open, real_fstat, real_fdopen = _os.open, _os.fstat, _os.fdopen

    def record_open(path, flags):
        calls.append(flags)
        return 4242

    def record_fstat(fd):
        assert fd == 4242
        return SimpleNamespace(st_mode=_stat.S_IFREG | 0o600)

    def record_fdopen(fd, mode):
        calls.append(mode)
        return Reader()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(_os, "open", record_open)
        mp.setattr(_os, "fstat", record_fstat)
        mp.setattr(_os, "fdopen", record_fdopen)
        assert _read(Path("result.json")) == {"status": "blocked"}
    assert calls == [_os.O_RDONLY | _os.O_NONBLOCK, "rb", 1_000_001]


def test_read_fifo_fails_closed_without_hanging(tmp_path):
    fifo = tmp_path / "result.json"
    os.mkfifo(fifo)
    snippet = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('san', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "from pathlib import Path\n"
        "print(mod._read(Path(sys.argv[2])))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", snippet,
         str(Path(sanitize_receipt.__file__).resolve()), str(fifo)],
        capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "{}"
    # In-process too (subprocess trampoline may not observe the mutant):
    # correct code returns {} without hanging; a close(None) mutant raises.
    assert _read(fifo) == {}


def test_read_decodes_utf8_under_ascii_locale(tmp_path):
    # Adopted non-runner proposed test: strict UTF-8 regardless of locale.
    receipt = tmp_path / "result.json"
    receipt.write_bytes('{"status":"blocked","note":"café"}'.encode("utf-8"))
    snippet = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('san', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "from pathlib import Path\n"
        "print(ascii(mod._read(Path(sys.argv[2]))))\n"
    )
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0"}
    proc = subprocess.run(
        [sys.executable, "-c", snippet,
         str(Path(sanitize_receipt.__file__).resolve()), str(receipt)],
        capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "{'status': 'blocked', 'note': 'caf\\xe9'}"


@pytest.mark.parametrize("verification,expected", [
    (None, "not-run"),
    ({"status": "unverified", "reason_code": "brand-new-code"}, "other"),
    ({"status": "unverified"}, "other"),
    ({"reason_code": "brand-new-code"}, "other"),
])
def test_unknown_verifier_reason_other_not_not_run(tmp_path, verification,
                                                   expected):
    diag = sanitize(write_root(tmp_path, blocked(),
                               verification=verification), ENV)
    assert diag["independent_reason_code"] == expected


def _run_sanitize_main(root, output):
    argv = sys.argv
    try:
        sys.argv = ["sanitize_receipt", "--root", str(root),
                    "--output", str(output)]
        sanitize_receipt.main()
    finally:
        sys.argv = argv


def test_sanitize_main_atomic_output_mode_and_no_temp_left(tmp_path):
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "out" / "public-diagnostic.json"
    _run_sanitize_main(root, output)
    assert output.read_text(encoding="utf-8") == (
        json.dumps(sanitize(root), sort_keys=True, indent=2) + "\n")
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert sorted(p.name for p in output.parent.iterdir()) == [
        "public-diagnostic.json"]


def test_sanitize_main_symlink_victim_untouched(tmp_path):
    root = write_root(tmp_path, blocked(), started=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("victim", encoding="utf-8")
    output = tmp_path / "public-diagnostic.json"
    output.symlink_to(victim)
    planted = tmp_path / "public-diagnostic.json.tmp"
    planted.symlink_to(victim)
    _run_sanitize_main(root, output)
    assert victim.read_text(encoding="utf-8") == "victim"
    assert not output.is_symlink()
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "blocked"


def test_sanitize_main_replace_failure_cleans_temp_and_raises(
        tmp_path, monkeypatch):
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "public-diagnostic.json"
    output.write_text("previous", encoding="utf-8")

    def deny_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", deny_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        _run_sanitize_main(root, output)
    assert output.read_text(encoding="utf-8") == "previous"
    assert sorted(p.name for p in tmp_path.iterdir()
                  if p.name.startswith("public-diagnostic")) == [
        "public-diagnostic.json"]


def test_recovery_reason_alone_requires_reconciliation(tmp_path):
    diag = sanitize(write_root(tmp_path, blocked(
        recovery_reason="recovery-ambiguous")), ENV)
    assert diag["status"] == "blocked"
    assert diag["reconciliation_required"] is True


def test_success_pair_with_recovery_signal_no_reconciliation(tmp_path):
    diag = sanitize(write_root(
        tmp_path, _persisted_result(create_receipt_recovered=True,
                                    recovery_reason="recovery-ambiguous"),
        _verified_record(), started=True), ENV)
    assert diag["status"] == "persisted"
    assert diag["reconciliation_required"] is False


@pytest.mark.parametrize("kwargs,reason", [
    ({"authorized": 1}, "reconciliation-not-authorized"),
    ({"authorized": "yes"}, "reconciliation-not-authorized"),
    ({"authorized": None}, "reconciliation-not-authorized"),
    ({"credential_present": 0}, "credential-unavailable"),
    ({"credential_present": None}, "credential-unavailable"),
    ({"credential_present": "yes"}, "credential-unavailable"),
])
def test_reconcile_authorization_flags_strict_bool(kwargs, reason):
    client = FakeClient(query([]))
    outcome = run_reconcile(client, **kwargs)
    assert outcome == _expected_outcome("UNVERIFIED", reason)
    assert client.calls == []


def test_sanitize_main_temp_pattern_fsync_order_and_cleanup_failure(
        tmp_path, monkeypatch):
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "public-diagnostic.json"
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def record_fsync(fd):
        events.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode)))
        return real_fsync(fd)

    def record_replace(source, destination):
        events.append(("replace", Path(source).name, Path(destination).name,
                       stat.S_IMODE(Path(source).stat().st_mode),
                       str(Path(source).parent)))
        return real_replace(source, destination)

    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(os, "replace", record_replace)
    _run_sanitize_main(root, output)
    assert events[0] == ("fsync", False)
    assert events[1][0] == "replace"
    assert events[1][1].startswith("public-diagnostic.json.")
    assert events[1][1].endswith(".tmp")
    assert events[1][1] != "public-diagnostic.json.tmp"
    # Same-directory temp: os.replace is atomic only within one filesystem.
    assert events[1][2:] == ("public-diagnostic.json", 0o600, str(tmp_path))
    assert events[2] == ("fsync", True)
    assert len(events) == 3


def test_sanitize_main_cleanup_failure_still_raises_original(
        tmp_path, monkeypatch):
    root = write_root(tmp_path, blocked(), started=True)
    output = tmp_path / "public-diagnostic.json"

    def deny_replace(source, destination):
        raise OSError("replace denied")

    def deny_unlink(path):
        raise OSError("unlink denied")

    monkeypatch.setattr(os, "replace", deny_replace)
    monkeypatch.setattr(os, "unlink", deny_unlink)
    with pytest.raises(OSError, match="replace denied"):
        _run_sanitize_main(root, output)
