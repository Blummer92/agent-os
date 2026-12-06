"""Complete synthetic evidence shared by the gate, facade and MCP route tests."""

from types import SimpleNamespace

import pytest

from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPOSITORY = "Blummer92/agent-os"
ISSUE = 3278
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
ENGINEERING = "engineering-verified"
DRAFT = "draft-pr-delivery"
CRITERIA = "## Acceptance Criteria\n- [ ] Deliver the producer.\n- [ ] Exercise the consumer.\n"
ENGINEERING_BODY = f"assignment_goal: {ENGINEERING}\n\n{CRITERIA}"
DRAFT_BODY = f"assignment_goal: {DRAFT}\n"

DELIVERED = "canonical-implementation-delivery-proven"
ENGINEERING_REASONS = (DELIVERED, "engineering-assignment-verified")
DRAFT_REASONS = (DELIVERED,)
OBSERVED = "required-live-consumer-current-observation-proven"
DELEGATED = "residual-live-acceptance-owned-by-current-successor"
LIVE_ACTION = "reconcile-live-consumer-or-successor-evidence"
CONTINUE_ACTION = "continue-same-lineage-on-capable-implementation-route"
ENGINEERING_ACTION = "report-engineering-assignment-verified"
DRAFT_ACTION = "report-canonically-verified-draft-pr-delivery"
BLOCKED_ACTION = "report-exact-patch-capability-blocker-without-completion-claim"
NO_PR_REASONS = ("no-pr-terminal:external-only",)

AUTHORITY_FIELDS = (
    "github_writes_authorized",
    "merge_authorized",
    "issue_closure_authorized",
    "workflow_authorized",
    "production_authorized",
    "external_system_write_authorized",
)


def satisfaction_for(body, issue=ISSUE, repository=REPOSITORY):
    return {
        "repository": repository,
        "issue_number": issue,
        "issue_body_digest": issue_body_digest(body),
        "status": "complete",
        "criteria": [
            {
                "index": entry.index,
                "identity": entry.identity,
                "disposition": "satisfied",
                "reason_code": "criterion-satisfied",
                "evidence": [f"fixture:criterion-{entry.index}"],
            }
            for entry in parse_criteria_section(body)
        ],
    }


def green_admission(
    issue=ISSUE, *, repository=REPOSITORY, goal=ENGINEERING, qa_required=True, **overrides
):
    body = DRAFT_BODY if goal == DRAFT else ENGINEERING_BODY
    if not qa_required:
        body = f"independent_qa: not-required\n{body}"
    values = {
        "repository": repository,
        "issue_number": issue,
        "branch_exists": True,
        "implementation_commit_count": 2,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{issue}",
        "capable_route_available": True,
        "subordinate_writes_only": False,
        "assignment_goal": goal,
        "canonical_issue_body": body,
        "current_issue_body_digest": issue_body_digest(body),
        "independent_qa_required": qa_required,
    }
    if goal == ENGINEERING:
        values.update(
            satisfaction=satisfaction_for(body, issue, repository),
            current_pr_head_sha=HEAD,
            satisfaction_head_sha=HEAD,
            validation_status="passed",
            validation_head_sha=HEAD,
            independent_qa_status="passed" if qa_required else "unknown",
            independent_qa_head_sha=HEAD if qa_required else None,
        )
    return values | overrides


def observation_binding(issue=ISSUE, identity="agent-os:live-consumer"):
    return f"observation-digest:live-consumer:{identity}:issue:{issue}"


def live_observation(issue=ISSUE):
    identity = "agent-os:live-consumer"
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": f"issue-contract:#{issue}",
        "live_consumer_reachability_proven": True,
        "live_consumer_identity": identity,
        "live_consumer_evidence_source": "canonical-host-observation",
        "live_consumer_evidence_current": True,
        "live_consumer_evidence_kind": "live-consumer-observation",
        "live_consumer_observation_binding": observation_binding(issue, identity),
    }


def successor_evidence(issue=ISSUE):
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": f"issue-contract:#{issue}",
        "successor_issue_number": issue + 1,
        "successor_current": True,
        "successor_owns_residual_live_acceptance": True,
    }


