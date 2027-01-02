"""Report-only projection of the signed QA-v2 verdict to a commit status.

F-01 slice 1 (see the merge-gate correction plan): the protected host, which
alone holds the assignment, signed-record store, QA key, and
``AuthenticatedQAOutcomeReader``, projects that reader's verdict onto the
exact PR head as the ``agent-os/independent-qa-v2`` commit status. The
ruleset does not require this context yet, so publishing changes no merge
behavior; it exists so the verdict becomes provider-visible and can be
canary-proven before any enforcement.

Trust properties, by construction:

- The verdict comes only from the injected reader port. No candidate-
  controlled input (PR body, label, path, comment, workflow output) can set
  the verdict or applicability; D3 (QA for all PRs first) means a PR with
  no host assignment gets an explicit ``pending``, never silence.
- ``success`` is posted only for a signed ``pass`` whose assignment, PR,
  and head match, with the live PR head re-read immediately before posting.
  Signed ``fail`` posts ``failure``; absent/refused/stale/mismatched
  evidence posts ``failure``; port errors post ``error`` when a head is
  known. Nothing fail-open exists in the decision table.
- Statuses are per-SHA, so a head move leaves the new head statusless.
- Reposting the identical verdict for the identical head is a no-op. A
  conflicting verdict for the same head/assignment never silently flips the
  status: it posts ``failure`` with a conflict description and reports the
  conflict, so a stale ``success`` cannot survive a contradiction.
- An unknown POST outcome is reconciled by readback, never blind-retried.

Credentials are injected by the host (dedicated GitHub App installation
token per D6; a PAT is acceptable only while report-only). This module
never sees, stores, or logs a credential, and status descriptions carry
only a short binding digest -- no assignment internals.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import re

from .qa_repair_evidence import QA_DESCRIPTION_PREFIX as _DESCRIPTION_PREFIX, signed_failure_description

QA_STATUS_CONTEXT = "agent-os/independent-qa-v2"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:([0-9a-f]{16})\Z")
_STATES = frozenset({"success", "failure", "error", "pending"})


@dataclass(frozen=True)
class PublishResult:
    """Structured, secret-free outcome of one publication attempt."""

    pr_number: int
    head_sha: str | None
    state: str | None  # status state posted/intended; None if nothing posted
    reason: str
    posted: bool
    dry_run: bool


def _binding_digest(*parts: object) -> str:
    joined = "|".join(str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def _description(reason: str, digest: str) -> str:
    text = f"{_DESCRIPTION_PREFIX}{reason} sha256:{digest}"
    return text[:140]


def decide_qa_verdict(
        resolve_assignment: Callable[[int], str | None],
        read_outcome: Callable[[str], object],
        pr_number: int, head: str, *, on_actionable=None) -> tuple[str, str, str]:
    """Shared fail-closed decision: (state, reason, binding digest).

    The status publisher and the approver (slice 2) consume this one
    decision function so the status projection and the approval
    projection can never disagree about the signed verdict.
    """
    try:
        assignment = resolve_assignment(pr_number)
    except Exception:
        return "error", "assignment lookup failed", _binding_digest(pr_number, head)
    if assignment is None:
        return ("pending", "no QA assignment",
                _binding_digest(pr_number, head, "unassigned"))
    if type(assignment) is not str or not assignment:
        return "error", "assignment lookup malformed", _binding_digest(pr_number, head)
    try:
        outcome = read_outcome(assignment)
    except Exception:
        return ("error", "QA evidence read failed",
                _binding_digest(assignment, pr_number, head))
    if outcome is None:
        # Absent, refused, stale, cancelled, revoked: the reader
        # collapses all of these to None, and all are fail-closed.
        return ("failure", "QA verdict absent or refused",
                _binding_digest(assignment, pr_number, head, "absent"))
    verdict = getattr(outcome, "qa_verdict", None)
    bound = (
        getattr(outcome, "assignment_id", None) == assignment
        and getattr(outcome, "pr_number", None) == pr_number
        and getattr(outcome, "head_sha", None) == head
        and verdict in ("pass", "fail")
    )
    if not bound:
        return ("failure", "QA verdict binding mismatch",
                _binding_digest(assignment, pr_number, head, "mismatch"))
    digest = _binding_digest(
        assignment, pr_number, head, verdict,
        getattr(outcome, "qa_evidence_id", ""))
    if verdict == "pass":
        return "success", "signed QA pass", digest
    if on_actionable is not None:
        on_actionable(outcome)
    return "failure", "signed QA fail", digest


class IndependentQAStatusPublisher:
    """Project one PR's signed QA verdict to ``QA_STATUS_CONTEXT``.

    All ports are host-installed callables:

    - ``resolve_assignment(pr)`` -> host assignment id, or ``None`` when the
      host has no assignment for the PR (never candidate-derived).
    - ``read_outcome(assignment_id)`` -> the reader's verified outcome
      (``qa_verdict``/``pr_number``/``head_sha``/``assignment_id``/
      ``qa_evidence_id``) or ``None`` for absent/refused evidence.
    - ``read_live_head(pr)`` -> current PR head SHA from GitHub.
    - ``post_status(head, state, context, description)`` -> one status POST
      with the publisher credential; raises on failure/unknown outcome.
    - ``list_statuses(head)`` -> existing commit statuses for the SHA.
    """

    def __init__(
        self, *,
        resolve_assignment: Callable[[int], str | None],
        read_outcome: Callable[[str], object],
        read_live_head: Callable[[int], str],
        post_status: Callable[[str, str, str, str], None],
        list_statuses: Callable[[str], object],
    ) -> None:
        if not all(callable(port) for port in (
                resolve_assignment, read_outcome, read_live_head,
                post_status, list_statuses)):
            raise ValueError("qa-status-publisher-unconfigured")
        self._resolve_assignment = resolve_assignment
        self._read_outcome = read_outcome
        self._read_live_head = read_live_head
        self._post_status = post_status
        self._list_statuses = list_statuses

    # -- decision ---------------------------------------------------------

    def _decide(self, pr_number: int, head: str, *, on_actionable=None) -> tuple[str, str, str]:
        return decide_qa_verdict(
            self._resolve_assignment, self._read_outcome, pr_number, head,
            on_actionable=on_actionable)

    # -- existing-status inspection ---------------------------------------

    def _newest_own_status(self, head: str) -> Mapping[str, object] | None:
        """Newest status this publisher previously posted for ``head``.

        Only statuses carrying our description prefix count as ours for
        idempotency/conflict purposes; a foreign status with the same
        context (candidate forgery shape) is ignored here and, once the
        ruleset binds the context to the App integration, cannot satisfy
        the required check either.
        """
        try:
            rows = self._list_statuses(head)
        except Exception:
            return None
        if type(rows) not in (list, tuple):
            return None
        own = [
            row for row in rows
            if isinstance(row, Mapping)
            and row.get("context") == QA_STATUS_CONTEXT
            and isinstance(row.get("description"), str)
            and row["description"].startswith(_DESCRIPTION_PREFIX)
            and row.get("state") in _STATES
            and type(row.get("id")) is int and row["id"] > 0
        ]
        return max(own, key=lambda row: row["id"]) if own else None

    @staticmethod
    def _status_digest(status: Mapping[str, object]) -> str | None:
        match = _DIGEST.search(str(status.get("description", "")))
        return match.group(1) if match else None

    # -- publication ------------------------------------------------------

    def publish(self, pr_number: int, *, dry_run: bool = False) -> PublishResult:
        """Publish (or, with ``dry_run``, only decide) the QA status."""
        if type(pr_number) is not int or pr_number <= 0:
            return PublishResult(pr_number, None, None, "pr-invalid", False, dry_run)
        try:
            head = self._read_live_head(pr_number)
        except Exception:
            return PublishResult(pr_number, None, None, "live-head-unavailable",
                                 False, dry_run)
        if type(head) is not str or _SHA.fullmatch(head) is None:
            return PublishResult(pr_number, None, None, "live-head-malformed",
                                 False, dry_run)
        actionable = []
        state, reason, digest = self._decide(
            pr_number, head, on_actionable=lambda outcome: actionable.append(signed_failure_description(outcome)))
        repair_description = actionable[0] if actionable else None
        existing = self._newest_own_status(head)
        if existing is not None:
            same = (existing.get("state") == state
                    and (existing.get("description") == repair_description if repair_description
                         else self._status_digest(existing) == digest))
            if same:
                return PublishResult(pr_number, head, state, "already-published",
                                     False, dry_run)
            if existing.get("state") == "success" and state != "success":
                # A contradiction must not leave a stale success standing,
                # and must not flip it silently either: post an explicit
                # conflict failure and report the conflict.
                state, reason = "failure", "conflicting QA verdicts"
                repair_description = None
                digest = _binding_digest(pr_number, head, "conflict", digest)
        if dry_run:
            return PublishResult(pr_number, head, state, reason, False, True)
        # Final live-head recheck: refuse to certify a head that stopped
        # being the PR head between decision and post. A move inside the
        # remaining POST window is bounded by per-SHA statuses -- the new
        # head stays statusless -- and is documented in the runbook.
        try:
            if self._read_live_head(pr_number) != head:
                return PublishResult(pr_number, head, None, "head-moved",
                                     False, dry_run)
        except Exception:
            return PublishResult(pr_number, head, None, "live-head-unavailable",
                                 False, dry_run)
        description = repair_description or _description(reason, digest)
        try:
            self._post_status(head, state, QA_STATUS_CONTEXT, description)
        except Exception:
            # Unknown outcome: reconcile by readback, never blind-retry.
            landed = self._newest_own_status(head)
            if (landed is not None and landed.get("state") == state
                    and (landed.get("description") == description if repair_description
                         else self._status_digest(landed) == digest)):
                return PublishResult(pr_number, head, state,
                                     "post-reconciled-by-readback", True, dry_run)
            return PublishResult(pr_number, head, state, "post-outcome-unknown",
                                 False, dry_run)
        return PublishResult(pr_number, head, state, reason, True, dry_run)


__all__ = ["QA_STATUS_CONTEXT", "IndependentQAStatusPublisher",
           "PublishResult", "decide_qa_verdict"]
