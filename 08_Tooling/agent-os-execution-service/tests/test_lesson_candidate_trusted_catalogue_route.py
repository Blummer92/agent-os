"""QA F-02/F-03/F-06: the governed CKR5 route uses only trusted catalogue evidence."""
import io
import json
from urllib.error import HTTPError, URLError

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
from test_lesson_learning_loop import _learning_envelope, candidate


def request(**changes):
    changes.setdefault("root_cause_or_diagnosis",
                       "The guarded duplicate-review route lacked a complete trusted catalogue.")
    return _learning_envelope("lesson-candidate", "candidate", candidate(**changes))


def simulate(monkeypatch, read=None, **changes):
    route = type("Route", (), {
        "execute_read": staticmethod(read) if read else None,
        "reason_code": "connector-surface-unavailable",
    })()
    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: route)
    return bridge.execute_envelope(request(**changes), retrieval_required=False)


def decision(result):
    return result["lesson_proposal"]["publication_review"]


def nonauthorizing(result):
    for flag in ("execution_authorized", "github_writes_authorized",
                 "merge_authorized", "closure_authorized", "side_effects_performed"):
        assert result[flag] is False
    assert decision(result)["publication_authorized"] is False


def test_candidate_requires_the_canonical_reader():
    assert bridge.classify_envelope(request())["retrieval_required"] is True


def test_caller_complete_empty_does_not_claim_novelty(monkeypatch):
    result = simulate(monkeypatch, existing_lessons=[], existing_set_complete=True)
    assert result["status"] == "reusable-new"
    assert decision(result)["verdict"] == "human-review"
    assert "existing-set-incomplete" in decision(result)["reason_codes"]
    assert result["notion_read_performed"] is False
    nonauthorizing(result)


def test_only_complete_terminal_host_read_can_finish_review(monkeypatch):
    calls = []
    def read(query):
        calls.append(dict(query))
        return {"results": [], "has_more": False, "next_cursor": None}
    result = simulate(monkeypatch, read, existing_lessons=[], existing_set_complete=False)
    assert decision(result)["verdict"] == "no-lexical-match"
    assert "novelty-not-semantically-verified" in decision(result)["reason_codes"]
    assert result["notion_read_performed"] is True
    assert len(calls) == 1 and calls[0]["max_results"] == 2000
    nonauthorizing(result)


def test_truncated_host_read_overrides_caller_complete(monkeypatch):
    def read(query):
        return {"results": [], "has_more": True, "next_cursor": "more"}
    result = simulate(monkeypatch, read, existing_lessons=[], existing_set_complete=True)
    assert decision(result)["verdict"] == "human-review"
    assert "existing-set-incomplete" in decision(result)["reason_codes"]
    assert result["notion_read_performed"] is True
    nonauthorizing(result)


def test_oversized_caller_rows_rejected_before_read(monkeypatch):
    def forbidden(query):
        raise AssertionError("untrusted rows should be rejected before provider read")
    result = simulate(monkeypatch, forbidden, existing_lessons=[{}] * 26,
                      existing_set_complete=True)
    assert result["status"] == "rejected"
    assert result["lesson_proposal"] is None
    assert result["notion_read_performed"] is False



@pytest.mark.parametrize("field", ["Lesson Learned", "What To Do Next Time", "Guardrail"])
@pytest.mark.parametrize("length", [513, 1024])
def test_trusted_catalogue_accepts_legacy_long_comparison_fields(monkeypatch, field, length):
    """A complete protected read may contain 513-1024 chars in comparison fields."""
    from ckr_v2_fixtures import notion_row, rich_text_property

    row = notion_row(997, title="Historical lesson about independent review")
    if field == "Lesson Learned":
        row["properties"][field]["title"] = [{"plain_text": "T" * length}]
    else:
        row["properties"][field] = rich_text_property("T" * length)

    result = simulate(monkeypatch, lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    })
    assert result["notion_read_performed"] is True
    assert result["status"] == "reusable-new"
    assert all(not reason.startswith("catalogue-") for reason in result["reason_codes"])
    assert decision(result)["verdict"] != "human-review" or (
        "existing-set-incomplete" not in decision(result)["reason_codes"]
    )
    nonauthorizing(result)


