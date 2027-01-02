"""Fail-closed protected reader for independently signed QA outcome evidence.

This is a host-side verification adapter, not a QA executor, authorization
grant, publisher, or deployment. An independent QA service (not a coding
worker) must own the signing secret, persist the original signed record, and
expose a separate protected GitHub run/job readback port. The reader also
re-qualifies workflow-dispatch provenance at read time through a required
veto-only port, so a previously signed record cannot outlive its trusted
workflow source.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
import hashlib
import hmac
import json
import re
from typing import Any

from .learning import VerifiedEngineeringOutcome


_SCHEMA = "agent-os-independent-qa-v2"
_VERDICTS = frozenset({"pass", "fail"})
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAC = re.compile(r"[0-9a-f]{64}\Z")
_EVENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_MAX_BYTES = 32 * 1024
_FIELDS = frozenset({
    "schema_version", "assignment_id", "repository", "issue_number",
    "pr_number", "head_sha", "event_id", "qa_workflow_id", "qa_run_id",
    "qa_run_attempt", "qa_job_id", "candidate", "verdict",
})


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _text(value: object, maximum: int = 256) -> bool:
    return type(value) is str and 0 < len(value) <= maximum and bool(value.strip())


def _raw_github_run_matches(
    run: object, *, run_id: int, workflow_id: int, attempt: int,
    head_sha: str, repository: str,
) -> bool:
    """Validate GitHub Actions REST objects, not simplified test-only strings."""
    if not isinstance(run, Mapping):
        return False
    origin = run.get("repository")
    source = run.get("head_repository")
    return (
        isinstance(origin, Mapping) and origin.get("full_name") == repository
        and isinstance(source, Mapping) and source.get("full_name") == repository
        and type(run.get("id")) is int and run["id"] == run_id
        and type(run.get("workflow_id")) is int and run["workflow_id"] == workflow_id
        and type(run.get("run_attempt")) is int and run["run_attempt"] == attempt
        and run.get("head_sha") == head_sha
        and run.get("status") == "completed" and run.get("conclusion") == "success"
    )


def _raw_github_job_matches(
    job: object, *, job_id: int, run_id: int, head_sha: str, job_name: str,
) -> bool:
    """A success at another job/run/head is not independent QA evidence."""
    return (
        isinstance(job, Mapping)
        and type(job.get("id")) is int and job["id"] == job_id
        and type(job.get("run_id")) is int and job["run_id"] == run_id
        and job.get("head_sha") == head_sha
        and job.get("name") == job_name
        and job.get("status") == "completed" and job.get("conclusion") == "success"
    )


def _original_issue_binding(
    task_id: str, repository: str, issue: int, pr: int, head: str,
    read_authorized_task: Callable[[str], object],
    read_live_linked_issue: Callable[[int], object],
) -> bool:
    """Two separate trusted ports must corroborate the independent QA issue."""
    authorized = read_authorized_task(task_id)
    return (
        type(authorized) is dict
        and set(authorized) == {
            "assignment_id", "repository", "issue_number", "pr_number", "head_sha",
        }
        and authorized == {
            "assignment_id": task_id, "repository": repository,
            "issue_number": issue, "pr_number": pr, "head_sha": head,
        }
        and type(read_live_linked_issue(pr)) is int
        and read_live_linked_issue(pr) == issue
    )


def _qualified_dispatch_run_matches(
    result: object, *, run_id: int, workflow_id: int, attempt: int,
    head_sha: str,
) -> bool:
    """Bind the veto-only provenance port's answer to the signed payload.

    The port (production: ``qualified_dispatch_run``) returns the real run
    dict or raises. Anything else -- ``None``, ``True``, or a run bound to a
    different workflow/attempt/head/event -- vetoes the outcome. The port
    supplies no verdict, candidate, or outcome of its own.
    """
    return (
        type(result) is dict
        and type(result.get("id")) is int and result["id"] == run_id
        and type(result.get("workflow_id")) is int
        and result["workflow_id"] == workflow_id
        and type(result.get("run_attempt")) is int
        and result["run_attempt"] == attempt
        and result.get("head_sha") == head_sha
        and result.get("event") == "workflow_dispatch"
        and result.get("status") == "completed"
        and result.get("conclusion") == "success"
    )


class AuthenticatedQAOutcomeReader:
    """A trusted-host read port verifying independent QA evidence at the live PR head.

    The record reader, live GitHub readbacks, and secret are installed outside
    the PR checkout by the protected host. None may come from a task payload,
    coding-worker result, or GitHub comment. HMAC authenticates the separate QA
    issuer, while run/job readbacks establish its exact successful workflow.
    Signature verification alone does not prove the PR-selected workflow file
    was trusted, so the required ``read_qualified_dispatch_run`` port
    re-qualifies dispatch provenance twice per read, bound to identifiers
    from the MAC-verified payload; it can only veto, never mint an outcome.
    """

    def __init__(
        self, *,
        read_signed_record: Callable[[str], object],
        read_run: Callable[[int], object],
        read_job: Callable[[int], object],
        read_current_head: Callable[[int], str],
        read_authorized_task: Callable[[str], object],
        read_live_linked_issue: Callable[[int], object],
        read_qualified_dispatch_run: Callable[..., object],
        qa_key: bytes,
        trusted_workflow_id: int,
        trusted_job_name: str,
        expected_repository: str,
    ) -> None:
        if (not all(callable(x) for x in
                    (read_signed_record, read_run, read_job, read_current_head,
                     read_authorized_task, read_live_linked_issue,
                     read_qualified_dispatch_run))
                or type(qa_key) is not bytes or len(qa_key) < 32
                or not _positive(trusted_workflow_id)
                or not _text(trusted_job_name)
                or not _text(expected_repository)):
            raise ValueError("independent-qa-source-unconfigured")
        self._record = read_signed_record
        self._run = read_run
        self._job = read_job
        self._head = read_current_head
        self._authorized = read_authorized_task
        self._linked_issue = read_live_linked_issue
        self._qualified_run = read_qualified_dispatch_run
        self._key = qa_key
        self._workflow_id = trusted_workflow_id
        self._job_name = trusted_job_name
        self._repository = expected_repository

    def __call__(self, task_id: str) -> VerifiedEngineeringOutcome | None:
        """Return only independently authenticated evidence; never a guessed pass."""
        if not _text(task_id):
            return None
        try:
            signed = self._record(task_id)
            if (type(signed) is not dict or set(signed) != {"payload", "mac"}
                    or type(signed["payload"]) is not dict
                    or set(signed["payload"]) not in (_FIELDS, _FIELDS | {"repair_findings"})
                    or type(signed["mac"]) is not str
                    or _MAC.fullmatch(signed["mac"]) is None):
                return None
            payload = signed["payload"]
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            if len(encoded) > _MAX_BYTES:
                return None
            expected_mac = hmac.new(self._key, encoded, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signed["mac"], expected_mac):
                return None
            if (payload["schema_version"] != _SCHEMA
                    or payload["assignment_id"] != task_id
                    or payload["repository"] != self._repository
                    or not _positive(payload["issue_number"])
                    or not _positive(payload["pr_number"])
                    or type(payload["head_sha"]) is not str
                    or _SHA.fullmatch(payload["head_sha"]) is None
                    or type(payload["event_id"]) is not str
                    or _EVENT.fullmatch(payload["event_id"]) is None
                    or payload["qa_workflow_id"] != self._workflow_id
                    or not all(_positive(payload[k]) for k in (
                        "qa_run_id", "qa_run_attempt", "qa_job_id"))
                    or type(payload["candidate"]) is not dict
                    or type(payload["verdict"]) is not str
                    or payload["verdict"] not in _VERDICTS):
                return None
            ref = (f"https://github.com/{self._repository}/pull/"
                   f"{payload['pr_number']}/commits/{payload['head_sha']}")
            if (type(payload["candidate"].get("evidence_refs")) is not list
                    or ref not in payload["candidate"]["evidence_refs"]):
                return None
            # Detach the MAC-verified record before further external reads:
            # a cached/aliased record mutated during provenance checks must
            # be caught by the final recheck, never silently adopted.
            verified = deepcopy(signed)
            payload = verified["payload"]
            if self._head(payload["pr_number"]) != payload["head_sha"]:
                return None
            if not _original_issue_binding(
                task_id, self._repository, payload["issue_number"],
                payload["pr_number"], payload["head_sha"],
                self._authorized, self._linked_issue,
            ):
                return None
            if not self._dispatch_provenance_matches(payload):
                return None
            run = self._run(payload["qa_run_id"])
            job = self._job(payload["qa_job_id"])
            if not _raw_github_run_matches(
                    run, run_id=payload["qa_run_id"],
                    workflow_id=self._workflow_id, attempt=payload["qa_run_attempt"],
                    head_sha=payload["head_sha"], repository=self._repository,
            ) or not _raw_github_job_matches(
                    job, job_id=payload["qa_job_id"],
                    run_id=payload["qa_run_id"], head_sha=payload["head_sha"],
                    job_name=self._job_name,
            ):
                return None
            if not self._dispatch_provenance_matches(payload):
                return None
            # Recheck currentness and immutable record before returning evidence
            # to the intake, which re-reads it again before durable staging.
            if (self._head(payload["pr_number"]) != payload["head_sha"]
                    or not _original_issue_binding(
                        task_id, self._repository, payload["issue_number"],
                        payload["pr_number"], payload["head_sha"],
                        self._authorized, self._linked_issue,
                    )
                    or self._record(task_id) != verified):
                return None
            return VerifiedEngineeringOutcome(
                assignment_id=task_id, repository=self._repository,
                issue_number=payload["issue_number"], pr_number=payload["pr_number"],
                head_sha=payload["head_sha"], event_id=payload["event_id"],
                candidate=deepcopy(payload["candidate"]),
                repair_findings=deepcopy(payload.get("repair_findings")),
                qa_verdict=payload["verdict"],
                qa_evidence_id=(f"qa-run:{payload['qa_run_id']}."
                                f"{payload['qa_run_attempt']}:{payload['qa_job_id']}"),
            )
        except (Exception,):
            # Including readback failures and malformed provider data. No
            # worker-controlled detail is allowed across the learning seam.
            return None

    def _dispatch_provenance_matches(self, payload: dict) -> bool:
        """Veto-only provenance re-qualification bound to the signed payload."""
        result = self._qualified_run(
            run_id=payload["qa_run_id"], pr_number=payload["pr_number"],
            head_sha=payload["head_sha"])
        return _qualified_dispatch_run_matches(
            result, run_id=payload["qa_run_id"],
            workflow_id=self._workflow_id, attempt=payload["qa_run_attempt"],
            head_sha=payload["head_sha"])


def sign_independent_qa_result(
    *,
    task_id: str,
    repository: str,
    issue_number: int,
    pr_number: int,
    head_sha: str,
    event_id: str,
    candidate: dict,
    qa_run_id: int,
    qa_run_attempt: int,
    qa_job_id: int,
    trusted_workflow_id: int,
    trusted_job_name: str,
    read_run: Callable[[int], object],
    read_job: Callable[[int], object],
    read_current_head: Callable[[int], str],
    read_independent_assessment: Callable[[str], object],
    read_authorized_task: Callable[[str], object],
    read_live_linked_issue: Callable[[int], object],
    signing_key: bytes,
) -> dict[str, object]:
    """Issue a sealed record only after the separate QA producer independently
    validates its own assessment and completed exact-head CI run.

    The entire function must execute in the credential-isolated QA service,
    never in a coding worker, candidate checkout or PR-triggered untrusted job.
    The caller persists the signed record in the protected durable store.
    """
    if (not all(callable(x) for x in (
            read_run, read_job, read_current_head, read_independent_assessment,
            read_authorized_task, read_live_linked_issue,
    ))
            or type(signing_key) is not bytes or len(signing_key) < 32
            or not _text(task_id) or not _text(repository)
            or not _positive(issue_number) or not _positive(pr_number)
            or type(head_sha) is not str or _SHA.fullmatch(head_sha) is None
            or type(event_id) is not str or _EVENT.fullmatch(event_id) is None
            or type(candidate) is not dict
            or not all(_positive(x) for x in (
                qa_run_id, qa_run_attempt, qa_job_id, trusted_workflow_id))
            or not _text(trusted_job_name)):
        raise ValueError("independent-qa-producer-input-invalid")
    ref = f"https://github.com/{repository}/pull/{pr_number}/commits/{head_sha}"
    if type(candidate.get("evidence_refs")) is not list or ref not in candidate["evidence_refs"]:
        raise ValueError("independent-qa-head-evidence-missing")
    try:
        run = read_run(qa_run_id)
        job = read_job(qa_job_id)
        assessment = read_independent_assessment(task_id)
        if (type(assessment) is not dict
                or set(assessment) - {"repair_findings"} != {
                    "assignment_id", "repository", "issue_number", "pr_number", "head_sha",
                    "qa_run_id", "qa_job_id", "finding_candidate", "qualified",
                    "verdict",
                }
                or assessment.get("assignment_id") != task_id
                or assessment.get("repository") != repository
                or type(assessment.get("issue_number")) is not int
                or assessment.get("issue_number") != issue_number
                or assessment.get("pr_number") != pr_number
                or assessment.get("head_sha") != head_sha
                or assessment.get("qa_run_id") != qa_run_id
                or assessment.get("qa_job_id") != qa_job_id
                or assessment.get("qualified") is not True
                or type(assessment.get("verdict")) is not str
                or assessment.get("verdict") not in _VERDICTS
                or ("repair_findings" in assessment
                    and (assessment["verdict"] != "fail" or type(assessment["repair_findings"]) is not list))
                or assessment.get("finding_candidate") != candidate
                or not _raw_github_run_matches(
                    run, run_id=qa_run_id, workflow_id=trusted_workflow_id,
                    attempt=qa_run_attempt, head_sha=head_sha, repository=repository,
                )
                or not _raw_github_job_matches(
                    job, job_id=qa_job_id, run_id=qa_run_id,
                    head_sha=head_sha, job_name=trusted_job_name,
                )
                or read_current_head(pr_number) != head_sha
                or not _original_issue_binding(
                    task_id, repository, issue_number, pr_number, head_sha,
                    read_authorized_task, read_live_linked_issue,
                )):
            raise ValueError("independent-qa-producer-evidence-unverified")
        payload = {
            "schema_version": _SCHEMA,
            "assignment_id": task_id,
            "repository": repository,
            "issue_number": issue_number,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "event_id": event_id,
            "qa_workflow_id": trusted_workflow_id,
            "qa_run_id": qa_run_id,
            "qa_run_attempt": qa_run_attempt,
            "qa_job_id": qa_job_id,
            "candidate": candidate,
            "verdict": assessment["verdict"],
            **({"repair_findings": deepcopy(assessment["repair_findings"])}
               if "repair_findings" in assessment else {}),
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > _MAX_BYTES:
            raise ValueError("independent-qa-producer-evidence-oversized")
        # Reacquire original source before signing; don't seal a moving head
        # or assessment substituted while the provider and CI were read.
        if (read_current_head(pr_number) != head_sha
                or not _original_issue_binding(
                    task_id, repository, issue_number, pr_number, head_sha,
                    read_authorized_task, read_live_linked_issue,
                )
                or read_independent_assessment(task_id) != assessment):
            raise ValueError("independent-qa-producer-evidence-changed")
        return {
            "payload": payload,
            "mac": hmac.new(signing_key, encoded, hashlib.sha256).hexdigest(),
        }
    except ValueError:
        raise
    except Exception:
        raise ValueError("independent-qa-producer-evidence-unavailable") from None


def qa_outcome_schema_version() -> str:
    return _SCHEMA


__all__ = ["AuthenticatedQAOutcomeReader", "qa_outcome_schema_version", "sign_independent_qa_result"]
