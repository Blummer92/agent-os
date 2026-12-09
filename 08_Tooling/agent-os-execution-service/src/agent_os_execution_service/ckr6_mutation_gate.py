"""CKR6 mutation-boundary gate: landing-only enforcement (#2425 follow-up).

A required-lane CI check that refuses to let governed work land without a
trusted CKR6 admission bound to the exact work attempt under test. This
enforces the LANDING boundary only: it cannot and does not try to govern
what a host does inside a chat before work is proposed for landing (no
pre-work hook is proven to exist in the current GitHub-connector path; the
overlay itself states "Procedure, not mechanical enforcement").

The gate performs its OWN trusted reads through a completeness-checked,
repo-scoped read path (``github.token`` in Actions, the binding pattern
shipped by #3963 for the refinement read step) and consumes results only
through the R07-hardened consumer (``select_ckr6_result_comment`` /
``ckr6_result_admits_boundary``). Nothing the host pastes is trusted: every
request and result is re-validated from the GitHub record.

Semantics (fail closed):
- Boundary operations are ``issue-start`` and ``failed-repair``. Learning
  operations (``lesson-candidate`` / ``lesson-refinement``) never decide the
  gate.
- A trusted request is an owner-authored, UNEDITED comment record (record
  ``updated_at`` must equal ``created_at``; a missing ``updated_at`` is not
  trusted) from the owner's exact numeric account id (login alone is not
  identity: an account rename could reuse it), whose body is a canonical
  CKR6 command envelope parsed by the ingress's own parser, whose envelope
  repository and issue number match the thread it was posted on.
- Producer result records are held to the SAME unedited proof by the shared
  R07 consumer (``select_ckr6_result_comment``): a producer record whose
  ``updated_at`` is missing or differs from ``created_at`` is not evidence
  and is excluded before result selection and ambiguity counting.
- For a gated PR, consider only owner requests addressed to that exact PR:
  the parent issue's task_reference must name one matching PR number, while a
  request on the PR's own thread inherits its target from the trusted thread.
  Unrelated parent-issue requests cannot supersede another PR. Among requests
  for the SAME PR, the newest trusted request still decides: an older admission
  cannot rescue a newer unanswered, ambiguous, invalid, or blocked request.
- Work-attempt binding: when a PR is gated, the newest trusted request must
  (a) name the gated head's exact 40-hex SHA in its ``task_reference``
  (``ckr6-request-head-unbound`` otherwise) and (b) postdate the
  first server-created GitHub Actions observation of the exact current PR
  branch/head (not the lossy repository Events activity feed). This
  timestamp is proof of when GitHub observed the content, NOT an assertion
  of the actual push time. A changed SHA invalidates admission; an older
  or unrelated request cannot cover this head. Missing or malformed run
  evidence still fails closed as ``ckr6-head-proposal-unproven``.
  Remediation: post a fresh trusted request naming the full current head SHA,
  obtain an admitted CKR6 result and verify a new gate evaluation.
- The newest request's result is selected from the SAME thread's records
  with exact request binding (``request_comment_id``, request
  ``created_at``, operation, and for failed-repair the envelope's exact
  ``attempt_id``). The boundary is admitted only when
  ``ckr6_result_admits_boundary`` accepts the consumed payload. A valid
  blocked result (``insufficient`` / ``manual-review`` / bounded
  infrastructure fallback) is STOP evidence, never an admission.
- Comment reads paginate to exhaustion with a bounded page count; a thread
  too deep to read completely fails closed (``ckr6-read-unavailable``)
  rather than deciding on a truncated, oldest-first page.

Documented residuals (explicit, not silently accepted):
- A request on the linked issue must name one PR and one exact head;
  sharing a head SHA cannot transfer admission to a different PR. Requests
  on a PR thread are also checked against contradictory explicit PR identities.
- Naming the head in ``task_reference`` free text is the gate-local
  convention; the durable form is an optional typed ``head_sha`` envelope
  field, which needs a small ingress parser change (``parse_envelope``
  rejects unknown fields today) and is tracked as a separate owner
  proposal. The gate's requirement is identical under either form.
- Revocation timing: the separate default-branch comment-revalidation
  workflow can request a rerun of this same gate when a trusted owner request
  or producer result arrives. This asynchronous rerun is not instantaneous
  revocation; until live acceptance proves the exact-head rerun on main,
  prior green results can persist and a maintainer may need to rerun manually.
- The gate module path is not yet in the trusted status publisher's
  authority surface; until it is, a PR that edits this module self-certifies
  its own enforcement. Adding the module path to the publisher's authority
  set is owner-side follow-up, tracked with the workflow.

This module grants no repository write, merge, closure, Notion, execution,
or credential authority. It reads issue comments and returns a verdict.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Callable, Mapping, Sequence

from .ckr6_github_bridge import (
    COMMAND_PREFIX,
    MAX_COMMENT_BYTES,
    ckr6_result_admits_boundary,
    parse_envelope,
    select_ckr6_result_comment,
    # Deliberate same-package reuse of the ingress's own payload decoder so
    # the gate accepts exactly the request syntax the ingress accepts
    # (including the one documented host attribution trailer) and no more.
    _command_payload,
)
from .ckr6_github_reader import (
    ALLOWED_REPOSITORY,
    GITHUB_API_BASE_URL,
    GitHubIssueCommentReadUnavailable,
    _urllib_http_get,
    _MAX_RESPONSE_BYTES,
    _READ_HEADERS as _SHARED_READ_HEADERS,
    GitHubIssueCommentReader,
)

DEFAULT_ALLOWED_ACTOR = "Blummer92"
# The owner's exact numeric GitHub account id, from the live 2026-11-14
# request record 6870478787 (login alone is not identity: a vacated login
# can be registered by someone else; the numeric id cannot be reused).
DEFAULT_ALLOWED_ACTOR_ID = 32861845

# Only boundary operations create a landing obligation. Learning operations
# never admit a boundary and must not decide this gate.
BOUNDARY_OPERATIONS = frozenset({"issue-start", "failed-repair"})

# Finite verdict reason codes.
ADMITTED = "admitted"
REQUEST_MISSING = "ckr6-request-missing"
REQUEST_UNANSWERED = "ckr6-request-unanswered"
REQUEST_STALE = "ckr6-request-stale"
REQUEST_HEAD_UNBOUND = "ckr6-request-head-unbound"
REQUEST_TARGET_AMBIGUOUS = "ckr6-request-target-ambiguous"
RESULT_AMBIGUOUS = "ckr6-result-ambiguous"
RESULT_INVALID = "ckr6-result-invalid"
BOUNDARY_BLOCKED = "ckr6-boundary-blocked"
READ_UNAVAILABLE = "ckr6-read-unavailable"
HEAD_PROPOSAL_UNPROVEN = "ckr6-head-proposal-unproven"
ISSUE_LINK_MISSING = "ckr6-issue-link-missing"
ISSUE_LINK_AMBIGUOUS = "ckr6-issue-link-ambiguous"
EVENT_INVALID = "ckr6-event-invalid"

_MAX_EVENT_BYTES = 1024 * 1024

# Read bounds mirroring the shared reader's: one bounded page per request,
# a bounded number of pages, a bounded response size.
_COMMENT_PAGE_SIZE = 100
_MAX_COMMENT_PAGES = 50  # 5000 comments; deeper threads fail closed.
_WORKFLOW_RUN_PAGE_SIZE = 100
_MAX_WORKFLOW_RUN_PAGES = 10
_CKR6_GATE_WORKFLOW_PATH = ".github/workflows/agent-os-ckr6-mutation-gate.yml"
_READ_HEADERS = _SHARED_READ_HEADERS | {"User-Agent": "agent-os-ckr6-mutation-gate"}
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_HEAD_SHA_RE = re.compile(r"(?i)^[0-9a-f]{40}$")
# The canonical request's task_reference is free text, so accept only an
# unambiguous, explicit PR marker for parent-issue routing. A bare issue
# reference or bare SHA is not sufficient to bind a parent-issue request.
_PR_TARGET_RE = re.compile(
    r"(?<![A-Za-z0-9_])PR[ \t]*#[ \t]*([1-9][0-9]{0,6})(?![0-9])"
    r"|https://github\.com/Blummer92/agent-os/pull/([1-9][0-9]{0,6})(?![0-9])",
    re.IGNORECASE,
)
_HEAD_REFERENCE_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# Closing-keyword convention mirroring the GitHub-effective detection in
# scripts/agent_os_issue_acceptance/parse_pr.py: markdown that GitHub does
# not treat as content (HTML comments, fenced/indented/inline code, quotes)
# cannot carry a directive, and an authoritative directive is line-anchored,
# not a keyword substring inside prose. The full convention (Non-closing
# directives, informational references, title evidence) stays owned by
# parse_pr.py; this gate only needs the single this-repo closing target.
_CANONICAL_REPOSITORY = "blummer92/agent-os"
_EXPLICIT_KEYWORDS = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
_URL_TARGET = (
    r"https://github\.com/(?P<url_repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/issues/(?P<url_number>\d+)"
)
_CLOSING_DIRECTIVE_RE = re.compile(
    rf"^[ \t]*(?:{_EXPLICIT_KEYWORDS})"
    rf"(?:\s*:\s*|\s+)(?:{_URL_TARGET}|#(?P<number>\d+))\b",
    re.IGNORECASE | re.MULTILINE,
)
# Canonical Agent OS PRs commonly use "Part of #N" so a partial PR
# cannot implicitly close its issue. Treat only a line-anchored, non-closing
# "Part of" claim as linkage; generic mentions and "Non-closing" lists
# remain non-authoritative for issue selection.
_PART_OF_DIRECTIVE_RE = re.compile(
    rf"^[ \t]*(?:[-*][ \t]+)?Part[ \t]+of(?:[ \t]*:[ \t]*|[ \t]+)"
    rf"(?:{_URL_TARGET}|#(?P<number>\d+))\b",
    re.IGNORECASE | re.MULTILINE,
)
_ISSUE_REFERENCE_RE = re.compile(
    rf"(?<![A-Za-z0-9_.-])(?:{_URL_TARGET}|#(?P<number>\d+))\b"
)
_AUTHORITATIVE_PREFIX_RE = re.compile(
    rf"\b(?:{_EXPLICIT_KEYWORDS}|address(?:es|ed)?)\b[^#\n]{{0,80}}$",
    re.IGNORECASE,
)
_INLINE_CODE_RE = re.compile(r"`+[^`\n]*?`+")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _mask_text(text: str) -> str:
    return "".join(
        "\n" if character == "\n" else "\r" if character == "\r" else " "
        for character in text
    )


def _mask_non_authoritative_markdown(text: str) -> str:
    """Blank markdown regions GitHub does not treat as prose content.

    Mirrors parse_pr._mask_non_authoritative_markdown so a closing-looking
    string inside an HTML comment, code fence, indented code block,
    blockquote, or inline code span cannot bind an issue here either.
    """
    masked = _HTML_COMMENT_RE.sub(lambda match: _mask_text(match.group(0)), text)
    output: list[str] = []
    fence_marker: str | None = None
    for line in masked.splitlines(keepends=True):
        if line.startswith(("    ", "\t")):
            output.append(_mask_text(line))
            continue
        stripped = line.lstrip()
        fence = re.match(r"(`{3,}|~{3,})(.*)$", stripped.rstrip("\r\n"))
        if fence_marker is not None:
            if (
                fence is not None
                and fence.group(1)[0] == fence_marker[0]
                and len(fence.group(1)) >= len(fence_marker)
                and not fence.group(2).strip(" \t")
            ):
                fence_marker = None
            output.append(_mask_text(line))
            continue
        if fence is not None:
            fence_marker = fence.group(1)
            output.append(_mask_text(line))
            continue
        if stripped.startswith(">"):
            output.append(_mask_text(line))
            continue
        output.append(_INLINE_CODE_RE.sub(lambda match: _mask_text(match.group(0)), line))
    return "".join(output)


def _parse_github_ts(value: str) -> datetime:
    """Parse a GitHub UTC timestamp; anything unparseable is a caller error."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass(frozen=True, slots=True)
