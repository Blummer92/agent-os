"""Bounded Ready-recovery dispatch through the governed issue-comment ingress (#2410).

Consumes an accepted ``ready-recovery`` transport envelope from
:mod:`workflow_scheduler.governance.github_issue_comment_ingress` and
performs exactly one fixed operation: dispatch the existing
``agent-os-validation.yml`` workflow in ready-recovery mode for one open,
already-Ready pull request at its exact current head, then correlate the
created run and emit a receipt.

This module is transport/dispatch only. It never marks a pull request Ready,
never merges, and never closes an issue. A dispatch acknowledgment is never
treated as validation evidence; the receipt records ``validation_executed``
as False and carries only the correlated run identity for canonical
readback.

Defense in depth, not a replacement for validation-side admission: this
module re-verifies the pull request, live main, workflow revision, source
run identity, and zero-job suppression evidence before dispatching, and it
pre-enforces the two-attempt limit from provider history. The validation
workflow independently re-verifies every one of those bindings plus the
ingress receipt provenance (see
``scripts/agent_os_ready_recovery_ingress.py``) before admitting recovery,
so a forged or stale dispatch that somehow reaches it still fails closed.
The dispatch ref is always ``main``: the validation workflow runs the
definition found on the dispatch ref, so only same-repository main heads
are admitted, and the expected workflow SHA must equal live main.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from typing import Protocol

from . import _validation_dispatch as _vd


OPERATION = "ready-recovery-validation"
GOVERNED_INVOCATION_WORKFLOW_FILE = "agent-os-governed-invocation.yml"
EXPECTED_REASON = "accepted-ready-recovery-envelope"
RECEIPT_MARKER_PREFIX = "agent-os-ready-recovery-receipt:"
MAX_RUNS_INSPECTED = 200
# Two attempts total: a completed recovery run with a retryable conclusion
# may be retried once (attempt 2).
MAX_READY_RECOVERY_ATTEMPTS = 2
_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
_TRIGGER_PATTERN = re.compile(r"issue-comment-trigger:[0-9a-f]{64}")


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceRunState:
    run_id: int
    event: str
    status: str
    conclusion: str | None
    head_sha: str
    head_branch: str
    workflow_id: int
    workflow_path: str
    pr_numbers: tuple[int, ...]
    jobs_total_count: int


class DispatchClient(_vd.DispatchClientBase, Protocol):

    def get_main_head_sha(self) -> str: ...

    def get_source_run(self, run_id: int) -> SourceRunState: ...

    def get_validation_workflow_id(self) -> int: ...

    def list_recovery_dispatch_runs(self) -> list[_vd.WorkflowRunSummary]: ...

    def create_recovery_dispatch(
        self,
        *,
        pr_number: int,
        expected_head_sha: str,
        expected_workflow_sha: str,
        expected_main_sha: str,
        source_validation_run_id: int,
        ingress_run_id: int,
        ingress_trigger_id: str,
    ) -> None: ...


def recovery_run_title(pr_number: int, expected_head_sha: str) -> str:
    """The validation workflow's run-name for a ready-recovery dispatch.

    Kept in sync with the ``run-name`` expression in
    ``agent-os-validation.yml``; the dispatch module and the validation
    workflow both count attempts by this exact title.
    """
    return f"agent-os-ready-recovery:{pr_number}:{expected_head_sha}"


def verify_pr_state(
    pr: _vd.PullRequestState,
    *,
    pr_number: int,
    expected_head_sha: str,
    expected_main_sha: str,
    live_main_sha: str,
    expected_workflow_sha: str,
    repository: str,
) -> list[str]:
    """Return fail-closed reason codes; an empty list means dispatch may proceed.

    The dispatch ref is always ``main``, so only same-repository heads are
    admitted, and the workflow revision must equal live main: a recovery
    dispatched from a stale workflow definition cannot be admitted by the
    validation workflow.
    """
    return _vd.pr_state_reasons(
        pr,
        expected_draft=False,
        draft_reason="pr-not-ready",
        expected_head_sha=expected_head_sha,
        repository=repository,
        base_checks=[(pr.base_sha != expected_main_sha, "pr-base-mismatch")],
        extra_checks=[
            (live_main_sha != expected_main_sha, "main-mismatch"),
            (live_main_sha != expected_workflow_sha, "workflow-revision-mismatch"),
        ],
    )


def verify_source_run(
    source: SourceRunState,
    *,
    pr_number: int,
    expected_head_sha: str,
    expected_workflow_id: int,
) -> list[str]:
    """Return fail-closed reason codes for the suppressed validation run.

    Mirrors the validation workflow's source-run admission: the source run
    must be the validation workflow's own pull_request run for this exact PR
    head, completed action_required (the bot-suppression signature), with
    zero jobs. Any other provenance is rejected here and again downstream.
    """
    return _vd.reason_codes(
        [
            (source.event != "pull_request", "source-run-event-mismatch"),
            (source.status != "completed", "source-run-not-completed"),
            (source.conclusion != "action_required", "source-run-conclusion-mismatch"),
            (source.head_sha != expected_head_sha, "source-run-head-mismatch"),
            (
                source.workflow_id != expected_workflow_id,
                "source-run-workflow-mismatch",
            ),
            (
                source.workflow_path != f".github/workflows/{_vd.VALIDATION_WORKFLOW_FILE}",
                "source-run-path-mismatch",
            ),
            (pr_number not in source.pr_numbers, "source-run-pr-mismatch"),
            (source.jobs_total_count != 0, "source-run-has-jobs"),
        ]
    )


def select_duplicate_run(
    runs: list[_vd.WorkflowRunSummary], *, title: str
) -> tuple[_vd.WorkflowRunSummary | None, list[str]]:
    """Decide whether earlier recovery runs for the exact title block a new one.

    The validation workflow counts attempts authoritatively from full
    provider history; this pre-check only avoids dispatching a run the
    workflow would reject.
    """
    same_title = [run for run in runs if run.title == title]
    return _vd.select_duplicate_run(same_title, MAX_READY_RECOVERY_ATTEMPTS, "recovery-attempt-limit")


def correlate_run(runs, *, title, expected_workflow_sha, dispatched_at, exclude_run_ids=frozenset()):
    bound = [r for r in runs if r.title == title and r.head_sha == expected_workflow_sha]
    return _vd.correlate_run(bound, dispatched_at, exclude_run_ids)


def _receipt_core(receipt: dict) -> dict:
    return {key: value for key, value in receipt.items() if key != "receipt_id"}


def compute_receipt_id(receipt: dict) -> str:
    """Content-derived receipt identity.

    The validation workflow recomputes this over the artifact receipt and
    compares it, so a receipt whose fields were altered after dispatch (or
    invented without passing the ingress dispatch) fails verification even
    when every individual field looks plausible.
    """
    material = json.dumps(_receipt_core(receipt), sort_keys=True, separators=(",", ":"))
    return (
        f"{RECEIPT_MARKER_PREFIX}{hashlib.sha256(material.encode('utf-8')).hexdigest()}"
    )


def _base_receipt(transport: dict, *, ingress_run_id: int | None) -> dict:
    return _vd.base_receipt(
        transport,
        operation=OPERATION,
        identity_fields={
            "receipt_id": None,
            "pr_number": transport.get("ready_recovery_pr_number_or_none"),
            "expected_head_sha": transport.get("ready_recovery_head_sha_or_none"),
            "expected_main_sha": transport.get("ready_recovery_main_sha_or_none"),
            "expected_workflow_sha": transport.get(
                "ready_recovery_workflow_sha_or_none"
            ),
            "source_validation_run_id": transport.get(
                "ready_recovery_source_run_id_or_none"
            ),
            "ingress_run_id": ingress_run_id,
            "ingress_trigger_id": transport.get("logical_trigger_id_or_none"),
        },
    )


def _finalize_receipt(receipt: dict) -> dict:
    receipt["receipt_id"] = compute_receipt_id(receipt)
    return receipt


def execute_dispatch(transport, client, *, ingress_run_id=None, dispatched_at=None,
                     poll_attempts=10, poll_interval_seconds=6.0, sleeper=None) -> dict:
    """Run the bounded Ready-recovery dispatch once; outcomes are receipts."""
    receipt = _base_receipt(transport, ingress_run_id=ingress_run_id)
    required = {
        "pr_number": int, "expected_head_sha": str, "expected_main_sha": str,
        "expected_workflow_sha": str, "source_validation_run_id": int, "trigger_id": str,
    }
    if not _vd.admit_transport(
        transport, receipt, EXPECTED_REASON, required, type(ingress_run_id) is int
    ):
        return _finalize_receipt(receipt)
    pr_number: int = receipt["pr_number"]
    expected_head_sha: str = receipt["expected_head_sha"]
    expected_main_sha: str = receipt["expected_main_sha"]
    expected_workflow_sha: str = receipt["expected_workflow_sha"]
    source_run_id: int = receipt["source_validation_run_id"]
    repository: str = receipt["repository"]
    pr = _vd.lookup_pull_request(receipt, client, pr_number)
    if pr is None:
        return _finalize_receipt(receipt)
    try:
        live_main_sha = client.get_main_head_sha()
    except Exception as exc:
        receipt["reason_codes"] = _vd.failure_reasons("main-lookup-failed", exc)
        return _finalize_receipt(receipt)
    reasons = verify_pr_state(
        pr,
        pr_number=pr_number,
        expected_head_sha=expected_head_sha,
        expected_main_sha=expected_main_sha,
        live_main_sha=live_main_sha,
        expected_workflow_sha=expected_workflow_sha,
        repository=repository,
    )
    if reasons:
        receipt["reason_codes"] = reasons
        return _finalize_receipt(receipt)

    try:
        source = client.get_source_run(source_run_id)
        workflow_id = client.get_validation_workflow_id()
    except Exception as exc:
        receipt["reason_codes"] = _vd.failure_reasons("source-run-lookup-failed", exc)
        return _finalize_receipt(receipt)
    reasons = verify_source_run(
        source,
        pr_number=pr_number,
        expected_head_sha=expected_head_sha,
        expected_workflow_id=workflow_id,
    )
    if reasons:
        receipt["reason_codes"] = reasons
        return _finalize_receipt(receipt)

    title = recovery_run_title(pr_number, expected_head_sha)
    prior_runs = _vd.list_prior_runs(receipt, client.list_recovery_dispatch_runs)
    if prior_runs is None:
        return _finalize_receipt(receipt)
    duplicate, duplicate_reasons = select_duplicate_run(prior_runs, title=title)
    return _finalize_receipt(
        _vd.dispatch_and_correlate(
            receipt,
            prior_runs=prior_runs,
            duplicate=duplicate,
            duplicate_reasons=duplicate_reasons,
            limit_reason="recovery-attempt-limit",
            list_runs=client.list_recovery_dispatch_runs,
            create_dispatch=lambda: client.create_recovery_dispatch(
                pr_number=pr_number,
                expected_head_sha=expected_head_sha,
                expected_workflow_sha=expected_workflow_sha,
                expected_main_sha=expected_main_sha,
                source_validation_run_id=source_run_id,
                ingress_run_id=ingress_run_id,
                ingress_trigger_id=receipt["trigger_id"],
            ),
            correlate=lambda runs, dispatched_at, exclude: correlate_run(
                runs,
                title=title,
                expected_workflow_sha=expected_workflow_sha,
                dispatched_at=dispatched_at,
                exclude_run_ids=exclude,
            ),
            dispatched_at=dispatched_at,
            poll_attempts=poll_attempts,
            poll_interval_seconds=poll_interval_seconds,
            sleeper=sleeper,
        )
    )


def recovery_dispatch_inputs(
    *,
    pr_number: int,
    expected_head_sha: str,
    expected_workflow_sha: str,
    expected_main_sha: str,
    source_validation_run_id: int,
    ingress_run_id: int,
    ingress_trigger_id: str,
) -> dict:
    """The exact workflow_dispatch inputs for a ready-recovery dispatch.

    Every value is stringified, matching the proven draft-validation
    convention: the boolean-typed workflow input accepts "true", and a
    JSON boolean through PyGithub serialization is unproven (QA F3).
    """
    return {
        "pr_number": str(pr_number),
        "expected_head_sha": expected_head_sha,
        # Stringified like every other input; see the docstring.
        "ready_recovery": "true",
        "expected_workflow_sha": expected_workflow_sha,
        "expected_main_sha": expected_main_sha,
        "source_validation_run_id": str(source_validation_run_id),
        "ingress_run_id": str(ingress_run_id),
        "ingress_trigger_id": ingress_trigger_id,
    }


class _PyGithubClient(_vd.ValidationWorkflowClient):
    """Ready-recovery GitHub surface; network calls live in the base."""

    include_base_sha = True

    def get_main_head_sha(self) -> str:
        return self._repo.get_branch("main").commit.sha

    def get_source_run(self, run_id: int) -> SourceRunState:
        run = self._repo.get_workflow_run(run_id)
        jobs = run.jobs()
        return SourceRunState(
            run_id=run.id,
            event=run.event,
            status=run.status,
            conclusion=run.conclusion,
            head_sha=run.head_sha,
            head_branch=run.head_branch,
            workflow_id=run.workflow_id,
            workflow_path=run.path,
            pr_numbers=tuple(pr.number for pr in (run.pull_requests or [])),
            jobs_total_count=jobs.totalCount,
        )

    def get_validation_workflow_id(self) -> int:
        return self._workflow.id

    def list_recovery_dispatch_runs(self) -> list[_vd.WorkflowRunSummary]:
        return self.list_dispatch_runs(
            branch="main", limit=MAX_RUNS_INSPECTED, include_title=True
        )

    def create_recovery_dispatch(
        self,
        *,
        pr_number: int,
        expected_head_sha: str,
        expected_workflow_sha: str,
        expected_main_sha: str,
        source_validation_run_id: int,
        ingress_run_id: int,
        ingress_trigger_id: str,
    ) -> None:
        _vd.create_dispatch_or_raise(
            self._workflow,
            "main",
            recovery_dispatch_inputs(
                pr_number=pr_number,
                expected_head_sha=expected_head_sha,
                expected_workflow_sha=expected_workflow_sha,
                expected_main_sha=expected_main_sha,
                source_validation_run_id=source_validation_run_id,
                ingress_run_id=ingress_run_id,
                ingress_trigger_id=ingress_trigger_id,
            ),
        )


def main(argv: list[str] | None = None) -> int:
    specs = [("--transport", {"required": True}), ("--repository", {"required": True}),
             ("--ingress-run-id", {"type": int}), ("--output", {"required": True})]
    parser = _vd.dispatch_parser(__doc__, specs)
    args = parser.parse_args(argv)
    transport, token = _vd.load_transport_token(args.transport)
    ingress_run_id = args.ingress_run_id
    if ingress_run_id is None:
        raw = os.environ.get("GITHUB_RUN_ID", "")
        ingress_run_id = int(raw) if raw.isdigit() else None
    if transport.get("repository") != args.repository:
        receipt = _base_receipt(transport, ingress_run_id=ingress_run_id)
        receipt["reason_codes"] = ["transport-repository-mismatch"]
        return _vd.emit_receipt(args.output, _finalize_receipt(receipt))
    client = _PyGithubClient(args.repository, token)
    receipt = execute_dispatch(transport, client, ingress_run_id=ingress_run_id)
    return _vd.emit_receipt(args.output, receipt)


if __name__ == "__main__":
    raise SystemExit(main())
