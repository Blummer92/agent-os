"""Bounded Draft final-candidate validation dispatch (#2410).

Consumes an accepted ``draft-final-candidate-validation`` transport envelope
from :mod:`workflow_scheduler.governance.github_issue_comment_ingress` and
performs exactly one fixed operation: dispatch the existing
``agent-os-validation.yml`` workflow for one open Draft pull request at its
exact current head, then correlate the created run and emit a receipt.

The target workflow identity is hardcoded. The comment grammar carries no
workflow, ref, or shell input: the dispatch ref is derived from the live pull
request head at dispatch time, and the workflow itself re-verifies the exact
head and fails closed on any mismatch. A dispatch acknowledgment is never
treated as validation evidence; the receipt records ``validation_executed``
as False and carries only the correlated run identity for canonical readback.

This module is transport/dispatch only. It never marks a pull request Ready,
never merges, and never closes an issue.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Protocol

from . import _validation_dispatch as _vd


OPERATION = "draft-final-candidate-validation"
EXPECTED_REASON = "accepted-draft-validation-envelope"
RECEIPT_MARKER_PREFIX = "agent-os-draft-validation-receipt:"
MAX_RUNS_INSPECTED = 50
# Total failed/cancelled dispatch runs tolerated per exact head; the next
# command after this many is blocked until an owner decides otherwise.
MAX_FAILED_DISPATCHES_PER_HEAD = 3
_REASON_CODE_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")


class DispatchClient(_vd.DispatchClientBase, Protocol):

    def list_validation_dispatch_runs(
        self, *, head_ref: str
    ) -> list[_vd.WorkflowRunSummary]: ...

    def create_validation_dispatch(
        self, *, ref: str, pr_number: int, expected_head_sha: str
    ) -> None: ...


def verify_pr_state(
    pr: _vd.PullRequestState,
    *,
    pr_number: int,
    expected_head_sha: str,
    repository: str,
) -> list[str]:
    """Return fail-closed reason codes; an empty list means dispatch may proceed.

    The dispatched workflow runs the workflow definition found on the head
    ref, so only same-repository Draft heads are admitted.
    """
    return _vd.pr_state_reasons(
        pr,
        expected_draft=True,
        draft_reason="pr-not-draft",
        expected_head_sha=expected_head_sha,
        repository=repository,
    )


def select_duplicate_run(
    runs: list[_vd.WorkflowRunSummary], *, expected_head_sha: str
) -> tuple[_vd.WorkflowRunSummary | None, list[str]]:
    """Decide whether earlier dispatch runs for the exact head block a new one.

    A run that completed with a retryable conclusion does not block until
    ``MAX_FAILED_DISPATCHES_PER_HEAD`` such runs exist for the head.
    """
    same_head = [run for run in runs if run.head_sha == expected_head_sha]
    return _vd.select_duplicate_run(same_head, MAX_FAILED_DISPATCHES_PER_HEAD, "retry-limit-reached")


def correlate_run(runs, *, expected_head_sha, dispatched_at, exclude_run_ids=frozenset()):
    same_head = [run for run in runs if run.head_sha == expected_head_sha]
    return _vd.correlate_run(same_head, dispatched_at, exclude_run_ids)


def _base_receipt(transport: dict) -> dict:
    return _vd.base_receipt(
        transport,
        operation=OPERATION,
        identity_fields={
            "pr_number": transport.get("draft_validation_pr_number_or_none"),
            "expected_head_sha": transport.get("draft_validation_head_sha_or_none"),
        },
    )


def execute_dispatch(transport, client, *, dispatched_at=None, poll_attempts=10,
                     poll_interval_seconds=6.0, sleeper=None) -> dict:
    """Run the bounded Draft dispatch once; every outcome is a receipt."""
    receipt = _base_receipt(transport)
    required = {"pr_number": int, "expected_head_sha": str, "trigger_id": str}
    if not _vd.admit_transport(transport, receipt, EXPECTED_REASON, required):
        return receipt
    pr_number: int = receipt["pr_number"]
    expected_head_sha: str = receipt["expected_head_sha"]
    repository: str = receipt["repository"]
    pr = _vd.lookup_pull_request(receipt, client, pr_number)
    if pr is None:
        return receipt
    reasons = verify_pr_state(
        pr,
        pr_number=pr_number,
        expected_head_sha=expected_head_sha,
        repository=repository,
    )
    if reasons:
        receipt["reason_codes"] = reasons
        return receipt
    assert pr.head_ref is not None  # verified above

    prior_runs = _vd.list_prior_runs(
        receipt, lambda: client.list_validation_dispatch_runs(head_ref=pr.head_ref)
    )
    if prior_runs is None:
        return receipt
    duplicate, duplicate_reasons = select_duplicate_run(
        prior_runs, expected_head_sha=expected_head_sha
    )
    return _vd.dispatch_and_correlate(
        receipt,
        prior_runs=prior_runs,
        duplicate=duplicate,
        duplicate_reasons=duplicate_reasons,
        limit_reason="retry-limit-reached",
        list_runs=lambda: client.list_validation_dispatch_runs(head_ref=pr.head_ref),
        create_dispatch=lambda: client.create_validation_dispatch(
            ref=pr.head_ref, pr_number=pr_number, expected_head_sha=expected_head_sha
        ),
        correlate=lambda runs, dispatched_at, exclude: correlate_run(
            runs,
            expected_head_sha=expected_head_sha,
            dispatched_at=dispatched_at,
            exclude_run_ids=exclude,
        ),
        dispatched_at=dispatched_at,
        poll_attempts=poll_attempts,
        poll_interval_seconds=poll_interval_seconds,
        sleeper=sleeper,
    )


def receipt_marker(trigger_id: str, comment_id: int) -> str:
    """Marker for one receipt per invoking comment.

    The logical trigger ID is stable across retries of the same PR head, so it
    alone would suppress the receipt for a retry after a blocked attempt. The
    invoking comment ID makes each owner command receive its own receipt while
    a re-run of the same comment still posts at most once.
    """
    return f"<!-- {RECEIPT_MARKER_PREFIX}{trigger_id}:{comment_id} -->"


def receipt_from_job_outputs(
    transport: dict,
    *,
    decision: str,
    reason_codes_csv: str,
    run_id: str,
    observed_head_sha: str,
    run_status: str,
    run_conclusion: str,
    dispatch_trigger_id: str,
) -> dict:
    """Rebuild the receipt in the low-privilege receipt job from dispatch job
    outputs, keeping the detailed reason codes. Every value is validated; an
    unrecognized value is dropped or fails the receipt closed."""
    receipt = _base_receipt(transport)
    trigger_id = receipt["trigger_id"]
    reasons = [code for code in reason_codes_csv.split(",") if code]
    if not reasons or not all(_REASON_CODE_PATTERN.fullmatch(code) for code in reasons):
        reasons = ["dispatch-job-no-output"]
        decision = "blocked"
    if decision not in {"dispatched", "duplicate", "blocked", "correlation-failed"}:
        decision = "blocked"
        reasons = ["dispatch-job-no-output"]
    if type(trigger_id) is not str or trigger_id != dispatch_trigger_id:
        decision = "blocked"
        reasons = ["receipt-trigger-mismatch"]
    receipt["decision"] = decision
    receipt["reason_codes"] = reasons
    if _SHA_PATTERN.fullmatch(observed_head_sha):
        receipt["observed_head_sha"] = observed_head_sha
    if (
        run_id.isascii()
        and run_id.isdigit()
        and decision in {"dispatched", "duplicate", "blocked"}
    ):
        receipt["run_id_or_none"] = int(run_id)
        receipt["run_url_or_none"] = (
            f"https://github.com/{receipt['repository']}/actions/runs/{int(run_id)}"
        )
    for key, value in (
        ("run_status_or_none", run_status),
        ("run_conclusion_or_none", run_conclusion),
    ):
        if _REASON_CODE_PATTERN.fullmatch(value.replace("_", "-")):
            receipt[key] = value
    return receipt


def render_receipt_comment(receipt: dict) -> str:
    trigger_id = receipt.get("trigger_id")
    lines = [
        receipt_marker(str(trigger_id), receipt.get("comment_id")),  # type: ignore[arg-type]
        "## Agent OS Draft final-candidate validation dispatch receipt (#2410)",
        "",
        f"- Operation: `{receipt.get('operation')}`",
        f"- Workflow: `{receipt.get('workflow')}` (hardcoded; no workflow input exists)",
        f"- Trigger: `{trigger_id}`",
        f"- Pull request: #{receipt.get('pr_number')}",
        f"- Expected head SHA: `{receipt.get('expected_head_sha')}`",
        f"- Observed head SHA: `{receipt.get('observed_head_sha')}`",
        f"- Decision: `{receipt.get('decision')}`",
        f"- Reasons: `{','.join(receipt.get('reason_codes') or [])}`",
        f"- Invoking comment: `{receipt.get('comment_id')}`",
        f"- Run ID: `{receipt.get('run_id_or_none')}`",
        f"- Run URL: {receipt.get('run_url_or_none')}",
        f"- Run status: `{receipt.get('run_status_or_none')}` / conclusion: `{receipt.get('run_conclusion_or_none')}`",
        "",
        "A dispatch is not validation. Authoritative evidence is the correlated "
        "run's terminal `agent-os/authoritative-aggregate` result on the exact "
        "head, read back through the canonical route. This receipt grants no "
        "Ready, merge, or closure authority.",
    ]
    return "\n".join(lines) + "\n"


def find_existing_receipt(
    comment_bodies: list[str], trigger_id: str, comment_id: int
) -> bool:
    marker = receipt_marker(trigger_id, comment_id)
    return any(marker in (body or "") for body in comment_bodies)


class _PyGithubClient(_vd.ValidationWorkflowClient):
    """Draft-validation GitHub surface; network calls live in the base."""

    def list_validation_dispatch_runs(
        self, *, head_ref: str
    ) -> list[_vd.WorkflowRunSummary]:
        return self.list_dispatch_runs(branch=head_ref, limit=MAX_RUNS_INSPECTED)

    def create_validation_dispatch(
        self, *, ref: str, pr_number: int, expected_head_sha: str
    ) -> None:
        _vd.create_dispatch_or_raise(
            self._workflow,
            ref,
            {"pr_number": str(pr_number), "expected_head_sha": expected_head_sha},
        )


def _dispatch_main(args: argparse.Namespace) -> int:
    transport, token = _vd.load_transport_token(args.transport)
    if transport.get("repository") != args.repository:
        receipt = _base_receipt(transport)
        receipt["reason_codes"] = ["transport-repository-mismatch"]
        return _vd.emit_receipt(args.output, receipt)
    receipt = execute_dispatch(transport, _PyGithubClient(args.repository, token))
    return _vd.emit_receipt(args.output, receipt)


def _receipt_main(args: argparse.Namespace) -> int:
    from github import Github  # imported lazily so tests need no PyGithub

    receipt = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("GITHUB_TOKEN is required for receipt mode")
    trigger_id = receipt.get("trigger_id")
    comment_id = receipt.get("comment_id")
    result = {"trigger_id": trigger_id, "posted": False, "reason": "not-attempted"}
    if type(trigger_id) is str and type(comment_id) is int:
        repo = Github(token).get_repo(args.repository)
        issue = repo.get_issue(args.issue_number)
        bodies = [comment.body or "" for comment in issue.get_comments()]
        if find_existing_receipt(bodies, trigger_id, comment_id):
            result["reason"] = "receipt-already-posted"
        else:
            issue.create_comment(render_receipt_comment(receipt))
            result = {
                "trigger_id": trigger_id,
                "posted": True,
                "reason": "receipt-posted",
            }
    return _vd.emit_receipt(args.output, result)


def _assemble_main(args: argparse.Namespace) -> int:
    """Rebuild the receipt from dispatch job outputs passed via environment."""
    transport = json.loads(Path(args.transport).read_text(encoding="utf-8"))
    receipt = receipt_from_job_outputs(
        transport,
        decision=os.environ.get("DISPATCH_DECISION", ""),
        reason_codes_csv=os.environ.get("DISPATCH_REASON_CODES", ""),
        run_id=os.environ.get("DISPATCH_RUN_ID", ""),
        observed_head_sha=os.environ.get("DISPATCH_OBSERVED_HEAD_SHA", ""),
        run_status=os.environ.get("DISPATCH_RUN_STATUS", ""),
        run_conclusion=os.environ.get("DISPATCH_RUN_CONCLUSION", ""),
        dispatch_trigger_id=os.environ.get("DISPATCH_TRIGGER_ID", ""),
    )
    return _vd.emit_receipt(args.output, receipt)


def main(argv: list[str] | None = None) -> int:
    parser = _vd.dispatch_parser(__doc__, [
        ("--mode", {"choices": ("dispatch", "assemble", "receipt"), "default": "dispatch"}),
        ("--transport", {"type": Path}), ("--receipt", {"type": Path}),
        ("--repository", {"required": True}), ("--issue-number", {"type": int}),
        ("--output", {"type": Path, "required": True})])
    args = parser.parse_args(argv)
    if args.mode in ("dispatch", "assemble"):
        if args.transport is None:
            parser.error(f"--transport is required in {args.mode} mode")
        return _dispatch_main(args) if args.mode == "dispatch" else _assemble_main(args)
    if args.receipt is None or args.issue_number is None:
        parser.error("--receipt and --issue-number are required in receipt mode")
    return _receipt_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
