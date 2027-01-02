"""One chat-agent entry to the existing GitHub CKR6 protected-writer route.

The four named agents are *calling surfaces*, not coding providers. The
shared host entry (:func:`start_chat_coding_task`) composes and posts the
canonical CKR6 ``issue-start`` request itself through the existing composer
and owner-comment boundary, waits for the producer result, proves it with
the canonical :func:`verify_producer`, and only then issues the existing
begin-coding selector together with the digest-bound guidance selection.
No caller-supplied success assertion is accepted anywhere in this module:
a selector requires a :class:`VerifiedRetrieval`, which only the canonical
verification path in this module can construct.

It never claims a Scheduler lease, starts a provider, publishes, or grants
authority. The main-owned Actions prewrite re-verifies producer evidence
independently after the selector comment is posted; that gate, not this
module, is the authority boundary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import InitVar, asdict, dataclass, field
from datetime import datetime, timezone
from time import sleep
from typing import Any, Callable, Mapping, NotRequired, Sequence, TypedDict, Unpack

from .ckr6_actions_prewrite import (
    _COMMAND, GITHUB_REPOSITORY,
    PrewriteBlocked,
    _pr_binding,
    _request_scope,
    default_transport,
)
from .ckr6_github_bridge import (
    COMMAND_PREFIX,
    MAX_HINTS,
    MAX_TEXT,
    ckr6_result_admits_boundary,
    select_ckr6_result_comment,
)
from .ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID
from .ckr6_producer_verification import MAX_AGE, ProducerUnproven, utc_time, verify_producer
from .ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable
from .ckr6_request_composer import ComposeBlocked, compose_request_comment
from .ckr6_task_start import TaskRequestJournal, observe_task_start
from .ckr_guidance_delivery import (
    NO_APPLICABLE_LESSON,
    DeliveryRefused,
    ResolvedGuidance,
    SelectedLesson,
    advisory_context,
    guidance_identity_sha256,
    resolve_guidance,
    selection_from_verified_result,
)
from .lesson_reader_composition import (
    LessonReadUnavailableError,
    bind_connector_lesson_rows,
    bind_selected_lesson_row_reader,
    build_lesson_read_executor,
)

CALLING_AGENTS = frozenset({"chatgpt", "claude", "instinct", "muse"})
_SCHEMA = "agent-os.chat-writer-entry.v2"
_HANDOFF_SCHEMA = "agent-os.chat-coding-handoff.v1"
_MAX_COMMENT_BYTES = 16 * 1024
# GitHub's compare view stops listing files here, so a full list is not proven.
_COMPARE_FILE_LIMIT = 300
_MAX_ROWS_FILE_BYTES = 512 * 1024
# What reached the calling agent. Neither value says a provider consumed the
# text or that the agent applied it.
GUIDANCE_RETURNED = "content-verified-returned-to-caller"
GUIDANCE_NOT_DELIVERED = "selected-content-not-delivered"
_ADMITTING_STATUSES = ("sufficient", "not-needed")
# Construction key: VerifiedRetrieval instances exist only where this module
# ran canonical producer verification. It is passed as an InitVar and stored
# in a non-init field, so dataclasses.replace() cannot carry it into a
# mutated copy and object.__new__() forgeries lack it at selector issuance.
# Importing the private name remains possible for in-process code; that is
# inherent to Python, is not a supported host contract, and gains no
# authority: the prewrite gate re-verifies producer evidence from GitHub
# and refuses a selector whose retrieval never happened (tested).
_VERIFIED_KEY = object()
_JOURNAL_ENV = "AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR"


class ChatWriterEntryBlocked(ValueError):
    """Non-secret explanation; no selector was issued."""


@dataclass(frozen=True, slots=True)
class VerifiedRetrieval:
    """Canonical producer proof bound to one task, agent, and guidance set.

    ``status`` distinguishes a verified lesson selection (``sufficient``,
    non-empty ``guidance``) from a complete-assessment no-match
    (``not-needed``, empty ``guidance``). Neither is coding authorization;
    both only admit the boundary the prewrite gate re-checks.
    """

    calling_agent: str
    pr_number: int
    linked_issue_number: int
    head_sha: str
    request_comment_id: int
    task_digest: str
    status: str
    result_comment_id: int
    guidance: tuple[SelectedLesson, ...]
    verified_at: str
    expires_at: str
    repair_attempt_id: str | None = None
    _construction_key: InitVar[Any] = None
    _key: Any = field(default=None, repr=False, compare=False, init=False)

    def __post_init__(self, _construction_key: Any) -> None:
        if _construction_key is not _VERIFIED_KEY:
            raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified")
        object.__setattr__(self, "_key", _construction_key)
        if self.status not in _ADMITTING_STATUSES:
            raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified")
        if (self.status == "sufficient") != bool(self.guidance):
            raise ChatWriterEntryBlocked("chat-writer-guidance-incoherent")

    @property
    def guidance_digest(self) -> str:
        rows = [asdict(item) for item in self.guidance]
        return hashlib.sha256(
            json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class _NonAuthorizingResult:
    """Shared tail of every result this entry returns.

    Neither result grants authority: the four authorization flags are
    always ``False`` and ``next_step`` only names the owner's next manual
    step. Defined once so the selector and the handoff cannot drift.
    """

    next_step: str = ""
    execution_authorized: bool = False
    worker_executed: bool = False
    publication_authorized: bool = False
    merge_authorized: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatWriterEntry(_NonAuthorizingResult):
    """Non-authorizing selector plus its verified retrieval binding."""

    schema: str
    calling_agent: str
    repository: str
    pr_number: int
    linked_issue_number: int
    head_sha: str
    request_comment_id: int
    task_digest: str
    selector_comment: str
    retrieval_status: str = ""
    result_comment_id: int | None = None
    guidance: tuple[SelectedLesson, ...] = ()
    guidance_digest: str = ""
    verified_at: str = ""
    expires_at: str = ""
    next_step: str = "post-owner-comment-on-pr"


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatCodingHandoff(_NonAuthorizingResult):
    """What a chat host gets back before implementation begins.

    ``state`` is ``ready`` only when canonical retrieval was verified, a
    selector issued, and every selected lesson's verified text is in
    ``guidance_context`` (or the complete search selected none).
    ``guidance-required`` means lessons were selected but their text never
    reached this caller: read them and resume before editing. ``pending``
    means the request is posted and the producer result has not been proven
    yet (resume with ``request_comment_id``, never repost).
    ``guidance_delivery`` records only what this entry returned to the
    caller, never provider receipt or application.
    """

    schema: str
    state: str
    calling_agent: str
    repository: str
    pr_number: int
    linked_issue_number: int
    head_sha: str
    request_comment_id: int | None
    retrieval_status: str | None = None
    entry: ChatWriterEntry | None = None
    guidance: tuple[SelectedLesson, ...] = ()
    resolved_guidance: tuple[ResolvedGuidance, ...] = ()
    guidance_delivery: str | None = None
    guidance_context: str = ""
    context_sha256: str = ""
    guidance_identity_sha256: str = ""


def _delivery(
    selected: tuple[SelectedLesson, ...],
    resolved: tuple[ResolvedGuidance, ...],
) -> dict[str, str]:
    """Handoff fields stating exactly what reached the caller."""
    if not selected:
        return {"state": "ready", "guidance_delivery": NO_APPLICABLE_LESSON}
    if not resolved:
        return {"state": "guidance-required",
                "guidance_delivery": GUIDANCE_NOT_DELIVERED}
    context = advisory_context(resolved)
    return {
        "state": "ready",
        "guidance_delivery": GUIDANCE_RETURNED,
        "guidance_context": context,
        "context_sha256": hashlib.sha256(context.encode("utf-8")).hexdigest(),
        "guidance_identity_sha256": guidance_identity_sha256(
            [(g.lesson_id, g.source_revision, g.digest) for g in resolved]),
    }


def _validate_identity(calling_agent: object, pr_number: object,
                       linked_issue_number: object, head_sha: object,
                       request_comment_id: object = 1) -> None:
    if type(calling_agent) is not str or calling_agent not in CALLING_AGENTS:
        raise ChatWriterEntryBlocked("chat-writer-agent-unsupported")
    if (any(type(value) is not int or value < 1 for value in
            (pr_number, linked_issue_number, request_comment_id))
            or type(head_sha) is not str or len(head_sha) != 40
            or any(ch not in "0123456789abcdef" for ch in head_sha)):
        raise ChatWriterEntryBlocked("chat-writer-identity-invalid")


def _reader_for(transport: Any, reader: Any) -> Any:
    if reader is not None:
        return reader
    gate_reader = getattr(transport, "gate_reader", None)
    if callable(gate_reader):
        return gate_reader()
    raise ChatWriterEntryBlocked("chat-writer-reader-unavailable")


def _read_request(transport: Any, request_comment_id: int) -> tuple[dict, str, str]:
    """Owner-authored immutable request comment; returns record/body/digest."""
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
    return request, body, hashlib.sha256(body.encode("utf-8")).hexdigest()


class _RetrievalCall(TypedDict):
    """The one call shape shared by verification and selector issuance."""

    calling_agent: str
    pr_number: int
    linked_issue_number: int
    head_sha: str
    request_comment_id: int
    transport: Any
    reader: NotRequired[Any]
    repair_attempt_id: NotRequired[str | None]
    now: NotRequired[datetime | None]


def _retrieval_args(call: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a retrieval call exactly as the explicit signature did."""
    required = ("calling_agent", "pr_number", "linked_issue_number",
                "head_sha", "request_comment_id", "transport")
    optional = ("reader", "repair_attempt_id", "now")
    unknown = sorted(set(call) - set(required) - set(optional))
    missing = [name for name in required if name not in call]
    if unknown or missing:
        raise TypeError(
            f"retrieval call missing={missing} unexpected={unknown}")
    return {**{name: None for name in optional}, **call}


