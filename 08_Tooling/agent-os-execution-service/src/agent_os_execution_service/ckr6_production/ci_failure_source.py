"""Trusted, read-only CI failure observations for CKR6 repair re-entry.

Uses live GitHub run/job/PR reads. A workflow_run payload may wake this reader
but never supplies an admission or a failed-attempt fact.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any, Mapping

from ..ckr6_github_bridge import CKR6_PRODUCER_ACCOUNT_ID, GITHUB_REPOSITORY
from .debugging import VerifiedDebuggingFailure
from .github_transport import bind_live_pull_request

_VALIDATION = ".github/workflows/agent-os-validation.yml"
# The jobs whose failure is a validation failure of the head. Other jobs are
# advisory, and the aggregate gate itself can stay closed for CKR6 alone, so
# neither says the code failed. Reconcile reporting and repair registration
# share this one set: a failure reconcile names must be one prepare-repair
# can register, or the owner is sent to confirm a repair that refuses.
REQUIRED_VALIDATION_JOBS = frozenset({
    "Run validation plan", "Run aggregate validation", "Run frontend checks",
    "Block new production duplication",
})
_ID = re.compile(r"[1-9][0-9]{0,18}\Z")
# Every documented GitHub Actions job conclusion. Only ``failure`` of an
# allowlisted job is actionable code evidence; the others (including a
# runner timeout or cancellation) are accepted and ignored, so one of them
# cannot hide a real failure elsewhere in the same run. Unknown values fail
# closed.
_JOB_CONCLUSIONS = frozenset({
    "success", "failure", "skipped", "cancelled", "timed_out",
    "neutral", "action_required", "stale", None,
})
# Failed step names are provider-controlled free text that reaches the
# repair prompt inside result_summary. Admit only a conservative
# printable-ASCII shape (letters, digits, and the punctuation ordinary
# workflow step names use); anything else -- newlines, control or
# non-ASCII characters, backticks, quotes, shell/markup metacharacters --
# is dropped, never echoed verbatim.
_SAFE_STEP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._\-/:()@+&#']{0,99}\Z")


def hosted_repair_metadata(pr: int, head: str, issue: int):
    """Build the same exact PR/issue binding for either hosted repair entry."""
    from .host import TrustedTaskMetadata

    return TrustedTaskMetadata(
        task_id=f"hosted-writer-pr-{pr}", repository=GITHUB_REPOSITORY,
        linked_issue_numbers=(issue,), task_reference="Confirmed hosted CI repair",
        pr_number=pr, head_sha=head,
    )


@dataclass(frozen=True, slots=True)
class RegisteredCIFailure:
    metadata: object
    pr_number: int
    run_id: str
    failure: VerifiedDebuggingFailure


class TrustedCIFailureSource:
    """Protected task -> current failing CI run; no new selector or retry queue."""

    def __init__(self, transport: Any) -> None:
        self._transport = transport
        self._registered: dict[str, RegisteredCIFailure] = {}
        self._lock = threading.RLock()

    def _observe(self, metadata: object, pr_number: int, run_id: str, *,
                 hosted_attempt: int | None = None) -> VerifiedDebuggingFailure | None:
        if (type(pr_number) is not int or pr_number < 1
                or type(run_id) is not str or not _ID.fullmatch(run_id)):
            raise ValueError("ci-run-identity-invalid")
        metadata.validate()
        if metadata.repository != GITHUB_REPOSITORY or len(metadata.linked_issue_numbers) != 1:
            raise ValueError("ci-task-identity-invalid")
        issue = metadata.linked_issue_numbers[0]
        pull = self._transport.read_pull(pr_number)
        head = pull.get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
        if type(sha) is not str:
            raise ValueError("ci-pr-head-unavailable")
        bind_live_pull_request(
            pull, repository=metadata.repository, pr_number=pr_number,
            head_sha=sha, issue_number=issue,
        )
        run = self._transport.read_workflow_run(run_id)
        prs = run.get("pull_requests")
        event = run.get("event")
        if event == "pull_request":
            bound = (run.get("head_sha") == sha and type(prs) is list
                     and any(isinstance(pr, Mapping) and pr.get("number") == pr_number for pr in prs))
        else:
            # The existing hosted publisher dispatches Validation using trusted
            # main code. Its Actions SHA is main, not the candidate. Only the
            # workflow's authoritative status binds the dispatched attempt to
            # the actual tested head; dispatch metadata alone cannot do so.
            bound = (event == "workflow_dispatch" and hosted_attempt is not None
                     and run.get("head_branch") == "main"
                     and run.get("display_title") ==
                     f"agent-os-hosted-validation:{pr_number}:{sha}")
        if hosted_attempt is not None and (
            run.get("run_attempt") != hosted_attempt
            or not self._hosted_status_is_current(sha, run_id, hosted_attempt)
        ):
            return None
        if (not bound or type(run.get("id")) is not int or str(run["id"]) != run_id
                or type(run.get("run_attempt")) is not int or run["run_attempt"] < 1
                or run.get("path") != _VALIDATION
                or run.get("status") != "completed"
                or run.get("conclusion") != "failure"):
            return None
        attempt = run["run_attempt"]
        jobs = self._transport.list_run_jobs(run_id, attempt=attempt)
        if not jobs:
            return None
        failed: list[str] = []
        for job in jobs:
            if (not isinstance(job, Mapping)
                    or type(job.get("name")) is not str
                    or job.get("run_attempt", attempt) != attempt
                    or job.get("conclusion") not in _JOB_CONCLUSIONS):
                raise ValueError("ci-job-evidence-invalid")
            if job.get("name") in REQUIRED_VALIDATION_JOBS and job.get("conclusion") == "failure":
                # The completed job's *step names* are minimal provider
                # evidence for selecting lessons before detailed log review.
                # Do not execute PR code, trust an artifact, or ingest logs.
                detail = job["name"]
                steps = job.get("steps")
                if type(steps) is list:
                    names = [step.get("name") for step in steps
                             if isinstance(step, Mapping)
                             and step.get("conclusion") == "failure"
                             and type(step.get("name")) is str
                             and _SAFE_STEP_NAME.fullmatch(step["name"])]
                    if names:
                        detail += " (failed step: " + ", ".join(names[:2]) + ")"
                # Job names are allowlisted and at most two 100-character
                # step names are admitted; the detail is always below 260.
                failed.append(detail)
        # The mutation boundary gate, missing owner request, or a cancelled
        # or timed-out runner alone does NOT prove a code repair failure.
        if not failed:
            return None
        # Final re-read: a rerun or head move during the jobs read refuses
        # the evidence instead of recording it under the stale attempt.
        current = self._transport.read_workflow_run(run_id)
        if (current.get("id") != run["id"]
                or current.get("run_attempt") != attempt
                or current.get("head_sha") != run.get("head_sha")
                or current.get("head_branch") != run.get("head_branch")
                or current.get("display_title") != run.get("display_title")
                or current.get("path") != _VALIDATION
                or current.get("event") != event
                or current.get("status") != "completed"
                or current.get("conclusion") != "failure"
                or (hosted_attempt is not None and not
                    self._hosted_status_is_current(sha, run_id, hosted_attempt))):
            return None
        attempt_id = f"ci-{run_id}-attempt-{attempt}"
        failure = VerifiedDebuggingFailure(
            task_id=metadata.task_id, repository=metadata.repository,
            issue_number=issue, task_reference=metadata.task_reference,
            pr_number=pr_number, head_sha=sha, attempt_id=attempt_id,
            failed_hypothesis="The current PR implementation passes validation",
            result_summary="Validation run " + run_id + " failed: " + ", ".join(sorted(set(failed))),
            repair_context="ci-diagnosis", hints=dict(metadata.hints),
        )
        failure.validate()
        return failure

    def _hosted_status_is_current(self, head: str, run_id: str, attempt: int) -> bool:
        rows = self._transport.read_json(
            f"/repos/{GITHUB_REPOSITORY}/commits/{head}/statuses", {"per_page": "100"})
        if type(rows) is not list or any(not isinstance(row, Mapping) for row in rows):
            return False
        # GitHub's commit-status endpoint orders newest first. Do not look
        # past a newer matching pending/success status to accept old failure.
        status = next((row for row in rows
                       if row.get("context") == "agent-os/authoritative-aggregate"), None)
        if status is None:
            return False
        actor = status.get("creator")
        return (isinstance(actor, Mapping) and actor.get("id") == CKR6_PRODUCER_ACCOUNT_ID
                and actor.get("login") == "github-actions[bot]"
                and status.get("state") == "failure"
                and status.get("target_url") ==
                f"https://github.com/{GITHUB_REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}")

    def read_hosted_failure(self, metadata: object, pr_number: int,
                            attempt_id: str) -> VerifiedDebuggingFailure | None:
        """Re-read the current hosted Validation failure, never cached job data."""
        parts = re.fullmatch(r"ci-([1-9][0-9]{0,18})-attempt-([1-9][0-9]{0,8})", attempt_id)
        if parts is None:
            return None
        run, attempt = parts.groups()
        return self._observe(metadata, pr_number, run, hosted_attempt=int(attempt))

    def register(self, metadata: object, pr_number: int, run_id: str) -> VerifiedDebuggingFailure | None:
        observed = self._observe(metadata, pr_number, run_id)
        if observed is None:
            return None
        with self._lock:
            prior = self._registered.get(observed.attempt_id)
            current = RegisteredCIFailure(metadata, pr_number, run_id, observed)
            if prior is not None and prior != current:
                raise ValueError("ci-attempt-rebinding-refused")
            self._registered[observed.attempt_id] = current
        return observed

    def read_verified_failed_attempt(self, attempt_id: str) -> VerifiedDebuggingFailure | None:
        with self._lock:
            registered = self._registered.get(attempt_id)
        if registered is None:
            return None
        try:
            current = self._observe(registered.metadata, registered.pr_number, registered.run_id)
            return current if current == registered.failure else None
        except Exception:
            return None


    def bind_publisher_reader(self, service: object, *, pr_number: int,
                              task_metadata: object):
        """Reconstruct CI failure evidence in a separate protected publisher.

        Unlike `read_verified_failed_attempt`, this read does not depend on
        process-local `register()` state. It takes its identity from the
        *current protected owner assignment*, reuses the canonical newest
        validation-run selector and independently re-reads GitHub's PR, run
        and jobs for every call (including each Git CAS admission check).

        The owner-installed publisher must construct its own read-only
        GitHub transport and service from protected credentials. Supplying a
        proof, worker result or cached event cannot authorize this reader.
        """
        from .autonomous_service import Ckr6AutonomyService, VALIDATION_WORKFLOW_FILE
        from .host import TrustedTaskMetadata

        if (type(service) is not Ckr6AutonomyService
                or type(pr_number) is not int or pr_number < 1
                or type(task_metadata) is not TrustedTaskMetadata
                or service._transport is not self._transport):
            raise TypeError("ckr6-ci-publisher-reader-untrusted")

        try:
            task_metadata.validate()
        except Exception:
            raise TypeError("ckr6-ci-publisher-task-metadata-invalid") from None

        def read(attempt_id: str) -> VerifiedDebuggingFailure | None:
            if type(attempt_id) is not str:
                return None
            identity = re.fullmatch(
                r"ci-([1-9][0-9]{0,18})-attempt-([1-9][0-9]*)", attempt_id
            )
            if identity is None:
                return None
            run_id, attempt_number = identity.groups()
            try:
                # A new process has no shared registration dictionary. The
                # existing protected service must verify the original owner
                # approval against the live head before returning evidence.
                metadata = service.assignment(GITHUB_REPOSITORY, pr_number)
                metadata.validate()
                if (metadata.pr_number != pr_number
                        or metadata.task_id != task_metadata.task_id
                        or metadata.repository != task_metadata.repository
                        or metadata.linked_issue_numbers != task_metadata.linked_issue_numbers):
                    return None
                pull = self._transport.read_pull(pr_number)
                head = pull["head"]["sha"]
                _proof, approved = service.verify_coding_head(pr_number, head)
                if (approved.task_id != task_metadata.task_id
                        or approved.repository != task_metadata.repository
                        or approved.issue_number != task_metadata.linked_issue_numbers[0]
                        or approved.pr_number != pr_number):
                    return None
                latest = service._latest_run(pull, VALIDATION_WORKFLOW_FILE)
                if (not isinstance(latest, Mapping)
                        or type(latest.get("id")) is not int
                        or str(latest["id"]) != run_id
                        or type(latest.get("run_attempt")) is not int
                        or str(latest["run_attempt"]) != attempt_number
                        or latest.get("head_sha") != head):
                    return None
                observed = self._observe(task_metadata, pr_number, run_id)
                return observed if observed is not None and observed.attempt_id == attempt_id else None
            except Exception:
                # Authentication failures, truncated run inventory, revoked
                # approval and uncertain GitHub reads all refuse publication.
                return None

        return read