class GateDecision:
    """The gate verdict. ``detail`` carries only bounded contract text."""

    admitted: bool
    reason_code: str
    operation: str | None = None
    status: str | None = None
    request_comment_id: int | None = None
    detail: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "admitted": self.admitted,
            "reason_code": self.reason_code,
            "operation": self.operation,
            "status": self.status,
            "request_comment_id": self.request_comment_id,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class _TrustedRequest:
    envelope: Any
    comment_id: int
    created_at: str
    target_kind: str
    thread_comments: Sequence[Mapping[str, object]]


def _target_pr_numbers(task_reference: str) -> frozenset[int]:
    """Extract explicit same-repo PR identities, without interpreting issues.

    If two PRs are mentioned, the reference is ambiguous and never admits
    either PR. A parent-issue request with no explicit PR is not applicable.
    """
    return frozenset(
        int(match.group(1) or match.group(2))
        for match in _PR_TARGET_RE.finditer(task_reference)
    )


def _request_applies_to_pr(request: _TrustedRequest, pr_number: int) -> bool:
    """PR-thread ownership is the API association; parent issues need a PR id."""
    if request.target_kind == "pr":
        return True
    return pr_number in _target_pr_numbers(request.envelope.task_reference)


def _request_target_unambiguous(request: _TrustedRequest, pr_number: int) -> bool:
    references = _target_pr_numbers(request.envelope.task_reference)
    if request.target_kind == "pr":
        return not references or references == {pr_number}
    return references == {pr_number}


