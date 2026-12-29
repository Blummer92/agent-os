from __future__ import annotations

import itertools

import pytest

from agent_os_execution_service import lesson_reader_composition

from agent_os_execution_service.lesson_reader_composition import (
    LESSONS_LEARNED_DATA_SOURCE_ENV,
    LessonReadRouteStatus,
    LessonReadUnavailableError,
    build_lesson_read_executor,
    resolve_lesson_read_route,
)


class SpyNotionAdapter:
    def __init__(self, result=None, *, error=None):
        self.tasks = []
        self.error = error
        self.result = result if result is not None else {
            "status": "success",
            "message": "ok",
            "output": {"results": [{"id": "lesson-1"}], "has_more": False},
        }

    def execute(self, task):
        self.tasks.append(task)
        if self.error is not None:
            raise self.error
        return self.result


def test_missing_data_source_identity_preserves_unavailable_fallback(monkeypatch):
    monkeypatch.delenv(LESSONS_LEARNED_DATA_SOURCE_ENV, raising=False)
    assert build_lesson_read_executor() is None


def test_missing_current_surface_binding_is_not_canonical_source_unavailability(monkeypatch):
    monkeypatch.delenv(LESSONS_LEARNED_DATA_SOURCE_ENV, raising=False)

    route = resolve_lesson_read_route()

    assert route.status is LessonReadRouteStatus.CURRENT_SURFACE_UNBOUND
    assert route.reason_code == "connector-surface-unavailable"
    assert route.execute_read is None
    assert route.canonical_source_unavailable is False
    assert route.side_effects_performed is False


def test_configured_canonical_reader_wins_without_native_plugin_state():
    adapter = SpyNotionAdapter()

    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=adapter)

    assert route.status is LessonReadRouteStatus.CONFIGURED_CANONICAL_READER
    assert route.reason_code == "configured-canonical-reader"
    assert route.execute_read is not None
    assert route.canonical_source_unavailable is False
    assert route.side_effects_performed is False


@pytest.mark.parametrize("page_size, expected_size", [(None, 5), (25, 25)])
def test_production_reader_preserves_bounded_query_for_existing_adapter(page_size, expected_size):
    adapter = SpyNotionAdapter()
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    query = {
        "filter_properties": ["Lesson ID", "Status"],
        "filter": {"and": [{"property": "Surface Before Work?", "checkbox": {"equals": True}}]},
    }
    if page_size is not None:
        query["page_size"] = page_size
    result = reader(query)

    assert result["results"] == [{"id": "lesson-1"}]
    assert len(adapter.tasks) == 1
    payload = adapter.tasks[0].payload
    assert payload["action"] == "query_data_source"
    assert payload["data_source_id"] == "lessons-source"
    assert payload["page_size"] == expected_size
    assert payload["max_results"] == expected_size
    assert payload["max_pages"] == 1
    assert payload["filter_properties"] == ["Lesson ID", "Status"]
    assert payload["filter"] == query["filter"]


def test_production_reader_uses_read_only_query_action_only():
    adapter = SpyNotionAdapter()
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None
    reader({"page_size": 5, "filter": {"and": []}})

    assert [task.action for task in adapter.tasks] == ["query_data_source"]
    assert [task.type for task in adapter.tasks] == ["read"]
    assert all(task.payload["action"] == "query_data_source" for task in adapter.tasks)



def test_empty_query_binding_fields_do_not_replace_the_configured_read_identity():
    adapter = SpyNotionAdapter()
    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=adapter)
    query = {"action": None, "data_source_id": None}

    route.execute_read(query)

    (task,) = adapter.tasks
    assert task.action == task.payload["action"] == "query_data_source"
    assert task.payload["data_source_id"] == "lessons-source"
    assert query == {"action": None, "data_source_id": None}

def test_missing_local_binding_resolves_governed_github_route_before_fallback(monkeypatch):
    monkeypatch.delenv(LESSONS_LEARNED_DATA_SOURCE_ENV, raising=False)

    route = resolve_lesson_read_route(governed_route_available=True)

    assert route.status is LessonReadRouteStatus.GOVERNED_ROUTE_REQUIRED
    assert route.reason_code == "governed-github-route-required"
    assert route.execute_read is None
    assert route.canonical_source_unavailable is False
    assert route.side_effects_performed is False


@pytest.mark.parametrize("message, reason", [
    ("Notion API returned HTTP 400: Bad Request", "notion-http-400"),
    ("Notion API request timed out: deadline exceeded", "notion-timeout"),
])
def test_provider_failure_is_projected_as_finite_sanitized_reason(message, reason):
    adapter = SpyNotionAdapter(result={"status": "failure", "message": f"{message} secret=must-not-leak"})
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError) as exc_info:
        reader({"page_size": 5, "filter": {"and": []}})

    assert str(exc_info.value) == reason
    assert "secret" not in str(exc_info.value)


def test_malformed_success_output_uses_bounded_failure_reason():
    adapter = SpyNotionAdapter(result={"status": "success", "message": "ok", "output": []})
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError, match="^notion-malformed-output$"):
        reader({"page_size": 5, "filter": {"and": []}})


def test_raised_provider_http_failure_is_projected_as_finite_sanitized_reason():
    # #3032: a provider failure raised by the adapter (rather than returned as a
    # non-success result) must still project the exact provider cause instead of
    # collapsing to a generic runtime error downstream.
    adapter = SpyNotionAdapter(
        error=RuntimeError("Notion API returned HTTP 403: Forbidden")
    )
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError) as exc_info:
        reader({"page_size": 5, "filter": {"and": []}})

    assert str(exc_info.value) == "notion-http-403"
    assert len(adapter.tasks) == 1


def test_adapter_pagination_metadata_failure_is_projected_as_malformed_pagination():
    # #4016 R-1: a missing/malformed has_more detected by the adapter keeps
    # its own finite reason code instead of collapsing to notion-read-failure.
    adapter = SpyNotionAdapter(
        result={
            "status": "failure",
            "message": "Notion API pagination metadata is malformed: response is missing required field 'has_more'",
        }
    )
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError) as exc_info:
        reader({"page_size": 5, "filter": {"and": []}})

    assert str(exc_info.value) == "notion-malformed-pagination"


