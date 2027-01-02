"""Optional protected-host outcome handoff; never a Notion publication grant."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
from typing import TYPE_CHECKING

from ..lesson_learning_loop import capture_lesson_candidate
from ..ckr6_task_start import TaskStartObservation
from .autonomous_aggregate import AggregateReceipt
from .journal import JournalUnavailable
from .lesson_review import ReviewUnavailable, reviewed_candidate
from .qa_findings import bounded_repair_findings

if TYPE_CHECKING:
    from .host import TrustedTaskMetadata

_SHA = re.compile(r"[0-9a-f]{40}")
_EVENT_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


NEW_LESSON_CANDIDATE = "new-lesson-candidate"
REVISE_EXISTING_LESSON = "revise-existing-lesson"
LINK_EXISTING_LESSON = "link-existing-lesson"
NO_LESSON_WARRANTED = "no-lesson-warranted"
HOLD = "hold"
# Single source for the failed-QA hold contract shared by the staged
# proposal (_failed_qa_held_outcome) and its label (lesson_decision).
_HOLD_PENDING_REPAIR = "hold-pending-repair"
_FAILED_QA_REASON = "failed-qa-awaiting-repair-and-passing-re-qa"


def _str_reason_codes(source: Mapping[str, object]) -> list[str]:
    return [r for r in (source.get("reason_codes") or ()) if type(r) is str]


class _PortUnavailable(Exception):
    """Finite intake-boundary failure code; never carries provider text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def lesson_decision(qualified: Mapping[str, object]) -> dict[str, object]:
    """Finite label for a CKR5 outcome, derived only from fields CKR5 and the publication review already produced.

    A candidate is never a published lesson, and a label never authorizes publication or activation. Only a complete,
    trusted existing set that finds no lexical match yields ``new-lesson-candidate``.
    """
    status = qualified.get("status")
    proposal = qualified.get("lesson_proposal")
    label: str
    reasons = _str_reason_codes(qualified)
    if qualified.get("qa_verdict") == "fail" or (type(proposal) is dict and (
            proposal.get("operation") == _HOLD_PENDING_REPAIR
            or proposal.get("activation_blocked") is not None
            or proposal.get("qa_verdict") == "fail")):
        # Owner contract (2027-01-01): a proposal staged from failed QA is
        # reviewable only. It can never be relabelled publishable by editing
        # the stored status; activation requires a later repair plus a
        # passing re-QA event, which stages its own proposal.
        label = HOLD
        reasons.append(_FAILED_QA_REASON)
    elif status == "non-reusable":
        label = NO_LESSON_WARRANTED
    elif status == "insufficient-evidence":
        # An incomplete QA or novelty basis cannot prove that no reusable
        # lesson exists. Hold instead of permanently discarding the review.
        label = HOLD
    elif type(proposal) is not dict:
        label = HOLD
    else:
        review = proposal.get("publication_review")
        verdict = review.get("verdict") if isinstance(review, Mapping) else None
        if isinstance(review, Mapping):
            matched, revision = review.get("matched_lesson_id"), review.get("expected_revision")
            reasons += _str_reason_codes(review)
        if verdict == "update-existing":
            label = REVISE_EXISTING_LESSON
        elif verdict == "duplicate":
            label = LINK_EXISTING_LESSON
        elif (verdict == "no-lexical-match" and status == "reusable-new"
                and proposal.get("operation") == "create" and proposal.get("catalog_ready") is True):
            label = NEW_LESSON_CANDIDATE
        else:
            label = HOLD
    out: dict[str, object] = {"label": label, "reason_codes": reasons[:16]}
    if label in (REVISE_EXISTING_LESSON, LINK_EXISTING_LESSON) and type(matched) is str:
        out["matched_lesson_id"] = matched
        if type(revision) is str:
            out["expected_revision"] = revision
    return out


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
    # Optional authenticated CKR6 observation. A no-match is a knowledge gap,
    # not proof of a reusable rule or a grant to publish a lesson.
    issue_start_observation: TaskStartObservation | None = None
    # Authenticated independent QA verdict ("pass"/"fail") and the run/job
    # evidence locator. None only for sources predating QA attestation v2.
    qa_verdict: str | None = None
    qa_evidence_id: str | None = None
    # The base the QA evidence was proven against, when the protected source
    # binds one. The reviewer diff must be read against this exact base; a
    # retargeted or advanced base is held, never silently substituted.
    base_sha: str | None = None
    repair_findings: list[dict[str, str]] | None = None

    def matches_binding(
        self, *, assignment_id: str, repository: str,
        issue_number: int | None = None, pr_number: int | None = None,
        head_sha: str | None = None,
    ) -> bool:
        """Reuse the QA result's identity; authentication remains with its reader.

        Optional caller dimensions are checked only when supplied. This does
        not replace an independent current-head or signed-record readback.
        """
        return (
            type(self) is VerifiedEngineeringOutcome
            and self.assignment_id == assignment_id and self.repository == repository
            and type(self.issue_number) is int and self.issue_number > 0
            and (issue_number is None or self.issue_number == issue_number)
            and type(self.pr_number) is int and 0 < self.pr_number <= 9_999_999
            and (pr_number is None or self.pr_number == pr_number)
            and type(self.head_sha) is str and _SHA.fullmatch(self.head_sha) is not None
            and (head_sha is None or self.head_sha == head_sha)
            and type(self.event_id) is str and _EVENT_ID.fullmatch(self.event_id) is not None
            and type(self.candidate) is dict
            and (self.base_sha is None or (
                type(self.base_sha) is str and _SHA.fullmatch(self.base_sha) is not None))
        )


