"""Installed-package subprocess crash tests for a synthetic GitHub ruleset.

No network, credential, or live GitHub administration is permitted here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time

from workflow_scheduler.models import ApprovalDecision, ApprovalRequest, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

_HELPERS = str(Path(__file__).with_name("test_github_ruleset_enforcement_adapter.py"))
_CHILD = r"""
import json
import os
from pathlib import Path
import runpy
import sys
import time

from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.execution import Executor
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.repository import SQLiteRepository

h = runpy.run_path(os.environ["AOS_HELPERS"])
state = h["prestate"]()
db = os.environ["AOS_DB"]
receipt = Path(os.environ["AOS_RECEIPT"])
stage = os.environ["AOS_STAGE"]
token = os.environ.get("AOS_TOKEN", "")
repo = SQLiteRepository(db)
class SyntheticTransport:
    def get(self, *_):
        result = json.loads(json.dumps(state))
        if receipt.exists():
            result["enforcement"] = "active"
        return result
    def put(self, url, headers, body, timeout):
        assert body == {"enforcement": "active"}
        fd = os.open(str(receipt), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, json.dumps(body).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        if stage == "crash-after-provider-accept":
            os._exit(74)
        return self.get()
transport = SyntheticTransport()
adapter = h["GitHubRulesetEnforcementAdapter"](
    read_authorization=lambda _: h["grant"](state),
    verify_effective_protection=lambda *_: receipt.exists(),
    assert_exclusive_writer=lambda *_: True,
    token="synthetic-not-live", http_get=transport.get, http_put=transport.put,
)
if stage == "crash-after-provider-accept":
    Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task("ruleset-enforcement"))
    sys.exit(98)
if stage == "crash-after-reservation":
    original = repo.reserve_ruleset_enforcement_put
    def after_commit(*args):
        result = original(*args)
        if result:
            os._exit(75)
        return result
    repo.reserve_ruleset_enforcement_put = after_commit
    adapter.execute_claimed(
        repo.get_task("ruleset-enforcement"), repository=repo, claim_token=token,
    )
    sys.exit(98)
if stage in ("replay", "race"):
    task = repo.get_task("ruleset-enforcement")
    task.payload["external_execution_state"] = "unconfirmed"
    if stage == "race":
        Path(os.environ["AOS_READY"]).write_text("ready")
        deadline = time.monotonic() + 12
        while not Path(os.environ["AOS_GO"]).exists():
            if time.monotonic() > deadline:
                sys.exit(95)
            time.sleep(0.02)
    try:
        result = adapter.execute_claimed(task, repository=repo, claim_token=token)
        assert result["status"] in ("success", "failure")
    except ExternalExecutionOutcomeUncertain:
        pass
    sys.exit(0)
if stage == "reconcile":
    if receipt.exists():
        assert adapter.reconcile_claimed(repo, claim_token=token) is True
        assert adapter.reconcile_claimed(repo, claim_token=token) is False
        assert repo.get_task("ruleset-enforcement").status.value == "completed"
    else:
        try:
            adapter.reconcile_claimed(repo, claim_token=token)
        except ExternalExecutionOutcomeUncertain:
            pass
        else:
            raise AssertionError("missing provider receipt must stay uncertain")
        assert repo.get_task("ruleset-enforcement").status.value == "running"
    sys.exit(0)
raise AssertionError(stage)
"""


def _setup(db):
    from dataclasses import replace

    h = runpy.run_path(_HELPERS)
    repo = SQLiteRepository(str(db))
    original = h["task"](h["prestate"]())
    original = replace(original, status=TaskStatus.DRAFT, lease_lock=None)
    original.payload.pop("external_execution_state")
    repo.create_task(original)
    repo.create_approval_request(ApprovalRequest(
        id="process-enforcement-approved", task_id=original.id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    return repo


def _token(db):
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?",
            ("ruleset-enforcement",),
        ).fetchone()
    return row[0] if row else None


def _env(db, receipt, stage, **extra):
    return {
        **os.environ, "AOS_DB": str(db), "AOS_RECEIPT": str(receipt),
        "AOS_STAGE": stage, "AOS_HELPERS": _HELPERS,
        **{k: str(v) for k, v in extra.items()},
    }


def _run(db, receipt, stage, expected=0, **extra):
    result = subprocess.run(
        [sys.executable, "-c", _CHILD],
        env=_env(db, receipt, stage, **extra),
        text=True, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == expected, (
        stage, result.returncode, result.stdout, result.stderr,
    )


def test_real_os_exit_after_accepted_put_reconciles_without_second_put(tmp_path):
    db, receipt = tmp_path / "accepted.sqlite", tmp_path / "accepted.json"
    first = _setup(db)
    first.close()
    _run(db, receipt, "crash-after-provider-accept", expected=74)
    assert json.loads(receipt.read_text()) == {"enforcement": "active"}
    token = _token(db)
    assert token
    _run(db, receipt, "replay", AOS_TOKEN=token)
    _run(db, receipt, "reconcile", AOS_TOKEN=token)
    after = SQLiteRepository(str(db))
    try:
        task = after.get_task("ruleset-enforcement")
        assert task.status is TaskStatus.COMPLETED
        assert task.lease_lock is None
        assert task.payload["result"]["reconciled_without_mutation"] is True
        assert len([x for x in after.get_audit_log(task_id=task.id)
                    if x["event_type"] == "task_completed"]) == 1
    finally:
        after.close()


def test_real_os_exit_after_reservation_before_put_keeps_claim(tmp_path):
    db, receipt = tmp_path / "reserved.sqlite", tmp_path / "accepted.json"
    first = _setup(db)
    token = first.try_claim_execution(
        "ruleset-enforcement", prearm_external_reconciliation=True,
    )
    assert token
    first.close()
    _run(db, receipt, "crash-after-reservation", expected=75, AOS_TOKEN=token)
    assert not receipt.exists()
    _run(db, receipt, "replay", AOS_TOKEN=token)
    _run(db, receipt, "reconcile", AOS_TOKEN=token)
    after = SQLiteRepository(str(db))
    try:
        task = after.get_task("ruleset-enforcement")
        assert task.status is TaskStatus.RUNNING
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        assert _token(db) == token
    finally:
        after.close()


def test_simultaneous_os_processes_allow_one_synthetic_put(tmp_path):
    db, receipt = tmp_path / "race.sqlite", tmp_path / "accepted.json"
    first = _setup(db)
    token = first.try_claim_execution(
        "ruleset-enforcement", prearm_external_reconciliation=True,
    )
    assert token
    first.close()
    go = tmp_path / "release"
    children = []
    for i in range(2):
        ready = tmp_path / ("ready-" + str(i))
        proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD],
            env=_env(db, receipt, "race", AOS_TOKEN=token, AOS_READY=ready, AOS_GO=go),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        children.append((proc, ready))
    try:
        deadline = time.monotonic() + 15
        while not all(ready.exists() for _, ready in children):
            if time.monotonic() > deadline:
                raise AssertionError("race children failed to reach barrier")
            time.sleep(0.02)
        go.write_text("start")
        for proc, _ in children:
            stdout, stderr = proc.communicate(timeout=25)
            assert proc.returncode == 0, (proc.returncode, stdout, stderr)
        assert json.loads(receipt.read_text()) == {"enforcement": "active"}
        reopened = SQLiteRepository(str(db))
        try:
            task = reopened.get_task("ruleset-enforcement")
            assert task.payload["external_execution_state"] == "dispatch_reserved"
            assert task.status is TaskStatus.RUNNING
        finally:
            reopened.close()
    finally:
        for proc, _ in children:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)
