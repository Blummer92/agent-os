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


@pytest.mark.parametrize("original", [
    "https://app.notion.com/p/" + "c" * 32,
    "https://app.notion.com/p/" + "C" * 32,
    "https://app.notion.com/p/cccccccc-cccc-cccc-cccc-cccccccccccc",
    "https://app.notion.com/p/Review-source-" + "c" * 32,
])
def test_original_notion_link_accepts_new_notion_app_page_url(original):
    # API page.url changed domain in June 2026. The card still emits the
    # canonical old-domain link only after verifying the exact row page ID.
    page = {
        "object": "page",
        "id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
        "url": original,
        "archived": False,
        "in_trash": False,
    }
    assert evidence._original_notion_link([page]) == NOTION


@pytest.mark.parametrize("original", [
    "http://app.notion.com/p/" + "c" * 32,
    "https://app.notion.com.evil.example/p/" + "c" * 32,
    "https://evil.example/app.notion.com/p/" + "c" * 32,
    "https://app.notion.com/p/" + "d" * 32,
    "https://app.notion.com/p/" + "c" * 31,
    "https://app.notion.com/p/" + "c" * 32 + "?share=1",
    "https://app.notion.com/p/" + "c" * 32 + "#fragment",
    "https://app.notion.com/p/" + "c" * 32 + "/extra",
    "https://app.notion.com/p/" + "c" * 32 + "@evil.example",
])
def test_original_notion_link_rejects_unverified_new_app_page_urls(original):
    assert evidence._original_notion_link([{
        "object": "page",
        "id": "c" * 32,
        "url": original,
    }]) is None


def test_original_notion_app_link_rejects_inactive_and_conflicting_rows():
    page = {"object": "page", "id": "c" * 32, "url": "https://app.notion.com/p/" + "c" * 32}
    assert evidence._original_notion_link([{**page, "archived": True}]) is None
    assert evidence._original_notion_link([{**page, "in_trash": True}]) is None
    assert evidence._original_notion_link([page, page]) is None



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



def _combined_source():
    # The top-level result belongs to the PR, while the verified PR context
    # names its linked parent issue. The result hash must remain unchanged.
    return {
        **_legacy(),
        "sources": {"LL-53": [NOTION]},
        "readback": {"LL-53": "verified"},
    }


def test_combined_v6_exact_pr_and_notion_source_card_roundtrip():
    payload = _result()
    combined = evidence.seal_source_projection(
        _combined_source(), payload, "bounded-test-token",
    )
    assert evidence.verify_source_projection(combined, payload, "bounded-test-token")
    without_request = {k: v for k, v in payload.items() if k != "request_comment_id"}
    body = bridge.serialize_ckr6_result_comment(
        without_request, request_comment_id=777,
        presentation_card=True, card_projection=combined,
    )
    assert "ckr6-card-data:v6" in body
    assert "[Lesson LL-53 · Notion](" + NOTION + ")" in body
    assert "[PR #4308](https://github.com/Blummer92/agent-os/pull/4308)" in body
    assert "[Issue #4190](https://github.com/Blummer92/agent-os/issues/4190)" in body
    assert bridge.parse_ckr6_result_comment(body) == payload
    assert "Independent QA:** Not verified" in body


@pytest.mark.parametrize(("field", "value"), [
    ("issue", 4308),
    ("request", 778),
    ("head", "d" * 40),
    ("base", "d" * 40),
    ("sources", {"LL-53": ["https://www.notion.so/" + "d" * 32]}),
    ("readback", {"LL-53": "url-unavailable"}),
    ("anchors", [{"lesson": "LL-53", "path": "fake.py"}]),
])
def test_combined_v6_signed_source_and_pr_claims_are_not_editable(field, value):
    payload = _result()
    sealed = evidence.seal_source_projection(
        _combined_source(), payload, "bounded-test-token",
    )
    edited = deepcopy(sealed)
    edited[field] = value
    assert not evidence.verify_source_projection(edited, payload, "bounded-test-token")
    assert not evidence.verify_source_projection(sealed, payload, "wrong-token")


def test_combined_v6_refuses_unknown_metadata_and_replay():
    payload = _result()
    combined = _combined_source()
    combined["private_guidance"] = "secret"
    with pytest.raises(ValueError):
        evidence.seal_source_projection(combined, payload, "bounded-test-token")
    sealed = evidence.seal_source_projection(
        _combined_source(), payload, "bounded-test-token",
    )
    later = deepcopy(payload)
    later["selected_lessons"][0]["selection_reason_codes"] = ["exact-library-match"]
    assert not evidence.verify_source_projection(sealed, later, "bounded-test-token")


@pytest.mark.parametrize(("status", "sources"), [
    ("verified", []),
    ("url-unavailable", [NOTION]),
    ("reader-unavailable", [NOTION]),
])
def test_combined_v6_refuses_readback_link_contradiction(status, sources):
    payload = _result()
    combined = _combined_source()
    combined["readback"]["LL-53"] = status
    combined["sources"]["LL-53"] = sources
    with pytest.raises(ValueError):
        evidence.seal_source_projection(combined, payload, "bounded-test-token")


def test_combined_v6_rejects_undocumented_card_version_claim():
    payload = _result()
    combined = evidence.seal_source_projection(
        _combined_source(), payload, "bounded-test-token",
    )
    without_request = {k: v for k, v in payload.items() if k != "request_comment_id"}
    body = bridge.serialize_ckr6_result_comment(
        without_request, request_comment_id=777,
        presentation_card=True, card_projection=combined,
    )
    for corrupted in (
        body.replace("ckr6-card-data:v6", "ckr6-card-data:v5", 1),
        body.replace("ckr6-card-data:v6", "ckr6-card-data:v4", 1),
        body.replace("Current change:", "Verified compliance:", 1),
    ):
        with pytest.raises(ValueError):
            bridge.parse_ckr6_result_comment(corrupted)


def test_combined_v6_pr_freshness_is_not_source_only(monkeypatch):
    subject = _legacy()
    combined = {**subject, "readback": {"LL-53": "verified"}}
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *_: False)
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda *args: deepcopy(subject))
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert evidence.projection_is_current({}, envelope, combined, object())
    assert not evidence.projection_is_current(
        {}, envelope, {**combined, "head": "d" * 40}, object(),
    )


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


@pytest.mark.parametrize(("field", "changed"), [
    ("operation", "lesson-candidate"),
    ("status", "manual-review"),
    ("issue_number", 4309),
    ("request_comment_id", False),
    ("selected_lesson_ids", []),
    ("selected_lesson_ids", ["LL-53", "LL-53"]),
    ("selected_lesson_ids", ["not-a-lesson-id"]),
    ("selected_lesson_ids", list(range(21))),
    ("selected_lessons", []),
    ("selected_lessons", [{"lesson_id": "LL-54"}]),
    ("selected_lessons", [{"lesson_id": "LL-53"}, {"lesson_id": "LL-53"}]),
])
def test_source_only_refuses_inconsistent_selected_result(field, changed):
    payload = _result()
    signed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    modified = deepcopy(payload)
    modified[field] = changed
    # Recalculate the hash to exercise the semantic schema guard itself,
    # independently of the digest mismatch normally caught first.
    signed["result_sha256"] = evidence._result_identity_hash(modified)
    with pytest.raises((TypeError, ValueError)):
        evidence.validate_projection(signed, modified)


@pytest.mark.parametrize("changed", [
    {"sources": {"LL-53": [NOTION, NOTION]}},
    {"sources": {"LL-53": [NOTION, "https://www.notion.so/" + "d" * 32]}},
    {"sources": {"LL-53": ["https://notion.so/invalid"]}},
    {"sources": {"LL-53": ["https://github.com/Blummer92/agent-os/issues/4190"]}},
    {"sources": {"LL-53": [NOTION, 7]}},
    {"sources": {"LL-53": "not-a-list"}},
    {"sources": {"LL-53": []}},
    {"sources": {"LL-54": [NOTION]}},
    {"sources": {"LL-53": [NOTION], "LL-54": [NOTION]}},
    {"readback": {"LL-53": "read-failed"}},
    {"readback": {"LL-53": "digest-mismatch"}},
    {"readback": {"LL-53": "revision-mismatch"}},
])
def test_source_only_refuses_contradictory_verification_or_sources(changed):
    source = {**_source(), **changed}
    with pytest.raises((TypeError, ValueError)):
        evidence.seal_source_projection(source, _result(), "bounded-test-token")


@pytest.mark.parametrize("value", [None, 0, 123, {}, [], True])
def test_source_sealing_requires_nonempty_string_token(value):
    with pytest.raises(ValueError):
        evidence.seal_source_projection(_source(), _result(), value)


@pytest.mark.parametrize("value", [None, False, [], {}, 23])
def test_verification_fails_closed_without_valid_token(value):
    signed = evidence.seal_source_projection(_source(), _result(), "bounded-test-token")
    assert not evidence.verify_source_projection(signed, _result(), value)


def test_render_source_only_keeps_notion_link_and_correct_issue():
    signed = evidence.seal_source_projection(_source(), _result(), "bounded-test-token")
    lines = evidence.render_locations("Blummer92/agent-os", signed, ["LL-53"])
    body = "\n".join(lines)
    assert "[Issue #4308](https://github.com/Blummer92/agent-os/issues/4308)" in body
    assert "[Lesson LL-53 · Notion](" + NOTION + ")" in body
    assert "No PR/head or changed-code match was verified" in body
    assert "Verified compliance" not in body