def test_adapter_missing_cursor_failure_is_projected_as_malformed_pagination():
    # #4016: has_more without a usable cursor is pagination malformation, the
    # same classification the direct executor gives a malformed next_cursor.
    adapter = SpyNotionAdapter(
        result={
            "status": "failure",
            "message": "Notion API set has_more without a valid opaque next_cursor",
        }
    )
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError) as exc_info:
        reader({"page_size": 5, "filter": {"and": []}})

    assert str(exc_info.value) == "notion-malformed-pagination"


def test_raised_provider_connection_failure_is_projected_as_finite_reason():
    adapter = SpyNotionAdapter(
        error=RuntimeError("Notion API connection error: dial tcp: connection refused")
    )
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError, match="^notion-connection-error$"):
        reader({"page_size": 5})


def test_raised_timeout_propagates_unchanged_for_orchestrator_mapping():
    # TimeoutError keeps its class so the orchestrator can project the
    # dedicated lesson-read-timeout reason; the composition must not swallow it.
    adapter = SpyNotionAdapter(error=TimeoutError("request timed out: provider-only detail"))
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises((TimeoutError, LessonReadUnavailableError)) as exc_info:
        reader({"page_size": 5})
    assert type(exc_info.value) is TimeoutError
    assert str(exc_info.value) == "request timed out"
    assert exc_info.value.__suppress_context__


def test_raised_non_provider_error_is_sanitized():
    # Unknown errors retain the runtime classification without raw text.
    adapter = SpyNotionAdapter(error=RuntimeError("unexpected-adapter-bug"))
    reader = build_lesson_read_executor(data_source_id="lessons-source", adapter=adapter)
    assert reader is not None

    with pytest.raises(LessonReadUnavailableError, match="^lesson-read-runtime-error$") as failure:
        reader({"page_size": 5})
    assert failure.value.__suppress_context__


def test_configured_reader_retains_an_explicit_falsey_adapter(monkeypatch):
    class FalseyAdapter(SpyNotionAdapter):
        def __bool__(self):
            return False

    explicit = FalseyAdapter()
    fallback = SpyNotionAdapter()
    monkeypatch.setattr(lesson_reader_composition, "NotionReadOnlyAdapter", lambda: fallback)
    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=explicit)

    route.execute_read({"page_size": 2})

    assert len(explicit.tasks) == 1
    assert not fallback.tasks


@pytest.mark.parametrize("result", [None, [], "not an adapter result"])
def test_nonmapping_adapter_result_is_a_bounded_failure(result):
    adapter = SpyNotionAdapter()
    adapter.result = result
    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=adapter)

    with pytest.raises(LessonReadUnavailableError, match="^notion-malformed-response$"):
        route.execute_read({})


@pytest.mark.parametrize("binding", [42, True, ["lessons-source"]])
def test_data_source_binding_requires_a_string(binding):
    with pytest.raises(TypeError, match="data_source_id"):
        resolve_lesson_read_route(data_source_id=binding)


@pytest.mark.parametrize("availability", [1, "false", None])
def test_governed_route_availability_requires_an_exact_boolean(availability):
    with pytest.raises(TypeError, match="governed_route_available"):
        resolve_lesson_read_route(governed_route_available=availability)


@pytest.mark.parametrize("bounds", [
    {"page_size": 101}, {"page_size": True}, {"max_pages": 21},
    {"max_pages": 0}, {"max_results": 2001}, {"max_results": "1"},
])
def test_read_budget_is_checked_before_adapter_invocation(bounds):
    adapter = SpyNotionAdapter()
    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=adapter)

    with pytest.raises(LessonReadUnavailableError, match="^notion-adapter-contract-error$"):
        route.execute_read(bounds)

    assert not adapter.tasks


def test_distinct_reads_keep_query_data_and_do_not_share_task_identity():
    adapter = SpyNotionAdapter()
    route = resolve_lesson_read_route(data_source_id="lessons-source", adapter=adapter)
    query = {"page_size": 9, "max_pages": 2, "max_results": 12}

    route.execute_read(query)
    route.execute_read(query)

    first, second = adapter.tasks
    assert first.id != second.id
    assert first.idempotency_key != second.idempotency_key
    assert first.payload == second.payload
    assert query == {"page_size": 9, "max_pages": 2, "max_results": 12}


def test_canonical_duplicate_catalogue_is_complete_only_when_whole_set_is_bounded():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson
    calls = []
    one = lesson(1)
    def full_read(query):
        calls.append(dict(query))
        return {"results": [one], "has_more": False, "next_cursor": None}
    summaries, complete = bind_existing_lesson_catalogue(full_read)()
    assert complete is True and len(summaries) == 1
    assert summaries[0]["lesson_id"] == "LL-1"
    assert calls == [{"page_size": 100, "max_pages": 20, "max_results": 2000}]


@pytest.mark.parametrize("case", ["paginated", "overflow", "duplicate", "bad-row", "unavailable"])
def test_duplicate_catalogue_refuses_false_completeness(case):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson
    one = lesson(1)
    def read(_query):
        if case == "unavailable":
            raise RuntimeError("notion unavailable")
        if case == "paginated":
            return {"results": [one], "has_more": True, "next_cursor": "page2"}
        if case == "overflow":
            return {"results": [one] * 2001, "has_more": False, "next_cursor": None}
        if case == "duplicate":
            return {"results": [one, one], "has_more": False, "next_cursor": None}
        return {"results": [{"object": "page"}], "has_more": False, "next_cursor": None}
    assert bind_existing_lesson_catalogue(read)() == ([], False)


