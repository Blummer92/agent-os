"""Defensive finite reader contract checks using inert Notion response shapes."""

import pytest

from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.writer import _single
from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID, page


@pytest.mark.parametrize("row_count", [0, 1])
@pytest.mark.parametrize("cursor", ["remaining-page", ""])
def test_exact_reconciliation_requires_terminal_cursor(row_count, cursor):
    rows = [page()] if row_count else []
    with pytest.raises(WriteBlocked, match="^incomplete-reconciliation$"):
        _single({"results": rows, "has_more": False, "next_cursor": cursor}, SOURCE_ID)


@pytest.mark.parametrize("missing_cursor", [False, True])
def test_exact_reconciliation_allows_finite_complete_response(missing_cursor):
    row = page()
    response = {"results": [row], "has_more": False}
    if not missing_cursor:
        response["next_cursor"] = None
    assert _single(response, SOURCE_ID) == row