@pytest.mark.parametrize(("status", "message"), [
    ("reader-unavailable", "trusted selected-row reader was unavailable"),
    ("revision-mismatch", "lesson revision changed"),
    ("digest-mismatch", "guidance digest changed"),
    ("read-failed", "read failed or was incomplete"),
    ("url-unavailable", "Notion URL was not verified"),
])
def test_render_missing_source_never_invents_notion_link(status, message):
    projection = {**_source(), "sources": {}, "readback": {"LL-53": status}}
    body = "\n".join(evidence.render_locations(
        "Blummer92/agent-os", projection, ["LL-53"],
    ))
    assert message in body
    assert "[Lesson LL-53 · Notion]" not in body


def test_render_legacy_code_anchor_uses_exact_changed_line():
    projection = _legacy()
    projection["anchors"] = [{
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44, "blob": "d" * 40,
    }]
    body = "\n".join(evidence.render_locations(
        "Blummer92/agent-os", projection, ["LL-53"],
    ))
    assert "[PR #4308](https://github.com/Blummer92/agent-os/pull/4308)" in body
    assert "[Issue #4190](https://github.com/Blummer92/agent-os/issues/4190)" in body
    assert "/blob/" + "a" * 40 + "/pkg/bridge.py#L44" in body
    assert "That matches a reviewed code-structure condition." in body


@pytest.mark.parametrize(("event_issue", "envelope"), [
    ({"number": "4308"}, SimpleNamespace(issue_number=4308, target_kind="issue",
                                         task_reference="review this issue")),
    ({"number": 4308, "pull_request": {}},
     SimpleNamespace(issue_number=4308, target_kind="issue",
                     task_reference="review this issue")),
    ({"number": 4308}, SimpleNamespace(issue_number=4309, target_kind="issue",
                                       task_reference="review this issue")),
    ({"number": 4308}, SimpleNamespace(issue_number=4308, target_kind="pr",
                                       task_reference="review this issue")),
    ({"number": 4308}, SimpleNamespace()),
])
def test_source_only_admission_refuses_invalid_issue_or_claim(event_issue, envelope):
    assert not evidence.source_only_allowed({"issue": event_issue}, envelope)


def test_source_only_admission_allows_genuine_unclaimed_issue():
    event = {"issue": {"number": 4308}}
    envelope = SimpleNamespace(
        issue_number=4308, target_kind="issue",
        task_reference="review the source attribution behavior",
    )
    assert evidence.source_only_allowed(event, envelope)


def test_selection_explanation_and_category_unknown_code_copy_is_fixed():
    expected = "CKR6 selected this lesson, but did not include a displayable reason"
    for codes in (None, {}, "target-path-match", ["unknown-provider-code"], []):
        assert bridge._selection_explanation(codes) == expected
    icon, category, instruction = bridge._lesson_match_category(
        ["unknown-provider-code"], False,
    )
    assert icon == "📘"
    assert category == "Other selected guidance"
    assert instruction == "Read the selected lesson and confirm it applies to this task."


def test_synthetic_github_post_and_readback_preserve_source_and_reasons(monkeypatch):
    """Synthetic POST/GET only: no live GitHub/Notion write or authorization."""
    import json
    import urllib.request

    payload = _result()
    payload["selected_lessons"][0].update({
        "source_revision": "2026-11-20T10:00:00.000Z",
        "guidance_sha256": "a" * 64,
    })
    projection = evidence.seal_source_projection(
        _source(), payload, "source-evidence-test-token",
    )
    without_request = {
        key: value for key, value in payload.items() if key != "request_comment_id"
    }
    event = {
        "issue": {"number": 4308},
        "comment": {"id": 777, "created_at": "2026-12-13T00:00:00Z"},
    }
    state = {"posted": [], "get_count": 0}

    class FakeResponse:
        def __init__(self, content):
            self.content = json.dumps(content).encode("utf-8")

        def read(self, size=-1):
            return self.content if size < 0 else self.content[:size]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=30):
        assert request.full_url.startswith(
            "https://api.github.com/repos/Blummer92/agent-os/issues/4308/comments"
        )
        if request.get_method() == "GET":
            state["get_count"] += 1
            return FakeResponse(state["posted"])
        assert request.get_method() == "POST"
        body = json.loads(request.data.decode("utf-8"))["body"]
        assert "private-github-token" not in body
        state["posted"].append({"id": 888, "body": body})
        return FakeResponse({"id": 888})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    args = dict(
        event=event, repository="Blummer92/agent-os",
        result=without_request, api_url="https://api.github.com",
        token="private-github-token", presentation_card=True,
        card_projection=projection,
    )
    posted = bridge.postback_result_comment(**args)
    assert posted["posted_comment_id"] == 888
    assert len(state["posted"]) == 1
    comment = state["posted"][0]["body"]
    assert "ckr6-card-data:v5" in comment
    assert NOTION in comment
    assert "A task file path matched the lesson's documented area" in comment
    parsed = bridge.parse_ckr6_result_comment(comment)
    assert parsed == payload
    assert parsed["selected_lessons"][0]["source_revision"] == "2026-11-20T10:00:00.000Z"
    assert parsed["selected_lessons"][0]["guidance_sha256"] == "a" * 64
    assert evidence.verify_source_projection(
        projection, parsed, "source-evidence-test-token",
    )
    second = bridge.postback_result_comment(**args)
    assert second["posted_comment_id"] == 888
    assert second["deduplicated"] is True
    assert state["get_count"] == 2
    assert len(state["posted"]) == 1


# Remaining Phase 2 semantic survivor families, replayed against their precise
# boundaries. Positive exact-limit cases distinguish > from >= mutations;
# invalid states must fail closed without leaking a TypeError to the caller.

def test_source_selection_exact_upper_bound_and_failed_repair_are_allowed():
    lessons = [f"LL-{n}" for n in range(1, 21)]
    result = _result()
    result["operation"] = "failed-repair"
    result["selected_lesson_ids"] = lessons
    result["selected_lessons"] = [{"lesson_id": item} for item in lessons]
    raw = {
        "issue": 4308, "request": 777, "sources": {},
        "readback": {item: "reader-unavailable" for item in lessons},
    }
    verified = evidence.seal_source_projection(raw, result, "bounded-test-token")
    assert evidence.verify_source_projection(verified, result, "bounded-test-token")
    extra = "LL-21"
    too_many = deepcopy(result)
    too_many["selected_lesson_ids"].append(extra)
    too_many["selected_lessons"].append({"lesson_id": extra})
    bad_raw = deepcopy(raw)
    bad_raw["readback"][extra] = "reader-unavailable"
    with pytest.raises(ValueError):
        evidence.seal_source_projection(bad_raw, too_many, "bounded-test-token")


def test_source_selection_exact_four_source_limit_is_allowed():
    lessons = [f"LL-{n}" for n in range(1, 5)]
    result = _result()
    result["selected_lesson_ids"] = lessons
    result["selected_lessons"] = [{"lesson_id": item} for item in lessons]
    raw = {
        "issue": 4308, "request": 777,
        "sources": {item: [f"https://www.notion.so/{n:032x}"]
                    for n, item in enumerate(lessons, 1)},
        "readback": {item: "verified" for item in lessons},
    }
    sealed = evidence.seal_source_projection(raw, result, "bounded-test-token")
    assert evidence.verify_source_projection(sealed, result, "bounded-test-token")
    five = deepcopy(result)
    five["selected_lesson_ids"].append("LL-5")
    five["selected_lessons"].append({"lesson_id": "LL-5"})
    invalid = deepcopy(raw)
    invalid["sources"]["LL-5"] = ["https://www.notion.so/" + "f" * 32]
    invalid["readback"]["LL-5"] = "verified"
    with pytest.raises(ValueError):
        evidence.seal_source_projection(invalid, five, "bounded-test-token")


@pytest.mark.parametrize("selection", [("LL-53",), "LL-53", ["LL-53", "LL-53"]])
def test_source_selection_rejects_noncanonical_selected_list(selection):
    result = _result()
    result["selected_lesson_ids"] = selection
    result["selected_lessons"] = [
        {"lesson_id": "LL-53"} for _ in range(len(selection))
    ] if not isinstance(selection, str) else [{"lesson_id": "LL-53"}]
    with pytest.raises((TypeError, ValueError)):
        evidence.seal_source_projection(_source(), result, "bounded-test-token")


def test_source_schema_requires_exact_dicts_and_raises_value_error_for_bad_hash_types():
    from collections import UserDict
    result = _result()
    source = evidence.seal_source_projection(_source(), result, "bounded-test-token")
    for value in (
        {**source, "readback": UserDict(source["readback"])},
        {**source, "sources": UserDict(source["sources"])},
        {**source, "result_sha256": 7},
        {**source, "producer_mac": 7},
    ):
        with pytest.raises(ValueError):
            evidence.validate_projection(value, result)


def test_source_seal_has_stable_diagnostic_codes_for_bad_signer_and_schema():
    with pytest.raises(ValueError, match="^CKR6 source evidence signer is unavailable$"):
        evidence.seal_source_projection(_source(), _result(), "")
    with pytest.raises(ValueError, match="^CKR6 source evidence cannot be sealed$"):
        evidence.seal_source_projection({"issue": 4308}, _result(), "bounded-test-token")


