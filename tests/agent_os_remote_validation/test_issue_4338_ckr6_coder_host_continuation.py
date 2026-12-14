"""#4338: bounded repository-side CKR6/Coder continuation seam canary.

The real MCP mission-completion tool produces the structured decision; the
real Claude Stop hook entrypoint consumes it. The Stop event itself is MODELED,
not captured from a live Coder/ChatGPT host. A block response is NOT evidence
that a native host consumed it or automatically dispatched another action.
No Notion lesson text is copied here, and the source-read check is separate.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for source_root in (
    ROOT / "08_Tooling" / "agent-os-execution-service" / "src",
    ROOT / "08_Tooling" / "workflow-scheduler" / "src",
    ROOT / "08_Tooling" / "agent-memory-context-manager" / "src",
    ROOT,
):
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))

from agent_os_execution_service import host_github_read_transport
from agent_os_execution_service.mcp_server import classify_agent_os_mission_completion_tool
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

ISSUE = 4338
REPO = "Blummer92/agent-os"
ISSUE_BODY = "assignment_goal: draft-pr-delivery\n"
STOP_ENTRYPOINT = ROOT / "scripts" / "agent-os-execution-interface-preflight.py"
HOST_STOP = {
    "session_id": "modeled-4338",
    "transcript_path": "/tmp/modeled-4338.jsonl",
    "cwd": str(ROOT),
    "hook_event_name": "Stop",
    "stop_hook_active": False,
}


@pytest.fixture(autouse=True)
def canonical_issue_reader(monkeypatch):
    class Reader:
        def get_issue(self, repository, number):
            assert (repository, number) == (REPO, ISSUE)
            return SingleIssueTransportResult(
                SingleIssueTransportOutcome.OK,
                {"number": number, "body": ISSUE_BODY},
            )

    monkeypatch.setattr(
        host_github_read_transport,
        "build_host_github_read_transport_from_environment",
        Reader,
    )


def mission(*, subordinate: bool, capable: bool, delivered: bool = False):
    return classify_agent_os_mission_completion_tool(
        repository=REPO,
        issue_number=ISSUE,
        assignment_goal="draft-pr-delivery",
        current_issue_body_digest=issue_body_digest(ISSUE_BODY),
        branch_exists=True,
        implementation_commit_count=1,
        draft_pr_exists=delivered,
        canonical_pr_readback_verified=delivered,
        canonical_pr_readback_binding=(
            f"readback-digest:canonical-pr:{ISSUE}" if delivered else None
        ),
        capable_route_available=capable,
        subordinate_writes_only=subordinate,
    )


def stop(payload):
    return subprocess.run(
        [sys.executable, str(STOP_ENTRYPOINT), "--hook", "stop"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
        check=False,
    )


def test_intermediate_reconciliation_survives_mcp_to_real_stop_entrypoint():
    result = mission(subordinate=True, capable=True)
    assert result["completion_admissible"] is False
    assert result["reason_codes"] == [
        "draft-pr-not-proven",
        "subordinate-write-is-not-parent-completion",
    ]
    continuation = result["agent_os_continuation"]
    assert (continuation["terminal"], continuation["blocked"], continuation["stalled"]) == (
        False, False, False,
    )
    action = "continue-same-lineage-on-capable-implementation-route"
    assert continuation["action"] == result["next_action"] == action
    assert all(continuation[field] is False for field in (
        "execution_authorized", "github_writes_authorized", "side_effects_performed"
    ))

    # Modeled host forwarding: actual tool output crosses the subprocess seam,
    # rather than a separately hand-authored continuation dictionary.
    forwarded = stop({**HOST_STOP, "agent_os_continuation": continuation})
    assert (forwarded.returncode, forwarded.stderr) == (0, "")
    response = json.loads(forwarded.stdout)
    assert response["decision"] == "block"
    assert action in response["reason"]
    assert "grant no implementation" in response["reason"]

    # Real host must forward the field. Without that forwarding the repository
    # cannot force another turn; the hook is inert and must not invent action.
    not_forwarded = stop(HOST_STOP)
    assert (not_forwarded.returncode, not_forwarded.stdout) == (0, "")
    reentry = stop({
        **HOST_STOP, "stop_hook_active": True,
        "agent_os_continuation": continuation,
    })
    assert (reentry.returncode, reentry.stdout) == (0, "")


@pytest.mark.parametrize(
    ("subordinate", "capable", "delivered", "terminal", "blocked"),
    [
        (False, True, True, True, False),
        (True, False, False, False, True),
    ],
    ids=["completed-parent", "genuine-capability-blocker"],
)
def test_terminal_and_blocked_controls_never_reenter(
    subordinate, capable, delivered, terminal, blocked,
):
    result = mission(
        subordinate=subordinate, capable=capable, delivered=delivered,
    )
    assert result["completion_admissible"] is terminal
    continuation = result["agent_os_continuation"]
    assert (continuation["terminal"], continuation["blocked"]) == (
        terminal, blocked,
    )
    if terminal:
        assert continuation["action"] == ""
        assert result["reason_codes"] == [
            "canonical-implementation-delivery-proven",
        ]
    else:
        assert result["next_action"] == (
            "report-exact-patch-capability-blocker-without-completion-claim"
        )
        assert "subordinate-write-is-not-parent-completion" in result["reason_codes"]
    outcome = stop({**HOST_STOP, "agent_os_continuation": continuation})
    assert (outcome.returncode, outcome.stdout) == (0, "")
