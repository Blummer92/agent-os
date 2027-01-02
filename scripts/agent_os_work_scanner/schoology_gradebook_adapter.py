from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .gradebook_reader import (
    GradebookReaderResult,
    ReaderFreshness,
    _normalize_platform_snapshot,
    _optional_text,
    _strings,
    _text,
)


class SchoologyPageState(str, Enum):
    READY = "ready"
    AUTHENTICATION_REQUIRED = "authentication-required"
    UNSUPPORTED_PAGE = "unsupported-page"
    READER_ERROR = "reader-error"


@dataclass(frozen=True, slots=True)
class SchoologyIdentityCandidate:
    identity_id: str
    evidence_ref: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "identity_id", _text(self.identity_id, "identity_id"))
        object.__setattr__(self, "evidence_ref", _text(self.evidence_ref, "evidence_ref"))


@dataclass(frozen=True, slots=True)
class SchoologyGradebookSnapshot:
    course_id: str
    student_candidates: tuple[SchoologyIdentityCandidate, ...]
    assignment_candidates: tuple[SchoologyIdentityCandidate, ...]
    visible_score: str | None
    visible_feedback: str | None
    editable: bool
    freshness: ReaderFreshness
    evidence_refs: tuple[str, ...]
    selector_refs: tuple[str, ...] = ()
    selector_drift: bool = False
    page_state: SchoologyPageState = SchoologyPageState.READY

    def __post_init__(self) -> None:
        object.__setattr__(self, "course_id", _text(self.course_id, "course_id"))
        if not isinstance(self.freshness, ReaderFreshness):
            raise TypeError("freshness must use ReaderFreshness")
        if not isinstance(self.page_state, SchoologyPageState):
            raise TypeError("page_state must use SchoologyPageState")
        if not isinstance(self.editable, bool):
            raise TypeError("editable must be bool")
        if not isinstance(self.selector_drift, bool):
            raise TypeError("selector_drift must be bool")
        object.__setattr__(self, "evidence_refs", _strings(self.evidence_refs, "evidence_refs", allow_empty=False))
        object.__setattr__(self, "selector_refs", _strings(self.selector_refs, "selector_refs", allow_empty=True))
        object.__setattr__(self, "visible_score", _optional_text(self.visible_score, "visible_score"))
        object.__setattr__(self, "visible_feedback", _optional_text(self.visible_feedback, "visible_feedback"))


def normalize_schoology_snapshot(snapshot: SchoologyGradebookSnapshot) -> GradebookReaderResult:
    if not isinstance(snapshot, SchoologyGradebookSnapshot):
        raise TypeError("snapshot must be SchoologyGradebookSnapshot")
    return _normalize_platform_snapshot("schoology", snapshot)
