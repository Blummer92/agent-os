"""Private GitHub delivery for already-selected CKR6 guidance.

A default-off protected GitHub Actions step reuses the canonical Notion row
reader and digest-checked guidance resolver, then creates an immutable record
in an owner-configured PRIVATE repository. Nothing is written to a public
comment or uploaded to a public Actions artifact. This does not install a
native ChatGPT hook or prove that a model applied the guidance.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from .ckr6_github_bridge import envelope_from_event
from .ckr_guidance_delivery import resolve_guidance, selection_from_verified_result
from .lesson_reader_composition import bind_selected_lesson_row_reader, resolve_lesson_read_route

SOURCE_REPOSITORY = "Blummer92/agent-os"
SCHEMA = "agent-os-ckr6-private-guidance/v1"
_PRIVATE_REPO = re.compile(r"^Blummer92/[A-Za-z0-9_.-]{1,100}$")
_BRANCH = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_MAX_LESSONS = 20
_MAX_BODY_BYTES = 48 * 1024
_TIMEOUT_SECONDS = 20


class PrivateHandoffRefused(ValueError):
    """Finite refusal; never includes private lesson text or credentials."""


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def private_path(issue_number: int, request_id: int) -> str:
    if type(issue_number) is not int or issue_number < 1 or type(request_id) is not int or request_id < 1:
        raise PrivateHandoffRefused("handoff-identity-invalid")
    return f"ckr6/v1/issues/{issue_number}/requests/{request_id}.json"


def build_private_record(
    event: Mapping[str, Any],
    result: Mapping[str, Any],
    execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Read only canonically selected lessons; require every revision/digest.

    The source event is GitHub's authenticated issue_comment event on main.
    The result is the exact same-job CKR6 result.json, not caller-invented
    lesson names or guidance. No incomplete selected set is ever published.
    """
    try:
        envelope = envelope_from_event(
            event, expected_repository=SOURCE_REPOSITORY, allowed_actor="Blummer92",
        )
        comment = event["comment"]
        request_id = comment["id"]
        request_body = comment["body"]
        if (type(request_id) is not int or request_id < 1
                or type(request_body) is not str
                or not request_body.startswith("/agent-os ckr6 ")
                or result.get("repository") != SOURCE_REPOSITORY
                or result.get("issue_number") != envelope.issue_number
                or result.get("operation") != envelope.operation
                or envelope.operation not in ("issue-start", "failed-repair")):
            raise PrivateHandoffRefused("handoff-request-result-mismatch")
        if envelope.operation == "failed-repair" and result.get("attempt_id") != envelope.attempt_id:
            raise PrivateHandoffRefused("handoff-attempt-mismatch")
        if result.get("status") != "sufficient":
            return None
        selected = selection_from_verified_result(result)
        if not 1 <= len(selected) <= _MAX_LESSONS:
            raise PrivateHandoffRefused("handoff-selection-bounds")
        resolved = resolve_guidance(selected, bind_selected_lesson_row_reader(execute_read))
        if tuple(g.lesson_id for g in resolved) != tuple(item.lesson_id for item in selected):
            raise PrivateHandoffRefused("handoff-selection-mismatch")
        lessons = [{
            "lesson_id": item.lesson_id,
            "source_revision": item.source_revision,
            "guidance_sha256": item.guidance_sha256,
            "what_to_do_next_time": guidance.what_to_do_next_time,
            "guardrail": guidance.guardrail,
        } for item, guidance in zip(selected, resolved)]
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "source_repository": SOURCE_REPOSITORY,
            "issue_number": envelope.issue_number,
            "request_comment_id": request_id,
            "request_sha256": hashlib.sha256(request_body.encode("utf-8")).hexdigest(),
            "result_sha256": _digest(result),
            "operation": envelope.operation,
            "lessons": lessons,
        }
        if envelope.operation == "failed-repair":
            record["attempt_id"] = envelope.attempt_id
        if len(_canonical(record)) > _MAX_BODY_BYTES:
            raise PrivateHandoffRefused("handoff-record-oversize")
        return record
    except PrivateHandoffRefused:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RuntimeError) as exc:
        raise PrivateHandoffRefused("handoff-guidance-unverifiable") from None


def verify_private_record(
    record: Mapping[str, Any],
    trusted_result: Mapping[str, Any],
    request_body: str,
    request_id: int,
) -> bool:
    """Bind a private GitHub read to an independently VERIFIED public result.

    The caller MUST first verify the canonical public GitHub producer and
    exact request. This validation does not authenticate an arbitrary file
    supplied by a caller and does not establish provider receipt.
    """
    try:
        if (record.get("schema") != SCHEMA
                or record.get("source_repository") != SOURCE_REPOSITORY
                or record.get("request_comment_id") != request_id
                or record.get("issue_number") != trusted_result.get("issue_number")
                or record.get("operation") != trusted_result.get("operation")
                or record.get("request_sha256") != hashlib.sha256(request_body.encode("utf-8")).hexdigest()):
            return False
        result_without_request = {k: v for k, v in trusted_result.items() if k != "request_comment_id"}
        if record.get("result_sha256") != _digest(result_without_request):
            return False
        if record.get("operation") == "failed-repair" and record.get("attempt_id") != trusted_result.get("attempt_id"):
            return False
        from .issue_start_lesson_preflight import guidance_digest
        selected = selection_from_verified_result(trusted_result)
        lessons = record.get("lessons")
        if (type(lessons) is not list or len(lessons) != len(selected)
                or not 1 <= len(lessons) <= _MAX_LESSONS):
            return False
        for data, item in zip(lessons, selected):
            if (type(data) is not dict
                    or set(data) != {"lesson_id", "source_revision", "guidance_sha256",
                                    "what_to_do_next_time", "guardrail"}
                    or data["lesson_id"] != item.lesson_id
                    or data["source_revision"] != item.source_revision
                    or data["guidance_sha256"] != item.guidance_sha256
                    or not all(type(data[k]) is str and data[k].strip()
                               for k in ("what_to_do_next_time", "guardrail"))
                    or guidance_digest(item.lesson_id, item.source_revision,
                                       data["what_to_do_next_time"], data["guardrail"]) != item.guidance_sha256):
                return False
        return len(_canonical(record)) <= _MAX_BODY_BYTES
    except (ValueError, TypeError, KeyError, UnicodeError, RuntimeError):
        return False


