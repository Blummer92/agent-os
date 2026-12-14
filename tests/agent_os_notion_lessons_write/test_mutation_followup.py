"""A complete scan must corroborate an exact-title hit before reuse."""

from copy import deepcopy

import pytest

from scripts.agent_os_notion_lessons_write.admission import AdmittedRequest
from scripts.agent_os_notion_lessons_write.writer import execute
from tests.agent_os_notion_lessons_write.test_semantic_snapshot import OTHER, row
from tests.agent_os_notion_lessons_write import test_writer as fixtures


@pytest.mark.parametrize("include_unrelated", [False, True], ids=["empty", "unrelated-only"])
def test_exact_title_missing_from_complete_scan_is_a_no_write_conflict(include_unrelated):
    client, request_id = fixtures.DirectDuplicateReuseTests()._exact_candidate()
    exact_row = deepcopy(client.page)
    client.find_exact = lambda _title: {
        "results": [exact_row], "has_more": False, "next_cursor": None,
    }
    client.rows = [row(83, OTHER, 83)] if include_unrelated else []
    client.reserve_create = lambda _request_id: client.calls.append("reservation")

    result = execute(AdmittedRequest(100, request_id=request_id), client)

    assert (result["status"], result["reason_code"]) == (
        "conflict", "duplicate-changed-before-reuse",
    )
    assert result["write_attempts"] == 0
    assert result["readback_verified"] is False
    assert "reuse_log" not in result
    assert not {"get", "reservation", "write"}.intersection(client.calls)
