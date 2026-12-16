"""Applied evidence: when may we say the agent actually used the lesson?

The chain this module joins
---------------------------
1. Delivery (PR2): a verified lesson selection reached the model, with
   guidance digests recorded at selection time.
2. Session (PR3): that exact guidance was bound into the coding agent's
   launch prompt, with session evidence naming the lessons and digests.
3. Change: the coding session produced a change, identified by a digest
   of the diff and the head it landed on.
4. Independent QA: a verdict from someone other than the worker, bound
   to the same change digest, saying the change passes.

``causal_application_proven`` is True only when all four links hold and
agree with each other. Every missing or mismatched link is named in
``missing`` and the verdict stays False. In particular:

- A worker saying "I used the lesson" is self-attestation and proves
  nothing. QA must come from an independent producer identity, and a
  verdict whose producer is the worker (or the session itself) is
  rejected by name.
- A change digest that does not match the QA verdict's digest means QA
  judged different bytes than the session produced. Rejected.
- Guidance digests that differ between delivery and session mean the
  agent coded on different guidance than was delivered. Rejected.

This module composes with ``review_lesson_application``; it does not
weaken it. That review keeps its own hardcoded
``causal_application_proven: False`` for the delivery chain it judges.
This record is the separate, stricter join across delivery, session,
change, and independent QA -- and even here, "proven" means the chain
of evidence is complete and consistent, not that causality was observed
inside the model.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ckr6_guidance_coding_session import GuidanceSessionEvidence
from .ckr6_startup_caller import StartupOutcome

# Producer identities that can never count as independent QA: the worker
# judging its own work is self-attestation, however it is labelled.
SELF_ATTESTATION_PRODUCERS = frozenset({"worker", "coding-worker", "session", "self"})


@dataclass(frozen=True)
class ChangeEvidence:
    """The change a coding session produced, identified by digest."""

    task_id: str
    diff_sha256: str
    head_sha: str
    scope_violation_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class IndependentQaVerdict:
    """A QA verdict bound to one exact change digest.

    ``producer`` names who produced the verdict. It must not be the
    worker or the session; see ``SELF_ATTESTATION_PRODUCERS``.
    """

    producer: str
    diff_sha256: str
    head_sha: str
    passed: bool


@dataclass(frozen=True)
class AppliedEvidenceRecord:
    """The joined verdict. Text-free: identities, digests, named gaps."""

    causal_application_proven: bool
    missing: tuple[str, ...]
    task_id: str
    lesson_ids: tuple[str, ...]
    guidance_sha256: str | None
    diff_sha256: str | None
    head_sha: str | None
    qa_producer: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "causal_application_proven": self.causal_application_proven,
            "missing": list(self.missing),
            "task_id": self.task_id,
            "lesson_ids": list(self.lesson_ids),
            "guidance_sha256": self.guidance_sha256,
            "diff_sha256": self.diff_sha256,
            "head_sha": self.head_sha,
            "qa_producer": self.qa_producer,
        }


def _is_digest(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def build_applied_evidence(
    *,
    outcome: StartupOutcome | None,
    session: GuidanceSessionEvidence | None,
    change: ChangeEvidence | None,
    qa: IndependentQaVerdict | None,
    expected_guidance_sha256: str,
) -> AppliedEvidenceRecord:
    """Join delivery, session, change, and QA into one honest verdict.

    Each link is checked independently and every failure is named, so a
    False verdict always says exactly which piece of evidence is absent
    or inconsistent. Nothing here trusts the worker's own account.
    """
    missing: list[str] = []

    # Link 1: delivery. The lesson must have been admitted and selected.
    if outcome is None or not outcome.admitted:
        missing.append("delivery-not-admitted")
    selected = (outcome.report.get("selected") or []) if outcome else []
    if not selected:
        missing.append("delivery-selection-empty")

    # Link 2: session. Guidance must have been bound into the coding
    # session, for the same task, with the expected digest.
    if session is None:
        missing.append("session-evidence-missing")
    else:
        if session.guidance_sha256 != expected_guidance_sha256:
            missing.append("guidance-digest-mismatch")
        if outcome is not None and session.task_id != outcome.report.get("task_id"):
            missing.append("session-task-mismatch")
        if not session.lesson_ids:
            missing.append("session-lessons-empty")

    # Link 3: change. The session must have produced an identified
    # change, in scope.
    if change is None:
        missing.append("change-evidence-missing")
    else:
        if not _is_digest(change.diff_sha256):
            missing.append("change-diff-digest-invalid")
        if session is not None and change.task_id != session.task_id:
            missing.append("change-task-mismatch")
        if change.scope_violation_paths:
            missing.append("change-scope-violations")

    # Link 4: independent QA. Present, passing, independent, and bound
    # to the exact change the session produced.
    if qa is None:
        missing.append("independent-qa-missing")
    else:
        if qa.producer in SELF_ATTESTATION_PRODUCERS or not qa.producer.strip():
            missing.append("qa-not-independent")
        if not qa.passed:
            missing.append("independent-qa-not-passing")
        if change is not None and qa.diff_sha256 != change.diff_sha256:
            missing.append("qa-diff-digest-mismatch")
        if change is not None and qa.head_sha != change.head_sha:
            missing.append("qa-head-mismatch")

    task_id = (
        (session.task_id if session else None)
        or (change.task_id if change else None)
        or ((outcome.report.get("task_id") if outcome else None) or "")
    )
    return AppliedEvidenceRecord(
        causal_application_proven=not missing,
        missing=tuple(missing),
        task_id=task_id,
        lesson_ids=session.lesson_ids if session else (),
        guidance_sha256=session.guidance_sha256 if session else None,
        diff_sha256=change.diff_sha256 if change else None,
        head_sha=change.head_sha if change else None,
        qa_producer=qa.producer if qa else None,
    )
