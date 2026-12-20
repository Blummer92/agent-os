"""Muse chat-host binding for governed PR refresh (#3463).

This module is the host side that ``pr_branch_refresh_host`` deliberately
left unimplemented: it turns one authenticated owner chat turn into the
existing adapter submission, then correlates the terminal Actions receipt
and independently reads back the refreshed head before anything may be
reported as refreshed. It is not a second refresh implementation: the
canonical scope checks, authorization rendering, comment posting, and
branch writing all remain where they already live (``submit_refresh_batch``
and the governed Actions runner, the only branch writer).

What the host must supply, and why it proves an authenticated owner turn:

- ``OwnerChatTurn(host_name, turn_id, owner_id)`` built by the host from
  its own session state: the host's name, a stable identifier for the
  exact owner message/turn that approved the refresh (stable across a
  host retry of that same turn, different for any other turn), and the
  GitHub owner id the host authenticated for that session. These values
  must come from the host's authenticated session, never from PR or issue
  text, a bot message, or a forwarded transcript; this module cannot see
  the chat, so a turn material value copied out of repository content
  would defeat the binding. ``owner_id`` must equal the canonical owner
  id or the entry point refuses before any read or write.
- ``get(url) -> decoded REST payload`` and
  ``post_comment(target_number, body) -> comment_id`` bound to the host's
  owner-connected GitHub connector. ``post_comment`` must make exactly
  one attempt, post as the owner, and raise on refusal or uncertainty.
  The connector boundary stays injected: this module holds no token and
  imports no HTTP client.

The decision reference is derived deterministically from that turn
material plus the sorted PR set, so replaying the same approval turn
reproduces the same reference and the adapter returns
``decision-already-recorded`` instead of posting a second pair of
comments, while a different turn yields a different reference. The
reference is audit evidence, not authentication; authentication is the
host session that produced the turn material plus the owner-authored
comment readback the adapter enforces.

Receipt correlation, exactly as far as the existing formats support it:
the authorization-consumption receipt comment the runner posts on the PR
(``agent-os-pr-refresh-authorization-receipt/v1``) binds
``authorization_id`` and the admitted head/main, but it does not carry
the trigger comment id or the new head SHA. The trigger id exists only
in the ``agent-os-pr-refresh-result/v1`` marker line / ``result.json``
artifact in the Actions run, which comment reads cannot reach, so this
module correlates by ``authorization_id`` (content-derived from the
exact scope and this turn's decision reference, hence unique to this
submission) and then proves the outcome by independent head/main/scope
readback. A receipt is published only when the authorization was
consumed (a branch mutation was attempted); a refusal before mutation
publishes no receipt comment, so its absence within the poll bound is
reported as unverified, never as refreshed and never as a refusal this
module did not observe.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from .pr_branch_refresh_actions import _OWNER_ID, _REPOSITORY
from .pr_branch_refresh_authorization_source import (
    AUTHORIZATION_MARKER,
    RECEIPT_MARKER,
    RefreshAuthorizationReceipt,
    _authorization,
    _receipt,
    _two_line_payload,
)
from .pr_branch_refresh_host import (
    _API,
    GitHubRefreshConnector,
    RefreshSubmission,
    _valid_scope,
    submit_refresh_batch,
)

# github-actions[bot], the identity the runner verifies on its own
# receipt readback (pr_branch_refresh_actions_runner). Comment rows read
# through the injected connector carry author id only, so author id plus
# the canonical, content-identified receipt payload is the host check.
_ACTIONS_BOT_ID = 41898282
# Terminal statuses for which the runner proves a branch write happened
# (mutation_succeeded); "validation-failing" means the refresh was
# applied and the validation commands failed on the new head. Both are
# surfaced verbatim; neither is hidden behind a generic success.
_REFRESH_APPLIED_STATUSES = frozenset({"converged", "validation-failing"})
_MAX_POLL_TIMEOUT_SECONDS = 3600.0


@dataclass(frozen=True, slots=True)
class OwnerChatTurn:
    """Authenticated owner-turn material supplied by the chat host.

    ``turn_id`` must identify the exact approving owner message/turn and
    be stable across a host retry of that turn. It is hashed into the
    decision reference and never published itself.
    """

    host_name: str
    turn_id: str
    owner_id: int


@dataclass(frozen=True, slots=True)
class ChatRefreshOutcome:
    """One PR's terminal host-side outcome for one approval turn.

    ``status`` is ``verified-refreshed`` only when a matching terminal
    receipt and the independent readback both prove the refresh;
    ``actions-refused`` carries the receipt's exact reason codes;
    ``verification-failed`` means a receipt was observed but readback
    did not prove the authorized outcome; ``unverified`` means no
    matching receipt arrived within the poll bound. Any other status is
    the adapter's submission status, surfaced verbatim.
    """

    pr_number: int
    status: str
    decision_reference: str
    submission: RefreshSubmission
    reason_codes: tuple[str, ...] = ()
    authorization_id: str | None = None
    receipt_comment_id: int | None = None
    receipt_terminal_status: str | None = None
    expected_head_sha: str | None = None
    expected_main_sha: str | None = None
    observed_head_sha: str | None = None
    observed_main_sha: str | None = None
    reconciled_comment_id: int | None = None

    @property
    def verified_refreshed(self) -> bool:
        return self.status == "verified-refreshed"


def _validate_pr_numbers(pr_numbers: tuple[int, ...]) -> None:
    if (
        type(pr_numbers) is not tuple
        or not 0 < len(pr_numbers) <= 10
        or any(type(pr) is not int or pr <= 0 for pr in pr_numbers)
        or len(set(pr_numbers)) != len(pr_numbers)
    ):
        raise ValueError("expected one to ten unique, explicitly named PR numbers")


def _validate_turn(turn: OwnerChatTurn) -> None:
    if type(turn) is not OwnerChatTurn:
        raise ValueError("turn material must be an OwnerChatTurn from the host session")
    for field_name, value in (("host_name", turn.host_name), ("turn_id", turn.turn_id)):
        if type(value) is not str or not value.strip() or not value.isprintable():
            raise ValueError(f"{field_name} must be a non-empty printable string")
    if type(turn.owner_id) is not int or turn.owner_id != _OWNER_ID:
        raise ValueError("turn material does not identify the canonical repository owner")


def derive_decision_reference(
    turn: OwnerChatTurn, pr_numbers: tuple[int, ...],
) -> str:
    """Derive ``owner-chat:sha256:<64hex>`` from authenticated turn material.

    Same turn and same PR set (in any order) reproduce the same
    reference, making a host retry replay-safe; a different turn, host,
    owner, or PR set yields a different reference. Nothing is taken from
    PR or issue text.
    """
    _validate_turn(turn)
    _validate_pr_numbers(pr_numbers)
    material = {
        "domain": "agent-os-refresh-from-chat-decision/v1",
        "host_name": turn.host_name,
        "turn_id": turn.turn_id,
        "owner_id": turn.owner_id,
        "pr_numbers": sorted(pr_numbers),
    }
    canonical = json.dumps(
        material, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return "owner-chat:sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _approval_binding(
    connector: GitHubRefreshConnector,
    submission: RefreshSubmission,
    decision_reference: str,
):
    """Read back the posted approval and return its authorization record.

    The submission is only trusted for verification once the approval
    comment itself reads back as the owner-authored canonical record for
    this PR and this decision reference.
    """
    comment = connector.read_comment(submission.approval_comment_id)
    if (
        comment.comment_id != submission.approval_comment_id
        or comment.target != submission.pr_number
        or comment.author_id != _OWNER_ID
    ):
        raise ValueError("approval comment readback mismatch")
    payload = _two_line_payload(comment.body, AUTHORIZATION_MARKER)
    if payload is None:
        raise ValueError("approval comment is not a canonical authorization record")
    record = _authorization(payload)
    if (
        record.repository.casefold() != _REPOSITORY.casefold()
        or record.pr_number != submission.pr_number
        or record.owner_decision_reference != decision_reference
        or record.branch_refresh_authorized is not True
    ):
        raise ValueError("approval record does not bind this submission")
    return record


def _matching_receipts(
    connector: GitHubRefreshConnector, pr_number: int, authorization_id: str,
) -> tuple[tuple[int, RefreshAuthorizationReceipt], ...]:
    """Return bot receipt comments bound to this authorization, if any.

    Receipts for other authorizations are other submissions' evidence
    and are ignored. A bot comment carrying the receipt marker that is
    not a canonical receipt payload fails closed by raising, because it
    cannot be proven unrelated to this submission.
    """
    matches = []
    for comment in connector.read_comments(pr_number):
        if comment.author_id != _ACTIONS_BOT_ID or comment.target != pr_number:
            continue
        payload = _two_line_payload(comment.body, RECEIPT_MARKER)
        if payload is None:
            continue
        receipt = _receipt(payload)
        if receipt.repository.casefold() != _REPOSITORY.casefold() or receipt.pr_number != pr_number:
            raise ValueError("receipt binding mismatch")
        if receipt.authorization_id == authorization_id:
            matches.append((comment.comment_id, receipt))
    return tuple(matches)


def _main_is_ancestor(
    get: Callable[[str], object], expected_main_sha: str, new_head_sha: str,
) -> bool:
    """Prove expected main is ancestor-or-equal of the new head.

    This checks exactly what the compare API evidence supports: the
    comparison of ``expected_main...new_head`` reports ``ahead`` (or
    ``identical`` when equal), ``behind_by`` is zero, and the merge base
    is the expected main SHA itself. Anything else, including a
    malformed payload, is not proof.
    """
    payload = get(f"{_API}/compare/{expected_main_sha}...{new_head_sha}")
    if type(payload) is not dict:
        return False
    merge_base = payload.get("merge_base_commit")
    return (
        payload.get("status") in {"ahead", "identical"}
        and payload.get("behind_by") == 0
        and type(payload.get("ahead_by")) is int
        and type(merge_base) is dict
        and merge_base.get("sha") == expected_main_sha
    )


def _verify_submitted(
    connector: GitHubRefreshConnector,
    get: Callable[[str], object],
    submission: RefreshSubmission,
    decision_reference: str,
    *,
    poll_timeout_seconds: float,
    poll_interval_seconds: float,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
) -> ChatRefreshOutcome:
    pr_number = submission.pr_number
    try:
        record = _approval_binding(connector, submission, decision_reference)
    except Exception:  # noqa: BLE001 - unproven binding is never verified.
        return ChatRefreshOutcome(
            pr_number, "verification-failed", decision_reference, submission,
            reason_codes=("host.approval-binding-unproven",),
        )
    base = {
        "authorization_id": record.authorization_id,
        "expected_head_sha": record.expected_head_sha,
        "expected_main_sha": record.expected_main_sha,
    }

    deadline = clock() + poll_timeout_seconds
    while True:
        try:
            matches = _matching_receipts(connector, pr_number, record.authorization_id)
        except Exception:  # noqa: BLE001 - malformed receipt evidence fails closed.
            return ChatRefreshOutcome(
                pr_number, "verification-failed", decision_reference, submission,
                reason_codes=("host.receipt-evidence-malformed",), **base,
            )
        if matches:
            break
        remaining = deadline - clock()
        if remaining <= 0:
            # Report the head as observed, but a changed head without a
            # matching receipt is explicitly not a verified refresh.
            observed_head = observed_main = None
            try:
                scope = connector.read_scope(pr_number)
                observed_head, observed_main = scope.head_sha, scope.main_sha
            except Exception:  # noqa: BLE001 - observation only; outcome stands.
                pass
            return ChatRefreshOutcome(
                pr_number, "unverified", decision_reference, submission,
                reason_codes=("host.receipt-not-observed",),
                observed_head_sha=observed_head,
                observed_main_sha=observed_main,
                **base,
            )
        sleeper(min(poll_interval_seconds, remaining))

    if len({receipt.receipt_id for _, receipt in matches}) != 1:
        return ChatRefreshOutcome(
            pr_number, "verification-failed", decision_reference, submission,
            reason_codes=("host.receipt-conflicting",), **base,
        )
    receipt_comment_id, receipt = matches[0]
    receipt_fields = {
        **base,
        "receipt_comment_id": receipt_comment_id,
        "receipt_terminal_status": receipt.terminal_status,
        "reason_codes": receipt.reason_codes,
    }
    if (
        receipt.admitted_head_sha != record.expected_head_sha
        or receipt.admitted_main_sha != record.expected_main_sha
    ):
        return ChatRefreshOutcome(
            pr_number, "verification-failed", decision_reference, submission,
            **{**receipt_fields, "reason_codes": ("host.receipt-scope-mismatch",)},
        )
    if not (
        receipt.mutation_attempted
        and receipt.mutation_succeeded
        and receipt.terminal_status in _REFRESH_APPLIED_STATUSES
    ):
        # The Actions refusal, with its exact reason codes. The head is
        # read back for the report; unchanged or not, this is not a
        # refreshed PR.
        observed_head = observed_main = None
        try:
            scope = connector.read_scope(pr_number)
            observed_head, observed_main = scope.head_sha, scope.main_sha
        except Exception:  # noqa: BLE001 - refusal stands without observation.
            pass
        return ChatRefreshOutcome(
            pr_number, "actions-refused", decision_reference, submission,
            observed_head_sha=observed_head,
            observed_main_sha=observed_main,
            **receipt_fields,
        )

    # Refresh applied per the receipt; now prove it independently. A
    # posted comment, a green workflow, or a changed head alone would
    # not be sufficient without every check below.
    try:
        scope = connector.read_scope(pr_number)
    except Exception:  # noqa: BLE001 - unproven readback is never verified.
        return ChatRefreshOutcome(
            pr_number, "verification-failed", decision_reference, submission,
            **{**receipt_fields, "reason_codes": ("host.readback-unavailable",)},
        )
    observed = {
        "observed_head_sha": scope.head_sha,
        "observed_main_sha": scope.main_sha,
    }
    failures = []
    if not _valid_scope(scope, pr_number):
        failures.append("host.readback-scope-unverified")
    if scope.head_sha == record.expected_head_sha:
        failures.append("host.head-unchanged")
    if scope.changed_paths != record.allowed_changed_paths:
        failures.append("host.changed-path-scope-mismatch")
    if not failures:
        try:
            ancestor = _main_is_ancestor(get, record.expected_main_sha, scope.head_sha)
        except Exception:  # noqa: BLE001 - unproven ancestry is never verified.
            ancestor = False
        if not ancestor:
            failures.append("host.expected-main-not-ancestor")
    if failures:
        return ChatRefreshOutcome(
            pr_number, "verification-failed", decision_reference, submission,
            **observed,
            **{**receipt_fields, "reason_codes": tuple(sorted(failures))},
        )
    return ChatRefreshOutcome(
        pr_number, "verified-refreshed", decision_reference, submission,
        **observed, **receipt_fields,
    )


def _reconcile_uncertain_write(
    connector: GitHubRefreshConnector,
    submission: RefreshSubmission,
    decision_reference: str,
) -> ChatRefreshOutcome:
    """Reconcile an uncertain post by readback; never blind-retry.

    For an unconfirmed approval, an owner-authored canonical record
    carrying this decision reference proves the comment landed; the
    outcome stays unconfirmed (no trigger was posted by this call) and
    replaying the same turn returns ``decision-already-recorded``
    rather than duplicating it. For an unconfirmed trigger, the exact
    owner trigger on the linked issue is reported if present, but the
    identical body cannot distinguish this attempt from an older
    trigger, so the outcome is never upgraded on that evidence.
    """
    pr_number = submission.pr_number
    reconciled_id = None
    reasons = ("host.uncertain-write-unreconciled",)
    try:
        if submission.status == "approval-unconfirmed":
            for comment in connector.read_comments(pr_number):
                if comment.author_id != _OWNER_ID or comment.target != pr_number:
                    continue
                payload = _two_line_payload(comment.body, AUTHORIZATION_MARKER)
                if payload is None:
                    continue
                record = _authorization(payload)
                if (
                    record.repository.casefold() == _REPOSITORY.casefold()
                    and record.pr_number == pr_number
                    and record.owner_decision_reference == decision_reference
                ):
                    reconciled_id = comment.comment_id
                    reasons = ("host.uncertain-write-reconciled:authorization-record-present",)
                    break
        elif submission.status == "trigger-unconfirmed":
            issue_number = connector.read_scope(pr_number).issue_number
            trigger = f"/agent-os refresh-pr {pr_number}"
            candidates = [
                comment.comment_id
                for comment in connector.read_comments(issue_number)
                if comment.author_id == _OWNER_ID
                and comment.target == issue_number
                and comment.body == trigger
            ]
            if candidates:
                reconciled_id = candidates[-1]
                reasons = ("host.uncertain-write-reconciled:trigger-present-unattributed",)
    except Exception:  # noqa: BLE001 - reconciliation failure keeps the refusal.
        reconciled_id = None
        reasons = ("host.uncertain-write-unreconciled",)
    return ChatRefreshOutcome(
        pr_number, submission.status, decision_reference, submission,
        reason_codes=reasons, reconciled_comment_id=reconciled_id,
    )


def approve_refresh_from_chat(
    *,
    pr_numbers: tuple[int, ...],
    turn: OwnerChatTurn,
    get: Callable[[str], object],
    post_comment: Callable[[int, str], int],
    poll_timeout_seconds: float = 900.0,
    poll_interval_seconds: float = 15.0,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> tuple[ChatRefreshOutcome, ...]:
    """Run one owner approval turn through submission and verification.

    Calls ``submit_refresh_batch`` exactly once. Submitted members are
    then verified serially against their terminal receipt and an
    independent head/main/scope readback; every other submission status
    (scope refusals from the canonical checks, shared-issue deferral,
    decision-already-recorded, uncertain writes) is surfaced verbatim,
    with uncertain writes reconciled by readback and never retried.
    The host must still serialize submissions per PR and hold each
    linked-issue lane until this call returns a terminal outcome.
    """
    decision_reference = derive_decision_reference(turn, pr_numbers)
    if not callable(get) or not callable(post_comment):
        raise ValueError("host must supply get and post_comment callables")
    if (
        type(poll_timeout_seconds) not in (int, float)
        or not math.isfinite(poll_timeout_seconds)
        or not 0 < poll_timeout_seconds <= _MAX_POLL_TIMEOUT_SECONDS
        or type(poll_interval_seconds) not in (int, float)
        or not math.isfinite(poll_interval_seconds)
        or not 0 < poll_interval_seconds <= poll_timeout_seconds
    ):
        raise ValueError("poll bound must be finite, positive, and interval within timeout")

    connector = GitHubRefreshConnector(get=get, post_comment=post_comment)
    submissions = submit_refresh_batch(
        connector, pr_numbers=pr_numbers, decision_reference=decision_reference,
    )
    outcomes = []
    for submission in submissions:
        if submission.status == "submitted":
            outcomes.append(_verify_submitted(
                connector, get, submission, decision_reference,
                poll_timeout_seconds=float(poll_timeout_seconds),
                poll_interval_seconds=float(poll_interval_seconds),
                clock=clock, sleeper=sleeper,
            ))
        elif submission.status in {"approval-unconfirmed", "trigger-unconfirmed"}:
            outcomes.append(_reconcile_uncertain_write(
                connector, submission, decision_reference,
            ))
        else:
            outcomes.append(ChatRefreshOutcome(
                submission.pr_number, submission.status,
                decision_reference, submission,
            ))
    return tuple(outcomes)