@contextmanager
def _entry_errors(unavailable: str, *, compose: bool = False,
                  producer: bool = False,
                  delivery: bool = False) -> Iterator[None]:
    """Translate boundary failures to bounded entry refusals, once.

    ``PrewriteBlocked`` reasons always pass through; compose/producer/
    delivery reasons pass through only where the caller opts in, exactly
    as the per-site ``except`` ladders did. Everything else collapses to
    the caller's ``unavailable`` reason with no raw detail.
    """
    try:
        yield
    except ChatWriterEntryBlocked:
        raise
    except ComposeBlocked as exc:
        if not compose:
            raise ChatWriterEntryBlocked(unavailable) from None
        raise ChatWriterEntryBlocked(f"chat-writer-request-{exc}") from None
    except PrewriteBlocked as exc:
        raise ChatWriterEntryBlocked(str(exc)) from None
    except ProducerUnproven as exc:
        if not producer:
            raise ChatWriterEntryBlocked(unavailable) from None
        raise ChatWriterEntryBlocked(str(exc)) from None
    except DeliveryRefused as exc:
        if not delivery:
            raise ChatWriterEntryBlocked(unavailable) from None
        raise ChatWriterEntryBlocked(
            f"chat-writer-guidance-{exc.reason}") from None
    except Exception:
        raise ChatWriterEntryBlocked(unavailable) from None