@pytest.mark.parametrize("field", ["title", "what_to_do_next_time", "guardrail"])
def test_public_caller_summaries_still_reject_513_chars_before_any_notion_read(monkeypatch, field):
    """Wider trusted comparison must not relax public caller-supplied inputs."""
    caller_row = {
        "lesson_id": "LL-997", "source_revision": "2026-11-20T10:00:00.000Z",
        "title": "Historical lesson", "what_to_do_next_time": "Keep guardrails",
        "guardrail": "Never bypass comparison", "canonical_github_refs": [],
    }
    caller_row[field] = "T" * 513
    calls = []
    def forbidden_read(_query):
        calls.append("read")
        raise AssertionError("caller evidence must be validated first")

    result = simulate(monkeypatch, forbidden_read, existing_lessons=[caller_row])
    assert result["status"] == "rejected"
    assert result["notion_read_performed"] is False
    assert result["lesson_proposal"] is None
    assert not calls


@pytest.mark.parametrize("field", ["Lesson Learned", "What To Do Next Time", "Guardrail"])
def test_trusted_catalogue_over_1024_still_fails_closed(monkeypatch, field):
    from ckr_v2_fixtures import notion_row, rich_text_property

    row = notion_row(998, title="Historical lesson")
    if field == "Lesson Learned":
        row["properties"][field]["title"] = [{"plain_text": "T" * 1025}]
    else:
        row["properties"][field] = rich_text_property("T" * 1025)

    result = simulate(monkeypatch, lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    })
    assert result["notion_read_performed"] is True
    assert result["status"] == "reusable-new"
    assert "catalogue-row-unusable" in result["reason_codes"]
    assert decision(result)["verdict"] == "human-review"
    assert "existing-set-incomplete" in decision(result)["reason_codes"]
    nonauthorizing(result)



def test_post_read_trusted_conversion_failure_reports_attempt_without_leaking(monkeypatch):
    """An unexpected conversion failure after a complete trusted read stays distinguishable."""
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service import lesson_learning_loop

    private = "private-page-title-token"
    row = notion_row(999, title="Safe comparison")
    calls = []
    def read(_query):
        calls.append(private)
        return {"results": [row], "has_more": False, "next_cursor": None}

    def invalid_trusted_conversion(raw, limit, *, field_limit=512):
        if limit == 2000:
            raise ValueError("existing trusted guidance must be " + private)
        return lesson_learning_loop._parse_existing_rows_original(
            raw, limit, field_limit=field_limit,
        )

    monkeypatch.setattr(
        lesson_learning_loop, "_parse_existing_rows_original",
        lesson_learning_loop._parse_existing_rows, raising=False,
    )
    monkeypatch.setattr(
        lesson_learning_loop, "_parse_existing_rows", invalid_trusted_conversion,
    )
    result = simulate(monkeypatch, read)
    assert calls == [private]
    assert result["status"] == "rejected"
    assert result["lesson_proposal"] is None
    assert result["notion_read_performed"] is True
    assert result["reason_codes"] == ["catalogue-post-read-invalid"]
    assert private not in repr(result)
    assert all(result[key] is False for key in (
        "execution_authorized", "github_writes_authorized", "merge_authorized",
        "closure_authorized", "side_effects_performed",
    ))


def test_rejected_caller_detail_does_not_report_trusted_read(monkeypatch):
    calls = []
    def forbidden(_query):
        calls.append("unexpected")
        raise AssertionError("must validate before read")

    result = simulate(monkeypatch, forbidden, source_reference="")
    assert result["status"] == "rejected"
    assert result["notion_read_performed"] is False
    assert calls == []


def test_archived_and_root_cause_are_preserved_for_duplicate_review():
    from ckr_v2_fixtures import lesson
    row = lesson(1)
    row["properties"]["Status"]["select"]["name"] = "Archived note"
    row["properties"]["Root Cause"] = {"type": "rich_text",
        "rich_text": [{"plain_text": "prior regression cause"}]}
    rows, complete = bind_existing_lesson_catalogue(
        lambda query: {"results": [row], "has_more": False, "next_cursor": None},
    )()
    assert complete is True
    assert rows[0]["archived"] is True
    assert rows[0]["root_cause"] == "prior regression cause"