def test_canonical_duplicate_catalogue_follows_the_final_cursor_at_137_rows():
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    pages = PagedNotion([lesson(n) for n in range(1, 138)])
    adapter = NotionReadOnlyAdapter(
        token="offline", http_post_query_data_source=lambda _u, _h, body, _t: pages(body))
    executor = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    rows, complete = lesson_reader_composition.bind_existing_lesson_catalogue(executor)()
    assert complete is True
    assert [row["lesson_id"] for row in rows] == [f"LL-{n}" for n in range(1, 138)]
    assert [query.get("start_cursor") for query in pages.queries] == [None, "100"]


@pytest.mark.parametrize("selected_count, expected_reads", [(20, 1), (137, 2)])
def test_category_preview_filters_before_pagination(selected_count, expected_reads):
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    def area(number):
        if number > selected_count:
            return "Governance"
        return "Testing" if number % 2 else "New operational area"

    pages = PagedNotion([lesson(number, area=area(number)) for number in range(1, 162)])

    def read_page(url, _headers, body, _timeout):
        assert url.endswith("/data_sources/canonical-source/query")
        assert body["filter"] == {"or": [
            {"property": "Area", "select": {"equals": "Testing"}},
            {"property": "Area", "select": {"equals": "New operational area"}},
        ]}
        return pages(body)

    adapter = NotionReadOnlyAdapter(token="offline", http_post_query_data_source=read_page)
    executor = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    results = lesson_reader_composition.preview_lessons_by_area(
        "Testing", "New operational area", "Testing", execute_read=executor,
    )
    assert len(pages.queries) == expected_reads
    assert [request.get("start_cursor") for request in pages.queries] == [None, "100"][:expected_reads]
    assert [hit.lesson_id for hit in results] == [f"LL-{n}" for n in range(1, selected_count + 1)]
    assert {hit.area for hit in results} == {"Testing", "New operational area"}
    assert all(type(hit) is lesson_reader_composition.LessonCategoryHit for hit in results)


@pytest.mark.parametrize("areas", [(), ("",), ("Testing ",), ("a\x00b",), (True,), ("a",) * 17])
def test_category_preview_refuses_invalid_labels_before_io(areas):
    def unexpected_read(_):
        pytest.fail("invalid Area labels must not invoke the reader")

    with pytest.raises(ValueError, match="exact Notion Area"):
        lesson_reader_composition.preview_lessons_by_area(*areas, execute_read=unexpected_read)


def test_category_preview_uses_default_canonical_reader_and_allows_a_complete_empty_result(monkeypatch):
    calls = []

    def read(query):
        calls.append(query)
        return {"results": [], "has_more": False, "next_cursor": None}

    monkeypatch.setattr(lesson_reader_composition, "build_lesson_read_executor", lambda: read)
    assert lesson_reader_composition.preview_lessons_by_area("Testing") == ()
    assert calls[0]["filter"] == {"property": "Area", "select": {"equals": "Testing"}}


@pytest.mark.parametrize("case", ["continuation", "missing-terminal-flag", "overflow", "wrong-area", "duplicate"])
def test_category_preview_never_returns_partial_or_off_filter_results(case):
    from ckr_v2_fixtures import lesson

    one = lesson(1)
    one["properties"]["Area"] = {"type": "select", "select": {"name": "Testing"}}
    response = {"results": [one], "has_more": False, "next_cursor": None}
    if case == "continuation":
        response.update(has_more=True, next_cursor="next")
    elif case == "missing-terminal-flag":
        del response["has_more"]
    elif case == "overflow":
        response["results"] *= 2001
    elif case == "wrong-area":
        one["properties"]["Area"]["select"]["name"] = "Governance"
    else:
        response["results"].append(one)

    with pytest.raises(LessonReadUnavailableError, match="^category-preview-(incomplete|invalid-row)$"):
        lesson_reader_composition.preview_lessons_by_area("Testing", execute_read=lambda _: response)


@pytest.mark.parametrize(
    "case, expected", [
        ("response", "catalogue-response-malformed"),
        ("overflow", "catalogue-result-budget-exceeded"),
        ("pagination", "catalogue-pagination-incomplete"),
        ("cursor", "catalogue-pagination-malformed"),
        ("row", "catalogue-row-unusable"),
        ("duplicate", "catalogue-duplicate-identity"),
        ("trashed", "catalogue-row-trashed"),
        ("root", "catalogue-root-cause-malformed"),
        ("timeout", "catalogue-provider-timeout"),
        ("connection", "catalogue-provider-connection-error"),
        ("provider", "catalogue-provider-unavailable"),
        ("unexpected", "catalogue-reader-error"),
    ],
)
def test_duplicate_catalogue_inspection_returns_finite_content_free_reason(case, expected):
    from agent_os_execution_service.lesson_reader_composition import (
        bind_existing_lesson_catalogue,
    )
    from ckr_v2_fixtures import lesson

    private = "private-row-title-and-token-should-not-leak"
    row = lesson(1)
    response = {"results": [row], "has_more": False, "next_cursor": None}
    if case == "response":
        response = {"results": private}
    elif case == "overflow":
        response["results"] = [row] * 2001
    elif case == "pagination":
        response.update(has_more=True, next_cursor=private)
    elif case == "cursor":
        response.update(has_more=True, next_cursor=None)
    elif case == "row":
        response["results"] = [{"object": "page", "private": private}]
    elif case == "duplicate":
        response["results"] = [row, row]
    elif case == "trashed":
        row["in_trash"] = True
    elif case == "root":
        row["properties"]["Root Cause"] = {"type": "checkbox", "checkbox": True}

    def read(_query):
        if case == "timeout":
            raise TimeoutError(private)
        if case == "connection":
            raise ConnectionError(private)
        if case == "provider":
            raise LessonReadUnavailableError(private)
        if case == "unexpected":
            raise RuntimeError(private)
        return response

    catalogue = bind_existing_lesson_catalogue(read)
    assert catalogue.inspect() == ([], False, expected)
    assert catalogue() == ([], False)  # Keep the original public contract.
    assert private not in repr(catalogue.inspect())



