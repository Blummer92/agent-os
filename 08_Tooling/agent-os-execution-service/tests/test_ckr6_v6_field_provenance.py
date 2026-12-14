"""Exhaustive synthetic coverage of the finite CKR6 v6 field states."""
from __future__ import annotations

from itertools import product

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

NOTION_53 = "https://www.notion.so/" + "c" * 32
NOTION_54 = "https://www.notion.so/" + "d" * 32
STATUSES = (
    "verified", "url-unavailable", "reader-unavailable", "read-failed",
    "revision-mismatch", "digest-mismatch", "record-invalid", "lesson-not-eligible",
)


def _payload():
    return {
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "issue_number": 4308, "status": "sufficient", "request_comment_id": 777,
        "selected_lesson_ids": ["LL-53", "LL-54"],
        "selected_lessons": [
            {"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]},
            {"lesson_id": "LL-54", "selection_reason_codes": ["exact-library-match"]},
        ],
    }


def _projection(s53, s54, anchor):
    value = {
        "pr": 4308, "issue": 4190, "head": "a" * 40, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {},
        "readback": {"LL-53": s53, "LL-54": s54},
    }
    if s53 == "verified":
        value["sources"]["LL-53"] = [NOTION_53]
    if s54 == "verified":
        value["sources"]["LL-54"] = [NOTION_54]
    if anchor:
        value["anchors"] = [{
            "lesson": "LL-53", "path": "pkg/bridge.py",
            "kind": "function_definition", "name": "refresh",
            "start": 1, "end": 3, "changed_line": 1, "blob": "d" * 40,
        }]
    return value


def test_v6_independent_field_provenance_and_roundtrip():
    for s53, s54, anchor in product(STATUSES, STATUSES, (False, True)):
        payload = _payload()
        signed = evidence.seal_source_projection(
            _projection(s53, s54, anchor), payload, "qualification-test-token",
        )
        assert evidence.verify_source_projection(signed, payload, "qualification-test-token")
        original = {k: v for k, v in payload.items() if k != "request_comment_id"}
        body = bridge.serialize_ckr6_result_comment(
            original, request_comment_id=777,
            presentation_card=True, card_projection=signed,
        )
        assert "agent-os-ckr6-card-data:v6" in body
        assert bridge.parse_ckr6_result_comment(body) == payload
        for lesson_id, status, notion in (
            ("LL-53", s53, NOTION_53), ("LL-54", s54, NOTION_54)
        ):
            link = f"[Lesson {lesson_id} · Notion]({notion})"
            if status == "verified":
                assert link in body
            else:
                assert link not in body
                assert f"- `{lesson_id}` · " in body
        if s53 != "verified" or s54 != "verified":
            assert "Resolve unverified selected-lesson source readbacks" in body
            assert "**Independent QA:** Not verified" in body
        if anchor:
            assert "pkg/bridge.py#L1" in body
            if s53 == "verified":
                assert "Inspect verified changed line 1" in body
            else:
                assert "Changed code line 1 in `pkg/bridge.py` is verified" in body
                assert ("The Notion source has not been verified for this selection. "
                        "Changed code line 1") in body


def test_v6_signed_readback_cannot_be_relabelled():
    for s53, s54, anchor in product(STATUSES, STATUSES, (False, True)):
        payload = _payload()
        signed = evidence.seal_source_projection(
            _projection(s53, s54, anchor), payload, "qualification-test-token",
        )
        changed = {**signed, "readback": dict(signed["readback"])}
        changed["readback"]["LL-53"] = (
            "reader-unavailable" if s53 == "verified" else "verified"
        )
        assert not evidence.verify_source_projection(
            changed, payload, "qualification-test-token",
        )