def test_complete_live_shaped_catalogue_blocks_a_duplicate_and_archived_match(monkeypatch):
    from ckr_v2_fixtures import notion_row

    # Build an existing Notion record with the exact guidance the production
    # CKR5 projection generated, rather than handwaving a lexical similarity.
    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    row = notion_row(
        901, title=draft["Lesson Learned"],
        next_time=draft["What To Do Next Time"], guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )

    def read_rows(items):
        return lambda query: {"results": items, "has_more": False, "next_cursor": None}

    duplicate = simulate(monkeypatch, read_rows([row]))
    assert decision(duplicate)["verdict"] == "duplicate"
    assert decision(duplicate)["matched_lesson_id"] == "LL-901"
    assert duplicate["notion_read_performed"] is True
    nonauthorizing(duplicate)

    row["properties"]["Status"]["select"]["name"] = "Archived note"
    archived = simulate(monkeypatch, read_rows([row]))
    assert decision(archived)["verdict"] == "human-review"
    assert "matches-archived-lesson" in decision(archived)["reason_codes"]
    assert decision(archived)["matched_lesson_id"] == "LL-901"
    nonauthorizing(archived)


def test_malformed_optional_cause_never_certifies_catalogue():
    from ckr_v2_fixtures import lesson
    row = lesson(1)
    row["properties"]["Root Cause"] = {"type": "checkbox", "checkbox": True}
    assert bind_existing_lesson_catalogue(
        lambda query: {"results": [row], "has_more": False, "next_cursor": None},
    )() == ([], False)


def test_physically_archived_page_remains_visible_to_duplicate_review(monkeypatch):
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    row = notion_row(
        902, title=draft["Lesson Learned"], status="Applied",
        next_time=draft["What To Do Next Time"], guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )
    row["archived"] = True

    def read(_query):
        return {"results": [row], "has_more": False, "next_cursor": None}

    screened = simulate(monkeypatch, read)
    assert decision(screened)["verdict"] == "human-review"
    assert "matches-archived-lesson" in decision(screened)["reason_codes"]
    assert decision(screened)["matched_lesson_id"] == "LL-902"
    nonauthorizing(screened)


def test_trashed_page_never_certifies_complete_trusted_catalogue():
    from ckr_v2_fixtures import notion_row

    row = notion_row(903, title="Former lesson")
    row["in_trash"] = True
    rows, complete = bind_existing_lesson_catalogue(
        lambda _query: {"results": [row], "has_more": False, "next_cursor": None},
    )()
    assert rows == []
    assert complete is False


def test_legacy_is_archived_flag_is_not_lost_in_duplicate_review():
    from ckr_v2_fixtures import notion_row
    row = notion_row(904, title="Archived lesson")
    row["is_archived"] = True
    summaries, complete = bind_existing_lesson_catalogue(
        lambda _query: {"results": [row], "has_more": False, "next_cursor": None}
    )()
    assert complete is True
    assert summaries[0]["archived"] is True


def test_malformed_archive_marker_refuses_trusted_completeness():
    from ckr_v2_fixtures import notion_row
    row = notion_row(905, title="Malformed archive marker")
    row["is_archived"] = "false"
    assert bind_existing_lesson_catalogue(
        lambda _query: {"results": [row], "has_more": False, "next_cursor": None}
    )() == ([], False)


def test_candidate_exposes_safe_catalogue_failure_reason_without_grant(monkeypatch):
    private = "secret-provider-message-opaque-cursor-and-page-id"

    def unavailable(_query):
        raise LessonReadUnavailableError(private)

    from agent_os_execution_service.lesson_reader_composition import LessonReadUnavailableError

    result = simulate(monkeypatch, unavailable)
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is True
    assert "catalogue-provider-unavailable" in result["reason_codes"]
    assert decision(result)["verdict"] == "human-review"
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    assert private not in repr(result)
    nonauthorizing(result)


def test_candidate_reports_incomplete_catalogue_without_unsafe_cursor(monkeypatch):
    private = "opaque-secret-cursor"

    def incomplete(_query):
        return {"results": [], "has_more": True, "next_cursor": private}

    result = simulate(monkeypatch, incomplete)
    assert result["reason_codes"][-1] == "catalogue-pagination-incomplete"
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    assert private not in repr(result)
    nonauthorizing(result)