def test_valid_v4_projection_supports_complete_issue_scope():
    scope = {
        "issue": 4190,
        "updated_at": "2026-12-13T00:00:00Z",
        "body_sha256": "a" * 64,
        "required_files": ["pkg/bridge.py"],
    }
    projection = {**_legacy(), "issue_scope": scope}
    assert evidence.validate_projection(projection, _legacy_payload()) == projection
    for bad in (
        {**scope, "issue": 4200},
        {**scope, "body_sha256": "invalid"},
        {**scope, "required_files": []},
        {**scope, "updated_at": "not-a-date"},
    ):
        stale = {**projection, "issue_scope": bad}
        with pytest.raises(ValueError):
            evidence.validate_projection(stale, _legacy_payload())


def _four_anchors():
    return [{
        "lesson": "LL-53", "path": f"pkg/file{n}.py",
        "kind": "function_definition", "name": f"func{n}",
        "start": 1, "end": 1, "changed_line": 1,
        "blob": "d" * 40,
    } for n in range(4)]


def test_legacy_projection_accepts_exact_anchor_limit_not_five():
    projection = {**_legacy(), "anchors": _four_anchors()}
    assert evidence.validate_projection(projection, _legacy_payload()) == projection
    bad = deepcopy(projection)
    bad["anchors"].append({**_four_anchors()[0], "name": "fifth"})
    with pytest.raises(ValueError):
        evidence.validate_projection(bad, _legacy_payload())


def test_legacy_projection_accepts_exact_four_source_limit():
    lessons = [f"LL-{n}" for n in range(1, 5)]
    payload = {**_legacy_payload(), "selected_lesson_ids": lessons}
    sources = {item: [f"https://github.com/Blummer92/agent-os/issues/{n}"]
               for n, item in enumerate(lessons, 1)}
    projection = {**_legacy(), "sources": sources}
    assert evidence.validate_projection(projection, payload) == projection
    bad = {**projection, "sources": {**sources, "LL-5":
           ["https://github.com/Blummer92/agent-os/issues/5"]}}
    with pytest.raises(ValueError):
        evidence.validate_projection(bad, {**payload,
            "selected_lesson_ids": lessons + ["LL-5"]})


@pytest.mark.parametrize(("cause", "status"), [
    ("stale-lesson-revision", "revision-mismatch"),
    ("guidance-digest-mismatch", "digest-mismatch"),
    ("lesson-not-eligible", "lesson-not-eligible"),
    ("unverifiable-lesson-source", "lesson-not-eligible"),
    ("guidance-missing", "record-invalid"),
    ("selected-lesson-nonunique", "record-invalid"),
    ("conflicting-lesson-records", "record-invalid"),
    ("selected-lesson-output-invalid", "read-failed"),
])
def test_build_projection_preserves_each_safe_readback_cause(monkeypatch, cause, status):
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *a: None)
    event = {"comment": {"id": 777}}
    envelope = SimpleNamespace(issue_number=4308)
    def allow(observed_event, observed_envelope):
        assert observed_event is event
        assert observed_envelope is envelope
        return True
    monkeypatch.setattr(evidence, "source_only_allowed", allow)
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda _: (SimpleNamespace(lesson_id="LL-53"),))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader",
                        lambda _: lambda lesson: ())
    def refuse(*args):
        raise evidence.DeliveryRefused(cause)
    monkeypatch.setattr(evidence, "resolve_guidance", refuse)
    projection = evidence.build_projection(
        event, envelope, None, _result(), object(), object(),
    )
    assert projection["readback"] == {"LL-53": status}
    assert projection["sources"] == {}


@pytest.mark.parametrize(("status", "sentence"), [
    ("url-unavailable", "The original Notion URL was not verified."),
    ("reader-unavailable", "The trusted selected-row reader was unavailable."),
    ("read-failed", "The selected-row read failed or was incomplete."),
    ("revision-mismatch", "The lesson revision changed since selection."),
    ("digest-mismatch", "The selected lesson guidance digest changed."),
    ("record-invalid", "The selected lesson record was missing or invalid."),
    ("lesson-not-eligible", "The selected lesson is no longer eligible."),
])
def test_render_status_uses_exact_nonmisleading_fixed_copy(status, sentence):
    projection = {
        "issue": 4308, "request": 777,
        "sources": {}, "readback": {"LL-53": status},
    }
    lines = evidence.render_locations("Blummer92/agent-os", projection, ["LL-53"])
    assert lines == [
        "**Lesson sources:** Verified links are shown only where the selected-row check succeeded. "
        "No PR/head or changed-code match was verified by this projection.",
        "[Issue #4308](https://github.com/Blummer92/agent-os/issues/4308)",
        "- " + chr(96) + "LL-53" + chr(96) + " · " + sentence,
    ]


def test_freshness_rejects_invalid_projections_and_missing_issue_snapshot(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *a: None)
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert not evidence.projection_is_current({}, envelope, [], object())
    assert not evidence.projection_is_current({}, envelope, _legacy(), object())


def test_freshness_requires_matching_issue_scope_and_complete_anchor_proof(monkeypatch):
    scope = {
        "issue": 4190,
        "updated_at": "2026-12-13T00:00:00Z",
        "body_sha256": "a" * 64,
        "required_files": ["pkg/bridge.py"],
    }
    subject = {**_legacy(), "issue_scope": scope}
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *a: subject)
    assert evidence.projection_is_current({}, envelope, deepcopy(subject), object())
    stale = deepcopy(subject)
    stale["issue_scope"] = {**scope, "body_sha256": "b" * 64}
    assert not evidence.projection_is_current({}, envelope, stale, object())
    stale.pop("issue_scope")
    assert not evidence.projection_is_current({}, envelope, stale, object())

    anchors = _four_anchors()
    projection = {**subject, "anchors": anchors}
    findings = [SimpleNamespace(
        source_path=anchor["path"], kind=anchor["kind"], name=anchor["name"],
        line_start=anchor["start"], line_end=anchor["end"],
        blob_sha1=anchor["blob"],
    ) for anchor in anchors]
    touched = {anchor["path"]: frozenset({anchor["changed_line"]})
               for anchor in anchors}
    monkeypatch.setattr(evidence, "_changed_definitions",
                        lambda *a: (findings, touched))
    assert evidence.projection_is_current({}, envelope, projection, object())
    missing = {**projection, "anchors": anchors + [{
        **anchors[0], "path": "pkg/file5.py",
    }]}
    assert not evidence.projection_is_current({}, envelope, missing, object())
    monkeypatch.setattr(evidence, "_changed_definitions",
                        lambda *a: (findings, {}))
    assert not evidence.projection_is_current({}, envelope, projection, object())


def test_freshness_source_only_does_not_assume_nonmapping_events_are_authorized():
    event = None
    envelope = SimpleNamespace(
        issue_number=4308, target_kind="issue",
        task_reference="review the readback",
    )
    assert not evidence.source_only_allowed(event, envelope)
    assert not evidence.source_only_allowed(
        {"issue": {"number": 4308}},
        SimpleNamespace(issue_number=4308, task_reference="review the readback"),
    )


def test_source_renderer_does_not_mislabel_notion_or_duplicate_issue_link():
    """A verified Notion URL is not a related GitHub PR record."""
    projection = evidence.seal_source_projection({
        "issue": 4308, "request": 777,
        "sources": {"LL-53": [
            NOTION,
            "https://github.com/Blummer92/agent-os/issues/4308",
            "https://github.com/Blummer92/agent-os/pull/4308",
        ]},
        "readback": {"LL-53": "verified"},
    }, _result(), "bounded-test-token")
    lines = evidence.render_locations("Blummer92/agent-os", projection, ["LL-53"])
    assert len(lines) == 4
    assert lines[1] == "[Issue #4308](https://github.com/Blummer92/agent-os/issues/4308)"
    assert lines[2] == (
        "- " + chr(96) + "LL-53" + chr(96) +
        " · [Lesson LL-53 · Notion](" + NOTION + ") (access required)."
    )
    assert lines[3] == (
        "- " + chr(96) + "LL-53" + chr(96) + " · Related GitHub records: "
        "[PR #4308](https://github.com/Blummer92/agent-os/pull/4308)."
    )


@pytest.mark.parametrize("malformed", [None, (), [], 17, "bad", True])
def test_sealing_rejects_nondictionary_projection_without_unhandled_exception(malformed):
    with pytest.raises(ValueError, match="^CKR6 source evidence cannot be sealed$"):
        evidence.seal_source_projection(malformed, _result(), "bounded-test-token")


def test_signed_source_freshness_requires_readback_identity_not_just_request(monkeypatch):
    source = evidence.seal_source_projection(_source(), _result(), "bounded-test-token")
    envelope = SimpleNamespace(issue_number=4308)
    event = {"comment": {"id": 777}}
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: False)
    assert not evidence.projection_is_current(event, envelope, source, object())
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: True)
    assert evidence.projection_is_current(event, envelope, source, object())
    assert not evidence.projection_is_current(
        event, SimpleNamespace(issue_number=4309), source, object(),
    )
    assert not evidence.projection_is_current(
        {"comment": {"id": 778}}, envelope, source, object(),
    )


