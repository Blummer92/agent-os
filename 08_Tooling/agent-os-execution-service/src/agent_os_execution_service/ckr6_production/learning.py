"""Optional protected-host outcome handoff; never a Notion publication grant."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
from typing import TYPE_CHECKING

from ..lesson_learning_loop import capture_lesson_candidate

if TYPE_CHECKING:
    from .host import TrustedTaskMetadata

_SHA = re.compile(r"[0-9a-f]{40}")
_EVENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass(frozen=True, slots=True)
class VerifiedEngineeringOutcome:
    """Returned only by a protected, independently authenticated QA source.

    The source owns grant and provider-run authentication, exact-head freshness,
    and evidence/public-safety qualification. Not constructible through worker RPC.
    """

    assignment_id: str
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    event_id: str
    candidate: dict


@dataclass(frozen=True, slots=True)
class EngineeringLearningIntake:
    """Protected composition ports. Neither port may publish or activate Notion.

    stage_once atomically records one proposal under the stable event key; it
    returns False for an identical replay and must refuse a conflicting payload.
    This adapter does not implement persistence or imply a configured source.
    """

    read_verified: Callable[[str], VerifiedEngineeringOutcome | None]
    stage_once: Callable[[str, dict], bool]
    dispatch_staged: Callable[[str], str] | None = None

    def after_task(self, metadata: TrustedTaskMetadata, *,
                   learning_enabled: Callable[[], bool] | None = None) -> str:
        if len(metadata.linked_issue_numbers) != 1:
            return "learning-issue-binding-unavailable"
        try:
            outcome = deepcopy(self.read_verified(metadata.task_id))
            if outcome is None:
                return "learning-evidence-unavailable"
            if (
                type(outcome) is not VerifiedEngineeringOutcome
                or outcome.assignment_id != metadata.task_id
                or outcome.repository != metadata.repository
                or type(outcome.issue_number) is not int
                or (outcome.issue_number,) != metadata.linked_issue_numbers
                or type(outcome.pr_number) is not int or not 0 < outcome.pr_number <= 9_999_999
                or type(outcome.head_sha) is not str or _SHA.fullmatch(outcome.head_sha) is None
                or type(outcome.event_id) is not str or _EVENT_ID.fullmatch(outcome.event_id) is None
                or type(outcome.candidate) is not dict
            ):
                return "learning-evidence-binding-invalid"
            repo = f"https://github.com/{outcome.repository}"
            pr = f"{repo}/pull/{outcome.pr_number}"
            issue = f"{repo}/issues/{outcome.issue_number}"
            exact_head = f"{pr}/commits/{outcome.head_sha}"
            # Route from independently bound identity, never task or worker prose.
            candidate = {**outcome.candidate, "source_reference": exact_head,
                         "canonical_github_refs": [issue, pr]}
            if exact_head not in candidate.get("evidence_refs", ()):
                return "learning-head-evidence-missing"
            qualified = capture_lesson_candidate(candidate)
            if self.read_verified(metadata.task_id) != outcome:
                return "learning-evidence-changed"
            proposal = qualified.get("lesson_proposal")
            report = {"assignment_id": metadata.task_id, "repository": outcome.repository,
                      "issue_number": outcome.issue_number, "pr_number": outcome.pr_number,
                      "head_sha": outcome.head_sha, "outcome": qualified,
                      "publication_authorized": False, "activation_authorized": False}
            # The event identity can be replayed after restart; mutable payload,
            # revision/currentness drift and uncertainty do not get a second key.
            identity = (outcome.repository, outcome.assignment_id, outcome.event_id)
            digest = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
            event_key = f"ckr6-learning-v1:{digest}"
            if learning_enabled is not None and not learning_enabled():
                return "learning-host-disabled"
            staged = self.stage_once(event_key, report)
            if staged is not True and staged is not False:
                return "learning-stage-unconfirmed"
            if (self.dispatch_staged is not None and qualified.get("status") == "reusable-new"
                    and type(proposal) is dict and proposal.get("operation") == "create"
                    and proposal.get("catalog_ready") is True):
                # Replay is a wake for reconciliation, not permission to repeat a POST.
                if learning_enabled is not None and not learning_enabled():
                    return "learning-host-disabled"
                dispatch = self.dispatch_staged(event_key)
                if dispatch in ("learning-publication-verified", "learning-publication-blocked",
                                "learning-existing-lesson-verified", "learning-publication-queued"):
                    return dispatch
                return "learning-publication-unconfirmed"
            if staged is False:
                return "learning-event-already-staged"
            return "learning-proposal-staged" if proposal is not None else "learning-outcome-recorded"
        except Exception:
            return "learning-handoff-unavailable"
