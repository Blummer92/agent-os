"""Offline qualification of the trusted-host resolver, with no live credentials."""
from unittest.mock import Mock

import pytest

from agent_os_execution_service.ckr_guidance_delivery import (
    DeliveryRefused,
    SelectedLesson,
    resolve_guidance,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from agent_os_execution_service.lesson_reader_composition import (
    LessonReadUnavailableError,
    bind_selected_lesson_row_reader,
    resolve_lesson_read_route,
)
from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

from ckr_v2_fixtures import GUIDANCE, guidance_gateway, issue_start, lesson, notion_page


def reader(response):
    execute = Mock(return_value=response)
    return bind_selected_lesson_row_reader(execute), execute


def test_selected_row_uses_exact_query_through_canonical_notion_adapter():
    selected = lesson(100, revision="2026-11-30T08:26:44.062123Z")
    http_post = Mock(return_value=notion_page(selected))
    http_get = Mock(side_effect=AssertionError("exact lookup must only query its pinned data source"))
    adapter = NotionReadOnlyAdapter(
        token="offline-fixture", http_get=http_get, http_post_query_data_source=http_post,
    )
    execute = resolve_lesson_read_route(
        data_source_id="pinned-source", adapter=adapter
    ).execute_read
    fetch_rows = bind_selected_lesson_row_reader(execute)
    revision = selected["last_edited_time"]
    digest = guidance_digest("LL-100", revision, GUIDANCE, "Never leak a patched clock across tests.")
    try:
        got, = resolve_guidance((SelectedLesson("LL-100", revision, digest),), fetch_rows)
    except LessonReadUnavailableError as exc:
        raise AssertionError("a valid full-precision revision was refused") from exc
    assert got.source_revision == selected["last_edited_time"]
    assert got.what_to_do_next_time == GUIDANCE
    http_post.assert_called_once()
    url, _headers, body, _timeout = http_post.call_args.args
    assert url.endswith("/data_sources/pinned-source/query")
    assert body == {
        "page_size": 2,
        "filter": {"or": [{"property": "Lesson ID", "unique_id": {"equals": 100}}]},
    }
    http_get.assert_not_called()


@pytest.mark.parametrize("invalid_id", [None, 1, "", "LL-0", "LL-01", "LL-1\n", "LL-1000000000", "LL-１"])
def test_invalid_id_never_queries_provider(invalid_id):
    fetch, execute = reader(notion_page(lesson()))
    with pytest.raises(LessonReadUnavailableError, match="^selected-lesson-id-invalid$"):
        fetch(invalid_id)
    execute.assert_not_called()


@pytest.mark.parametrize("response,reason", [
    (None, "output-invalid"),
    ({"results": [], "next_cursor": None}, "pagination-incomplete"),
    ({"results": [], "has_more": False}, "pagination-incomplete"),
    (notion_page(lesson(), has_more=True, next_cursor="more"), "pagination-incomplete"),
    (notion_page(lesson(), has_more=0), "pagination-incomplete"),
    (notion_page(lesson(), next_cursor="unexpected"), "pagination-incomplete"),
    (notion_page(results={}), "output-invalid"),
    (notion_page(lesson(), lesson()), "nonunique"),
    (notion_page(None), "row-invalid"),
    (notion_page({"object": "other"}), "row-invalid"),
    (notion_page({**lesson(), "in_trash": True}), "inactive"),
    (notion_page({**lesson(), "archived": True}), "inactive"),
    (notion_page({**lesson(), "object": "page", "last_edited_time": "2026-02-30T08:26:00Z"}), "revision-invalid"),
    (notion_page(lesson(revision="not-a-date")), "revision-invalid"),
    (notion_page(lesson(revision="2026-11-30T08:26:44.1234567Z")), "revision-invalid"),
    (notion_page(lesson(lesson_id_prefix="OTHER")), "identity-mismatch"),
])
def test_incomplete_ambiguous_or_wrong_rows_fail_closed(response, reason):
    fetch, execute = reader(response)
    with pytest.raises(LessonReadUnavailableError, match=f"^selected-lesson-{reason}$"):
        fetch("LL-1")
    execute.assert_called_once()
    query = execute.call_args.args[0]
    assert (query["page_size"], query["max_pages"], query["max_results"]) == (2, 1, 2)


def test_omitted_page_object_discriminator_does_not_get_normalized_into_a_lesson():
    raw_row = lesson()
    del raw_row["object"]
    fetch, execute = reader(notion_page(raw_row))
    with pytest.raises(LessonReadUnavailableError, match="^selected-lesson-row-invalid$"):
        fetch("LL-1")
    execute.assert_called_once()


def test_noncallable_executor_refuses_at_binding_time():
    with pytest.raises(TypeError, match="requires a bound read executor"):
        bind_selected_lesson_row_reader(None)


def test_complete_empty_page_returns_no_guidance():
    fetch, execute = reader(notion_page())
    assert fetch("LL-1") == ()
    execute.assert_called_once()


def test_minute_only_selection_does_not_match_a_full_precision_reread():
    fetch, _ = reader(notion_page(lesson(revision="2026-11-30T08:26:44.062Z")))
    with pytest.raises(DeliveryRefused, match="^stale-lesson-revision$"):
        resolve_guidance((SelectedLesson("LL-1", "2026-11-30T08:26:00.000Z", "0" * 64),), fetch)


@pytest.mark.parametrize("response,expected_reason", [
    (notion_page(lesson(), has_more=True, next_cursor="more"), "guidance-read-failed"),
    (notion_page(), "guidance-guidance-missing"),
    (notion_page(lesson(revision="2026-11-20T10:00:44.062Z")), "guidance-stale-lesson-revision"),
])
def test_one_shot_gateway_stops_on_invalid_readback(response, expected_reason):
    fetch, execute = reader(response)
    gateway, provider, _ = guidance_gateway([lesson()], fetch=fetch)
    outcome = gateway.invoke(issue_start())
    execute.assert_called_once()
    assert outcome.admitted is False
    assert outcome.reason == expected_reason
    assert provider.prompts == []


def test_no_selection_never_calls_the_exact_reader_or_provider():
    rows = [lesson(lesson_id_prefix="OTHER", title="Unrelated fixture", surface=False)]
    fetch, execute = reader(notion_page())
    gateway, provider, _ = guidance_gateway(rows, fetch=fetch)
    assert gateway.invoke(issue_start()).admitted is False
    execute.assert_not_called()
    assert provider.prompts == []