@pytest.mark.parametrize("length", [512, 513, 1024])
def test_trusted_catalogue_long_title_accepts_with_normal_activation_unchanged(length):
    from ckr_v2_fixtures import notion_row
    from agent_memory_context_manager.lesson_activation_bridge import _title_text

    row = notion_row(963, title="T" * length)
    assert _title_text(row["properties"]["Lesson Learned"]) == (
        "T" * length if length <= 512 else None
    )
    results, complete, code = lesson_reader_composition.bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, code) == (True, "catalogue-complete")
    assert results[0]["title"] == "T" * length


@pytest.mark.parametrize("property_value,expect", [
    (None, "catalogue-complete"),
    ({"type": "rich_text", "rich_text": []}, "catalogue-complete"),
    ({"type": "rich_text", "rich_text": [{"plain_text": "C" * 1024}]}, "catalogue-complete"),
    ({"type": "rich_text", "rich_text": [{"plain_text": "C" * 1025}]}, "catalogue-root-cause-malformed"),
    ({"type": "rich_text", "rich_text": [42]}, "catalogue-root-cause-malformed"),
    ({"type": "checkbox", "checkbox": False}, "catalogue-root-cause-malformed"),
])
def test_trusted_catalogue_optional_root_cause_contract(property_value, expect):
    from ckr_v2_fixtures import notion_row

    row = notion_row(964, title="Unrelated history")
    if property_value is not None:
        row["properties"]["Root Cause"] = property_value
    results, complete, code = lesson_reader_composition.bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert code == expect
    assert complete is (expect == "catalogue-complete")
    if complete:
        assert len(results) == 1
        if property_value is None or property_value["rich_text"] == []:
            assert results[0]["root_cause"] is None
    else:
        assert results == []


@pytest.mark.parametrize("status", [
    {"type": "incomplete"}, {"type": "unknown"}, None, {}, "complete",
])
def test_real_adapter_rejects_explicit_noncomplete_provider_status(status):
    from ckr_v2_fixtures import notion_row
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    calls = []
    def provider(_url, _headers, body, _timeout):
        calls.append(body.get("start_cursor"))
        return {"results": [notion_row(965, title="Known history")],
                "has_more": False, "next_cursor": None, "request_status": status}
    adapter = NotionReadOnlyAdapter(token="offline", http_post_query_data_source=provider)
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    rows, complete, reason = lesson_reader_composition.bind_existing_lesson_catalogue(reader).inspect()
    assert (rows, complete, reason) == ([], False, "notion-snapshot-incomplete")
    assert calls == [None]


def test_real_adapter_rejects_incomplete_earlier_page_even_with_complete_terminal_page():
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    provider = PagedNotion([lesson(n) for n in range(1, 138)])
    calls = []
    def read(_url, _headers, body, _timeout):
        calls.append(body.get("start_cursor"))
        result = provider(body)
        result["request_status"] = {"type": "incomplete" if len(calls) == 1 else "complete"}
        return result
    adapter = NotionReadOnlyAdapter(token="offline", http_post_query_data_source=read)
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    assert lesson_reader_composition.bind_existing_lesson_catalogue(reader).inspect() == (
        [], False, "notion-snapshot-incomplete"
    )
    assert calls == [None]


@pytest.mark.parametrize("with_status", [True, False])
def test_real_adapter_accepts_complete_or_unreported_provider_status(with_status):
    from ckr_v2_fixtures import notion_row
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    def provider(_url, _headers, _body, _timeout):
        page = {"results": [notion_row(966, title="Known history")],
                "has_more": False, "next_cursor": None}
        if with_status:
            page["request_status"] = {"type": "complete"}
        return page
    adapter = NotionReadOnlyAdapter(token="offline", http_post_query_data_source=provider)
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    rows, complete, reason = lesson_reader_composition.bind_existing_lesson_catalogue(reader).inspect()
    assert (len(rows), complete, reason) == (1, True, "catalogue-complete")


def test_duplicate_catalogue_inspection_preserves_complete_multi_page_read():
    from ckr_v2_fixtures import PagedNotion, lesson
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    provider = PagedNotion([lesson(n) for n in range(1, 138)])
    adapter = NotionReadOnlyAdapter(
        token="offline",
        http_post_query_data_source=lambda _url, _headers, body, _timeout: provider(body),
    )
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    catalogue = lesson_reader_composition.bind_existing_lesson_catalogue(reader)
    rows, complete, reason = catalogue.inspect()
    assert (len(rows), complete, reason) == (137, True, "catalogue-complete")
    assert [query.get("start_cursor") for query in provider.queries] == [None, "100"]



@pytest.mark.parametrize(("case", "expected"), [
    ("malformed-pagination", "notion-malformed-pagination"),
    ("timeout", "notion-timeout"),
    ("connection", "notion-connection-error"),
    ("http", "notion-http-403"),
])
def test_catalogue_preserves_finite_reader_cause_through_real_adapter(case, expected):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from workflow_scheduler.adapters.notion_readonly_adapter import (
        NotionReadOnlyAdapter, NotionReadOnlyAdapterError,
    )

    private = "private-provider-text-cursor-and-credential"
    calls = []

    def provider(_url, _headers, query, _timeout):
        calls.append(dict(query))
        if case == "malformed-pagination":
            return {"results": [], "has_more": True, "next_cursor": None}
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
    catalogue = bind_existing_lesson_catalogue(reader)
    diagnostic = catalogue.inspect()
    assert diagnostic == ([], False, expected)
    assert catalogue() == ([], False)
    assert len(calls) == 2
    assert all(query["page_size"] == 100 for query in calls)
    assert private not in repr(diagnostic)


def test_catalogue_rejects_unrecognized_error_string_without_echo():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue

    private = "<script>notion-http-403 secret=provider-raw-message</script>"

    def malicious(_query):
        raise LessonReadUnavailableError(private)

    assert bind_existing_lesson_catalogue(malicious).inspect() == (
        [], False, "catalogue-provider-unavailable",
    )


