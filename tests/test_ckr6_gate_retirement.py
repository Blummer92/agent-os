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


def test_existing_owner_pr_comment_reaches_trusted_writer_or_reports_refusal():
    """Pin the existing owner-comment -> prewrite -> writer -> publication route."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text())["jobs"]
    admission = jobs["prewrite-admission"]
    assert "github.actor == 'Blummer92'" in admission["if"]
    assert "github.event.issue.pull_request != null" in admission["if"]
    assert "startsWith(github.event.comment.body, '/agent-os begin-coding ')" in admission["if"]
    commands = "\n".join(step.get("run", "") for step in admission["steps"])
    assert "ckr6_actions_prewrite" in commands
    assert "ckr6_actions_receipt_guard" in commands
    assert "agent-os-ckr6-prewrite-" in str(admission["steps"])
    claim = jobs["hosted-claim"]
    assert {"hosted-guidance", "hosted-preflight"} <= set(claim["needs"])
    assert "needs.hosted-guidance.result == 'success'" in claim["if"]
    coding = jobs["hosted-coding"]
    assert "hosted-claim" in coding["needs"]
    assert "needs.hosted-claim.result == 'success'" in coding["if"]
    assert "github.run_attempt == 1" in coding["if"]
    publish = jobs["hosted-publish"]
    assert "hosted-coding" in publish["needs"]
    assert "ckr6_actions_hosted_writer publish" in str(publish["steps"])
    assert "ckr6_actions_hosted_writer lesson-propose" in str(publish["steps"])


def test_refused_comment_reply_is_bounded_and_not_a_second_writer():
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/agent-os-ckr6-prewrite.yml").read_text())["jobs"]
    notice = jobs["prewrite-refusal-notice"]
    assert notice["needs"] == ["prewrite-admission"]
    assert "needs.prewrite-admission.result == 'failure'" in notice["if"]
    assert "github.actor == 'Blummer92'" in notice["if"]
    assert "github.event.issue.pull_request != null" in notice["if"]
    assert "startsWith(github.event.comment.body, '/agent-os begin-coding ')" in notice["if"]
    assert notice["permissions"] == {"issues": "write", "pull-requests": "write"}
    script = notice["steps"][0]["run"]
    assert "agent-os-prewrite-refused:${GITHUB_RUN_ID}" in script
    assert "grep -Fq" in script
    assert "Writer **not executed**" in script
    assert "actions/runs/${GITHUB_RUN_ID}" in script
    assert "ckr6_actions_hosted_writer" not in script
    assert "AGENT_OS_CKR6_PROVIDER_CREDENTIAL" not in str(notice)
    assert "NOTION_TOKEN" not in str(notice)
    assert jobs["hosted-preflight"]["needs"] == ["prewrite-admission"]
    assert "needs.prewrite-admission.result == 'success'" in jobs["hosted-preflight"]["if"]
