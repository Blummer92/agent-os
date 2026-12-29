"""Selection-time evidence reaches the opt-in card without changing the receipt."""
from copy import deepcopy
from types import SimpleNamespace

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge
from ckr_v2_fixtures import notion_row


def test_original_selection_drives_distinct_public_v7_explanations(monkeypatch):
    rows = [
        notion_row(53, title="Pagination lesson"),
        notion_row(54, title="Receipt lesson"),
    ]
    for row, supporting_case in zip(rows, (
        "pagination cursor privateword",
        "receipt authenticity internalword",
    )):
        row["properties"]["Supporting Cases"] = {
            "type": "rich_text",
            "rich_text": [{"type": "text", "text": {"content": supporting_case}}],
        }

    def read(_query):
        return {"results": deepcopy(rows), "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "issue_number": 4190, "task_reference": "Review PR #4308 at " + "a" * 40,
        "specialized_knowledge_required": True,
        "capability_keywords": ["pagination cursor privateword", "receipt authenticity internalword"],
    })
    baseline = bridge.execute_envelope(envelope, retrieval_required=True)
    trace = {}
    receipt = bridge.execute_envelope(envelope, retrieval_required=True, card_match_sink=trace)
    assert receipt == baseline
    assert receipt["status"] == "sufficient"
    assert set(receipt["selected_lesson_ids"]) == {"LL-53", "LL-54"}
    assert all(
        row["selection_reason_codes"] == ["applicability-evidence-text-match"]
        for row in receipt["selected_lessons"]
    )
    bound = {**receipt, "request_comment_id": 777}
    old_projection = {
        "pr": 4308, "issue": 4190, "head": "a" * 40, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {},
        "readback": {"LL-53": "url-unavailable", "LL-54": "url-unavailable"},
    }
    matches = evidence.public_selection_matches(bridge._request(envelope), trace, bound)
    assert matches == {"LL-53": ["cursor", "pagination"], "LL-54": ["authenticity", "receipt"]}
    old = evidence.seal_source_projection(old_projection, bound, "test-signer")
    sealed = evidence.seal_source_projection({**old_projection, "matches": matches}, bound, "test-signer")
    original = bridge.serialize_ckr6_result_comment(receipt, request_comment_id=777, presentation_card=True,
                                                   card_projection=old)
    card = bridge.serialize_ckr6_result_comment(receipt, request_comment_id=777, presentation_card=True,
                                               card_projection=sealed)
    assert "agent-os-ckr6-card-data:v10 " in original
    assert "agent-os-ckr6-card-data:v10 " in card
    assert bridge.parse_ckr6_result_comment(original) == bridge.parse_ckr6_result_comment(card) == bound
    lessons = {section.split("Lesson ", 1)[1][:5]: section.split("**Why selected:** ", 1)[1].splitlines()[0]
               for section in card.split("#### ")[1:]}
    assert lessons["LL-53"] == (
        "The lesson's reviewed applicability matched public task signals: `cursor`, `pagination`."
    )
    assert lessons["LL-54"] == (
        "The lesson's reviewed applicability matched public task signals: `authenticity`, `receipt`."
    )
    assert "privateword" not in card and "internalword" not in card

    no_match_detail = evidence.seal_source_projection({**old_projection, "matches": {}}, bound, "test-signer")
    fallback = bridge.serialize_ckr6_result_comment(receipt, request_comment_id=777, presentation_card=True,
                                                   card_projection=no_match_detail)
    assert fallback.count(
        "**Why selected:** The lesson's documented applicability evidence matched this task; "
        "specific public match details were not verified."
    ) == 2
    assert bridge.parse_ckr6_result_comment(fallback) == bound
    assert not evidence.verify_source_projection(
        sealed, {**bound, "request_comment_id": 778}, "test-signer",
    )