def _trusted_boundary_requests(
    comments: object,
    *,
    repository: str,
    thread_number: int,
    target_kind: str,
    allowed_actor: str,
    allowed_actor_id: int,
) -> list[_TrustedRequest]:
    """Return the thread's trusted boundary-operation requests, or [].

    Every check fails closed by exclusion: anything untrusted is simply not
    a request. Mirrors the ingress contract (owner actor, command prefix,
    bounded body, canonical envelope, repository and thread identity) plus a
    mandatory unedited proof and the owner's exact numeric account id.
    """
    if comments is None or isinstance(comments, (str, bytes, Mapping)):
        raise TypeError("comments must be an iterable of comment records")
    trusted: list[_TrustedRequest] = []
    for record in comments:
        if not isinstance(record, Mapping):
            continue
        comment_id = record.get("id")
        if type(comment_id) is not int or isinstance(comment_id, bool) or comment_id < 1:
            continue
        body = record.get("body")
        if (
            type(body) is not str
            or not body.startswith(COMMAND_PREFIX)
            or len(body.encode("utf-8")) > MAX_COMMENT_BYTES
        ):
            continue
        user = record.get("user")
        if not isinstance(user, Mapping) or user.get("login") != allowed_actor:
            continue
        account_id = user.get("id")
        if (
            type(account_id) is not int
            or isinstance(account_id, bool)
            or account_id != allowed_actor_id
        ):
            continue
        created_at = record.get("created_at")
        if type(created_at) is not str or not created_at.strip():
            continue
        try:
            _parse_github_ts(created_at)
        except ValueError:
            continue
        updated_at = record.get("updated_at")
        # An edited request, or one whose record cannot prove it is unedited,
        # is never trusted.
        if type(updated_at) is not str or updated_at != created_at:
            continue
        try:
            payload = _command_payload(body[len(COMMAND_PREFIX):])
            if type(payload) is not dict:
                continue
            envelope = parse_envelope(payload)
        except (TypeError, ValueError):
            continue
        if envelope.repository != repository:
            continue
        if envelope.issue_number != thread_number:
            continue
        if envelope.operation not in BOUNDARY_OPERATIONS:
            continue
        trusted.append(
            _TrustedRequest(
                envelope=envelope,
                comment_id=comment_id,
                created_at=created_at,
                target_kind=target_kind,
                thread_comments=comments,
            )
        )
    return trusted


