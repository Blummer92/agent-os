"""Isolated tests using the existing writer fixtures and synthetic pages."""
from unittest.mock import Mock

import pytest

from scripts.agent_os_notion_lessons_write import writer
from tests.agent_os_notion_lessons_write import test_semantic_snapshot as scan
from tests.agent_os_notion_lessons_write import test_writer_helper_boundaries as helpers
from tests.agent_os_notion_lessons_write import test_writer as fixtures


TITLE_BOUNDARY_CASES = (
    ("Cache", "cache", True),
    ("Ｃａｃｈｅ setup", "cache setup", True),
    ("cache Python inventory", "cache Python benchmark", False),
    (
        "cache Python inventory package schema source branch proposal",
        "cache Python inventory output title report entry dependency",
        False,
    ),
    # Exactly three shared terms, at least half of the shorter title.
    ("cache Python inventory", "cache Python inventory package", True),
)


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    TITLE_BOUNDARY_CASES,
)
def test_title_contract(left, right, expected):
    assert writer._possible_same_lesson(left, right) is expected


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([(82, scan.OTHER, 82), (83, scan.OTHER, 82)], "ambiguous-duplicate-scan"),
        ([(n, scan.OTHER, n) for n in range(1, 202)], "incomplete-duplicate-scan"),
        ([(n, scan.MATCH, n) for n in range(1, 12)], "ambiguous-duplicate-scan"),
    ],
)
def test_snapshot_bounds(rows, reason):
    scan.verify_stop(scan.client_for(scan.snap([scan.row(*row) for row in rows])), reason)


def test_complete_200_row_snapshot_includes_last_duplicate_without_writes():
    client, request_id = fixtures.DirectDuplicateReuseTests()._candidate()
    duplicate, = client.rows
    client.rows = [
        scan.row(n, scan.OTHER, 1000 + n) for n in range(100, 299)
    ] + [duplicate]
    client.reserve_create = Mock()
    client.create = Mock()
    client.update = Mock()

    result = writer.execute(fixtures.AdmittedRequest(100, request_id=request_id), client)

    assert (result["status"], result["reason_code"]) == (
        "unchanged", "direct-duplicate-reused",
    )
    assert result["lesson_id"] == "LL-82"
    assert result["write_attempts"] == 0
    assert result["readback_verified"] is True
    assert result["reuse_log"]["counted_as_applied"] is False
    assert client.calls.count("scan") == 1
    assert client.calls.count("get") == 1
    client.reserve_create.assert_not_called()
    client.create.assert_not_called()
    client.update.assert_not_called()


def test_numeric_order():
    client = scan.client_for(scan.snap([scan.row(n, scan.MATCH, n) for n in (101, 9, 10)]))
    result = writer.execute(scan.REQUEST, client)
    assert result.get("duplicate_lesson_ids") == ["LL-9", "LL-10", "LL-101"]
    client.reserve_create.assert_not_called()
    client.create.assert_not_called()


@pytest.mark.parametrize("title", ["the of and", "   "])
def test_titles_without_terms_refuse_by_code(title):
    helpers.assert_blocked_exact(lambda: writer._possible_same_lesson(title, "cache setup"),
                                 "malformed-duplicate-title")


def test_ten_possible_duplicates_are_still_reviewed():
    client = scan.client_for(scan.snap([scan.row(n, scan.MATCH, n) for n in range(1, 11)]))
    result = writer.execute(scan.REQUEST, client)
    assert result.get("duplicate_lesson_ids") == [f"LL-{n}" for n in range(1, 11)]
    client.reserve_create.assert_not_called()
    client.create.assert_not_called()
