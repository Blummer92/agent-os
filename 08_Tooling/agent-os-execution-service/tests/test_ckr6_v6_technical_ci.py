"""Exact-head technical CI is never a proxy for independent lesson QA."""
from copy import deepcopy

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

HEAD = "a" * 40
REPO = "Blummer92/agent-os"


class FakeGithub:
    def __init__(self):
        self.run = {
            "id": 81234, "path": ".github/workflows/agent-os-validation.yml",
            "head_sha": HEAD, "event": "pull_request",
            "repository": {"full_name": REPO}, "run_attempt": 2,
            "status": "completed", "conclusion": "failure",
            "pull_requests": [{"number": 4339, "head": {"sha": HEAD}}],
        }
        self.job = {
            "id": 91234, "run_id": 81234, "run_attempt": 2,
            "head_sha": HEAD, "status": "completed", "conclusion": "failure",
            "name": "Unit tests",
        }
        self.unavailable = False

    def list_workflow_runs(self, filename, params):
        assert params["head_sha"] == HEAD
        if self.unavailable:
            raise RuntimeError("unavailable")
        return {"workflow_runs": [deepcopy(self.run)] if filename == "agent-os-validation.yml" else []}

    def read_workflow_run(self, run_id):
        assert run_id == "81234"
        return deepcopy(self.run)

    def list_run_jobs(self, run_id):
        assert run_id == "81234"
        return [deepcopy(self.job)]


def observe(provider=None):
    return evidence.observe_exact_head_technical_ci(provider or FakeGithub(), REPO, 4339, HEAD)


def test_ci_exact_head_failure_has_run_job_attempt_and_next_action():
    result = observe()
    assert result["runs"][0]["attempt"] == 2
    assert result["runs"][0]["conclusion"] == "failure"
    text = "\n".join(bridge._technical_ci_lines(result, expected_head=HEAD, expected_pr=4339))
    assert "/actions/runs/81234" in text
    assert "/job/91234" in text
    assert "CI action" in text
    assert "not evidence of guidance delivery or independent QA" in text


def test_ci_rejects_wrong_head_repo_pr_attempt_job_or_workflow():
    for mutate in (
        lambda p: p.run.update(head_sha="b" * 40),
        lambda p: p.run["repository"].update(full_name="foreign/repo"),
        lambda p: p.run["pull_requests"][0].update(number=4340),
        lambda p: p.job.update(run_attempt=1),
        lambda p: p.job.update(head_sha="b" * 40),
        lambda p: p.run.update(path=".github/workflows/foreign.yml"),
    ):
        p = FakeGithub()
        mutate(p)
        assert observe(p)["runs"] == []


def test_ci_missing_or_unavailable_is_not_success():
    p = FakeGithub()
    p.unavailable = True
    result = observe(p)
    assert result["runs"] == []
    text = "\n".join(bridge._technical_ci_lines(result, expected_head=HEAD, expected_pr=4339))
    assert "not verified" in text
    assert "success" not in text


def test_ci_skipped_cancelled_and_pending_are_not_green():
    for conclusion in ("skipped", "cancelled", "failure", "timed_out"):
        p = FakeGithub()
        p.run["conclusion"] = conclusion
        p.job["conclusion"] = conclusion
        result = observe(p)
        text = "\n".join(bridge._technical_ci_lines(result, expected_head=HEAD, expected_pr=4339))
        assert f": {conclusion}" in text
        assert "CI action" in text
    p = FakeGithub()
    p.run.update(status="in_progress", conclusion=None)
    p.job.update(status="in_progress", conclusion=None)
    text = "\n".join(bridge._technical_ci_lines(observe(p), expected_head=HEAD, expected_pr=4339))
    assert "in_progress" in text
    assert "CI action" in text


