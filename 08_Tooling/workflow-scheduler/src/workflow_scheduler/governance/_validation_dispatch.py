"""Shared core for the bounded validation-workflow dispatchers (#2410)."""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from pathlib import Path
from dataclasses import dataclass
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Protocol

from ._json_evidence import write_json

VALIDATION_WORKFLOW_FILE = "agent-os-validation.yml"
RECEIPT_SCHEMA_VERSION = "1.0"
CORRELATION_SKEW = timedelta(seconds=10)
# A completed run with one of these conclusions did not produce validation
# evidence and may be retried; any other terminal conclusion (success,
# skipped, neutral, ...) is final for that dispatch identity.
RETRYABLE_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "startup_failure"}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PullRequestState:
    state: str
    draft: bool
    base_ref: str
    base_sha: str | None = None
    head_ref: str | None
    head_sha: str | None
    head_repo_full_name: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRunSummary:
    run_id: int
    url: str
    head_sha: str
    title: str = ""
    created_at: datetime
    status: str | None
    conclusion: str | None


def failure_reasons(code: str, exc: Exception) -> list[str]:
    """Primary reason code plus an HTTP status detail when the error carries one."""
    detail = " ".join(str(exc).split())[:300]
    print(f"{code}: {type(exc).__name__}: {detail}", file=sys.stderr)
    status = getattr(exc, "status", None)
    if type(status) is int and 100 <= status <= 599:
        return [code, f"{code}-http-{status}"]
    return [code]


def reason_codes(checks: Iterable[tuple[bool, str]]) -> list[str]:
    """Fail-closed reason codes for every failed check, in check order."""
    return [reason for failed, reason in checks if failed]


def pr_state_reasons(
    pr: Any,
    *,
    expected_draft: bool,
    draft_reason: str,
    expected_head_sha: str,
    repository: str,
    base_checks: Iterable[tuple[bool, str]] = (),
    extra_checks: Iterable[tuple[bool, str]] = (),
) -> list[str]:
    """Common live-PR admission checks shared by both dispatchers."""
    return reason_codes(
        [
            (pr.state != "open", "pr-not-open"),
            (bool(pr.draft) is not expected_draft, draft_reason),
            (pr.base_ref != "main", "pr-base-not-main"),
            *base_checks,
            (not pr.head_ref, "pr-head-ref-missing"),
            (
                pr.head_repo_full_name is None
                or pr.head_repo_full_name.casefold() != repository.casefold(),
                "pr-head-fork-not-supported",
            ),
            (pr.head_sha != expected_head_sha, "pr-head-mismatch"),
            *extra_checks,
        ]
    )


def select_duplicate_run(identity_runs: list, limit: int, limit_reason: str):
    """Decide whether earlier runs for one dispatch identity block a new one."""
    for run in identity_runs:
        if run.status != "completed":
            return run, ["duplicate-active-run"]
    for run in identity_runs:
        if run.conclusion not in RETRYABLE_CONCLUSIONS:
            return run, ["duplicate-dispatch-prevented"]
    if len(identity_runs) >= limit:
        return identity_runs[0], [limit_reason]
    return None, []


def correlate_run(identity_runs: list, dispatched_at: datetime, exclude_run_ids=frozenset()):
    """Bind the dispatch to exactly one created run, failing closed otherwise."""
    window_start = dispatched_at - CORRELATION_SKEW
    candidates = [
        run
        for run in identity_runs
        if run.created_at >= window_start and run.run_id not in exclude_run_ids
    ]
    if len(candidates) == 1:
        return "correlated", candidates[0]
    if not candidates:
        return "run-not-found", None
    return "run-ambiguous", None


def base_receipt(
    transport: dict,
    *,
    operation: str,
    identity_fields: dict,
) -> dict:
    """Receipt skeleton shared by both dispatchers."""
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "operation": operation,
        "workflow": VALIDATION_WORKFLOW_FILE,
        "repository": transport.get("repository"),
        "issue_number": transport.get("issue_number"),
        "comment_id": transport.get("comment_id"),
        "actor": transport.get("actor"),
        "trigger_id": transport.get("logical_trigger_id_or_none"),
        **identity_fields,
        "observed_head_sha": None,
        "head_ref": None,
        "decision": "blocked",
        "reason_codes": [],
        "run_id_or_none": None,
        "run_url_or_none": None,
        "run_status_or_none": None,
        "run_conclusion_or_none": None,
        "dispatched_at_or_none": None,
        "validation_executed": False,
    }


def _record_run(receipt: dict, run: Any) -> None:
    receipt["run_id_or_none"] = run.run_id
    receipt["run_url_or_none"] = run.url
    receipt["run_status_or_none"] = run.status
    receipt["run_conclusion_or_none"] = run.conclusion