def evaluate_mutation_boundary(
    *,
    repository: str,
    issue_number: int,
    issue_comments: Sequence[Mapping[str, object]],
    pr_number: int | None = None,
    pr_comments: Sequence[Mapping[str, object]] = (),
    allowed_actor: str = DEFAULT_ALLOWED_ACTOR,
    allowed_actor_id: int = DEFAULT_ALLOWED_ACTOR_ID,
    head_proposed_at: str | None = None,
    head_sha: str | None = None,
) -> GateDecision:
    """Decide whether the CKR6 mutation boundary admits landing.

    Pure function over already-read comment records. For a gated PR, the
    newest trusted request APPLICABLE TO THAT PR decides; unrelated requests
    on a shared parent issue do not supersede one another. When
    ``head_proposed_at`` is given (the server-recorded time Actions
    first observed this exact branch/head), the newest trusted request
    must strictly postdate it. This does not assert a push timestamp.
    """
    if type(repository) is not str or not repository.strip():
        raise ValueError("repository must be non-empty exact text")
    if type(issue_number) is not int or isinstance(issue_number, bool) or issue_number < 1:
        raise ValueError("issue_number must be a positive integer")
    if pr_number is not None and (
        type(pr_number) is not int or isinstance(pr_number, bool) or pr_number < 1
    ):
        raise ValueError("pr_number must be a positive integer")
    if type(allowed_actor) is not str or not allowed_actor.strip():
        raise ValueError("allowed_actor must be non-empty exact text")
    if (
        type(allowed_actor_id) is not int
        or isinstance(allowed_actor_id, bool)
        or allowed_actor_id < 1
    ):
        raise ValueError("allowed_actor_id must be a positive integer")
    if head_proposed_at is not None:
        if type(head_proposed_at) is not str:
            raise ValueError("head_proposed_at must be exact text")
        head_dt = _parse_github_ts(head_proposed_at)
    else:
        head_dt = None
    if head_sha is not None and (
        type(head_sha) is not str or not _HEAD_SHA_RE.match(head_sha)
    ):
        raise ValueError("head_sha must be exact 40-hex text")

    requests = _trusted_boundary_requests(
        issue_comments,
        repository=repository,
        thread_number=issue_number,
        target_kind="issue",
        allowed_actor=allowed_actor,
        allowed_actor_id=allowed_actor_id,
    )
    if pr_number is not None:
        requests = requests + _trusted_boundary_requests(
            pr_comments,
            repository=repository,
            thread_number=pr_number,
            target_kind="pr",
            allowed_actor=allowed_actor,
            allowed_actor_id=allowed_actor_id,
        )
    if pr_number is not None:
        # Do not allow a newer request for another PR on the same issue to
        # supersede this PR. Filter by target PR BEFORE the newest-request
        # selection, but never filter out conflicting/newer requests for this
        # SAME PR: those must still block an earlier admission.
        requests = [r for r in requests if _request_applies_to_pr(r, pr_number)]
    if not requests:
        return GateDecision(False, REQUEST_MISSING)

    newest = max(requests, key=lambda r: (r.created_at, r.comment_id))
    envelope = newest.envelope
    if pr_number is not None and not _request_target_unambiguous(newest, pr_number):
        return GateDecision(
            False,
            REQUEST_TARGET_AMBIGUOUS,
            operation=envelope.operation,
            request_comment_id=newest.comment_id,
            detail="newest request does not unambiguously target this PR",
        )
    named_heads = {match.group(0).lower() for match in
                   _HEAD_REFERENCE_RE.finditer(envelope.task_reference)}
    if head_sha is not None and named_heads != {head_sha.lower()}:
        return GateDecision(
            False,
            REQUEST_HEAD_UNBOUND,
            operation=envelope.operation,
            request_comment_id=newest.comment_id,
            detail=(
                "the newest trusted request does not name the gated head; "
                "admission must name this exact work attempt in "
                "task_reference"
            ),
        )
    if head_dt is not None and _parse_github_ts(newest.created_at) <= head_dt:
        return GateDecision(
            False,
            REQUEST_STALE,
            operation=envelope.operation,
            request_comment_id=newest.comment_id,
            detail=(
                "the newest trusted request predates the observed current head's "
                "proposal; admission must be re-requested for this exact "
                "work attempt"
            ),
        )
    try:
        payload = select_ckr6_result_comment(
            newest.thread_comments,
            expected_request_comment_id=newest.comment_id,
            expected_request_created_at=newest.created_at,
            expected_issue_number=envelope.issue_number,
            expected_repository=repository,
            expected_operation=envelope.operation,
            expected_attempt_id=(
                envelope.attempt_id if envelope.operation == "failed-repair" else None
            ),
            expected_target_kind=newest.target_kind,
        )
    except ValueError as exc:
        message = str(exc)
        if message.startswith("CKR6 result not returned"):
            reason = REQUEST_UNANSWERED
        elif message.startswith("ambiguous CKR6 result"):
            reason = RESULT_AMBIGUOUS
        else:
            reason = RESULT_INVALID
        return GateDecision(
            False,
            reason,
            operation=envelope.operation,
            request_comment_id=newest.comment_id,
            detail=message,
        )

    status = payload.get("status")
    status_text = status if type(status) is str else None
    if ckr6_result_admits_boundary(payload):
        return GateDecision(
            True,
            ADMITTED,
            operation=envelope.operation,
            status=status_text,
            request_comment_id=newest.comment_id,
        )
    reason_codes = payload.get("reason_codes")
    bounded_codes = (
        ",".join(code for code in reason_codes if type(code) is str)
        if isinstance(reason_codes, list)
        else ""
    )
    return GateDecision(
        False,
        BOUNDARY_BLOCKED,
        operation=envelope.operation,
        status=status_text,
        request_comment_id=newest.comment_id,
        detail=f"status={status_text} reason_codes=[{bounded_codes}]",
    )


