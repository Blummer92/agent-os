"""NEVER MERGE: isolated CKR6 P2 card smoke-test change.

This file exists only to give the hosted CKR6 issue-comment workflow a
real, non-production Python diff to inspect. Delete the branch after QA;
do not merge this test PR.
"""

from agent_os_execution_service.ckr6_card_evidence import _original_notion_link


def test_never_merge_p2_card_canonicalizes_verified_notion_source():
    """A public link requires an exact match to the selected page identity."""
    page_id = "12345678-1234-1234-1234-123456789abc"
    row = {
        "object": "page",
        "id": page_id,
        "url": "https://www.notion.so/12345678123412341234123456789abc",
    }

    assert _original_notion_link([row]) == (
        "https://www.notion.so/12345678123412341234123456789abc"
    )


def test_never_merge_p2_card_rejects_foreign_notion_source():
    """An unrelated page URL must not be presented as the original lesson."""
    row = {
        "object": "page",
        "id": "12345678-1234-1234-1234-123456789abc",
        "url": "https://www.notion.so/abcdefabcdefabcdefabcdefabcdefab",
    }

    assert _original_notion_link([row]) is None
