"""MCP neither invents canonical assignment content nor authenticates caller CI/QA."""
import pytest

from agent_os_execution_service import host_github_read_transport, mcp_server
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
ISSUE = 4400
ENGINEERING = "## Acceptance criteria\n- [ ] producer\n- [ ] consumer\n"
DRAFT = "assignment_goal: draft-pr-delivery\n"
UNVERIFIED = ["required-validation-not-passed", "independent-qa-not-passed"]


@pytest.fixture
def read_issues(monkeypatch):
    def install(bodies):
        calls = []

        class Reader:
            def get_issue(self, repository, number):
                calls.append((repository, number))
                if number not in bodies:
                    return SingleIssueTransportResult(
                        outcome=SingleIssueTransportOutcome.SOURCE_INACCESSIBLE,
                    )
                return SingleIssueTransportResult(
                    outcome=SingleIssueTransportOutcome.OK,
                    item={"number": number, "body": bodies[number]},
                )

        monkeypatch.setattr(
            host_github_read_transport,
            "build_host_github_read_transport_from_environment",
            Reader,
        )
        return calls

    return install


def _snapshot(issue, body, *dispositions):
    return {
        "repository": REPO,
        "issue_number": issue,
        "issue_body_digest": issue_body_digest(body),
        "status": "complete" if all(s == "satisfied" for s in dispositions) else "incomplete",
        "criteria": [
            {
                "index": entry.index,
                "identity": entry.identity,
                "disposition": state,
                "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
                "evidence": ["criterion-source-observation"],
            }
            for entry, state in zip(parse_criteria_section(body), dispositions)
        ],
    }


def _proof(issue=ISSUE, *, body=ENGINEERING):
    return {
        "issue_number": issue,
        "branch_exists": True,
        "implementation_commit_count": 1,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{issue}",
        "capable_route_available": True,
        "subordinate_writes_only": False,
        "current_issue_body_digest": issue_body_digest(body),
    }


def _engineering(**overrides):
    return {
        **_proof(),
        "satisfaction": _snapshot(ISSUE, ENGINEERING, "satisfied", "satisfied"),
        "current_pr_head_sha": HEAD,
        "satisfaction_head_sha": HEAD,
        "validation_status": "passed",
        "validation_head_sha": HEAD,
        "independent_qa_status": "passed",
        "independent_qa_head_sha": HEAD,
        **overrides,
    }


def _single(values):
    return mcp_server.classify_agent_os_mission_completion_tool(repository=REPO, **values)


def _batch(*items):
    return mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPO, issue_number=4402,
        lane_evidence=[
            {
                **item,
                "current_state": "open-ready",
                "repository_gap": "yes",
                "implementation_authorized": True,
                "pr_required": "yes",
                "pr_number": item["issue_number"] + 50,
                "remaining_owner": "GitHub Service Agent",
            }
            for item in items
        ],
    )


def test_mcp_single_default_criterion_gap_is_nonterminal(read_issues):
    calls = read_issues({ISSUE: ENGINEERING})
    result = _single(_engineering(satisfaction=_snapshot(ISSUE, ENGINEERING, "satisfied", "missing")))
    assert calls == [(REPO, ISSUE)]
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["agent_os_continuation"]["action"] == "reconcile-unresolved-assignment-criteria"
    assert result["reason_codes"] == ["assignment-criteria-incomplete", *UNVERIFIED]


def test_mcp_draft_only_requires_the_canonical_draft_assignment(read_issues):
    values = {**_proof(body=DRAFT), "assignment_goal": "draft-pr-delivery"}
    unavailable = read_issues({})
    result = _single(values)
    assert unavailable == [(REPO, ISSUE)]
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["reason_codes"] == ["canonical-assignment-unavailable"]

    available = read_issues({ISSUE: DRAFT})
    result = _single(values)
    assert available == [(REPO, ISSUE)]
    assert result["completion_admissible"] is True
    assert result["agent_os_continuation"]["terminal"] is True
    assert result["reason_codes"] == ["canonical-implementation-delivery-proven"]