def test_ci_display_rejects_forged_or_stale_identity():
    report = observe()
    for changed in (
        {**report, "head": "b" * 40},
        {**report, "pr": 4340},
        {**report, "runs": [{**report["runs"][0], "workflow": "Forged [link](https://evil.invalid)"}]},
    ):
        text = "\n".join(bridge._technical_ci_lines(changed, expected_head=HEAD, expected_pr=4339))
        assert "not verified" in text
        assert "evil.invalid" not in text


def test_ci_keeps_original_signed_result_receipt():
    payload = {
        "operation": "issue-start", "repository": REPO, "issue_number": 4339,
        "status": "sufficient", "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [
            {"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]},
        ],
    }
    projection = {
        "pr": 4339, "issue": 4190, "head": HEAD, "base": "b" * 40,
        "request": 777, "anchors": [],
        "sources": {"LL-53": ["https://www.notion.so/" + "c" * 32]},
        "readback": {"LL-53": "verified"},
    }
    sealed = evidence.seal_source_projection(
        projection, {**payload, "request_comment_id": 777}, "test-signer",
    )
    body = bridge.serialize_ckr6_result_comment(
        payload, request_comment_id=777, presentation_card=True,
        card_projection=sealed, technical_ci=observe(),
    )
    assert "agent-os-ckr6-card-data:v10 " in body
    assert "/actions/runs/81234" in body
    assert bridge.parse_ckr6_result_comment(body) == {**payload, "request_comment_id": 777}


def test_ci_marker_tampering_is_rejected_without_affecting_machine_receipt():
    payload = {
        "operation": "issue-start", "repository": REPO, "issue_number": 4339,
        "status": "sufficient", "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [
            {"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]},
        ],
    }
    projection = {
        "pr": 4339, "issue": 4190, "head": HEAD, "base": "b" * 40,
        "request": 777, "anchors": [],
        "sources": {"LL-53": ["https://www.notion.so/" + "c" * 32]},
        "readback": {"LL-53": "verified"},
    }
    sealed = evidence.seal_source_projection(
        projection, {**payload, "request_comment_id": 777}, "test-signer",
    )
    body = bridge.serialize_ckr6_result_comment(
        payload, request_comment_id=777, presentation_card=True,
        card_projection=sealed, technical_ci=observe(),
    )
    assert "agent-os-ckr6-card-technical-ci:v1" in body
    assert bridge.parse_ckr6_result_comment(body) == {
        **payload, "request_comment_id": 777,
    }
    import pytest
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(body.replace(
            "agent-os-ckr6-card-technical-ci:v1",
            "agent-os-ckr6-card-technical-ci:v2",
        ))
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(body.replace(
            "/actions/runs/81234", "/actions/runs/81235",
        ))

def test_technical_ci_rejects_boolean_job_attempt_identity():
    p = FakeGithub()
    p.run["run_attempt"] = 1
    p.job["run_attempt"] = True
    assert observe(p)["runs"] == []


def test_technical_ci_rejects_boolean_pull_request_identity():
    p = FakeGithub()
    p.run["pull_requests"] = [{"number": True, "head": {"sha": HEAD}}]
    assert evidence.observe_exact_head_technical_ci(p, REPO, 1, HEAD)["runs"] == []


def test_technical_ci_rejects_boolean_readback_run_identity():
    p = FakeGithub()
    p.read_workflow_run = lambda _run_id: {**p.run, "id": True}
    assert observe(p)["runs"] == []


def test_ci_keeps_a_run_whose_skipped_job_has_an_unexpanded_name():
    """Live validation runs carry a skipped job still named by its expression."""
    p = FakeGithub()
    skipped = {**p.job, "id": 91235, "conclusion": "skipped",
               "name": "github.event_name == 'schedule' && 'not needed' || 'Run aggregate validation'"}
    p.list_run_jobs = lambda _run_id: [dict(p.job), skipped]
    result = observe(p)
    assert result["runs"][0]["job_count"] == 2
    assert result["runs"][0]["skipped_jobs"] == 1
    text = "\n".join(bridge._technical_ci_lines(result, expected_head=HEAD, expected_pr=4339))
    assert "/actions/runs/81234" in text and "schedule" not in text
