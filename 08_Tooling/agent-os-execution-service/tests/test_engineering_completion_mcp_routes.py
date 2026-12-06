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
    assert result["completion_admissible"] is True
    assert result["agent_os_continuation"]["terminal"] is True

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