def _bound_request(call: Mapping[str, Any]) -> tuple[int, str, dict, str, str]:
    """Live PR/issue/head binding plus the owner request, read once."""
    issue, branch = _pr_binding(
        call["transport"].read_pull(call["pr_number"]),
        call["pr_number"], call["head_sha"])
    if issue != call["linked_issue_number"]:
        raise ChatWriterEntryBlocked("chat-writer-issue-mismatch")
    request, body, digest = _read_request(
        call["transport"], call["request_comment_id"])
    return issue, branch, request, body, digest


def _assert_unchanged(transport: Any, *, pr_number: int, head_sha: str,
                      request_comment_id: int, binding: tuple[int, str],
                      request: Mapping[str, Any], body: str) -> None:
    """Refuse if the head or request moved during a proof."""
    if _pr_binding(transport.read_pull(pr_number), pr_number, head_sha) != binding:
        raise ChatWriterEntryBlocked("chat-writer-head-changed")
    final, final_body, _ = _read_request(transport, request_comment_id)
    if final_body != body or final.get("created_at") != request.get("created_at"):
        raise ChatWriterEntryBlocked("chat-writer-request-changed")


def verify_retrieval_canonical(
    **call: Unpack[_RetrievalCall],
) -> VerifiedRetrieval:
    """Prove the producer result for an existing request; never trust a caller.

    Reuses the canonical request parser/scope check and ``verify_producer``
    (freshness, completed canonical-run provenance, exactly-one result), then
    binds the selected payload's status and guidance digests to this exact
    PR, issue, head, request, task digest, and calling agent. Head and
    request are re-read after verification so a move during proof refuses.
    """
    args = _retrieval_args(call)
    calling_agent, pr_number = args["calling_agent"], args["pr_number"]
    linked_issue_number, head_sha = args["linked_issue_number"], args["head_sha"]
    request_comment_id, transport = args["request_comment_id"], args["transport"]
    reader, repair_attempt_id, now = (
        args["reader"], args["repair_attempt_id"], args["now"])
    _validate_identity(calling_agent, pr_number, linked_issue_number,
                       head_sha, request_comment_id)
    if repair_attempt_id is not None and type(repair_attempt_id) is not str:
        raise ChatWriterEntryBlocked("chat-writer-identity-invalid")
    moment = now or datetime.now(timezone.utc)
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise ChatWriterEntryBlocked("chat-writer-time-invalid")
    operation = "failed-repair" if repair_attempt_id else "issue-start"
    with _entry_errors("chat-writer-retrieval-unavailable",
                       producer=True, delivery=True):
        issue, branch, request, body, digest = _bound_request(args)
        thread, kind, request_at, scoped_body = _request_scope(
            transport, pr=pr_number, head=head_sha, issue=linked_issue_number,
            request_id=request_comment_id, task_hash=digest,
            selector_at=moment.isoformat(),
            **({"expected_attempt_id": repair_attempt_id} if repair_attempt_id else {}),
        )
        if scoped_body != body:
            raise ChatWriterEntryBlocked("chat-writer-request-changed")
        proof_reader = _reader_for(transport, reader)
        result_comment_id = verify_producer(
            transport, proof_reader, thread=thread, kind=kind,
            request_id=request_comment_id, request_created=request_at,
            request_body=body, selector_created=moment.isoformat(),
            now=moment, expected_operation=operation,
            expected_attempt_id=repair_attempt_id,
        )
        payload = select_ckr6_result_comment(
            proof_reader.read_issue_comments(GITHUB_REPOSITORY, thread),
            expected_request_comment_id=request_comment_id,
            expected_request_created_at=request_at,
            expected_issue_number=thread,
            expected_repository=GITHUB_REPOSITORY,
            expected_operation=operation,
            expected_attempt_id=repair_attempt_id,
            expected_target_kind=kind,
        )
        if (payload.get("request_comment_id") != request_comment_id
                or payload.get("issue_number") != thread
                or payload.get("operation") != operation
                or not ckr6_result_admits_boundary(payload)):
            raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified")
        status = payload.get("status")
        guidance: tuple[SelectedLesson, ...] = ()
        if status == "sufficient":
            guidance = selection_from_verified_result(payload)
        # A head or request that moved during the (paginated) proof cannot
        # produce an apparently current handoff.
        _assert_unchanged(
            transport, pr_number=pr_number, head_sha=head_sha,
            request_comment_id=request_comment_id, binding=(issue, branch),
            request=request, body=body)
    return VerifiedRetrieval(
        calling_agent=calling_agent, pr_number=pr_number,
        linked_issue_number=linked_issue_number, head_sha=head_sha,
        request_comment_id=request_comment_id, task_digest=digest,
        status=str(status), result_comment_id=result_comment_id,
        guidance=guidance, verified_at=moment.isoformat(),
        expires_at=(utc_time(request_at) + MAX_AGE).isoformat(),
        repair_attempt_id=repair_attempt_id, _construction_key=_VERIFIED_KEY,
    )