def test_complete_candidate_has_no_catalogue_error_code(monkeypatch):
    result = simulate(
        monkeypatch,
        lambda _query: {"results": [], "has_more": False, "next_cursor": None},
    )
    assert result["status"] == "reusable-new"
    assert all(not reason.startswith("catalogue-") for reason in result["reason_codes"])
    assert decision(result)["verdict"] == "no-lexical-match"
    nonauthorizing(result)



@pytest.mark.parametrize(("case", "expected", "display", "cursors"), [
    ("missing-has-more", "notion-malformed-pagination",
     "The Notion reader rejected malformed pagination.", [None]),
    ("missing-cursor", "notion-malformed-pagination",
     "The Notion reader rejected malformed pagination.", [None]),
    ("repeated-cursor", "notion-malformed-pagination",
     "The Notion reader rejected malformed pagination.", [None, "opaque-cursor"]),
    ("invalid-json", "notion-malformed-response",
     "The Notion reader rejected a malformed response.", [None]),
    ("timeout", "notion-timeout", "The Notion request timed out.", [None]),
    ("connection", "notion-connection-error", "The Notion connection failed.", [None]),
    *((status, f"notion-http-{status}", f"HTTP {status}", [None])
      for status in (400, 401, 403, 404, 429, 500, 503)),
])
def test_candidate_card_preserves_adapter_cause_without_provider_text_or_authority(
    monkeypatch, case, expected, display, cursors,
):
    from agent_os_execution_service.lesson_reader_composition import build_lesson_read_executor
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    private = "private-provider-text-opaque-cursor-token"
    calls = []

    def provider(request, *, timeout):
        calls.append(json.loads(request.data).get("start_cursor"))
        if case == "missing-has-more":
            return io.BytesIO(b'{"results":[]}')
        if case == "missing-cursor":
            return io.BytesIO(b'{"results":[],"has_more":true}')
        if case == "repeated-cursor":
            return io.BytesIO(b'{"results":[],"has_more":true,"next_cursor":"opaque-cursor"}')
        if case == "invalid-json":
            return io.BytesIO(private.encode())
        if case == "timeout":
            raise TimeoutError(private)
        if case == "connection":
            raise URLError(private)
        raise HTTPError(
            request.full_url, case, private, {},
            io.BytesIO(json.dumps({"message": private, "request_id": private}).encode()),
        )

    monkeypatch.setattr("urllib.request.urlopen", provider)
    adapter = NotionReadOnlyAdapter(token="offline-synthetic-token")
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    result = simulate(monkeypatch, reader)

    assert calls == cursors
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is True
    assert result["selected_lesson_ids"] == []
    assert expected in result["reason_codes"]
    assert decision(result)["verdict"] == "human-review"
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    nonauthorizing(result)

    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=4324001, presentation_card=True,
    )
    assert display in card
    assert "**Duplicate review:** Catalogue incomplete." in card
    assert "cannot establish whether the proposal is new or a duplicate" in card
    assert "**Next step:**" in card
    assert all(secret not in repr(result) and secret not in card
               for secret in (private, "opaque-cursor", "offline-synthetic-token"))
    assert bridge.parse_ckr6_result_comment(card) == {
        **result, "request_comment_id": 4324001,
    }


def test_complete_catalogue_and_unreadable_selected_detail_are_distinct(monkeypatch):
    from agent_os_execution_service.lesson_reader_composition import (
        LessonReadUnavailableError, bind_selected_lesson_row_reader, build_lesson_read_executor,
    )
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    rows = [lesson(n) for n in range(1, 138)]
    provider = PagedNotion(rows)

    def http(request, *, timeout):
        query = json.loads(request.data)
        if "filter" in query:
            raise HTTPError(request.full_url, 404, "private-detail", {}, None)
        return io.BytesIO(json.dumps(provider(query)).encode())

    monkeypatch.setattr("urllib.request.urlopen", http)
    reader = build_lesson_read_executor(
        data_source_id="canonical-source", adapter=NotionReadOnlyAdapter(token="offline"),
    )
    result = simulate(monkeypatch, reader)
    assert [q.get("start_cursor") for q in provider.queries] == [None, "100"]
    assert decision(result)["verdict"] == "no-lexical-match"
    assert not any(code.startswith(("catalogue-", "notion-")) for code in result["reason_codes"])
    nonauthorizing(result)

    with pytest.raises(LessonReadUnavailableError, match=r"^notion-http-404$"):
        bind_selected_lesson_row_reader(reader)("LL-1")