def _failed_qa_held_outcome(outcome: VerifiedEngineeringOutcome,
                            exact_head: str) -> dict[str, object]:
    """Reviewable proposal from signed failed QA; activation stays blocked.

    A reusable rule is not proven until the repair lands and independent
    re-QA passes (the reviewer only accepts passing regression evidence),
    so this stages the finding for review with no catalog draft and no
    publishable label. A fail without a bounded actionable batch still
    holds as insufficient evidence instead of being discarded as
    non-reusable or, worse, qualified from candidate assertions.
    """
    findings = bounded_repair_findings(outcome.repair_findings)
    candidate = outcome.candidate
    summary = candidate.get("lesson_summary")
    happened = candidate.get("what_happened")
    proposal = {
        "operation": _HOLD_PENDING_REPAIR,
        "activation_blocked": "awaiting-repair-and-passing-re-qa",
        "qa_verdict": "fail",
        "qa_evidence_id": outcome.qa_evidence_id,
        "repair_findings": findings if findings is not None else [],
        "evidence_refs": [exact_head],
        "lesson_summary": summary if type(summary) is str and 0 < len(summary) <= 512
        else "Independent QA failed with a reusable finding.",
        "what_happened": happened if type(happened) is str and 0 < len(happened) <= 1024
        else "Signed independent QA returned a fail verdict for this exact head.",
        "publication_authorized": False,
        "activation_authorized": False,
    }
    reasons = [_FAILED_QA_REASON]
    if findings is None:
        reasons.append("failed-qa-findings-unbounded")
    return {"status": "insufficient-evidence", "reason_codes": reasons,
            "lesson_proposal": proposal}


