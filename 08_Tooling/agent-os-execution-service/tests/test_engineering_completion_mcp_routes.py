"""MCP single and batch routes cannot terminalize incomplete engineering."""
from agent_os_execution_service import mcp_server

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
BODY = "b" * 64

def snapshot():
    return {"repository": REPO, "issue_number": 4400, "issue_body_digest": BODY,
            "status": "incomplete", "criteria": [
                {"index": 1, "identity": "producer", "disposition": "satisfied",
                 "reason_code": "criterion-satisfied", "evidence": ["verified-producer"]},
                {"index": 2, "identity": "consumer", "disposition": "missing",
                 "reason_code": "evidence-missing", "evidence": ["missing-consumer"]}]}

def proof():
    return {"repository": REPO, "issue_number": 4400, "branch_exists": True,
            "implementation_commit_count": 1, "draft_pr_exists": True,
            "canonical_pr_readback_verified": True,
            "canonical_pr_readback_binding": "readback:4400",
            "capable_route_available": True, "subordinate_writes_only": False,
            "satisfaction": snapshot(), "current_issue_body_digest": BODY,
            "current_pr_head_sha": HEAD, "satisfaction_head_sha": HEAD,
            "validation_status": "passed", "validation_head_sha": HEAD,
            "independent_qa_status": "passed", "independent_qa_head_sha": HEAD}

def test_mcp_single_default_criterion_gap_is_nonterminal():
    result = mcp_server.classify_agent_os_mission_completion_tool(**proof())
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["agent_os_continuation"]["action"] == "reconcile-unresolved-assignment-criteria"
    assert result["unresolved_criteria"] == ["2:consumer:missing"]

def test_mcp_draft_only_terminal_with_identical_pr_evidence():
    result = mcp_server.classify_agent_os_mission_completion_tool(**proof(), assignment_goal="draft-pr-delivery")
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert "canonical-assignment-unavailable" in result["reason_codes"]

def test_mcp_batch_reuses_same_gate_and_surfaces_unfinished():
    one = proof()
    one.update({"current_state": "open-ready", "repository_gap": "yes",
                "implementation_authorized": True, "pr_required": "yes",
                "pr_number": 4401, "remaining_owner": "GitHub Service Agent"})
    one.pop("repository")
    batch = mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPO, issue_number=4402, lane_evidence=[one])
    assert batch["terminal"] is False
    assert batch["unfinished_issue_numbers"] == [4400]
    assert batch["lanes"][0]["unresolved_criteria"] == ["2:consumer:missing"]
    assert batch["lanes"][0]["next_action"] == "reconcile-unresolved-assignment-criteria"

def test_mcp_rejects_omitted_consumer_even_with_matching_caller_digest(monkeypatch):
    from agent_os_execution_service.host_github_read_transport import HostGitHubReadTransport
    from scripts.agent_os_candidate_packet_live_input import (
        SingleIssueTransportOutcome, SingleIssueTransportResult,
    )
    from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
    from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
    body = "## Acceptance criteria\\n- [ ] producer\\n- [ ] consumer\\n"
    entries = parse_criteria_section(body)
    digest = issue_body_digest(body)
    class Reader:
        def get_issue(self, repository, number):
            return SingleIssueTransportResult(
                outcome=SingleIssueTransportOutcome.OK,
                item={"number": number, "body": body},
            )
    monkeypatch.setattr(
        "agent_os_execution_service.host_github_read_transport.build_host_github_read_transport_from_environment",
        lambda: Reader(),
    )
    only_producer = {"repository": REPO, "issue_number": 4400,
        "issue_body_digest": digest, "status": "complete",
        "criteria": [{"index": 1, "identity": entries[0].identity,
            "disposition": "satisfied", "reason_code": "criterion-satisfied",
            "evidence": ["current-producer"]}]}
    args = proof()
    args.update(satisfaction=only_producer, current_issue_body_digest=digest)
    single = mcp_server.classify_agent_os_mission_completion_tool(**args)
    assert single["completion_admissible"] is False
    assert single["agent_os_continuation"]["terminal"] is False
    assert f"2:{entries[1].identity}:missing" in single["unresolved_criteria"]
    lane = dict(args)
    lane.pop("repository")
    lane.update(current_state="open-ready", repository_gap="yes",
        implementation_authorized=True, pr_required="yes", pr_number=4401,
        remaining_owner="GitHub Service Agent")
    batch = mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPO, issue_number=4402, lane_evidence=[lane])
    assert batch["terminal"] is False
    assert f"2:{entries[1].identity}:missing" in batch["lanes"][0]["unresolved_criteria"]


def test_mcp_cannot_disable_required_qa_or_forge_pass(monkeypatch):
    from scripts.agent_os_candidate_packet_live_input import (
        SingleIssueTransportOutcome, SingleIssueTransportResult,
    )
    from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
    from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
    body = "## Acceptance criteria\\n- [ ] producer\\n"
    entry = parse_criteria_section(body)[0]
    digest = issue_body_digest(body)
    class Reader:
        def get_issue(self, repository, number):
            return SingleIssueTransportResult(
                outcome=SingleIssueTransportOutcome.OK,
                item={"number": number, "body": body},
            )
    monkeypatch.setattr(
        "agent_os_execution_service.host_github_read_transport.build_host_github_read_transport_from_environment",
        lambda: Reader(),
    )
    args = proof()
    args.update(satisfaction={"repository": REPO, "issue_number": 4400,
        "issue_body_digest": digest, "status": "complete",
        "criteria": [{"index": 1, "identity": entry.identity,
            "disposition": "satisfied", "reason_code": "criterion-satisfied",
            "evidence": ["current-producer"]}]},
        current_issue_body_digest=digest, independent_qa_required=False,
        independent_qa_status="passed", validation_status="passed")
    result = mcp_server.classify_agent_os_mission_completion_tool(**args)
    assert not result["completion_admissible"]
    assert "assignment-qa-requirement-not-canonical" in result["reason_codes"]
    args["independent_qa_required"] = True
    result = mcp_server.classify_agent_os_mission_completion_tool(**args)
    assert not result["completion_admissible"]
    assert "required-validation-not-passed" in result["reason_codes"]
    assert "independent-qa-not-passed" in result["reason_codes"]