@pytest.mark.parametrize("removed", [
    "Area", "Learning Type", "Applies To", "Surface Before Work?",
])
def test_duplicate_catalogue_uses_review_fields_not_activation_only_metadata(removed):
    """A legacy lesson remains a duplicate candidate without activation metadata."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )
    from ckr_v2_fixtures import lesson

    row = lesson(1)
    row["properties"].pop(removed)
    assert isinstance(normalize_lesson_row(row), LessonActivationSkip)

    rows, complete, reason = bind_existing_lesson_catalogue(lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    }).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert rows[0]["lesson_id"] == "LL-1"
    assert rows[0]["what_to_do_next_time"]
    assert rows[0]["guardrail"]


def test_duplicate_catalogue_ignores_malformed_activation_only_supporting_cases():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )
    from ckr_v2_fixtures import lesson

    row = lesson(1)
    row["properties"]["Supporting Cases"] = {"type": "checkbox", "checkbox": True}
    activation = normalize_lesson_row(row)
    assert isinstance(activation, LessonActivationSkip)
    assert activation.reason == "invalid-supporting-cases"

    rows, complete, reason = bind_existing_lesson_catalogue(lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    }).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert [item["lesson_id"] for item in rows] == ["LL-1"]


@pytest.mark.parametrize("case", [
    "missing-id", "missing-revision", "missing-title", "missing-guidance",
    "malformed-status", "empty-guidance", "oversized-guidance", "malformed-root",
])
def test_duplicate_catalogue_still_blocks_missing_comparison_evidence(case):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson

    row = lesson(1)
    props = row["properties"]
    if case == "missing-id":
        props.pop("Lesson ID")
    elif case == "missing-revision":
        row.pop("last_edited_time")
    elif case == "missing-title":
        props.pop("Lesson Learned")
    elif case == "missing-guidance":
        props.pop("Guardrail")
    elif case == "malformed-status":
        props["Status"] = {"type": "checkbox", "checkbox": True}
    elif case == "empty-guidance":
        props["Guardrail"] = {"type": "rich_text", "rich_text": []}
    elif case == "oversized-guidance":
        props["Guardrail"] = {"type": "rich_text", "rich_text": [
            {"plain_text": "x" * 1025},
        ]}
    elif case == "malformed-root":
        props["Root Cause"] = {"type": "checkbox", "checkbox": True}

    diagnostic = bind_existing_lesson_catalogue(lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    }).inspect()
    assert diagnostic[0] == [] and diagnostic[1] is False
    assert diagnostic[2] in {"catalogue-row-unusable", "catalogue-root-cause-malformed"}


def test_duplicate_catalogue_archived_legacy_lesson_is_retained():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson
    row = lesson(1)
    row["properties"].pop("Area")
    row["properties"]["Status"]["select"]["name"] = "Archived note"
    rows, complete, reason = bind_existing_lesson_catalogue(lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    }).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert rows[0]["archived"] is True


def test_duplicate_catalogue_legacy_duplicates_remain_blocking():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson
    first, second = lesson(1), lesson(1)
    first["properties"].pop("Area")
    second["properties"].pop("Learning Type")
    assert bind_existing_lesson_catalogue(lambda _: {
        "results": [first, second], "has_more": False, "next_cursor": None,
    }).inspect() == ([], False, "catalogue-duplicate-identity")


def test_duplicate_catalogue_keeps_dormant_lesson_with_unset_status():
    """#4323: a well-formed empty Status select is a dormant lesson, not a bad row."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )
    from ckr_v2_fixtures import lesson

    dormant = lesson(1, status=None)
    assert dormant["properties"]["Status"] == {"type": "select", "select": None}
    # Activation is unchanged: a dormant lesson is still never selectable.
    skipped = normalize_lesson_row(dormant)
    assert isinstance(skipped, LessonActivationSkip)
    assert skipped.reason == "ambiguous-status-vocabulary"

    rows, complete, reason = bind_existing_lesson_catalogue(lambda _: {
        "results": [lesson(2), dormant], "has_more": False, "next_cursor": None,
    }).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert [row["lesson_id"] for row in rows] == ["LL-2", "LL-1"]
    assert rows[1]["archived"] is False
    assert rows[1]["what_to_do_next_time"] and rows[1]["guardrail"]


@pytest.mark.parametrize("status", [
    pytest.param(None, id="property-absent"),
    pytest.param({"type": "select"}, id="select-key-absent"),
    pytest.param({"type": "status", "status": None}, id="unset-wrong-type"),
    pytest.param({"type": "select", "select": {"name": "Draft"}}, id="unknown-option"),
    pytest.param({"type": "select", "select": {"name": " "}}, id="blank-option"),
    pytest.param({"type": "select", "select": "Applied"}, id="non-mapping-value"),
    pytest.param({"type": "rich_text", "rich_text": []}, id="wrong-type"),
    pytest.param({"type": "select", "select": {}}, id="empty-option-mapping"),
    pytest.param({"type": "select", "select": {"name": None}}, id="null-option-name"),
    pytest.param({"type": "select", "select": []}, id="list-value"),
    pytest.param({"type": "select", "select": False}, id="falsy-non-null-value"),
    pytest.param({"type": "select", "select": ""}, id="empty-string-value"),
    pytest.param({"select": None}, id="type-key-absent"),
    pytest.param({"type": "multi_select", "multi_select": []}, id="multi-select-type"),
    pytest.param({"type": "select", "select": {"name": "applied"}}, id="wrong-case-option"),
])
def test_duplicate_catalogue_still_rejects_malformed_status(status):
    """Only the exact unset-select shape is tolerated; other Status shapes still block."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson

    row = lesson(1)
    if status is None:
        row["properties"].pop("Status")
    else:
        row["properties"]["Status"] = status
    assert bind_existing_lesson_catalogue(lambda _: {
        "results": [lesson(2), row], "has_more": False, "next_cursor": None,
    }).inspect() == ([], False, "catalogue-row-unusable")


@pytest.mark.parametrize("flag", ["archived", "is_archived"])
def test_dormant_lesson_still_honours_physical_archive_flags(flag):
    """An unset Status never hides a physically archived page from duplicate review."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson

    row = lesson(1, status=None)
    row[flag] = True
    rows, complete, _reason = bind_existing_lesson_catalogue(lambda _: {
        "results": [row], "has_more": False, "next_cursor": None,
    }).inspect()
    assert complete is True and rows[0]["archived"] is True


