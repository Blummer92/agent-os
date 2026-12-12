"""Independent QA acceptance read port, not a merge/closure or publication grant.

A separately protected QA issuer signs this schema; the coding worker and PR
runner must not receive its key. This module verifies a verdict against original
authorization, the *current* issue criteria bytes and exact PR head. It does
not mint signatures, invoke providers, or confer authority on an action.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import hmac
import json
import re

SCHEMA = "agent-os-task-qa-acceptance-v1"
HEAD = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ALLOWED = frozenset(("pass", "fail", "incomplete"))
_FIELDS = frozenset((
    "schema_version", "assignment_id", "repository", "issue_number", "pr_number",
    "head_sha", "criteria_sha256", "verdict", "qa_workflow_id", "qa_run_id",
    "qa_run_attempt", "qa_job_id",
))
_DOMAIN = b"agent-os-task-qa-acceptance-v1\x00"


def _valid_int(value: object) -> bool:
    return type(value) is int and value > 0


def _issue_digest(body: object) -> str | None:
    if type(body) is not str or len(body.encode("utf-8")) > 262144:
        return None
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class TaskQAAcceptanceReader:
    """Verify signed task QA disposition using independent protected ports.

    Returns None when unverified, or one of pass/fail/incomplete. A verified
    fail/incomplete never upgrades to pass. Caller must separately check the
    authorized operation and cannot treat a pass as permission to merge.
    """

    def __init__(
        self, *, repository: str, qa_key: bytes, workflow_id: int, job_name: str,
        read_record: Callable[[str], object],
        read_authorized_task: Callable[[str], object],
        read_live_pr: Callable[[int], object],
        read_live_issue: Callable[[int], object],
        read_run: Callable[[int], object],
        read_job: Callable[[int], object],
    ) -> None:
        if (type(repository) is not str or not repository
                or type(qa_key) is not bytes or len(qa_key) < 32
                or not _valid_int(workflow_id) or type(job_name) is not str or not job_name
                or not all(callable(p) for p in (
                    read_record, read_authorized_task, read_live_pr,
                    read_live_issue, read_run, read_job,
                ))):
            raise ValueError("task-qa-protected-ports-unconfigured")
        self._repo, self._key, self._workflow, self._job_name = (
            repository, qa_key, workflow_id, job_name
        )
        self._record, self._grant, self._pr, self._issue = (
            read_record, read_authorized_task, read_live_pr, read_live_issue
        )
        self._run, self._job = read_run, read_job

    def __call__(self, assignment_id: str) -> str | None:
        if type(assignment_id) is not str or not 0 < len(assignment_id) <= 256:
            return None
        try:
            signed = self._record(assignment_id)
            if type(signed) is not dict or set(signed) != {"payload", "mac"}:
                return None
            payload, mac = signed["payload"], signed["mac"]
            if (type(payload) is not dict or set(payload) != _FIELDS
                    or type(mac) is not str or not DIGEST.fullmatch(mac)):
                return None
            message = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(message) > 32768 or not hmac.compare_digest(
                hmac.new(self._key, _DOMAIN + message, hashlib.sha256).hexdigest(), mac
            ):
                return None
            issue, pr, sha = payload["issue_number"], payload["pr_number"], payload["head_sha"]
            if (payload["schema_version"] != SCHEMA
                    or payload["assignment_id"] != assignment_id
                    or payload["repository"] != self._repo
                    or not _valid_int(issue) or not _valid_int(pr)
                    or type(sha) is not str or not HEAD.fullmatch(sha)
                    or type(payload["criteria_sha256"]) is not str
                    or not DIGEST.fullmatch(payload["criteria_sha256"])
                    or payload["verdict"] not in ALLOWED
                    or payload["qa_workflow_id"] != self._workflow
                    or not all(_valid_int(payload[k]) for k in (
                        "qa_run_id", "qa_run_attempt", "qa_job_id"
                    ))):
                return None
            grant = self._grant(assignment_id)
            current_pr = self._pr(pr)
            current_issue = self._issue(issue)
            exact_grant = {
                "assignment_id": assignment_id, "repository": self._repo,
                "issue_number": issue, "pr_number": pr, "head_sha": sha,
                "criteria_sha256": payload["criteria_sha256"],
            }
            if (type(grant) is not dict or grant != exact_grant
                    or not isinstance(current_pr, Mapping)
                    or current_pr.get("number") != pr or current_pr.get("state") != "open"
                    or current_pr.get("head_sha") != sha
                    or current_pr.get("linked_issue") != issue
                    or current_pr.get("repository") != self._repo
                    or not isinstance(current_issue, Mapping)
                    or current_issue.get("number") != issue
                    or current_issue.get("repository") != self._repo
                    or _issue_digest(current_issue.get("body")) != payload["criteria_sha256"]):
                return None
            run = self._run(payload["qa_run_id"])
            job = self._job(payload["qa_job_id"])
            if (not isinstance(run, Mapping) or not isinstance(job, Mapping)
                    or run.get("repository", {}).get("full_name") != self._repo
                    or run.get("head_repository", {}).get("full_name") != self._repo
                    or run.get("id") != payload["qa_run_id"]
                    or run.get("workflow_id") != self._workflow
                    or run.get("run_attempt") != payload["qa_run_attempt"]
                    or run.get("head_sha") != sha
                    or run.get("status") != "completed" or run.get("conclusion") != "success"
                    or job.get("id") != payload["qa_job_id"]
                    or job.get("run_id") != payload["qa_run_id"]
                    or job.get("head_sha") != sha
                    or job.get("name") != self._job_name
                    or job.get("status") != "completed" or job.get("conclusion") != "success"):
                return None
            # Recheck all mutable inputs after the provider reads. No release
            # result can survive a changed issue, grant, head, or QA record.
            if (self._record(assignment_id) != signed
                    or self._grant(assignment_id) != grant
                    or self._pr(pr) != current_pr
                    or self._issue(issue) != current_issue):
                return None
            return payload["verdict"]
        except (Exception,):
            return None
