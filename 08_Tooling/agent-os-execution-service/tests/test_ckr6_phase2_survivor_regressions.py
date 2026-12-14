"""Phase 2 behavioral regression boundaries for CKR6's verified source cards.

Tests do not enable a Notion write or grant CKR6 execution/merge authority.
Each selected lesson, source URL, reason, and freshness assertion is explicit.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge


NOTION = "https://www.notion.so/" + "c" * 32


def _result():
    return {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4308,
        "status": "sufficient",
        "reason_codes": ["knowledge-sufficient"],
        "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [{
            "lesson_id": "LL-53",
            "selection_reason_codes": ["target-path-match"],
        }],
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/4190"],
        "request_comment_id": 777,
    }


def _source():
    return {
        "issue": 4308,
        "request": 777,
        "sources": {"LL-53": [NOTION]},
        "readback": {"LL-53": "verified"},
    }


def _legacy():
    return {
        "pr": 4308,
        "issue": 4190,
        "head": "a" * 40,
        "base": "b" * 40,
        "request": 777,
        "anchors": [],
        "sources": {},
    }


def _legacy_payload():
    return {"issue_number": 4308, "request_comment_id": 777,
            "selected_lesson_ids": ["LL-53"], "status": "sufficient"}


@pytest.mark.parametrize("rows", [
    None, {}, {"a": 3}, [], (), [17], [{"object": "database"}],
    [{"object": "page", "id": 17, "url": NOTION}],
    [{"object": "page", "id": "invalid-id", "url": NOTION}],
    [{"object": "page", "id": "c" * 32, "url": 17}],
    [{"object": "page", "id": "d" * 32, "url": NOTION}],
    [{"object": "page", "id": "c" * 32, "url": NOTION}] * 2,
])
def test_original_notion_link_refuses_untrusted_or_ambiguous_rows(rows):
    assert evidence._original_notion_link(rows) is None


def test_original_notion_link_accepts_only_matching_page_identity():
    row = {"object": "page", "id": "c" * 32, "url": NOTION}
    assert evidence._original_notion_link([row]) == NOTION
    assert evidence._original_notion_link((row,)) == NOTION


def test_result_identity_hash_excludes_request_comment_id_only():
    first = _result()
    later = {**first, "request_comment_id": 778}
    assert evidence._result_identity_hash(first) == evidence._result_identity_hash(later)
    changed = {**first, "selected_lesson_ids": ["LL-54"]}
    assert evidence._result_identity_hash(first) != evidence._result_identity_hash(changed)


def test_source_message_binds_content_but_excludes_mac():
    first = {**_source(), "result_sha256": "a" * 64, "producer_mac": "b" * 64}
    other_mac = {**first, "producer_mac": "c" * 64}
    assert evidence._source_message(first) == evidence._source_message(other_mac)
    changed = deepcopy(first)
    changed["readback"]["LL-53"] = "reader-unavailable"
    assert evidence._source_message(first) != evidence._source_message(changed)


@pytest.mark.parametrize("field,value", [
    ("issue", 4309),
    ("request", 778),
    ("sources", {"LL-53": ["https://www.notion.so/" + "d" * 32]}),
    ("readback", {"LL-53": "reader-unavailable"}),
])
def test_source_seal_refuses_changed_authenticated_fields(field, value):
    payload = _result()
    sealed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    assert evidence.verify_source_projection(sealed, payload, "bounded-test-token")
    altered = deepcopy(sealed)
    altered[field] = value
    assert not evidence.verify_source_projection(altered, payload, "bounded-test-token")


def test_source_seal_rejects_wrong_token_and_result_replay():
    payload = _result()
    sealed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    assert not evidence.verify_source_projection(sealed, payload, "incorrect-token")
    later = deepcopy(payload)
    later["selected_lessons"][0]["selection_reason_codes"] = ["exact-library-match"]
    assert not evidence.verify_source_projection(sealed, later, "bounded-test-token")
    assert not evidence.verify_source_projection(sealed, payload, "")


@pytest.mark.parametrize("field,value", [
    ("issue", True),
    ("request", 0),
    ("head", "not-a-sha"),
    ("base", None),
    ("anchors", {}),
    ("sources", []),
])
def test_legacy_projection_rejects_invalid_fields(field, value):
    projection = _legacy()
    projection[field] = value
    with pytest.raises((TypeError, ValueError)):
        evidence.validate_projection(projection, _legacy_payload())


def test_legacy_projection_with_no_anchors_or_links_is_valid():
    projection = _legacy()
    assert evidence.validate_projection(projection, _legacy_payload()) == projection


def test_source_only_projection_rejects_false_verified_source_claim():
    payload = _result()
    source = _source()
    source["sources"] = {"LL-53": []}
    with pytest.raises(ValueError):
        evidence.seal_source_projection(source, payload, "bounded-test-token")


def test_verified_notion_url_and_selection_reason_survive_card_roundtrip():
    payload = _result()
    sealed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    without_request = {k: v for k, v in payload.items() if k != "request_comment_id"}
    comment = bridge.serialize_ckr6_result_comment(
        without_request, request_comment_id=777,
        presentation_card=True, card_projection=sealed,
    )
    assert "ckr6-card-data:v5" in comment
    assert "[Lesson LL-53" in comment
    assert NOTION in comment
    assert "A task file path matched the lesson's documented area" in comment
    assert bridge.parse_ckr6_result_comment(comment) == payload
    changed_label = comment.replace("Lesson LL-53", "Lesson LL-54", 1)
    assert changed_label != comment
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(changed_label)


def test_selection_explanation_deduplicates_and_never_echoes_raw_markup():
    codes = ["target-path-match", "target-path-match", "<img src=bad>"]
    explanation = bridge._selection_explanation(codes)
    assert explanation.count("A task file path matched") == 1
    assert "<img" not in explanation
    assert "target-path-match" not in explanation


def test_source_only_freshness_rechecks_issue_and_request(monkeypatch):
    monkeypatch.setattr(evidence, "source_only_allowed", lambda event, envelope: True)
    event = {"comment": {"id": 777}}
    envelope = SimpleNamespace(issue_number=4308)
    projection = {"issue": 4308, "request": 777, "readback": {"LL-53": "verified"}}
    assert evidence.projection_is_current(event, envelope, projection, object())
    for altered in (
        {**projection, "issue": 4309},
        {**projection, "request": 778},
    ):
        assert not evidence.projection_is_current(event, envelope, altered, object())
    monkeypatch.setattr(evidence, "source_only_allowed", lambda event, envelope: False)
    assert not evidence.projection_is_current(event, envelope, projection, object())


def test_pr_freshness_rechecks_exact_head_and_issue_scope(monkeypatch):
    subject = _legacy()
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: subject)
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert evidence.projection_is_current({}, envelope, deepcopy(subject), object())
    for field, value in (
        ("head", "c" * 40),
        ("base", "c" * 40),
        ("request", 778),
        ("issue", 4200),
        ("pr", 4309),
        ("issue_scope", {"issue": 4190}),
    ):
        stale = deepcopy(subject)
        stale[field] = value
        assert not evidence.projection_is_current({}, envelope, stale, object())


def test_pr_freshness_rechecks_changed_definition_and_line(monkeypatch):
    subject = _legacy()
    anchor = {
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44, "blob": "d" * 40,
    }
    projection = {**subject, "anchors": [anchor]}
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: subject)
    finding = SimpleNamespace(
        source_path=anchor["path"], kind=anchor["kind"], name=anchor["name"],
        line_start=anchor["start"], line_end=anchor["end"],
        blob_sha1=anchor["blob"],
    )
    def verified(*args):
        return [finding], {anchor["path"]: frozenset({anchor["changed_line"]})}
    monkeypatch.setattr(evidence, "_changed_definitions", verified)
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert evidence.projection_is_current({}, envelope, projection, object())
    stale = deepcopy(projection)
    stale["anchors"][0]["changed_line"] = 45
    assert not evidence.projection_is_current({}, envelope, stale, object())
    monkeypatch.setattr(evidence, "_changed_definitions", lambda *args: ([], {}))
    assert not evidence.projection_is_current({}, envelope, projection, object())


@pytest.mark.parametrize("change", [
    {"producer_mac": None},
    {"producer_mac": 123},
    {"result_sha256": None},
    {"result_sha256": "bad"},
    {"sources": []},
    {"sources": {"LL-53": [NOTION, NOTION]}},
    {"readback": []},
    {"readback": {"LL-54": "verified"}},
    {"readback": {"LL-53": "not-a-safe-status"}},
    {"issue": 0},
    {"request": False},
])
def test_source_only_validator_refuses_bad_schema_and_statuses(change):
    payload = _result()
    sealed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    altered = {**sealed, **change}
    with pytest.raises((TypeError, ValueError)):
        evidence.validate_projection(altered, payload)


@pytest.mark.parametrize("change", [
    {"anchors": [{}]},
    {"anchors": [{"lesson": "LL-53", "path": "pkg/bridge.py"}]},
    {"sources": {"LL-54": [NOTION]}},
    {"sources": {"LL-53": [NOTION, NOTION]}},
    {"sources": {"LL-53": ["https://notion.so/invalid"]}},
    {"issue_scope": {"issue": 4190}},
])
def test_legacy_validator_refuses_unbound_sources_and_partial_scope(change):
    projection = {**_legacy(), **change}
    with pytest.raises((TypeError, ValueError, KeyError)):
        evidence.validate_projection(projection, _legacy_payload())


def test_build_projection_rejects_unverified_pr_claim(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: None)
    monkeypatch.setattr(evidence, "source_only_allowed",
                        lambda event, envelope: False)
    event = {"comment": {"id": 777}}
    envelope = SimpleNamespace(issue_number=4308)
    assert evidence.build_projection(event, envelope, None, _result(), object(), None) is None


def test_build_projection_no_reader_reports_safe_unavailable_status(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: None)
    monkeypatch.setattr(evidence, "source_only_allowed",
                        lambda event, envelope: True)
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda result: (SimpleNamespace(lesson_id="LL-53"),))
    event = {"comment": {"id": 777}}
    envelope = SimpleNamespace(issue_number=4308)
    projection = evidence.build_projection(event, envelope, None, _result(), object(), None)
    assert projection == {
        "issue": 4308, "request": 777, "sources": {},
        "readback": {"LL-53": "reader-unavailable"},
    }
    assert NOTION not in str(projection)


def test_build_projection_preserves_verified_pr_scope_without_reader(monkeypatch):
    scope = _legacy()
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: scope)
    result = _result()
    assert evidence.build_projection({}, None, None, result, object(), None) == scope
    result["status"] = "manual-review"
    assert evidence.build_projection({}, None, None, result, object(), None) == scope


@pytest.mark.parametrize("row_url,valid", [
    (NOTION, True),
    ("https://www.notion.so/" + "d" * 32, False),
    ("https://notion.so/invalid", False),
])
def test_build_projection_source_only_links_only_exact_page_readback(
    monkeypatch, row_url, valid,
):
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda event, envelope, github: None)
    monkeypatch.setattr(evidence, "source_only_allowed",
                        lambda event, envelope: True)
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda result: (SimpleNamespace(lesson_id="LL-53"),))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader",
                        lambda reader: lambda lesson_id: [
                            {"object": "page", "id": "c" * 32, "url": row_url},
                        ])
    # The unit test isolates presentation assembly; canonical revision/digest
    # verification is exercised separately in the guidance delivery tests.
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows",
                        lambda lesson_id, rows: SimpleNamespace(
                            canonical_github_refs=(
                                "https://github.com/Blummer92/agent-os/issues/4190",
                            ),
                        ))
    envelope = SimpleNamespace(issue_number=4308)
    projection = evidence.build_projection(
        {"comment": {"id": 777}}, envelope, None, _result(), object(), object(),
    )
    assert projection["readback"]["LL-53"] == ("verified" if valid else "url-unavailable")
    assert (NOTION in projection["sources"]["LL-53"]) is valid
    assert "https://github.com/Blummer92/agent-os/issues/4190" in projection["sources"]["LL-53"]


def test_selection_reason_preserves_reviewed_order_and_unknown_fallback():
    approved = bridge._selection_explanation([
        "exact-library-match", "target-path-match", "exact-library-match",
    ])
    assert approved.index("requested library") < approved.index("task file path")
    assert approved.count("requested library") == 1
    assert "did not include a displayable reason" in bridge._selection_explanation([
        "<script>unreviewed</script>",
    ])
