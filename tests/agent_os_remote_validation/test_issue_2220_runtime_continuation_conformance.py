"""#2220 runtime conformance for the existing Agent OS MCP continuation seam.

This fixture deliberately lives in the already-governed remote-validation suite.
It adds no VM command, ingress vocabulary, retry loop, or continuation mechanism.
The GCE runner executes this exact repository-owned suite and therefore proves
that the runtime checkout can load the real MCP binding and project an unfinished
mission as non-terminal structured continuation evidence.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EXECUTION_SERVICE_SRC = ROOT / "08_Tooling" / "agent-os-execution-service" / "src"
SCHEDULER_SRC = ROOT / "08_Tooling" / "workflow-scheduler" / "src"
MEMORY_SRC = ROOT / "08_Tooling" / "agent-memory-context-manager" / "src"
for source_root in (EXECUTION_SERVICE_SRC, SCHEDULER_SRC, MEMORY_SRC, ROOT):
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))

from agent_os_execution_service import host_github_read_transport
from agent_os_execution_service.mcp_server import classify_agent_os_mission_completion_tool
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

DRAFT_BODY = "assignment_goal: draft-pr-delivery\n"


@pytest.fixture(autouse=True)
def canonical_issue_reader(monkeypatch):
    class Reader:
        def get_issue(self, repository, number):
            assert repository == "Blummer92/agent-os"
            assert number in (2220, 2595)
            return SingleIssueTransportResult(
                SingleIssueTransportOutcome.OK, {"number": number, "body": DRAFT_BODY}
            )

    monkeypatch.setattr(
        host_github_read_transport, "build_host_github_read_transport_from_environment", Reader
    )


def test_vm_runtime_mcp_projects_unfinished_mission_as_non_terminal() -> None:
    result = classify_agent_os_mission_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2220,
        assignment_goal="draft-pr-delivery",
        current_issue_body_digest=issue_body_digest(DRAFT_BODY),
        branch_exists=True,
        implementation_commit_count=1,
        draft_pr_exists=False,
        canonical_pr_readback_verified=False,
        capable_route_available=True,
        subordinate_writes_only=False,
    )

    assert result["completion_admissible"] is False
    assert result["reason_codes"] == ["draft-pr-not-proven"]
    assert result["next_action"] == "continue-same-lineage-on-capable-implementation-route"
    continuation = result["agent_os_continuation"]
    assert continuation["terminal"] is False
    assert continuation["blocked"] is False
    assert continuation["stalled"] is False
    assert continuation["action"] == "continue-same-lineage-on-capable-implementation-route"
    assert continuation["execution_authorized"] is False
    assert continuation["github_writes_authorized"] is False
    assert continuation["side_effects_performed"] is False


def test_vm_runtime_mcp_subordinate_bug_capture_cannot_terminate_red_pr_repair() -> None:
    result = classify_agent_os_mission_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2595,
        assignment_goal="draft-pr-delivery",
        current_issue_body_digest=issue_body_digest(DRAFT_BODY),
        canonical_pr_readback_binding="readback-digest:canonical-pr:2595",
        branch_exists=True,
        implementation_commit_count=1,
        draft_pr_exists=True,
        canonical_pr_readback_verified=True,
        capable_route_available=True,
        subordinate_writes_only=True,
    )

    assert result["completion_admissible"] is False
    assert result["reason_codes"] == ["subordinate-write-is-not-parent-completion"]
    assert result["next_action"] == "continue-same-lineage-on-capable-implementation-route"
    continuation = result["agent_os_continuation"]
    assert continuation["terminal"] is False
    assert continuation["blocked"] is False
    assert continuation["stalled"] is False
    assert continuation["action"] == "continue-same-lineage-on-capable-implementation-route"
    assert continuation["execution_authorized"] is False
    assert continuation["github_writes_authorized"] is False
    assert continuation["side_effects_performed"] is False


def test_vm_runtime_mcp_projects_completed_delivery_as_terminal() -> None:
    result = classify_agent_os_mission_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2220,
        assignment_goal="draft-pr-delivery",
        current_issue_body_digest=issue_body_digest(DRAFT_BODY),
        branch_exists=True,
        implementation_commit_count=1,
        draft_pr_exists=True,
        canonical_pr_readback_verified=True,
        canonical_pr_readback_binding="readback-digest:canonical-pr:2220",
        capable_route_available=True,
        subordinate_writes_only=False,
    )

    assert result["completion_admissible"] is True
    assert result["reason_codes"] == ["canonical-implementation-delivery-proven"]
    continuation = result["agent_os_continuation"]
    assert continuation["terminal"] is True
    assert continuation["blocked"] is False
    assert continuation["action"] == ""
