"""Opt-in two-step CKR2 exchange over the EXISTING CKR6 GitHub comment route.

The canonical CKR6 issue-start command remains unchanged. Its workflow can
stage bounded neutral candidates in the already-owner-configured PRIVATE
GitHub guidance inbox, then post only a content-free public pointer. The
receiving ChatGPT session can read that private record through its existing
GitHub connector and return an assessment as a new owner-authored issue
comment. An independent read-only Actions invocation re-reads the canonical
source and verifies the assessment without any second model.

GitHub owner-comment provenance is NOT proof that a particular ChatGPT session
received or authored anything. Outputs are advisory only. This transport is
default-OFF, requires the existing private-inbox grant and never modifies
CKR6 prewrite, claims, protected host bindings or authorization.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request
from typing import Any, Mapping, Callable

from agent_memory_context_manager.agent_native_lesson_relevance import (
    _CHALLENGE_REASONS, AgentLessonPreparation, AgentLessonProtocolError,
    agent_lesson_challenge_proposals, prepare_agent_lesson_candidates,
    verify_prepared_agent_lesson_assessment,
)
from .ckr6_github_bridge import (
    COMMAND_PREFIX, _request, envelope_from_event, Ckr6Envelope,
)
from .ckr6_private_coder_delivery import _owner_pr_reference_exact
from .ckr6_private_github_handoff import (
    SOURCE_REPOSITORY, _OWNER_ID, _canonical,
    github_api, strict_json_loads, valid_credential,
)
from .ckr6_signed_receipt_transport import _checked_private_repo
from .issue_start_lesson_preflight import resolve_issue_start_materiality
from .lesson_reader_composition import resolve_lesson_read_route

PREPARED_MARKER = "<!-- agent-os-ckr2-native-packet:v1 -->"
ASSESSED_MARKER = "<!-- agent-os-ckr2-native-assessment:v1 -->"
REFUSED_MARKER = "<!-- agent-os-ckr2-native-refusal:v1 -->"
ASSESS_COMMAND = "/agent-os ckr2-assess "
PRIVATE_SCHEMA = "agent-os-ckr2-native-private-packet/v1"
_ALLOWED_ACTOR = "Blummer92"
_MAX_BODY = 16 * 1024
_MAX_PRIVATE = 48 * 1024
_HEAD = re.compile(r"[0-9a-f]{40}\Z")
_MAX_PUBLIC_REPLY = 4096
_MAX_PUBLIC_CHALLENGE_REFS = 2
_PUBLIC_REF = re.compile(
    r"(?:https://github\.com/Blummer92/agent-os/(?:issues|pull)/|#)[1-9][0-9]{0,9}\Z")
_REVISION = re.compile(r"[0-9TZ:.+-]{1,40}\Z")
_REFUSED_OUTCOME = "refused-packet-consumed"
_PACKET_IDENTITY = ("packet_id", "task_digest", "source_head_sha")


class NativeGithubExchangeRefused(ValueError):
    """Finite refusal; must not include Notion or GitHub response bodies."""


def _stop(code: str) -> None:
    raise NativeGithubExchangeRefused(code)


def _event_identity(event: object) -> tuple[int, int]:
    if type(event) is not dict:
        _stop("github-event-invalid")
    repo = event.get("repository")
    issue = event.get("issue")
    comment = event.get("comment")
    user = comment.get("user") if isinstance(comment, dict) else None
    if (not isinstance(repo, dict) or repo.get("full_name") != SOURCE_REPOSITORY
            or not isinstance(issue, dict)
            or not isinstance(issue.get("pull_request"), dict)
            or type(issue.get("number")) is not int or issue["number"] < 1
            or not isinstance(comment, dict)
            or type(comment.get("id")) is not int or comment["id"] < 1
            or not isinstance(user, dict)
            or user.get("login") != _ALLOWED_ACTOR or user.get("id") != _OWNER_ID):
        _stop("github-owner-pr-comment-unverified")
    created = comment.get("created_at")
    if type(created) is not str or comment.get("updated_at") != created:
        _stop("native-comment-not-immutable")
    try:
        if datetime.fromisoformat(created).tzinfo is None:
            _stop("native-comment-time-invalid")
    except ValueError:
        _stop("native-comment-time-invalid")
    if comment.get("issue_url") != f"https://api.github.com/repos/{SOURCE_REPOSITORY}/issues/{issue['number']}":
        _stop("native-comment-thread-mismatch")
    return issue["number"], comment["id"]


def _trusted_current_pr(raw: object, thread: int) -> str:
    if not isinstance(raw, Mapping) or raw.get("number") != thread:
        _stop("native-pr-identity-invalid")
    head = raw.get("head")
    sha = head.get("sha") if isinstance(head, Mapping) else None
    if (raw.get("state") != "open" or raw.get("draft") is not True
            or type(sha) is not str or _HEAD.fullmatch(sha) is None):
        _stop("native-pr-not-current-draft")
    return sha


def _original_envelope(event: Mapping[str, Any], pr: Mapping[str, Any]) -> tuple[Ckr6Envelope, int, str]:
    thread, request_id = _event_identity(event)
    try:
        envelope = envelope_from_event(
            event, expected_repository=SOURCE_REPOSITORY,
            allowed_actor=_ALLOWED_ACTOR,
        )
    except (TypeError, ValueError):
        _stop("original-ckr6-envelope-invalid")
    if envelope.operation != "issue-start" or envelope.target_kind != "pr":
        _stop("native-only-on-issue-start-pr")
    sha = _trusted_current_pr(pr, thread)
    if not _owner_pr_reference_exact(envelope, thread=thread, head=sha):
        _stop("native-request-head-unbound")
    return envelope, request_id, sha


def _prepare(
    event: Mapping[str, Any], pr: Mapping[str, Any],
    execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> tuple[AgentLessonPreparation, int]:
    envelope, request_id, sha = _original_envelope(event, pr)
    attempt = f"github-comment-{request_id}"
    material, _ = resolve_issue_start_materiality(envelope.specialized_knowledge_required)
    request = replace(_request(envelope), specialized_knowledge_required=material)
    try:
        prepared = prepare_agent_lesson_candidates(
            request, execute_read=execute_read,
            repository=SOURCE_REPOSITORY, issue_number=envelope.issue_number,
            source_head_sha=sha, attempt_binding=attempt,
            agent_id="chatgpt",
        )
    except (ValueError, TypeError, RuntimeError, TimeoutError, ConnectionError):
        _stop("native-canonical-preview-unavailable")
    if any(not _public_lesson_id(item.lesson_id) for item in prepared.packet.candidates):
        _stop("native-nonpublic-lesson-identity")
    return prepared, request_id


def _public_lesson_id(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"LL-[1-9][0-9]{0,8}", value) is not None


def _public_challenges(packet, assessment: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Record that a lesson was challenged, without republishing any free text.

    Covers unselected lessons too. The concern and proposed wording stay in the
    owner's assessment comment, which the result identifies by id. Only
    same-repository issue/PR references are republished; when any canonical
    reference is withheld by that allowlist or the two-reference cap,
    ``canonical_refs_omitted`` says so instead of silently showing none.
    """
    challenges = []
    for item in agent_lesson_challenge_proposals(packet, assessment):
        public = list(dict.fromkeys(
            ref for ref in item["canonical_github_refs"] if _PUBLIC_REF.fullmatch(ref)
        ))
        published = public[:_MAX_PUBLIC_CHALLENGE_REFS]
        challenges.append({
            "lesson_id": item["lesson_id"],
            "source_revision": item["source_revision"],
            "reason_code": item["reason_code"],
            "alternative_lesson_id": item["alternative_lesson_id"],
            "canonical_github_refs": published,
            "canonical_refs_omitted": len(published) < len(set(item["canonical_github_refs"])),
            "review_required": True,
        })
    return challenges