@pytest.mark.parametrize(("case", "expected"), [
    ("unusable", "catalogue-row-unusable"),
    ("duplicate", "catalogue-duplicate-identity"),
    ("trashed", "catalogue-row-trashed"),
    ("bounded", "catalogue-pagination-incomplete"),
])
def test_candidate_holds_when_real_adapter_cannot_establish_completeness(monkeypatch, case, expected):
    from agent_os_execution_service.lesson_reader_composition import build_lesson_read_executor
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    row = lesson(1)
    rows = [row]
    if case == "unusable":
        row["properties"] = {}
    elif case == "duplicate":
        rows.append(lesson(1))
    elif case == "trashed":
        row["in_trash"] = True
    elif case == "bounded":
        rows = [lesson(n) for n in range(1, 2002)]
    provider = PagedNotion(rows)
    adapter = NotionReadOnlyAdapter(
        token="offline", http_post_query_data_source=lambda _url, _headers, body, _timeout: provider(body),
    )
    result = simulate(monkeypatch, build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter))
    assert expected in result["reason_codes"]
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    nonauthorizing(result)


def test_candidate_card_never_echoes_unknown_provider_reason(monkeypatch):
    result = simulate(
        monkeypatch, lambda _query: {
            "results": [], "has_more": True, "next_cursor": "private-cursor",
        },
    )
    injected = "<img src=x onerror=alert(private-provider-text)>"
    result["reason_codes"].insert(0, injected)
    card = bridge._result_card({**result, "request_comment_id": 4324002})
    assert "**Catalogue diagnostic:** The catalogue scan did not reach its final page." in card
    assert injected not in card and "onerror" not in card
    assert "private-cursor" not in card


def test_catalogue_diagnostic_card_requires_real_incomplete_duplicate_review(monkeypatch):
    # Presentation must not turn a complete review into an incomplete one
    # merely because an upstream or malformed receipt contains a diagnostic.
    complete = simulate(
        monkeypatch,
        lambda _query: {"results": [], "has_more": False, "next_cursor": None},
    )
    assert decision(complete)["verdict"] == "no-lexical-match"
    complete["reason_codes"].append("catalogue-row-unusable")
    card = bridge._result_card({**complete, "request_comment_id": 4324003})
    assert "**Catalogue diagnostic:**" not in card
    assert "**Duplicate review:** Catalogue incomplete." not in card

    incomplete = simulate(
        monkeypatch,
        lambda _query: {"results": [], "has_more": True, "next_cursor": "private-cursor"},
    )
    assert decision(incomplete)["verdict"] == "human-review"
    assert "existing-set-incomplete" in decision(incomplete)["reason_codes"]
    card = bridge._result_card({**incomplete, "request_comment_id": 4324004})
    assert "**Catalogue diagnostic:** The catalogue scan did not reach its final page." in card
    assert "**Duplicate review:** Catalogue incomplete." in card
    assert card.index("**Catalogue diagnostic:**") < card.index("<details>")
    assert "private-cursor" not in card


def test_unknown_catalogue_error_cannot_make_complete_review_look_incomplete(monkeypatch):
    complete = simulate(
        monkeypatch,
        lambda _query: {"results": [], "has_more": False, "next_cursor": None},
    )
    complete["reason_codes"].extend([
        "catalogue-provider-unavailable",
        "<img src=x onerror=alert(private-provider-text)>",
    ])
    card = bridge._result_card({**complete, "request_comment_id": 4324005})
    assert "**Catalogue diagnostic:**" not in card
    assert "private-provider-text" not in card
    assert "Catalogue incomplete." not in card


def test_legacy_activation_metadata_does_not_prevent_trusted_duplicate_review(monkeypatch):
    """End-to-end CKR5 comparison must see an inactive/legacy row as a duplicate."""
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    legacy = notion_row(
        991, title=draft["Lesson Learned"],
        next_time=draft["What To Do Next Time"], guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )
    legacy["properties"].pop("Area")
    legacy["properties"].pop("Learning Type")
    legacy["properties"].pop("Applies To")
    legacy["properties"].pop("Surface Before Work?")
    result = simulate(monkeypatch, lambda _: {
        "results": [legacy], "has_more": False, "next_cursor": None,
    })
    assert decision(result)["verdict"] == "duplicate"
    assert decision(result)["matched_lesson_id"] == "LL-991"
    assert result["notion_read_performed"] is True
    nonauthorizing(result)