def test_authenticated_v5_comment_never_promotes_source_to_merge_authority():
    payload = _result()
    source = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    raw = {k: v for k, v in payload.items() if k != "request_comment_id"}
    comment = bridge.serialize_ckr6_result_comment(
        raw, request_comment_id=777, presentation_card=True, card_projection=source,
    )
    assert "Not verified in this result" in comment
    assert "does not prove use" in comment
    assert bridge.parse_ckr6_result_comment(comment) == payload


@pytest.mark.parametrize(("field", "bad_value"), [
    ("sources", {"LL-53": [NOTION, {}]}),
    ("sources", {"LL-53": [NOTION, ["unhashable"]]}),
    ("readback", {"LL-53": []}),
    ("readback", {"LL-53": {"verified": True}}),
])
def test_unhashable_source_evidence_fails_closed_without_typeerror(field, bad_value):
    """Malformed untrusted v5 fields are validation failures, not crashes."""
    payload = _result()
    signed = evidence.seal_source_projection(_source(), payload, "bounded-test-token")
    changed = {**signed, field: bad_value}
    with pytest.raises(ValueError):
        evidence.validate_projection(changed, payload)
    assert not evidence.verify_source_projection(changed, payload, "bounded-test-token")


def test_source_only_producer_continues_after_one_revision_failure(monkeypatch):
    """One stale selected lesson cannot suppress the next verified source."""
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: None)
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: True)
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda result: (
            SimpleNamespace(lesson_id="LL-53"),
            SimpleNamespace(lesson_id="LL-54"),
        ),
    )
    def fetch(lesson_id):
        assert lesson_id in ("LL-53", "LL-54")
        return [{"object": "page", "id": "c" * 32, "url": NOTION}]
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda _: fetch)
    def compare(selection, read):
        assert len(selection) == 1
        rows = read(selection[0].lesson_id)
        assert len(rows) == 1
        if selection[0].lesson_id == "LL-53":
            raise evidence.DeliveryRefused("stale-lesson-revision")
        return ()
    monkeypatch.setattr(evidence, "resolve_guidance", compare)
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson_id, rows: SimpleNamespace(canonical_github_refs=()),
    )
    result = _result()
    result["selected_lesson_ids"] = ["LL-53", "LL-54"]
    result["selected_lessons"] = [
        {"lesson_id": "LL-53"}, {"lesson_id": "LL-54"},
    ]
    projection = evidence.build_projection(
        {"comment": {"id": 777}}, SimpleNamespace(issue_number=4308),
        None, result, object(), object(),
    )
    assert projection == {
        "issue": 4308, "request": 777,
        "sources": {"LL-54": [NOTION]},
        "readback": {"LL-53": "revision-mismatch", "LL-54": "verified"},
    }
    sealed = evidence.seal_source_projection(projection, result, "bounded-test-token")
    assert evidence.verify_source_projection(sealed, result, "bounded-test-token")


def test_pr_source_read_refusal_cannot_be_downgraded_to_issue_fallback(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda *args: _legacy())
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda result: (SimpleNamespace(lesson_id="LL-53"),))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader",
                        lambda _: lambda lesson: [])
    def refuse(*args):
        raise evidence.DeliveryRefused("guidance-digest-mismatch")
    monkeypatch.setattr(evidence, "resolve_guidance", refuse)
    with pytest.raises(evidence.DeliveryRefused):
        evidence.build_projection(
            {}, SimpleNamespace(issue_number=4308), None, _result(),
            object(), object(),
        )


@pytest.mark.parametrize("kind", ["anchors", "sources"])
def test_v4_insufficient_result_cannot_display_one_evidence_type(kind):
    """The v4 selected-evidence gate is OR, not AND."""
    projection = _legacy()
    if kind == "sources":
        projection["sources"] = {
            "LL-53": ["https://github.com/Blummer92/agent-os/issues/4190"],
        }
    else:
        projection["anchors"] = [{
            "lesson": "LL-53", "path": "pkg/bridge.py",
            "kind": "function_definition", "name": "refresh",
            "start": 40, "end": 61, "changed_line": 44,
            "blob": "d" * 40,
        }]
    payload = {**_legacy_payload(), "status": "manual-review"}
    with pytest.raises(ValueError, match="card anchors require a selection"):
        evidence.validate_projection(projection, payload)
    assert evidence.validate_projection(
        projection, {**payload, "status": "sufficient"}
    ) == projection


def test_v5_allows_three_but_not_four_bounded_source_urls():
    value = _source()
    refs = [
        "https://github.com/Blummer92/agent-os/issues/4190",
        "https://github.com/Blummer92/agent-os/pull/4308",
    ]
    value["sources"] = {"LL-53": [NOTION, *refs]}
    sealed = evidence.seal_source_projection(value, _result(), "bounded-test-token")
    assert evidence.verify_source_projection(sealed, _result(), "bounded-test-token")
    value["sources"]["LL-53"].append(
        "https://github.com/Blummer92/agent-os/issues/4332"
    )
    with pytest.raises(ValueError):
        evidence.seal_source_projection(value, _result(), "bounded-test-token")


def test_freshness_accepts_a_verified_definition_modified_at_first_line(monkeypatch):
    subject = _legacy()
    anchor = {
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 40,
        "blob": "d" * 40,
    }
    projection = {**subject, "anchors": [anchor]}
    finding = SimpleNamespace(
        source_path="pkg/bridge.py", kind="function_definition",
        name="refresh", line_start=40, line_end=61,
        blob_sha1="d" * 40,
    )
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda *args: subject)
    monkeypatch.setattr(evidence, "_changed_definitions",
                        lambda *args: ([finding], {"pkg/bridge.py": {40}}))
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert evidence.projection_is_current({}, envelope, projection, object())
    stale = deepcopy(projection)
    stale["anchors"][0]["changed_line"] = 41
    assert not evidence.projection_is_current({}, envelope, stale, object())


@pytest.mark.parametrize("flags", [
    {"archived": True}, {"in_trash": True},
    {"archived": 1}, {"in_trash": 1},
    {"archived": None}, {"in_trash": None},
])
def test_original_notion_link_never_links_inactive_or_malformed_page_state(flags):
    """The source link helper fails closed even when called outside CKR11."""
    row = {"object": "page", "id": "c" * 32, "url": NOTION, **flags}
    assert evidence._original_notion_link((row,)) is None


def test_original_notion_link_accepts_explicit_active_page_flags():
    row = {
        "object": "page", "id": "c" * 32, "url": NOTION,
        "archived": False, "in_trash": False,
    }
    assert evidence._original_notion_link([row]) == NOTION


def test_v5_five_verified_lesson_rows_do_not_invalidate_four_source_budget(monkeypatch):
    """A fifth verified Notion row must not make all four links disappear."""
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: None)
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: True)
    ids = [f"LL-{n}" for n in range(1, 6)]
    payload = _result()
    payload["selected_lesson_ids"] = ids
    payload["selected_lessons"] = [{"lesson_id": lesson} for lesson in ids]
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda result: tuple(SimpleNamespace(lesson_id=lesson) for lesson in ids),
    )

    def fetch(lesson):
        index = int(lesson.split("-")[1])
        page_id = f"{index:032x}"
        return [{"object": "page", "id": page_id,
                 "url": "https://www.notion.so/" + page_id}]
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda reader: fetch)
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: ())
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson_id, rows: SimpleNamespace(canonical_github_refs=()),
    )
    result = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(issue_number=4308), None, payload, object(), object(),
    )
    assert list(result["readback"]) == ids
    assert list(result["sources"]) == ids[:4]
    assert all(result["readback"][lesson] == "verified" for lesson in ids[:4])
    assert result["readback"]["LL-5"] == "url-unavailable"
    sealed = evidence.seal_source_projection(result, payload, "bounded-test-token")
    assert evidence.verify_source_projection(sealed, payload, "bounded-test-token")
    machine = {k: v for k, v in payload.items() if k != "request_comment_id"}
    card = bridge.serialize_ckr6_result_comment(
        machine, request_comment_id=777,
        presentation_card=True, card_projection=sealed,
    )
    assert "card-data:v5" in card
    assert bridge.parse_ckr6_result_comment(card) == payload
    assert "https://www.notion.so/" + f"{5:032x}" not in card
    assert "https://www.notion.so/" + f"{1:032x}" in card


def test_v4_identity_guard_rejects_mismatched_request_and_issue_independently():
    good = _legacy()
    payload = _legacy_payload()
    assert evidence.validate_projection(good, payload) == good
    bad_request = {**good, "request": 778}
    with pytest.raises(ValueError):
        evidence.validate_projection(bad_request, payload)
    bad_issue = {**payload, "issue_number": 5010}
    with pytest.raises(ValueError):
        evidence.validate_projection(good, bad_issue)