def _valid_revision(value: object) -> bool:
    if type(value) is not str or _REVISION.fullmatch(value) is None:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _public_challenge(value: object) -> bool:
    if type(value) is not dict or set(value) != {
        "lesson_id", "source_revision", "reason_code", "alternative_lesson_id",
        "canonical_github_refs", "canonical_refs_omitted", "review_required",
    }:
        return False
    alternative, refs = value["alternative_lesson_id"], value["canonical_github_refs"]
    # The finite alternative rules mirror intake validation in
    # agent_native_lesson_relevance._validate_agent_lesson_challenge: an
    # alternative is never the challenged lesson itself, and a
    # better-alternative challenge must name one.
    return (
        _public_lesson_id(value["lesson_id"])
        and _valid_revision(value["source_revision"])
        and value["reason_code"] in _CHALLENGE_REASONS
        and (alternative is None or _public_lesson_id(alternative))
        and alternative != value["lesson_id"]
        and (value["reason_code"] != "better-alternative" or alternative is not None)
        and type(refs) is list and len(refs) <= _MAX_PUBLIC_CHALLENGE_REFS
        and all(type(ref) is str and _PUBLIC_REF.fullmatch(ref) for ref in refs)
        and len(set(refs)) == len(refs)
        and type(value["canonical_refs_omitted"]) is bool
        and value["review_required"] is True
    )


