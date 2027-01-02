"""Authenticated producer result is required before coding handoff."""
import pytest
from agent_os_execution_service.ckr6_chat_writer_entry import (
    ChatWriterEntryBlocked, prepare_after_retrieval,
)
from test_ckr6_chat_writer_entry import Transport, PR, ISSUE, HEAD, REQUEST_ID


def prepare(verifier):
    return prepare_after_retrieval(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport=Transport(), verify_retrieval=verifier,
    )


def test_verified_producer_result_returns_existing_selector():
    result = prepare(lambda **kwargs: {
        "verified": True, "status": "sufficient",
        "head_sha": HEAD, "request_comment_id": REQUEST_ID,
    })
    assert result.selector_comment.startswith("/agent-os begin-coding ")


@pytest.mark.parametrize("result", [
    None, {}, {"verified": True, "status": "insufficient"},
    {"verified": True, "status": "sufficient", "head_sha": "b" * 40,
     "request_comment_id": REQUEST_ID},
    {"verified": True, "status": "not-needed", "head_sha": HEAD,
     "request_comment_id": REQUEST_ID + 1},
])
def test_unverified_retrieval_blocks(result):
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-retrieval-unverified"):
        prepare(lambda **kwargs: result)


def test_missing_verifier_blocks():
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-retrieval-verifier-unavailable"):
        prepare(None)
