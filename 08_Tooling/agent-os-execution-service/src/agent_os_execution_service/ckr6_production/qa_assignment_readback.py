"""Read-only QA-v2 assignment lookup adapter for a protected host reader.

This module lives in ``ckr6_production`` so the installed execution
service can import it in the packaged layout; it must not reach into
``scripts.*`` packages no distribution ships. The former
``scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback``
module is a re-export shim for repository-checkout callers.

It DOES NOT implement or configure an issuer, persistent transport, an
authorization grant, a CKR5 lesson decision, or a publication action. A
trusted host must resolve (PR, exact head) to the original approved task
ID using a protected independent lookup, then supply an
AuthenticatedQAOutcomeReader whose ports independently verify signature,
owner grant, linked issue, QA run and job, and live PR head. The adapter
treats the lookup as an untrusted hint: the real signed reader
independently corroborates every identity.

The ordinary unprivileged GitHub Actions PR job must never have the QA
MAC key, the protected reader's credentials, or an authority-producing
callback. Hosted tests exercise this contract with disposable synthetic
credentials only.
"""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Callable

from .learning import VerifiedEngineeringOutcome
from .qa_attestation import AuthenticatedQAOutcomeReader

_REPOSITORY = "Blummer92/agent-os"
_HEAD = re.compile(r"[a-f0-9]{40}\Z")
_TASK = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


def resolve_verified_qa_for_pr(
    pr_number: int,
    head_sha: str,
    *,
    read_assignment_for_pr: Callable[[int, str], str] | None = None,
    qa_reader: AuthenticatedQAOutcomeReader | None = None,
    verdicts: tuple[str, ...] = ("pass",),
) -> VerifiedEngineeringOutcome | None:
    """Observe the exact approved QA-v2 outcome without granting any action.

    The protected lookup and QA reader are deliberately *not* supplied
    here. A valid Python outcome type is not proof of an independently
    deployed issuer: authenticity follows only from the injected
    protected source.

    ``verdicts`` defaults to pass-only, preserving the observational
    readiness ingress. A learning-intake caller that stages failed-QA
    findings for review (activation still blocked until repair plus
    passing re-QA) passes ``("pass", "fail")`` explicitly; no caller
    gets fail outcomes by accident.
    """
    if (type(pr_number) is not int or not 0 < pr_number <= 9_999_999
            or type(head_sha) is not str or _HEAD.fullmatch(head_sha) is None
            or not callable(read_assignment_for_pr)
            or type(qa_reader) is not AuthenticatedQAOutcomeReader
            or type(verdicts) is not tuple or not verdicts
            or any(v not in ("pass", "fail") for v in verdicts)):
        return None
    try:
        task = read_assignment_for_pr(pr_number, head_sha)
        if type(task) is not str or _TASK.fullmatch(task) is None:
            return None
        original = qa_reader(task)
        if (type(original) is not VerifiedEngineeringOutcome
                or original.repository != _REPOSITORY
                or original.pr_number != pr_number
                or original.head_sha != head_sha
                or original.assignment_id != task
                or original.qa_verdict not in verdicts):
            return None
        # The signed outcome is frozen, but its nested candidate dict is not.
        # Capture a detached snapshot BEFORE the second read: a cached reader
        # could mutate the original and return the same object again, defeating
        # a direct object-equality comparison. Never expose a shared mutable
        # reader-owned reference to downstream consumers.
        snapshot = deepcopy(original)
        # Refuse a changed assignment, grant, QA job or exact PR head between
        # two observations; the signed reader itself rechecks live sources.
        if read_assignment_for_pr(pr_number, head_sha) != task:
            return None
        repeated = qa_reader(task)
        if type(repeated) is not VerifiedEngineeringOutcome or repeated != snapshot:
            return None
        return snapshot
    except Exception:
        # Missing store/issuer/transport and readback failures all fail closed.
        return None


__all__ = ["resolve_verified_qa_for_pr"]