def test_dormant_lesson_identity_still_collides_with_any_other_row():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson

    dormant, active = lesson(1, status=None), lesson(1)
    for order in ([dormant, active], [active, dormant]):
        assert bind_existing_lesson_catalogue(lambda _, o=order: {
            "results": o, "has_more": False, "next_cursor": None,
        }).inspect() == ([], False, "catalogue-duplicate-identity")


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_dormant_lesson_cannot_mask_an_invalid_required_field_in_any_order(order):
    """A dormant row is accepted, but an empty Guardrail or bad Status elsewhere still blocks."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    from ckr_v2_fixtures import lesson

    no_guardrail = lesson(2, status=None)
    no_guardrail["properties"]["Guardrail"] = {"type": "rich_text", "rich_text": []}
    unknown_status = lesson(3)
    unknown_status["properties"]["Status"] = {"type": "select", "select": {"name": "Draft"}}
    rows = [lesson(1, status=None), no_guardrail, unknown_status, lesson(4)]
    assert bind_existing_lesson_catalogue(lambda _: {
        "results": [rows[i] for i in order], "has_more": False, "next_cursor": None,
    }).inspect() == ([], False, "catalogue-row-unusable")


def test_4334_response_byte_budget_keeps_specific_safe_error_code():
    """Mutmut _notion_failure_code #7: real reader must preserve finite cause."""
    adapter = SpyNotionAdapter(result={
        "status": "failure",
        "message": "Notion API response exceeded byte budget",
    })
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    assert reader is not None
    with pytest.raises(LessonReadUnavailableError) as err:
        reader({"page_size": 1})
    assert str(err.value) == "notion-response-byte-budget-exceeded"
    assert len(adapter.tasks) == 1


def test_4334_duplicate_review_preserves_valid_supporting_source_links():
    """Mutmut _duplicate_review_summary #76: references are evidence, not decoration."""
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue

    primary = "https://github.com/Blummer92/agent-os/pull/1"
    support = "https://github.com/Blummer92/agent-os/issues/4323"
    row = notion_row(966, title="Duplicate screening must retain source evidence",
                     source_link=primary)
    row["properties"]["Supporting Source Links"] = rich_text_property(support)
    summaries, complete, code = bind_existing_lesson_catalogue(
        lambda _query: {"results": [row], "has_more": False, "next_cursor": None},
    ).inspect()
    assert (complete, code) == (True, "catalogue-complete")
    assert len(summaries) == 1
    assert summaries[0]["canonical_github_refs"] == [primary, support]


@pytest.mark.parametrize("message,expected", [
    ("Notion API response exceeded byte budget", "notion-response-byte-budget-exceeded"),
    ("Notion API snapshot response is incomplete", "notion-snapshot-incomplete"),
    ("Notion API returned invalid JSON:", "notion-malformed-response"),
    ("Notion API returned a non-object JSON payload", "notion-malformed-response"),
    ("Notion API returned a malformed response: invalid", "notion-malformed-response"),
    ("Notion API response is missing required field 'results'", "notion-malformed-response"),
    ("Notion API response 'results' contains a malformed row", "notion-malformed-response"),
    ("Missing required payload field: data_source_id", "notion-adapter-contract-error"),
    ("Unsupported action: write", "notion-adapter-contract-error"),
    ("max_results must be between 1 and 2000", "notion-adapter-contract-error"),
    ("page_size must be an integer", "notion-adapter-contract-error"),
])
def test_4334_adapter_failures_keep_distinct_finite_codes(message, expected):
    """A finite cause must remain specific; no provider message crosses the boundary."""
    from agent_os_execution_service.lesson_reader_composition import _notion_failure_code
    assert _notion_failure_code(message, "notion-read-failure") == expected
    assert _notion_failure_code("arbitrary private provider text", "notion-read-failure") == "notion-read-failure"


@pytest.mark.parametrize("invalid", [False, None, 0, "false", [], {}, True])
def test_4334_catalogue_rejects_non_boolean_archive_metadata(invalid):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(975, title="Archived metadata must be typed")
    row["archived"] = invalid
    results, complete, code = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    if type(invalid) is bool:
        assert (complete, code) == (True, "catalogue-complete")
        assert results[0]["archived"] is invalid
    else:
        assert (results, complete, code) == ([], False, "catalogue-row-malformed")


@pytest.mark.parametrize("invalid", [None, 0, "false", {}, []])
def test_4334_catalogue_refuses_non_boolean_secondary_archive_metadata(invalid):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(976, title="Legacy archive marker must be typed")
    row["is_archived"] = invalid
    assert bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect() == ([], False, "catalogue-row-malformed")


@pytest.mark.parametrize("bad", [None, [], "not-a-page", {"object": "page"}])
def test_4334_catalogue_refuses_malformed_rows_without_claiming_completeness(bad):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    rows, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [bad], "has_more": False, "next_cursor": None}
    ).inspect()
    assert rows == [] and complete is False
    assert reason in {"catalogue-row-malformed", "catalogue-row-unusable"}


@pytest.mark.parametrize("cursor", [42, True, {"opaque": "x"}, ["x"]])
def test_4334_catalogue_rejects_truthy_invalid_continuation_cursor(cursor):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    assert bind_existing_lesson_catalogue(
        lambda _: {"results": [], "has_more": True, "next_cursor": cursor}
    ).inspect() == ([], False, "catalogue-pagination-malformed")


@pytest.mark.parametrize("length", [1024, 1025])
def test_4334_duplicate_title_trusted_boundary_is_inclusive(length):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(977, title="T" * length)
    records, complete, code = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    if length == 1024:
        assert (complete, code) == (True, "catalogue-complete")
        assert records[0]["title"] == "T" * length
    else:
        assert (records, complete, code) == ([], False, "catalogue-row-unusable")


