"""Lane A (#3278): exercise live evidence through both MCP completion tools."""
from __future__ import annotations

import pytest

from agent_os_execution_service import host_github_read_transport, mcp_server
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPOSITORY = "Blummer92/agent-os"
DRAFT_BODY = "assignment_goal: draft-pr-delivery\n"
_NO_PR_BODY = "## Acceptance criteria\n- [ ] diagnostic packet\n- [ ] live host mutation\n"
ISSUE = 2765
IDENTITY = "chatgpt-host:agent-os"
DELIVERED = "canonical-implementation-delivery-proven"
OBSERVED = "required-live-consumer-current-observation-proven"
DELEGATED = "residual-live-acceptance-owned-by-current-successor"
LIVE_UNPROVEN = "required-live-consumer-reachability-not-proven"
PR_UNPROVEN = "canonical-pr-readback-not-proven"
NEXT_ACTION_PROSE = "report-canonically-verified-draft-pr-delivery"


def _no_pr_evidence(issue: int, body: str) -> dict[str, object]:
    """Canonical no-PR binding (#2607): repository packet met, external step residual."""
    entries = parse_criteria_section(body)
    return {
        "current_issue_body_digest": issue_body_digest(body),
        "satisfaction": {
            "repository": "Blummer92/agent-os",
            "issue_number": issue,
            "issue_body_digest": issue_body_digest(body),
            "status": "incomplete",
            "criteria": [
                {
                    "index": entry.index,
                    "identity": entry.identity,
                    "disposition": state,
                    "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
                    "evidence": ["criterion-source-observation"],
                }
                for entry, state in zip(entries, ("satisfied", "unsatisfied"))
            ],
        },
    }


@pytest.fixture(autouse=True)
def canonical_issue_reader(monkeypatch):
    calls = []

    class Reader:
        def get_issue(self, repository, number):
            calls.append((repository, number))
            return SingleIssueTransportResult(
                outcome=SingleIssueTransportOutcome.OK,
                item={"number": number, "body": _NO_PR_BODY if number == 1386 else DRAFT_BODY},
            )

    monkeypatch.setattr(
        host_github_read_transport, "build_host_github_read_transport_from_environment", Reader
    )
    return calls


def _delivery(issue: int) -> dict[str, object]:
    # Engineering verdicts are intentionally unavailable at the public MCP
    # boundary. Use an explicit canonical draft assignment to isolate live
    # and successor evidence from that separate enforcement decision.
    return {
        "issue_number": issue,
        "branch_exists": True,
        "implementation_commit_count": 2,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "capable_route_available": True,
        "subordinate_writes_only": False,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{issue}",
        "assignment_goal": "draft-pr-delivery",
        "current_issue_body_digest": issue_body_digest(DRAFT_BODY),
    }


def _live_contract(issue: int) -> dict[str, object]:
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": f"issue-contract:#{issue}",
    }


def _direct(issue: int) -> dict[str, object]:
    return {
        **_live_contract(issue),
        "live_consumer_reachability_proven": True,
        "live_consumer_identity": IDENTITY,
        "live_consumer_evidence_source": "current-host-readback",
        "live_consumer_evidence_current": True,
        "live_consumer_evidence_kind": "live-consumer-observation",
        "live_consumer_observation_binding": f"observation-digest:live-consumer:{IDENTITY}:{issue}",
    }


def _successor(issue: int) -> dict[str, object]:
    return {
        **_live_contract(issue),
        "successor_issue_number": 2673,
        "successor_current": True,
        "successor_owns_residual_live_acceptance": True,
    }


def _lane(values: dict[str, object]) -> dict[str, object]:
    issue = values["issue_number"]
    return {
        **values,
        "current_state": "open-ready",
        "repository_gap": "yes",
        "implementation_authorized": True,
        "pr_required": "yes",
        "pr_number": int(issue) + 10000,
        "remaining_owner": "GitHub Service Agent",
    }


def _single(values: dict[str, object]) -> dict[str, object]:
    return mcp_server.classify_agent_os_mission_completion_tool(repository=REPOSITORY, **values)


def _batch(*lanes: dict[str, object]) -> dict[str, object]:
    return mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPOSITORY, issue_number=3277, lane_evidence=list(lanes)
    )