def prepare_chat_writer_entry(
    *, calling_agent: str, pr_number: int, linked_issue_number: int,
    head_sha: str, request_comment_id: int, transport: Any,
    verified: VerifiedRetrieval,
    repair_attempt_id: str | None = None,
    now: datetime | None = None,
) -> ChatWriterEntry:
    """Issue the selector only against canonical verified retrieval.

    ``verified`` must be the :class:`VerifiedRetrieval` this module produced
    for exactly this agent/PR/issue/head/request (and repair attempt); a
    dict, boolean, or another task's proof refuses. Live GitHub reads are
    repeated here, and the main-owned prewrite repeats them again.
    """
    _validate_identity(calling_agent, pr_number, linked_issue_number,
                       head_sha, request_comment_id)
    if type(verified) is not VerifiedRetrieval or (
        getattr(verified, "_key", None) is not _VERIFIED_KEY
        or
        verified.calling_agent != calling_agent
        or verified.pr_number != pr_number
        or verified.linked_issue_number != linked_issue_number
        or verified.head_sha != head_sha
        or verified.request_comment_id != request_comment_id
        or verified.repair_attempt_id != repair_attempt_id
    ):
        raise ChatWriterEntryBlocked("chat-writer-retrieval-unverified")
    moment = now or datetime.now(timezone.utc)
    if moment > utc_time(verified.expires_at):
        raise ChatWriterEntryBlocked("chat-writer-retrieval-stale")

    with _entry_errors("chat-writer-readback-unavailable"):
        issue, branch, request, body, digest = _bound_request({
            "transport": transport, "pr_number": pr_number,
            "linked_issue_number": linked_issue_number, "head_sha": head_sha,
            "request_comment_id": request_comment_id})
        if digest != verified.task_digest:
            raise ChatWriterEntryBlocked("prewrite-task-mismatch")
        _request_scope(
            transport, pr=pr_number, head=head_sha, issue=linked_issue_number,
            request_id=request_comment_id, task_hash=digest,
            selector_at=request.get("created_at", ""),
            **({"expected_attempt_id": repair_attempt_id} if repair_attempt_id else {}),
        )
        _assert_unchanged(
            transport, pr_number=pr_number, head_sha=head_sha,
            request_comment_id=request_comment_id, binding=(issue, branch),
            request=request, body=body)

    selector = (
        f"/agent-os begin-coding {head_sha} issue={linked_issue_number} "
        f"request={request_comment_id} task={digest}"
    )
    if repair_attempt_id is not None:
        selector += f" repair={repair_attempt_id}"
        if _COMMAND.fullmatch(selector) is None:
            raise ChatWriterEntryBlocked("chat-writer-identity-invalid")
    return ChatWriterEntry(
        schema=_SCHEMA, calling_agent=calling_agent, repository=GITHUB_REPOSITORY,
        pr_number=pr_number, linked_issue_number=linked_issue_number,
        head_sha=head_sha, request_comment_id=request_comment_id,
        task_digest=digest, selector_comment=selector,
        retrieval_status=verified.status,
        result_comment_id=verified.result_comment_id,
        guidance=verified.guidance,
        guidance_digest=verified.guidance_digest,
        verified_at=verified.verified_at,
        expires_at=verified.expires_at,
        next_step=("post-owner-comment-on-pr-and-consume-guidance"
                   if verified.status == "sufficient"
                   else "post-owner-comment-on-pr-no-guidance-complete-assessment"),
    )