@pytest.mark.parametrize("malformed", ["unchecked", [], 9, False])
def test_4334_catalogue_nonmapping_root_cause_has_specific_safe_diagnostic(malformed):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(978, title="Untrusted Root Cause must not certify catalogue")
    row["properties"]["Root Cause"] = malformed
    assert bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect() == ([], False, "catalogue-root-cause-malformed")


def test_4334_multiargument_provider_exception_never_treats_first_as_verified_code():
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    def read(_query):
        raise LessonReadUnavailableError("notion-timeout", "provider-private-message")
    assert bind_existing_lesson_catalogue(read).inspect() == (
        [], False, "catalogue-provider-unavailable"
    )


@pytest.mark.parametrize("length", [1024, 1025])
def test_4334_duplicate_title_private_parser_must_enforce_exact_boundary(length):
    from agent_os_execution_service.lesson_reader_composition import _duplicate_review_title
    prop = {"type": "title", "title": [{"plain_text": "T" * length}]}
    result = _duplicate_review_title(prop)
    assert result == ("T" * 1024 if length == 1024 else None)


def test_4334_supporting_source_cannot_duplicate_its_primary_reference():
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    primary = "https://github.com/Blummer92/agent-os/pull/1"
    support = "https://github.com/Blummer92/agent-os/issues/4323"
    row = notion_row(979, title="Source list must be canonical", source_link=primary)
    row["properties"]["Supporting Source Links"] = rich_text_property(primary + ", " + support)
    summaries, complete, code = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, code) == (True, "catalogue-complete")
    assert summaries[0]["canonical_github_refs"] == [primary, support]


@pytest.mark.parametrize("response", [
    {"results": [], "has_more": False, "next_cursor": "unexpected-cursor"},
    {"results": [], "has_more": False, "next_cursor": 1},
    {"results": [], "has_more": 0, "next_cursor": None},
    {"results": [], "has_more": None, "next_cursor": None},
    {"results": [], "next_cursor": None},
])
def test_4334_invalid_terminal_page_never_certifies_complete_catalogue(response):
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    assert bind_existing_lesson_catalogue(lambda _: dict(response)).inspect() == (
        [], False, "catalogue-pagination-malformed"
    )


@pytest.mark.parametrize("failure,expected", [
    (TimeoutError, "catalogue-provider-timeout"),
    (ConnectionError, "catalogue-provider-connection-error"),
    (RuntimeError, "catalogue-reader-error"),
])
def test_negative_trusted_catalogue_provider_failure_never_certifies_completeness(failure, expected):
    """Mutants changing incomplete to True would otherwise turn outages into novelty."""
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    def read(_query):
        raise failure("private provider detail must not be echoed")
    rows, complete, reason = bind_existing_lesson_catalogue(read).inspect()
    assert rows == [] and complete is False
    assert reason == expected
    assert "private" not in repr((rows, complete, reason))


@pytest.mark.parametrize("root", [
    {"type": "checkbox", "checkbox": False},
    {"type": "rich_text", "rich_text": [42]},
    {"type": "rich_text", "rich_text": [{"plain_text": "X" * 1025}]},
    "secret-root-cause",
])
def test_negative_malformed_existing_root_cause_cannot_certify_duplicate_catalogue(root):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(981, title="Previously learned lesson")
    row["properties"]["Root Cause"] = root
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert records == []
    assert complete is False
    assert reason == "catalogue-root-cause-malformed"


@pytest.mark.parametrize("root", [None, "", "Diagnosis: duplicate rule overlooked"])
def test_negative_existing_root_cause_not_silently_lost_or_fabricated(root):
    """Valid root cause is needed for disambiguating apparently duplicate lessons."""
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(982, title="Preserve reviewed root cause evidence")
    if root is not None:
        row["properties"]["Root Cause"] = {
            "type": "rich_text",
            "rich_text": [] if root == "" else [{"plain_text": root}],
        }
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert records[0]["root_cause"] == (root or None)


@pytest.mark.parametrize("length", [1024, 1025])
def test_negative_trusted_title_exact_boundary_must_not_create_false_novelty(length):
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(983, title="H" * length)
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    if length == 1024:
        assert (complete, reason) == (True, "catalogue-complete")
        assert records[0]["title"] == "H" * 1024
    else:
        assert (records, complete, reason) == ([], False, "catalogue-row-unusable")


def test_negative_duplicate_review_does_not_promote_supporting_only_links_to_primary():
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    support = "https://github.com/Blummer92/agent-os/issues/4323"
    row = notion_row(984, title="Source evidence must stay bound", source_link=None)
    row["properties"]["Supporting Source Links"] = rich_text_property(support)
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert records[0]["canonical_github_refs"] == []


def test_negative_duplicate_review_keeps_canonical_fields_and_source_pair():
    """Source identity must not be silently replaced by wrong case field names."""
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    primary = "https://github.com/Blummer92/agent-os/pull/1"
    support = "https://github.com/Blummer92/agent-os/issues/4323"
    row = notion_row(985, title="Keep historical lesson provenance", source_link=primary)
    row["properties"]["Supporting Source Links"] = rich_text_property(support)
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert set(records[0]) == {
        "lesson_id", "source_revision", "title", "what_to_do_next_time", "guardrail",
        "canonical_github_refs", "archived", "root_cause",
    }
    assert records[0]["canonical_github_refs"] == [primary, support]


@pytest.mark.parametrize("field", ["What To Do Next Time", "Guardrail"])
@pytest.mark.parametrize("length", [1024, 1025])
def test_negative_trusted_guidance_must_respect_exact_1024_char_limit(field, length):
    """Off-by-one validation must not conceal a real historical duplicate."""
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(986, title="Guidance boundary history")
    row["properties"][field] = rich_text_property("G" * length)
    records, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect()
    if length == 1024:
        assert (complete, reason) == (True, "catalogue-complete")
        assert len(records[0]["what_to_do_next_time" if field == "What To Do Next Time" else "guardrail"]) == 1024
    else:
        assert (records, complete, reason) == ([], False, "catalogue-row-unusable")


