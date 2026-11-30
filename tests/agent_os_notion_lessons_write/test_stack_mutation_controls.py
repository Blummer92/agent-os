"""Boundary controls built from existing writer and snapshot fixtures."""


from copy import deepcopy

import pytest

from scripts.agent_os_notion_lessons_write import writer
from scripts.agent_os_notion_lessons_write.admission import AdmittedRequest
from scripts.agent_os_notion_lessons_write.catalog import (
    MAX_SUPPORTING_REFS,
    SUPPORTING_SOURCE_LINKS,
    lesson_for,
)
from tests.agent_os_notion_lessons_write import test_semantic_snapshot as scan
from tests.agent_os_notion_lessons_write import test_writer as fixtures


@pytest.mark.parametrize(
    "left,right,expected",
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
def test_title_matching_boundary(left, right, expected):
    assert writer._possible_same_lesson(left, right) is expected


@pytest.mark.parametrize(
    "rows,expected",
    [
        ([(82, scan.OTHER, 82), (83, scan.OTHER, 82)], "ambiguous-duplicate-scan"),
        (
            [(n, scan.OTHER, n) for n in range(1, writer._MAX_DUPLICATE_ROWS + 2)],
            "incomplete-duplicate-scan",
        ),
        ([(n, scan.MATCH, n) for n in range(1, 12)], "ambiguous-duplicate-scan"),
    ],
)
def test_snapshot_boundaries(rows, expected):
    client = scan.client_for(scan.snap([scan.row(*row) for row in rows]))
    scan.verify_stop(client, expected)


def test_snapshot_sorts_lesson_ids_numerically():
    rows = [scan.row(n, scan.MATCH, n) for n in (101, 9, 10)]
    client = scan.client_for(scan.snap(rows))
    result = writer.execute(scan.REQUEST, client)
    assert result.get("duplicate_lesson_ids") == ["LL-9", "LL-10", "LL-101"]
    client.reserve_create.assert_not_called()
    client.create.assert_not_called()


@pytest.mark.parametrize("shape", ["primary", "content", "nested-link"])
def test_source_review_rejects_inconsistent_or_noncanonical_source(shape):
    ref = "https://github.com/Blummer92/agent-os/issues/3485"
    client, request_id = fixtures.duplicate_evidence_client(
        supporting=(ref,),
    )
    row = client.find_create_candidates()["results"][0]
    props = row["properties"]
    if shape == "primary":
        props["Source Link"]["url"] = "https://example.invalid/not-a-canonical-source"
    elif shape == "content":
        props[SUPPORTING_SOURCE_LINKS]["rich_text"][0]["text"]["content"] = "different"
    else:
        props[SUPPORTING_SOURCE_LINKS]["rich_text"][0]["text"]["link"] = {
            "url": "https://github.com/Blummer92/agent-os/issues/1237",
        }
    review = writer._duplicate_evidence_review(row, lesson_for(request_id), "LL-82")
    assert review["source_comparison"] == "unavailable"
    assert review["new_source_refs_to_review"] == []


def test_source_capacity_at_inclusive_limit():
    refs = tuple(
        f"https://github.com/Blummer92/agent-os/issues/{n}"
        for n in range(100, 100 + MAX_SUPPORTING_REFS)
    )
    client, request_id = fixtures.duplicate_evidence_client(
        supporting=refs,
    )
    row = client.find_create_candidates()["results"][0]
    review = writer._duplicate_evidence_review(
        row, {SUPPORTING_SOURCE_LINKS: refs}, "LL-82",
    )
    assert review.get("supporting_source_capacity") == "available"


@pytest.mark.parametrize("delta", ["missing-primary", "new-support"])
def test_reuse_requires_primary_and_no_unrecorded_support(delta):
    client, request_id = fixtures.DirectDuplicateReuseTests()._candidate()
    expected = dict(lesson_for(request_id))
    if delta == "missing-primary":
        expected.pop("Source Link")
        client.page["properties"]["Source Link"]["url"] = None
    else:
        expected[SUPPORTING_SOURCE_LINKS] = (
            "https://github.com/Blummer92/agent-os/issues/1237",
        )
    assert not writer._direct_duplicate(client.page, expected)


def test_canonical_get_rechecks_reviewed_content_at_same_revision():
    client, request_id = fixtures.DirectDuplicateReuseTests()._candidate()
    client.rows = deepcopy(client.rows)
    client.page["properties"]["Guardrail"] = fixtures._prop("Guardrail", "Different text")
    result = writer.execute(AdmittedRequest(100, request_id=request_id), client)
    assert result.get("reason_code") == "duplicate-changed-before-reuse"
    assert "reuse_log" not in result
    assert result["write_attempts"] == 0


def test_read_only_reuse_preserves_metadata_observation():
    client, request_id = fixtures.DirectDuplicateReuseTests()._candidate()
    result = writer.execute(AdmittedRequest(100, request_id=request_id), client)
    assert result.get("reason_code") == "direct-duplicate-reused"
    assert isinstance(result.get("activation_prerequisites"), dict)
    assert result.get("follow_existing_lesson") is True
    assert result["write_attempts"] == 0
