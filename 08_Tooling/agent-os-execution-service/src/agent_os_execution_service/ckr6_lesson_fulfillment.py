"""Non-authorizing lesson landing policy for a trusted CI integration.

No existing CKR6 admission, guide delivery, or Coder application receipt is
accepted here. The adapters must be owned by trusted CI, not exposed to a
worker or assembled from comment/PR artifact assertions. The registered
production call site is ``ckr6_fulfillment_ci`` (run by the trusted
``agent-os-ckr6-lesson-fulfillment`` workflow from default-branch code); it
supplies authenticated GitHub/Actions adapters and the protected policy in
``ckr6_policy/``. Any adapter failure, of any exception type, is a failed check.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from agent_memory_context_manager.lesson_preflight import MAX_LESSON_RECORDS

from .ckr_guidance_delivery import SelectedLesson

_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REPO = re.compile(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+")
_TOKEN = re.compile(r"[a-zA-Z0-9_.:\-]{1,128}")
_MAX_CRITERIA_PER_LESSON = 16


@dataclass(frozen=True, slots=True)
class LandingSubject:
    """Current task and exact GitHub identity acquired independently by CI."""

    repository: str
    linked_issue_numbers: tuple[int, ...]
    pr_number: int
    head_sha: str
    task_id: str
    pr_thread_only: bool = False

    @property
    def ckr6_thread_number(self) -> int | None:
        """Discriminate verified PR-only routing from unresolved issue linkage."""
        issues = self.linked_issue_numbers
        if type(issues) is not tuple or type(self.pr_thread_only) is not bool:
            return None
        if self.pr_thread_only:
            return self.pr_number if not issues and _positive(self.pr_number) else None
        if len(issues) == 1 and _positive(issues[0]) and issues[0] != self.pr_number:
            return issues[0]
        return None


@dataclass(frozen=True, slots=True)
class LookupEvidence:
    """An independently authenticated and completeness-verified result.

    The adapter must prove the issue association, correlation and recorded
    input scope, read the canonical producer attempt, and establish terminal
    retrieval from trusted evidence. The constructor is not authentication.
    """

    subject: LandingSubject
    request_comment_id: int
    result_sha256: str
    selected: tuple[SelectedLesson, ...]  # Empty only for a verified complete no-match.


@dataclass(frozen=True, slots=True)
class ApprovedCriterion:
    """A machine-checkable requirement pinned by protected policy."""

    criterion_id: str
    verifier_sha256: str


@dataclass(frozen=True, slots=True)
class RequirementPlan:
    lesson: SelectedLesson
    criteria: tuple[ApprovedCriterion, ...]


@dataclass(frozen=True, slots=True)
class CriterionProof:
    """Proof located independently and checked by a trusted verifier.

    A positive adapter return means the verifier evaluated this specific
    criterion against the artifact, not that the job succeeded or an artifact
    contained a 'passed' field.
    """

    lookup: LookupEvidence
    lesson: SelectedLesson
    criterion: ApprovedCriterion
    workflow_run_id: int
    run_attempt: int
    job_id: int
    artifact_id: int
    artifact_sha256: str


@dataclass(frozen=True, slots=True)
class LessonCheck:
    passed: bool
    reason: str
    # Public result carries no workflow or authorization grants.
    proofs: tuple[CriterionProof, ...] = ()


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _valid_lesson(lesson: object) -> bool:
    return (
        type(lesson) is SelectedLesson
        and _matches(_TOKEN, lesson.lesson_id)
        and type(lesson.source_revision) is str
        and 0 < len(lesson.source_revision) <= 128
        and lesson.source_revision.strip() == lesson.source_revision
        and _matches(_SHA256, lesson.guidance_sha256)
    )


def check_lesson_fulfillment(
    subject: LandingSubject,
    *,
    read_complete_lookup: Callable[[LandingSubject], LookupEvidence | None],
    read_approved_requirements: Callable[[SelectedLesson], RequirementPlan | None],
    verify_criterion: Callable[
        [LookupEvidence, SelectedLesson, ApprovedCriterion], CriterionProof | None
    ],
) -> LessonCheck:
    """Evaluate fixed inputs in trusted CI; never interfere with corrective work.

    Acquire the subject and adapters independently from protected CI; never
    accept supplied task prose, completed flags, delivery or self-reporting.
    Missing verification is a failed check, not a no-match.
    """
    if type(subject) is not LandingSubject:
        return LessonCheck(False, "invalid-subject")
    if subject.ckr6_thread_number is None:
        return LessonCheck(False, "missing-or-ambiguous-issue")
    if (
        not _matches(_REPO, subject.repository)
        or not _positive(subject.pr_number)
        or not _matches(_SHA40, subject.head_sha)
        or not _matches(_TOKEN, subject.task_id)
    ):
        return LessonCheck(False, "invalid-subject")
    try:
        lookup = read_complete_lookup(subject)
    except Exception:  # noqa: BLE001 - any adapter failure is a red check
        return LessonCheck(False, "lookup-unavailable")
    if type(lookup) is not LookupEvidence:
        return LessonCheck(False, "lookup-unavailable")
    if lookup.subject != subject:
        return LessonCheck(False, "lookup-not-current")
    selected = lookup.selected
    if (
        not _positive(lookup.request_comment_id)
        or not _matches(_SHA256, lookup.result_sha256)
        or type(selected) is not tuple
        or len(selected) > MAX_LESSON_RECORDS
        or not all(_valid_lesson(item) for item in selected)
        or len({item.lesson_id for item in selected}) != len(selected)
    ):
        return LessonCheck(False, "invalid-lookup-evidence")
    if not selected:
        return LessonCheck(True, "verified-complete-no-match")

    proofs = []
    for lesson in selected:
        try:
            plan = read_approved_requirements(lesson)
        except Exception:  # noqa: BLE001 - any adapter failure is a red check
            return LessonCheck(False, "requirements-unavailable")
        if type(plan) is not RequirementPlan or plan.lesson != lesson:
            return LessonCheck(False, "requirements-unavailable")
        criteria = plan.criteria
        if (
            type(criteria) is not tuple
            or not 0 < len(criteria) <= _MAX_CRITERIA_PER_LESSON
            or any(
                type(item) is not ApprovedCriterion
                or not _matches(_TOKEN, item.criterion_id)
                or not _matches(_SHA256, item.verifier_sha256)
                for item in criteria
            )
            or len({item.criterion_id for item in criteria}) != len(criteria)
        ):
            return LessonCheck(False, "invalid-requirement-plan")
        for criterion in criteria:
            try:
                proof = verify_criterion(lookup, lesson, criterion)
            except Exception:  # noqa: BLE001 - any adapter failure is a red check
                return LessonCheck(False, "criterion-not-independently-verified")
            if (
                type(proof) is not CriterionProof
                or proof.lookup != lookup
                or proof.lesson != lesson
                or proof.criterion != criterion
                or not all(_positive(number) for number in (
                    proof.workflow_run_id, proof.run_attempt, proof.job_id, proof.artifact_id
                ))
                or not _matches(_SHA256, proof.artifact_sha256)
            ):
                return LessonCheck(False, "criterion-not-independently-verified")
            proofs.append(proof)
    return LessonCheck(True, "all-criteria-independently-verified", tuple(proofs))
