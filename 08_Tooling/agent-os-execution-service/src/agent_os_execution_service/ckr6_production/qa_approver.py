"""QA-verdict approval projection (F-01 slice 2, D2/E1).

A separate approver App (``agent-os-qa-approver``, Pull requests only)
approves a PR only on a verified signed QA ``pass`` at the exact current
head, consuming the same ``decide_qa_verdict`` decision as the status
publisher so the two projections can never disagree. This approval is a
machine projection of the signed QA verdict -- it is named as such in
every review body and must never be described as independent human
review.

Report-only: the ruleset does not require approvals yet (E5 soak first),
so approving changes no merge behavior. Fail-closed throughout:

- fail/absent/refused/stale/wrong-head/wrong-assignment/cancelled/
  revoked/no-assignment: no approval is posted, and any prior own
  approval that no longer matches a verified pass at the live head is
  dismissed, so a stale approval never survives a contradictory verdict
  or a head move (report-only mirror of dismiss-stale-on-push).
- Approval is bound to the exact head SHA (review ``commit_id``) and to
  the verdict binding digest carried in the review body; re-approving
  the identical verdict at the identical head is a no-op, and an own
  approval at the head with a different digest is a conflict refusal.
- The live head and verdict are re-read immediately before the review
  POST, and again after it: if either moved during the POST, the
  just-posted approval is dismissed by its own review id and the
  result is a refusal, never ``approved`` (QA P2-3). Residual bound,
  stated honestly: between the POST landing and the dismissal the
  approval briefly stands; with E4 (require_last_push_approval=false)
  dismiss-stale-on-push plus this self-dismissal are the guards, and
  the next invocation dismisses anything that survived.
- An unknown POST/dismiss outcome is reconciled by readback, never
  blind-retried.

Credentials are injected by the host (approver App installation token
via the token minter). This module never sees or logs a credential.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import re

from .qa_status_publisher import decide_qa_verdict

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MARKER = re.compile(r"qa-verdict-projection sha256:([0-9a-f]{16})\b")
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}\[bot\]\Z")

APPROVAL_BODY_TEMPLATE = (
    "Independent QA verdict projection (report-only): signed QA pass at "
    "exact head {head}. qa-verdict-projection sha256:{digest}\n\n"
    "This approval is a machine projection of the signed QA verdict by "
    "the agent-os-qa-approver App. It is not independent human review."
)
DISMISS_MESSAGE = (
    "Dismissed by agent-os-qa-approver: the signed QA verdict no longer "
    "supports an approval at the live head (QA-verdict projection, "
    "report-only).")


@dataclass(frozen=True)
class ApproveResult:
    """Structured, secret-free outcome of one approval attempt."""

    pr_number: int
    head_sha: str | None
    action: str  # approved|already-approved|withheld|dismissed|...
    reason: str
    posted: bool
    dry_run: bool


class IndependentQAApprover:
    """Project one PR's signed QA verdict to an approving review.

    All ports are host-installed callables:

    - ``resolve_assignment`` / ``read_outcome`` / ``read_live_head``:
      as in the status publisher.
    - ``list_reviews(pr)`` -> existing PR reviews (provider payloads).
    - ``post_review(pr, commit_id, event, body)`` -> one review POST
      with the approver credential; raises on failure/unknown outcome.
    - ``dismiss_review(pr, review_id, message)`` -> dismiss one review.
    - ``approver_login``: the approver App's bot login, used to identify
      own reviews; blank/unconfigured refuses (own state unknowable).
    """

    def __init__(
        self, *,
        resolve_assignment: Callable[[int], str | None],
        read_outcome: Callable[[str], object],
        read_live_head: Callable[[int], str],
        list_reviews: Callable[[int], object],
        post_review: Callable[[int, str, str, str], object],
        dismiss_review: Callable[[int, int, str], None],
        approver_login: str,
    ) -> None:
        if not all(callable(port) for port in (
                resolve_assignment, read_outcome, read_live_head,
                list_reviews, post_review, dismiss_review)):
            raise ValueError("qa-approver-unconfigured")
        if type(approver_login) is not str or _LOGIN.fullmatch(approver_login) is None:
            raise ValueError("qa-approver-login-invalid")
        approver_login = approver_login.lower()
        self._resolve_assignment = resolve_assignment
        self._read_outcome = read_outcome
        self._read_live_head = read_live_head
        self._list_reviews = list_reviews
        self._post_review = post_review
        self._dismiss_review = dismiss_review
        self._approver_login = approver_login

    # -- own-review inspection ---------------------------------------------

    def _own_approvals(self, pr_number: int) -> list[Mapping[str, object]] | None:
        """Own APPROVED reviews, or None when the listing is unusable.

        Identity is case-insensitive (QA P2-5). A row that is own +
        APPROVED but malformed is never silently skipped -- that left
        stale approvals standing while reporting ``withheld``. With a
        valid id it is included (commit normalized; a malformed commit
        can never exact-match, so it is dismissed as stale); without
        a valid id the whole listing is unusable and the caller
        refuses. An APPROVED row whose author cannot be determined
        likewise makes the listing unusable.
        """
        try:
            rows = self._list_reviews(pr_number)
        except Exception:
            return None
        if type(rows) not in (list, tuple):
            return None
        own = []
        for row in rows:
            if not isinstance(row, Mapping):
                return None
            state = row.get("state")
            approved = type(state) is str and state.upper() == "APPROVED"
            user = row.get("user")
            login = user.get("login") if isinstance(user, Mapping) else None
            if not approved:
                continue
            if type(login) is not str:
                return None
            if login.lower() != self._approver_login:
                continue
            review_id = row.get("id")
            if type(review_id) is not int or review_id <= 0:
                return None
            commit = row.get("commit_id")
            normalized = dict(row)
            normalized["commit_id"] = (
                commit.lower() if type(commit) is str
                and _SHA.fullmatch(commit.lower()) is not None else "")
            own.append(normalized)
        return own

    @staticmethod
    def _review_digest(review: Mapping[str, object]) -> str | None:
        body = review.get("body")
        if type(body) is not str:
            return None
        match = _MARKER.search(body)
        return match.group(1) if match else None

    # -- dismissal ----------------------------------------------------------

    def _dismiss_stale(self, pr_number: int, head: str,
                       own: list[Mapping[str, object]], *,
                       keep_digest: str | None, dry_run: bool) -> ApproveResult | None:
        """Dismiss own approvals not backed by a pass at ``head``.

        Returns a result only when a dismissal was needed (or failed);
        ``None`` means nothing stale existed.
        """
        stale = [row for row in own
                 if not (row["commit_id"] == head
                         and keep_digest is not None
                         and self._review_digest(row) == keep_digest)]
        if not stale:
            return None
        if dry_run:
            return ApproveResult(pr_number, head, "would-dismiss",
                                 "stale QA approval", False, True)
        for row in stale:
            try:
                self._dismiss_review(pr_number, row["id"], DISMISS_MESSAGE)
            except Exception:
                # Unknown outcome: reconcile by readback, never retry.
                remaining = self._own_approvals(pr_number)
                if remaining is not None and all(
                        kept["id"] != row["id"] for kept in remaining):
                    continue
                return ApproveResult(pr_number, head, "dismiss-outcome-unknown",
                                     "stale QA approval", False, dry_run)
        return ApproveResult(pr_number, head, "dismissed",
                             "stale QA approval", True, dry_run)

    # -- approval -----------------------------------------------------------

    def approve(self, pr_number: int, *, dry_run: bool = False) -> ApproveResult:
        """Approve (or, with ``dry_run``, only decide) for one PR."""
        if type(pr_number) is not int or pr_number <= 0:
            return ApproveResult(pr_number, None, "refused", "pr-invalid",
                                 False, dry_run)
        try:
            head = self._read_live_head(pr_number)
        except Exception:
            return ApproveResult(pr_number, None, "refused",
                                 "live-head-unavailable", False, dry_run)
        if type(head) is not str or _SHA.fullmatch(head) is None:
            return ApproveResult(pr_number, None, "refused",
                                 "live-head-malformed", False, dry_run)
        state, reason, digest = decide_qa_verdict(
            self._resolve_assignment, self._read_outcome, pr_number, head)
        own = self._own_approvals(pr_number)
        if own is None:
            # Cannot tell whether a stale own approval stands: refuse to
            # add another, and say so. Fail-closed, never blind.
            return ApproveResult(pr_number, head, "refused",
                                 "review-listing-unavailable", False, dry_run)
        if state != "success":
            dismissed = self._dismiss_stale(
                pr_number, head, own, keep_digest=None, dry_run=dry_run)
            if dismissed is not None:
                return ApproveResult(
                    pr_number, head, dismissed.action,
                    f"{reason}; {dismissed.reason}",
                    dismissed.posted, dry_run)
            return ApproveResult(pr_number, head, "withheld", reason,
                                 False, dry_run)
        # Verified signed pass at the live head.
        exact = [row for row in own if row["commit_id"] == head]
        if any(self._review_digest(row) == digest for row in exact):
            dismissed = self._dismiss_stale(
                pr_number, head, own, keep_digest=digest, dry_run=dry_run)
            if dismissed is not None and dismissed.action == "dismiss-outcome-unknown":
                return dismissed
            return ApproveResult(pr_number, head, "already-approved", reason,
                                 False, dry_run)
        if exact:
            # Own approval at this head for a different verdict binding:
            # conflict. Never stack a second approval over it.
            return ApproveResult(pr_number, head, "refused",
                                 "conflicting QA approval", False, dry_run)
        dismissed = self._dismiss_stale(
            pr_number, head, own, keep_digest=digest, dry_run=dry_run)
        if dismissed is not None and dismissed.action == "dismiss-outcome-unknown":
            return dismissed
        if dry_run:
            return ApproveResult(pr_number, head, "would-approve", reason,
                                 False, True)
        # Final live-head + verdict recheck before the review POST: a
        # verdict flip during listing must not be approved either.
        refusal = self._recheck(pr_number, head, digest, phase="before-post")
        if refusal is not None:
            return ApproveResult(pr_number, head, "refused", refusal,
                                 False, dry_run)
        body = APPROVAL_BODY_TEMPLATE.format(head=head, digest=digest)
        posted_id: int | None = None
        reconciled = False
        try:
            returned = self._post_review(pr_number, head, "APPROVE", body)
            if type(returned) is int and returned > 0:
                posted_id = returned
        except Exception:
            landed = self._own_approvals(pr_number)
            matches = [row for row in (landed or [])
                       if row["commit_id"] == head
                       and self._review_digest(row) == digest]
            if landed is None or not matches:
                return ApproveResult(pr_number, head, "refused",
                                     "post-outcome-unknown", False, dry_run)
            posted_id = matches[0]["id"]
            reconciled = True
        # Post-POST verification (QA P2-3): an approval is PR-level, so
        # a push/verdict flip landing during the POST could otherwise
        # count for a head that was never QA-passed (E4=false). If the
        # world moved, dismiss the just-posted review and refuse.
        refusal = self._recheck(pr_number, head, digest, phase="after-post")
        if refusal is not None:
            dismissed = self._dismiss_just_posted(
                pr_number, head, digest, posted_id)
            return ApproveResult(
                pr_number, head, "refused",
                refusal if dismissed else refusal + "; dismiss-unconfirmed",
                True, dry_run)
        return ApproveResult(
            pr_number, head, "approved",
            "post-reconciled-by-readback" if reconciled else reason,
            True, dry_run)

    def _recheck(self, pr_number: int, head: str,
                 digest: str | None, *, phase: str) -> str | None:
        """None while live head + signed pass still match, else a reason."""
        try:
            live = self._read_live_head(pr_number)
        except Exception:
            return ("live-head-unavailable" if phase == "before-post"
                    else "live-head-unavailable-after-post")
        if live != head:
            return "head-moved" if phase == "before-post" \
                else "head-moved-after-post"
        state, _reason, current = decide_qa_verdict(
            self._resolve_assignment, self._read_outcome, pr_number, head)
        if state != "success" or current != digest:
            return "verdict-changed" if phase == "before-post" \
                else "verdict-changed-after-post"
        return None

    def _dismiss_just_posted(self, pr_number: int, head: str,
                             digest: str | None,
                             posted_id: int | None) -> bool:
        """Dismiss the approval just posted; True when confirmed gone."""
        review_id = posted_id
        if review_id is None:
            landed = self._own_approvals(pr_number)
            matches = [row for row in (landed or [])
                       if row["commit_id"] == head
                       and self._review_digest(row) == digest]
            if landed is None or not matches:
                return False
            review_id = matches[0]["id"]
        try:
            self._dismiss_review(pr_number, review_id, DISMISS_MESSAGE)
            return True
        except Exception:
            remaining = self._own_approvals(pr_number)
            return remaining is not None and all(
                row["id"] != review_id for row in remaining)


__all__ = ["APPROVAL_BODY_TEMPLATE", "ApproveResult", "IndependentQAApprover"]
