"""Workflow regression tests for ingress, queues, and sanitized Notion receipts."""
import json
from pathlib import Path
from scripts.agent_os_notion_lessons_write.sanitize_receipt import sanitize

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / ".github" / "workflows"
COMMANDS = (
    "agent-os-governed-invocation.yml", "agent-os-notion-lessons-write.yml",
    "agent-os-notion-read.yml", "agent-os-ckr6.yml",
    "agent-os-ckr6-prewrite.yml", "agent-os-ckr6-autonomous-producer.yml",
)

def test_command_workflows_have_extended_queues():
    for name in COMMANDS:
        text = (FLOW / name).read_text(encoding="utf-8")
        assert text.count("queue: max") == text.count("cancel-in-progress: false"), name
        assert "queue: max" in text

def test_critical_actions_use_pinned_commits():
    for name in COMMANDS:
        text = (FLOW / name).read_text(encoding="utf-8")
        for moving_tag in ("actions/checkout@v7", "actions/setup-python@v7",
                           "actions/upload-artifact@v7", "actions/download-artifact@v7",
                           "google-github-actions/auth@v3",
                           "google-github-actions/setup-gcloud@v3"):
            assert "uses: " + moving_tag not in text, (name, moving_tag)

def test_ingress_rejects_unrelated_comments_up_front():
    text = (FLOW / COMMANDS[0]).read_text(encoding="utf-8")
    assert "startsWith(github.event.comment.body, '/agent-os ')" in text

def test_missing_execution_receipt_is_uncertain(tmp_path):
    (tmp_path / "admission.json").write_text(json.dumps(
        {"status": "admitted", "page_id": "PRIVATE-ID", "request": "PRIVATE-CONTENT"}))
    (tmp_path / "execution-started").touch()
    output = sanitize(tmp_path)
    assert output["status"] == "uncertain"
    assert output["reason_code"] == "execution-incomplete"
    assert output["write_attempts"] == 1
    assert output["safe_to_retry"] is False
    assert "PRIVATE" not in str(output)

def test_reason_fields_cannot_exfiltrate_user_supplied_values(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(
        {"status": "persisted", "reason_code": "secret-token", "write_attempts": 4}))
    output = sanitize(tmp_path)
    assert output["reason_code"] == "other"
    assert output["write_attempts"] is None

def test_all_remote_actions_pinned_to_full_commit_sha():
    """New workflows must not restore movable action tags."""
    import re
    matcher = re.compile(r"^\\s*(?:-\\s*)?uses:\\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([^\\s#]+)", re.MULTILINE)
    for workflow in sorted(FLOW.glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        for match in matcher.finditer(text):
            reference = match.group(2)
            assert re.fullmatch(r"[0-9a-f]{40}", reference), (workflow.name, match.group(0))


def test_refresh_observer_uses_read_only_pr_event_and_trusted_main_checkout():
    content = (FLOW / "agent-os-ckr6-hosted-refresh.yml").read_text(encoding="utf-8")
    assert "  pull_request:\\n" in content
    assert "  pull_request_target:\\n" not in content
    assert "ref: ${{ github.event.repository.default_branch }}" in content
    assert "persist-credentials: false" in content
    assert "permissions: {}" in content


def test_notion_diagnostic_classifies_conflict_without_echoing_private_identifiers(tmp_path):
    (tmp_path / "execution-started").touch()
    (tmp_path / "result.json").write_text(json.dumps({
        "status": "conflict", "reason_code": "stale-revision-refused",
        "page_id": "secret-page-id", "revision": "secret-revision", "write_attempts": 0
    }))
    output = sanitize(tmp_path)
    assert output["status"] == "conflict"
    assert output["reason_code"] == "stale-revision-refused"
    assert output["safe_to_retry"] is False
    assert "secret" not in str(output)