def github_api(method: str, path: str, token: str, payload: Mapping[str, Any] | None = None) -> tuple[int, dict]:
    """Fixed GitHub API host; return only a bounded JSON object."""
    if method not in ("GET", "PUT") or not path.startswith("/repos/"):
        raise PrivateHandoffRefused("handoff-api-request-invalid")
    request = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=_canonical(payload) if payload is not None else None,
        headers={
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": "Bearer " + token,
            "User-Agent": "agent-os-ckr6-private-handoff",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read(16384 + 1)
            if len(raw) > 16384:
                raise PrivateHandoffRefused("handoff-api-response-oversize")
            data = json.loads(raw)
            if type(data) is not dict:
                raise PrivateHandoffRefused("handoff-api-response-invalid")
            return response.status, data
    except PrivateHandoffRefused:
        raise
    except urllib.error.HTTPError as exc:
        raise PrivateHandoffRefused("handoff-github-http-error") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise PrivateHandoffRefused("handoff-github-unavailable") from None


def publish_private_record(
    target_repository: str, token: str, record: Mapping[str, Any],
    *, api: Callable[..., tuple[int, dict]] = github_api,
) -> dict[str, str]:
    """Create-only private file. Verify repository privacy BEFORE the write.

    A GitHub App installation token must be narrowly scoped to the selected
    private repository. Normal GITHUB_TOKEN must never be used here.
    """
    if (type(target_repository) is not str
            or _PRIVATE_REPO.fullmatch(target_repository) is None
            or target_repository == SOURCE_REPOSITORY
            or type(token) is not str or not token.strip()):
        raise PrivateHandoffRefused("handoff-destination-unconfigured")
    if type(record) is not dict or record.get("schema") != SCHEMA:
        raise PrivateHandoffRefused("handoff-record-invalid")
    raw = _canonical(record)
    if len(raw) > _MAX_BODY_BYTES:
        raise PrivateHandoffRefused("handoff-record-oversize")
    status, repo = api("GET", f"/repos/{target_repository}", token)
    branch = repo.get("default_branch")
    if (status != 200 or repo.get("private") is not True
            or repo.get("full_name") != target_repository
            or not isinstance(repo.get("owner"), dict)
            or repo["owner"].get("login") != "Blummer92"
            or type(branch) is not str or _BRANCH.fullmatch(branch) is None):
        raise PrivateHandoffRefused("handoff-destination-not-verified-private")
    path = private_path(record.get("issue_number"), record.get("request_comment_id"))
    request = {
        "message": "Store CKR6 verified private guidance for approved GitHub connector read",
        "content": base64.b64encode(raw).decode("ascii"),
        "branch": branch,
    }
    created, receipt = api("PUT", f"/repos/{target_repository}/contents/{path}", token, request)
    c = receipt.get("content")
    commit = receipt.get("commit")
    if (created != 201 or not isinstance(c, dict) or c.get("path") != path
            or not isinstance(commit, dict)
            or type(commit.get("sha")) is not str
            or _SHA.fullmatch(commit["sha"]) is None):
        raise PrivateHandoffRefused("handoff-private-create-unverified")
    return {"repository": target_repository, "path": path, "commit_sha": commit["sha"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--result", required=True)
    args = parser.parse_args()
    try:
        if os.environ.get("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED") != "enabled":
            raise PrivateHandoffRefused("handoff-not-enabled")
        target = os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "")
        token = os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "")
        if not token or not target:
            raise PrivateHandoffRefused("handoff-destination-unconfigured")
        event = json.loads(Path(args.event).read_text(encoding="utf-8"))
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
        if type(event) is not dict or type(result) is not dict:
            raise PrivateHandoffRefused("handoff-input-invalid")
        if result.get("status") != "sufficient":
            print("ckr6-private-handoff: no-selected-guidance")
            return 0
        route = resolve_lesson_read_route()
        if route.execute_read is None:
            raise PrivateHandoffRefused("handoff-notion-reader-unavailable")
        record = build_private_record(event, result, route.execute_read)
        if record is None:
            return 0
        receipt = publish_private_record(target, token, record)
        # Public Actions logs may show only the outcome; no private path,
        # lesson identity, text, source link, provider data or token.
        print("ckr6-private-handoff: published-private-verified")
        return 0
    except Exception as exc:
        # Avoid tracing exceptions that could contain private lesson text.
        reason = str(exc) if isinstance(exc, PrivateHandoffRefused) else "handoff-unavailable"
        print("ckr6-private-handoff: " + reason)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