def pr_lane(issue=ISSUE, pr=3280, *, goal=ENGINEERING, **overrides):
    values = green_admission(issue, goal=goal)
    values.pop("repository")
    return values | {
        "current_state": "open-ready",
        "repository_gap": "yes",
        "implementation_authorized": True,
        "pr_required": "yes",
        "remaining_owner": "GitHub Service Agent",
        "pr_number": pr,
    } | overrides


def no_pr_lane(issue, reason="external-only", **overrides):
    return {
        "issue_number": issue,
        "canonical_issue_body": DRAFT_BODY,
        "current_state": "open-external-boundary",
        "repository_gap": "no",
        "implementation_authorized": False,
        "pr_required": "no",
        "pr_number": None,
        "no_pr_reason": reason,
        "canonical_no_pr_evidence_verified": True,
        "remaining_owner": "ChatGPT Orchestrator",
    } | overrides


def canonical_bodies(*lanes):
    return {lane["issue_number"]: lane["canonical_issue_body"] for lane in lanes}


def install_issue_reader(monkeypatch, bodies, *, replies=None):
    from agent_os_execution_service import host_github_read_transport
    from scripts.agent_os_candidate_packet_live_input import SingleIssueTransportOutcome

    calls = []

    def get_issue(repository, issue):
        calls.append((repository, issue))
        if replies is not None and issue in replies:
            reply = replies[issue]
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, SimpleNamespace):
                return reply
            body_number, body = reply
        else:
            body_number, body = issue, bodies[issue]
        return SimpleNamespace(
            outcome=SingleIssueTransportOutcome.OK,
            item={"number": body_number, "body": body},
        )

    monkeypatch.setattr(
        host_github_read_transport,
        "build_host_github_read_transport_from_environment",
        lambda: SimpleNamespace(get_issue=get_issue),
    )
    return calls


def live_failure_cases(issue=ISSUE):
    reachability = "required-live-consumer-reachability-not-proven"
    return [
        pytest.param("live_consumer_requirement_source", None,
                     "required-live-consumer-contract-source-not-proven", id="missing-contract"),
        pytest.param("live_consumer_requirement_source", f"issue-contract:#{issue + 1}",
                     "required-live-consumer-contract-source-not-proven", id="foreign-contract"),
        pytest.param("live_consumer_reachability_proven", False, reachability, id="reachability-false"),
        pytest.param("live_consumer_identity", None,
                     "required-live-consumer-identity-not-proven", id="missing-identity"),
        pytest.param("live_consumer_evidence_source", None,
                     "required-live-consumer-evidence-source-not-proven", id="missing-observation-source"),
        pytest.param("live_consumer_evidence_current", False,
                     "required-live-consumer-evidence-not-current", id="stale-observation"),
        pytest.param("live_consumer_evidence_kind", "unit-tests",
                     "required-live-consumer-evidence-not-live-observation", id="wrong-kind"),
        pytest.param("live_consumer_observation_binding", None, reachability, id="missing-binding"),
        pytest.param("live_consumer_observation_binding",
                     observation_binding(issue).replace("observation-digest", "readback-digest"),
                     reachability, id="wrong-binding-prefix"),
        pytest.param("live_consumer_observation_binding",
                     observation_binding(issue, "agent-os:other-consumer"), reachability, id="foreign-consumer"),
        pytest.param("live_consumer_observation_binding",
                     observation_binding(issue + 1), reachability, id="foreign-observation-issue"),
        pytest.param("live_consumer_observation_binding",
                     DRAFT_ACTION, reachability, id="terminal-prose-binding"),
    ]


def successor_failure_cases(issue=ISSUE):
    identity = "residual-live-successor-identity-not-proven"
    return [
        pytest.param("successor_issue_number", None, identity, id="missing-issue"),
        pytest.param("successor_issue_number", issue, identity, id="self-successor"),
        pytest.param("successor_issue_number", 0, identity, id="zero-issue"),
        pytest.param("successor_issue_number", -1, identity, id="negative-issue"),
        pytest.param("successor_current", False,
                     "residual-live-successor-currentness-not-proven", id="stale-successor"),
        pytest.param("successor_owns_residual_live_acceptance", False,
                     "residual-live-successor-ownership-not-proven", id="ownership-false"),
    ]


def assert_continuation(result, *, terminal=False, blocked=False, action, reasons):
    assert result == {
        "terminal": terminal,
        "blocked": blocked,
        "stalled": False,
        "action": action,
        "reason_codes": list(reasons),
        "execution_authorized": False,
        "github_writes_authorized": False,
        "side_effects_performed": False,
    }