def test_negative_trusted_trashed_row_has_finite_reason_not_complete():
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(987, title="Trashed prior lesson")
    row["in_trash"] = True
    assert bind_existing_lesson_catalogue(
        lambda _: {"results": [row], "has_more": False, "next_cursor": None}
    ).inspect() == ([], False, "catalogue-row-trashed")


def test_negative_trusted_duplicate_identity_has_finite_reason_not_complete():
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    row = notion_row(988, title="Duplicate identity must be treated as uncertain")
    assert bind_existing_lesson_catalogue(
        lambda _: {"results": [row, row], "has_more": False, "next_cursor": None}
    ).inspect() == ([], False, "catalogue-duplicate-identity")


def test_negative_valid_explicit_complete_request_status_not_false_rejected():
    """Deny incomplete snapshots without incorrectly denying an explicit complete page."""
    from ckr_v2_fixtures import notion_row
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    post = lambda _url, _headers, _body, _timeout: {
        "results": [notion_row(989, title="Complete provider history")],
        "has_more": False, "next_cursor": None,
        "request_status": {"type": "complete"},
    }
    adapter = NotionReadOnlyAdapter(token="offline", http_post_query_data_source=post)
    reader = build_lesson_read_executor(data_source_id="canonical-source", adapter=adapter)
    records, complete, reason = bind_existing_lesson_catalogue(reader).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert [record["lesson_id"] for record in records] == ["LL-989"]


@pytest.mark.parametrize("status,physical,legacy,expected", [
    ("Archived note", False, False, True),
    ("Applied", True, False, True),
    ("Applied", False, True, True),
    ("Applied", False, False, False),
    (None, False, False, False),
])
def test_negative_duplicate_catalogue_preserves_archived_status_and_physical_markers(status, physical, legacy, expected):
    """An archived prior lesson cannot silently be represented as a live one."""
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    entry = notion_row(990, title="Archived source is still an existing lesson", status=status)
    entry["archived"] = physical
    entry["is_archived"] = legacy
    records, complete, code = bind_existing_lesson_catalogue(
        lambda _: {"results": [entry], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, code) == (True, "catalogue-complete")
    assert len(records) == 1
    assert records[0]["archived"] is expected


def test_negative_duplicate_review_removes_primary_ref_from_supporting_sources():
    """Primary GitHub evidence must not be counted a second time as supporting evidence."""
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    primary = "https://github.com/Blummer92/agent-os/pull/1"
    other = "https://github.com/Blummer92/agent-os/issues/4323"
    entry = notion_row(991, title="Duplicate sources must stay unique", source_link=primary)
    entry["properties"]["Supporting Source Links"] = rich_text_property(primary + ", " + other)
    rows, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [entry], "has_more": False, "next_cursor": None}
    ).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert rows[0]["canonical_github_refs"] == [primary, other]


@pytest.mark.parametrize("chars,complete_expected", [(1024, True), (1025, False)])
def test_negative_root_cause_maximum_trusted_field_boundary(chars, complete_expected):
    """At the exact field bound the diagnosis must remain available to duplicate review."""
    from ckr_v2_fixtures import notion_row, rich_text_property
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    entry = notion_row(992, title="Retain complete historical diagnosis")
    entry["properties"]["Root Cause"] = rich_text_property("R" * chars)
    rows, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [entry], "has_more": False, "next_cursor": None}
    ).inspect()
    assert complete is complete_expected
    if complete_expected:
        assert reason == "catalogue-complete"
        assert rows[0]["root_cause"] == "R" * chars
    else:
        assert rows == []
        assert reason == "catalogue-root-cause-malformed"


def test_negative_absent_physical_archive_flags_remain_explicitly_unarchived():
    """Full-suite survivor inspect #167: missing physical archive metadata is False."""
    from ckr_v2_fixtures import notion_row
    from agent_os_execution_service.lesson_reader_composition import bind_existing_lesson_catalogue
    item = notion_row(993, title="Active historical lesson", status="Applied")
    assert "archived" not in item and "is_archived" not in item
    rows, complete, reason = bind_existing_lesson_catalogue(
        lambda _: {"results": [item], "has_more": False, "next_cursor": None},
    ).inspect()
    assert (complete, reason) == (True, "catalogue-complete")
    assert len(rows) == 1
    assert rows[0]["archived"] is False


@pytest.mark.parametrize(("field", "bad_value", "bad_state"), [
    ("What To Do Next Time", "Text looks legitimate but parser reports missing", "missing"),
    ("Guardrail", "Text looks legitimate but parser reports missing", "missing"),
    ("What To Do Next Time", None, "ok"),
    ("Guardrail", None, "ok"),
])
def test_negative_catalogue_rejects_inconsistent_guidance_parser_contract(
    monkeypatch, field, bad_value, bad_state,
):
    """Boundary fault injection: never certify a row when guidance text and
    parser status disagree, even if an upstream parser regresses.
    """
    from ckr_v2_fixtures import notion_row
    from agent_memory_context_manager import lesson_activation_bridge as activation
    from agent_os_execution_service.lesson_reader_composition import _duplicate_review_summary
    row = notion_row(994, title="Misleading guidance parser must fail closed")
    target = row["properties"][field]
    original = activation._guidance_text

    def broken_guidance(prop):
        if prop is target:
            return bad_value, bad_state
        return original(prop)

    monkeypatch.setattr(activation, "_guidance_text", broken_guidance)
    assert _duplicate_review_summary(row) is None


@pytest.mark.parametrize("invalid_source", [
    "source/../private",
    "../source",
    "source/query",
    "source?type=unexpected",
    "source#fragment",
    "source%2Fprivate",
    " source",
    "source ",
    "source\nextra",
    "a" * 129,
])
def test_read_route_rejects_invalid_source_path_before_transport(invalid_source):
    with pytest.raises(ValueError, match="bounded path-safe identifier"):
        resolve_lesson_read_route(data_source_id=invalid_source)


def test_read_route_preserves_canonical_uuid_path_segment():
    route = resolve_lesson_read_route(data_source_id="12345678-1234-1234-1234-123456789abc")
    assert route.status.value == "configured-canonical-reader"
    assert route.execute_read is not None
