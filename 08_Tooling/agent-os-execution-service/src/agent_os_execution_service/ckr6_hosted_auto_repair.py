"""Reenter the existing hosted CKR6 writer on an authenticated red CI head.

The GitHub workflow is a wakeup, not authority. A one-time owner-delegated
token posts the genuine CKR6 request and selector. Claim refs prevent replay;
the coding provider never receives the token.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .ckr6_actions_prewrite import _COMMAND, _pr_binding
from .ckr6_chat_writer_entry import prepare_chat_writer_entry
from .ckr6_github_bridge import GITHUB_REPOSITORY
from .ckr6_hosted_qa_handoff import observe_signed_qa
from .ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID
from .ckr6_producer_verification import verify_producer
from .ckr6_production.ci_failure_source import TrustedCIFailureSource, hosted_repair_metadata
from .ckr6_production.github_transport import GitHubRestTransport, env_token_source
from .ckr6_production.http import UrllibHttpClient
from .ckr6_production.qa_repair_evidence import read_hosted_qa_failure
from .ckr6_request_composer import compose_request_comment

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_RUN_NAME = re.compile(r"agent-os-hosted-validation:([1-9][0-9]{0,8}):([0-9a-f]{40})\Z")
_MARKER = re.compile(
    r"<!-- agent-os-hosted-publish:v1 root=([1-9][0-9]{0,18}) "
    r"iteration=([0-3]) head=([0-9a-f]{40}) scope=([0-9a-f]{64}) -->\Z")
_BOT_ID = 41898282
_MAX_AUTO_REPAIRS = 3


class AutoRepairBlocked(ValueError):
    """Finite refusal; never turn unverified status into a coding request."""


def scope_digest(paths: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(sorted(paths)).encode()).hexdigest()


def _published_commit_evidence(row: object, head: str) -> dict | None:
    """Validate one bot publication record before admitting its lineage."""
    if not isinstance(row, dict):
        return None
    user, body = row.get("user"), row.get("body")
    if (not isinstance(user, dict) or user.get("id") != _BOT_ID
            or user.get("login") != "github-actions[bot]"
            or type(body) is not str
            or row.get("created_at") != row.get("updated_at")):
        return None
    match = _MARKER.search(body.rstrip())
    if (match is None or match.group(3) != head
            or not body.startswith("Hosted writer published one commit under the reserved claim.")
            or f"- New head: {chr(96)}{head}{chr(96)}" not in body):
        return None
    return {"root_selector_id": int(match.group(1)),
            "iteration": int(match.group(2)), "head_sha": head,
            "scope": match.group(4), "comment_id": row.get("id")}


def published_lineage(transport, pr: int, head: str) -> dict | None:
    """An immutable, GitHub-bot-authored publication comment at this head."""
    found = []
    for row in transport.list_issue_comments(GITHUB_REPOSITORY, pr):
        evidence = _published_commit_evidence(row, head)
        if evidence is not None:
            found.append(evidence)
    if len(found) > 1:
        raise AutoRepairBlocked("auto-repair-publication-ambiguous")
    return found[0] if found else None


def _root_owner_selector(transport, root: int, pr: int, issue: int) -> None:
    origin = transport.read_comment(root)
    user, body = origin.get("user") or {}, origin.get("body")
    command = _COMMAND.fullmatch(body) if type(body) is str else None
    if (origin.get("id") != root
            or origin.get("created_at") != origin.get("updated_at")
            or user.get("id") != DEFAULT_ALLOWED_ACTOR_ID
            or user.get("login") != DEFAULT_ALLOWED_ACTOR
            or origin.get("issue_url") !=
               f"https://api.github.com/repos/{GITHUB_REPOSITORY}/issues/{pr}"
            or command is None or command.group("issue") != str(issue)):
        raise AutoRepairBlocked("auto-repair-origin-owner-unverified")


def _validation_trigger(event: object, transport) -> tuple[int, str, str, dict]:
    """Verify the hosted Validation event before selecting a repair input."""
    if type(event) is not dict or type(event.get("workflow_run")) is not dict:
        raise AutoRepairBlocked("auto-repair-event-invalid")
    wake = event["workflow_run"]
    run_id = wake.get("id")
    if type(run_id) is not int or run_id < 1:
        raise AutoRepairBlocked("auto-repair-run-invalid")
    run = transport.read_workflow_run(str(run_id))
    name = run.get("display_title")
    match = _RUN_NAME.fullmatch(name) if type(name) is str else None
    if (run.get("id") != run_id or run.get("status") != "completed"
            or run.get("conclusion") != "failure"
            or run.get("event") != "workflow_dispatch"
            or run.get("path") != ".github/workflows/agent-os-validation.yml"
            or run.get("head_branch") != "main"
            or type(run.get("run_attempt")) is not int or run["run_attempt"] < 1
            or match is None
            or any(run.get(key) != wake.get(key)
                   for key in ("id", "run_attempt", "conclusion", "display_title"))):
        raise AutoRepairBlocked("auto-repair-untrusted-validation")
    pr, head = int(match.group(1)), match.group(2)
    attempt = run["run_attempt"]
    return (pr, head, f"ci-{run_id}-attempt-{attempt}",
            {"run_id": run_id, "run_attempt": attempt})


def _repair_trigger(event: object, transport) -> tuple[int, str, str, dict]:
    if isinstance(event, dict) and "context" in event:
        qa = observe_signed_qa(event, transport)
        if qa["state"] != "signed-qa-fail":
            raise AutoRepairBlocked("auto-repair-signed-qa-unverified")
        return (qa["pr_number"], qa["head_sha"], f"qa-{qa['status_id']}",
                {"qa_status_id": qa["status_id"]})
    return _validation_trigger(event, transport)


def plan(event: object, transport) -> dict:
    """Read current qualified failure, original owner scope and publication."""
    pr, head, attempt_id, trigger = _repair_trigger(event, transport)
    issue, _ = _pr_binding(transport.read_pull(pr), pr, head)
    lineage = published_lineage(transport, pr, head)
    if lineage is None:
        raise AutoRepairBlocked("auto-repair-not-hosted-writer-output")
    if lineage["iteration"] >= _MAX_AUTO_REPAIRS:
        raise AutoRepairBlocked("auto-repair-attempt-limit")
    from .ckr6_actions_hosted_writer import _pr_files
    if scope_digest(_pr_files(transport, pr)) != lineage["scope"]:
        raise AutoRepairBlocked("auto-repair-scope-changed")
    _root_owner_selector(transport, lineage["root_selector_id"], pr, issue)
    metadata = hosted_repair_metadata(pr, head, issue)
    if "qa_status_id" in trigger:
        failure = read_hosted_qa_failure(transport, metadata, pr, attempt_id)
        if failure is None:
            raise AutoRepairBlocked("auto-repair-qa-findings-unverified")
    else:
        failure = TrustedCIFailureSource(transport).read_hosted_failure(
            metadata, pr, attempt_id)
        if failure is None:
            raise AutoRepairBlocked("auto-repair-code-failure-unverified")
    request_body = compose_request_comment({
        "operation": "failed-repair", "repository": GITHUB_REPOSITORY,
        "issue_number": pr,
        "task_reference": (
            f"Repair verified {'QA' if 'qa_status_id' in trigger else 'CI'} failure for PR #{pr} at commit {head}; "
            f"original owner selector {lineage['root_selector_id']}."),
        "attempt_id": attempt_id,
        "failed_hypothesis": ("The current PR passes independent QA" if "qa_status_id" in trigger
                              else "The current PR implementation passes validation"),
        "result_summary": failure.result_summary[:512],
        "repair_context": "ci-diagnosis",
    }, pr_number=pr, head_sha=head, linked_issue_number=issue)
    claim = hashlib.sha256(json.dumps(
        # One claim per HEAD, not per run ID. Multiple red reruns on the
        # same published commit must never buy multiple provider launches.
        [GITHUB_REPOSITORY, pr, head, lineage["root_selector_id"]],
        separators=(",", ":")).encode()).hexdigest()
    if transport.read_pull(pr)["head"]["sha"] != head:
        raise AutoRepairBlocked("auto-repair-head-changed")
    return {"state": "auto-repair-verified", "pr_number": pr,
            "issue_number": issue, "head_sha": head, **trigger, "attempt_id": attempt_id,
            "root_selector_id": lineage["root_selector_id"],
            "iteration": lineage["iteration"] + 1,
            "claim_ref": "refs/heads/agent-os-auto-repairs/" + claim,
            "request_body": request_body, "merge_authorized": False}


def _transport() -> GitHubRestTransport:
    return GitHubRestTransport(
        UrllibHttpClient(timeout=20, max_response_bytes=4 * 1024 * 1024),
        repository=GITHUB_REPOSITORY, token_source=env_token_source())


def _read(path: str, *, max_bytes: int = 65536) -> dict:
    raw = Path(path).read_bytes()
    if not 0 < len(raw) <= max_bytes:
        raise AutoRepairBlocked("auto-repair-receipt-invalid")
    value = json.loads(raw)
    if type(value) is not dict:
        raise AutoRepairBlocked("auto-repair-receipt-invalid")
    return value


def _current(event: dict, transport, receipt: dict) -> dict:
    current = plan(event, transport)
    if current != receipt:
        raise AutoRepairBlocked("auto-repair-plan-changed")
    return current


def post_request(event: dict, transport, receipt: dict, source_sha: str) -> dict:
    _current(event, transport, receipt)
    if (type(source_sha) is not str or _SHA.fullmatch(source_sha) is None
            or transport.read_branch_head(
                receipt["claim_ref"].removeprefix("refs/heads/")) != source_sha):
        raise AutoRepairBlocked("auto-repair-claim-unverified")
    comment_id = transport.post_pr_request(
        receipt["pr_number"], receipt["request_body"],
        verify_current=lambda: _current(event, transport, receipt))
    record = transport.read_comment(comment_id)
    if (record.get("body") != receipt["request_body"]
            or record.get("user", {}).get("id") != DEFAULT_ALLOWED_ACTOR_ID
            or record.get("created_at") != record.get("updated_at")):
        raise AutoRepairBlocked("auto-repair-owner-post-unverified")
    return {"request_comment_id": comment_id,
            "pr_number": receipt["pr_number"], "head_sha": receipt["head_sha"],
            "attempt_id": receipt["attempt_id"]}


def selector(event: dict, transport, receipt: dict, request_id: int) -> str:
    _current(event, transport, receipt)
    request = transport.read_comment(request_id)
    if request.get("body") != receipt["request_body"]:
        raise AutoRepairBlocked("auto-repair-request-changed")
    verify_producer(
        transport, transport.gate_reader(), thread=receipt["pr_number"],
        kind="pr", request_id=request_id,
        request_created=request["created_at"], request_body=request["body"],
        selector_created=datetime.now(timezone.utc).isoformat(),
        expected_operation="failed-repair",
        expected_attempt_id=receipt["attempt_id"])
    # A producer result is not permission until GitHub has observed this
    # exact head and the shared admission evaluator accepts the request.
    # Wait in the workflow instead of posting a selector that immediately fails.
    from . import ckr6_mutation_gate as gate
    issue, branch = _pr_binding(
        transport.read_pull(receipt["pr_number"]),
        receipt["pr_number"], receipt["head_sha"])
    admission = gate.run_gate(
        reader=transport.gate_reader(), repository=GITHUB_REPOSITORY,
        issue_number=issue, pr_number=receipt["pr_number"],
        head_repository=GITHUB_REPOSITORY, head_branch=branch,
        head_sha=receipt["head_sha"])
    if (admission.admitted is not True
            or admission.operation != "failed-repair"
            or admission.request_comment_id != request_id
            or admission.status not in ("sufficient", "not-needed")):
        raise AutoRepairBlocked("auto-repair-admission-pending")
    return prepare_chat_writer_entry(
        calling_agent="chatgpt", pr_number=receipt["pr_number"],
        linked_issue_number=receipt["issue_number"],
        head_sha=receipt["head_sha"], request_comment_id=request_id,
        transport=transport, repair_attempt_id=receipt["attempt_id"],
    ).selector_comment


def post_selector(event: dict, transport, receipt: dict, request_id: int,
                  command: str) -> dict:
    if selector(event, transport, receipt, request_id) != command:
        raise AutoRepairBlocked("auto-repair-selector-changed")

    def current() -> None:
        if selector(event, transport, receipt, request_id) != command:
            raise AutoRepairBlocked("auto-repair-selector-changed")

    comment_id = transport.post_pr_request(
        receipt["pr_number"], command, verify_current=current)
    posted = transport.read_comment(comment_id)
    actor = posted.get("user") if isinstance(posted, dict) else None
    if (not isinstance(posted, dict) or posted.get("id") != comment_id
            or posted.get("body") != command
            or posted.get("created_at") != posted.get("updated_at")
            or not isinstance(actor, dict)
            or actor.get("id") != DEFAULT_ALLOWED_ACTOR_ID
            or actor.get("login") != DEFAULT_ALLOWED_ACTOR):
        raise AutoRepairBlocked("auto-repair-selector-post-unverified")
    return {"state": "auto-repair-queued", "selector_comment_id": comment_id,
            "pr_number": receipt["pr_number"],
            "attempt_id": receipt["attempt_id"], "merge_authorized": False}


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "plan", "verify-owner", "post-request", "selector", "post-selector"))
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH", ""))
    for artifact in ("receipt", "request", "selector"):
        parser.add_argument(f"--{artifact}")
    return parser


def _execute_command(args: argparse.Namespace, event: dict,
                     transport: GitHubRestTransport) -> dict:
    """Execute the chosen hosted repair command; parsing stays in main."""
    if args.command == "plan":
        return plan(event, transport)
    if args.command == "verify-owner":
        transport._verified_owner_token()
        return {"state": "owner-delegation-verified"}

    receipt = _read(args.receipt)
    if args.command == "post-request":
        return post_request(event, transport, receipt,
                            os.environ.get("GITHUB_SHA", ""))
    request_id = _read(args.request)["request_comment_id"]
    if args.command == "selector":
        return {"selector": selector(event, transport, receipt, request_id)}
    return post_selector(event, transport, receipt, request_id,
                         _read(args.selector)["selector"])


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    try:
        event, transport = _read(args.event, max_bytes=1024 * 1024), _transport()
        output = _execute_command(args, event, transport)
        print(json.dumps(output, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc)
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,99}", reason):
            reason = "auto-repair-evidence-unavailable"
        print(json.dumps({"state": "blocked", "reason": reason}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
