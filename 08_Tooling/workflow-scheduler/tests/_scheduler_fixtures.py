"""Shared helpers for the Scheduler writer and QA-repair tests.

One copy of the raw SQLite readers, the protected coding-worker task and its
claim chain, and the canonical-SQL checker that several test files repeated.

Workflow-scheduler names are imported when a helper runs, never when this
module is imported: the mutation harness replaces the installed package with
the instrumented copy at session start, and a helper must use the same
classes as the test that calls it. Repositories are always passed in.
"""
from __future__ import annotations

import re
import sqlite3

REQ = "req-job"
BIND = {
    "classification": "launch-bound-provider-receipt-unverified",
    "guidance_identity_sha256": "a" * 64,
    "launch_context_sha256": "b" * 64,
}


# ------------------------------------------------------------- raw SQLite
def raw(db, sql, args=()):
    """Rows as dicts, read through a separate connection."""
    with sqlite3.connect(db) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args)]


def write(db, sql, args=()):
    """Change exactly one row through a separate connection."""
    with sqlite3.connect(db) as conn:
        assert conn.execute(sql, args).rowcount == 1


def schema(db, sql):
    """Run a schema statement, such as a test trigger, which changes no rows."""
    with sqlite3.connect(db) as conn:
        conn.execute(sql)


# ------------------------------------------- protected coding-worker task
def coding_worker_task(repo, *, workflow_status=None, approval="approved",
                       approval_id="ap1"):
    """Create workflow 'wf' and its one production coding-worker task 'job'.

    ``approval`` is an ApprovalDecision, its value, or None for no request.
    """
    from workflow_scheduler.models import (
        ApprovalDecision, ApprovalRequest, Task, TaskMode, WorkflowMode,
        WorkflowPlan, WorkflowStatus,
    )

    repo.create_workflow(WorkflowPlan(
        workflow_id="wf", title="t", created_by="owner", mode=WorkflowMode.PRODUCTION,
        status=WorkflowStatus.RUNNING if workflow_status is None else workflow_status,
        tasks=["job"]))
    repo.create_task(Task(
        id="job", workflow_id="wf", type="test", owner="owner", action="coding-worker:fix",
        idempotency_key=REQ, mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQ}))
    if approval is not None:
        repo.create_approval_request(ApprovalRequest(
            id=approval_id, task_id="job", requested_by="owner",
            decision=ApprovalDecision(approval)))


def claim_coding_worker(repo, *, reserve=False, guidance=False, authorize=False):
    """Take the prearmed claim on 'job' and walk the launch chain as far as asked."""
    token = repo.try_claim_execution("job", prearm_external_reconciliation=True)
    assert token
    if reserve or guidance or authorize:
        assert repo.reserve_coding_worker_launch("job", REQ, token) is True
    if guidance:
        assert repo.record_coding_worker_guidance_launch("job", REQ, token, BIND) is True
    if authorize:
        assert repo.authorize_coding_worker_provider_dispatch("job", REQ, token) is True
    return token


# ----------------------------------------------------------- canonical SQL
KEYWORDS = frozenset("""
    SELECT FROM WHERE AND OR NOT EXISTS IN IS NULL UPDATE SET INSERT INTO VALUES
    ORDER BY DESC ASC LIMIT CASE WHEN THEN ELSE END BEGIN IMMEDIATE COMMIT ROLLBACK
    COALESCE REPLACE
""".split())
_QUOTED = re.compile(r"'(?:[^']|'')*'")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def noncanonical_words(statement):
    """Words that break the one SQL spelling: KEYWORDS upper, identifiers lower."""
    return [word for word in _WORD.findall(_QUOTED.sub("''", statement))
            if word != (word.upper() if word.upper() in KEYWORDS else word.lower())]


def noncanonical(sent):
    """Each statement in ``sent`` with the words that break the spelling."""
    return {s: words for s in sent if (words := noncanonical_words(s))}


def traced(repo, call):
    """Run ``call`` and return its result with every statement it sent."""
    sent = []
    conn = repo._get_connection()
    conn.set_trace_callback(sent.append)
    try:
        result = call()
    finally:
        conn.set_trace_callback(None)
    return result, sent
