"""Hosted offline smoke: exercise the real PR-4 CLI in the CKR6 comparison lane."""

import json
import runpy
from pathlib import Path

from agent_memory_context_manager.lesson_fts5_replay import main
from agent_os_execution_service.ckr6_github_bridge import _request, parse_envelope


def test_pr4_cli_replays_canonical_snapshot_with_real_fts5(tmp_path, capsys):
    # Reuse PR-4's synthetic capture fixtures instead of creating a competing
    # snapshot format. The frozen historical replay and its data stay untouched.
    helpers = runpy.run_path(str(
        Path(__file__).resolve().parents[2]
        / "agent-memory-context-manager/tests/test_lesson_fts5_shadow.py"
    ))
    envelope = {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4319,
        "task_reference": "Synthetic offline comparison",
        "library_hints": ["sqlite"],
        "capability_keywords": ["duplicate validators"],
        "specialized_knowledge_required": True,
    }
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(envelope), encoding="utf-8")
    lesson_row = helpers["_notion_row"]
    pin = helpers["_capture"](tmp_path, _request(parse_envelope(envelope)), [{
        "results": [lesson_row(1, "sqlite"), lesson_row(2, "Duplicate validators", area="Governance")],
        "has_more": False,
        "next_cursor": None,
    }])
    assert main([
        "--request", str(request_file), "--snapshot", str(tmp_path),
        "--approved-receipt-sha256", pin,
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "offline-observation-only"
    assert report["state"] == "scored"
    assert report["baseline_status"] == "sufficient"
    assert report["baseline_ids"] == report["shadow_ids"] == ["LL-1"]
    assert report["unqualified_lexical_leads"] == ["LL-2"]

    assert main([
        "--request", str(request_file), "--snapshot", str(tmp_path),
        "--approved-receipt-sha256", "0" * 64,
    ]) == 2
    denied = json.loads(capsys.readouterr().out)
    assert denied["state"] == "unscorable"
    assert denied["reason"] == "snapshot-evidence-invalid-or-incomplete"
    assert denied["baseline_ids"] == denied["shadow_ids"] == []


def test_pr4_cli_malformed_envelope_is_bounded_not_scored(tmp_path, capsys):
    """The real execution-service parser rejects invalid requests without scoring."""
    request_file = tmp_path / "request.json"
    request_file.write_text('{"operation":"unapproved-task"}', encoding="utf-8")
    assert main([
        "--request", str(request_file), "--snapshot", str(tmp_path),
        "--approved-receipt-sha256", "0" * 64,
    ]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "offline-observation-only"
    assert (report["state"], report["reason"]) == (
        "unscorable", "offline-request-invalid",
    )
    assert report["baseline_ids"] == report["shadow_ids"] == []
