"""Regression for #4570: retire post-commit CKR6 gate without losing QA."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ckr6_pr_workflow_keeps_qa_without_mutation_gate():
    workflow = (ROOT / ".github/workflows/agent-os-ckr6-mutation-gate.yml").read_text()
    assert "  mutation-gate:" not in workflow
    assert "python -m agent_os_execution_service.ckr6_mutation_gate" not in workflow
    assert "  execution-service-suite:" in workflow
    assert "  execution-service-baseline-diff:" in workflow
    assert "  ckr6-qa:" in workflow
    assert "CKR6 exact-ID full-suite baseline comparison" in workflow
    assert "CKR6 focused independent QA (exact head)" in workflow


def test_ckr6_issue_comment_workflow_preserves_preflight_without_gate_rerun():
    workflow = (ROOT / ".github/workflows/agent-os-ckr6.yml").read_text()
    assert "  classify:" in workflow
    assert "  execute:" in workflow
    assert "  report-failure:" in workflow
    assert "  native-assessment:" in workflow
    assert "  revalidate-after-postback:" not in workflow
    assert "ckr6_gate_revalidate --postback-complete" not in workflow


def test_host_does_not_require_post_commit_ckr6_request():
    overlay = (ROOT / "02_Agent_Overlays/chatgpt-orchestrator.md").read_text()
    assert "Publishing a new PR head does **not**" in overlay
    assert "PR-head** mutation gate" not in overlay
    assert "The mutation gate requires a trusted GitHub Actions" not in overlay
    assert "Failed repairs still require the separate CKR6 failed-repair" in overlay
    assert "### CKR6 after GitHub MCP PR publication (#4570)" in overlay


def test_required_aggregate_is_not_replaced_by_ckr6_landing_gate():
    publisher = (ROOT / "scripts/agent_os_trusted_status_publisher.py").read_text()
    validation = (ROOT / ".github/workflows/agent-os-validation.yml").read_text()
    assert 'SOURCE_PATH = contract.VALIDATION_WORKFLOW_PATH' in publisher
    assert 'agent-os/authoritative-aggregate' in validation