def _private_path(thread: int, request_id: int) -> str:
    return f"ckr6/v1/native/issues/{thread}/requests/{request_id}.json"


def publish_private_packet(
    prepared: AgentLessonPreparation, request_id: int, *,
    repository: str, token: str, api=github_api,
) -> dict[str, Any]:
    """Write one immutable record through the EXISTING private CKR6 inbox.

    A repeat succeeds only when the stored bytes are already identical, so an
    interrupted prepare can finish but can never replace what was delivered.

    Source guidance never goes into public GitHub comments or Actions
    artifacts. Private visibility is verified before the first PUT.
    """
    packet = prepared.packet
    raw = _canonical({
        "schema": PRIVATE_SCHEMA, "source_repository": packet.repository,
        "issue_number": packet.issue_number, "request_comment_id": request_id,
        "packet": packet.to_dict(),
    })
    if len(raw) > _MAX_PRIVATE or not valid_credential(token):
        _stop("native-private-packet-oversize-or-unbound")
    # Reuse the canonical private-repo identity/visibility validator.
    # github_api is injected for hermetic tests, never arbitrary target URLs.
    try:
        repo_info = _checked_private_repo(repository, token, api=api)
    except ValueError:
        _stop("native-private-inbox-not-verified")
    branch = repo_info["default_branch"]
    path = _private_path(packet.issue_number, request_id)
    payload = {
        "message": "Deliver bounded private CKR2 agent-native lesson previews",
        "branch": branch, "content": base64.b64encode(raw).decode("ascii"),
    }
    blob = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\x00" + raw
    ).hexdigest()
    url = f"/repos/{repository}/contents/{path}"
    try:
        status, response = api("PUT", url, token, payload)
    except ValueError:
        # The file may already exist from an interrupted run. GitHub accepts
        # "sha" only when it names the current content, and it names ours.
        try:
            status, response = api("PUT", url, token, {**payload, "sha": blob})
        except ValueError:
            _stop("native-private-publication-unavailable")
        status = 201 if status == 200 else status
    body = response.get("content") if isinstance(response, dict) else None
    if (status != 201 or not isinstance(body, dict)
            or body.get("path") != path or body.get("sha") != blob
            or not isinstance(response.get("commit"), dict)
            or not _HEAD.fullmatch(str(response["commit"].get("sha", "")))):
        _stop("native-private-create-not-verified")
    return {
        "schema": _PUBLIC_SCHEMAS[PREPARED_MARKER],
        "repository": packet.repository, "issue_number": packet.issue_number,
        "request_comment_id": request_id, "source_head_sha": packet.source_head_sha,
        "packet_id": packet.packet_id, "task_digest": packet.task_digest,
        "candidate_count": len(packet.candidates),
        "coverage_truncated": packet.coverage_truncated,
        "delivery": "private-inbox-created-not-received",
        "receiving_session_verified": False,
        "execution_authorized": False, "github_writes_authorized": False,
        "merge_authorized": False,
    }


