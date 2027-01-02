"""Exact signed QA batch evidence may enter repair; a red report alone may not."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_github_bridge import GITHUB_REPOSITORY
from agent_os_execution_service.ckr6_production import qa_repair_evidence as qa
from agent_os_execution_service.ckr6_production.ci_failure_source import hosted_repair_metadata
from agent_os_execution_service.ckr6_production.qa_status_publisher import IndependentQAStatusPublisher

HEAD = "a" * 40
PR, ISSUE = 4571, 4570
REF = f"https://github.com/{GITHUB_REPOSITORY}/pull/{PR}/commits/{HEAD}"
FINDINGS = [
    {"kind": "failed-test", "suite": "core", "test_id": "tests.core::test_bind"},
    {"kind": "missing-test", "suite": "core", "test_id": "tests.core::test_scope"},
]


class QARead:
    def __init__(self):
        self.candidate = {"evidence_refs": [REF]}
        self.assessment = {
            "assignment_id": "verified-assignment", "repository": GITHUB_REPOSITORY,
            "issue_number": ISSUE, "pr_number": PR, "head_sha": HEAD, "qa_run_id": 7,
            "qa_job_id": 8, "qualified": True, "verdict": "fail",
            "finding_candidate": deepcopy(self.candidate), "repair_findings": deepcopy(FINDINGS),
        }
        outcome = SimpleNamespace(**{k: self.assessment[k] for k in (
            "assignment_id", "repository", "issue_number", "pr_number", "head_sha")},
            qa_verdict="fail", qa_evidence_id="qa-run:7.1:8", repair_findings=deepcopy(FINDINGS))
        self.status = {"id": 10, "state": "failure", "description": qa.signed_failure_description(outcome)}
        self.run = {
            "id": 7, "workflow_id": 11, "run_attempt": 1, "head_sha": HEAD,
            "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
            "path": ".github/workflows/agent-os-independent-qa.yml",
            "repository": {"full_name": GITHUB_REPOSITORY},
            "head_repository": {"full_name": GITHUB_REPOSITORY},
        }
        self.job = {"id": 8, "run_id": 7, "head_sha": HEAD, "name": "Independent QA",
                    "status": "completed", "conclusion": "success"}
        self.head = HEAD
        self.pr_state = "open"
        self.pr_repository = GITHUB_REPOSITORY
        self.pr_issue = ISSUE

    def list_commit_statuses(self, head):
        assert head == HEAD
        return [self.status]

    def read_workflow_run(self, run_id):
        assert run_id == "7"
        return self.run

    def list_run_jobs(self, run_id, *, attempt):
        assert (run_id, attempt) == ("7", 1)
        return [self.job]

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        assert (run_id, name, member) == ("7", "agent-os-independent-qa-assessment", "assessment.json")
        return json.dumps(self.assessment).encode()

    def read_pull(self, number):
        assert number == PR
        return {
            "number": PR, "state": self.pr_state, "body": f"Part of #{self.pr_issue}",
            "head": {"sha": self.head, "ref": "repair", "repo": {"full_name": self.pr_repository}},
            "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": GITHUB_REPOSITORY}},
        }


@pytest.mark.parametrize("changed", [
    None, "missing", "conflict", "wrong-status", "wrong-run", "wrong-job",
    "forged-finding", "stale-head", "foreign-pr", "wrong-linked-issue",
    "closed-pr", "pass", "unknown",
])
def test_requires_app_bound_actionable_current_batch(monkeypatch, changed):
    reader = QARead()
    # Keep the App status selector a trust port; all evidence correlation stays real.
    monkeypatch.setattr(qa, "select_trusted_status",
                        lambda entries, _: None if changed == "unknown" else entries[0])
    if changed in ("missing", "conflict"):
        reader.status["description"] = qa.QA_DESCRIPTION_PREFIX + "QA verdict absent or refused"
    if changed == "wrong-status":
        reader.status["id"] = 9
    if changed == "wrong-run":
        reader.run["run_attempt"] = 2
    if changed == "wrong-job":
        reader.job["id"] = 99
    if changed == "forged-finding":
        reader.assessment["repair_findings"].pop()
    if changed == "stale-head":
        reader.head = "b" * 40
    if changed == "foreign-pr":
        reader.pr_repository = "someone/another-repo"
    if changed == "wrong-linked-issue":
        reader.pr_issue = ISSUE + 1
    if changed == "closed-pr":
        reader.pr_state = "closed"
    if changed == "pass":
        reader.assessment["verdict"] = "pass"
    failure = qa.read_hosted_qa_failure(reader, hosted_repair_metadata(PR, HEAD, ISSUE), PR, "qa-10")
    if changed is None:
        assert failure is not None and failure.attempt_id == "qa-10"
        assert all(item["test_id"] in failure.result_summary for item in FINDINGS)
    else:
        assert failure is None


def test_publisher_distinguishes_no_verdict_from_actionable_failure():
    posted = []
    outcome = None
    publisher = IndependentQAStatusPublisher(
        resolve_assignment=lambda _: "verified-assignment", read_outcome=lambda _: outcome,
        read_live_head=lambda _: HEAD, list_statuses=lambda _: [],
        post_status=lambda *args: posted.append(args))
    publisher.publish(PR)
    assert posted[-1][1] == "failure" and ": q1:" not in posted[-1][3]
    outcome = SimpleNamespace(
        assignment_id="verified-assignment", repository=GITHUB_REPOSITORY,
        issue_number=ISSUE, pr_number=PR, head_sha=HEAD, qa_verdict="fail",
        qa_evidence_id="qa-run:7.1:8", repair_findings=FINDINGS)
    publisher.publish(PR)
    assert posted[-1][1] == "failure" and ": q1:7.1:8:" in posted[-1][3]