CASES = [
    pytest.param(ISSUE, _direct, "live_consumer_required", False, [DELIVERED], True, id="not-required"),
    pytest.param(ISSUE, _direct, "live_consumer_requirement_source", None,
                 ["required-live-consumer-contract-source-not-proven"], False, id="missing-source"),
    pytest.param(ISSUE, _direct, "live_consumer_requirement_source", "issue-contract:#3278",
                 ["required-live-consumer-contract-source-not-proven"], False, id="wrong-issue-source"),
    pytest.param(2731, _direct, "live_consumer_reachability_proven", False,
                 [LIVE_UNPROVEN], False, id="2731-hostless-consumer"),
    pytest.param(1456, _direct, "live_consumer_identity", None,
                 ["required-live-consumer-identity-not-proven"], False, id="1456-no-composition"),
    pytest.param(ISSUE, _direct, "live_consumer_evidence_source", None,
                 ["required-live-consumer-evidence-source-not-proven"], False, id="missing-evidence-source"),
    pytest.param(687, _direct, "live_consumer_evidence_current", False,
                 ["required-live-consumer-evidence-not-current"], False, id="687-stale-publication"),
    pytest.param(2992, _direct, "live_consumer_evidence_kind", "unit-tests",
                 ["required-live-consumer-evidence-not-live-observation"], False, id="2992-no-live-importers"),
    pytest.param(ISSUE, _direct, "live_consumer_observation_binding", None,
                 [LIVE_UNPROVEN], False, id="missing-observation-binding"),
    pytest.param(ISSUE, _direct, "live_consumer_observation_binding", f"other:{IDENTITY}:{ISSUE}",
                 [LIVE_UNPROVEN], False, id="observation-prefix"),
    pytest.param(ISSUE, _direct, "live_consumer_observation_binding",
                 f"observation-digest:live-consumer:other-host:{ISSUE}",
                 [LIVE_UNPROVEN], False, id="observation-identity"),
    pytest.param(ISSUE, _direct, "live_consumer_observation_binding",
                 f"observation-digest:live-consumer:{IDENTITY}:3278",
                 [LIVE_UNPROVEN], False, id="observation-issue"),
    pytest.param(ISSUE, _direct, "live_consumer_observation_binding", NEXT_ACTION_PROSE,
                 [LIVE_UNPROVEN], False, id="observation-prose"),
    pytest.param(ISSUE, _direct, "canonical_pr_readback_binding", None,
                 [PR_UNPROVEN], False, id="unbound-readback"),
    pytest.param(ISSUE, _direct, "canonical_pr_readback_binding", f"other:{ISSUE}",
                 [PR_UNPROVEN], False, id="readback-prefix"),
    pytest.param(ISSUE, _direct, "canonical_pr_readback_binding", "readback-digest:canonical-pr:3278",
                 [PR_UNPROVEN], False, id="readback-issue"),
    pytest.param(ISSUE, _direct, "canonical_pr_readback_binding", NEXT_ACTION_PROSE,
                 [PR_UNPROVEN], False, id="readback-prose"),
    pytest.param(2525, _successor, "successor_issue_number", None,
                 ["residual-live-successor-identity-not-proven"], False, id="missing-successor"),
    pytest.param(2525, _successor, "successor_issue_number", 2525,
                 ["residual-live-successor-identity-not-proven"], False, id="self-successor"),
    pytest.param(2525, _successor, "successor_current", False,
                 ["residual-live-successor-currentness-not-proven"], False, id="stale-successor"),
    pytest.param(2525, _successor, "successor_owns_residual_live_acceptance", False,
                 ["residual-live-successor-ownership-not-proven"], False, id="wrong-successor-owner"),
]


@pytest.mark.parametrize("evidence, reasons, provenance", [
    pytest.param(lambda issue: {}, [DELIVERED], (False, None, False), id="default-repository-only"),
    pytest.param(_direct, [OBSERVED, DELIVERED], (True, "live-consumer-observation", False),
                 id="direct-live"),
    pytest.param(_successor, [DELEGATED, DELIVERED], (False, None, True), id="delegated-live"),
])
def test_mcp_completion_tool_admits_bound_draft(canonical_issue_reader, evidence, reasons, provenance):
    result = _single({**_delivery(ISSUE), **evidence(ISSUE)})
    assert result["completion_admissible"] is True
    assert result["reason_codes"] == reasons
    # The single-route result exposes these independently of the verdict.
    assert result["live_consumer_evidence_current"] is provenance[0]
    assert result["live_consumer_evidence_kind"] == provenance[1]
    assert result["successor_owns_residual_live_acceptance"] is provenance[2]
    assert result["next_action"] == NEXT_ACTION_PROSE
    assert result["agent_os_continuation"]["terminal"] is True
    assert canonical_issue_reader == [(REPOSITORY, ISSUE)]


