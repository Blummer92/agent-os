"""Route-neutral post-coding completion for ONE owner-approved CKR6 assignment.

Stateless composition of existing producers and consumers only:

* the original settled Scheduler task (``require_completed_coding_task``);
* GitHub's own compare of the claimed start head and the published head;
* the authenticated independent-QA reader (``AuthenticatedQAOutcomeReader``);
* the trusted learning intake (``TrustedCoderHost.after_verified_qa``);
* the protected approval store's ``retire`` (terminal targets leave the sweep).

It never merges, closes an issue, posts a comment, writes a status, creates a
task, dispatches a worker or publishes a lesson. Governed merge and issue
closure stay in the session lifecycle with their own authorization and taps.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import Any, Callable, Mapping

from ..ckr6_scheduler_dispatch import SCHEDULER_CLAIM_KEYS
from .learning import VerifiedEngineeringOutcome
from .autonomous_aggregate import AggregateReceipt

TERMINAL_SCHEMA = "ckr6-assignment-terminal-v1"
_MAX_COMPARE_FILES = 300
_SHA = re.compile(r"[0-9a-f]{40}")
# Every status the trusted host returns once the event is durably in the CKR5
# journal. Publication is a separate process and never gates closure.
_STAGED_LEARNING = frozenset({
    "learning-proposal-staged", "learning-outcome-recorded", "learning-event-already-staged",
})


def verify_task_qa_outcome(
    metadata: Any, *, task_id: str, pr: int, head: str,
    read_verified_qa: Callable[[str], Any],
    read_current_pr_head: Callable[[int], str],
) -> tuple[str | None, VerifiedEngineeringOutcome | None]:
    """Independently re-read authenticated QA for one task, PR and exact head.

    Returns ``(None, outcome)`` only for a stable, bound outcome; otherwise a
    reason status and ``None``. Reader exceptions propagate to the caller.
    """
    if read_current_pr_head(pr) != head:
        return "learning-qa-head-stale", None
    outcome = read_verified_qa(task_id)
    if outcome is None:
        return "learning-qa-evidence-unavailable", None
    if (type(outcome) is not VerifiedEngineeringOutcome
            or outcome.assignment_id != task_id
            or outcome.repository != metadata.repository
            or outcome.issue_number != metadata.linked_issue_numbers[0]
            or outcome.pr_number != pr or outcome.head_sha != head
            or type(outcome.event_id) is not str or not outcome.event_id
            or type(outcome.candidate) is not dict):
        return "learning-qa-evidence-binding-invalid", None
    # Both properties come from the authenticated v2 independent-QA record.
    # A legacy verdict-less outcome must not get through.
    if type(outcome.qa_verdict) is not str or outcome.qa_verdict not in ("pass", "fail"):
        return "qa-verdict-missing", None
    if (type(outcome.qa_evidence_id) is not str
            or not outcome.qa_evidence_id.strip() or len(outcome.qa_evidence_id) > 256):
        return "learning-qa-evidence-binding-invalid", None
    exact_ref = f"https://github.com/{metadata.repository}/pull/{pr}/commits/{head}"
    if exact_ref not in outcome.candidate.get("evidence_refs", ()):
        return "learning-qa-head-evidence-missing", None
    if read_verified_qa(task_id) != outcome or read_current_pr_head(pr) != head:
        return "learning-qa-evidence-changed", None
    return None, outcome


@dataclass(frozen=True, slots=True)
class CompletionStep:
    """One derived completion state; ``terminal`` is set only when retirable."""

    state: str
    head_sha: str | None = None
    reason: str | None = None
    terminal: Mapping[str, Any] | None = None


def terminal_id(repository: str, pr_number: int, merge_commit: str) -> str:
    """Stable identity so at-least-once audit lines and retirement dedupe."""
    body = json.dumps([TERMINAL_SCHEMA, repository, pr_number, merge_commit],
                      separators=(",", ":")).encode("ascii")
    return hashlib.sha256(body).hexdigest()


class AssignmentCompletion:
    """Host-installed completion ports bound to ONE original Scheduler claim."""

    def __init__(self, *, scheduler_repository: Any, scheduler_claim: dict,
                 task_metadata: Any, trusted_coder_host: Any,
                 read_verified_qa: Callable[[str], Any], transport: Any,
                 audit_log: Any,
                 verify_published_output: Callable[[str], bool] | None = None) -> None:
        from .host import TrustedTaskMetadata

        if (type(scheduler_claim) is not dict or set(scheduler_claim) != SCHEDULER_CLAIM_KEYS
                or type(task_metadata) is not TrustedTaskMetadata
                or not callable(read_verified_qa)
                or not callable(getattr(trusted_coder_host, "after_verified_qa", None))
                or not callable(getattr(audit_log, "write", None))
                or (verify_published_output is not None
                    and not callable(verify_published_output))):
            raise ValueError("ckr6-completion-bindings-invalid")
        task_metadata.validate()
        if (task_metadata.task_id != scheduler_claim["task_id"]
                or task_metadata.repository != scheduler_claim["repository"]
                or task_metadata.linked_issue_numbers != (scheduler_claim["issue_number"],)):
            raise ValueError("ckr6-completion-bindings-invalid")
        self._repository = scheduler_repository
        self._claim = dict(scheduler_claim)
        # The Scheduler task ID identifies the durable coding claim. Independent
        # QA and the learning journal use the original owner assignment ID.
        self._metadata = replace(task_metadata, task_id=scheduler_claim["assignment_id"])
        self._metadata.validate()
        self._host = trusted_coder_host
        self._read_qa = read_verified_qa
        self._transport = transport
        self._audit = audit_log
        self._verify_published_output = verify_published_output

    # ------------------------------------------------------------------ shared
    def _owns(self, assignment: Any) -> bool:
        claim = self._claim
        return (getattr(assignment, "task_id", None) == claim["assignment_id"]
                and getattr(assignment, "repository", None) == claim["repository"]
                and getattr(assignment, "pr_number", None) == claim["pr_number"]
                and getattr(assignment, "linked_issue_numbers", None) == (claim["issue_number"],))

    def _completed_task(self) -> Any:
        from ..ckr6_scheduler_dispatch import require_completed_coding_task

        return require_completed_coding_task(self._repository, self._claim)

    def _head(self, pr: int) -> str:
        return self._transport.read_pull(pr)["head"]["sha"]

    def _verified_qa(self, head: str) -> tuple[str | None, VerifiedEngineeringOutcome | None]:
        status, outcome = verify_task_qa_outcome(
            self._metadata, task_id=self._claim["assignment_id"], pr=self._claim["pr_number"],
            head=head, read_verified_qa=self._read_qa, read_current_pr_head=self._head)
        return status, outcome

    def _attributed(self, task: Any, published_head: str) -> bool:
        """GitHub must show exactly the worker's verified output on the claim head."""
        result = task.payload["result"]
        files = result.get("coding_worker_files_changed")
        base = result.get("coding_worker_base_sha")
        result_sha = result.get("coding_worker_result_sha")
        start = self._claim["head_sha"]
        if (type(files) is not list or not files
                or any(type(value) is not str or _SHA.fullmatch(value) is None
                       for value in (base, published_head, start))
                or published_head == start):
            return False
        # File-name equality does not prove that the worker produced the
        # published commit. A worker without Git access cannot know the commit,
        # so an installed host check decides by recorded content instead of any
        # SHA the worker reports. Without one, a missing SHA is unattributed.
        if self._verify_published_output is not None:
            if self._verify_published_output(published_head) is not True:
                return False
        elif result_sha != published_head:
            return False
        lineage = self._transport.read_base_comparison(base, start)
        if lineage.get("status") not in ("ahead", "identical"):
            return False
        delta = self._transport.read_base_comparison(start, published_head)
        changed = delta.get("files")
        if (delta.get("status") != "ahead"
                or (delta.get("merge_base_commit") or {}).get("sha") != start
                or type(changed) is not list or len(changed) >= _MAX_COMPARE_FILES
                or any(type(item) is not dict or item.get("status") == "renamed"
                       for item in changed)):
            return False
        return sorted(item.get("filename") for item in changed) == sorted(files)

    # ------------------------------------------------------------------ stages
    def after_coding(self, assignment: Any, proof: Any) -> CompletionStep | None:
        """Continue a COMPLETED coding stage; None leaves the existing path in charge."""
        if not self._owns(assignment) or getattr(proof, "pr_number", None) != self._claim["pr_number"]:
            return None
        task = self._completed_task()
        if task is None:
            return None
        head = proof.head_sha
        if head == self._claim["head_sha"]:
            return CompletionStep("coding-output-unpublished", head)
        if not self._attributed(task, head):
            return CompletionStep("coding-output-unattributed", head)
        status, outcome = self._verified_qa(head)
        if outcome is None:
            return CompletionStep("qa-pending", head, status)
        # Only the protected CKR6 service can supply this independently
        # authenticated current-head proof. Older test/dedicated QA callers
        # may not supply one; never infer a no-match from their absence.
        if type(proof) is AggregateReceipt and proof.status == "not-needed":
            learning = self._host.after_verified_qa(
                self._metadata, expected_outcome=outcome, trusted_head_proof=proof)
        else:
            learning = self._host.after_verified_qa(self._metadata, expected_outcome=outcome)
        if outcome.qa_verdict == "pass":
            # CKR5's existing reviewed disposition (new, revise, link,
            # no-lesson, or hold) must be durably staged before reporting
            # merge handoff. A missing intake/QA binding is NOT "no lesson
            # warranted"; reconcile against the same verified QA event.
            if learning not in _STAGED_LEARNING:
                return CompletionStep("learning-pending", head, learning)
            return CompletionStep("awaiting-governed-merge", head, learning)
        # A failed independently authenticated QA verdict requires repair
        # even if the separate learning disposition is still pending.
        return CompletionStep("repair-task-approval-required", head, learning)

    def terminal(self, assignment: Any, pull: Mapping[str, Any]) -> CompletionStep | None:
        """Derive the terminal record from canonical post-merge facts only."""
        if not self._owns(assignment) or pull.get("number") != self._claim["pr_number"]:
            return None
        head = (pull.get("head") or {}).get("sha")
        if pull.get("state") == "open":
            return None
        if pull.get("merged") is not True:
            return CompletionStep("pr-closed-unmerged", head)
        merge_commit = pull.get("merge_commit_sha")
        if (pull.get("state") != "closed"
                or (pull.get("base") or {}).get("ref") != "main"
                or type(merge_commit) is not str
                or _SHA.fullmatch(merge_commit) is None
                or type(head) is not str
                or _SHA.fullmatch(head) is None):
            return CompletionStep("merged-evidence-invalid", head)
        task = self._completed_task()
        if task is None:
            return CompletionStep("merged-coding-unsettled", head)
        # The terminal route runs before after_coding for already-closed PRs.
        # It must independently prove that this exact merged head is the
        # settled worker's output, not merely a head with passing QA.
        if not self._attributed(task, head):
            return CompletionStep("merged-coding-unattributed", head)
        status, outcome = self._verified_qa(head)
        if outcome is None:
            return CompletionStep("merged-qa-unverified", head, status)
        if outcome.qa_verdict != "pass":
            # Stage the failed-QA finding for review even on the terminal
            # route (after_coding may never have run for this head). The
            # intake holds it activation-blocked until repair plus passing
            # re-QA; retirement still refuses a merged fail.
            learning = self._host.after_verified_qa(self._metadata, expected_outcome=outcome)
            return CompletionStep("merged-qa-not-passed", head, learning)
        learning = self._host.after_verified_qa(self._metadata, expected_outcome=outcome)
        if learning not in _STAGED_LEARNING:
            return CompletionStep("learning-pending", head, learning)
        issue_number = self._claim["issue_number"]
        issue = self._transport.read_issue(issue_number)
        if issue.get("number") != issue_number or "pull_request" in issue:
            return CompletionStep("merged-evidence-invalid", head)
        if issue.get("state") != "closed":
            return CompletionStep("merged-closure-pending", head)
        reason = issue.get("state_reason")
        outcome_state = ("terminal-completed" if reason == "completed"
                         else f"terminal-closed-{reason if type(reason) is str and reason else 'unspecified'}")
        record = {
            "event": "ckr6-assignment-terminal",
            "schema": TERMINAL_SCHEMA,
            "terminal_id": terminal_id(self._claim["repository"], self._claim["pr_number"], merge_commit),
            "assignment_id": self._claim["assignment_id"],
            "repository": self._claim["repository"],
            "issue_number": issue_number,
            "pr_number": self._claim["pr_number"],
            "merged_head": head,
            "merge_commit": merge_commit,
            "issue_state": "closed",
            "state_reason": reason if type(reason) is str else None,
            "qa_evidence_id": outcome.qa_evidence_id,
            "learning_status": learning,
            "outcome": outcome_state,
        }
        # At-least-once and deduplicated by terminal_id; retirement follows.
        self._audit.write(record)
        return CompletionStep(outcome_state, head, None, record)


__all__ = [
    "AssignmentCompletion", "CompletionStep", "TERMINAL_SCHEMA",
    "terminal_id", "verify_task_qa_outcome",
]