def test_freshness_rejects_five_even_if_all_anchors_were_observed(monkeypatch):
    """A five-anchor proof cannot bypass the four-anchor presentation budget."""
    subject = _legacy()
    anchor = {
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44,
        "blob": "d" * 40,
    }
    anchors = [{**anchor, "name": f"refresh{n}"} for n in range(5)]
    projection = {**subject, "anchors": anchors}
    findings = [SimpleNamespace(
        source_path=a["path"], kind=a["kind"], name=a["name"],
        line_start=a["start"], line_end=a["end"],
        blob_sha1=a["blob"],
    ) for a in anchors]
    monkeypatch.setattr(evidence, "build_issue_scope_projection",
                        lambda *args: subject)
    monkeypatch.setattr(evidence, "_changed_definitions",
                        lambda *args: (findings, {"pkg/bridge.py": {44}}))
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert not evidence.projection_is_current({}, envelope, projection, object())
    assert evidence.projection_is_current(
        {}, envelope, {**projection, "anchors": anchors[:4]}, object(),
    )


def test_source_only_missing_normalized_row_continues_to_next_selection(monkeypatch):
    """A missing selected row produces a finite status but does not abort the rest."""
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: None)
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: True)
    ids = ["LL-53", "LL-54"]
    result = _result()
    result["selected_lesson_ids"] = ids
    result["selected_lessons"] = [{"lesson_id": lesson} for lesson in ids]
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda _: tuple(SimpleNamespace(lesson_id=i) for i in ids))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader",
                        lambda _: lambda lesson: [{"object": "page",
                            "id": "c" * 32, "url": NOTION}])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: ())
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson, rows: None if lesson == "LL-53"
        else SimpleNamespace(canonical_github_refs=()),
    )
    output = evidence.build_projection(
        {"comment": {"id": 777}}, SimpleNamespace(issue_number=4308),
        None, result, object(), object(),
    )
    assert output["readback"] == {"LL-53": "record-invalid", "LL-54": "verified"}
    assert output["sources"] == {"LL-54": [NOTION]}
    assert evidence.verify_source_projection(
        evidence.seal_source_projection(output, result, "bounded-test-token"),
        result, "bounded-test-token",
    )


@pytest.mark.parametrize(("selected_ids", "selected_rows", "readback"), [
    ([42], [{"lesson_id": 42}], {42: "verified"}),
    (["LL-53"], [42], {"LL-53": "verified"}),
])
def test_source_only_malformed_selected_entries_raise_valueerror_not_attributeerror(
    selected_ids, selected_rows, readback,
):
    """Invalid selected identities and nonmapping rows fail closed deterministically.

    Distinguishes real OR short-circuit behavior from mutation allowing
    the regular-expression parser or .get() on an invalid selected row.
    """
    payload = _result()
    payload["selected_lesson_ids"] = selected_ids
    payload["selected_lessons"] = selected_rows
    value = {
        "issue": 4308,
        "request": 777,
        "sources": {},
        "readback": readback,
        "result_sha256": evidence._result_identity_hash(payload),
        "producer_mac": "0" * 64,
    }
    with pytest.raises(ValueError):
        evidence.validate_projection(value, payload)
    assert not evidence.verify_source_projection(value, payload, "bounded-test-token")


def test_projection_freshness_rejects_invalid_anchor_within_budget(monkeypatch):
    """An invalid single anchor must fail without reaching the compare reader."""
    subject = _legacy()
    monkeypatch.setattr(
        evidence, "build_issue_scope_projection",
        lambda event, envelope, github: subject,
    )
    monkeypatch.setattr(
        evidence, "_changed_definitions",
        lambda *args: pytest.fail("invalid anchor must not trigger GitHub compare"),
    )
    projection = {**subject, "anchors": [{"lesson": "LL-53"}]}
    envelope = SimpleNamespace(repository="Blummer92/agent-os")
    assert not evidence.projection_is_current({}, envelope, projection, object())


def test_projection_source_refs_are_capped_to_two_related_github_links(monkeypatch):
    """One original Notion URL plus two related refs is the public v5 maximum."""
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: None)
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *args: True)
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda result: (SimpleNamespace(lesson_id="LL-53"),),
    )
    monkeypatch.setattr(
        evidence, "bind_selected_lesson_row_reader",
        lambda reader: lambda lesson_id: [{
            "object": "page", "id": "c" * 32, "url": NOTION,
        }],
    )
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: ())
    refs = tuple(
        f"https://github.com/Blummer92/agent-os/issues/{number}"
        for number in (4190, 4308, 4332)
    )
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson_id, rows: SimpleNamespace(canonical_github_refs=refs),
    )
    payload = _result()
    projection = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(issue_number=4308),
        None, payload, object(), object(),
    )
    assert projection["readback"] == {"LL-53": "verified"}
    assert projection["sources"] == {"LL-53": [NOTION, *refs[:2]]}
    assert refs[2] not in str(projection)
    sealed = evidence.seal_source_projection(projection, payload, "bounded-test-token")
    assert evidence.verify_source_projection(sealed, payload, "bounded-test-token")


# Changed-definition selection is public *advisory* evidence. The following
# synthetic matcher fixtures distinguish continue-vs-break mutations without
# pretending to validate a live GitHub compare or real Notion guidance.
from dataclasses import dataclass


@dataclass(frozen=True)
class _AstProbeRequest:
    structural_findings: tuple = ()


def _ast_finding(name, line, *, path="pkg/bridge.py"):
    return SimpleNamespace(
        source_path=path, kind="function_definition", name=name,
        line_start=line, line_end=line + 2, blob_sha1="d" * 40,
    )


def _run_projection_ast_probe(
    monkeypatch, *, lessons=("LL-53",), findings=(),
    touched=None, matched=None, allowed=None, combined_sources=False,
    selection_reason_codes=(),
):
    subject = _legacy()
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: subject)
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda result: tuple(SimpleNamespace(lesson_id=lesson) for lesson in lessons),
    )
    monkeypatch.setattr(
        evidence, "bind_selected_lesson_row_reader",
        lambda reader: lambda lesson_id: (
            [{"object": "page", "id": "c" * 32, "url": NOTION}]
            if combined_sources else ()
        ),
    )
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: ())
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson_id, rows: SimpleNamespace(
            lesson_id=lesson_id, canonical_github_refs=(),
        ),
    )
    monkeypatch.setattr(
        evidence, "_as_selection_candidate",
        lambda lesson: SimpleNamespace(
            knowledge_id=lesson.lesson_id,
            applicability_cases=("reviewed-definition",),
        ),
    )
    monkeypatch.setattr(
        evidence, "_parse_definition_case",
        lambda case: ("pkg/bridge.py", "d" * 40),
    )
    monkeypatch.setattr(
        evidence, "_changed_definitions",
        lambda *args: (list(findings), touched if touched is not None else {}),
    )
    monkeypatch.setattr(
        evidence, "evaluate_applicability",
        lambda observed, candidate: SimpleNamespace(
            matched=matched is None or candidate.knowledge_id in matched,
            satisfied=(0,),
        ),
    )
    monkeypatch.setattr(
        evidence, "_definition_case_satisfied",
        lambda case, one: allowed is None or one.structural_findings[0].name in allowed,
    )
    result = _result()
    result["selected_lesson_ids"] = list(lessons)
    result["selected_lessons"] = [
        {"lesson_id": item, "selection_reason_codes": list(selection_reason_codes)}
        for item in lessons
    ]
    return evidence.build_projection(
        {"comment": {"id": 777}} if combined_sources else {},
        SimpleNamespace(repository="Blummer92/agent-os", issue_number=4308),
        _AstProbeRequest(), result, object(), object(),
        combined_sources=combined_sources,
    )



def test_v6_composition_combines_verified_notion_source_with_changed_code(monkeypatch):
    from agent_os_execution_service import ckr6_card_evidence as evidence_module

    projection = _run_projection_ast_probe(
        monkeypatch,
        findings=(_ast_finding("refresh", 40),),
        touched={"pkg/bridge.py": {40}},
        combined_sources=True,
    )
    assert projection["readback"] == {"LL-53": "verified"}
    assert projection["sources"]["LL-53"] == [NOTION]
    assert projection["head"] == "a" * 40
    assert projection["pr"] == 4308
    assert [(x["lesson"], x["changed_line"]) for x in projection["anchors"]] == [
        ("LL-53", 40),
    ]
    sealed = evidence_module.seal_source_projection(
        projection, _result(), "bounded-test-token",
    )
    assert evidence_module.verify_source_projection(
        sealed, _result(), "bounded-test-token",
    )
    receipt = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in _result().items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=sealed,
    )
    assert "ckr6-card-data:v6" in receipt
    assert "Guidance delivery:** Not verified" in receipt
    assert "Inspect verified changed line 40" in receipt
    assert "pkg/bridge.py#L40" in receipt
    assert "provider-received-verified" not in receipt
    assert bridge.parse_ckr6_result_comment(receipt) == _result()