def test_mcp_batch_reuses_same_gate_and_surfaces_unfinished(read_issues):
    calls = read_issues({})
    # No caller field supplies the canonical assignment to MCP.
    batch = _batch({**_proof(body=DRAFT), "assignment_goal": "draft-pr-delivery",
                    "canonical_issue_body": DRAFT})
    assert calls == [(REPO, ISSUE)]
    assert batch["terminal"] is False
    assert batch["unfinished_issue_numbers"] == [ISSUE]
    assert batch["lanes"][0]["reason_codes"] == ["canonical-assignment-unavailable"]
    assert batch["lanes"][0]["next_action"] == "reacquire-current-acceptance-evidence"


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_mcp_rejects_omitted_consumer_even_with_matching_digest(read_issues, batch):
    read_issues({ISSUE: ENGINEERING})
    values = _engineering(satisfaction=_snapshot(ISSUE, ENGINEERING, "satisfied"))
    if batch:
        result = _batch(values)
        assert result["terminal"] is False
        assert result["unfinished_issue_numbers"] == [ISSUE]
        verdict = result["lanes"][0]
    else:
        verdict = _single(values)
        assert verdict["completion_admissible"] is False
        assert verdict["agent_os_continuation"]["terminal"] is False
    identity = parse_criteria_section(ENGINEERING)[1].identity
    assert tuple(verdict["unresolved_criteria"]) == (f"2:{identity}:missing",)
    assert verdict["reason_codes"] == [
        "assignment-criterion-population-mismatch", "assignment-criteria-incomplete", *UNVERIFIED,
    ]


@pytest.mark.parametrize("required, reasons", [
    (True, UNVERIFIED),
    (False, ["assignment-qa-requirement-not-canonical", "required-validation-not-passed"]),
])
def test_mcp_cannot_disable_required_qa_or_forge_pass(read_issues, required, reasons):
    read_issues({ISSUE: ENGINEERING})
    result = _single(_engineering(independent_qa_required=required))
    assert result["completion_admissible"] is False
    assert result["reason_codes"] == reasons


def _live(issue):
    consumer = "actions-host:review-renderer"
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": f"issue-contract:#{issue}",
        "live_consumer_reachability_proven": True,
        "live_consumer_identity": consumer,
        "live_consumer_evidence_source": "current-host-readback",
        "live_consumer_evidence_current": True,
        "live_consumer_evidence_kind": "live-consumer-observation",
        "live_consumer_observation_binding": f"observation-digest:live-consumer:{consumer}:{issue}",
    }


def test_mcp_batch_keeps_live_evidence_and_strips_validation_and_qa_per_lane(read_issues):
    draft_issue = ISSUE + 1
    calls = read_issues({ISSUE: ENGINEERING, draft_issue: DRAFT})
    engineering = {**_engineering(), **_live(ISSUE)}
    draft = {**_proof(draft_issue, body=DRAFT), **_live(draft_issue),
             "assignment_goal": "draft-pr-delivery"}
    baseline = _batch(engineering, draft)
    assert calls == [(REPO, ISSUE), (REPO, draft_issue)]
    assert baseline["terminal"] is False
    assert baseline["unfinished_issue_numbers"] == [ISSUE]
    assert [(lane["terminal"], lane["reason_codes"]) for lane in baseline["lanes"]] == [
        (False, UNVERIFIED),
        (True, ["required-live-consumer-current-observation-proven",
                "canonical-implementation-delivery-proven"]),
    ]
    assert baseline["lanes"][0]["next_action"] == "repair-or-rerun-required-validation"

    no_live = {"live_consumer_evidence_current": False}
    result = _batch({**engineering, **no_live}, {**draft, **no_live})
    live_reason = "required-live-consumer-evidence-not-current"
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [ISSUE, draft_issue]
    assert [(lane["terminal"], lane["reason_codes"]) for lane in result["lanes"]] == [
        (False, [live_reason, *UNVERIFIED]),
        (False, [live_reason]),
    ]
    assert [lane["next_action"] for lane in result["lanes"]] == [
        "reconcile-live-consumer-or-successor-evidence",
        "reconcile-live-consumer-or-successor-evidence",
    ]
