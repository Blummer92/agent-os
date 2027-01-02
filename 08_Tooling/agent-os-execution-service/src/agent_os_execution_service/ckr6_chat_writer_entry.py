"""One chat-agent entry to the existing GitHub CKR6 protected-writer route.

The four named agents are *calling surfaces*, not coding providers. This
module prepares the existing owner-comment selector after readback. It never
claims a Scheduler lease, starts a provider, publishes, or grants authority.
The main-owned Actions prewrite and protected Scheduler host decide those
steps independently after the comment is posted.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from typing import Any

from .ckr6_actions_prewrite import (
    _COMMAND, GITHUB_REPOSITORY,
    PrewriteBlocked,
    _pr_binding,
    _request_scope,
)
from .ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID

CALLING_AGENTS = frozenset({"chatgpt", "claude", "instinct", "muse"})
_SCHEMA = "agent-os.chat-writer-entry.v1"
_MAX_COMMENT_BYTES = 16 * 1024


class ChatWriterEntryBlocked(ValueError):
    """Non-secret explanation; no selector was issued."""


@dataclass(frozen=True, slots=True)
class ChatWriterEntry:
    """Non-authorizing selector for the existing GitHub prewrite workflow."""

    schema: str
    calling_agent: str
    repository: str
    pr_number: int
    linked_issue_number: int
    head_sha: str
    request_comment_id: int
    task_digest: str
    selector_comment: str
    next_step: str = "post-owner-comment-on-pr"
    execution_authorized: bool = False
    worker_executed: bool = False
    publication_authorized: bool = False
    merge_authorized: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def prepare_chat_writer_entry(
    *, calling_agent: str, pr_number: int, linked_issue_number: int,
    head_sha: str, request_comment_id: int, transport: Any,
    repair_attempt_id: str | None = None,
) -> ChatWriterEntry:
    """Build a selector from *live* GitHub reads, without gaining authority.

    ``transport`` must be a host-injected authenticated GitHub reader. The
    eventual Actions job re-fetches its own copies and verifies independent
    producer, owner, head and Scheduler evidence. A fake/custom transport is
    not a way to authorize execution.
    """
    if type(calling_agent) is not str or calling_agent not in CALLING_AGENTS:
        raise ChatWriterEntryBlocked("chat-writer-agent-unsupported")
    if (any(type(value) is not int or value < 1 for value in
            (pr_number, linked_issue_number, request_comment_id))
            or type(head_sha) is not str or len(head_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in head_sha)):
        raise ChatWriterEntryBlocked("chat-writer-identity-invalid")

    try:
        issue, branch = _pr_binding(transport.read_pull(pr_number), pr_number, head_sha)
        if issue != linked_issue_number:
            raise ChatWriterEntryBlocked("chat-writer-issue-mismatch")
        request = transport.read_comment(request_comment_id)
        if type(request) is not dict:
            raise ChatWriterEntryBlocked("chat-writer-request-unavailable")
        author = request.get("user")
        if (type(author) is not dict
                or author.get("id") != DEFAULT_ALLOWED_ACTOR_ID
                or author.get("login") != DEFAULT_ALLOWED_ACTOR):
            raise ChatWriterEntryBlocked("chat-writer-request-owner-invalid")
        if (type(request.get("created_at")) is not str
                or not request["created_at"]
                or request.get("updated_at") != request["created_at"]):
            raise ChatWriterEntryBlocked("chat-writer-request-timestamp-invalid")
        body = request.get("body")
        if (type(body) is not str or not body
                or len(body.encode("utf-8")) > _MAX_COMMENT_BYTES):
            raise ChatWriterEntryBlocked("chat-writer-request-invalid")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        # Reuse the exact prewrite command's request parser, issue/head check,
        # owner check and comment readback; no alternate CKR6 interpreter.
        _request_scope(
            transport, pr=pr_number, head=head_sha, issue=linked_issue_number,
            request_id=request_comment_id, task_hash=digest,
            selector_at=request.get("created_at", ""),
            **({"expected_attempt_id": repair_attempt_id} if repair_attempt_id else {}),
        )
        # A moved head or changed owner request cannot produce an apparently
        # current selector. The trusted prewrite job still repeats both reads.
        if _pr_binding(transport.read_pull(pr_number), pr_number, head_sha) != (issue, branch):
            raise ChatWriterEntryBlocked("chat-writer-head-changed")
        final = transport.read_comment(request_comment_id)
        if (type(final) is not dict or final.get("body") != body
                or final.get("id") != request_comment_id
                or final.get("created_at") != request.get("created_at")
                or final.get("updated_at") != request.get("updated_at")
                or final.get("user") != author):
            raise ChatWriterEntryBlocked("chat-writer-request-changed")
    except ChatWriterEntryBlocked:
        raise
    except PrewriteBlocked as exc:
        raise ChatWriterEntryBlocked(str(exc)) from None
    except Exception:
        # No credential, private prompt or raw provider exception in output.
        raise ChatWriterEntryBlocked("chat-writer-readback-unavailable") from None

    selector = (
        f"/agent-os begin-coding {head_sha} issue={linked_issue_number} "
        f"request={request_comment_id} task={digest}"
    )
    if repair_attempt_id is not None:
        if type(repair_attempt_id) is not str:
            raise ChatWriterEntryBlocked("chat-writer-identity-invalid")
        selector += f" repair={repair_attempt_id}"
        if _COMMAND.fullmatch(selector) is None:
            raise ChatWriterEntryBlocked("chat-writer-identity-invalid")
    return ChatWriterEntry(
        schema=_SCHEMA, calling_agent=calling_agent, repository=GITHUB_REPOSITORY,
        pr_number=pr_number, linked_issue_number=linked_issue_number,
        head_sha=head_sha, request_comment_id=request_comment_id,
        task_digest=digest, selector_comment=selector,
    )



def prepare_after_retrieval(
    *, calling_agent: str, pr_number: int, linked_issue_number: int,
    head_sha: str, request_comment_id: int, transport: Any,
    verify_retrieval: Any,
) -> ChatWriterEntry:
    """Require a canonical producer result before handing off to coding.

    The host must supply an authenticated canonical CKR6 producer verifier,
    not an assertion from a chat model. This helper does not post comments:
    the existing GitHub owner-comment boundary retains that responsibility.
    """
    if not callable(verify_retrieval):
        raise ChatWriterEntryBlocked("chat-writer-retrieval-verifier-unavailable")
    prepared = prepare_chat_writer_entry(
        calling_agent=calling_agent, pr_number=pr_number,
        linked_issue_number=linked_issue_number, head_sha=head_sha,
        request_comment_id=request_comment_id, transport=transport,
    )
    try:
        result = verify_retrieval(
            pr_number=pr_number, linked_issue_number=linked_issue_number,
            head_sha=head_sha, request_comment_id=request_comment_id,
        )
    except Exception:
        raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified") from None
    if (type(result) is not dict or result.get("verified") is not True
            or result.get("status") not in ("sufficient", "not-needed")
            or result.get("head_sha") != head_sha
            or result.get("request_comment_id") != request_comment_id):
        raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified")
    return prepared