def dispatch_and_correlate(
    receipt: dict,
    *,
    prior_runs: list,
    duplicate: Any | None,
    duplicate_reasons: list[str],
    limit_reason: str,
    list_runs: Callable[[], list],
    create_dispatch: Callable[[], None],
    correlate: Callable, dispatched_at=None, poll_attempts: int = 10,
    poll_interval_seconds: float = 6.0, sleeper=None,
) -> dict:
    """Duplicate refusal, one dispatch, and run correlation for a receipt."""
    if duplicate is not None:
        receipt["decision"] = (
            "blocked" if duplicate_reasons == [limit_reason] else "duplicate"
        )
        receipt["reason_codes"] = duplicate_reasons
        _record_run(receipt, duplicate)
        return receipt

    dispatch_time = dispatched_at or datetime.now(timezone.utc)
    receipt["dispatched_at_or_none"] = dispatch_time.isoformat()
    try:
        create_dispatch()
    except Exception as exc:  # dispatch transport failure: no run identity claimed
        receipt["reason_codes"] = failure_reasons("dispatch-failed", exc)
        return receipt

    preexisting = frozenset(run.run_id for run in prior_runs)
    outcome = "run-not-found"
    run = None
    for attempt in range(max(1, poll_attempts)):
        try:
            runs = list_runs()
        except Exception as exc:
            receipt["decision"] = "correlation-failed"
            receipt["reason_codes"] = failure_reasons("run-lookup-failed", exc)
            return receipt
        outcome, run = correlate(runs, dispatch_time, preexisting)
        if outcome == "correlated" or outcome == "run-ambiguous":
            break
        if attempt < poll_attempts - 1:
            (sleeper or time.sleep)(poll_interval_seconds)
    if outcome != "correlated" or run is None:
        receipt["decision"] = "correlation-failed"
        receipt["reason_codes"] = [outcome]
        return receipt

    receipt["decision"] = "dispatched"
    receipt["reason_codes"] = ["dispatch-correlated"]
    _record_run(receipt, run)
    return receipt


def pull_request_state(pr: Any, factory: Callable[..., Any], **extra: Any) -> Any:
    """Project a PyGithub pull request into a shared state record."""
    return factory(
        state=pr.state,
        draft=bool(pr.draft),
        base_ref=pr.base.ref,
        head_ref=pr.head.ref,
        head_sha=pr.head.sha,
        head_repo_full_name=pr.head.repo.full_name if pr.head.repo else None,
        **extra,
    )


def run_summaries(
    runs: Iterable, *, limit: int, include_title: bool = False
) -> list[WorkflowRunSummary]:
    """Project PyGithub workflow runs into a dispatcher's summary records."""
    return [
        WorkflowRunSummary(
            run_id=run.id,
            url=run.html_url,
            head_sha=run.head_sha,
            **({"title": run.display_title or ""} if include_title else {}),
            created_at=run.created_at,
            status=run.status,
            conclusion=run.conclusion,
        )
        for run in itertools.islice(runs, limit)
    ]


def create_dispatch_or_raise(workflow: Any, ref: str, inputs: dict) -> None:
    """Create one workflow dispatch; a refused creation is a failure."""
    if not workflow.create_dispatch(ref, inputs):
        raise RuntimeError("workflow dispatch was not accepted")


def admit_transport(transport, receipt, expected_reason, required_types, extra_ok=True):
    """Accepted-envelope and exact-type identity gate for a receipt."""
    if (
        transport.get("status") != "accepted"
        or transport.get("reason") != expected_reason
        or type(receipt["repository"]) is not str
        or not extra_ok
        or any(type(receipt[key]) is not kind for key, kind in required_types.items())
    ):
        receipt["reason_codes"] = ["transport-not-accepted"]
        return False
    return True


def lookup_pull_request(receipt: dict, client: Any, pr_number: int) -> Any | None:
    """Live PR lookup recorded on the receipt; failure fails closed."""
    try:
        pr = client.get_pull_request(pr_number)
    except Exception as exc:
        receipt["reason_codes"] = failure_reasons("pr-lookup-failed", exc)
        return None
    receipt["observed_head_sha"] = pr.head_sha
    receipt["head_ref"] = pr.head_ref
    return pr


def list_prior_runs(receipt: dict, list_runs: Callable[[], list]) -> list | None:
    """Prior dispatch runs; a lookup failure fails closed on the receipt."""
    try:
        return list_runs()
    except Exception as exc:
        receipt["reason_codes"] = failure_reasons("run-lookup-failed", exc)
        return None


class DispatchClientBase(Protocol):
    """The GitHub surface every bounded dispatcher may touch."""

    def get_pull_request(self, pr_number: int) -> PullRequestState: ...


class ValidationWorkflowClient:
    """Thin PyGithub client for the one hardcoded validation workflow."""

    include_base_sha = False

    def __init__(self, repository: str, token: str) -> None:
        from github import Github  # imported lazily so tests need no PyGithub

        self._repo = Github(token).get_repo(repository)
        self._workflow = self._repo.get_workflow(VALIDATION_WORKFLOW_FILE)

    def get_pull_request(self, pr_number: int) -> PullRequestState:
        pr = self._repo.get_pull(pr_number)
        extra = {"base_sha": pr.base.sha} if self.include_base_sha else {}
        return pull_request_state(pr, PullRequestState, **extra)

    def list_dispatch_runs(
        self, *, branch: str, limit: int, include_title: bool = False
    ) -> list[WorkflowRunSummary]:
        return run_summaries(
            self._workflow.get_runs(event="workflow_dispatch", branch=branch),
            limit=limit,
            include_title=include_title,
        )


def dispatch_parser(doc, specs):
    """Argument parser for one dispatcher CLI from (flag, kwargs) specs."""
    parser = argparse.ArgumentParser(description=doc)
    for flag, kwargs in specs:
        parser.add_argument(flag, **kwargs)
    return parser


def load_transport_token(transport_path):
    """Read the transport envelope and require the dispatch token."""
    transport = json.loads(Path(transport_path).read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise ValueError("GITHUB_TOKEN is required for dispatch mode")
    return transport, token


def emit_receipt(output_path, receipt) -> int:
    """Persist one receipt, echo it to stdout, and report CLI success."""
    write_json(Path(output_path), receipt)
    print(json.dumps(receipt, sort_keys=True))
    return 0
