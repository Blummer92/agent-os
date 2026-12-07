"""Bind the CKR6 scoped task approval to the existing owner authorization source.

``execution_authorization_source`` remains the ONLY issuer of original
engineering authority: an exact repository-owner-authored
``agent-os-execution-authorization/v1`` record on the linked issue. This module
issues nothing. It

* derives a content identity for a proposed ``ScopedTaskApproval`` (scope,
  PR, base, first head, issue digest and window);
* admits the proposal only when the owner's CURRENT record on the issue binds
  exactly that identity, operation, plan, first head and window, and the
  proposal's ``decision_id`` equals the owner record's ``authorization_id``;
* re-checks the same owner source on every protected-state read, so a later
  owner record with ``execution_authorized=false`` (revocation), a newer record
  for the same task (supersession), expiry, an incomplete comment list, or an
  unavailable source makes the protected approval inactive.

A proposal, the HMAC-sealed record, and the SQLite store confer no authority.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone

from scripts.agent_os_execution_checkpoint.identity import domain_digest

from ..execution_authorization_source import (
    ExecutionAuthorizationSourceStatus,
    ExecutionAuthorizationSourceTransport,
    reacquire_execution_authorization,
    serialize_execution_authorization_comment,
)
from .task_approval import ScopedTaskApproval, TaskApprovalBlocked, _open_record

CKR6_TASK_OPERATION = "ckr6-pr-task-approval"
CKR6_COMMAND_PLAN = "ckr6-direct-head/v1"
_SCOPE_DOMAIN = "agent-os.ckr6-task-scope"


def task_scope_packet_id(approval: ScopedTaskApproval) -> str:
    """Content identity of everything the owner approves, except decision_id."""
    if type(approval) is not ScopedTaskApproval:
        raise TaskApprovalBlocked("ckr6-task-approval-invalid")
    payload = asdict(approval)
    payload.pop("decision_id")
    payload["allowed_paths"] = list(payload["allowed_paths"])
    return domain_digest(_SCOPE_DOMAIN, payload, prefix="ckr6-task-scope")


def _bindings(approval: ScopedTaskApproval) -> dict[str, object]:
    return {
        "repository": approval.repository,
        "issue_number": approval.issue_number,
        "expected_candidate_packet_id": task_scope_packet_id(approval),
        "expected_invocation_id": approval.task_id,
        "expected_operation": CKR6_TASK_OPERATION,
        "expected_request_fingerprint": "ckr6-issue:" + approval.issue_digest,
        "expected_command_plan_id": CKR6_COMMAND_PLAN,
        "expected_sha": approval.first_head_sha,
    }


def owner_authorization_comment(
    approval: ScopedTaskApproval, *, owner_login: str, execution_authorized: bool = True,
) -> str:
    """Render the record the repository owner posts; posting is the owner's act.

    ``execution_authorized=False`` renders the owner's revocation record.
    This function performs no I/O and its output is inert until the owner
    authors it on the linked issue.
    """
    b = _bindings(approval)
    return serialize_execution_authorization_comment(
        issue_number=approval.issue_number,
        authorizer_id=owner_login,
        authorized_candidate_packet_id=b["expected_candidate_packet_id"],
        authorized_invocation_id=approval.task_id,
        authorized_operation=CKR6_TASK_OPERATION,
        request_fingerprint=b["expected_request_fingerprint"],
        command_plan_id=CKR6_COMMAND_PLAN,
        repository=approval.repository,
        expected_sha=approval.first_head_sha,
        authorized_at=approval.approved_at,
        expires_at=approval.expires_at,
        execution_authorized=execution_authorized,
    )


def owner_authorization_id(approval: ScopedTaskApproval, *, owner_login: str) -> str:
    """The authorization_id the owner record will carry; use it as decision_id."""
    line = owner_authorization_comment(approval, owner_login=owner_login).split("\n", 1)[1]
    return json.loads(line)["authorization_id"]


class OwnerAuthorizedIntake:
    """Read-only adapter from the owner authorization source to CKR6 intake.

    ``read_intake_approval`` serves ``TrustedCoderHost.register_pr_task_approval``
    and ``original_is_active`` serves ``ProtectedApprovalState``.
    """

    def __init__(self, *, transport: ExecutionAuthorizationSourceTransport,
                 key: bytes, clock: Callable[[], datetime]) -> None:
        if not isinstance(transport, ExecutionAuthorizationSourceTransport) or not callable(clock):
            raise TaskApprovalBlocked("ckr6-owner-authorization-unavailable")
        if type(key) is not bytes or len(key) != 32:
            raise TaskApprovalBlocked("ckr6-task-approval-key-unavailable")
        self._transport = transport
        self._key = key
        self._clock = clock

    def _now(self) -> str:
        now = self._clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise TaskApprovalBlocked("ckr6-task-approval-clock-invalid")
        return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def require_current(self, approval: ScopedTaskApproval) -> None:
        """Raise unless the owner's current record authorizes exactly ``approval``."""
        if type(approval) is not ScopedTaskApproval:
            raise TaskApprovalBlocked("ckr6-task-approval-invalid")
        try:
            result = reacquire_execution_authorization(
                transport=self._transport, evaluated_at=self._now(),
                expected_authorization_id=approval.decision_id, **_bindings(approval),
            )
        except TaskApprovalBlocked:
            raise
        except (TypeError, ValueError):
            raise TaskApprovalBlocked("ckr6-owner-authorization-invalid") from None
        if result.status is not ExecutionAuthorizationSourceStatus.CURRENT:
            reason = result.reason_codes[0].value
            raise TaskApprovalBlocked("ckr6-owner-authorization-" + reason)
        evidence = result.evidence
        if (evidence is None or evidence.authorized_at != approval.approved_at
                or evidence.expires_at != approval.expires_at):
            raise TaskApprovalBlocked("ckr6-owner-authorization-binding-mismatch")

    def read_intake_approval(self, proposal: ScopedTaskApproval) -> ScopedTaskApproval:
        """Admit a host-built proposal only when the owner authorized it exactly."""
        self.require_current(proposal)
        return proposal

    def original_is_active(self, record: bytes) -> bool:
        """Protected-state check: sealed record is authentic AND still owner-current."""
        try:
            self.require_current(_open_record(record, self._key))
        except TaskApprovalBlocked:
            return False
        return True