DIRECT_PROGRESSION_UNVERIFIED = "ckr6-direct-protected-progression-unverified"
# Manual verdicts that mean "no owner request speaks about this head". Every
# other verdict, including any blocked or unanswered request for this head,
# stands: producer evidence never overrides it.
_DIRECT_ELIGIBLE = frozenset({REQUEST_MISSING, REQUEST_HEAD_UNBOUND})


def apply_direct_evidence(
    manual: GateDecision, *, env: Mapping[str, str], repository: str, pr_number: int,
    issue_number: int, head_sha: str,
    protected_completion: Callable[[str, int, int, str], str] | None = None,
) -> GateDecision:
    """Use protected completion only when composed by the trusted host.

    The keyless PR job supplies no protected reader and stays diagnostic.

    Inert unless ``AGENT_OS_CKR6_AUTONOMY=enabled``. An outstanding
    ``failed-repair`` request keeps its own retry re-entry, and a PR-thread
    (exact-file) request has no linked issue to hold an owner grant.
    """
    if (manual.admitted or manual.reason_code not in _DIRECT_ELIGIBLE
            or manual.operation == "failed-repair"
            or env.get("AGENT_OS_CKR6_AUTONOMY") != "enabled"
            or repository != ALLOWED_REPOSITORY or issue_number == pr_number):
        return manual
    if protected_completion is not None:
        try:
            status = protected_completion(repository, pr_number, issue_number, head_sha)
        except (ValueError, RuntimeError, OSError):
            status = None
        if type(status) is str and status in {"not-needed", "sufficient"}:
            return GateDecision(True, ADMITTED, operation="issue-start", status=status)
        return replace(manual, detail="protected CKR6 completion not verified")

    # Imported here: these modules import this one.
    from .ckr6_production import gate_evidence

    try:
        gate_evidence.verify_direct_admission(
            gate_evidence.build_gate_transport(lambda: env["GITHUB_TOKEN"]),
            pr_number=pr_number, issue_number=issue_number, head_sha=head_sha)
    except gate_evidence.DirectEvidenceBlocked as exc:
        # Keep the manual verdict's own remediation text; only append ours.
        note = f"direct evidence: {exc}"
        return replace(manual, detail=f"{manual.detail}; {note}" if manual.detail else note)
    # The artifact reader is keyless and does not read the protected cursor.
    # A historical receipt can pass its read-only checks without establishing
    # fresh progression. Only the existing manual decision carries admission.
    note = f"direct evidence: {DIRECT_PROGRESSION_UNVERIFIED}"
    return replace(manual, detail=f"{manual.detail}; {note}" if manual.detail else note)


# ``http_get(url, headers) -> (status_code, body_bytes)``, the same
# injectable transport contract as the shared reader, so tests never touch
# the network.
HttpGet = Callable[[str, dict[str, str]], "tuple[int, bytes]"]



def read_bounded_comment_pages(fetch_page, *, require_unique_ids=False):
    """Exhaust bounded comment pages, refusing incomplete or unstable reads."""
    records, seen, last_id = [], set(), 0
    for page in range(1, _MAX_COMMENT_PAGES + 1):
        batch = fetch_page(page)
        if (type(batch) is not list or len(batch) > _COMMENT_PAGE_SIZE
                or any(not isinstance(item, Mapping) for item in batch)):
            raise ValueError("comment-population-incomplete")
        if require_unique_ids:
            ids = [item.get("id") for item in batch]
            if (any(type(value) is not int or value <= 0 for value in ids)
                    or len(set(ids)) != len(ids) or seen.intersection(ids)
                    or (ids and (ids != sorted(ids) or ids[0] <= last_id))):
                raise ValueError("comment-population-incomplete")
            seen.update(ids)
            if ids:
                last_id = ids[-1]
        records.extend(dict(item) for item in batch)
        if len(batch) < _COMMENT_PAGE_SIZE:
            return records
    raise ValueError("comment-population-incomplete")


