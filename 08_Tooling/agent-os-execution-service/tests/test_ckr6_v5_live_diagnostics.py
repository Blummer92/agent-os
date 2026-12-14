"""Verify the real execute CLI's finite v5 diagnostic and fallback behavior.

These tests use synthetic selections, never a real Notion page or credential.
Legacy receipt/version compatibility remains covered by the existing tests.
"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge


NOTION_URL = "https://www.notion.so/" + "a" * 32


def _result():
    return {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4332,
        "status": "sufficient",
        "selected_lesson_ids": ["LL-82"],
        "selected_lessons": [{
            "lesson_id": "LL-82",
            "selection_reason_codes": ["applicability-evidence-text-match"],
            "source_revision": "2026-12-11T04:19:00.000Z",
            "guidance_sha256": "b" * 64,
        }],
    }


def _execute(monkeypatch, tmp_path, capsys, *, enabled, projection):
    event = {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 4332},
        "comment": {
            "id": 777,
            "user": {"login": "Blummer92"},
            "body": bridge.COMMAND_PREFIX + json.dumps({
                "operation": "issue-start",
                "repository": "Blummer92/agent-os",
                "issue_number": 4332,
                "task_reference": "Issue 4332 lesson card verification",
                "specialized_knowledge_required": True,
            }, separators=(",", ":")),
        },
    }
    source = tmp_path / "event.json"
    source.write_text(json.dumps(event), encoding="utf-8")
    result_file = tmp_path / "result.json"
    evidence_file = tmp_path / "evidence.json"
    monkeypatch.setattr(sys, "argv", [
        "ckr6", "--phase", "execute", "--event", str(source),
        "--repository", "Blummer92/agent-os", "--allowed-actor", "Blummer92",
        "--retrieval-required", "true", "--output", str(result_file),
        "--card-evidence", str(evidence_file),
    ])
    monkeypatch.setattr(bridge, "execute_envelope", lambda *args, **kw: _result())
    monkeypatch.setattr(
        bridge, "resolve_lesson_read_route",
        lambda: SimpleNamespace(execute_read=lambda _: None),
    )
    monkeypatch.setattr(evidence, "github_reader", lambda *a, **kw: object())
    monkeypatch.setattr(evidence, "build_projection", projection)
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-secret-must-not-appear")
    if enabled:
        monkeypatch.setenv("AGENT_OS_CKR6_SOURCE_V5", "enabled")
    else:
        monkeypatch.delenv("AGENT_OS_CKR6_SOURCE_V5", raising=False)

    assert bridge.main() == 0
    stderr = capsys.readouterr().err
    assert "synthetic-secret-must-not-appear" not in stderr
    assert "https://www.notion.so/" not in stderr
    assert "LL-82" not in stderr
    assert json.loads(result_file.read_text(encoding="utf-8")) == _result()
    return stderr, evidence_file


def test_v5_disabled_has_explicit_reason_and_does_not_read_selected_rows(
    monkeypatch, tmp_path, capsys,
):
    def forbidden(*args):
        raise AssertionError("source reader invoked while v5 disabled")

    stderr, output = _execute(
        monkeypatch, tmp_path, capsys, enabled=False, projection=forbidden,
    )
    assert "ckr6-card: v5-disabled" in stderr
    assert "projection-collection-unavailable" not in stderr
    assert not output.exists()


@pytest.mark.parametrize("status", [
    "reader-unavailable", "read-failed", "revision-mismatch",
    "digest-mismatch", "url-unavailable", "record-invalid", "lesson-not-eligible",
])
def test_v5_readback_failures_are_distinct_redacted_and_non_authorizing(
    monkeypatch, tmp_path, capsys, status,
):
    def projection(*args):
        return {
            "issue": 4332, "request": 777,
            "sources": {},
            "readback": {"LL-82": status},
        }

    stderr, output = _execute(
        monkeypatch, tmp_path, capsys, enabled=True, projection=projection,
    )
    assert "ckr6-card: source-readback:" + status in stderr
    assert "projection-collection-unavailable" not in stderr
    sealed = json.loads(output.read_text(encoding="utf-8"))
    assert sealed["readback"] == {"LL-82": status}
    assert sealed["sources"] == {}
    payload = {**_result(), "request_comment_id": 777}
    assert evidence.validate_projection(sealed, payload) == sealed
    card = bridge.serialize_ckr6_result_comment(
        _result(), request_comment_id=777, presentation_card=True,
        card_projection=sealed,
    )
    assert "card-data:v5 " in card
    assert "Lesson LL-82 \\u00b7 Notion](" not in card
    assert bridge.parse_ckr6_result_comment(card) == payload


def test_v5_verified_requires_clickable_notion_url_and_binds_to_result(
    monkeypatch, tmp_path, capsys,
):
    def projection(*args):
        return {
            "issue": 4332, "request": 777,
            "sources": {"LL-82": [NOTION_URL]},
            "readback": {"LL-82": "verified"},
        }

    stderr, output = _execute(
        monkeypatch, tmp_path, capsys, enabled=True, projection=projection,
    )
    assert "ckr6-card: source-readback:verified" in stderr
    assert "projection-collection-unavailable" not in stderr
    sealed = json.loads(output.read_text(encoding="utf-8"))
    payload = {**_result(), "request_comment_id": 777}
    assert evidence.verify_source_projection(
        sealed, payload, "synthetic-secret-must-not-appear",
    )
    card = bridge.serialize_ckr6_result_comment(
        _result(), request_comment_id=777, presentation_card=True,
        card_projection=sealed,
    )
    assert "card-data:v5 " in card
    assert "[Lesson LL-82 \\u00b7 Notion](" + NOTION_URL + ")" in card
    assert "The lesson's documented applicability evidence matched this task" in card
    assert bridge.parse_ckr6_result_comment(card) == payload


def test_v5_invalid_status_diagnostic_never_echoes_untrusted_details(
    monkeypatch, tmp_path, capsys,
):
    def projection(*args):
        return {
            "issue": 4332, "request": 777,
            "sources": {},
            "readback": {"LL-82": "private-provider-message"},
        }

    stderr, output = _execute(
        monkeypatch, tmp_path, capsys, enabled=True, projection=projection,
    )
    assert "ckr6-card: source-diagnostic-unavailable" in stderr
    assert "ckr6-card: projection-collection-unavailable" in stderr
    assert "private-provider-message" not in stderr
    assert not output.exists()
