"""Bounded handoff from the existing independent QA App to hosted repair.

A red status alone is deliberately insufficient. Only the App's commitment
to an exact, actionable assessment can be re-read as repair evidence.
"""
from __future__ import annotations

import hashlib
import json
import re

from scripts.agent_os_required_check import INDEPENDENT_QA_STATUS_CONTEXT, select_trusted_status
from ..ckr6_github_bridge import GITHUB_REPOSITORY
from .debugging import VerifiedDebuggingFailure
from .github_transport import bind_live_pull_request
from .qa_attestation import _raw_github_job_matches, _raw_github_run_matches
from .qa_dispatch_provenance import _WORKFLOW as _QA_WORKFLOW
from .qa_findings import summarize_qa_findings
from .qa_producer import (
    ASSESSMENT_ARTIFACT_MEMBER, ASSESSMENT_ARTIFACT_NAME, MAX_ASSESSMENT_BYTES,
    parse_assessment_artifact,
)

QA_DESCRIPTION_PREFIX = "independent QA (report-only): "
_COORD = r"([1-9][0-9]{0,14})\.([1-9][0-9]{0,5}):([1-9][0-9]{0,14})"
_EVIDENCE = re.compile("qa-run:" + _COORD + r"\Z")
_STAMP = re.compile(re.escape(QA_DESCRIPTION_PREFIX) + "q1:" + _COORD + r":([a-f0-9]{64})\Z")
_QA_JOB = "Independent QA"


def _commitment(*, repository, assignment, issue, pr, head, evidence, findings) -> str:
    body = [repository, assignment, issue, pr, head, evidence, findings]
    return hashlib.sha256(json.dumps(body, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def signed_failure_description(outcome: object) -> str | None:
    """Project only a real actionable failure that the protected issuer verified."""
    if getattr(outcome, "qa_verdict", None) != "fail":
        return None
    evidence = getattr(outcome, "qa_evidence_id", None)
    match = _EVIDENCE.fullmatch(evidence) if type(evidence) is str else None
    findings = getattr(outcome, "repair_findings", None)
    if (match is None or summarize_qa_findings(findings) is None
            or getattr(outcome, "repository", None) != GITHUB_REPOSITORY
            or type(getattr(outcome, "issue_number", None)) is not int):
        return None
    digest = _commitment(
        repository=outcome.repository, assignment=outcome.assignment_id, issue=outcome.issue_number,
        pr=outcome.pr_number, head=outcome.head_sha, evidence=evidence, findings=findings)
    run, attempt, job = match.groups()
    return f"{QA_DESCRIPTION_PREFIX}q1:{run}.{attempt}:{job}:{digest}"


def read_hosted_qa_failure(transport, metadata, pr: int, attempt_id: str) -> VerifiedDebuggingFailure | None:
    """Reacquire GitHub App status, immutable QA run/job, assessment, and live head."""
    if type(attempt_id) is not str or re.fullmatch(r"qa-[1-9][0-9]{0,18}", attempt_id) is None:
        return None
    head = metadata.head_sha
    try:
        status = select_trusted_status(transport.list_commit_statuses(head), INDEPENDENT_QA_STATUS_CONTEXT)
        if (status is None or status.get("id") != int(attempt_id[3:]) or status.get("state") != "failure"):
            return None
        desc = status.get("description")
        stamp = _STAMP.fullmatch(desc) if type(desc) is str else None
        if stamp is None:
            return None
        run_id, run_attempt, job_id = map(int, stamp.groups()[:3])
        run = transport.read_workflow_run(str(run_id))
        workflow_id = run.get("workflow_id")
        if (type(workflow_id) is not int or workflow_id <= 0 or run.get("path") != _QA_WORKFLOW
                or run.get("event") != "workflow_dispatch"
                or not _raw_github_run_matches(run, run_id=run_id, workflow_id=workflow_id,
                                              attempt=run_attempt, head_sha=head, repository=GITHUB_REPOSITORY)):
            return None
        jobs = [j for j in transport.list_run_jobs(str(run_id), attempt=run_attempt)
                if j.get("name") == _QA_JOB]
        if len(jobs) != 1 or not _raw_github_job_matches(
                jobs[0], job_id=job_id, run_id=run_id, head_sha=head, job_name=_QA_JOB):
            return None
        data = parse_assessment_artifact(transport.download_run_artifact(
            str(run_id), name=ASSESSMENT_ARTIFACT_NAME,
            member=ASSESSMENT_ARTIFACT_MEMBER, max_bytes=MAX_ASSESSMENT_BYTES))
        issue, = metadata.linked_issue_numbers
        assignment = data.get("assignment_id")
        findings = data.get("repair_findings")
        summary = summarize_qa_findings(findings)
        exact_ref = f"https://github.com/{GITHUB_REPOSITORY}/pull/{pr}/commits/{head}"
        if (summary is None or type(assignment) is not str or not assignment
                or data.get("repository") != GITHUB_REPOSITORY or data.get("issue_number") != issue
                or data.get("pr_number") != pr or data.get("head_sha") != head
                or data.get("qa_run_id") != run_id or data.get("qa_job_id") != job_id
                or data.get("qualified") is not True or data.get("verdict") != "fail"
                or exact_ref not in data["finding_candidate"].get("evidence_refs", [])):
            return None
        if (_commitment(repository=GITHUB_REPOSITORY, assignment=assignment, issue=issue, pr=pr,
                        head=head, evidence=f"qa-run:{run_id}.{run_attempt}:{job_id}",
                        findings=findings) != stamp[4]
                or transport.read_workflow_run(str(run_id)) != run
                or select_trusted_status(transport.list_commit_statuses(head), INDEPENDENT_QA_STATUS_CONTEXT) != status):
            return None
        # Reuse the canonical live PR binder: the head alone does not prove
        # repository ownership, the original linked issue, or an open PR.
        bind_live_pull_request(
            transport.read_pull(pr), repository=GITHUB_REPOSITORY,
            pr_number=pr, head_sha=head, issue_number=issue,
        )
        failure = VerifiedDebuggingFailure(
            task_id=metadata.task_id, repository=GITHUB_REPOSITORY, issue_number=issue,
            task_reference=metadata.task_reference, pr_number=pr, head_sha=head, attempt_id=attempt_id,
            failed_hypothesis="The current PR passes independent QA",
            result_summary=summary, repair_context="ci-diagnosis",
        )
        failure.validate()
        return failure
    except Exception:
        return None