def test_incomplete_legacy_catalogue_cannot_claim_novelty(monkeypatch):
    """Even when activation-only metadata is optional, pagination stays fail-closed."""
    from ckr_v2_fixtures import notion_row

    legacy = notion_row(992, title="Legacy lesson")
    legacy["properties"].pop("Area")
    result = simulate(monkeypatch, lambda _: {
        "results": [legacy], "has_more": True, "next_cursor": "private-cursor",
    })
    assert decision(result)["verdict"] == "human-review"
    assert "existing-set-incomplete" in decision(result)["reason_codes"]
    assert "catalogue-pagination-incomplete" in result["reason_codes"]
    assert "private-cursor" not in repr(result)
    nonauthorizing(result)


@pytest.mark.parametrize("source_link", [
    None,
    "",
    "https://example.com/not-a-github-reference",
    "https://github.com/Blummer92/agent-os/pull/1#fragment",
    "00_Governance/review.md",
])
def test_legacy_exact_guidance_match_with_unverified_source_requires_human_review(
    monkeypatch, source_link,
):
    """Unverified historical provenance cannot be interpreted as new evidence."""
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    legacy = notion_row(
        993, title=draft["Lesson Learned"],
        next_time=draft["What To Do Next Time"],
        guardrail=draft["Guardrail"],
        source_link=source_link,
    )
    for field in ("Area", "Learning Type", "Applies To", "Surface Before Work?"):
        legacy["properties"].pop(field)

    result = simulate(monkeypatch, lambda _: {
        "results": [legacy], "has_more": False, "next_cursor": None,
    })
    assert result["notion_read_performed"] is True
    assert decision(result)["verdict"] == "human-review"
    assert "existing-provenance-unverifiable" in decision(result)["reason_codes"]
    assert decision(result)["matched_lesson_id"] == "LL-993"
    nonauthorizing(result)


def test_existing_valid_provenance_still_allows_update_existing(monkeypatch):
    """New canonical case evidence is still distinguished from a duplicate."""
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    legacy = notion_row(
        994, title=draft["Lesson Learned"],
        next_time=draft["What To Do Next Time"],
        guardrail=draft["Guardrail"],
        source_link="https://github.com/Blummer92/agent-os/pull/1",
    )
    legacy["properties"].pop("Area")

    result = simulate(monkeypatch, lambda _: {
        "results": [legacy], "has_more": False, "next_cursor": None,
    })
    assert decision(result)["verdict"] == "update-existing"
    assert "same-guidance-new-evidence" in decision(result)["reason_codes"]
    nonauthorizing(result)


def test_existing_valid_same_provenance_remains_duplicate(monkeypatch):
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    legacy = notion_row(
        995, title=draft["Lesson Learned"],
        next_time=draft["What To Do Next Time"],
        guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )
    legacy["properties"].pop("Area")
    result = simulate(monkeypatch, lambda _: {
        "results": [legacy], "has_more": False, "next_cursor": None,
    })
    assert decision(result)["verdict"] == "duplicate"
    nonauthorizing(result)


def test_dormant_unset_status_lesson_remains_a_blocking_duplicate(monkeypatch):
    """#4323: an exact copy of a dormant (Status unset) lesson is a duplicate, never novel."""
    from ckr_v2_fixtures import notion_row

    pending = simulate(monkeypatch)
    draft = pending["lesson_proposal"]["catalog_entry_draft"]["properties"]
    dormant = notion_row(
        993, title=draft["Lesson Learned"], status=None,
        next_time=draft["What To Do Next Time"], guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )
    result = simulate(monkeypatch, lambda _: {
        "results": [dormant], "has_more": False, "next_cursor": None,
    })
    assert decision(result)["verdict"] == "duplicate"
    assert decision(result)["matched_lesson_id"] == "LL-993"
    assert not any(code.startswith("catalogue-") for code in result["reason_codes"])
    assert result["notion_read_performed"] is True
    nonauthorizing(result)