def test_v6_composition_does_not_claim_code_match_without_verified_line(monkeypatch):
    projection = _run_projection_ast_probe(
        monkeypatch, combined_sources=True, findings=(), touched={},
    )
    assert projection["readback"] == {"LL-53": "verified"}
    assert projection["sources"]["LL-53"] == [NOTION]
    assert projection["anchors"] == []
    sealed = evidence.seal_source_projection(
        projection, _result(), "bounded-test-token",
    )
    card = bridge.serialize_ckr6_result_comment(
        {k: v for k, v in _result().items() if k != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=sealed,
    )
    assert "card-data:v6" in card
    assert "No changed code line has been verified" in card
    assert "independent QA before claiming compliance" in card
    assert "Possible code match:" not in card


def test_code_matcher_continues_to_second_relevant_selected_lesson(monkeypatch):
    projection = _run_projection_ast_probe(
        monkeypatch, lessons=("LL-53", "LL-54"),
        findings=(_ast_finding("refresh", 40),),
        touched={"pkg/bridge.py": {40}},
        matched={"LL-54"},
    )
    assert [(anchor["lesson"], anchor["name"], anchor["changed_line"])
            for anchor in projection["anchors"]] == [("LL-54", "refresh", 40)]


def test_code_matcher_continues_after_nonmatching_definition(monkeypatch):
    projection = _run_projection_ast_probe(
        monkeypatch,
        findings=(_ast_finding("unrelated", 10), _ast_finding("matched", 20)),
        touched={"pkg/bridge.py": {10, 20}},
        allowed={"matched"},
    )
    assert [(a["name"], a["changed_line"]) for a in projection["anchors"]] == [
        ("matched", 20),
    ]


def test_code_matcher_continues_after_untouched_definition_and_missing_path(monkeypatch):
    projection = _run_projection_ast_probe(
        monkeypatch,
        findings=(
            _ast_finding("untouched", 10, path="pkg/unrelated.py"),
            _ast_finding("matched", 20),
        ),
        touched={"pkg/bridge.py": {20}},
    )
    assert [(a["name"], a["changed_line"]) for a in projection["anchors"]] == [
        ("matched", 20),
    ]


def test_code_matcher_verifies_changed_first_line_and_exact_four_anchor_cap(monkeypatch):
    findings = tuple(_ast_finding(f"refresh{index}", 10 * index)
                     for index in range(1, 6))
    touched = {"pkg/bridge.py": {10, 20, 30, 40, 50}}
    projection = _run_projection_ast_probe(
        monkeypatch, findings=findings, touched=touched,
    )
    assert len(projection["anchors"]) == 4
    assert [(a["name"], a["changed_line"]) for a in projection["anchors"]] == [
        ("refresh1", 10), ("refresh2", 20),
        ("refresh3", 30), ("refresh4", 40),
    ]
    assert evidence.validate_projection(projection, _legacy_payload()) == projection


def test_legacy_changed_definition_renders_exact_safe_advisory_wording():
    projection = _legacy()
    projection["anchors"] = [{
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44,
        "blob": "d" * 40,
    }]
    base = "https://github.com/Blummer92/agent-os/blob/" + "a" * 40
    code_line = f"{base}/pkg/bridge.py#L44"
    definition = f"{base}/pkg/bridge.py#L40-L61"
    expected = (
        "- " + chr(96) + "LL-53" + chr(96) +
        " · **Possible code match:** The PR changes"
        f" [Code line 44]({code_line}) inside the function " + chr(96) + "refresh" + chr(96) +
        f" ([Code definition · 40–61]({definition}))."
        " That matches a reviewed code-structure condition."
        " **Review:** Compare this change with the lesson's guidance."
    )
    lines = evidence.render_locations("Blummer92/agent-os", projection, ["LL-53"])
    assert lines[-1] == expected
    assert "Verified compliance" not in "\n".join(lines)


def test_legacy_unknown_source_status_uses_exact_nonmisleading_fallback():
    projection = _legacy()
    lines = evidence.render_locations("Blummer92/agent-os", projection, ["LL-53"])
    assert lines[-1] == (
        "- " + chr(96) + "LL-53" + chr(96) +
        " · Original lesson link was not verified."
    )



# PR #4339: exact v6 mutation survivors, tested without live Notion or writes.
def _v6_issue_scope():
    return {
        "issue": 4190,
        "updated_at": "2026-12-13T00:00:00Z",
        "body_sha256": "a" * 64,
        "required_files": ["pkg/bridge.py"],
    }


def _v6_signed(*, source_verified=True, with_anchor=False, with_issue_scope=False):
    projection = _combined_source()
    if not source_verified:
        projection["sources"] = {}
        projection["readback"] = {"LL-53": "reader-unavailable"}
    if with_anchor:
        projection["anchors"] = _four_anchors()[:1]
    if with_issue_scope:
        projection["issue_scope"] = _v6_issue_scope()
    return evidence.seal_source_projection(projection, _result(), "bounded-test-token")


def _v6_body(projection):
    payload = _result()
    return bridge.serialize_ckr6_result_comment(
        {k: v for k, v in payload.items() if k != "request_comment_id"},
        request_comment_id=777,
        presentation_card=True,
        card_projection=projection,
    )


def test_v6_issue_scope_is_sealed_validated_and_rendered_at_exact_head():
    """Optional verified issue scope must not be silently stripped."""
    signed = _v6_signed(with_issue_scope=True)
    assert signed["issue_scope"] == _v6_issue_scope()
    assert evidence.validate_projection(signed, _result()) == signed
    assert evidence.verify_source_projection(signed, _result(), "bounded-test-token")
    card = _v6_body(signed)
    assert "ckr6-card-data:v6" in card
    assert bridge.parse_ckr6_result_comment(card) == _result()
    modified = deepcopy(signed)
    modified["issue_scope"]["body_sha256"] = "b" * 64
    assert not evidence.verify_source_projection(modified, _result(), "bounded-test-token")
    # Shape validation deliberately does not verify the producer MAC.
    assert evidence.validate_projection(modified, _result()) == modified


def test_v6_issue_scope_schema_rejects_unrecognized_or_partial_scopes():
    projection = _combined_source()
    projection["issue_scope"] = {"issue": 4190}
    with pytest.raises(ValueError):
        evidence.seal_source_projection(projection, _result(), "bounded-test-token")
    projection["issue_scope"] = _v6_issue_scope()
    projection["issue_scope"]["private_guidance"] = "do not expose"
    with pytest.raises(ValueError):
        evidence.seal_source_projection(projection, _result(), "bounded-test-token")


@pytest.mark.parametrize(("v5", "v6", "expected"), [
    (False, False, "version"),
    (True, False, "scope"),
    (True, True, "version"),
])
def test_v6_renderer_rejects_wrong_version_flags_before_emitting_card(v5, v6, expected):
    signed = _v6_signed()
    serialized = bridge._canonical_result_json(_result())
    with pytest.raises(ValueError, match=expected):
        bridge._card_result_body(_result(), serialized, projection=signed, v5=v5, v6=v6)


def test_v5_renderer_rejects_v6_scope_and_does_not_downgrade():
    signed_v5 = evidence.seal_source_projection(_source(), _result(), "bounded-test-token")
    serialized = bridge._canonical_result_json(_result())
    with pytest.raises(ValueError, match="scope"):
        bridge._card_result_body(_result(), serialized, projection=signed_v5, v6=True)
    with pytest.raises(ValueError, match="version"):
        bridge._card_result_body(_result(), serialized, projection=signed_v5)


@pytest.mark.parametrize("source_verified,with_anchor,expected_focus,expected_qa", [
    (False, False, "The Notion source has not been verified", "Resolve unverified selected-lesson source readbacks"),
    (False, True, "The Notion source has not been verified", "Resolve unverified selected-lesson source readbacks"),
    (True, False, "Read the verified Notion lesson", "obtain changed-code evidence and independent QA"),
    (True, True, "Inspect verified changed line 1", "Review the linked changed-code line"),
])
def test_v6_review_focus_is_finite_and_never_promotes_unverified_source(
    source_verified, with_anchor, expected_focus, expected_qa,
):
    signed = _v6_signed(source_verified=source_verified, with_anchor=with_anchor)
    body = _v6_body(signed)
    assert "ckr6-card-data:v6" in body
    assert expected_focus in body
    assert expected_qa in body
    assert "**Guidance delivery:** Not verified" in body
    assert "**Independent QA:** Not verified" in body
    if not source_verified:
        assert "Read the verified Notion lesson" not in body
        assert "Guardrail and What To Do Next Time in the private Notion source." not in body
        assert "[Lesson LL-53 · Notion](" not in body
    assert bridge.parse_ckr6_result_comment(body) == _result()


def test_v6_without_reader_preserves_exact_pr_scope_and_reports_unavailable(monkeypatch):
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: deepcopy(_legacy()))
    monkeypatch.setattr(evidence, "selection_from_verified_result",
                        lambda result: (SimpleNamespace(lesson_id="LL-53"),))
    result = _result()
    projection = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(issue_number=4308),
        None, result, object(), None, combined_sources=True,
    )
    assert projection == {
        **_legacy(), "readback": {"LL-53": "reader-unavailable"},
    }
    assert projection["sources"] == {}
    signed = evidence.seal_source_projection(projection, result, "bounded-test-token")
    assert evidence.verify_source_projection(signed, result, "bounded-test-token")


@pytest.mark.parametrize("readbacks,expected", [
    ({"LL-53": "verified"}, "source-readback:verified"),
    ({"LL-53": "reader-unavailable"}, "source-readback:reader-unavailable"),
    ({"LL-53": "digest-mismatch", "LL-54": "verified"}, "source-readback:digest-mismatch,verified"),
    ({"LL-53": "verified", "LL-54": "verified"}, "source-readback:verified"),
])
def test_source_diagnostic_reports_only_finite_statuses(readbacks, expected):
    for projection in (
        {"issue": 4308, "request": 777, "sources": {}, "readback": readbacks},
        {**_combined_source(), "readback": readbacks},
        {**_combined_source(), "readback": readbacks, "issue_scope": _v6_issue_scope()},
    ):
        output = evidence.source_projection_diagnostic(projection)
        assert output == expected
        assert "LL-" not in output and "notion" not in output.lower()


