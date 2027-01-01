"""Read the protected independent QA App verdict for GitHub-hosted PRs.

GitHub's status event only wakes this reader. The configured QA publisher
identity and current PR/head must be verified from fresh trusted API reads.
No signing, coding, lesson approval or merge permission happens here.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping

from scripts.agent_os_required_check import (
    INDEPENDENT_QA_STATUS_CONTEXT, select_trusted_status, trusted_publisher_for,
)
from .ckr6_github_bridge import GITHUB_REPOSITORY
from .ckr6_production.github_transport import GitHubRestTransport, env_token_source
from .ckr6_production.http import (
    MAX_RESPONSE_BYTES_CEILING, UrllibHttpClient,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z")


def _matching_pr(pull: object, sha: str) -> bool:
    if not isinstance(pull, Mapping):
        return False
    head, base = pull.get("head"), pull.get("base")
    return (
        type(pull.get("number")) is int and pull["number"] > 0
        and pull.get("state") == "open"
        and isinstance(head, Mapping) and isinstance(base, Mapping)
        and head.get("sha") == sha and base.get("ref") == "main"
        and isinstance(head.get("repo"), Mapping)
        and head["repo"].get("full_name") == GITHUB_REPOSITORY
        and isinstance(base.get("repo"), Mapping)
        and base["repo"].get("full_name") == GITHUB_REPOSITORY
    )


def observe_signed_qa(event: object, transport: object) -> dict[str, object]:
    pending = {"state": "qa-not-verified", "merge_authorized": False}
    if not isinstance(event, Mapping):
        return pending
    sha, context, status_id = event.get("sha"), event.get("context"), event.get("id")
    if (type(sha) is not str or _SHA.fullmatch(sha) is None
            or context != INDEPENDENT_QA_STATUS_CONTEXT
            or type(status_id) is not int or status_id < 1):
        return pending
    if trusted_publisher_for(context) is None:
        return {**pending, "reason": "qa-publisher-unconfigured"}
    try:
        status = select_trusted_status(transport.list_commit_statuses(sha), context)
        if (status is None or status.get("id") != status_id
                or status.get("state") not in ("success", "failure")):
            return {**pending, "reason": "qa-status-untrusted-or-stale"}
        matches = [pr for pr in transport.list_pulls_for_commit(sha)
                   if _matching_pr(pr, sha)]
        if len(matches) != 1:
            return {**pending, "reason": "qa-pr-association-unverified"}
        number = matches[0]["number"]
        if (not _matching_pr(transport.read_pull(number), sha)
                or select_trusted_status(
                    transport.list_commit_statuses(sha), context) != status):
            return {**pending, "reason": "qa-evidence-changed"}
    except Exception:
        return {**pending, "reason": "qa-source-unavailable"}
    return {"state": ("signed-qa-pass" if status["state"] == "success"
                       else "signed-qa-fail"),
            "pr_number": number, "head_sha": sha,
            "status_id": status_id, "merge_authorized": False}


def main() -> int:
    if os.environ.get("GITHUB_EVENT_NAME") != "status":
        print(json.dumps({"state": "event-not-applicable", "merge_authorized": False}))
        return 0
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
            event = json.load(f)
        transport = GitHubRestTransport(
            UrllibHttpClient(timeout=15, max_response_bytes=MAX_RESPONSE_BYTES_CEILING),
            repository=GITHUB_REPOSITORY, token_source=env_token_source())
        result = observe_signed_qa(event, transport)
    except Exception:
        result = {"state": "qa-not-verified", "reason": "qa-source-unavailable",
                  "merge_authorized": False}
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