def _parse_assessment_event(event: Mapping[str, Any]) -> tuple[int, int, int, dict]:
    thread, assessment_comment_id = _event_identity(event)
    body = event["comment"].get("body")
    if type(body) is not str or not body.startswith(ASSESS_COMMAND):
        _stop("native-assessment-command-invalid")
    if len(body.encode("utf-8")) > _MAX_BODY:
        _stop("native-assessment-oversize")
    try:
        data = strict_json_loads(
            body[len(ASSESS_COMMAND):], max_bytes=_MAX_BODY,
        )
    except ValueError:
        _stop("native-assessment-json-invalid")
    if type(data) is not dict or set(data) != {"request_comment_id", "assessment"}:
        _stop("native-assessment-envelope-invalid")
    request_id = data["request_comment_id"]
    if type(request_id) is not int or not 1 <= request_id < assessment_comment_id:
        _stop("native-assessment-request-id-invalid")
    if type(data["assessment"]) is not dict:
        _stop("native-assessment-shape-invalid")
    return thread, assessment_comment_id, request_id, data["assessment"]


def verify_assessment_event(
    event: Mapping[str, Any], original_comment: Mapping[str, Any],
    current_pr: Mapping[str, Any],
    execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> dict[str, Any]:
    """Re-read original owner comment, current PR and canonical lesson source.

    GitHub comment authorship proves owner submission, not the identity of
    the model that wrote it. No CKR6 admission is created or overridden.
    """
    thread, response_id, original_id, assessment = _parse_assessment_event(event)
    if (original_comment.get("id") != original_id
            or original_comment.get("created_at") != original_comment.get("updated_at")
            or original_comment.get("issue_url") !=
            f"https://api.github.com/repos/{SOURCE_REPOSITORY}/issues/{thread}"):
        _stop("native-original-comment-unverified")
    source_event = {
        "repository": event["repository"], "issue": event["issue"],
        "comment": original_comment,
    }
    prepared, validated_id = _prepare(source_event, current_pr, execute_read)
    if validated_id != original_id:
        _stop("native-original-comment-mismatch")
    p = prepared.packet
    try:
        result = verify_prepared_agent_lesson_assessment(
            prepared, assessment,
            repository=p.repository, issue_number=p.issue_number,
            source_head_sha=p.source_head_sha, attempt_binding=p.attempt_binding,
            agent_id="chatgpt",
        )
    except (TypeError, ValueError, KeyError):
        _stop("native-assessment-verification-failed")
    return {
        "schema": _PUBLIC_SCHEMAS[ASSESSED_MARKER],
        "repository": p.repository, "issue_number": thread,
        "request_comment_id": original_id, "assessment_comment_id": response_id,
        "packet_id": p.packet_id, "task_digest": p.task_digest,
        "source_head_sha": p.source_head_sha,
        "lesson_retrieval_status": result.lesson_retrieval_status.value,
        "selected_lesson_ids": list(result.selected_lesson_ids),
        "lesson_challenges": _public_challenges(p, assessment),
        "coverage_truncated": p.coverage_truncated,
        "source_authority": "advisory-only",
        "assessment_source": "owner-github-comment-not-provider-attested",
        "receiving_session_verified": False,
        "ckr6_admission_proven": False,
        "execution_authorized": False, "github_writes_authorized": False,
        "merge_authorized": False, "side_effects_performed": False,
    }


def _request_json(method: str, path: str, token: str, data: dict | None = None, *, listing=False):
    """Bounded fixed-repo GitHub API for an existing workflow job only."""
    if (method not in ("GET", "POST") or not valid_credential(token)
            or not (path.startswith(f"/repos/{SOURCE_REPOSITORY}/pulls/")
                    or path.startswith(f"/repos/{SOURCE_REPOSITORY}/issues/"))):
        _stop("native-github-api-unavailable")
    request = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=_canonical(data) if data is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "User-Agent": "agent-os-ckr2-native-ckr6-bridge",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(131073)
            if response.status not in ((200,) if method == "GET" else (201,)):
                _stop("native-github-http-unavailable")
        if len(raw) > 131072:
            _stop("native-github-response-oversize")
        obj = strict_json_loads(raw, max_bytes=131072)
        if type(obj) is not (list if listing else dict):
            _stop("native-github-response-invalid")
        return obj
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        _stop("native-github-http-unavailable")


_PUBLIC_COMMON = {
    "schema", "repository", "issue_number", "request_comment_id", "packet_id",
    "task_digest", "source_head_sha", "receiving_session_verified",
    "execution_authorized", "github_writes_authorized", "merge_authorized",
}
_PUBLIC_SCHEMAS = {
    PREPARED_MARKER: "agent-os-ckr2-native-pointer/v1",
    ASSESSED_MARKER: "agent-os-ckr2-native-assessment-result/v1",
    REFUSED_MARKER: "agent-os-ckr2-native-refusal/v1",
}
_PUBLIC_FIELDS = {
    PREPARED_MARKER: _PUBLIC_COMMON | {
        "candidate_count", "coverage_truncated", "delivery",
    },
    ASSESSED_MARKER: _PUBLIC_COMMON | {
        "assessment_comment_id", "lesson_retrieval_status", "selected_lesson_ids", "lesson_challenges",
        "source_authority", "assessment_source", "ckr6_admission_proven",
        "side_effects_performed", "coverage_truncated",
    },
    REFUSED_MARKER: _PUBLIC_COMMON | {"assessment_comment_id", "outcome"},
}


def _valid_public_lessons(challenges: object, ids: object) -> bool:
    """Bounded, unique challenge records and selected lesson IDs."""
    return (
        type(challenges) is list and len(challenges) <= 5
        and all(map(_public_challenge, challenges))
        and len({item["lesson_id"] for item in challenges}) == len(challenges)
        and type(ids) is list and len(ids) <= 3
        and all(map(_public_lesson_id, ids))
        and len(set(ids)) == len(ids)
    )


def _validate_public(thread: int, marker: str, value: dict) -> None:
    if (set(value) != _PUBLIC_FIELDS.get(marker)
            or value.get("schema") != _PUBLIC_SCHEMAS[marker]
            or value.get("repository") != SOURCE_REPOSITORY
            or value.get("issue_number") != thread
            or type(value.get("request_comment_id")) is not int
            or value["request_comment_id"] < 1
            or not _HEAD.fullmatch(str(value.get("source_head_sha")))
            or any(type(value.get(key)) is not str or
                   not re.fullmatch(r"[0-9a-f]{64}", value[key])
                   for key in ("packet_id", "task_digest"))
            or any(value.get(key) is not False for key in (
                "receiving_session_verified", "execution_authorized",
                "github_writes_authorized", "merge_authorized"))):
        _stop("native-public-projection-invalid")
    if marker != REFUSED_MARKER and type(value["coverage_truncated"]) is not bool:
        _stop("native-public-projection-invalid")
    if marker == PREPARED_MARKER:
        if (value["delivery"] != "private-inbox-created-not-received"
                or type(value["candidate_count"]) is not int
                or not 0 <= value["candidate_count"] <= 5):
            _stop("native-public-projection-invalid")
        return
    if (type(value["assessment_comment_id"]) is not int
            or value["assessment_comment_id"] <= value["request_comment_id"]):
        _stop("native-public-projection-invalid")
    if marker == REFUSED_MARKER:
        if value["outcome"] != _REFUSED_OUTCOME:
            _stop("native-public-projection-invalid")
        return
    if not _valid_public_lessons(value["lesson_challenges"], value["selected_lesson_ids"]):
        _stop("native-public-projection-invalid")
    if (value["lesson_retrieval_status"] not in (
                "sufficient", "manual-review", "insufficient", "not-needed",
                "unavailable-safe-fallback")
            or value["source_authority"] != "advisory-only"
            or value["assessment_source"] != "owner-github-comment-not-provider-attested"
            or value["ckr6_admission_proven"] is not False
            or value["side_effects_performed"] is not False):
        _stop("native-public-projection-invalid")


def _fresh_comment(event, comment_id: int, token: str) -> dict:
    fresh = _request_json(
        "GET", f"/repos/{SOURCE_REPOSITORY}/issues/comments/{comment_id}", token,
    )
    if fresh != event["comment"]:
        # GitHub webhooks and REST have different auxiliary keys.
        if any(fresh.get(key) != event["comment"].get(key) for key in (
            "id", "body", "issue_url", "created_at", "updated_at",
        )) or any(fresh.get("user", {}).get(key) != event["comment"]["user"].get(key)
                   for key in ("login", "id")):
            _stop("native-comment-changed")
    return fresh


def _reply_consumes(body: str, request_id: int) -> bool:
    """An owner reply spends its packet, and any packet if it is unreadable."""
    try:
        data = strict_json_loads(body[len(ASSESS_COMMAND):], max_bytes=_MAX_BODY)
    except ValueError:
        return True
    named = data.get("request_comment_id") if type(data) is dict else None
    return type(named) is not int or named == request_id


def _staged_pointers(
    thread: int, original: dict, token: str, *, reply_id: int | None = None,
) -> list[dict]:
    """Return this request's public pointers, or refuse once it was judged.

    The PR thread itself is the durable record. An owner reply older than
    ``reply_id`` (any reply when None) or a posted verdict spends the packet,
    even if the run that handled that reply failed before posting anything.
    """
    from urllib.parse import urlencode

    query = urlencode({"since": original["created_at"], "per_page": 100})
    comments = _request_json(
        "GET", f"/repos/{SOURCE_REPOSITORY}/issues/{thread}/comments?{query}",
        token, listing=True,
    )
    if len(comments) >= 100:
        _stop("native-stage-lookup-incomplete")
    pointers: list[dict] = []
    for row in comments:
        if not isinstance(row, dict):
            _stop("native-stage-lookup-incomplete")
        body = row.get("body")
        author = row.get("user")
        if not isinstance(author, dict) or author.get("login") != "github-actions[bot]" or author.get("id") != 41898282:
            if (isinstance(author, dict) and author.get("id") == _OWNER_ID
                    and row.get("id", 0) > original["id"] and type(body) is str):
                if body.startswith(COMMAND_PREFIX):
                    _stop("native-request-superseded")
                if (body.startswith(ASSESS_COMMAND)
                        and (reply_id is None or row["id"] < reply_id)
                        and _reply_consumes(body, original["id"])):
                    _stop("native-assessment-already-submitted")
            continue
        if type(body) is not str:
            continue
        marker, _, payload = body.partition("\n")
        if marker not in _PUBLIC_FIELDS:
            continue
        try:
            item = strict_json_loads(payload, max_bytes=_MAX_PUBLIC_REPLY)
        except ValueError:
            _stop("native-stage-lookup-incomplete")
        if not isinstance(item, dict) or item.get("request_comment_id") != original["id"]:
            continue
        if marker != PREPARED_MARKER:
            # A posted verdict spends its packet even when its payload is a
            # legacy v1 shape (no lesson_challenges) or otherwise
            # inconsistent: classify it as submitted, never reopen the
            # packet or infer an unrecorded challenge was absent.
            _stop("native-assessment-already-submitted")
        _validate_public(thread, marker, item)
        pointers.append(item)
    return pointers


def _publish_public(thread: int, marker: str, result: dict, token: str) -> None:
    body = marker + "\n" + _canonical(result).decode("utf-8")
    if len(body.encode()) > _MAX_PUBLIC_REPLY:
        _stop("native-public-result-too-large")
    _validate_public(thread, marker, result)
    created = _request_json(
        "POST", f"/repos/{SOURCE_REPOSITORY}/issues/{thread}/comments",
        token, {"body": body},
    )
    if type(created.get("id")) is not int or created["id"] < 1:
        _stop("native-public-comment-unverified")
    # A returned ID alone does not prove persistence. Read the exact comment
    # back through the same authenticated reader and require the stored
    # canonical body (marker, request, packet and challenges included), the
    # thread and the bot author to match before reporting success. On any
    # mismatch the outcome is uncertain; the thread-history scan in
    # _staged_pointers reconciles before any retry, so a stored verdict
    # spends the packet instead of being posted twice.
    stored = _request_json(
        "GET", f"/repos/{SOURCE_REPOSITORY}/issues/comments/{created['id']}", token,
    )
    author = stored.get("user")
    if (stored.get("id") != created["id"] or stored.get("body") != body
            or stored.get("issue_url") !=
            f"https://api.github.com/repos/{SOURCE_REPOSITORY}/issues/{thread}"
            or not isinstance(author, dict)
            or author.get("login") != "github-actions[bot]"
            or author.get("id") != 41898282):
        _stop("native-public-comment-unverified")


def _execute(args: argparse.Namespace) -> None:
    # This entrypoint is loaded only by the existing default-branch Actions
    # workflow with its already approved read source and GitHub credentials.
    event = strict_json_loads(
        Path(args.event).read_bytes(), max_bytes=1024 * 1024,
    )
    token = os.environ.get("GITHUB_TOKEN", "")
    thread, comment_id = _event_identity(event)
    pull_path = f"/repos/{SOURCE_REPOSITORY}/pulls/{thread}"
    pr = _request_json("GET", pull_path, token)
    _fresh_comment(event, comment_id, token)
    route = resolve_lesson_read_route()
    if route.execute_read is None:
        _stop("native-canonical-reader-unavailable")
    if args.mode == "prepare":
        prepared, request_id = _prepare(event, pr, route.execute_read)
        private_token = os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "")
        private_repo = os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "")
        if _trusted_current_pr(_request_json("GET", pull_path, token), thread) != prepared.packet.source_head_sha:
            _stop("native-pr-head-changed")
        original = _fresh_comment(event, comment_id, token)
        posted = _staged_pointers(thread, original, token)
        result = publish_private_packet(
            prepared, request_id, repository=private_repo, token=private_token,
        )
        if posted == [result]:
            return
        if posted:
            _stop("native-staging-mismatch")
        _publish_public(thread, PREPARED_MARKER, result, token)
    else:
        _, _, request_id, _ = _parse_assessment_event(event)
        original = _request_json(
            "GET", f"/repos/{SOURCE_REPOSITORY}/issues/comments/{request_id}",
            token,
        )
        refusal = None
        try:
            result = verify_assessment_event(event, original, pr, route.execute_read)
        except NativeGithubExchangeRefused as exc:
            # Only a judged reply is recorded. After an outage the same reply
            # may be verified again; any other reply stays refused.
            if str(exc) != "native-assessment-verification-failed":
                raise
            refusal = exc
        pointers = _staged_pointers(thread, original, token, reply_id=comment_id)
        if len(pointers) != 1:
            _stop("native-staging-unverified")
        if refusal is not None:
            _publish_public(thread, REFUSED_MARKER, {
                **{key: pointers[0][key] for key in _PUBLIC_COMMON},
                "schema": _PUBLIC_SCHEMAS[REFUSED_MARKER],
                "assessment_comment_id": comment_id, "outcome": _REFUSED_OUTCOME,
            }, token)
            raise refusal
        if any(pointers[0][key] != result[key] for key in _PACKET_IDENTITY):
            _stop("native-staging-mismatch")
        _fresh_comment({**event, "comment": original}, request_id, token)
        _fresh_comment(event, comment_id, token)
        if _trusted_current_pr(_request_json("GET", pull_path, token), thread) != result["source_head_sha"]:
            _stop("native-pr-head-changed")
        _publish_public(thread, ASSESSED_MARKER, result, token)
    # Never print private lesson text or assessment content.


def main(argv: list[str] | None = None) -> int:
    """Run the bounded native exchange command."""
    parser = argparse.ArgumentParser(
        description="CKR2 bounded private candidate and owner assessment exchange"
    )
    parser.add_argument("mode", choices=("prepare", "assess"))
    parser.add_argument("--event", required=True)
    try:
        _execute(parser.parse_args(argv))
    except (NativeGithubExchangeRefused, AgentLessonProtocolError) as exc:
        print(str(exc), file=__import__("sys").stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