@pytest.mark.parametrize("issue, evidence, field, changed, reasons, terminal", CASES)
def test_mcp_single_completion_checks_each_input(issue, evidence, field, changed, reasons, terminal):
    values = {**_delivery(issue), **evidence(issue)}
    baseline = _single(values)
    assert baseline["completion_admissible"] is True
    assert baseline["reason_codes"] == [OBSERVED if evidence is _direct else DELEGATED, DELIVERED]

    result = _single({**values, field: changed})
    assert result["completion_admissible"] is terminal
    assert result["agent_os_continuation"]["terminal"] is terminal
    assert result["reason_codes"] == reasons


@pytest.mark.parametrize("issue, evidence, field, changed, reasons, terminal", CASES)
def test_mcp_batch_checks_each_lane_input(issue, evidence, field, changed, reasons, terminal):
    values = {**_delivery(issue), **evidence(issue)}
    sibling_issue = 2600
    sibling = _lane({**_delivery(sibling_issue), **_successor(sibling_issue)})
    reference = _batch(_lane(values), sibling)
    assert reference["terminal"] is True
    assert reference["unfinished_issue_numbers"] == []
    assert [lane["reason_codes"] for lane in reference["lanes"]] == [
        [OBSERVED if evidence is _direct else DELEGATED, DELIVERED],
        [DELEGATED, DELIVERED],
    ]

    result = _batch(_lane({**values, field: changed}), sibling)
    assert result["terminal"] is terminal
    assert result["unfinished_issue_numbers"] == ([] if terminal else [issue])
    assert [(lane["issue_number"], lane["terminal"], lane["reason_codes"]) for lane in result["lanes"]] == [
        (issue, terminal, reasons),
        (sibling_issue, True, [DELEGATED, DELIVERED]),
    ]


@pytest.mark.parametrize("bad_number", [0, -1])
@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_mcp_rejects_invalid_successor_identity(bad_number, batch):
    values = {**_delivery(ISSUE), **_successor(ISSUE)}
    if batch:
        with pytest.raises(ValueError, match=r"^successor_issue_number must be a positive built-in integer$"):
            _batch(_lane({**values, "successor_issue_number": bad_number}))
    else:
        with pytest.raises(ValueError, match=r"^successor_issue_number must be None or a positive built-in integer$"):
            _single({**values, "successor_issue_number": bad_number})


def test_mcp_partial_successor_does_not_override_complete_direct_observation():
    values = {
        **_delivery(ISSUE), **_direct(ISSUE),
        "successor_issue_number": 2673, "successor_current": False,
        "successor_owns_residual_live_acceptance": True,
    }
    single = _single(values)
    assert single["completion_admissible"] is True
    assert single["reason_codes"] == [OBSERVED, DELIVERED]
    batch = _batch(_lane(values))
    assert batch["terminal"] is True
    assert batch["unfinished_issue_numbers"] == []
    assert batch["lanes"][0]["reason_codes"] == [OBSERVED, DELIVERED]


def test_mcp_batch_no_pr_lane_cannot_ignore_required_live_consumer():
    lane = {
        "issue_number": 1386,
        "current_state": "open-external-boundary",
        "repository_gap": "no",
        "implementation_authorized": False,
        "pr_required": "no",
        "no_pr_reason": "external-only",
        "canonical_no_pr_evidence_verified": True,
        "remaining_owner": "ChatGPT Orchestrator",
        **_no_pr_evidence(1386, _NO_PR_BODY),
    }
    reference = _batch(lane)
    assert reference["terminal"] is True
    assert reference["unfinished_issue_numbers"] == []
    assert reference["lanes"][0]["reason_codes"] == [
        "no-pr-terminal:external-only", "no-pr-residual-criteria-owned-by-remaining-owner",
    ]

    result = _batch({**lane, **_direct(1386)})
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [1386]
    assert result["lanes"][0]["terminal"] is False
    assert result["lanes"][0]["reason_codes"] == ["no-pr-lane-live-consumer-required"]
