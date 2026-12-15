"""Trusted, read-only CI failure observations for CKR6 repair re-entry.

Uses live GitHub run/job/PR reads. A workflow_run payload may wake this reader
but never supplies an admission or a failed-attempt fact.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any, Mapping

from ..ckr6_github_bridge import GITHUB_REPOSITORY
from .debugging import VerifiedDebuggingFailure
from .github_transport import bind_live_pull_request

_VALIDATION = ".github/workflows/agent-os-validation.yml"
_ACTIONABLE_JOBS = frozenset({
    "Run validation plan", "Run frontend checks", "Run aggregate validation",
})
_ID = re.compile(r"[1-9][0-9]{0,18}\Z")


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

    def _observe(self, metadata: object, pr_number: int, run_id: str) -> VerifiedDebuggingFailure | None:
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
        if (type(run.get("id")) is not int or str(run["id"]) != run_id
                or type(run.get("run_attempt")) is not int or run["run_attempt"] < 1
                or run.get("path") != _VALIDATION
                or run.get("event") != "pull_request"
                or run.get("head_sha") != sha
                or run.get("status") != "completed"
                or run.get("conclusion") != "failure"
                or type(prs) is not list
                or not any(isinstance(pr, Mapping) and pr.get("number") == pr_number for pr in prs)):
            return None
        jobs = self._transport.list_run_jobs(run_id)
        if not jobs:
            return None
        failed: list[str] = []
        for job in jobs:
            if (type(job.get("name")) is not str
                    or job.get("conclusion") not in {"success", "skipped", "failure", "cancelled", None}):
                raise ValueError("ci-job-evidence-invalid")
            if job.get("name") in _ACTIONABLE_JOBS and job.get("conclusion") == "failure":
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
                             and 0 < len(step["name"]) <= 100]
                    if names:
                        detail += " (failed step: " + ", ".join(names[:2]) + ")"
                failed.append(detail[:260])
        # The mutation boundary gate, missing owner request, or a cancelled
        # runner alone does NOT prove a code repair failure.
        if not failed:
            return None
        attempt_id = f"ci-{run_id}-attempt-{run['run_attempt']}"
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