class PaginatedIssueCommentReader:
    """Completeness-checked trusted reads for the gate's decision inputs.

    The shared ``GitHubIssueCommentReader`` reads ONE oldest-first page of
    comments with no completeness signal; on a thread deeper than 100
    comments a newer owner request would be invisible and the gate would
    decide on a stale subset. This reader paginates to exhaustion with a
    bounded page count and fails closed when completeness cannot be
    established. It also reads server-created Actions workflow runs for
    the exact branch/head rather than lossy repository Events. Provider
    reads remain GET-only, bounded, and the token is never logged.
    """

    def __init__(
        self,
        *,
        token_provider: Any = None,
        http_get: HttpGet | None = None,
    ) -> None:
        self._token_provider = token_provider
        self._http_get = http_get or _urllib_http_get

    def _token(self) -> str:
        return GitHubIssueCommentReader(
            token_provider=self._token_provider,
            http_get=self._http_get,
        )._read_token()

    def _get_json_list(self, url: str) -> list[Mapping[str, object]]:
        status, body = self._http_get(
            url, _READ_HEADERS | {"Authorization": "Bearer " + self._token()}
        )
        if status != 200:
            raise GitHubIssueCommentReadUnavailable(
                "github-api-failure", f"GitHub API returned HTTP {status}"
            )
        if len(body) > _MAX_RESPONSE_BYTES:
            raise GitHubIssueCommentReadUnavailable(
                "github-api-unexpected-response",
                "GitHub API response exceeds the bounded size",
            )
        try:
            records = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GitHubIssueCommentReadUnavailable(
                "github-api-unexpected-response", "GitHub API response is not valid JSON"
            ) from exc
        if type(records) is not list or any(
            not isinstance(item, Mapping) for item in records
        ):
            raise GitHubIssueCommentReadUnavailable(
                "github-api-unexpected-response",
                "GitHub API response is not a list of records",
            )
        return records

    def read_issue_comments(
        self, repository: str, issue_number: int
    ) -> list[dict[str, object]]:
        """Return ALL of the thread's comment records, newest-last.

        Paginates to exhaustion. Raises ``ValueError`` on malformed caller
        identity and ``GitHubIssueCommentReadUnavailable`` when no token is
        available, the transport fails, a page is malformed, or the thread
        exceeds the bounded page count (completeness unproven: fail closed).
        """
        if type(repository) is not str or repository != ALLOWED_REPOSITORY:
            raise ValueError(
                "GitHub issue-comment reads are scoped to exactly "
                f"{ALLOWED_REPOSITORY}"
            )
        if type(issue_number) is not int or isinstance(issue_number, bool) or issue_number < 1:
            raise ValueError("issue_number must be a positive integer")
        try:
            return read_bounded_comment_pages(
                lambda page: self._get_json_list(
                    f"{GITHUB_API_BASE_URL}/repos/{repository}/issues/{issue_number}"
                    f"/comments?per_page={_COMMENT_PAGE_SIZE}&page={page}"
                ),
                require_unique_ids=True,
            )
        except ValueError:
            raise GitHubIssueCommentReadUnavailable(
                "github-api-unexpected-response",
                "comment pagination population incomplete",
            ) from None

    def read_head_observed_at(
        self, repository: str, branch: str, head_sha: str, pr_number: int
    ) -> str | None:
        """Return earliest server-created workflow observation of this PR head.

        Repository Events is a short, eventually consistent activity feed.
        A GitHub Actions pull_request run provides stronger proof that GitHub
        had already observed the exact branch and SHA. The timestamp is NOT
        asserted to be the actual push time. No evidence means STOP.
        """
        if repository != ALLOWED_REPOSITORY:
            raise ValueError("repository must be canonical")
        if type(branch) is not str or not branch.strip():
            raise ValueError("branch must be non-empty exact text")
        if type(head_sha) is not str or not _HEAD_SHA_RE.fullmatch(head_sha):
            raise ValueError("head_sha must be exact 40-hex text")
        if type(pr_number) is not int or pr_number < 1:
            raise ValueError("pr_number must be positive")
        earliest: datetime | None = None
        earliest_text: str | None = None
        for page in range(1, _MAX_WORKFLOW_RUN_PAGES + 1):
            url = (
                f"{GITHUB_API_BASE_URL}/repos/{repository}/actions/runs"
                f"?head_sha={head_sha}&event=pull_request"
                f"&per_page={_WORKFLOW_RUN_PAGE_SIZE}&page={page}"
            )
            status, raw = self._http_get(
                url, _READ_HEADERS | {"Authorization": "Bearer " + self._token()}
            )
            if status != 200 or len(raw) > _MAX_RESPONSE_BYTES:
                raise GitHubIssueCommentReadUnavailable(
                    "github-api-failure", "workflow run read unavailable"
                )
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
                raise GitHubIssueCommentReadUnavailable(
                    "github-api-unexpected-response", "invalid workflow run JSON"
                ) from exc
            if (
                not isinstance(data, Mapping)
                or type(data.get("total_count")) is not int
                or not isinstance(data.get("workflow_runs"), list)
                or any(not isinstance(run, Mapping) for run in data["workflow_runs"])
            ):
                raise GitHubIssueCommentReadUnavailable(
                    "github-api-unexpected-response", "malformed workflow runs"
                )
            batch = data["workflow_runs"]
            for run in batch:
                if (
                    run.get("event") != "pull_request"
                    or run.get("path") != _CKR6_GATE_WORKFLOW_PATH
                    or run.get("head_sha") != head_sha
                    or run.get("head_branch") != branch
                ):
                    continue
                source = run.get("repository")
                if not isinstance(source, Mapping) or source.get("full_name") != repository:
                    raise GitHubIssueCommentReadUnavailable(
                        "github-api-unexpected-response", "workflow repo unproven"
                    )
                linked = run.get("pull_requests")
                if not isinstance(linked, list):
                    raise GitHubIssueCommentReadUnavailable(
                        "github-api-unexpected-response", "workflow PR association unavailable"
                    )
                # The provider can omit PR associations; exact repo/branch/SHA
                # plus pull_request source still prove the observed content.
                # A nonempty contradictory association is not admissible.
                if linked and not any(
                    isinstance(pr, Mapping) and pr.get("number") == pr_number
                    for pr in linked
                ):
                    continue
                created_at = run.get("created_at")
                run_id = run.get("id")
                if type(created_at) is not str or type(run_id) is not int or run_id < 1:
                    raise GitHubIssueCommentReadUnavailable(
                        "github-api-unexpected-response", "workflow timestamp/ID malformed"
                    )
                try:
                    observed = _parse_github_ts(created_at)
                except ValueError as exc:
                    raise GitHubIssueCommentReadUnavailable(
                        "github-api-unexpected-response", "workflow timestamp invalid"
                    ) from exc
                if earliest is None or observed < earliest:
                    earliest, earliest_text = observed, created_at
            if len(batch) < _WORKFLOW_RUN_PAGE_SIZE:
                return earliest_text
        raise GitHubIssueCommentReadUnavailable(
            "github-api-unexpected-response", "workflow run pagination incomplete"
        )