def test_archived_dormant_match_still_routes_to_human_review(monkeypatch):
    """An archived page with no Status is a visible archived match, never a false novelty claim."""
    from ckr_v2_fixtures import notion_row

    draft = simulate(monkeypatch)["lesson_proposal"]["catalog_entry_draft"]["properties"]
    row = notion_row(
        994, title=draft["Lesson Learned"], status=None,
        next_time=draft["What To Do Next Time"], guardrail=draft["Guardrail"],
        source_link=draft["Source Link"],
    )
    row["archived"] = True
    result = simulate(monkeypatch, lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    })
    assert decision(result)["verdict"] == "human-review"
    assert "matches-archived-lesson" in decision(result)["reason_codes"]
    nonauthorizing(result)


def test_4334_learning_route_never_grants_hypothesis_admission_for_review(monkeypatch):
    """Mutmut _execute_learning #114: a lesson proposal is not a CKR6 grant."""
    for read in (None, lambda _query: {
        "results": [], "has_more": False, "next_cursor": None,
    }):
        result = simulate(monkeypatch, read)
        assert result["status"] == "reusable-new"
        assert result["substantial_hypothesis_admissible"] is False
        assert result["mutation_admissible"] is False
        assert result["execution_authorized"] is False
        assert result["merge_authorized"] is False
        nonauthorizing(result)


def test_4334_rejected_learning_route_never_grants_hypothesis_admission(monkeypatch):
    """The same no-grant invariant holds after pre-read caller rejection."""
    result = simulate(monkeypatch, source_reference="")
    assert result["status"] == "rejected"
    assert result["notion_read_performed"] is False
    assert result["substantial_hypothesis_admissible"] is False
    assert result["mutation_admissible"] is False


def test_4334_oversized_review_draft_must_not_read_trusted_notion(monkeypatch):
    """A complete provider read must never be attempted for an unpublishable draft."""
    provider_calls = []
    def forbidden(_query):
        provider_calls.append("unexpected")
        raise AssertionError("oversized review draft must not read Notion")
    result = simulate(monkeypatch, forbidden, what_happened="B" * 650)
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is False
    assert not provider_calls
    assert result["lesson_proposal"]["catalog_ready"] is False
    assert "What Happened" in result["lesson_proposal"]["catalog_fields_over_limit"]
    assert result["lesson_proposal"]["publication_review"]["publication_authorized"] is False
    nonauthorizing(result)


def test_4334_nonreusable_candidate_never_reads_trusted_notion(monkeypatch):
    """No duplicate-review read or publication gate for a non-reusable signal."""
    calls = []
    def forbidden(_query):
        calls.append("unexpected")
        raise AssertionError("irrelevant candidate may not read catalogue")
    result = simulate(monkeypatch, forbidden, signal="ordinary-pass")
    assert result["status"] == "non-reusable"
    assert result["lesson_proposal"] is None
    assert result["notion_read_performed"] is False
    assert result["substantial_hypothesis_admissible"] is False
    assert not calls


def test_4334_missing_trusted_reader_emits_exact_content_free_diagnostic(monkeypatch):
    result = simulate(monkeypatch)
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is False
    assert result["reason_codes"].count("catalogue-reader-unbound") == 1
    assert "" not in result["reason_codes"]
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    nonauthorizing(result)


def test_4334_complete_trusted_reader_adds_no_spurious_diagnostic(monkeypatch):
    calls = []
    def read(_query):
        calls.append(True)
        return {"results": [], "has_more": False, "next_cursor": None}
    result = simulate(monkeypatch, read)
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is True
    assert "" not in result["reason_codes"]
    assert all(not code.startswith("catalogue-") for code in result["reason_codes"])
    assert calls == [True]
    assert decision(result)["verdict"] == "no-lexical-match"
    nonauthorizing(result)


def test_negative_successful_trusted_catalogue_does_not_emit_empty_diagnostic(monkeypatch):
    """Negative-only bridge mutant #13: never append an empty provider reason code."""
    seen = []
    def read(_query):
        seen.append(True)
        return {"results": [], "has_more": False, "next_cursor": None}
    result = simulate(monkeypatch, read)
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is True
    assert "" not in result["reason_codes"]
    assert all(not x.startswith("catalogue-") for x in result["reason_codes"])
    assert decision(result)["verdict"] == "no-lexical-match"
    assert seen == [True]
    nonauthorizing(result)
