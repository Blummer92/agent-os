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

ROOT = Path(__file__).resolve().parents[2]
EXECUTION_SERVICE_SRC = ROOT / "08_Tooling" / "agent-os-execution-service" / "src"
SCHEDULER_SRC = ROOT / "08_Tooling" / "workflow-scheduler" / "src"
MEMORY_SRC = ROOT / "08_Tooling" / "agent-memory-context-manager" / "src"
for source_root in (EXECUTION_SERVICE_SRC, SCHEDULER_SRC, MEMORY_SRC, ROOT):
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))

from tests.completion_fixtures import (
    CONTINUE_ACTION, DRAFT, DRAFT_ACTION, DRAFT_REASONS, assert_projection, call_mcp_single, green_admission,
)


def test_vm_runtime_mcp_projects_unfinished_mission_as_non_terminal(monkeypatch) -> None:
    proof = green_admission(2220, goal=DRAFT, draft_pr_exists=False)
    assert_projection(
        call_mcp_single(monkeypatch, proof), action=CONTINUE_ACTION, reasons=("draft-pr-not-proven",),
    )


def test_vm_runtime_mcp_subordinate_bug_capture_cannot_terminate_red_pr_repair(monkeypatch) -> None:
    proof = green_admission(2595, goal=DRAFT, subordinate_writes_only=True)
    assert_projection(
        call_mcp_single(monkeypatch, proof), action=CONTINUE_ACTION,
        reasons=("subordinate-write-is-not-parent-completion",),
    )


def test_vm_runtime_mcp_projects_completed_delivery_as_terminal(monkeypatch) -> None:
    result = call_mcp_single(monkeypatch, green_admission(2220, goal=DRAFT))
    assert_projection(result, complete=True, action=DRAFT_ACTION, reasons=DRAFT_REASONS)