def prepare_after_retrieval(
    **call: Unpack[_RetrievalCall],
) -> ChatWriterEntry:
    """Verify canonical retrieval for an existing request, then select.

    There is deliberately no verifier parameter: the canonical
    ``verify_producer`` path is the only proof this entry accepts.
    """
    args = _retrieval_args(call)
    verified = verify_retrieval_canonical(**args)
    return prepare_chat_writer_entry(
        calling_agent=args["calling_agent"], pr_number=args["pr_number"],
        linked_issue_number=args["linked_issue_number"],
        head_sha=args["head_sha"],
        request_comment_id=args["request_comment_id"],
        transport=args["transport"], verified=verified,
        repair_attempt_id=args["repair_attempt_id"], now=args["now"],
    )


def _changed_paths(transport: Any, pr_number: int, head_sha: str) -> list[str]:
    """The PR's changed files at this head, as lesson-matching path hints.

    Without a path or keyword the matcher has no signal and selects nothing.
    Advisory relevance only: a truncated or unusable listing adds nothing.
    """
    base = transport.read_pull(pr_number).get("base")
    base_sha = base.get("sha") if isinstance(base, Mapping) else None
    if type(base_sha) is not str:
        return []
    comparison = transport.read_base_comparison(base_sha, head_sha)
    files = comparison.get("files") if isinstance(comparison, Mapping) else None
    if type(files) is not list or len(files) >= _COMPARE_FILE_LIMIT:
        return []
    names = [item.get("filename") for item in files if isinstance(item, Mapping)]
    return sorted(
        name for name in names
        if type(name) is str and 0 < len(name) <= MAX_TEXT
    )[:MAX_HINTS]


def _posted_path_hints(transport: Any, comment_id: int) -> object:
    """The path hints an already-posted request carried, or None.

    Only this one advisory field is borrowed; the readback still compares the
    whole recomposed request against the stored comment.
    """
    body = transport.read_comment(comment_id).get("body")
    if type(body) is not str or not body.startswith(COMMAND_PREFIX):
        return None
    try:
        posted, _end = json.JSONDecoder().raw_decode(body[len(COMMAND_PREFIX):])
    except (ValueError, RecursionError):
        return None
    return posted.get("target_path_hints") if type(posted) is dict else None


