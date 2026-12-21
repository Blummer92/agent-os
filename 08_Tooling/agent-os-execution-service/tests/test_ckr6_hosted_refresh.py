"""Hosted observer uses the real gate, transport and request composer."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest

from agent_os_execution_service import ckr6_hosted_refresh as refresh
from agent_os_execution_service.ckr6_github_bridge import COMMAND_PREFIX, _command_payload
from test_ckr6_trusted_host import HEAD_A, HEAD_B, PR, build, meta, publish_pr_head

REPO = "Blummer92/agent-os"


def previous(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    first = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_A)
    assert first.reason == "result-consumed"
    publish_pr_head(sim, clock, HEAD_B)
    for pr in sim.pulls.values():
        pr["base"] = {**pr["base"], "ref": "main"}
    clock.advance(1)
    return service, sim, first.request_comment_id


def evaluate(service, sim, *, event=None, graph=None):
    event = event or {"action": "synchronize", "pull_request": deepcopy(sim.pulls[PR])}
    return refresh.plan_refresh(event, default_branch="main", transport=graph or service.transport)


def test_changed_head_candidates_preserve_prior_context_without_posting(tmp_path):
    service, sim, request_id = previous(tmp_path)
    plan = evaluate(service, sim)
    assert plan.reason == "owner-review-required"
    assert plan.previous_request_id == request_id
    request = _command_payload(plan.command[len(COMMAND_PREFIX):])
    assert request["operation"] == "issue-start"
    assert request["issue_number"] == 4026
    assert f"PR #{PR}" in request["task_reference"]
    assert HEAD_B in request["task_reference"] and HEAD_A not in request["task_reference"]
    assert request["known_knowledge_refs"] == ["LL-1"]
    assert plan.summary() == {
        "reason": "owner-review-required", "pr_number": PR, "issue_number": 4026,
        "head_sha": HEAD_B, "previous_request_id": request_id, "candidate_prepared": True,
        "request_posted": False,
    }
    assert evaluate(service, sim) == plan and sim.posts == 1


def test_first_head_without_owner_request_is_reported_not_guessed(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_B)
    sim.pulls[PR]["base"] = {**sim.pulls[PR]["base"], "ref": "main"}
    plan = evaluate(service, sim)
    assert plan.reason == "ckr6-request-missing" and plan.command is None and sim.posts == 0


def test_current_request_is_not_superseded(tmp_path):
    service, sim, _ = previous(tmp_path)
    result = service.host().refresh_pr_request(meta(), pr_number=PR, event_head_sha=HEAD_B)
    assert result.reason == "result-consumed"
    plan = evaluate(service, sim)
    assert (plan.reason, plan.previous_request_id, plan.command, sim.posts) == (
        "admitted", result.request_comment_id, None, 2,
    )


@pytest.mark.parametrize("body,expected", [
    ("Part of #N", "ckr6-issue-link-missing"),
    ("Part of #4026\nPart of #4027", "ckr6-issue-link-ambiguous"),
])
def test_live_linkage_is_required(tmp_path, body, expected):
    service, sim, _ = previous(tmp_path)
    sim.pulls[PR]["body"] = body
    plan = evaluate(service, sim)
    assert plan.reason == expected and plan.command is None and sim.posts == 1


@pytest.mark.parametrize("action", ["closed", None, {}])
def test_unrelated_event_does_not_read(tmp_path, action):
    service, sim, _ = previous(tmp_path)
    plan = evaluate(service, sim, event={"action": action}, graph=object())
    assert plan.reason == "event-not-applicable" and plan.command is None and sim.posts == 1


def test_old_event_is_stale(tmp_path):
    service, sim, _ = previous(tmp_path)
    event = {"action": "synchronize", "pull_request": deepcopy(sim.pulls[PR])}
    event["pull_request"]["head"]["sha"] = HEAD_A
    plan = evaluate(service, sim, event=event)
    assert plan.reason == "pr-head-not-current" and plan.command is None and sim.posts == 1


def test_missing_observation_is_not_replaced_with_event_timestamp(tmp_path):
    service, sim, _ = previous(tmp_path)
    sim.workflow_runs.pop()
    plan = evaluate(service, sim)
    assert plan.reason == "ckr6-head-proposal-unproven" and plan.command is None


def test_unanswered_previous_result_is_not_a_template(tmp_path):
    service, sim, _ = previous(tmp_path)
    sim.comments = [x for x in sim.comments if x["user"]["login"] != "github-actions[bot]"]
    plan = evaluate(service, sim)
    assert plan.reason == "previous-admission-unverified" and plan.command is None


def test_fork_event_cannot_reach_api(tmp_path):
    service, sim, _ = previous(tmp_path)
    event = {"action": "opened", "pull_request": deepcopy(sim.pulls[PR])}
    event["pull_request"]["head"]["repo"]["full_name"] = "other/agent-os"
    plan = evaluate(service, sim, event=event, graph=object())
    assert plan.reason == "pr-identity-invalid" and plan.command is None


def test_old_negative_materiality_is_not_copied(tmp_path):
    service, sim, request_id = previous(tmp_path)
    row = next(x for x in sim.comments if x["id"] == request_id)
    payload = _command_payload(row["body"][len(COMMAND_PREFIX):])
    # Model an authenticated old request with an explicit nonmaterial signal.
    row["body"] = COMMAND_PREFIX + json.dumps(payload | {"specialized_knowledge_required": False})
    plan = evaluate(service, sim)
    assert plan.reason == "owner-review-required"
    candidate = _command_payload(plan.command[len(COMMAND_PREFIX):])
    assert "specialized_knowledge_required" not in candidate and sim.posts == 1


def test_moved_head_on_reread_discards_candidate(tmp_path, monkeypatch):
    service, sim, _ = previous(tmp_path)
    original = service.transport.read_pull
    pulls = []
    def read(number):
        value = original(number)
        pulls.append(number)
        if len(pulls) == 2:
            value["head"]["sha"] = HEAD_A
        return value
    monkeypatch.setattr(service.transport, "read_pull", read)
    plan = evaluate(service, sim)
    assert len(pulls) == 2
    assert plan.reason == "pr-head-not-current" and plan.command is None and sim.posts == 1


def test_repeated_comment_id_cannot_prepare_candidate(tmp_path, monkeypatch):
    service, sim, _ = previous(tmp_path)
    rows = service.transport.read_comment_page(4026, 1)
    monkeypatch.setattr(service.transport, "read_comment_page", lambda *_: rows + rows)
    plan = evaluate(service, sim)
    assert plan.reason == "ckr6-read-unavailable" and plan.command is None and sim.posts == 1


def test_workflow_pr_events_never_gain_bridge_write_permissions():
    from pathlib import Path
    import yaml

    root = next(p for p in Path(__file__).resolve().parents if (p / ".github" / "workflows").is_dir())
    wf = yaml.load((root / ".github/workflows/agent-os-ckr6-hosted-refresh.yml").read_text(), Loader=yaml.BaseLoader)
    assert wf["on"]["pull_request"]["types"] == ["opened", "synchronize", "reopened", "edited"]
    jobs = wf["jobs"]
    assert wf["permissions"] == {}
    assert set(jobs) == {"plan-pr-refresh"}
    observer = jobs["plan-pr-refresh"]
    assert "AGENT_OS_CKR6_HOSTED_REFRESH_OBSERVE" not in observer["if"]
    assert set(observer["permissions"].values()) == {"read"}
    assert observer["steps"][0]["with"] == {
        "ref": "${{ github.event.pull_request.base.sha }}",
        "persist-credentials": "false",
    }
    steps = observer["steps"]
    assert "Verify protected base and exact current PR before execution" in [
        step.get("name") for step in steps
    ]
    verification = next(step for step in steps if step.get("name") ==
                        "Verify protected base and exact current PR before execution")
    assert "EVENT_BASE" in verification["env"] and "EVENT_HEAD" in verification["env"]
    assert ".head.sha == $head" in verification["run"]
    assert ".base.sha == $base" in verification["run"]
    assert all("secrets." not in str(step) for step in steps)
