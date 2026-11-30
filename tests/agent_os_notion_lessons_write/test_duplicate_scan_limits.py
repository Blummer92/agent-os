"""Isolated tests using the existing writer fixtures and synthetic pages."""
import pytest

from scripts.agent_os_notion_lessons_write import writer
from tests.agent_os_notion_lessons_write import test_semantic_snapshot as scan


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("Cache", "cache", True),
        ("Ｃａｃｈｅ setup", "cache setup", True),
        ("cache Python inventory", "cache Python benchmark", False),
        (
            "cache Python inventory package schema source branch proposal",
            "cache Python inventory output title report entry dependency",
            False,
        ),
    ],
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


def test_numeric_order():
    client = scan.client_for(scan.snap([scan.row(n, scan.MATCH, n) for n in (101, 9, 10)]))
    result = writer.execute(scan.REQUEST, client)
    assert result.get("duplicate_lesson_ids") == ["LL-9", "LL-10", "LL-101"]
    client.reserve_create.assert_not_called()
    client.create.assert_not_called()
