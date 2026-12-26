"""Independent CKR6 producer proof for read-only GitHub Actions prewrite.

Bot-authored comments alone are insufficient. A result must match a completed
canonical default-branch CKR6 Actions run, its successful execute job, the
posted comment ID in its run-owned attestation, and the exact result bytes in
an immutable run artifact. No caller-controlled run ID grants authority.
"""
from __future__ import annotations

import datetime as datetime_types
import hashlib
import json
from datetime import datetime, timedelta, timezone
from itertools import count, islice
from typing import Any, Mapping

from .ckr6_github_bridge import (
    CKR6_RESULT_MARKER, GITHUB_REPOSITORY,
    ckr6_result_admits_boundary, parse_ckr6_result_comment,
    select_ckr6_result_comment,
)

WORKFLOW = ".github/workflows/agent-os-ckr6.yml"
MAX_PRODUCER_RUNS = 200
MAX_PRODUCER_COMMENTS = 2000
# Authenticated issue-comment triggering actor; NOT github-actions[bot] (41898282).
CKR6_TRIGGER_ACTOR_ID = 32861845
MAX_AGE = timedelta(hours=24)


class ProducerUnproven(ValueError):
    """A finite, non-sensitive refusal code."""


def utc_time(value: object) -> datetime:
    if type(value) is not str:
        raise ProducerUnproven("ckr6-producer-time-invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError("timezone missing")
        return result.astimezone(timezone.utc)
    except ValueError:
        raise ProducerUnproven("ckr6-producer-time-invalid") from None


_PRODUCER_JOB = "Execute finite CKR6 request"
_REVALIDATION_JOB = "Revalidate exact-head CKR6 gate after trusted result postback"


def _producer_job_succeeded(jobs: list, attempt: int, *, run_failed: bool) -> bool:
    if any(
        not isinstance(job, Mapping) or type(job.get("run_attempt")) is not int
        or job["run_attempt"] != attempt
        or job.get("status") != "completed"
        for job in jobs
    ):
        return False
    producers = [job for job in jobs if job.get("name") == _PRODUCER_JOB]
    if len(producers) != 1 or producers[0].get("conclusion") != "success":
        return False
    if not run_failed:
        return True
    # Postback revalidation is a separate consumer. Its failure does not
    # invalidate the exact artifacts uploaded by a successful producer job.
    unsuccessful = [job for job in jobs if job.get("conclusion") not in ("success", "skipped")]
    return (len(unsuccessful) == 1 and unsuccessful[0].get("name") == _REVALIDATION_JOB
            and unsuccessful[0].get("conclusion") == "failure")


def verify_producer(
    transport: Any, reader: Any, *,
    thread: int, kind: str, request_id: int, request_created: str,
    request_body: str, selector_created: str,
    expected_result: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    proven_result_comment_id: int | None = None,
    expected_operation: str = "issue-start",
    expected_attempt_id: str | None = None,
    expected_run_id: int | None = None,
    expected_run_attempt: int | None = None,
) -> int:
    """Return verified result comment ID, or fail without authorizing work.

    A fresh admitted CKR6 result must be evidenced by the same canonical
    producer run that *actually posted* the selected GitHub comment.

    ``proven_result_comment_id`` is a caller-held receipt of a prior full
    provenance proof in the same session for this exact request/result.
    Age, thread population, result selection, expected-result equality and
    exactly-one-record are still rechecked fresh on every call; only the
    immutable completed-run/jobs/artifact provenance reads are skipped,
    and only when the single freshly selected record is that comment.
    """
    # A run-scoped consumer must not borrow another canonical run's proof.
    # A comment-only cache cannot bind an immutable workflow attempt.
    if (expected_run_id is None) != (expected_run_attempt is None):
        raise ProducerUnproven("ckr6-producer-run-scope-invalid")
    if expected_run_id is not None:
        if (type(expected_run_id) is not int or expected_run_id < 1
                or type(expected_run_attempt) is not int or expected_run_attempt < 1):
            raise ProducerUnproven("ckr6-producer-run-scope-invalid")
        if proven_result_comment_id is not None:
            raise ProducerUnproven("ckr6-producer-run-scoped-cache-unproven")

    if (type(thread) is not int or thread < 1
            or kind not in ("issue", "pr")
            or type(request_id) is not int or request_id < 1
            or type(request_body) is not str):
        raise ProducerUnproven("ckr6-producer-request-invalid")
    selected_at = utc_time(selector_created)
    request_at = utc_time(request_created)
    if now is None:
        now = datetime.now(timezone.utc)
    if (not isinstance(now, datetime_types.datetime)
            or now.utcoffset() is None):
        raise ProducerUnproven("ckr6-producer-time-invalid")
    if not (request_at <= selected_at <= now
            and selected_at - request_at <= MAX_AGE
            and now - selected_at <= MAX_AGE):
        raise ProducerUnproven("ckr6-task-evidence-stale")

    try:
        population = reader.read_issue_comments(GITHUB_REPOSITORY, thread)
        # Select and count against the SAME finite snapshot. One-shot reader
        # iterators must not make duplicate comment detection disappear.
        comments = tuple(islice(population, MAX_PRODUCER_COMMENTS + 1))
        if len(comments) > MAX_PRODUCER_COMMENTS:
            raise ProducerUnproven("ckr6-producer-comments-incomplete")
    except ProducerUnproven:
        raise
    except (TypeError, ValueError, RuntimeError, OSError):
        raise ProducerUnproven("ckr6-producer-comments-unavailable") from None
    try:
        payload = select_ckr6_result_comment(
            comments,
            expected_request_comment_id=request_id,
            expected_request_created_at=request_created,
            expected_issue_number=thread,
            expected_repository=GITHUB_REPOSITORY,
            # F11: failed-repair producer proof selects the exact
            # operation/attempt; default preserves issue-start callers.
            expected_operation=expected_operation,
            expected_attempt_id=expected_attempt_id,
            expected_target_kind=kind,
        )
    except (ValueError, TypeError):
        raise ProducerUnproven("ckr6-producer-result-unavailable") from None
    if expected_result is not None and payload != expected_result:
        raise ProducerUnproven("ckr6-producer-result-changed")
    if not ckr6_result_admits_boundary(payload):
        raise ProducerUnproven("ckr6-producer-result-blocked")
    records = []
    for record in comments:
        if not isinstance(record, Mapping):
            continue
        body = record.get("body")
        if type(body) is not str or not body.startswith(CKR6_RESULT_MARKER + "\n"):
            continue
        try:
            if parse_ckr6_result_comment(body) == payload:
                records.append(record)
        except (ValueError, TypeError):
            pass
    # Identical re-posts are not a reason to accept unproved provenance.
    if len(records) != 1:
        raise ProducerUnproven("ckr6-producer-result-ambiguous")
    if proven_result_comment_id is not None:
        # The freshly selected trusted record already requires a positive
        # integer ID strictly newer than the request; equality proves the
        # cached ID is positive too. A second numeric bound is redundant.
        if (type(proven_result_comment_id) is not int
                or records[0].get("id") != proven_result_comment_id):
            raise ProducerUnproven("ckr6-producer-result-changed")
        return proven_result_comment_id

    request_hash = hashlib.sha256(request_body.encode()).hexdigest()
    # A producer run cannot predate its request (rechecked per run below), so
    # earlier runs would only consume the bounded, fail-closed listing.
    lower = request_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    upper = selected_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    runs: list[Mapping[str, Any]] = []
    total: int | None = None
    seen_executions: set[tuple[int, int]] = set()
    # Every accepted full page adds rows towards the bounded total, so the
    # loop ends at that total or refuses on the first inconsistent page.
    for page in count(1):
        response = transport.list_workflow_runs("agent-os-ckr6.yml", {
            "event": "issue_comment", "branch": "main",
            "created": f"{lower}..{upper}", "per_page": "100",
            "page": str(page),
        })
        if type(response) is not dict or type(response.get("workflow_runs")) is not list:
            raise ProducerUnproven("ckr6-producer-runs-unavailable")
        batch = response["workflow_runs"]
        reported = response.get("total_count")
        if (type(reported) is not int or not 0 <= reported <= MAX_PRODUCER_RUNS
                or (total is not None and reported != total)
                or len(batch) > 100 or len(runs) + len(batch) > reported
                or any(not isinstance(item, Mapping) for item in batch)):
            raise ProducerUnproven("ckr6-producer-runs-incomplete")
        total = reported
        for item in batch:
            identity = (item.get("id"), item.get("run_attempt"))
            if any(type(part) is not int for part in identity):
                continue  # Not a canonical execution; refused below.
            if identity in seen_executions:
                raise ProducerUnproven("ckr6-producer-runs-incomplete")
            seen_executions.add(identity)
        runs.extend(batch)
        if len(runs) == total:
            break
        if len(batch) < 100:
            raise ProducerUnproven("ckr6-producer-runs-incomplete")

    # Ambiguity is about distinct producer executions, not comment IDs.
    matching: set[tuple[int, int, int]] = set()
    for run in runs:
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if expected_run_id is not None and (
            run_id != expected_run_id or attempt != expected_run_attempt
        ):
            continue
        repo = run.get("repository")
        actor = run.get("actor")
        if (type(run_id) is not int or type(attempt) is not int
                or run_id < 1 or attempt < 1
                or not isinstance(repo, Mapping)
                or repo.get("full_name") != GITHUB_REPOSITORY
                or not isinstance(actor, Mapping)
                or type(actor.get("id")) is not int
                or actor["id"] != CKR6_TRIGGER_ACTOR_ID
                or run.get("path") not in (WORKFLOW, WORKFLOW + "@refs/heads/main")
                or run.get("event") != "issue_comment"
                or run.get("head_branch") != "main"
                or run.get("status") != "completed"
                or run.get("conclusion") not in ("success", "failure")):
            continue
        try:
            run_created = utc_time(run.get("created_at"))
        except ProducerUnproven:
            continue
        # Earlier workflow executions cannot have produced this request.
        if not request_at <= run_created <= selected_at:
            continue
        try:
            jobs = transport.list_run_jobs(str(run_id), attempt=attempt)
            if not _producer_job_succeeded(jobs, attempt, run_failed=run["conclusion"] == "failure"):
                continue
            proof_bytes = transport.download_run_artifact(
                str(run_id),
                name=f"agent-os-ckr6-proof-{run_id}-{attempt}",
                member="producer-attestation.json", max_bytes=4096)
            if type(proof_bytes) is not bytes or len(proof_bytes) > 4096:
                continue
            proof = json.loads(proof_bytes)
            result_bytes = transport.download_run_artifact(
                str(run_id),
                name=f"agent-os-ckr6-result-{run_id}-{attempt}",
                member="result.json", max_bytes=65536)
            if type(result_bytes) is not bytes or len(result_bytes) > 65536:
                continue
            result = json.loads(result_bytes)
        except (ValueError, UnicodeError, TypeError, KeyError, OSError):
            continue
        except Exception:
            # One producer's unavailable evidence does not establish an
            # admission. The entire read population is otherwise checked.
            continue
        if (type(proof) is not dict
                or proof.get("schema") != "agent-os-ckr6-producer-v2"
                or proof.get("repository") != GITHUB_REPOSITORY
                or proof.get("workflow") != WORKFLOW
                or type(proof.get("run_id")) is not int or proof["run_id"] != run_id
                or type(proof.get("run_attempt")) is not int or proof["run_attempt"] != attempt
                or type(proof.get("request_comment_id")) is not int
                or proof["request_comment_id"] != request_id
                or proof.get("request_created_at") != request_created
                or proof.get("request_sha256") != request_hash
                or type(proof.get("thread_number")) is not int or proof["thread_number"] != thread
                or proof.get("result_sha256") != hashlib.sha256(result_bytes).hexdigest()
                or type(proof.get("posted_comment_id")) is not int
                or proof["posted_comment_id"] != records[0].get("id")
                or type(result) is not dict
                or result != {k: v for k, v in payload.items()
                              if k != "request_comment_id"}):
            continue
        matching.add((run_id, attempt, proof["posted_comment_id"]))
        # Two distinct executions are enough to prove ambiguity. Reading the
        # remaining run-owned evidence cannot restore a unique producer.
        if len(matching) == 2:
            raise ProducerUnproven("ckr6-producer-unproven")
    if len(matching) != 1:
        raise ProducerUnproven("ckr6-producer-unproven")
    return next(iter(matching))[2]