@pytest.mark.parametrize("readbacks", [
    {}, {"LL-0": "verified"}, {"bad": "verified"}, {"LL-53": "unknown"},
    {"LL-53": False}, {"LL-53": None}, {"LL-53": []},
    {f"LL-{n}": "verified" for n in range(1, 22)},
])
def test_source_diagnostic_rejects_invalid_or_unbounded_statuses(readbacks):
    projection = {**_combined_source(), "readback": readbacks}
    assert evidence.source_projection_diagnostic(projection) == "source-diagnostic-unavailable"


@pytest.mark.parametrize("bad", [
    None, [], (), True, False, "not-a-projection",
    {}, {"issue": 4308, "request": 777, "readback": {"LL-53": "verified"}},
    {**_combined_source(), "private_guidance": "secret"},
    {**_combined_source(), "pr": None, "extra": True},
])
def test_source_diagnostic_rejects_unknown_scopes_without_leakage(bad):
    assert evidence.source_projection_diagnostic(bad) == "source-diagnostic-unavailable"


def test_source_diagnostic_accepts_exact_boundaries():
    values = {f"LL-{n}": "reader-unavailable" for n in range(1, 21)}
    projection = {**_combined_source(), "readback": values}
    assert evidence.source_projection_diagnostic(projection) == "source-readback:reader-unavailable"


def test_source_diagnostic_rejects_wrong_types_even_with_matching_keys():
    source = {**_source(), "readback": {"LL-53": 1}}
    assert evidence.source_projection_diagnostic(source) == "source-diagnostic-unavailable"
    source["readback"] = {17: "verified"}
    assert evidence.source_projection_diagnostic(source) == "source-diagnostic-unavailable"


def test_v6_result_card_enforces_raw_size_before_decoding(monkeypatch):
    """Fail closed before allocating or decoding an oversized untrusted card."""
    body = (
        bridge.CKR6_RESULT_MARKER + "\n" + bridge._CARD_V6_PREFIX
        + ("A" * (2 * bridge.MAX_RESULT_COMMENT_BYTES + 20))
        + bridge._CARD_PAYLOAD_SUFFIX
    )
    monkeypatch.setattr(
        bridge.base64, "b64decode",
        lambda *args, **kwargs: pytest.fail("oversized card reached base64 decoder"),
    )
    with pytest.raises(ValueError, match="^CKR6 result card exceeds the bounded comment size$"):
        bridge.parse_ckr6_result_comment(body)


def test_v6_result_card_enforces_decoded_result_size_before_json(monkeypatch):
    """Bounding encoded input alone cannot replace the decoded receipt bound."""
    from base64 import b64encode

    huge = b64encode(b"x" * bridge.MAX_RESULT_COMMENT_BYTES).decode("ascii")
    body = (
        bridge.CKR6_RESULT_MARKER + "\n" + bridge._CARD_V6_PREFIX + huge
        + bridge._CARD_PAYLOAD_SUFFIX
    )
    monkeypatch.setattr(
        bridge.json, "loads",
        lambda *args, **kwargs: pytest.fail("oversized receipt reached JSON decoder"),
    )
    with pytest.raises(ValueError, match="^CKR6 result card payload exceeds the bounded comment size$"):
        bridge.parse_ckr6_result_comment(body)


def test_v6_result_card_refuses_ignored_base64_junk_before_canonical_comparison():
    """Malformed transport bytes are rejected at their own trust boundary."""
    body = _v6_body(_v6_signed())
    for malformed, reason in (
        (
            body.replace("ckr6-card-data:v6 ", "ckr6-card-data:v6 !", 1),
            "^CKR6 result card data is malformed$",
        ),
        (
            body.replace("ckr6-card-evidence:v1 ", "ckr6-card-evidence:v1 !", 1),
            "^CKR6 card evidence is malformed$",
        ),
    ):
        assert malformed != body
        with pytest.raises(ValueError, match=reason):
            bridge.parse_ckr6_result_comment(malformed)



def test_v6_unavailable_reader_derives_readback_from_exact_selected_result(monkeypatch):
    """A missing reader cannot substitute a stale or missing selection payload."""
    result = _result()
    requested = []
    monkeypatch.setattr(
        evidence, "build_issue_scope_projection",
        lambda *args: deepcopy(_legacy()),
    )

    def select_exact_result(value):
        assert value is result
        requested.append(value)
        return (SimpleNamespace(lesson_id="LL-53"),)

    monkeypatch.setattr(evidence, "selection_from_verified_result", select_exact_result)
    projection = evidence.build_projection(
        {"comment": {"id": 777}}, SimpleNamespace(issue_number=4308),
        None, result, object(), None, combined_sources=True,
    )
    assert requested == [result]
    assert projection["readback"] == {"LL-53": "reader-unavailable"}
    assert projection["sources"] == {}
    assert projection["pr"] == 4308


def test_v5_missing_original_notion_link_keeps_explicit_fallback():
    """v5 must not silently drop the missing selected-row readback warning."""
    projection = {
        "issue": 4308, "request": 777, "sources": {},
        "readback": {"LL-53": "reader-unavailable"},
    }
    body = _v6_body(evidence.seal_source_projection(
        projection, _result(), "bounded-test-token",
    ))
    assert "ckr6-card-data:v5" in body
    assert "**Lesson source:** Original Notion link was not verified in this result." in body
    assert "a trusted selected-row readback is required" in body
    assert "[Lesson LL-53 · Notion](" not in body
    assert bridge.parse_ckr6_result_comment(body) == _result()


def test_v4_result_keeps_no_v6_guidance_delivery_claims():
    """v6 wording and the v5 source status must not leak into v4 bytes."""
    bare = {key: val for key, val in _result().items() if key != "request_comment_id"}
    body = bridge.serialize_ckr6_result_comment(
        bare, request_comment_id=777, presentation_card=True,
    )
    assert "ckr6-card-data:v4" in body
    assert "**Guidance delivery:**" not in body
    assert "**Lesson source:** Original Notion link was not verified" not in body
    assert bridge.parse_ckr6_result_comment(body) == _result()


def test_v6_class_definition_anchor_uses_correct_review_language():
    """A class definition cannot be rendered as a verified function match."""
    projection = _combined_source()
    projection["anchors"] = [{
        **_four_anchors()[0], "kind": "class_definition", "name": "Updater",
    }]
    body = _v6_body(evidence.seal_source_projection(
        projection, _result(), "bounded-test-token",
    ))
    assert "changes the class `Updater`" in body
    assert "changes the function `Updater`" not in body
    assert "Inspect verified changed line 1" in body
    assert "**Independent QA:** Not verified" in body
    assert bridge.parse_ckr6_result_comment(body) == _result()


@pytest.mark.parametrize("version", ("v5", "v6"))
def test_source_version_cannot_be_parsed_without_evidence(version):
    """Versioned source claims require their own canonical evidence comment."""
    payload = _result()
    card = bridge._card_result_body(
        payload, bridge._canonical_result_json(payload),
        projection=None, v5=version == "v5", v6=version == "v6",
    )
    with pytest.raises(ValueError, match="source card requires authenticated source evidence"):
        bridge.parse_ckr6_result_comment(card)


def test_default_direct_card_renderer_stays_v4():
    payload = _result()
    body = bridge._card_result_body(payload, bridge._canonical_result_json(payload))
    assert body.startswith(bridge.CKR6_RESULT_MARKER + "\n" + bridge._CARD_PAYLOAD_PREFIX)
    assert bridge.parse_ckr6_result_comment(body) == payload


def test_bare_result_receipt_rejects_noncanonical_json_ordering():
    """An object of valid shape is rejected if it isn't canonical compact JSON."""
    bad = bridge.CKR6_RESULT_MARKER + "\n" + '{"z":1,"a":2}'
    with pytest.raises(ValueError, match="canonical compact JSON"):
        bridge.parse_ckr6_result_comment(bad)


@pytest.mark.parametrize("serialized", [
    "[]", "[1,2]", "null", "42", '"string"', "true",
])
def test_receipt_parser_rejects_canonical_nondict_json(serialized):
    """Only canonical JSON *objects* may be trusted as CKR6 machine results."""
    with pytest.raises(ValueError, match="canonical compact JSON"):
        bridge.parse_ckr6_result_comment(bridge.CKR6_RESULT_MARKER + "\n" + serialized)


def test_signed_v6_card_suppresses_result_only_unverified_github_refs():
    """A verified PR projection must not mix in unverified receipt-only links."""
    result = _result()
    unverified = "https://github.com/Blummer92/agent-os/issues/4188"
    result["canonical_github_refs"] = [unverified]
    source = evidence.seal_source_projection(
        _combined_source(), result, "bounded-test-token",
    )
    body = bridge.serialize_ckr6_result_comment(
        {key: value for key, value in result.items() if key != "request_comment_id"},
        request_comment_id=777, presentation_card=True,
        card_projection=source,
    )
    assert "ckr6-card-data:v6" in body
    assert unverified not in body
    assert "[PR #4308]" in body
    assert bridge.parse_ckr6_result_comment(body) == result


