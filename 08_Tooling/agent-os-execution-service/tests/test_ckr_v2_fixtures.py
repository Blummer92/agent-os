"""Contract tests for the in-memory I/O boundaries used by the CKR pilot."""
from datetime import datetime, timezone

import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.lesson_activation_bridge import build_filtered_query, build_known_reference_query

from ckr_v2_fixtures import (
    REPO, AdditionalComment, FakeClock, PagedNotion, env, iso, lesson, notion_row, read_route, selected_reader,
)
from agent_os_execution_service import ckr6_github_bridge
from agent_os_execution_service.lesson_reader_composition import LessonReadRouteStatus
from agent_os_execution_service.lesson_reader_composition import LessonReadUnavailableError


def test_paged_notion_filters_the_actual_query_before_pagination():
    rows = [notion_row(2, title="First eligible row"), lesson()]
    fake = PagedNotion(rows, page_size=1)
    result = fake(build_known_reference_query(("LL-1",)))
    assert result["results"] == [rows[1]]
    assert result["has_more"] is False and result["next_cursor"] is None


def test_fixture_reads_and_returned_comments_cannot_mutate_stored_state():
    row = lesson()
    query = build_known_reference_query(("LL-1",))
    fake = PagedNotion([row])
    row["properties"]["Guardrail"]["rich_text"][0]["plain_text"] = "Changed input after construction"
    result = fake(query)
    assert result["results"] == [lesson()]
    result["results"][0]["properties"]["Guardrail"]["rich_text"][0]["plain_text"] = "Mutated copy"
    query["filter"]["or"][0]["unique_id"]["equals"] = 2
    assert fake.queries[0]["filter"]["or"][0]["unique_id"]["equals"] == 1
    assert fake(build_known_reference_query(("LL-1",)))["results"] == [lesson()]

    _, github = env([], producer_enabled=False)
    cid = github.post_issue_comment(REPO, 4026, "Comment")
    github.get_issue_comment(REPO, cid)["user"]["login"] = "Mutated copy"
    assert github.get_issue_comment(REPO, cid)["user"]["login"] == "Blummer92"


def test_github_fixture_checks_repository_before_posting_or_listing():
    _, github = env([], producer_enabled=False)
    wrong = "example/other"
    for operation, args in ((github.post_issue_comment, (4026, "Comment")),
                            (github.get_issue_comment, (1,)),
                            (github.list_issue_comments, (4026,))):
        try:
            operation(wrong, *args)
        except LookupError:
            continue
        pytest.fail("fixture accepted a mismatched repository")
    assert github.posts == 0


def test_comment_timestamp_keeps_fractional_time() -> None:
    time = datetime(2026, 11, 25, 12, 0, 0, 123456, tzinfo=timezone.utc)
    clock = FakeClock(time)
    assert iso(clock()) == "2026-11-25T12:00:00.123456Z"


def test_fake_clock_cannot_move_backwards() -> None:
    clock = FakeClock()
    time = clock()
    for advance in (clock.sleep, clock.advance):
        with pytest.raises(ValueError, match="nonnegative"):
            advance(-1)
        assert clock() == time


def test_fixture_filters_do_not_hide_the_actual_snapshot_predicate():
    active, hidden, archived = lesson(1), lesson(2, surface=False), lesson(3, status="Archived note")
    query = build_filtered_query(CodingKnowledgeRequest(
        task_reference="Review."
    ))
    pager = PagedNotion([hidden, archived, active])
    assert pager(query)["results"] == [active]
    assert pager({"page_size": 3})["results"] == [hidden, archived, active]


def test_selected_fixture_exercises_the_typed_route_and_prefix():
    first, same_number = lesson(), lesson(lesson_id_prefix="OTHER")
    assert first["id"] != same_number["id"]
    route = read_route(PagedNotion([first]))
    assert route.status is LessonReadRouteStatus.CONFIGURED_CANONICAL_READER
    assert selected_reader([first])("LL-1") == (first,)
    with pytest.raises(LessonReadUnavailableError, match="^selected-lesson-identity-mismatch$"):
        selected_reader([same_number])("LL-1")


def test_extra_comment_keeps_its_own_offline_account_metadata():
    extra = AdditionalComment("Fixture note", 1, "fixture-reviewer", 1234, "fixture-reviews")
    clock, github = env([], producer_enabled=False, forger=lambda _record: [extra])
    github.post_issue_comment(REPO, 4026, "Request text")
    clock.advance(1)
    _, posted = github.list_issue_comments(REPO, 4026)
    assert posted["user"] == {"login": "fixture-reviewer", "id": 1234, "type": "User"}
    assert posted["performed_via_github_app"] == {"slug": "fixture-reviews"}


def test_producer_exception_does_not_make_github_listing_unavailable():
    clock, github = env([])
    cid = github.post_issue_comment(REPO, 4026, ckr6_github_bridge.COMMAND_PREFIX + "{")
    clock.advance(40)
    listed, = github.list_issue_comments(REPO, 4026)
    assert listed["id"] == cid and github.producer_failures == [cid]
    assert github.producer_runs == []


def test_paged_notion_combines_provider_filter_clauses():
    first = lesson(1, applies_to=("Notion",))
    first["properties"]["Lesson Learned"]["title"] = [
        {"plain_text": "Restore cl"},
        {"plain_text": "ock after a test"},
    ]
    second = lesson(2, area="Governance", title="Check clock before review", applies_to=("Notion",))
    decoys = [
        lesson(3, area="Automation", title="Restore clock after a job", applies_to=("Notion",)),
        lesson(4, title="Restore clock after a test", applies_to=("Notion API",)),
        lesson(5, title="Record another verification", applies_to=("Notion",)),
    ]
    pager = PagedNotion([*decoys, first, second])
    route = read_route(pager)
    assert route.execute_read is not None
    result = route.execute_read({
        "filter": {"and": [
            {"or": [
                {"property": "Area", "select": {"equals": "Testing"}},
                {"property": "Area", "select": {"equals": "Governance"}},
            ]},
            {"property": "Applies To", "multi_select": {"contains": "Notion"}},
            {"property": "Lesson Learned", "title": {"contains": "clock"}},
        ]},
    })
    assert result["results"] == [first, second]
    assert result["has_more"] is False and result["next_cursor"] is None


def test_paged_notion_honors_requested_page_size_and_resumes_once():
    rows = [lesson(n) for n in range(1, 4)]
    hidden = lesson(4, surface=False)
    pager = PagedNotion([rows[0], hidden, *rows[1:]], page_size=3)
    route = read_route(pager)
    assert route.execute_read is not None
    predicate = {"property": "Surface Before Work?", "checkbox": {"equals": True}}
    query = {"page_size": 2, "max_pages": 1, "max_results": 2, "filter": predicate}
    first = route.execute_read(query)
    assert first["results"] == rows[:2]
    assert first["has_more"] is True and first["next_cursor"] == "2"
    last = route.execute_read({**query, "start_cursor": first["next_cursor"]})
    assert last["results"] == rows[2:]
    assert last["has_more"] is False and last["next_cursor"] is None
    assert pager.queries == [
        {"page_size": 2, "filter": predicate},
        {"page_size": 2, "start_cursor": "2", "filter": predicate},
    ]
