"""Contract for CKR6 task guidance and independent PR-head validation (#4570)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "02_Agent_Overlays/chatgpt-orchestrator.md"
HOST = ROOT / "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_production/host.py"
WORKFLOW = ROOT / ".github/workflows/agent-os-ckr6-mutation-gate.yml"


def test_pr_publication_preserves_task_admission_without_new_keyword_preflight():
    overlay = OVERLAY.read_text(encoding="utf-8")
    assert "### CKR6 after GitHub MCP PR publication (#4570)" in overlay
    assert "Publishing a new PR head does **not**" in overlay
    assert "A changed head invalidates head-bound CI" in overlay
    assert "Failed repairs still require the separate CKR6 failed-repair" in overlay


def test_independent_qa_retained_after_landing_gate_retirement():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "  mutation-gate:" not in workflow
    assert "  execution-service-suite:" in workflow
    assert "  execution-service-baseline-diff:" in workflow
    assert "  ckr6-qa:" in workflow


def test_protected_producer_remains_separate_from_retired_landing_gate():
    overlay = OVERLAY.read_text(encoding="utf-8")
    assert "protected producer and independently authenticated original engineering grant" in overlay
    host = HOST.read_text(encoding="utf-8")
    assert "def refresh_pr_request(" in host
