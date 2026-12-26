"""Finite GitHub Actions consumer for the fixed Ready-for-Review admission operation (#3446).

Consumes one accepted ``accepted-ready-admission-envelope`` transport record from
the existing governed issue-comment ingress, independently reacquires the PR
from GitHub, calls the single canonical evaluator
(``ready_for_review_admission.evaluate_ready_for_review_admission``), and writes
one bounded, reason-coded, non-authorizing receipt.

This module performs no GitHub write. It never marks a PR Ready; the host
consumer does that with native GitHub Mark Ready only after
``verify_ready_admission_receipt`` accepts the receipt against a fresh PR
readback. It accepts no shell, argv, module, URL, or caller-supplied evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..agent_os_required_check import latest_authoritative_state
from .ready_for_review_admission import (
    DRAFT_FOCUSED_MODE,
    FINAL_CANDIDATE_MODE,
    evaluate_ready_for_review_admission,
)

RECEIPT_SCHEMA_VERSION = "1.0"
READY_ADMISSION_REASON = "accepted-ready-admission-envelope"
FOCUSED_CHECK_NAME = "Run validation plan"
AGGREGATE_CONTEXT = "agent-os/authoritative-aggregate"
AGGREGATE_JOB_NAME = "Run aggregate validation"
_MAX_ITEMS = 200
_SHA40 = re.compile(r"^[0-9a-f]{40}$", re.ASCII)
_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", re.ASCII)
_STATUSES = frozenset({"success", "failure", "pending", "skipped", "missing"})
_NON_AUTHORIZING_FLAGS = (
    "ready_for_review_authorized", "merge_authorized", "issue_closure_authorized",
    "workflow_authorized", "protected_setting_authorized",
    "production_authorized", "external_system_write_authorized",
    "side_effects_performed",
)

__all__ = (
    "RECEIPT_SCHEMA_VERSION", "READY_ADMISSION_REASON", "FOCUSED_CHECK_NAME",
    "AGGREGATE_CONTEXT", "AGGREGATE_JOB_NAME", "ReadyAdmissionTrigger",
    "PullRequestReadySnapshot", "ReadyAdmissionEvidenceProvider",
    "PyGithubReadyAdmissionProvider", "body_revision", "parse_trigger",
    "consume_ready_admission_envelope", "evaluate_ready_admission",
    "verify_ready_admission_receipt", "resolve_validation_evidence", "main",
)


def body_revision(body: str | None) -> str:
    """Canonical PR body revision: sha256 of the UTF-8 body ("" when absent)."""
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ReadyAdmissionTrigger:
    repository: str
    issue_number: int
    comment_id: int
    logical_trigger_id: str
    pr_number: int
    head_sha: str
    body_sha256: str


@dataclass(frozen=True, slots=True)
class PullRequestReadySnapshot:
    """Independently reacquired GitHub evidence for one PR head."""

    repository: str
    pr_number: int
    state: str
    draft: bool
    merged: bool
    head_sha: str
    title: str
    body: str
    requested_changes: bool
    blocking_unresolved: int
    focused_status: str
    aggregate_status: str
    validation_head_sha: str


class ReadyAdmissionEvidenceProvider(Protocol):
    def read_pull_request(self, repository: str, pr_number: int) -> PullRequestReadySnapshot: ...


def parse_trigger(transport: object, *, repository: str) -> tuple[ReadyAdmissionTrigger, None] | tuple[None, str]:
    """Re-validate the ingress record; return (trigger, refusal_reason)."""
    if type(transport) is not dict:
        return None, "transport-malformed"
    if transport.get("status") != "accepted" or transport.get("reason") != READY_ADMISSION_REASON:
        return None, "transport-not-ready-admission"
    if transport.get("repository") != repository or not _REPOSITORY.fullmatch(repository):
        return None, "repository-mismatch"
    pr_number = transport.get("ready_admission_pr_number_or_none")
    head = transport.get("ready_admission_head_sha_or_none")
    body = transport.get("ready_admission_body_sha256_or_none")
    issue = transport.get("issue_number")
    comment = transport.get("comment_id")
    trigger_id = transport.get("logical_trigger_id_or_none")
    if type(pr_number) is not int or pr_number < 1 or type(issue) is not int or type(comment) is not int:
        return None, "transport-malformed"
    if type(head) is not str or not _SHA40.fullmatch(head):
        return None, "transport-malformed"
    if type(body) is not str or not _SHA256.fullmatch(body):
        return None, "transport-malformed"
    if type(trigger_id) is not str or not trigger_id:
        return None, "transport-malformed"
    return ReadyAdmissionTrigger(repository, issue, comment, trigger_id, pr_number, head, body), None


def _receipt(trigger: ReadyAdmissionTrigger | None, *, repository: str, admitted: bool, reasons: Iterable[str],
             next_action: str, provisional: bool = False, rollback: bool = False,
             observed_head: str | None = None, observed_body: str | None = None,
             aggregate: str | None = None, focused: str | None = None) -> dict[str, object]:
    core: dict[str, object] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "operation": "ready-admit",
        "repository": repository,
        "pr_number": trigger.pr_number if trigger else None,
        "logical_trigger_id": trigger.logical_trigger_id if trigger else None,
        "expected_head_sha": trigger.head_sha if trigger else None,
        "expected_body_sha256": trigger.body_sha256 if trigger else None,
        "observed_head_sha": observed_head,
        "observed_body_sha256": observed_body,
        "focused_status": focused,
        "aggregate_status": aggregate,
        "transition_admissible": admitted,
        "provisional_ready": provisional,
        "rollback_to_draft_required": rollback,
        "reason_codes": sorted(set(reasons)),
        "next_action": next_action,
    }
    receipt_id = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        **core,
        "receipt_id": f"ready-admission-receipt:{receipt_id}",
        **dict.fromkeys(_NON_AUTHORIZING_FLAGS, False),
    }


def consume_ready_admission_envelope(transport: object, *, repository: str,
                             provider: ReadyAdmissionEvidenceProvider) -> dict[str, object]:
    """Consume one admitted transport envelope into a non-authorizing receipt.

    Only the canonical ``evaluate_ready_for_review_admission`` evaluates
    Ready admissibility; this function reacquires evidence and emits a receipt.
    """
    parsed = parse_trigger(transport, repository=repository)
    if parsed[0] is None:
        return _receipt(None, repository=repository, admitted=False, reasons=(parsed[1],),
                        next_action="resubmit-fixed-ready-admission-request")
    trigger = parsed[0]
    try:
        snap = provider.read_pull_request(repository, trigger.pr_number)
    except Exception:
        return _receipt(trigger, repository=repository, admitted=False, reasons=("pr-evidence-unavailable",),
                        next_action="retry-with-fresh-ready-admission-request")
    return _produce_receipt(trigger, repository=repository, snap=snap)


def _produce_receipt(trigger: ReadyAdmissionTrigger, *, repository: str,
                     snap: PullRequestReadySnapshot) -> dict[str, object]:
    """Single receipt producer shared by Actions evaluation and host recompute.

    Binding refusals, mode derivation, canonical evaluation, and receipt
    construction live here exactly once, so the receipt the host gate
    recomputes from fresh evidence cannot drift from the receipt the
    Actions consumer would have produced from the same evidence.
    """
    observed_body = body_revision(snap.body)
    refused = _binding_refusals(trigger, snap, observed_body)
    if refused:
        return _receipt(trigger, repository=repository, admitted=False, reasons=refused,
                        next_action="reacquire-pr-and-resubmit-ready-admission",
                        observed_head=snap.head_sha, observed_body=observed_body,
                        aggregate=snap.aggregate_status, focused=snap.focused_status)
    mode = FINAL_CANDIDATE_MODE if snap.aggregate_status == "success" else DRAFT_FOCUSED_MODE
    try:
        result = evaluate_ready_for_review_admission(
            repository=repository,
            pr_number=trigger.pr_number,
            pr_lifecycle_state="draft" if snap.draft and snap.state == "open" and not snap.merged else "not-draft",
            expected_head_sha=trigger.head_sha,
            observed_head_sha=snap.head_sha,
            validation_head_sha=snap.validation_head_sha,
            validation_admission_mode=mode,
            aggregate_status=snap.aggregate_status,
            focused_status=snap.focused_status,
            requested_changes=snap.requested_changes,
            blocking_unresolved=snap.blocking_unresolved,
            # The ingress already admitted only the allowed owner actor's exact fixed
            # comment (at most one known agent attribution footer stripped, #3690);
            # that comment is the explicit Ready request bound to this PR/head/body.
            # The footer is attribution only and adds no authority.
            ready_for_review_authority_supplied=True,
            pr_title=snap.title,
            pr_body=snap.body,
            # No canonical close-issue authorization is reacquirable here, so any
            # GitHub-effective closing reference fails closed.
            closure_admissions=(),
        )
    except (TypeError, ValueError):
        return _receipt(trigger, repository=repository, admitted=False, reasons=("pr-evidence-invalid",),
                        next_action="reacquire-pr-and-resubmit-ready-admission",
                        observed_head=snap.head_sha, observed_body=observed_body)
    return _receipt(trigger, repository=repository, admitted=result.transition_admissible,
                    reasons=result.reason_codes, next_action=result.next_action,
                    provisional=result.provisional_ready, rollback=result.rollback_to_draft_required,
                    observed_head=snap.head_sha, observed_body=observed_body,
                    aggregate=snap.aggregate_status, focused=snap.focused_status)


# Backward-compatible transport name; retained for existing importers.
# Deprecated: new callers should use consume_ready_admission_envelope.
evaluate_ready_admission = consume_ready_admission_envelope


def _binding_refusals(trigger: ReadyAdmissionTrigger, snap: PullRequestReadySnapshot, observed_body: str) -> list[str]:
    reasons: list[str] = []
    if snap.repository.lower() != trigger.repository.lower():
        reasons.append("repository-mismatch")
    if snap.pr_number != trigger.pr_number:
        reasons.append("pr-identity-mismatch")
    if snap.head_sha != trigger.head_sha:
        reasons.append("stale-head")
    if observed_body != trigger.body_sha256:
        reasons.append("stale-body-revision")
    if snap.focused_status not in _STATUSES or snap.aggregate_status not in _STATUSES:
        reasons.append("validation-status-uninterpretable")
    return reasons


# --------------------------------------------------------------------- host side

_RECEIPT_FLAGS = ("ready_for_review_authorized", "merge_authorized", "issue_closure_authorized",
                  "workflow_authorized", "protected_setting_authorized", "production_authorized",
                  "external_system_write_authorized", "side_effects_performed")
_RECEIPT_CORE_KEYS = frozenset({
    "schema_version", "operation", "repository", "pr_number", "logical_trigger_id",
    "expected_head_sha", "expected_body_sha256", "observed_head_sha",
    "observed_body_sha256", "focused_status", "aggregate_status",
    "transition_admissible", "provisional_ready", "rollback_to_draft_required",
    "reason_codes", "next_action",
})


def _canonical_receipt_bytes(value: object) -> bytes | None:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError):
        return None


def _fresh_snapshot_valid(snap: object, *, repository: str, pr_number: int,
                          current_head_sha: str, current_body: str | None) -> bool:
    """Strict shape + binding check for host-reacquired recompute evidence."""
    if type(snap) is not PullRequestReadySnapshot:
        return False
    if snap.repository != repository or snap.pr_number != pr_number:
        return False
    if snap.head_sha != current_head_sha or snap.body != (current_body or ""):
        return False
    if type(snap.repository) is not str or type(snap.pr_number) is not int \
            or type(snap.head_sha) is not str or type(snap.body) is not str:
        return False
    if type(snap.state) is not str or type(snap.title) is not str:
        return False
    if type(snap.draft) is not bool or type(snap.merged) is not bool:
        return False
    if type(snap.requested_changes) is not bool:
        return False
    if type(snap.blocking_unresolved) is not int or snap.blocking_unresolved < 0:
        return False
    if type(snap.focused_status) is not str or type(snap.aggregate_status) is not str:
        return False
    return type(snap.validation_head_sha) is str


def verify_ready_admission_receipt(
    receipt: object,
    *,
    repository: str,
    pr_number: int,
    expected_trigger_id: str,
    current_head_sha: str,
    current_body: str | None,
    fresh_snapshot: PullRequestReadySnapshot | None = None,
    consumed_receipt_ids: frozenset[str] = frozenset(),
) -> tuple[bool, tuple[str, ...]]:
    """Host-side gate run against a fresh PR readback immediately before native Mark Ready.

    Closure-style recompute (SC-11 H-1): the receipt id is an unkeyed hash a
    caller can recompute, so self-consistency authenticates nothing. The
    host supplies ``fresh_snapshot`` — the PR evidence it reacquired
    independently of the receipt (state/draft/merged, title, requested
    changes, blocking threads, focused/aggregate statuses, validation
    head) — and this gate recomputes the expected receipt through the same
    single producer the Actions consumer uses, bound to
    ``expected_trigger_id``/``current_head_sha``/``current_body``. Only an
    exact canonical match verifies: a self-minted receipt whose statuses,
    reason codes, next action, or provisional/rollback flags the canonical
    evaluator would not emit from the fresh evidence fails closed
    (``receipt-recompute-mismatch``), as does fresh evidence that no longer
    admits (``receipt-evidence-not-admitting``: requested changes, blocking
    threads, non-Draft, unauthorized closing reference, or validation
    regression since the receipt was produced). Evidence drift since
    production therefore requires a fresh admission request, exactly like
    closure snapshot drift.

    Residual, stated precisely: this binds the receipt to the evidence; it
    cannot authenticate the evidence or the trigger id themselves. The host
    must reacquire both independently (fresh GitHub readback; the owner
    trigger it observed), never copy them from the receipt. That is the
    same caller-bound contract as ``verify_closure_admission_receipt``.

    Returns ``(may_mark_ready, reason_codes)``. Fails closed on a missing,
    forged, malformed, duplicate, stale, non-admitting, or
    recompute-mismatched receipt, and on missing/invalid fresh evidence
    (``receipt-evidence-invalid``; omitting ``fresh_snapshot`` never
    verifies).
    """
    if type(receipt) is not dict:
        return False, ("receipt-missing",)
    if current_body is not None and type(current_body) is not str:
        return False, ("receipt-malformed",)
    # Binding inputs must be forms the producer's parse_trigger would accept;
    # otherwise a minted receipt could verify against a binding (empty
    # trigger id, malformed repository/head) the producer never emits.
    if type(repository) is not str or not _REPOSITORY.fullmatch(repository) \
            or type(pr_number) is not int or pr_number < 1 \
            or type(expected_trigger_id) is not str or not expected_trigger_id \
            or type(current_head_sha) is not str or not _SHA40.fullmatch(current_head_sha):
        return False, ("receipt-evidence-invalid",)
    reasons: list[str] = []
    if set(receipt) != _RECEIPT_CORE_KEYS | {"receipt_id"} | set(_RECEIPT_FLAGS):
        reasons.append("receipt-malformed")
    if receipt.get("schema_version") != RECEIPT_SCHEMA_VERSION or receipt.get("operation") != "ready-admit":
        reasons.append("receipt-malformed")
    for flag in _RECEIPT_FLAGS:
        if receipt.get(flag) is not False:
            reasons.append("receipt-malformed")
            break
    core = {k: receipt.get(k) for k in _RECEIPT_CORE_KEYS}
    core_bytes = _canonical_receipt_bytes(core)
    receipt_id = receipt.get("receipt_id")
    if core_bytes is None:
        reasons.append("receipt-malformed")
    elif receipt_id != "ready-admission-receipt:" + hashlib.sha256(core_bytes).hexdigest():
        reasons.append("receipt-forged")
    elif receipt_id in consumed_receipt_ids:
        reasons.append("receipt-duplicate")
    if receipt.get("repository") != repository or receipt.get("pr_number") != pr_number:
        reasons.append("receipt-identity-mismatch")
    if receipt.get("logical_trigger_id") != expected_trigger_id:
        reasons.append("receipt-trigger-mismatch")
    if receipt.get("expected_head_sha") != current_head_sha or receipt.get("observed_head_sha") != current_head_sha:
        reasons.append("receipt-stale-head")
    if receipt.get("expected_body_sha256") != body_revision(current_body) or \
            receipt.get("observed_body_sha256") != body_revision(current_body):
        reasons.append("receipt-stale-body")
    if receipt.get("transition_admissible") is not True:
        reasons.append("receipt-not-admitting")
    elif not _fresh_snapshot_valid(fresh_snapshot, repository=repository, pr_number=pr_number,
                                   current_head_sha=current_head_sha, current_body=current_body):
        reasons.append("receipt-evidence-invalid")
    else:
        # issue/comment ids are ingress bookkeeping, not receipt fields; the
        # recompute binds only what the receipt carries: trigger id, PR,
        # head, and body revision.
        trigger = ReadyAdmissionTrigger(
            repository=repository, issue_number=0, comment_id=0,
            logical_trigger_id=expected_trigger_id, pr_number=pr_number,
            head_sha=current_head_sha, body_sha256=body_revision(current_body))
        try:
            expected = _produce_receipt(trigger, repository=repository, snap=fresh_snapshot)
        except (TypeError, ValueError):
            reasons.append("receipt-evidence-invalid")
        else:
            if expected["transition_admissible"] is not True:
                reasons.append("receipt-evidence-not-admitting")
            if _canonical_receipt_bytes(receipt) != _canonical_receipt_bytes(expected):
                reasons.append("receipt-recompute-mismatch")
    return (not reasons), tuple(dict.fromkeys(reasons))


# ------------------------------------------------------------------- PyGithub provider

class PyGithubReadyAdmissionProvider:
    """Read-only GitHub evidence provider (PR, reviews, review threads, checks, statuses)."""

    _THREADS = ("query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name)"
                "{pullRequest(number:$number){reviewThreads(first:100){pageInfo{hasNextPage}"
                "nodes{isResolved isOutdated}}}}}")

    def __init__(self, github_client: object) -> None:
        if not hasattr(github_client, "get_repo"):
            raise TypeError("github_client must provide get_repo")
        self._client = github_client

    def read_pull_request(self, repository: str, pr_number: int) -> PullRequestReadySnapshot:
        repo = self._client.get_repo(repository)
        pr = repo.get_pull(pr_number)
        head = pr.head.sha
        latest: dict[str, str] = {}
        for index, review in enumerate(pr.get_reviews()):
            if index >= _MAX_ITEMS * 5:
                raise RuntimeError("review evidence incomplete")
            if review.state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"} and review.user is not None:
                latest[review.user.login] = review.state
        owner, name = repository.split("/", 1)
        _, data = self._client.requester.graphql_query(
            self._THREADS, {"owner": owner, "name": name, "number": pr_number})
        threads = data["data"]["repository"]["pullRequest"]["reviewThreads"]
        if threads["pageInfo"]["hasNextPage"]:
            raise RuntimeError("review thread evidence incomplete")
        unresolved = sum(1 for node in threads["nodes"] if not node["isResolved"] and not node["isOutdated"])
        commit = repo.get_commit(head)
        check_runs = []
        for index, run in enumerate(commit.get_check_runs()):
            if index >= _MAX_ITEMS:
                raise RuntimeError("check evidence incomplete")
            check_runs.append(run)
        statuses = []
        for index, status in enumerate(commit.get_statuses()):
            if index >= _MAX_ITEMS:
                raise RuntimeError("status evidence incomplete")
            creator = getattr(status, "creator", None)
            # The creator is the source the identity contract filters on;
            # dropping it would make every trusted status invisible.
            statuses.append({
                "id": status.id, "context": status.context, "state": status.state,
                "creator": None if creator is None else {
                    "login": getattr(creator, "login", None), "id": getattr(creator, "id", None),
                },
            })
        focused, aggregate = resolve_validation_evidence(check_runs, statuses)
        return PullRequestReadySnapshot(
            repository=repository, pr_number=pr_number, state=pr.state, draft=bool(pr.draft),
            merged=bool(pr.merged), head_sha=head, title=pr.title or "", body=pr.body or "",
            requested_changes="CHANGES_REQUESTED" in latest.values(), blocking_unresolved=unresolved,
            focused_status=focused, aggregate_status=aggregate, validation_head_sha=head)


def resolve_validation_evidence(
    check_runs: Iterable[object], statuses: Iterable[Mapping[str, object]]
) -> tuple[str, str]:
    """Map exact-head check runs and commit statuses to ``(focused, aggregate)``.

    Aggregate success comes only from the newest
    ``agent-os/authoritative-aggregate`` commit status created by the
    contract's trusted source, read through the aggregate gate's own
    ``latest_authoritative_state`` (#2761): other sources are filtered out
    before the newest status is chosen. A
    ``Run aggregate validation`` check run is never success evidence: a
    diagnostic dispatch runs that job without publishing the authoritative
    status (#3587). With no status, a non-success job state (pending, failure,
    skipped) is still reported so the evaluator fails closed or stays
    provisional, and a job success is reported as ``missing``.

    Duplicate same-name check runs on one head resolve by newest check-run id,
    so the result does not depend on API listing order. A skipped
    ``Run validation plan`` is never evidence: the plan job only runs on
    ``pull_request`` events, so a skipped copy comes from a dispatch run.
    """
    focused = _newest_check_state(check_runs, FOCUSED_CHECK_NAME, ignore_skipped=True)
    authoritative_entries = [
        entry for entry in statuses if entry.get("context") == AGGREGATE_CONTEXT
    ]
    ids = [entry.get("id") for entry in authoritative_entries]
    if any(type(value) is not int or value < 0 for value in ids) or len(set(ids)) != len(ids):
        # Unorderable authoritative evidence (missing, non-integer or repeated
        # ids) cannot name the newest status: fail closed.
        return focused, "failure"
    authoritative = latest_authoritative_state(authoritative_entries)
    if authoritative == "missing" and authoritative_entries:
        # A status exists but its newest state is not one GitHub emits.
        authoritative = "failure"
    if authoritative == "missing":
        job = _newest_check_state(check_runs, AGGREGATE_JOB_NAME, ignore_skipped=False)
        aggregate = "missing" if job == "success" else job
    else:
        aggregate = {"success": "success", "pending": "pending"}.get(authoritative, "failure")
    return focused, aggregate


def _newest_check_state(check_runs: Iterable[object], name: str, *, ignore_skipped: bool) -> str:
    newest_id = -1
    state = "missing"
    for run in check_runs:
        if getattr(run, "name", None) != name:
            continue
        run_id = getattr(run, "id", None)
        if type(run_id) is not int or run_id < 0:
            return "failure"  # unidentifiable evidence cannot be ordered: fail closed
        run_state = _check_status(getattr(run, "status", None), getattr(run, "conclusion", None))
        if ignore_skipped and run_state == "skipped":
            continue
        if run_id > newest_id:
            newest_id, state = run_id, run_state
    return state


def _check_status(status: str | None, conclusion: str | None) -> str:
    if status != "completed":
        return "pending"
    if conclusion == "success":
        return "success"
    if conclusion == "skipped":
        return "skipped"
    return "failure"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate one fixed Ready-for-Review admission request")
    parser.add_argument("--transport", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        transport = json.loads(args.transport.read_bytes().decode())
    except (OSError, UnicodeError, ValueError):
        # A transport that cannot be decoded is never an authorized request.
        # Do not initialize a GitHub client or normalize it into a valid shape.
        receipt = _receipt(
            None, repository=args.repository, admitted=False,
            reasons=("transport-malformed",),
            next_action="resubmit-fixed-ready-admission-request",
        )
    else:
        receipt = consume_ready_admission_envelope(
            transport, repository=args.repository, provider=_EnvironmentReadyAdmissionProvider(),
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes((json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n").encode())
    print(json.dumps(receipt, sort_keys=True))
    return 0


class _EnvironmentReadyAdmissionProvider:
    """Lazily initialize only a read-only GitHub provider for a valid ingress."""

    def read_pull_request(self, repository: str, pr_number: int) -> PullRequestReadySnapshot:
        from scripts.agent_os_github_issue_provider.auth import build_token_client

        client = build_token_client(dict(os.environ), user_agent="agent-os-ready-admission/1")
        return PyGithubReadyAdmissionProvider(client).read_pull_request(repository, pr_number)


if __name__ == "__main__":
    raise SystemExit(main())
