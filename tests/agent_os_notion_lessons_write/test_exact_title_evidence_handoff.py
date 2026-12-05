"""Exact-title evidence handoff, using the controlled in-memory writer client."""
from copy import deepcopy

import pytest

from scripts.agent_os_notion_lessons_write.admission import AdmittedRequest
from scripts.agent_os_notion_lessons_write.catalog import (
    CONTINUATION_CONSUMER_REQUEST_ID, SUPPORTING_SOURCE_LINKS, lesson_for,
)
from scripts.agent_os_notion_lessons_write.writer import execute
from tests.agent_os_notion_lessons_write import test_writer as fixtures

REQUEST_ID = CONTINUATION_CONSUMER_REQUEST_ID
EXISTING_SOURCE = "https://github.com/Blummer92/agent-os/issues/3485"
CANDIDATE_SOURCE = lesson_for(REQUEST_ID)["Source Link"]


def candidate(*, late=False, malformed=False, stale=False, support_has_candidate=False):
    reviewed = lesson_for(REQUEST_ID)
    row = fixtures.page(metadata=dict(reviewed))
    row["properties"]["Source Link"] = fixtures._prop("Source Link", EXISTING_SOURCE)
    row["properties"][SUPPORTING_SOURCE_LINKS] = {
        "type": "rich_text",
        "rich_text": [{"type": "text", "text": {"content": CANDIDATE_SOURCE}}]
                     if support_has_candidate else [],
    }
    if malformed:
        del row["properties"]["Source Link"]["url"]
    client = fixtures.Client(row)
    client.reserve_create = lambda _request_id: pytest.fail("duplicate attempted a reservation")
    pristine = deepcopy(client.page)
    if late:
        client.rows = []
        call_no = 0
        def exact(title):
            nonlocal call_no
            assert title == reviewed["Lesson Learned"]
            call_no += 1
            return {"results": [] if call_no == 1 else [deepcopy(row)], "has_more": False}
        client.find_exact = exact
    if stale:
        client.page["last_edited_time"] = "2026-10-06T21:00:00.000Z"
        pristine = deepcopy(client.page)
    result = execute(AdmittedRequest(100, request_id=REQUEST_ID), client)
    assert client.page == pristine
    assert result["write_attempts"] == 0 and "write" not in client.calls
    assert "reuse_log" not in result and "evidence_update" not in result
    return result


@pytest.mark.parametrize("late", [False, True], ids=["first-title-read", "last-title-read"])
def test_same_title_new_source_is_reviewed_never_written(late):
    result = candidate(late=late)
    assert result["status"] == "conflict"
    assert result["reason_code"] == (
        "lesson-appeared-before-create" if late else "existing-lesson-requires-reviewed-update-entry"
    )
    assert result["duplicate_lesson_ids"] == ["LL-93"]
    reviews = result.get("duplicate_evidence_reviews", [])
    assert len(reviews) == 1
    review, = reviews
    assert review["lesson_id"] == "LL-93"
    assert review["new_source_refs_to_review"] == [CANDIDATE_SOURCE]
    assert review["source_comparison"] == "complete"
    assert review["primary_source_comparison"] == "different"
    assert review["claim_fields_to_review"] == []
    assert review["automatic_update_authorized"] is False
    assert EXISTING_SOURCE not in str(result)
    assert result["readback_verified"] is False


def test_same_title_unknown_sources_are_not_novel():
    result = candidate(malformed=True)
    reviews = result.get("duplicate_evidence_reviews", [])
    assert len(reviews) == 1
    review, = reviews
    assert review["new_source_refs_to_review"] == []
    assert review["source_comparison"] == "unavailable"
    assert review["primary_source_comparison"] == "unavailable"
    assert review["automatic_update_authorized"] is False


def test_known_support_is_not_new_or_primary():
    result = candidate(support_has_candidate=True)
    reviews = result.get("duplicate_evidence_reviews", [])
    assert len(reviews) == 1
    review, = reviews
    assert review["new_source_refs_to_review"] == []
    assert review["primary_source_comparison"] == "different"


@pytest.mark.parametrize("late", [False, True], ids=["first-title-read", "last-title-read"])
def test_same_title_stale_reconciliation_never_offers_evidence(late):
    result = candidate(stale=True, late=late)
    assert result["status"] == "conflict"
    assert "duplicate_evidence_reviews" not in result
    assert result["readback_verified"] is False
