"""Host-posted CKR6 admission status (approved design: Option 3).

The protected host evaluates the existing CKR6 mutation gate with protected
completion, using its read credential only. After it has re-read the PR and
confirmed the evaluated head is still current, it builds this writer with the
dedicated status-writer credential and posts ONE commit status,
``agent-os/ckr6-admission``, on that exact SHA.

This module only writes the status. Making the context a required check is a
repository ruleset change that stays with the owner, and so does any workflow
change; nothing here edits workflows, rulesets, variables or credentials.
"""
from __future__ import annotations

import re
from typing import Any

from ..ckr6_mutation_gate import GateDecision

CONTEXT = "agent-os/ckr6-admission"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_DESCRIPTION = 140


def admission_status(decision: GateDecision) -> tuple[str, str]:
    """Map a gate verdict to (state, description); never "pending" or "error"."""
    if decision.admitted:
        detail = f"{decision.operation or 'none'}/{decision.status or 'n/a'}"
        return "success", ("ckr6 admitted: " + detail)[:_MAX_DESCRIPTION]
    return "failure", ("ckr6 blocked: " + decision.reason_code)[:_MAX_DESCRIPTION]


class AdmissionStatusWriter:
    """Posts the admission status for ONE head, fixed when the writer is built.

    There is no way to point an existing writer at another commit, so a
    verdict cannot be moved onto a head it did not judge.
    """

    def __init__(self, transport: Any, *, head_sha: str) -> None:
        if type(head_sha) is not str or _SHA.fullmatch(head_sha) is None:
            raise ValueError("ckr6-admission-head-invalid")
        self._transport = transport
        self._head = head_sha

    @property
    def head_sha(self) -> str:
        return self._head

    def publish(self, decision: GateDecision) -> str:
        state, description = admission_status(decision)
        status_id = self._transport.create_commit_status(
            self._head, state=state, context=CONTEXT, description=description)
        if type(status_id) is not int or status_id < 1:
            raise ValueError("ckr6-admission-unconfirmed")
        return state
