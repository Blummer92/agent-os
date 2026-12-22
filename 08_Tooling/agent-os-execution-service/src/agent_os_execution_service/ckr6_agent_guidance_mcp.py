"""Opt-in read-only MCP delivery of already verified CKR6 lesson guidance.

One interface of the existing Agent OS MCP server. This does not create a
second selector, coding worker, scheduler or execution authority. Tool delivery
is not evidence that the model used guidance or modified a workspace.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping

from .ckr6_private_coder_delivery import (
    PrivateCoderDeliveryRefused, resolve_verified_private_guidance,
)
from .ckr6_private_github_handoff import SOURCE_REPOSITORY, _PRIVATE_REPO
from .ckr6_production.http import UrllibHttpClient
from .ckr6_production.github_transport import (
    GitHubRestTransport, env_token_source,
)

TOOL_NAME = "retrieve_agent_os_verified_guidance_tool"
PROFILE = "ckr6-verified-guidance"
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")


def _blocked(reason: str) -> dict[str, object]:
    return {
        "status": "blocked", "reason_code": reason,
        "guidance": [], "delivery_classification": "not-delivered",
        "source_authority": "advisory-only", "execution_authorized": False,
        "github_writes_authorized": False, "merge_authorized": False,
        "side_effects_performed": False,
    }


def read_verified_guidance_for_agent(
    *,
    repository: str,
    thread: int,
    request_id: int,
    kind: str,
    expected_head_sha: str | None,
    public_transport,
    public_reader,
    private_http,
    private_repository: str,
    private_token: str,
) -> dict[str, object]:
    """Return selected text only after existing GitHub/Notion proof chain."""
    if repository != SOURCE_REPOSITORY:
        return _blocked("ckr6-repository-out-of-scope")
    if (type(thread) is not int or thread < 1 or type(request_id) is not int
            or request_id < 1 or kind not in ("issue", "pr")):
        return _blocked("ckr6-request-identity-invalid")
    if kind == "pr":
        if type(expected_head_sha) is not str or not _SHA40.fullmatch(expected_head_sha):
            return _blocked("ckr6-expected-head-required")
    elif expected_head_sha is not None:
        return _blocked("ckr6-issue-head-not-applicable")
    if (type(private_repository) is not str
            or not _PRIVATE_REPO.fullmatch(private_repository)
            or private_repository == SOURCE_REPOSITORY):
        return _blocked("ckr6-private-destination-unconfigured")
    if (type(private_token) is not str or not private_token or any(
            c in private_token for c in "\r\n \x00")):
        return _blocked("ckr6-private-read-token-unavailable")
    try:
        if kind == "pr":
            pull = public_transport.read_pull(thread)
            if (not isinstance(pull, Mapping) or pull.get("state") != "open"
                    or not isinstance(pull.get("head"), Mapping)
                    or pull["head"].get("sha") != expected_head_sha):
                return _blocked("ckr6-pr-head-stale")
        lessons, evidence = resolve_verified_private_guidance(
            public_transport=public_transport, public_reader=public_reader,
            private_http=private_http, private_repository=private_repository,
            private_token=private_token, thread=thread, request_id=request_id,
            kind=kind,
        )
        if not lessons:
            return _blocked("ckr6-no-selected-guidance")
        return {
            "status": "verified", "reason_code": None,
            "repository": repository, "thread": thread, "kind": kind,
            "expected_head_sha": expected_head_sha,
            "request_comment_id": request_id,
            "producer_comment_id": evidence["producer_comment_id"],
            "guidance_identity_sha256": evidence["guidance_identity_sha256"],
            "guidance": [
                {"lesson_id": g.lesson_id, "source_revision": g.source_revision,
                 "guidance_sha256": g.digest,
                 "what_to_do_next_time": g.what_to_do_next_time,
                 "guardrail": g.guardrail}
                for g in lessons
            ],
            "delivery_classification": "verified-tool-result-returned",
            "source_authority": "advisory-only", "execution_authorized": False,
            "github_writes_authorized": False, "merge_authorized": False,
            "side_effects_performed": False,
        }
    except PrivateCoderDeliveryRefused as exc:
        return _blocked(str(exc))
    except Exception:
        return _blocked("ckr6-verified-guidance-read-unavailable")


def retrieve_agent_os_verified_guidance_tool(
    repository: str,
    thread: int,
    request_id: int,
    kind: str,
    expected_head_sha: str | None = None,
) -> dict[str, object]:
    """Read applicable guidance before coding, STOP on any blocked result.

    The host must explicitly install this opt-in profile and private read
    credentials. This never sends a CKR6 request or writes repository content.
    """
    private_repository = os.environ.get("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "")
    private_token = os.environ.get("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "")
    public_token = os.environ.get("GITHUB_TOKEN", "")
    if (not private_repository or not private_token or not public_token
            or any(c in public_token for c in "\r\n \x00")):
        return _blocked("ckr6-host-read-configuration-unavailable")
    try:
        public_http = UrllibHttpClient(timeout=20, max_response_bytes=128 * 1024)
        private_http = UrllibHttpClient(timeout=20, max_response_bytes=128 * 1024)
        transport = GitHubRestTransport(
            public_http, repository=SOURCE_REPOSITORY,
            token_source=env_token_source(),
        )
        return read_verified_guidance_for_agent(
            repository=repository, thread=thread, request_id=request_id,
            kind=kind, expected_head_sha=expected_head_sha,
            public_transport=transport, public_reader=transport.gate_reader(),
            private_http=private_http, private_repository=private_repository,
            private_token=private_token,
        )
    except Exception:
        return _blocked("ckr6-host-read-configuration-unavailable")


def register_verified_guidance_tool(server) -> None:
    """Only register on a deliberate verified-guidance MCP publication profile."""
    server.tool()(retrieve_agent_os_verified_guidance_tool)
