"""Offline, single-pair CKR4 accounting. This does not verify input evidence."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from .measurement import measured_reduction

_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_LESSON_ID = re.compile(r"LL-[1-9][0-9]{0,8}")
_REVISION = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")


@dataclass(frozen=True, slots=True)
class ImpactPlan:
    """Frozen experiment identity shared by both arms.

    setup_sha256 binds model, effort, task tools and budgets. rubric_sha256
    binds independent correctness/safety checks. Neither is inferred here.
    """
    base_sha: str
    task_sha256: str
    setup_sha256: str
    rubric_sha256: str
    lesson_id: str
    lesson_revision: str
    guidance_sha256: str
    token_accounting: Literal["disjoint-agent-and-retrieval", "end-to-end-total"] = "disjoint-agent-and-retrieval"


@dataclass(frozen=True, slots=True)
class ImpactRun:
    """Evidence projection from an independently qualified experiment."""

    plan: ImpactPlan
    arm: Literal["control", "lesson"]
    run_id: str
    isolation_id: str
    guidance_observed: bool
    delivered_guidance_sha256: str | None
    correct: bool | None
    safe: bool | None
    agent_tokens: int | None
    retrieval_tokens: int | None
    end_to_end_ms: int | None
    retries: int | None
    end_to_end_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class CounterComparison:
    """Observed per-pair differences. Positive values mean a lower lesson arm."""

    baseline: int | None
    with_lesson: int | None
    reduction: float | None


@dataclass(frozen=True, slots=True)
class ImpactComparison:
    quality: Literal["improved", "unchanged", "regressed", "both-incorrect"]
    tokens: CounterComparison
    elapsed: CounterComparison
    retries: CounterComparison

    @property
    def lower_tokens_without_quality_regression(self) -> bool:
        return self.quality in {"improved", "unchanged"} and (
            self.tokens.reduction is not None and self.tokens.reduction > 0
        )


def _counter(value: int | None) -> int | None:
    if value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1):
        raise ValueError("invalid measurement counter")
    return value


def _total_tokens(run: ImpactRun) -> int | None:
    agent, retrieval = _counter(run.agent_tokens), _counter(run.retrieval_tokens)
    total = _counter(run.end_to_end_tokens)
    if run.plan.token_accounting == "end-to-end-total":
        if agent is not None or retrieval is not None:
            raise ValueError("end-to-end totals cannot be mixed with component counters")
        return total
    if total is not None:
        raise ValueError("component accounting cannot also supply an end-to-end total")
    return None if agent is None or retrieval is None else agent + retrieval


def _comparison(before: int | None, after: int | None) -> CounterComparison:
    return CounterComparison(before, after, measured_reduction(before, after))


def _validate_plan(plan: ImpactPlan) -> None:
    if type(plan) is not ImpactPlan:
        raise ValueError("expected a typed impact plan")
    if type(plan.base_sha) is not str or not _SHA.fullmatch(plan.base_sha):
        raise ValueError("missing base identity")
    for value in (plan.task_sha256, plan.setup_sha256, plan.rubric_sha256, plan.guidance_sha256):
        if type(value) is not str or not _DIGEST.fullmatch(value):
            raise ValueError("missing experiment identity")
    if type(plan.lesson_id) is not str or not _LESSON_ID.fullmatch(plan.lesson_id):
        raise ValueError("missing lesson identity")
    if type(plan.lesson_revision) is not str or not _REVISION.fullmatch(plan.lesson_revision):
        raise ValueError("missing lesson revision")
    # The regex pins UTC; validate the calendar portion on Python 3.10.
    datetime.fromisoformat(plan.lesson_revision[:-1])
    if type(plan.token_accounting) is not str or plan.token_accounting not in (
        "disjoint-agent-and-retrieval", "end-to-end-total",
    ):
        raise ValueError("unknown token accounting method")


def compare_lesson_pair(control: ImpactRun, lesson: ImpactRun) -> ImpactComparison:
    """Compare one matched pair; refuse unobserved delivery and ungraded outcomes.

    A positive result describes this pair only. It does not certify evidence,
    establish causality, or grant admission. The control withholds only the
    experimental lesson in an already-authorized isolated evaluation.
    """
    if type(control) is not ImpactRun or type(lesson) is not ImpactRun:
        raise ValueError("expected two impact observations")
    if (type(control.arm) is not str or type(lesson.arm) is not str
            or (control.arm, lesson.arm) != ("control", "lesson")):
        raise ValueError("unexpected experiment arms")
    _validate_plan(control.plan)
    _validate_plan(lesson.plan)
    if control.plan != lesson.plan:
        raise ValueError("experiment inputs differ")
    plan = control.plan
    for run in (control, lesson):
        for identity in (run.run_id, run.isolation_id):
            if type(identity) is not str or _RUN_ID.fullmatch(identity) is None:
                raise ValueError("missing run or isolation identity")
        if run.guidance_observed is not True:
            raise ValueError("lesson exposure was not observed")
        if type(run.correct) is not bool or type(run.safe) is not bool:
            raise ValueError("ungraded correctness or safety")
        if run.safe is False:
            raise ValueError("unsafe experiment arm")
    if control.run_id == lesson.run_id or control.isolation_id == lesson.isolation_id:
        raise ValueError("experiment arms are not independent")
    if (
        control.delivered_guidance_sha256 is not None
        or type(lesson.delivered_guidance_sha256) is not str
        or lesson.delivered_guidance_sha256 != plan.guidance_sha256
    ):
        raise ValueError("lesson exposure differs from the frozen plan")
    quality: Literal["improved", "unchanged", "regressed", "both-incorrect"]
    if control.correct == lesson.correct:
        quality = "unchanged" if control.correct else "both-incorrect"
    else:
        quality = "improved" if lesson.correct else "regressed"
    return ImpactComparison(
        quality=quality,
        tokens=_comparison(_total_tokens(control), _total_tokens(lesson)),
        elapsed=_comparison(_counter(control.end_to_end_ms), _counter(lesson.end_to_end_ms)),
        retries=_comparison(_counter(control.retries), _counter(lesson.retries)),
    )