def run_gate(
    *,
    reader: Any,
    repository: str,
    issue_number: int,
    pr_number: int | None = None,
    allowed_actor: str = DEFAULT_ALLOWED_ACTOR,
    allowed_actor_id: int = DEFAULT_ALLOWED_ACTOR_ID,
    head_repository: str | None = None,
    head_branch: str | None = None,
    head_sha: str | None = None,
) -> GateDecision:
    """Read both threads through the trusted read path, then decide.

    When a PR is gated, a server-created Actions run on the exact branch/head
    is required. The owner request must postdate that observation; missing
    provider evidence fails closed.
    """
    head_proposed_at: str | None = None
    if pr_number is not None:
        if head_repository is None or head_branch is None or head_sha is None:
            raise ValueError(
                "head_repository, head_branch and head_sha are required "
                "when a pull request is gated"
            )
        if type(head_sha) is not str or not _HEAD_SHA_RE.match(head_sha):
            raise ValueError("head_sha must be exact 40-hex text")
        try:
            head_proposed_at = reader.read_head_observed_at(
                head_repository, head_branch, head_sha, pr_number
            )
        except GitHubIssueCommentReadUnavailable as exc:
            return GateDecision(False, READ_UNAVAILABLE, detail=exc.reason_code)
        if head_proposed_at is None:
            return GateDecision(
                False,
                HEAD_PROPOSAL_UNPROVEN,
                detail=(
                    "no server-created workflow run observes the exact current "
                    "PR branch and head"
                ),
            )
    try:
        if pr_number is not None and pr_number == issue_number:
            # A verified exact-file Draft can use its own PR conversation as
            # the CKR6 request/result thread. The issue number here is the
            # PR-thread number, NOT an implementation issue. Preserve the
            # target_kind='pr' trust semantics, without an issue-primary claim.
            issue_comments = ()
            pr_comments: Sequence[Mapping[str, object]] = (
                reader.read_issue_comments(repository, pr_number)
            )
        else:
            issue_comments = reader.read_issue_comments(repository, issue_number)
            if pr_number is not None:
                pr_comments = reader.read_issue_comments(repository, pr_number)
            else:
                pr_comments = ()
    except GitHubIssueCommentReadUnavailable as exc:
        return GateDecision(False, READ_UNAVAILABLE, detail=exc.reason_code)
    return evaluate_mutation_boundary(
        repository=repository,
        issue_number=issue_number,
        issue_comments=issue_comments,
        pr_number=pr_number,
        pr_comments=pr_comments,
        allowed_actor=allowed_actor,
        allowed_actor_id=allowed_actor_id,
        head_proposed_at=head_proposed_at,
        head_sha=head_sha if pr_number is not None else None,
    )


def _linked_issue_from_pr_body(body: object) -> int:
    """Return one unambiguous linked issue from closing OR non-closing claims.

    Agent OS uses line-anchored ``Part of #N`` to avoid automatic closure.
    Generic references, ``Non-closing`` lists, code, quotes, and cross-repo
    URLs are not issue-selection authority. Conflicting claims fail closed.
    The full closing-reference convention remains owned by parse_pr.py.
    """
    if type(body) is not str:
        raise ValueError(ISSUE_LINK_MISSING)
    masked = _mask_non_authoritative_markdown(body)

    def _this_repo_number(match: re.Match[str]) -> int | None:
        url_number = match.group("url_number")
        if url_number is not None:
            if match.group("url_repository").lower() != _CANONICAL_REPOSITORY:
                return None  # a reference into another tracker binds nothing here
            return int(url_number)
        return int(match.group("number"))

    explicit: set[int] = set()
    occupied: list[tuple[int, int]] = []
    for match in _CLOSING_DIRECTIVE_RE.finditer(masked):
        number = _this_repo_number(match)
        if number is not None:
            explicit.add(number)
        occupied.append(match.span())
    part_of: set[int] = set()
    for match in _PART_OF_DIRECTIVE_RE.finditer(masked):
        number = _this_repo_number(match)
        if number is not None:
            part_of.add(number)
    closing_looking: set[int] = set()
    for match in _ISSUE_REFERENCE_RE.finditer(masked):
        if any(start < match.end() and match.start() < end for start, end in occupied):
            continue
        line_start = masked.rfind("\n", 0, match.start()) + 1
        prefix = masked[max(line_start, match.start() - 90):match.start()]
        if not _AUTHORITATIVE_PREFIX_RE.search(prefix):
            continue  # an informational mention, not a linkage claim
        number = _this_repo_number(match)
        if number is not None:
            closing_looking.add(number)
    linked = explicit | part_of
    if len(linked) == 1 and closing_looking <= linked:
        return next(iter(linked))
    if linked or closing_looking:
        # Several directives, or closing-looking references with no
        # standalone directive: not decidable here, fail closed.
        raise ValueError(ISSUE_LINK_AMBIGUOUS)
    raise ValueError(ISSUE_LINK_MISSING)