def test_mixed_reasons_and_missing_traces_preserve_other_lesson_matches():
    request = bridge.CodingKnowledgeRequest(
        task_reference="Review receipt and catalogue checks",
        capability_keywords=("pagination cursor", "receipt authenticity"),
    )
    rows = [
        {"lesson_id": "LL-51", "selection_reason_codes": ["exact-library-match"]},
        {"lesson_id": "LL-52", "selection_reason_codes": ["applicability-evidence-text-match"]},
        {"lesson_id": "LL-53", "selection_reason_codes": ["applicability-evidence-text-match"]},
    ]
    payload = {
        "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 4190,
        "status": "sufficient", "selected_lesson_ids": ["LL-51", "LL-52", "LL-53"],
        "selected_lessons": rows,
    }
    evaluated = {
        "LL-51": (("cursor", "pagination"),),
        "LL-53": (("cursor", "internalword"), ("receipt", "authenticity")),
    }
    assert evidence.public_selection_matches(request, evaluated, {}) == {}
    assert evidence.public_selection_matches(request, {"LL-53": (("receipt",),)}, payload) == {}
    matches = evidence.public_selection_matches(request, evaluated, payload)
    assert matches == {"LL-53": ["authenticity", "receipt"]}
    bound = {**payload, "request_comment_id": 777}
    projection = evidence.seal_source_projection({
        "pr": 4308, "issue": 4190, "head": "a" * 40, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {}, "matches": matches,
        "readback": dict.fromkeys(payload["selected_lesson_ids"], "url-unavailable"),
    }, bound, "test-signer")
    card = bridge.serialize_ckr6_result_comment(
        payload, request_comment_id=777, presentation_card=True, card_projection=projection,
    )
    assert bridge.parse_ckr6_result_comment(card) == bound
    reasons = {
        section.split("Lesson ", 1)[1].split(" · ", 1)[0]:
            section.split("**Why selected:** ", 1)[1].splitlines()[0]
        for section in card.split("#### ")[1:]
    }
    assert "specific public match details" not in reasons["LL-51"]
    assert "specific public match details were not verified" in reasons["LL-52"]
    assert "matched public task signals: `authenticity`, `receipt`." in reasons["LL-53"]
    assert "`cursor`" not in card


def test_legacy_reason_does_not_export_a_trace(monkeypatch):
    row = notion_row(53, title="pytest guidance", applies_to=("pytest",))

    def read(_query):
        return {"results": [deepcopy(row)], "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 4190,
        "task_reference": "Review the pytest suite", "specialized_knowledge_required": True,
        "language_hints": ["Python"], "capability_keywords": ["testing"],
    })
    trace = {}
    receipt = bridge.execute_envelope(envelope, retrieval_required=True, card_match_sink=trace)
    assert receipt["selected_lesson_ids"] == ["LL-53"]
    assert receipt["selected_lessons"][0]["selection_reason_codes"] == ["ecosystem-capability-match"]
    assert trace == {}


def test_v7_does_not_combine_partial_public_matches_from_different_cases(monkeypatch):
    row = notion_row(53, title="Catalogue validation")
    row["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [{"type": "text", "text": {"content": (
            "pagination internalword\nreceipt privateword"
        )}}],
    }

    def read(_query):
        return {"results": [deepcopy(row)], "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    envelope = bridge.parse_envelope({
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "issue_number": 4190, "task_reference": "Review PR #4308 at " + "a" * 40,
        "specialized_knowledge_required": True,
        "capability_keywords": ["pagination internalword", "receipt privateword"],
    })
    trace = {}
    result = bridge.execute_envelope(envelope, retrieval_required=True, card_match_sink=trace)
    assert result == bridge.execute_envelope(envelope, retrieval_required=True)
    assert result["status"] == "sufficient"
    assert result["selected_lesson_ids"] == ["LL-53"]
    assert result["selected_lessons"][0]["selection_reason_codes"] == [
        "applicability-evidence-text-match",
    ]
    matches = evidence.public_selection_matches(bridge._request(envelope), trace, result)
    assert matches == {}, matches
    bound = {**result, "request_comment_id": 777}
    projection = evidence.seal_source_projection({
        "pr": 4308, "issue": 4190, "head": "a" * 40, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {}, "matches": matches,
        "readback": {"LL-53": "url-unavailable"},
    }, bound, "test-signer")
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True, card_projection=projection,
    )
    assert "specific public match details were not verified" in card
    assert "matched public task signals:" not in card
    assert bridge.parse_ckr6_result_comment(card) == bound
