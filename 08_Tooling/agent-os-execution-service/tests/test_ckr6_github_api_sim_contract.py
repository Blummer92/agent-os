"""Exact run, pagination and artifact behavior of the CKR6 Actions simulator."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ckr6_github_api_sim import GitHubApiSim, REPO, API


AT = datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc)


def _sim():
    sim = GitHubApiSim(lambda: AT, notion=None)
    for run in range(200, 337):
        sim.producer_workflow_runs.append({
            "id": run, "run_attempt": 2 if run == 200 else 1,
            "repository": {"full_name": REPO},
            "actor": {"id": 32861845},
            "path": ".github/workflows/agent-os-ckr6.yml",
            "event": "issue_comment" if run != 201 else "workflow_dispatch",
            "head_branch": "main" if run != 202 else "other",
            "status": "completed", "conclusion": "success",
            "created_at": "2026-12-09T17:00:00Z" if run != 203 else "2026-12-08T15:00:00Z",
        })
    transport = SimpleNamespace()
    sim.install_actions_reads(transport)
    return sim, transport


def test_run_list_enforces_all_filters_and_paginates_beyond_100():
    _, transport = _sim()
    params = {"event": "issue_comment", "branch": "main",
              "created": "2026-12-09T16:59:59Z..2026-12-09T17:01:00Z",
              "per_page": "100", "page": "1"}
    first = transport.list_workflow_runs("agent-os-ckr6.yml", params)
    second = transport.list_workflow_runs("agent-os-ckr6.yml", {**params, "page": "2"})
    assert first["total_count"] == second["total_count"] == 134
    assert len(first["workflow_runs"]) == 100
    assert len(second["workflow_runs"]) == 34
    ids = [run["id"] for run in first["workflow_runs"] + second["workflow_runs"]]
    assert len(ids) == len(set(ids)) == 134
    assert {201, 202, 203}.isdisjoint(ids)


def test_run_artifacts_enforce_exact_member_name_attempt_and_byte_limit():
    sim, transport = _sim()
    sim.artifacts[200] = {
        "producer-attestation.json": b"{\"valid\":true}",
        "result.json": b"012345",
    }
    assert transport.download_run_artifact(
        "200", name="agent-os-ckr6-result-200-2", member="result.json", max_bytes=6
    ) == b"012345"
    invalid = [
        ("agent-os-ckr6-result-200-1", "result.json", 6),
        ("agent-os-ckr6-result-200-2", "unknown.json", 6),
        ("agent-os-ckr6-result-200-2", "result.json", 5),
        ("agent-os-ckr6-proof-200-2", "producer-attestation.json", 2),
    ]
    for name, member, limit in invalid:
        with pytest.raises(OSError):
            transport.download_run_artifact(
                "200", name=name, member=member, max_bytes=limit
            )
    with pytest.raises(OSError):
        transport.download_run_artifact(
            "999", name="agent-os-ckr6-result-999-1",
            member="result.json", max_bytes=100,
        )


def test_job_inventory_uses_exact_run_and_attempt_and_preserves_failure():
    sim, transport = _sim()
    sim.producer_job_results[200] = [{
        "name": "Execute finite CKR6 request", "run_attempt": 2,
        "status": "completed", "conclusion": "failure",
    }]
    assert transport.list_run_jobs("200", attempt=2)[0]["conclusion"] == "failure"
    assert transport.list_run_jobs("200", attempt=1) == []
    assert transport.list_run_jobs("200", attempt=True) == []
    assert transport.list_run_jobs("999", attempt=1) == []
    assert transport.list_run_jobs("201", attempt=1) == []


def test_http_actions_run_listing_honors_created_event_branch_and_pagination():
    sim, _ = _sim()
    sim.workflow_runs = list(sim.producer_workflow_runs)
    query = ("head_sha=a&event=issue_comment&branch=main&"
             "created=2026-12-09T16%3A59%3A59Z..2026-12-09T17%3A01%3A00Z&"
             "per_page=100&page=1")
    for row in sim.workflow_runs:
        row["head_sha"] = "a"
    status, _, raw = sim.handle(
        "GET", API + "/repos/" + REPO + "/actions/runs?" + query,
        {"authorization": "Bearer " + sim.token}, b"",
    )
    import json
    assert status == 200
    response = json.loads(raw)
    assert response["total_count"] == 134
    assert len(response["workflow_runs"]) == 100
