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
        assert "agent-os-ckr6-card-data:v10 " in body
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


def test_selection_evidence_preserves_legacy_v6_bytes_and_receipt():
    from hashlib import sha256

    payload = _payload()
    for row in payload["selected_lessons"]:
        row["selection_reason_codes"] = ["applicability-evidence-text-match"]
    original = {k: v for k, v in payload.items() if k != "request_comment_id"}
    signed = evidence.seal_source_projection(
        _projection("verified", "verified", False), payload, "qualification-test-token",
    )
    # New cards use v10; readers still render historical v6 comments with
    # the explicit legacy header, which must keep main's golden bytes.
    legacy = bridge._card_result_body(
        payload, bridge._canonical_result_json(payload), projection=signed,
        v5=False, v6=True, compact_header=False, lifecycle=False,
    )
    # Golden bytes from main's v6 renderer before adding per-lesson evidence.
    assert sha256(legacy.encode()).hexdigest() == "12267096d91bc1bbf3b91e4b267f768dedc90aac9548ced44eb189c85ced4573"
    assert bridge.parse_ckr6_result_comment(legacy) == payload


def test_enabled_postback_shows_only_authenticated_case_evidence(monkeypatch, tmp_path):
    import io
    import json
    import sys
    import urllib.request
    from copy import deepcopy
    from types import SimpleNamespace

    from agent_memory_context_manager.coding_knowledge_selection import (
        CodingKnowledgeCandidate, KnowledgeCurrentness, select_coding_knowledge,
    )
    from agent_os_execution_service.issue_start_lesson_preflight import selected_lesson_provenance

    token = "qualification-test-token"
    payload = _payload()
    payload["selected_lessons"][0]["selection_reason_codes"] = ["applicability-evidence-text-match"]
    original = {k: v for k, v in payload.items() if k != "request_comment_id"}
    repo = payload["repository"]
    request = {
        "operation": "issue-start", "repository": repo, "issue_number": 4308,
        "task_reference": "Review PR #4308 at " + "a" * 40,
        "specialized_knowledge_required": True,
        "capability_keywords": ["pagination cursor"],
    }
    event = {
        "repository": {"full_name": repo},
        "issue": {"number": 4308, "pull_request": {}},
        "comment": {"id": 777, "user": {"login": "Blummer92"},
                    "body": bridge.COMMAND_PREFIX + json.dumps(request)},
    }
    envelope = bridge.envelope_from_event(event, expected_repository=repo, allowed_actor="Blummer92")
    ck_request = bridge._request(envelope)
    revision = "2026-12-10T14:04:00Z"
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-53", source_system="notion", source_revision=revision,
        currentness=KnowledgeCurrentness.CURRENT, name="Catalogue check", ecosystem="python",
        library_name=None, capability_kind="validation", applicability_cases=("pagination cursor",),
    )
    selection = select_coding_knowledge(ck_request, (candidate,))
    packet = SimpleNamespace(selection=selection)
    record = selected_lesson_provenance(packet, match_request=ck_request)[0]
    assert record["matched_cases"] == [{"case_index": 0, "source_revision": revision}]
    assert record["matched_terms"] == ["cursor", "pagination"]
    assert "matched_cases" not in selected_lesson_provenance(packet)[0]
    payload["selected_lessons"][0]["source_revision"] = revision
    case = evidence._public_selection_match(ck_request, record, 1)
    assert case is not None
    assert evidence._public_selection_match(ck_request, {**record, "matched_terms": ["cursor", "foreign"]}, 1) is None

    view = _projection("verified", "verified", False)
    monkeypatch.setattr(evidence, "github_reader", lambda *_: object())
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: view)
    monkeypatch.setattr(evidence, "observe_exact_head_technical_ci", lambda *_: None)
    monkeypatch.setenv("GITHUB_TOKEN", token)
    monkeypatch.setenv("AGENT_OS_CKR6_SOURCE_V5", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_COMBINED_V6", "enabled")
    bodies = []

    def http(req, **_kwargs):
        assert req.get_method() == "POST"
        bodies.append(json.loads(req.data)["body"])
        return io.BytesIO(b'{"id":999}')

    monkeypatch.setattr(urllib.request, "urlopen", http)
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps(event))
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(original))
    evidence_file = tmp_path / "evidence.json"
    monkeypatch.setattr(sys, "argv", [
        "ckr6", "--phase", "postback", "--repository", repo, "--event", str(event_file),
        "--result", str(result_file), "--result-card", "--card-evidence", str(evidence_file),
    ])

    def post(projection):
        evidence_file.write_text(json.dumps(projection))
        assert bridge.main() == 0
        assert bridge.parse_ckr6_result_comment(bodies[-1]) == payload
        return bodies[-1]

    legacy = post(evidence.seal_source_projection(view, payload, token))
    assert "ckr6-card-data:v10 " in legacy
    assert "**Matched case:**" not in legacy
    rich = evidence.seal_source_projection({**view, "match_basis": {"LL-53": case}}, payload, token)
    explanation = post(rich)
    assert "ckr6-card-data:v10 " in explanation
    assert "**Matched case:** 1" in explanation
    assert "**Matched task terms:** " + ", ".join(chr(96) + term + chr(96) for term in ("cursor", "pagination")) in explanation
    for field in ("matched_cases", "matched_terms", "revision", "source"):
        changed = deepcopy(rich)
        if field == "source":
            changed["sources"]["LL-53"] = [NOTION_54]
        elif field == "revision":
            changed["match_basis"]["LL-53"]["matched_cases"][0]["source_revision"] = "other-revision"
        else:
            changed["match_basis"]["LL-53"].pop(field)
        fallback = post(changed)
        assert "**Why selected:** The lesson's documented applicability evidence matched this task." in fallback
        assert "**Matched case:**" not in fallback
        assert "**Matched task terms:**" not in fallback


def test_issue_start_passes_original_per_lesson_trace_without_changing_receipt(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace

    from ckr_v2_fixtures import notion_row

    rows = [notion_row(53, title="Pagination lesson"), notion_row(54, title="Receipt lesson")]
    for row, case in zip(rows, ("pagination cursor", "receipt authenticity")):
        row["properties"]["Supporting Cases"] = {
            "type": "rich_text",
            "rich_text": [{"type": "text", "text": {"content": case}}],
        }

    def read(_query):
        return {"results": deepcopy(rows), "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "issue_number": 4190, "task_reference": "Review PR #4308 at " + "a" * 40,
        "specialized_knowledge_required": True,
        "capability_keywords": ["pagination cursor", "receipt authenticity"],
    })
    trace = {}
    result = bridge.execute_envelope(envelope, retrieval_required=True, match_evidence_sink=trace)
    assert result == bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["selected_lesson_ids"] == ["LL-53", "LL-54"]
    expected = {"LL-53": ["cursor", "pagination"], "LL-54": ["authenticity", "receipt"]}
    for record in result["selected_lessons"]:
        lesson = record["lesson_id"]
        assert record["selection_reason_codes"] == ["applicability-evidence-text-match"]
        assert "matched_cases" not in record and "matched_terms" not in record
        assert trace[lesson] == {
            "matched_cases": [{"case_index": 0, "source_revision": record["source_revision"]}],
            "matched_terms": expected[lesson],
        }