def _with_path_hints(
    payload: dict[str, object], *, transport: Any, pr_number: int,
    head_sha: str, linked_issue_number: int, posted_id: int | None,
) -> None:
    """Add the request's path hints in place; never fail a request over them.

    A request already posted keeps the hints it was posted with, however the
    live file listing has changed since. A new request gets the changed files
    when they can be listed and still compose into a valid command.
    """
    if posted_id is not None:
        with _entry_errors("chat-writer-readback-unavailable", compose=True):
            hints = _posted_path_hints(transport, posted_id)
    else:
        try:
            hints = _changed_paths(transport, pr_number, head_sha)
        except Exception:  # noqa: BLE001 - advisory relevance only
            return
    if not hints:
        return
    try:
        compose_request_comment(
            {**payload, "target_path_hints": hints}, pr_number=pr_number,
            head_sha=head_sha, linked_issue_number=linked_issue_number)
    except ComposeBlocked:
        return
    payload["target_path_hints"] = hints


class _CallerKeyedJournal:
    """Journal identity from the caller's inputs, not from derived path hints."""

    def __init__(self, journal: TaskRequestJournal, key_body: str) -> None:
        self._journal, self._key_body = journal, key_body

    def claim(self, issue: int, body: str) -> int | None:
        return self._journal.claim(issue, self._key_body)

    def record(self, issue: int, body: str, comment_id: int) -> None:
        self._journal.record(issue, self._key_body, comment_id)


