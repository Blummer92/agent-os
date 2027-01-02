"""Canonical parser and PR-binding tests for the chat-to-writer selector."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

import pytest

from agent_os_execution_service.ckr6_chat_writer_entry import (
    CALLING_AGENTS, ChatWriterEntryBlocked, VerifiedRetrieval,
    _VERIFIED_KEY, prepare_chat_writer_entry,
)
from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson
from datetime import datetime, timezone
from agent_os_execution_service.ckr6_actions_prewrite import _COMMAND
from agent_os_execution_service.ckr6_github_bridge import COMMAND_PREFIX

REPO = "Blummer92/agent-os"
PR = 4281
ISSUE = 2425
HEAD = "a" * 40
OTHER = "b" * 40
REQUEST_ID = 700
BODY = COMMAND_PREFIX + json.dumps({
    "issue_number": PR, "operation": "issue-start",
    "repository": REPO, "task_reference": f"PR #{PR} exact head {HEAD} coding task",
}, separators=(",", ":"), sort_keys=True)


def pull(*, head=HEAD, body=f"Part of #{ISSUE}"):
    return {
        "number": PR, "state": "open", "draft": True, "body": body,
        "head": {"sha": head, "ref": "agent/test", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }


def request(*, body=BODY):
    return {
        "id": REQUEST_ID, "body": body,
        "created_at": "2026-12-31T05:00:00Z",
        "updated_at": "2026-12-31T05:00:00Z",
        "user": {"id": 32861845, "login": "Blummer92"},
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{PR}",
        "html_url": f"https://github.com/{REPO}/pull/{PR}#issuecomment-{REQUEST_ID}",
    }


class Transport:
    def __init__(self, *, prs=None, comments=None):
        self.prs = prs or [pull()]
        self.comments = comments or [request()]
        self.pr_reads = 0
        self.comment_reads = 0

    def read_pull(self, number):
        assert number == PR
        value = self.prs[min(self.pr_reads, len(self.prs) - 1)]
        self.pr_reads += 1
        return deepcopy(value)

    def read_comment(self, number):
        assert number == REQUEST_ID
        value = self.comments[min(self.comment_reads, len(self.comments) - 1)]
        self.comment_reads += 1
        return deepcopy(value)


NOW = datetime(2026, 12, 31, 5, 2, tzinfo=timezone.utc)


def _verified(agent="chatgpt"):
    # Selector-grammar fixture only: canonical producer proof itself is
    # exercised end-to-end in test_ckr6_chat_writer_retrieval.py.
    return VerifiedRetrieval(
        calling_agent=agent, pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        task_digest=hashlib.sha256(BODY.encode("utf-8")).hexdigest(),
        status="sufficient", result_comment_id=900,
        guidance=(SelectedLesson("LL-87", "2026-08-24T13:45:32Z", "d" * 64),),
        verified_at=NOW.isoformat(),
        expires_at="2027-01-01T05:00:00+00:00", _construction_key=_VERIFIED_KEY)


def entry(*, transport=None, **overrides):
    values = dict(calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
                  head_sha=HEAD, request_comment_id=REQUEST_ID,
                  transport=transport or Transport(), now=NOW)
    values.update(overrides)
    values.setdefault("verified", _verified(values["calling_agent"]
                                             if values["calling_agent"] in CALLING_AGENTS
                                             else "chatgpt"))
    return prepare_chat_writer_entry(**values)


@pytest.mark.parametrize("agent", sorted(CALLING_AGENTS))
def test_every_caller_uses_same_canonical_protected_entry(agent):
    prepared = entry(calling_agent=agent)
    digest = hashlib.sha256(BODY.encode("utf-8")).hexdigest()
    assert prepared.selector_comment == (
        f"/agent-os begin-coding {HEAD} issue={ISSUE} "
        f"request={REQUEST_ID} task={digest}"
    )
    assert _COMMAND.fullmatch(prepared.selector_comment) is not None
    assert prepared.task_digest == digest
    assert prepared.calling_agent == agent
    assert prepared.next_step == "post-owner-comment-on-pr-and-consume-guidance"
    assert all(prepared.to_dict()[field] is False for field in (
        "execution_authorized", "worker_executed", "publication_authorized",
        "merge_authorized",
    ))
    assert not hasattr(prepared, "requested_provider")


@pytest.mark.parametrize("agent", ["", "gpt", "Claude", "other", None, True])
def test_unsupported_or_malformed_calling_agent_blocks_without_read(agent):
    transport = Transport()
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-agent-unsupported"):
        entry(transport=transport, calling_agent=agent)
    assert transport.pr_reads == transport.comment_reads == 0


@pytest.mark.parametrize("changes", [
    {"pr_number": True}, {"linked_issue_number": False},
    {"request_comment_id": 0}, {"request_comment_id": "700"},
    {"head_sha": OTHER.upper()}, {"head_sha": "f" * 39},
])
def test_invalid_id_or_head_blocks_before_github_read(changes):
    transport = Transport()
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-identity-invalid"):
        entry(transport=transport, **changes)
    assert transport.pr_reads == transport.comment_reads == 0


def test_wrong_linked_issue_blocks_before_request_read():
    transport = Transport()
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-retrieval-unverified"):
        entry(transport=transport, linked_issue_number=ISSUE + 1)
    assert transport.comment_reads == 0


@pytest.mark.parametrize("bad", [
    {"user": {"id": 123, "login": "Blummer92"}},
    {"user": {"id": 32861845, "login": "other"}},
    {"body": "not an issue-start command"},
    {"body": ""},
    {"body": "S" * 20000},
    {"created_at": None, "updated_at": None},
    {"created_at": "2026-12-31T05:00:00Z", "updated_at": "2026-12-31T05:00:01Z"},
])
def test_owner_and_request_grammar_are_mandatory(bad):
    original = request()
    original.update(bad)
    with pytest.raises(ChatWriterEntryBlocked):
        entry(transport=Transport(comments=[original]))


@pytest.mark.parametrize("bad", [
    pull(head=OTHER),
    pull(body="Part of #9999"),
    pull(body=f"Part of #{ISSUE}\nPart of #9999"),
    {**pull(), "draft": False},
])
def test_pr_head_scope_and_draft_requirement_reuse_prewrite_guard(bad):
    with pytest.raises(ChatWriterEntryBlocked):
        entry(transport=Transport(prs=[bad]))


def test_head_change_during_readback_fails_closed():
    with pytest.raises(ChatWriterEntryBlocked, match="prewrite-head-not-current|chat-writer-head-changed"):
        entry(transport=Transport(prs=[pull(), pull(head=OTHER)]))


def test_request_edit_during_readback_fails_closed():
    tampered = request()
    tampered["body"] += " "
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-request-changed"):
        entry(transport=Transport(comments=[request(), request(), tampered]))


def test_no_shortcut_for_incomplete_ckr6_request():
    altered = request(body=COMMAND_PREFIX + '{"issue_number":4281,"operation":"issue-start","repository":"Blummer92/agent-os","task_reference":"Issue #2425"}')
    with pytest.raises(ChatWriterEntryBlocked, match="prewrite-task-mismatch"):
        entry(transport=Transport(comments=[altered]))


def test_missing_github_source_gives_bounded_reason_without_secrets():
    class Failed:
        def read_pull(self, number):
            raise RuntimeError("private-token-do-not-print")
    with pytest.raises(ChatWriterEntryBlocked, match="^chat-writer-readback-unavailable$") as found:
        entry(transport=Failed())
    assert "private-token" not in str(found.value)
