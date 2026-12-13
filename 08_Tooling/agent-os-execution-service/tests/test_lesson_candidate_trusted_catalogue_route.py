"""QA F-02/F-03/F-06: the governed CKR5 route uses only trusted catalogue evidence."""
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



@pytest.mark.parametrize(("case", "expected", "display"), [
    ("malformed-pagination", "notion-malformed-pagination",
     "The Notion reader rejected malformed pagination."),
    ("timeout", "notion-timeout", "The Notion request timed out."),
    ("connection", "notion-connection-error", "The Notion connection failed."),
    ("http", "notion-http-403", "The Notion API returned an HTTP error."),
])
def test_candidate_card_preserves_adapter_cause_without_provider_text_or_authority(
    monkeypatch, case, expected, display,
):
    from agent_os_execution_service.lesson_reader_composition import build_lesson_read_executor
    from workflow_scheduler.adapters.notion_readonly_adapter import (
        NotionReadOnlyAdapter, NotionReadOnlyAdapterError,
    )

    private = "private-provider-text-opaque-cursor-token"
    calls = []

    def provider(_url, _headers, query, _timeout):
        calls.append(dict(query))
        if case == "malformed-pagination":
            return {"results": [], "has_more": True, "next_cursor": private}
        if case == "timeout":
            raise NotionReadOnlyAdapterError(
                f"Notion API request timed out: {private}", is_transient=True,
            )
        if case == "connection":
            raise NotionReadOnlyAdapterError(
                f"Notion API connection error: {private}", is_transient=True,
            )
        raise NotionReadOnlyAdapterError(f"Notion API returned HTTP 403: {private}")

    adapter = NotionReadOnlyAdapter(
        token="offline", http_post_query_data_source=provider,
    )
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    result = simulate(monkeypatch, reader)

    assert len(calls) == 1
    assert result["status"] == "reusable-new"
    assert result["notion_read_performed"] is True
    assert expected in result["reason_codes"]
    assert decision(result)["verdict"] == "human-review"
    assert decision(result)["reason_codes"] == ["existing-set-incomplete"]
    nonauthorizing(result)

    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=4324001, presentation_card=True,
    )
    assert f"**Catalogue diagnostic:** {display}" in card
    assert private not in repr(result) and private not in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **result, "request_comment_id": 4324001,
    }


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