def start_chat_coding_task(
    *, calling_agent: str, pr_number: int, linked_issue_number: int,
    head_sha: str, task_summary: str, transport: Any,
    reader: Any = None,
    hints: Mapping[str, Sequence[str]] | None = None,
    request_journal: TaskRequestJournal | None = None,
    resume_request_comment_id: int | None = None,
    fetch_guidance_rows: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
    now: Callable[[], datetime] | None = None,
    wait: Callable[[float], None] = sleep,
    max_polls: int = 12, poll_spacing_seconds: int = 30,
    deadline_seconds: int = 360,
) -> ChatCodingHandoff:
    """Shared host entry: automatic retrieval, then verified handoff.

    On a supported coding task this composes the canonical ``issue-start``
    request (existing composer, PR/head bound in the task reference), posts
    it as the owner comment on the linked issue through the host transport,
    polls the existing producer via ``observe_task_start`` (journal-claimed,
    so a replay resumes the same request instead of reposting), proves the
    result with ``verify_producer``, and returns the selector plus the
    digest-bound guidance selection. ``task_summary`` must not itself name a
    PR or head; the composer refuses ambiguous references. Repair attempts
    are explicitly excluded here: the hosted auto-repair route owns
    ``failed-repair`` and enters through :func:`prepare_after_retrieval`.
    Library callers that pass neither ``request_journal`` nor
    ``resume_request_comment_id`` own replay themselves and may repost;
    the CLI always supplies a durable journal (see :func:`main`).
    """
    _validate_identity(calling_agent, pr_number, linked_issue_number, head_sha)
    if type(task_summary) is not str or not task_summary.strip():
        raise ChatWriterEntryBlocked("chat-writer-task-invalid")
    moment = now or (lambda: datetime.now(timezone.utc))
    payload: dict[str, object] = {
        "operation": "issue-start",
        "repository": GITHUB_REPOSITORY,
        "issue_number": linked_issue_number,
        "task_reference": (
            f"PR #{pr_number} exact head {head_sha} coding task. "
            f"{task_summary.strip()}"
        ),
        "specialized_knowledge_required": True,
    }
    for name, values in (hints or {}).items():
        if type(values) is str or not isinstance(values, Sequence):
            raise ChatWriterEntryBlocked("chat-writer-hints-invalid")
        payload[name] = list(values)
    with _entry_errors("chat-writer-readback-unavailable", compose=True):
        # Validate the exact PR/head/issue binding before any write; the
        # task-start observer recomposes the identical body deterministically.
        key_body = compose_request_comment(
            payload, pr_number=pr_number, head_sha=head_sha,
            linked_issue_number=linked_issue_number,
        )
        issue, _branch = _pr_binding(
            transport.read_pull(pr_number), pr_number, head_sha)
        if issue != linked_issue_number:
            raise ChatWriterEntryBlocked("chat-writer-issue-mismatch")
    if "target_path_hints" not in payload:
        posted_id = resume_request_comment_id
        lookup = getattr(request_journal, "recorded_id", None)
        if posted_id is None and lookup is not None:
            with _entry_errors("chat-writer-request-state-unavailable"):
                posted_id = lookup(linked_issue_number, key_body)
        _with_path_hints(
            payload, transport=transport, pr_number=pr_number,
            head_sha=head_sha, linked_issue_number=linked_issue_number,
            posted_id=posted_id)
        if request_journal is not None:
            request_journal = _CallerKeyedJournal(request_journal, key_body)

    proof_reader = _reader_for(transport, reader)

    def producer_ready(request_id: int, request_created: str,
                       request_body: str, _result: Mapping[str, object]) -> bool:
        # Poll until the canonical run attestation exists; an unproven
        # producer is "not ready", never an admission.
        try:
            verify_producer(
                transport, proof_reader, thread=linked_issue_number,
                kind="issue", request_id=request_id,
                request_created=request_created, request_body=request_body,
                selector_created=moment().isoformat(), now=moment(),
            )
        except ProducerUnproven:
            return False
        return True

    observation = observe_task_start(
        enabled=True,
        verified_linked_issues=(linked_issue_number,),
        request=payload,
        read_issue=transport.read_issue,
        post_comment=transport.post_comment,
        read_comment=transport.read_comment,
        read_comment_page=transport.read_comment_page,
        resume_request_comment_id=resume_request_comment_id,
        producer_ready=producer_ready,
        request_journal=request_journal,
        wait=wait, max_polls=max_polls,
        poll_spacing_seconds=poll_spacing_seconds,
        deadline_seconds=deadline_seconds,
    )
    request_id = observation.request_comment_id
    if observation.reason != "result-consumed":
        if request_id is None or observation.reason not in (
                "result-pending", "result-timeout", "result-read-unavailable",
                "result-snapshot-incomplete", "result-clock-unavailable"):
            # Uncertain or unattempted write: never silently repost.
            raise ChatWriterEntryBlocked(f"chat-writer-{observation.reason}")
        return ChatCodingHandoff(
            schema=_HANDOFF_SCHEMA, state="pending",
            calling_agent=calling_agent, repository=GITHUB_REPOSITORY,
            pr_number=pr_number, linked_issue_number=linked_issue_number,
            head_sha=head_sha, request_comment_id=request_id,
            next_step="resume-with-request-comment-id-do-not-repost",
        )
    result = observation.result or {}
    status = result.get("status")
    if status not in _ADMITTING_STATUSES or not ckr6_result_admits_boundary(result):
        bounded = status if type(status) is str and status.isascii() \
            and len(status) <= 32 else "malformed"
        raise ChatWriterEntryBlocked(f"chat-writer-retrieval-{bounded}")
    assert request_id is not None
    entry = prepare_after_retrieval(
        calling_agent=calling_agent, pr_number=pr_number,
        linked_issue_number=linked_issue_number, head_sha=head_sha,
        request_comment_id=request_id, transport=transport,
        reader=proof_reader, now=moment(),
    )
    resolved: tuple[ResolvedGuidance, ...] = ()
    if entry.guidance and fetch_guidance_rows is not None:
        with _entry_errors("chat-writer-guidance-reader-unavailable",
                           delivery=True):
            resolved = resolve_guidance(entry.guidance, fetch_guidance_rows)
    delivery = _delivery(entry.guidance, resolved)
    return ChatCodingHandoff(
        schema=_HANDOFF_SCHEMA,
        calling_agent=calling_agent, repository=GITHUB_REPOSITORY,
        pr_number=pr_number, linked_issue_number=linked_issue_number,
        head_sha=head_sha, request_comment_id=request_id,
        retrieval_status=entry.retrieval_status, entry=entry,
        guidance=entry.guidance, resolved_guidance=resolved,
        next_step=(entry.next_step if delivery["state"] == "ready"
                   else "read-selected-lessons-then-resume-with-guidance"),
        **delivery,
    )


def _cli_guidance_rows(
    path: str | None,
) -> Callable[[str], Sequence[Mapping[str, Any]]] | None:
    """The caller's connector rows file, else the configured canonical reader."""
    if path is not None:
        with open(path, "rb") as stream:
            data = stream.read(_MAX_ROWS_FILE_BYTES + 1)
        if len(data) > _MAX_ROWS_FILE_BYTES:
            raise LessonReadUnavailableError("connector-rows-invalid")
        return bind_connector_lesson_rows(json.loads(data))
    if not os.environ.get("NOTION_TOKEN"):
        return None
    executor = build_lesson_read_executor()
    return None if executor is None else bind_selected_lesson_row_reader(executor)


