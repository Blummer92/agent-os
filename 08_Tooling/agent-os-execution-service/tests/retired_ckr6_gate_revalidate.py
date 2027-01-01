"""Historical post-commit revalidator preserved only for retired-contract tests.

This lane never manufactures an initial workflow run, a check, or admission.
Learning-only comments and unbound issue-level preflights are not PR mutations.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping

from agent_os_execution_service.ckr6_github_bridge import (
    CKR6_PRODUCER_ACCOUNT_ID as BOT_ID,
    CKR6_RESULT_MARKER as RESULT_MARKER,
    envelope_from_event,
    parse_ckr6_result_comment,
)
from agent_os_execution_service.ckr6_github_reader import (
    _MAX_RESPONSE_BYTES, _COMMENT_PAGE_SIZE as COMMENT_PAGE_SIZE,
    _MAX_COMMENT_PAGES as MAX_COMMENT_PAGES, read_bounded_comment_pages,
)

# Target interpretation is owned by the gate this lane reruns; never keep a
# second, divergent PR/head grammar here.
from agent_os_execution_service.ckr6_mutation_gate import (
    BOUNDARY_OPERATIONS as MUTATION_OPERATIONS,
    DEFAULT_ALLOWED_ACTOR_ID as OWNER_ID,
    _HEAD_REFERENCE_RE as SHA_REFERENCE,
    _PR_TARGET_RE as PR_REFERENCE,
    _linked_issue_from_pr_body,
    _pr_parent_issue,
    _trusted_boundary_requests,
    _request_applies_to_pr,
)

REPO = "Blummer92/agent-os"
WORKFLOW = "agent-os-ckr6-mutation-gate.yml"
ISSUE_URL = "https://api.github.com/repos/" + REPO + "/issues/"
# The exact-head gate runs an independent baseline comparison with a 30-minute
# job ceiling plus setup. The postback revalidator must outlive that bounded
# job without polling indefinitely or issuing premature reruns (#4343).
# Only the boundary verdict reads owner comments. The full-suite comparison
# and focused QA jobs of the SAME run are bound to the same event payload
# (exact base, exact head, same workflow revision) and read no comments, so a
# comment-driven re-evaluation reruns this one job and keeps their results
# (#3690: the whole-run rerun repeated a ~7 minute suite on an unchanged head).
GATE_JOB_NAME = "CKR6 mutation boundary gate"
GATE_POLL_INTERVAL_SECONDS = 20
MAX_GATE_POLL_READS = 110  # at most 109 sleeps: 36 minutes 20 seconds


class RevalidationBlocked(ValueError):
    """Finite reason only: never include untrusted GitHub response text."""

    ALLOWED = frozenset({
        "request-provenance-unverified", "request-envelope-invalid",
        "target-pr-ambiguous", "target-head-ambiguous", "target-head-mismatch",
        "pr-linkage-unverified", "pr-head-unavailable", "pr-state-unavailable",
        "gate-run-missing", "gate-run-association-unverified",
        "gate-run-population-incomplete", "gate-run-invalid",
        "rerun-permission-denied", "rerun-request-failed", "github-read-failed",
        "result-not-returned", "result-provenance-unverified", "gate-run-in-progress",
    })

    def __init__(self, code: str):
        super().__init__(code if code in self.ALLOWED else "github-read-failed")


def triggered(event):
    if not isinstance(event, dict):
        return False
    repo, issue, comment = event.get("repository"), event.get("issue"), event.get("comment")
    if not all(isinstance(x, dict) for x in (repo, issue, comment)):
        return False
    if repo.get("full_name") != REPO or type(issue.get("number")) is not int or issue["number"] <= 0:
        return False
    if issue.get("pull_request") is not None and not isinstance(issue["pull_request"], dict):
        return False
    user, body = comment.get("user"), comment.get("body")
    if not isinstance(user, dict) or not isinstance(body, str):
        return False
    return (
        (user.get("id") == OWNER_ID and body.startswith("/agent-os ckr6 "))
        or (user.get("id") == BOT_ID and body.startswith(RESULT_MARKER + "\n"))
    )


def api(method, endpoint, token):
    req = urllib.request.Request(
        "https://api.github.com/repos/" + REPO + endpoint,
        data=b"{}" if method == "POST" else None,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            if method == "POST":
                if response.status != 201:
                    raise RevalidationBlocked("rerun-request-failed")
                return None
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise RevalidationBlocked("github-read-failed")
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if method == "POST":
            raise RevalidationBlocked(
                "rerun-permission-denied" if exc.code in (401, 403) else "rerun-request-failed"
            ) from None
        raise RevalidationBlocked("github-read-failed") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeError):
        raise RevalidationBlocked("rerun-request-failed" if method == "POST" else "github-read-failed") from None


def _unedited_comment(comment):
    return (
        isinstance(comment, dict)
        and isinstance(comment.get("id"), int) and not isinstance(comment["id"], bool)
        and isinstance(comment.get("created_at"), str)
        and comment["created_at"] == comment.get("updated_at")
    )


def _parse_owner_request(event, comment):
    if not _unedited_comment(comment):
        raise RevalidationBlocked("request-provenance-unverified")
    user = comment.get("user", {})
    if user.get("id") != OWNER_ID or user.get("login") != "Blummer92":
        raise RevalidationBlocked("request-provenance-unverified")
    try:
        return envelope_from_event(
            {**event, "comment": comment}, expected_repository=REPO, allowed_actor="Blummer92"
        )
    except (ValueError, TypeError):
        raise RevalidationBlocked("request-envelope-invalid") from None


def _request_for_event(event, token):
    """Return a validated request envelope or None for learning-only results.

    Bot payloads do not decide targets. Read back the correlated owner's request
    through the authenticated GitHub API before routing any rerun.
    """
    comment = event["comment"]
    if not _unedited_comment(comment):
        raise RevalidationBlocked("request-provenance-unverified")
    if comment["user"]["id"] == OWNER_ID:
        return _parse_owner_request(event, comment)
    try:
        result = parse_ckr6_result_comment(comment["body"])
    except (ValueError, TypeError):
        raise RevalidationBlocked("request-envelope-invalid") from None
    if result.get("operation") not in MUTATION_OPERATIONS:
        return None
    if result.get("repository") != REPO or result.get("issue_number") != event["issue"]["number"]:
        raise RevalidationBlocked("request-provenance-unverified")
    request_id = result.get("request_comment_id")
    if type(request_id) is not int or request_id <= 0:
        raise RevalidationBlocked("request-provenance-unverified")
    request = api("GET", f"/issues/comments/{request_id}", token)
    if not isinstance(request, dict) or request.get("id") != request_id:
        raise RevalidationBlocked("request-provenance-unverified")
    number = event["issue"]["number"]
    kind = "pull" if isinstance(event["issue"].get("pull_request"), dict) else "issues"
    expected_html = f"https://github.com/{REPO}/{kind}/{number}#issuecomment-{request_id}"
    if request.get("issue_url") != ISSUE_URL + str(number) or request.get("html_url") != expected_html:
        raise RevalidationBlocked("request-provenance-unverified")
    envelope = _parse_owner_request(event, request)
    if envelope.operation != result["operation"]:
        raise RevalidationBlocked("request-provenance-unverified")
    return envelope


def _target(event, token):
    """One exact PR + exact SHA; never census linked issue PRs."""
    envelope = _request_for_event(event, token)
    if envelope is None or envelope.operation not in MUTATION_OPERATIONS:
        return None, "learning-operation"
    reference = envelope.task_reference
    shas = {match.group(0).lower() for match in SHA_REFERENCE.finditer(reference)}
    if not shas:
        return None, "no-head-bound-request"
    if len(shas) != 1:
        raise RevalidationBlocked("target-head-ambiguous")
    sha = next(iter(shas))
    number = event["issue"]["number"]
    if isinstance(event["issue"].get("pull_request"), dict):
        return (number, sha), None
    numbers = {int(match.group(1) or match.group(2)) for match in PR_REFERENCE.finditer(reference)}
    if not numbers:
        return None, "no-applicable-pr"
    if len(numbers) != 1:
        raise RevalidationBlocked("target-pr-ambiguous")
    return (next(iter(numbers)), sha), None


def current_targets(event, token):
    """Compatibility surface; one explicit current-head target or none."""
    if not triggered(event):
        return []
    target, _ = _target(event, token)
    return [target[0]] if target is not None else []


def is_runnable_gate_outcome(run: Mapping[str, object]) -> bool:
    """An existing gate must complete a real success/failure to be rerunnable."""
    return run.get("status") == "completed" and run.get("conclusion") in ("success", "failure")


def select_run(pr, listing):
    head = pr.get("head")
    if pr.get("state") != "open" or not isinstance(head, dict):
        return None
    repo = head.get("repo")
    if not isinstance(repo, dict) or repo.get("full_name") != REPO:
        return None
    sha, branch = head.get("sha"), head.get("ref")
    if not isinstance(sha, str) or SHA_REFERENCE.fullmatch(sha) is None:
        raise RevalidationBlocked("pr-head-unavailable")
    if not isinstance(branch, str) or not branch:
        raise RevalidationBlocked("pr-head-unavailable")
    if not isinstance(listing, dict) or not isinstance(listing.get("workflow_runs"), list):
        raise RevalidationBlocked("gate-run-invalid")
    rows = listing["workflow_runs"]
    count = listing.get("total_count")
    if len(rows) >= 100 or (type(count) is int and count != len(rows)):
        raise RevalidationBlocked("gate-run-population-incomplete")
    matches = []
    association_unverified = False
    for run in rows:
        if not isinstance(run, dict):
            raise RevalidationBlocked("gate-run-invalid")
        if run.get("head_sha") != sha or run.get("head_branch") != branch or run.get("event") != "pull_request":
            continue
        if run.get("path") != ".github/workflows/" + WORKFLOW:
            continue
        associations = run.get("pull_requests")
        if not isinstance(associations, list):
            raise RevalidationBlocked("gate-run-association-unverified")
        if not any(isinstance(x, dict) and x.get("number") == pr.get("number") for x in associations):
            association_unverified = True
            continue
        rid = run.get("id")
        if type(rid) is not int or rid <= 0 or not isinstance(run.get("created_at"), str):
            raise RevalidationBlocked("gate-run-invalid")
        matches.append((run["created_at"], rid))
    if matches:
        return max(matches)[1]
    if association_unverified:
        raise RevalidationBlocked("gate-run-association-unverified")
    return None



def _completed_result_for_owner(event, token):
    """Read back one correlated bot receipt; do not trust job success alone."""
    comment = event["comment"]
    if not _unedited_comment(comment) or comment.get("user", {}).get("id") != OWNER_ID:
        raise RevalidationBlocked("request-provenance-unverified")
    request_id = comment["id"]
    number = event["issue"]["number"]
    since = urllib.parse.quote(comment["created_at"], safe="")
    def fetch_page(page):
        return api(
            "GET",
            f"/issues/{number}/comments?per_page={COMMENT_PAGE_SIZE}&since={since}&page={page}",
            token,
        )
    try:
        listing = read_bounded_comment_pages(fetch_page, require_unique_ids=True)
    except ValueError:
        raise RevalidationBlocked("result-provenance-unverified") from None
    matching = []
    for item in listing:
        user = item.get("user")
        if not isinstance(user, dict) or type(user.get("id")) is not int:
            raise RevalidationBlocked("result-provenance-unverified")
        if user["id"] != BOT_ID or not _unedited_comment(item):
            continue
        try:
            result = parse_ckr6_result_comment(item.get("body"))
        except (ValueError, TypeError):
            continue
        if (result.get("request_comment_id") != request_id
                or result.get("issue_number") != number
                or result.get("repository") != REPO):
            continue
        if item["created_at"] < comment["created_at"]:
            continue
        matching.append({**result, "receipt_created_at": item["created_at"]})
    if len(matching) != 1:
        raise RevalidationBlocked(
            "result-not-returned" if not matching else "result-provenance-unverified"
        )
    envelope = _parse_owner_request(event, comment)
    if matching[0].get("operation") != envelope.operation:
        raise RevalidationBlocked("result-provenance-unverified")
    if envelope.operation == "failed-repair" and matching[0].get("attempt_id") != envelope.attempt_id:
        raise RevalidationBlocked("result-provenance-unverified")
    return matching[0]


def _request_is_still_latest(event, token, pr):
    """Mirror the gate's newest trusted applicable request across both threads.

    A request on the linked issue and a request on the PR conversation have
    equal precedence in the landing gate. Missing or incomplete bounded reads
    cannot license a rerun. This does not accept a request or admit mutation.
    """
    number = pr["number"]
    request_thread = event["issue"]["number"]
    try:
        parent = _pr_parent_issue(pr, number)
    except (TypeError, ValueError):
        raise RevalidationBlocked("pr-linkage-unverified") from None

    if parent is not None and request_thread not in (parent, number):
        raise RevalidationBlocked("pr-linkage-unverified")
    threads = [(number, "pr")]
    if parent is not None:
        threads.append((parent, "issue"))
    elif request_thread != number:
        raise RevalidationBlocked("pr-linkage-unverified")

    candidates = []
    try:
        for thread_number, target_kind in threads:
            def fetch_page(page):
                return api(
                    "GET",
                    f"/issues/{thread_number}/comments?per_page={COMMENT_PAGE_SIZE}&page={page}",
                    token,
                )

            comments = read_bounded_comment_pages(fetch_page, require_unique_ids=True)
            candidates.extend(
                candidate for candidate in _trusted_boundary_requests(
                    comments,
                    repository=REPO,
                    thread_number=thread_number,
                    target_kind=target_kind,
                    allowed_actor="Blummer92",
                    allowed_actor_id=OWNER_ID,
                ) if _request_applies_to_pr(candidate, number)
            )
    except (TypeError, ValueError):
        raise RevalidationBlocked("request-provenance-unverified") from None
    if not candidates:
        raise RevalidationBlocked("request-provenance-unverified")
    newest = max(candidates, key=lambda item: (item.created_at, item.comment_id))
    return newest.comment_id == event["comment"]["id"]


def _verify_current_target(pr, token, *, number, sha, issue):
    """Reacquire mutable PR identity after polling; never use old head state."""
    current = api("GET", f"/pulls/{number}", token)
    if not isinstance(current, dict) or current.get("number") != number:
        raise RevalidationBlocked("pr-state-unavailable")
    if current.get("state") != "open":
        raise RevalidationBlocked("pr-state-unavailable")
    current_head = current.get("head")
    previous_head = pr.get("head")
    if not isinstance(current_head, dict) or not isinstance(previous_head, dict):
        raise RevalidationBlocked("pr-head-unavailable")
    repo = current_head.get("repo")
    if not isinstance(repo, dict) or repo.get("full_name") != REPO:
        raise RevalidationBlocked("pr-head-unavailable")
    if current_head.get("sha") != sha or current_head.get("ref") != previous_head.get("ref"):
        raise RevalidationBlocked("target-head-mismatch")
    try:
        previous_parent = _pr_parent_issue(pr, number)
        current_parent = _pr_parent_issue(current, number)
    except (TypeError, ValueError):
        raise RevalidationBlocked("pr-linkage-unverified") from None
    if previous_parent != current_parent or (issue != number and current_parent != issue):
        raise RevalidationBlocked("pr-linkage-unverified")
    return current


def _parse_time(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        return datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None


def evaluate(event, token, *, postback_complete=False):
    """Non-admission disposition for reporting; only an exact match may rerun."""
    if not triggered(event):
        return {"disposition": "not-applicable", "reason_code": "event-not-eligible", "run_ids": []}
    target, reason = _target(event, token)
    receipt = None
    if postback_complete and target is not None:
        receipt = _completed_result_for_owner(event, token)
    if target is None:
        return {"disposition": "not-applicable", "reason_code": reason, "run_ids": []}
    number, sha = target
    pr = api("GET", f"/pulls/{number}", token)
    if not isinstance(pr, dict) or pr.get("number") != number:
        raise RevalidationBlocked("pr-state-unavailable")
    if pr.get("state") == "closed":
        return {"disposition": "not-applicable", "reason_code": "pr-closed", "run_ids": []}
    if pr.get("state") != "open":
        raise RevalidationBlocked("pr-state-unavailable")
    head = pr.get("head")
    if (not isinstance(head, dict) or not isinstance(head.get("repo"), dict)
            or head["repo"].get("full_name") != REPO):
        raise RevalidationBlocked("pr-head-unavailable")
    if head.get("sha") != sha:
        raise RevalidationBlocked("target-head-mismatch")
    if not isinstance(event["issue"].get("pull_request"), dict):
        try:
            linked = _linked_issue_from_pr_body(pr.get("body"))
        except (ValueError, TypeError):
            raise RevalidationBlocked("pr-linkage-unverified") from None
        if linked != event["issue"]["number"]:
            raise RevalidationBlocked("pr-linkage-unverified")
    query = urllib.parse.urlencode({"head_sha": sha, "event": "pull_request", "per_page": 100})
    runs = api("GET", f"/actions/workflows/{WORKFLOW}/runs?{query}", token)
    run_id = select_run(pr, runs)
    if run_id is None:
        raise RevalidationBlocked("gate-run-missing")
    if postback_complete:
        # Wait only for this verified exact-head run. Its full-suite job can
        # validly take 30 minutes plus setup; the finite window below covers
        # that bound, rather than mistaking an in-flight suite for failure.
        # No rerun is posted while the gate remains active.
        first_attempt = None
        for poll_index in range(MAX_GATE_POLL_READS):
            run = api("GET", f"/actions/runs/{run_id}", token)
            if (not isinstance(run, dict) or type(run.get("id")) is not int
                    or run["id"] != run_id
                    or type(run.get("run_attempt")) is not int
                    or run["run_attempt"] < 1):
                raise RevalidationBlocked("gate-run-invalid")
            attempt = run["run_attempt"]
            if first_attempt is None:
                first_attempt = attempt
            elif attempt != first_attempt:
                # An independently started rerun changed the gate while
                # polling; never POST based on a different attempt.
                raise RevalidationBlocked("gate-run-invalid")
            state = run.get("status")
            if state == "completed":
                if not is_runnable_gate_outcome(run):
                    raise RevalidationBlocked("gate-run-invalid")
                break
            if state not in {"queued", "in_progress", "waiting", "pending", "requested"}:
                raise RevalidationBlocked("gate-run-invalid")
            if poll_index == MAX_GATE_POLL_READS - 1:
                raise RevalidationBlocked("gate-run-in-progress")
            time.sleep(GATE_POLL_INTERVAL_SECONDS)
        else:
            raise RevalidationBlocked("gate-run-in-progress")
        # Receipt-correlated idempotency on the START of the latest gate
        # attempt (run_started_at is the latest attempt's start; created_at
        # is not). An attempt that started before this request's result
        # receipt may not have seen it, even when it finished after the
        # receipt (straddle), so it is rerun once. An attempt that started
        # after the receipt was triggered by it (or a later event) and is
        # not rerun again. Equal or unparseable timestamps are ambiguous at
        # the API's one-second resolution and fail closed. This is bounded
        # to one rerun per receipt, never a proof that the gate saw it.
        receipt_at = _parse_time(receipt.get("receipt_created_at") if isinstance(receipt, dict) else None)
        started_at = _parse_time(run.get("run_started_at"))
        if receipt_at is None or started_at is None or started_at == receipt_at:
            raise RevalidationBlocked("gate-run-invalid")
        if started_at > receipt_at:
            return {"disposition": "not-applicable", "reason_code": "already-rerun", "run_ids": []}
        # Polling may span another owner request, a PR edit or a new head.
        # Reacquire those mutable facts immediately before the one POST.
        current = _verify_current_target(pr, token, number=number, sha=sha, issue=event["issue"]["number"])
        if not _request_is_still_latest(event, token, current):
            return {"disposition": "not-applicable", "reason_code": "request-superseded", "run_ids": []}
    job_id = select_gate_job(run_id, api("GET", f"/actions/runs/{run_id}/jobs?filter=latest&per_page=100", token))
    api("POST", f"/actions/jobs/{job_id}/rerun", token)
    return {"disposition": "rerun-requested", "reason_code": "exact-head-run-verified", "run_ids": [run_id]}


def select_gate_job(run_id, listing):
    """Return the one completed boundary-gate job of the verified exact-head run.

    Fails closed unless the latest-attempt job population is complete and holds
    exactly one job with the gate's name that belongs to ``run_id`` and finished
    with a real success or failure.
    """
    if not isinstance(listing, dict) or not isinstance(listing.get("jobs"), list):
        raise RevalidationBlocked("gate-run-invalid")
    jobs = listing["jobs"]
    count = listing.get("total_count")
    if len(jobs) >= 100 or type(count) is not int or count != len(jobs):
        raise RevalidationBlocked("gate-run-population-incomplete")
    matches = []
    for job in jobs:
        if not isinstance(job, dict):
            raise RevalidationBlocked("gate-run-invalid")
        if job.get("name") != GATE_JOB_NAME:
            continue
        job_id = job.get("id")
        if (type(job_id) is not int or job_id <= 0 or job.get("run_id") != run_id
                or job.get("status") != "completed"
                or job.get("conclusion") not in ("success", "failure")):
            raise RevalidationBlocked("gate-run-invalid")
        matches.append(job_id)
    if len(matches) != 1:
        raise RevalidationBlocked("gate-run-invalid")
    return matches[0]


def revalidate(event, token):
    """Compatibility wrapper used by existing tests/consumers."""
    return evaluate(event, token)["run_ids"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--postback-complete", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "")
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not token or not path:
        print(json.dumps({"disposition": "blocked", "reason_code": "github-read-failed", "rerun_count": 0}))
        return 1
    try:
        with open(path, encoding="utf-8") as f:
            event = json.load(f)
        result = evaluate(event, token, postback_complete=args.postback_complete)
    except RevalidationBlocked as exc:
        print(json.dumps({"disposition": "blocked", "reason_code": str(exc), "rerun_count": 0}))
        return 1
    except (OSError, ValueError, TypeError, KeyError):
        print(json.dumps({"disposition": "blocked", "reason_code": "github-read-failed", "rerun_count": 0}))
        return 1
    print(json.dumps({"disposition": result["disposition"],
                      "reason_code": result["reason_code"],
                      "rerun_count": len(result["run_ids"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
