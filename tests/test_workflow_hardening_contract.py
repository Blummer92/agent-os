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