def _cli_journal(directory: str | None) -> FileTaskRequestJournal:
    """Durable CLI request journal: flag, then env, then XDG state dir.

    Reuses the trusted-host ``FileTaskRequestJournal`` (atomic claim/record,
    0700 directory, entries keyed by issue + exact request body), so a
    replayed CLI invocation resumes the recorded request instead of
    reposting and re-triggering the producer.
    """
    chosen = directory or os.environ.get(_JOURNAL_ENV) or ""
    if not chosen:
        state = os.environ.get("XDG_STATE_HOME")
        if not state or not os.path.isabs(state):
            home = os.environ.get("HOME")
            if not home or not os.path.isabs(home):
                raise JournalUnavailable("journal-dir-unavailable")
            state = os.path.join(home, ".local", "state")
        chosen = os.path.join(state, "agent-os", "ckr6-chat-entry-journal")
    if not os.path.isabs(chosen):
        raise JournalUnavailable("journal-dir-unavailable")
    return FileTaskRequestJournal(chosen, task_id="chat-writer-entry")


def main(argv: Sequence[str] | None = None) -> int:
    """Guarded CLI host entry (``agent-os-ckr6-chat-entry``).

    Posts a real owner request comment, so it refuses unless
    ``--confirm-pr`` repeats the PR number. The owner token comes from the
    existing transport environment source; no credential is printed. Output
    is the JSON handoff. When lessons are selected, their verified text is in
    ``guidance_context`` for the calling agent to read before editing (from
    ``--guidance-rows-file`` or the configured Notion reader); do not copy it
    into GitHub. Exit codes: 0 ready, 1 blocked, 2 pending, 3 selected
    lesson text still required.
    Unless resuming by request ID, a durable request journal (see
    :func:`_cli_journal`) makes replay idempotent: a second invocation for
    the same task resumes the recorded request and never reposts. An
    untrusted or unavailable journal blocks before any transport use.
    """
    parser = argparse.ArgumentParser(prog="agent-os-ckr6-chat-entry")
    parser.add_argument("--calling-agent", required=True,
                        choices=sorted(CALLING_AGENTS))
    parser.add_argument("--pr-number", type=int, required=True)
    parser.add_argument("--confirm-pr", type=int)
    parser.add_argument("--linked-issue-number", type=int, required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--task-summary", required=True)
    parser.add_argument("--capability-keyword", action="append",
                        help="Short phrase for the work, e.g. 'hosted writer execution "
                             "verification'. Repeatable; lesson selection matches on these.")
    parser.add_argument("--target-path", action="append",
                        help="File the task will change. Repeatable; defaults to the "
                             "PR's changed files.")
    parser.add_argument("--resume-request-comment-id", type=int)
    parser.add_argument("--request-journal-dir",
                        help="durable request journal directory "
                             f"(default: ${_JOURNAL_ENV} or XDG state dir)")
    parser.add_argument("--guidance-rows-file",
                        help="lesson rows read through the caller's Notion "
                             "connector (query result JSON)")
    args = parser.parse_args(argv)
    if args.confirm_pr != args.pr_number:
        print(json.dumps({"state": "blocked",
                          "reason": "confirm-pr-mismatch"}, sort_keys=True))
        return 1
    try:
        fetch_rows = _cli_guidance_rows(args.guidance_rows_file)
    except (OSError, ValueError, RecursionError, LessonReadUnavailableError):
        print(json.dumps({"state": "blocked",
                          "reason": "chat-writer-guidance-rows-invalid"},
                         sort_keys=True))
        return 1
    journal = None
    if args.resume_request_comment_id is None:
        try:
            journal = _cli_journal(args.request_journal_dir)
        except (JournalUnavailable, ValueError):
            print(json.dumps({"state": "blocked",
                              "reason": "chat-writer-journal-unavailable"},
                             sort_keys=True))
            return 1
    try:
        handoff = start_chat_coding_task(
            calling_agent=args.calling_agent, pr_number=args.pr_number,
            linked_issue_number=args.linked_issue_number,
            head_sha=args.head_sha, task_summary=args.task_summary,
            transport=default_transport(),
            request_journal=journal,
            resume_request_comment_id=args.resume_request_comment_id,
            fetch_guidance_rows=fetch_rows,
            hints={name: values for name, values in (
                ("capability_keywords", args.capability_keyword),
                ("target_path_hints", args.target_path)) if values},
        )
    except ChatWriterEntryBlocked as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)},
                         sort_keys=True))
        return 1
    result = handoff.to_dict()
    # ``guidance_context`` is the escaped rendering; never print raw fields too.
    result.pop("resolved_guidance")
    print(json.dumps(result, sort_keys=True))
    return {"ready": 0, "guidance-required": 3}.get(handoff.state, 2)


if __name__ == "__main__":
    sys.exit(main())