def assert_admission(result, *, complete=False, action, reasons, unresolved=()):
    assert result.completion_admissible is complete
    assert result.reason_codes == reasons
    assert result.next_action == action
    assert result.unresolved_criteria == unresolved
    assert {key: getattr(result, key) for key in AUTHORITY_FIELDS} == dict.fromkeys(
        AUTHORITY_FIELDS, False
    )


def assert_projection(result, *, complete=False, blocked=False, action, reasons, unresolved=()):
    assert result["completion_admissible"] is complete
    assert result["reason_codes"] == list(reasons)
    assert result["next_action"] == action
    assert tuple(result["unresolved_criteria"]) == unresolved
    assert {key: result[key] for key in AUTHORITY_FIELDS} == dict.fromkeys(
        AUTHORITY_FIELDS, False
    )
    assert_continuation(
        result["agent_os_continuation"], terminal=complete, blocked=blocked,
        action="" if complete else action, reasons=reasons,
    )


def assert_batch(result, *expected_lanes):
    """Assert lane order, each verdict, unfinished issues and the host payload."""
    assert len(result["lanes"]) == len(expected_lanes)
    unfinished = []
    for lane, (issue, terminal, reasons, action) in zip(result["lanes"], expected_lanes):
        assert lane["issue_number"] == issue
        assert lane["terminal"] is terminal
        assert lane["reason_codes"] == list(reasons)
        assert lane.get("next_action") == action
        if not terminal:
            unfinished.append(issue)
    terminal = not unfinished
    reasons = ("all-selected-lanes-terminal",) if terminal else tuple(
        f"lane-{issue}-not-terminal" for issue in unfinished
    )
    assert result["terminal"] is terminal
    assert result["unfinished_issue_numbers"] == unfinished
    assert result["reason_codes"] == list(reasons)
    assert {key: result[key] for key in AUTHORITY_FIELDS} == dict.fromkeys(
        AUTHORITY_FIELDS, False
    )
    assert_continuation(
        result["agent_os_continuation"], terminal=terminal, reasons=reasons,
        action="" if terminal else "continue-incomplete-issue-lanes",
    )


def call_mcp_single(monkeypatch, evidence, *, replies=None):
    from agent_os_execution_service.mcp_server import classify_agent_os_mission_completion_tool

    arguments = dict(evidence)
    body = arguments.pop("canonical_issue_body")
    issue = arguments["issue_number"]
    calls = install_issue_reader(monkeypatch, {issue: body}, replies=replies)
    result = classify_agent_os_mission_completion_tool(**arguments)
    assert calls == [(arguments["repository"], issue)]
    return result


def call_mcp_batch(monkeypatch, *lanes, bodies=None, replies=None, batch_issue=3277):
    from agent_os_execution_service.mcp_server import classify_agent_os_issue_batch_completion_tool

    if bodies is None:
        bodies = canonical_bodies(*lanes)
    calls = install_issue_reader(monkeypatch, bodies, replies=replies)
    result = classify_agent_os_issue_batch_completion_tool(REPOSITORY, batch_issue, list(lanes))
    assert calls == [(REPOSITORY, lane["issue_number"]) for lane in lanes]
    return result


def canonical_handoff(issue, repository=REPOSITORY):
    from agent_os_execution_service.executor_routing import (
        EXECUTOR_ROUTING_SCHEMA_VERSION,
        ExecutorHandoff,
        ExecutorRoute,
    )

    return ExecutorHandoff(
        schema_version=EXECUTOR_ROUTING_SCHEMA_VERSION,
        route_decision_id="fixture-route",
        destination_route=ExecutorRoute.CHATGPT_GOVERNED_RUNNER,
        repository=repository,
        issue_or_handoff_identity=f"issue:{issue}",
        requested_operation="governed-resume",
        source_ref_or_none=None,
        source_sha_or_none=HEAD,
        required_capabilities=(),
        allowed_paths=("src",),
        forbidden_paths=(),
        execution_service_request_fingerprint_or_none=None,
        authorization_id_or_none=None,
        validation_command_plan_id_or_none=None,
        checkpoint_id_or_none=None,
        resume_plan_id_or_none=None,
        environment_profile_id_or_none=None,
        required_return_evidence=("proof",),
        stop_conditions=("complete",),
    ).to_dict()
