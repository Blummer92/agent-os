"""Protected-host QA-v2 gate for an exact-PR-head workflow_dispatch run.

The workflow executes from the PR's ref, so its *definition* cannot be trusted
merely because the run/job succeeded and used a pinned workflow ID. The host
independently compares the immutable SHA-pinned workflow file against the
currently protected main definition. This module has no write, dispatch,
signing, lesson or Notion authority.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from collections.abc import Mapping

from ..ckr6_github_bridge import GITHUB_REPOSITORY as _REPOSITORY
from .github_transport import GitHubRestTransport

_WORKFLOW = ".github/workflows/agent-os-independent-qa.yml"
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_WORKFLOW_BYTES = 128 * 1024


def _source(transport: GitHubRestTransport, sha: str) -> bytes:
    """Exact content at an immutable git commit, read through GitHub REST."""
    result = transport.read_json(
        f"/repos/{_REPOSITORY}/contents/{_WORKFLOW}", {"ref": sha},
    )
    if (not isinstance(result, Mapping)
            or result.get("type") != "file"
            or result.get("path") != _WORKFLOW
            or result.get("encoding") != "base64"
            or type(result.get("content")) is not str
            or type(result.get("size")) is not int
            or not 0 < result["size"] <= _MAX_WORKFLOW_BYTES):
        raise ValueError("independent-qa-workflow-source-unverified")
    try:
        # GitHub wraps the base64 at 60 characters, so line breaks must be
        # allowed (the default). A padding error is also a ValueError.
        body = base64.b64decode(result["content"])
    except ValueError:
        raise ValueError("independent-qa-workflow-source-unverified") from None
    # The size was bounded above, so an exact match also bounds the body.
    if len(body) != result["size"]:
        raise ValueError("independent-qa-workflow-source-unverified")
    return body


def qualified_dispatch_run(
    transport: GitHubRestTransport,
    *,
    run_id: int,
    workflow_id: int,
    pr_number: int,
    expected_head: str,
    allow_merged_pr: bool = False,
) -> dict:
    """Return the *real* run only if approved code and PR subject were bound.

    Must be called by the protected QA issuer, before the existing QA-v2
    signer. No worker/PR-controlled callback may replace this verifier.
    Signer still re-reads run, exact job, owner grant and current head.
    """
    if (type(transport) is not GitHubRestTransport
            or type(run_id) is not int or run_id < 1
            or type(workflow_id) is not int or workflow_id < 1
            or type(pr_number) is not int or not 0 < pr_number < 10_000_000
            or type(expected_head) is not str or _SHA.fullmatch(expected_head) is None
            or type(allow_merged_pr) is not bool):
        raise ValueError("independent-qa-dispatch-invalid")

    first = transport.read_workflow_run(str(run_id))
    pull = transport.read_pull(pr_number)
    if (first.get("id") != run_id
            or first.get("workflow_id") != workflow_id
            or first.get("event") != "workflow_dispatch"
            or first.get("head_sha") != expected_head
            or first.get("status") != "completed"
            or first.get("conclusion") != "success"
            or not isinstance(first.get("repository"), Mapping)
            or first["repository"].get("full_name") != _REPOSITORY
            or not isinstance(first.get("head_repository"), Mapping)
            or first["head_repository"].get("full_name") != _REPOSITORY
            or type(first.get("head_branch")) is not str
            or pull.get("number") != pr_number
            or not (pull.get("state") == "open"
                    or (allow_merged_pr and pull.get("state") == "closed"
                        and pull.get("merged") is True))
            or not isinstance(pull.get("head"), Mapping)
            or pull["head"].get("sha") != expected_head
            or pull["head"].get("ref") != first["head_branch"]
            or not isinstance(pull["head"].get("repo"), Mapping)
            or pull["head"]["repo"].get("full_name") != _REPOSITORY
            or not isinstance(pull.get("base"), Mapping)
            or pull["base"].get("ref") != "main"):
        raise ValueError("independent-qa-dispatch-source-mismatch")

    # The public PR workflow definition could be malicious even if the run
    # has the exact desired SHA. Reuse the main-owned definition byte for byte.
    protected_sha = transport.read_branch_head("main")
    if type(protected_sha) is not str or _SHA.fullmatch(protected_sha) is None:
        raise ValueError("independent-qa-protected-main-unavailable")
    reviewed = _source(transport, protected_sha)
    subject = _source(transport, expected_head)
    if not hmac.compare_digest(
        hashlib.sha256(reviewed).digest(),
        hashlib.sha256(subject).digest(),
    ):
        raise ValueError("independent-qa-workflow-definition-differs")
    # Double readback: a changed PR or protected workflow during verification
    # cannot silently use the original acceptance.
    if (transport.read_branch_head("main") != protected_sha
            or transport.read_pull(pr_number) != pull
            or transport.read_workflow_run(str(run_id)) != first
            or _source(transport, protected_sha) != reviewed
            or _source(transport, expected_head) != subject):
        raise ValueError("independent-qa-dispatch-source-drift")
    return dict(first)


__all__ = ["qualified_dispatch_run"]
