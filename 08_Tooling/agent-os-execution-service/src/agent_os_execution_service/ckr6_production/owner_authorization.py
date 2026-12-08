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
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import datetime, timezone

from scripts.agent_os_execution_checkpoint.identity import domain_digest

from ..ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID
from ..execution_authorization_source import (
    EXECUTION_AUTHORIZATION_COMMENT_MARKER,
    ExecutionAuthorizationSourceReason,
    ExecutionAuthorizationSourceStatus,
    ExecutionAuthorizationSourceTransport,
    reacquire_execution_authorization,
    serialize_execution_authorization_comment,
)
from .task_approval import ScopedTaskApproval, TaskApprovalBlocked, _open_record

CKR6_TASK_OPERATION = "ckr6-pr-task-approval"
CKR6_COMMAND_PLAN = "ckr6-direct-head/v1"
_SCOPE_DOMAIN = "agent-os.ckr6-task-scope"


class OwnerAuthorizationSourceBlocked(TaskApprovalBlocked):
    """A verified finite reason from the owner authorization source."""

    def __init__(self, reason: ExecutionAuthorizationSourceReason) -> None:
        self.source_reason = reason
        super().__init__("ckr6-owner-authorization-" + reason.value)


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


def require_owner_current(
    transport: ExecutionAuthorizationSourceTransport, approval: ScopedTaskApproval, *,
    evaluated_at: str,
) -> None:
    """The one owner-grant check shared by intake, host, producer and gate."""
    if type(approval) is not ScopedTaskApproval:
        raise TaskApprovalBlocked("ckr6-task-approval-invalid")
    try:
        result = reacquire_execution_authorization(
            transport=transport, evaluated_at=evaluated_at,
            expected_authorization_id=approval.decision_id, **_bindings(approval),
        )
    except TaskApprovalBlocked:
        raise
    except (TypeError, ValueError):
        raise TaskApprovalBlocked("ckr6-owner-authorization-invalid") from None
    if result.status is not ExecutionAuthorizationSourceStatus.CURRENT:
        raise OwnerAuthorizationSourceBlocked(result.reason_codes[0])
    evidence = result.evidence
    if (evidence is None or evidence.authorized_at != approval.approved_at
            or evidence.expires_at != approval.expires_at):
        raise TaskApprovalBlocked("ckr6-owner-authorization-binding-mismatch")


def strict_owner_read_json(read_json: Callable[..., object]) -> Callable[..., object]:
    """Apply the mutation gate's owner predicate to the authorization source reads.

    ``execution_authorization_source`` matches the owner by login only. CKR6
    admission also requires the pinned numeric account id and an unedited record.
    A suspect owner record makes the whole source unavailable: dropping just that
    record could revive an older grant when the suspect one is a revocation.
    """
    def read(path: str, params: object) -> object:
        value = read_json(path, params)
        if path.count("/") == 3:  # /repos/{owner}/{name}
            owner = value.get("owner") if isinstance(value, Mapping) else None
            if (not isinstance(owner, Mapping) or owner.get("login") != DEFAULT_ALLOWED_ACTOR
                    or owner.get("id") != DEFAULT_ALLOWED_ACTOR_ID):
                raise ValueError("repository owner is not the pinned owner")
        elif path.endswith("/comments") and type(value) is list:
            for item in value:
                user = item.get("user") if isinstance(item, Mapping) else None
                if not isinstance(user, Mapping) or type(user.get("login")) is not str:
                    raise ValueError("comment author unavailable")
                body = item.get("body")
                if (user["login"].casefold() == DEFAULT_ALLOWED_ACTOR.casefold()
                        and type(body) is str
                        and body.startswith(EXECUTION_AUTHORIZATION_COMMENT_MARKER)
                        and (user.get("id") != DEFAULT_ALLOWED_ACTOR_ID
                             or type(item.get("created_at")) is not str
                             or item.get("updated_at") != item["created_at"])):
                    raise ValueError("owner authorization record is not trustworthy")
        return value
    return read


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
        require_owner_current(self._transport, approval, evaluated_at=self._now())

    def read_intake_approval(self, proposal: ScopedTaskApproval) -> ScopedTaskApproval:
        """Admit a host-built proposal only when the owner authorized it exactly."""
        self.require_current(proposal)
        return proposal

    def original_is_active(self, record: bytes) -> bool:
        """True if current; False only for a confirmed owner revocation."""
        try:
            self.require_current(_open_record(record, self._key))
        except OwnerAuthorizationSourceBlocked as exc:
            if exc.source_reason is ExecutionAuthorizationSourceReason.AUTHORIZATION_REVOKED:
                return False
            raise
        return True