@dataclass(frozen=True, slots=True)
class EngineeringLearningIntake:
    """Protected composition ports. Neither port may publish or activate Notion.

    stage_once atomically records one proposal under the stable event key; it
    returns False for an identical replay and must refuse a conflicting payload.
    This adapter does not implement persistence or imply a configured source.
    The staged record is the whole handoff: a separate publisher scans for it.
    """

    read_verified: Callable[[str], VerifiedEngineeringOutcome | None]
    stage_once: Callable[[str, dict], bool]
    # Host-installed read of the *complete* existing-lesson catalogue as ``(summaries, complete)``. The producer's own
    # candidate can never assert it: without this port every candidate holds at ``existing-set-incomplete``.
    read_existing_lessons: Callable[[], tuple[list[dict], bool]] | None = None
    # Reconcile a previously staged, authenticated no-lesson head record
    # after restart/merge. Never treat a missing prior record as evidence.
    read_staged: Callable[[str], dict | None] | None = None
    # Installed only by the protected autonomous host; this independently
    # re-verifies owner grant, exact live head, and signed producer evidence.
    # A caller-supplied AggregateReceipt alone never establishes provenance.
    read_verified_head: Callable[[int, str], AggregateReceipt] | None = None
    # The host owner's independent reviewer. It alone may turn QA's regression
    # evidence into a rule. None means no review: QA itself never proves one.
    review_rule: Callable[[VerifiedEngineeringOutcome, str], dict | None] | None = None

    @staticmethod
    def _call_port(code, call, *args):
        try:
            return call(*args)
        except (JournalUnavailable, ReviewUnavailable):
            raise
        except Exception:
            raise _PortUnavailable(code) from None

    def _trusted_existing(self) -> tuple[list[dict], bool]:
        if self.read_existing_lessons is None:
            return [], False
        existing, complete = self._call_port(
            "catalog-reader-failed", self.read_existing_lessons)
        if type(existing) is not list or type(complete) is not bool:
            return [], False
        return deepcopy(existing), complete

    def _rule_review(self, outcome: VerifiedEngineeringOutcome, event_key: str) -> dict | None:
        if self.review_rule is None:
            return None
        previous = (self._call_port("staged-reader-failed", self.read_staged, event_key)
                    if self.read_staged is not None else None)
        if type(previous) is dict and previous.get("rule_review") is not None:
            # A reviewer never answers twice about one event; a replay must match.
            return deepcopy(previous["rule_review"])
        # No stored review (including a record staged before review existed):
        # ask now rather than re-entering the unreviewed-candidate path.
        return self._call_port(
            "rule-review-failed", self.review_rule, deepcopy(outcome), event_key)

    def after_task(self, metadata: TrustedTaskMetadata, *,
                   trusted_no_match: TaskStartObservation | None = None,
                   trusted_head_proof: AggregateReceipt | None = None,
                   learning_enabled: Callable[[], bool] | None = None,
                   expected_outcome: VerifiedEngineeringOutcome | None = None) -> str:
        if len(metadata.linked_issue_numbers) != 1:
            return "learning-issue-binding-unavailable"
        try:
            outcome = deepcopy(self._call_port(
                "evidence-reader-failed", self.read_verified, metadata.task_id))
            if outcome is None:
                return "learning-evidence-unavailable"
            # The protected QA completion reader and this separately composed
            # CKR5 intake must agree on the *whole* authenticated outcome, not
            # merely its task ID. A newer event at the same head may not be
            # silently substituted for the outcome already admitted.
            if expected_outcome is not None and (
                type(expected_outcome) is not VerifiedEngineeringOutcome
                or outcome != expected_outcome
            ):
                return "learning-evidence-diverged"
            if (
                type(outcome) is not VerifiedEngineeringOutcome
                or not outcome.matches_binding(
                    assignment_id=metadata.task_id, repository=metadata.repository,
                    issue_number=metadata.linked_issue_numbers[0],
                    pr_number=getattr(metadata, "pr_number", None),
                    head_sha=getattr(metadata, "head_sha", None))
                or (getattr(metadata, "pr_number", None) is not None
                    and type(metadata.pr_number) is not int)
            ):
                return "learning-evidence-binding-invalid"
            knowledge_gap = None
            observation = outcome.issue_start_observation
            if trusted_no_match is not None:
                if (
                    type(trusted_no_match) is not TaskStartObservation
                    or not trusted_no_match.verified_no_match
                    or (observation is not None and observation != trusted_no_match)
                ):
                    return "learning-preflight-binding-invalid"
                observation = trusted_no_match
            if observation is not None:
                if type(observation) is not TaskStartObservation:
                    return "learning-preflight-binding-invalid"
                result = observation.result
                if (
                    observation.reason != "result-consumed"
                    or type(observation.request_comment_id) is not int
                    or observation.request_comment_id < 1
                    or not isinstance(result, Mapping)
                    or result.get("operation") != "issue-start"
                    or result.get("repository") != outcome.repository
                    or result.get("issue_number") != outcome.issue_number
                    or result.get("request_comment_id") != observation.request_comment_id
                ):
                    return "learning-preflight-binding-invalid"
                if observation.completed_no_match or observation.assessed_no_match:
                    # Never use no-match as a coding/Notion authorization. The
                    # blocked form may never claim admission; the complete-
                    # assessment form is admitted only by the canonical
                    # consumer and still grants nothing beyond that admission.
                    if (observation.completed_no_match
                            and result.get("substantial_hypothesis_admissible") is True):
                        return "learning-preflight-binding-invalid"
                    knowledge_gap = {
                        "selection_basis": "no-relevant-signal",
                        "request_comment_id": observation.request_comment_id,
                    }
            if trusted_head_proof is not None:
                # The autonomous host passes a fresh independently verified
                # current-head aggregate proof, not a worker/PR assertion.
                # This is evidence of an empty CKR6 selection, never a
                # permission to create or publish a CKR5 lesson.
                proof = trusted_head_proof
                if (
                    type(proof) is not AggregateReceipt
                    or proof.repository != outcome.repository
                    or proof.pr_number != outcome.pr_number
                    or proof.issue_number != outcome.issue_number
                    or proof.head_sha != outcome.head_sha
                    or proof.status != "not-needed"
                    or proof.selection != ()
                    or proof.selected_lesson_ids != ()
                    or type(proof.receipt_digest) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", proof.receipt_digest) is None
                    or type(proof.result_digest) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", proof.result_digest) is None
                    or type(proof.producer_run_id) is not str
                    or re.fullmatch(r"[1-9][0-9]{0,19}", proof.producer_run_id) is None
                ):
                    return "learning-pr-head-evidence-invalid"
                if self.read_verified_head is None:
                    return "learning-pr-head-verifier-unavailable"
                try:
                    verified = self.read_verified_head(outcome.pr_number, outcome.head_sha)
                except Exception:
                    return "learning-pr-head-evidence-unavailable"
                if type(verified) is not AggregateReceipt or verified != proof:
                    return "learning-pr-head-evidence-invalid"
                head_gap = {
                    "head_sha": verified.head_sha,
                    "receipt_digest": verified.receipt_digest,
                }
                # Preserve BOTH independently qualified observations; a
                # task-start gap is not contradicted by the later exact-head
                # empty selection. Retain the canonical issue-start marker
                # for the existing publisher's stricter no-match contract.
                if knowledge_gap is None:
                    knowledge_gap = {"selection_basis": "verified-zero-selection", **head_gap}
                else:
                    knowledge_gap = {**knowledge_gap, "pr_head_zero_selection": head_gap}
            repo = f"https://github.com/{outcome.repository}"
            pr = f"{repo}/pull/{outcome.pr_number}"
            issue = f"{repo}/issues/{outcome.issue_number}"
            exact_head = f"{pr}/commits/{outcome.head_sha}"
            # The event identity can be replayed after restart; mutable payload,
            # revision/currentness drift and uncertainty do not get a second key.
            identity = (outcome.repository, outcome.assignment_id, outcome.event_id)
            digest = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
            event_key = f"ckr6-learning-v1:{digest}"
            if exact_head not in outcome.candidate.get("evidence_refs", ()):
                return "learning-head-evidence-missing"
            if outcome.qa_verdict == "fail":
                # Owner contract: stage the reusable finding for review now;
                # activation waits for repair plus passing re-QA. The rule
                # reviewer is not asked (it only accepts passing regression
                # evidence) and candidate assertions such as
                # reusable_rule_proven can never qualify a failed head.
                review = None
                qualified = _failed_qa_held_outcome(outcome, exact_head)
                review_state = None
            else:
                review = self._rule_review(outcome, event_key)
                finding = outcome.candidate
                if type(review) is dict and review.get("state") == "accepted":
                    finding = reviewed_candidate(outcome, review)
                # Route from independently bound identity, never task or worker prose.
                candidate = {**finding, "source_reference": exact_head,
                             "canonical_github_refs": [issue, pr]}
                # Duplicate/novelty review rests on a catalogue read the host trusts, never on what the QA producer
                # asserts about the existing set.
                candidate.pop("existing_lessons", None)
                candidate.pop("existing_set_complete", None)
                qualified = capture_lesson_candidate(candidate, read_trusted_existing=self._trusted_existing)
                review_state = review.get("state") if type(review) is dict else None
            if review_state == "held":
                # Nobody judged it, so it is not "no lesson".
                reason = review.get("reason")
                qualified = {"status": "insufficient-evidence",
                             "reason_codes": [reason if type(reason) is str else "rule-review-held"],
                             "lesson_proposal": None}
            elif outcome.qa_verdict != "fail" and self.review_rule is not None \
                    and review_state != "accepted" \
                    and qualified.get("lesson_proposal") is not None:
                # An installed reviewer that declined, was absent (mode none /
                # no proven evidence), or answered unrecognisably vetoes the
                # standalone candidate: one rule for one proven test, or no
                # lesson. Declined is a judgement of no reusable rule; absent
                # is nobody judged it, so it holds rather than discards.
                if review_state == "declined":
                    qualified = {"status": "non-reusable",
                                 "reason_codes": ["rule-review-declined"],
                                 "lesson_proposal": None}
                else:
                    qualified = {"status": "insufficient-evidence",
                                 "reason_codes": ["rule-review-absent"],
                                 "lesson_proposal": None}
            if self._call_port(
                    "evidence-reader-failed", self.read_verified,
                    metadata.task_id) != outcome:
                return "learning-evidence-changed"
            proposal = qualified.get("lesson_proposal")
            report = {"assignment_id": metadata.task_id, "repository": outcome.repository,
                      "issue_number": outcome.issue_number, "pr_number": outcome.pr_number,
                      "head_sha": outcome.head_sha, "outcome": qualified,
                      "publication_authorized": False, "activation_authorized": False}
            # Only fail records gain fields: replaying a pass event staged
            # before this change must reproduce its record byte for byte.
            if outcome.qa_verdict == "fail":
                report["qa_verdict"] = "fail"
                if outcome.qa_evidence_id is not None:
                    report["qa_evidence_id"] = outcome.qa_evidence_id
            # Informational: a publisher recomputes this label from the outcome.
            report["decision"] = lesson_decision(qualified)
            if type(review) is dict:
                report["rule_review"] = review
            if knowledge_gap is not None:
                report["knowledge_gap"] = knowledge_gap
            if trusted_head_proof is None and self.read_staged is not None:
                # Terminal reconciliation may occur after the PR has merged,
                # when the original current-head proof is no longer live.
                # Reuse only an identical protected staging record for this
                # exact authenticated QA event; never invent new gap evidence.
                previous = self._call_port(
                    "staged-reader-failed", self.read_staged, event_key)
                if previous is not None:
                    if type(previous) is not dict:
                        return "learning-stage-conflict"
                    gap = previous.get("knowledge_gap")
                    # Replaying a QA event must not erase a previously
                    # authenticated task-start no-match record. A missing
                    # observation cannot be reconstructed from a later
                    # PR-head proof or from journal prose.
                    if (type(gap) is dict
                            and gap.get("selection_basis") == "no-relevant-signal"
                            and (knowledge_gap is None
                                 or knowledge_gap.get("selection_basis") != "no-relevant-signal"
                                 or knowledge_gap.get("request_comment_id") != gap.get("request_comment_id"))):
                        return "learning-stage-conflict"
                    if type(gap) is dict:
                        head_gap = (gap if gap.get("selection_basis") == "verified-zero-selection"
                                    else gap.get("pr_head_zero_selection"))
                        if head_gap is not None:
                            if (type(head_gap) is not dict
                                    or head_gap.get("head_sha") != outcome.head_sha
                                    or type(head_gap.get("receipt_digest")) is not str
                                    or re.fullmatch(r"[0-9a-f]{64}", head_gap["receipt_digest"]) is None
                                    or (knowledge_gap is not None
                                        and any(gap.get(k) != v for k, v in knowledge_gap.items()))):
                                return "learning-stage-conflict"
                            replay = {**report, "knowledge_gap": deepcopy(gap)}
                            if previous != replay:
                                return "learning-stage-conflict"
                            report = replay
            if learning_enabled is not None and not self._call_port(
                    "host-state-failed", learning_enabled):
                return "learning-host-disabled"
            staged = self._call_port("stage-failed", self.stage_once, event_key, report)
            if staged is not True and staged is not False:
                return "learning-stage-unconfirmed"
            if staged is False:
                return "learning-event-already-staged"
            return "learning-proposal-staged" if proposal is not None else "learning-outcome-recorded"
        except ReviewUnavailable as exc:
            # Nothing is staged, so a later pass can still review this event.
            # Only a finite kebab-case reason may cross this seam; a bare or
            # provider-text reason becomes the generic finite code.
            reason = exc.args[0] if exc.args else None
            if type(reason) is not str or re.fullmatch(r"[a-z][a-z0-9-]{0,63}", reason) is None:
                reason = "review-unavailable"
            return f"learning-review-unavailable:{reason}"
        except JournalUnavailable as exc:
            # A journal conflict, a corrupt entry and an oversized payload are
            # different operator problems; keep the journal's finite code
            # instead of collapsing them into one indistinguishable status.
            # Only a finite kebab-case code may cross this seam.
            code = exc.args[0] if exc.args else None
            if type(code) is not str or re.fullmatch(r"[a-z][a-z0-9-]{0,63}", code) is None:
                return "learning-handoff-unavailable"
            return f"learning-handoff-unavailable:{code}"
        except _PortUnavailable as exc:
            return f"learning-handoff-unavailable:{exc.code}"
        except Exception:
            return "learning-handoff-unavailable"