def test_v6_verified_code_anchor_does_not_disappear_when_source_unavailable():
    """Code provenance and source-guidance verification are independent facts."""
    signed = _v6_signed(source_verified=False, with_anchor=True)
    card = _v6_body(signed)
    assert "ckr6-card-data:v6" in card
    assert "The Notion source has not been verified for this selection." in card
    assert "Changed code line 1 in `pkg/file0.py` is verified" in card
    assert "compliance with the private lesson guidance cannot be assessed" in card
    assert "no changed-code line is verified" not in card
    assert "Read the verified Notion lesson" not in card
    assert "Resolve unverified selected-lesson source readbacks" in card
    assert bridge.parse_ckr6_result_comment(card) == _result()


@pytest.mark.parametrize("with_code_overlap", [False, True])
def test_v6_linked_issue_scope_and_code_overlap_are_visible_without_authority(with_code_overlap):
    """The optional exact issue snapshot cannot vanish from a signed v6 card."""
    projection = _combined_source()
    projection["issue_scope"] = _v6_issue_scope()
    if with_code_overlap:
        projection["anchors"] = [{**_four_anchors()[0], "path": "pkg/bridge.py"}]
    signed = evidence.seal_source_projection(projection, _result(), "bounded-test-token")
    card = _v6_body(signed)
    assert "ckr6-card-data:v6" in card
    assert "**Linked issue scope (context, not a selection reason):**" in card
    assert "[Issue #4190](https://github.com/Blummer92/agent-os/issues/4190)" in card
    assert "lists these required files: `pkg/bridge.py`." in card
    assert "This context does not establish whether a lesson applies to the change." in card
    if with_code_overlap:
        assert "**Issue-to-code overlap:**" in card
        assert "Verified changed-code evidence also touches `pkg/bridge.py`." in card
        assert "does not mean the issue metadata caused CKR6 to select the lesson." in card
    else:
        assert "**Issue-to-code overlap:**" not in card
    assert bridge.parse_ckr6_result_comment(card) == _result()


@pytest.mark.parametrize("verified_lessons", [(), ("LL-53",), ("LL-53", "LL-54")])
def test_v5_source_banner_follows_signed_readback_not_rendered_markdown(verified_lessons):
    """Mixed source status must not be misreported by a rendered-text heuristic."""
    payload = _result()
    payload["selected_lesson_ids"] = ["LL-53", "LL-54"]
    payload["selected_lessons"].append({
        "lesson_id": "LL-54",
        "selection_reason_codes": ["exact-library-match"],
    })
    source = {
        "issue": 4308, "request": 777,
        "readback": {
            lesson: ("verified" if lesson in verified_lessons else "reader-unavailable")
            for lesson in payload["selected_lesson_ids"]
        },
        "sources": {
            lesson: ["https://www.notion.so/" + ("c" if lesson == "LL-53" else "d") * 32]
            for lesson in verified_lessons
        },
    }
    signed = evidence.seal_source_projection(source, payload, "bounded-test-token")
    body = bridge.serialize_ckr6_result_comment(
        {key: value for key, value in payload.items() if key != "request_comment_id"},
        request_comment_id=777, presentation_card=True, card_projection=signed,
    )
    assert "ckr6-card-data:v5" in body
    assert ("**Lesson source:** Original Notion link was not verified" in body) == (not verified_lessons)
    for lesson in payload["selected_lesson_ids"]:
        assert ("[Lesson " + lesson + " · Notion](" in body) == (lesson in verified_lessons)
    assert bridge.parse_ckr6_result_comment(body) == payload


def test_v6_projection_binds_verified_ckr2_match_to_source_with_existing_probe(monkeypatch):
    """Reuse Phase 2 CKR11, PR scope, AST and selection composition."""
    observed_requests = []

    def inspect_public_match(request, candidate):
        assert isinstance(request, _AstProbeRequest)
        assert request.structural_findings == ()
        assert candidate.knowledge_id == "LL-53"
        observed_requests.append(candidate.knowledge_id)
        return {"case": 1, "tokens": ["existing", "validator"]}

    monkeypatch.setattr(evidence, "_public_selection_match", inspect_public_match)
    matched = _run_projection_ast_probe(
        monkeypatch, combined_sources=True,
        selection_reason_codes=("applicability-evidence-text-match",),
    )
    assert matched["sources"]["LL-53"] == [NOTION]
    assert matched["readback"]["LL-53"] == "verified"
    assert matched["match_basis"] == {
        "LL-53": {"case": 1, "tokens": ["existing", "validator"]},
    }
    assert matched["head"] == "a" * 40
    assert matched["pr"] == 4308
    assert observed_requests == ["LL-53"]


def test_v6_projection_does_not_add_match_without_canonical_reason(monkeypatch):
    monkeypatch.setattr(
        evidence, "_public_selection_match",
        lambda request, candidate: {"case": 1, "tokens": ["existing", "validator"]},
    )
    result = _run_projection_ast_probe(
        monkeypatch, combined_sources=True,
        selection_reason_codes=("target-path-match",),
    )
    assert result["readback"]["LL-53"] == "verified"
    assert "match_basis" not in result


def test_v6_match_projection_never_leaks_into_legacy_v4_path(monkeypatch):
    monkeypatch.setattr(
        evidence, "_public_selection_match",
        lambda request, candidate: {"case": 1, "tokens": ["existing", "validator"]},
    )
    result = _run_projection_ast_probe(
        monkeypatch, combined_sources=False,
        selection_reason_codes=("applicability-evidence-text-match",),
    )
    assert "match_basis" not in result


def test_v6_renderer_complete_evidence_sections_and_unverified_claims_are_exact():
    """Existing Phase 2 signed projection drives the full canonical renderer."""
    signed = _v6_signed(source_verified=True, with_anchor=False)
    body = _v6_body(signed)
    assert "**Before coding:** Review the selected guidance; selection alone does not prove use." in body
    assert "**Code evidence:** No changed code line has been verified for this lesson." in body
    assert "**Independent QA:** Not verified in this result. Passing CI alone does not establish lesson compliance." in body
    assert (
        "**Guidance delivery:** Not verified in this card. A source readback "
        "does not establish provider receipt or application."
    ) in body
    assert body.count("<details>") == body.count("</details>") == 3
    assert "<details>\n<summary>📚 Lessons and match reasons</summary>" in body
    assert "<details>\n<summary>🔗 Evidence and source links</summary>" in body
    assert "<details>\n<summary>🧪 QA and next steps</summary>" in body
    assert body.count("XXXX") == 0
    assert bridge.parse_ckr6_result_comment(body) == _result()


def test_v6_renderer_signed_issue_scope_and_code_anchor_disclaimers_are_exact():
    signed = _v6_signed(
        source_verified=True, with_anchor=True, with_issue_scope=True,
    )
    body = _v6_body(signed)
    assert "**Independent QA:** Not verified in this result. Passing CI alone does not establish lesson compliance." in body
    assert "**Code evidence:** The PR changes the function" in body
    assert "**Guidance delivery:** Not verified in this card. A source readback does not establish provider receipt or application." in body
    assert body.count("<details>") == body.count("</details>") == 3
    assert "XXXX" not in body
    assert bridge.parse_ckr6_result_comment(body) == _result()


def test_phase2_public_trace_continues_after_duplicate_only_evidence(monkeypatch):
    """Reuses current CKR2 projection function to distinguish continue from break."""
    trace = SimpleNamespace(
        matched=True,
        reason_codes=("applicability-evidence-text-match",),
        satisfied=(0, 1),
        evidence=((0, ("existing", "existing")),
                  (1, ("existing", "validator"))),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: trace)
    request = SimpleNamespace(capability_keywords=("reuse existing validator",))
    assert evidence._public_selection_match(request, object()) == {
        "case": 2, "tokens": ["existing", "validator"],
    }


def test_phase2_no_match_card_reuses_safe_proposal_copy(monkeypatch):
    """A true completed no-selection must be a proposal, never a new Notion write."""
    monkeypatch.setattr(bridge, "result_proves_complete_assessment", lambda *_: True)
    result = _result()
    result["status"] = "not-needed"
    result["selected_lesson_ids"] = []
    result["selected_lessons"] = []
    body = bridge._admission_card(
        result, title="No lesson selected", ids=[],
        request="#777", projection=None, v5=False, v6=False,
    )
    assert "A new lesson requires independently reviewed reusable evidence for this task and commit." in body
    assert " (instructions only; this link does not create a lesson)." in body
    assert "**Before coding:** No lesson was selected in this result." in body
    assert body.count("<details>") == body.count("</details>") == 3
    assert "XXXX" not in body


def test_phase2_v4_context_limit_and_issue_pr_links_are_stable():
    """Validated public references use the existing single canonical renderer."""
    result = _result()
    result["canonical_github_refs"] = [
        f"https://github.com/Blummer92/agent-os/issues/{i}"
        for i in (4190, 4191, 4192, 4193, 4194)
    ]
    body = bridge._admission_card(
        result, title="Lessons selected", ids=["LL-53"],
        request="#777", projection=None, v5=False, v6=False,
    )
    for i in (4190, 4191, 4192, 4193):
        assert f"- [Issue #{i}](https://github.com/Blummer92/agent-os/issues/{i})" in body
    assert "https://github.com/Blummer92/agent-os/issues/4194" not in body
    assert "XXXX" not in body