class _EnvTokenProvider:
    """The workflow's repo-scoped ``github.token`` from the step environment.

    Mirrors the bridge's Actions token provider (private there); duplicated
    deliberately as five lines so this module imports no other private name
    than the envelope decoder. The token is never logged, stored, or
    returned.
    """

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = os.environ if env is None else env

    def get_installation_token(self) -> str | None:
        token = self._env.get("GITHUB_TOKEN", "")
        return token if token.strip() else None


def _pr_parent_issue(pull: Mapping[str, object], pr_number: int) -> int | None:
    """Resolve a parent from a trusted PR record; None denotes the PR thread."""
    body = pull.get("body")
    if "body" not in pull or (body is not None and type(body) is not str):
        raise ValueError("pull_request body must be text or null")
    try:
        parent = _linked_issue_from_pr_body(body)
    except ValueError as exc:
        if str(exc) != ISSUE_LINK_MISSING:
            raise
        return None
    if parent == pr_number:
        raise ValueError(ISSUE_LINK_AMBIGUOUS)
    return parent


def _load_event(path: str) -> Mapping[str, object]:
    if os.path.getsize(path) > _MAX_EVENT_BYTES:
        raise ValueError("event payload exceeds the bounded size")
    with open(path, encoding="utf-8") as handle:
        event = json.load(handle)
    if not isinstance(event, Mapping):
        raise ValueError("event payload must be a mapping")
    return event


def main(
    argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None,
    protected_completion: Callable[[str, int, int, str], str] | None = None,
) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(
        description="Fail-closed CKR6 mutation-boundary gate (landing only)."
    )
    parser.add_argument("--event", required=True, help="Path to the GitHub event payload JSON")
    parser.add_argument("--repository", required=True)
    parser.add_argument(
        "--issue-number",
        type=int,
        default=None,
        help="Explicit request thread. The trusted workflow may use the PR "
        "thread only after verifying the exact-file Draft grant. Without an "
        "override, one authoritative linked issue is required.",
    )
    parser.add_argument("--allowed-actor", required=False, default=DEFAULT_ALLOWED_ACTOR)
    args = parser.parse_args(argv)

    try:
        event = _load_event(args.event)
        pull_request = event.get("pull_request")
        if not isinstance(pull_request, Mapping):
            raise ValueError("event carries no pull_request record")
        pr_number = pull_request.get("number")
        if type(pr_number) is not int or isinstance(pr_number, bool) or pr_number < 1:
            raise ValueError("event pull_request number must be a positive integer")
        head = pull_request.get("head")
        if not isinstance(head, Mapping):
            raise ValueError("event pull_request carries no head record")
        head_sha = head.get("sha")
        head_branch = head.get("ref")
        head_repo = head.get("repo")
        head_repository = head_repo.get("full_name") if isinstance(head_repo, Mapping) else None
        if type(head_sha) is not str or not head_sha.strip():
            raise ValueError("event pull_request head sha must be non-empty exact text")
        if type(head_branch) is not str or not head_branch.strip():
            raise ValueError("event pull_request head ref must be non-empty exact text")
        if type(head_repository) is not str or not _REPOSITORY_RE.match(head_repository):
            raise ValueError("event pull_request head repo must be exact owner/name text")
        issue_number = args.issue_number
        if issue_number is None:
            parent = _pr_parent_issue(pull_request, pr_number)
            if parent is None:
                raise ValueError(ISSUE_LINK_MISSING)
            issue_number = parent
        elif issue_number == pr_number:
            if pull_request.get("draft") is not True:
                raise ValueError("PR-thread override requires a Draft")
            if _pr_parent_issue(pull_request, pr_number) is not None:
                raise ValueError(ISSUE_LINK_AMBIGUOUS)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        code = str(exc) if str(exc) in (ISSUE_LINK_MISSING, ISSUE_LINK_AMBIGUOUS) else EVENT_INVALID
        decision = GateDecision(False, code, detail=str(exc) if code == EVENT_INVALID else "")
        print(json.dumps(decision.as_dict(), sort_keys=True))
        return 1

    reader = PaginatedIssueCommentReader(token_provider=_EnvTokenProvider(env))
    decision = run_gate(
        reader=reader,
        repository=args.repository,
        issue_number=issue_number,
        pr_number=pr_number,
        allowed_actor=args.allowed_actor,
        head_repository=head_repository,
        head_branch=head_branch,
        head_sha=head_sha,
    )
    if head_repository == args.repository:
        decision = apply_direct_evidence(
            decision, env=env, repository=args.repository, pr_number=pr_number,
            issue_number=issue_number, head_sha=head_sha,
            protected_completion=protected_completion)
    print(json.dumps(decision.as_dict(), sort_keys=True))
    return 0 if decision.admitted else 1


if __name__ == "__main__":
    sys.exit(main())
