"""Hard OS-process crash and concurrency regressions on Agent OS source packages.

These tests use subprocesses and on-disk SQLite, not caught Python exceptions.
The subprocess import path explicitly includes source roots for focused CI;
it is not evidence of isolated wheel-only execution. No live provider is used.
"""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time

from workflow_scheduler.models import ApprovalDecision, ApprovalRequest, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

_HELPERS = str(Path(__file__).with_name("_scheduler_coding_worker_fixtures.py"))

_CHILD = r"""
import os
from pathlib import Path
import runpy
import sys
import time

from workflow_scheduler.audit import AuditLogger
from workflow_scheduler.execution import Executor
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from workflow_scheduler.repository import SQLiteRepository

helpers = runpy.run_path(os.environ["AOS_HELPERS"])
request = helpers["worker_request"]()
verified_result = helpers["verified_result"]
repo = SQLiteRepository(os.environ["AOS_DB"])
log = Path(os.environ["AOS_LOG"])
stage = os.environ["AOS_STAGE"]
token = os.environ.get("AOS_TOKEN", "")


def invoke(bound):
    # Protected dispatch commits the ONE provider authorization immediately
    # before provider I/O; settlement requires it (QA #4437 Q-01).
    helpers["authorize_launch"](repo, bound)
    with log.open("ab") as stream:
        stream.write((bound.request_id + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())
    if stage == "crash-after-effect":
        os._exit(72)
    return verified_result(bound)


def verify(bound, result):
    return log.exists() and log.read_text() == bound.request_id + "\n"


adapter = helpers["GovernedCodingWorkerTaskAdapter"](
    request=request, workflow_id="workflow-4267", expected_owner="system",
    invoke=invoke, verify=verify,
)
if stage == "crash-after-effect":
    Executor(adapter, repo, AuditLogger(repo)).execute(repo.get_task(request.task_id))
    sys.exit(98)
if stage == "crash-after-reservation":
    original = repo.reserve_coding_worker_launch
    def terminate_after_commit(*args):
        reserved = original(*args)
        if reserved:
            os._exit(73)
        return reserved
    repo.reserve_coding_worker_launch = terminate_after_commit
    adapter.execute_claimed(
        repo.get_task(request.task_id), repository=repo, claim_token=token,
    )
    sys.exit(98)
if stage in ("replay", "race"):
    snapshot = repo.get_task(request.task_id)
    snapshot.payload["external_execution_state"] = "unconfirmed"
    if stage == "race":
        Path(os.environ["AOS_READY"]).write_text("ready")
        deadline = time.monotonic() + 12
        while not Path(os.environ["AOS_GO"]).exists():
            if time.monotonic() > deadline:
                sys.exit(95)
            time.sleep(0.02)
    try:
        outcome = adapter.execute_claimed(snapshot, repository=repo, claim_token=token)
        assert outcome["status"] in ("success", "blocked")
    except ExternalExecutionOutcomeUncertain:
        pass
    sys.exit(0)
if stage == "reconcile":
    receipt_present = log.exists()
    if receipt_present:
        assert adapter.reconcile(
            repo, claim_token=token,
            read_result=lambda bound: verified_result(bound),
        ) is True
        assert adapter.reconcile(
            repo, claim_token=token,
            read_result=lambda bound: verified_result(bound),
        ) is False
        assert repo.get_task(request.task_id).status.value == "completed"
    else:
        try:
            adapter.reconcile(
                repo, claim_token=token,
                read_result=lambda bound: verified_result(bound),
            )
        except ExternalExecutionOutcomeUncertain:
            pass
        else:
            raise AssertionError("missing receipt must not settle")
        assert repo.get_task(request.task_id).status.value == "running"
    sys.exit(0)
raise AssertionError(stage)
"""


def _init(db):
    from workflow_scheduler.models import TaskStatus

    helpers = runpy.run_path(_HELPERS)
    request = helpers["worker_request"]()
    repo = SQLiteRepository(str(db))
    repo.create_task(helpers["task_for"](
        request, status=TaskStatus.DRAFT, lease_lock=None,
    ))
    helpers["running_parent"](repo)
    repo.create_approval_request(ApprovalRequest(
        id="process-test-approved", task_id=request.task_id,
        requested_by="system", decision=ApprovalDecision.APPROVED,
    ))
    return repo, request


def _token(db, task_id):
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT execution_claim_token FROM tasks WHERE id = ?", (task_id,),
        ).fetchone()
    return row[0] if row else None


def _env(db, log, stage, **extras):
    # Focused CI imports the execution service through pytest's path setup.
    # A fresh Python interpreter does not inherit that in-memory sys.path.
    # Pass the exact installed source roots to each child, without changing
    # the production adapter or weakening crash/replay assertions.
    package_root = str(Path(__file__).resolve().parents[1] / "src")
    scheduler_root = str(Path(__file__).resolve().parents[2] / "workflow-scheduler" / "src")
    inherited = os.environ.get("PYTHONPATH", "")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            part for part in (package_root, scheduler_root, inherited) if part
        ),
        "AOS_DB": str(db), "AOS_LOG": str(log),
        "AOS_STAGE": stage, "AOS_HELPERS": _HELPERS,
        **{k: str(v) for k, v in extras.items()},
    }


def _run(db, log, stage, expected=0, **extra):
    result = subprocess.run(
        [sys.executable, "-c", _CHILD], env=_env(db, log, stage, **extra),
        text=True, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == expected, (
        stage, result.returncode, result.stdout, result.stderr,
    )


def test_os_exit_after_worker_effect_restarts_and_reconciles_once(tmp_path):
    db, log = tmp_path / "after-effect.sqlite", tmp_path / "effects.log"
    first, request = _init(db)
    first.close()
    _run(db, log, "crash-after-effect", expected=72)
    assert log.read_text() == request.request_id + "\n"
    repo = SQLiteRepository(str(db))
    try:
        claimed = repo.get_task(request.task_id)
        assert claimed.status is TaskStatus.RUNNING
        assert claimed.payload["external_execution_state"] == "dispatch_reserved"
        assert repo.try_claim_execution(request.task_id) is None
    finally:
        repo.close()
    token = _token(db, request.task_id)
    assert token
    _run(db, log, "replay", AOS_TOKEN=token)
    _run(db, log, "reconcile", AOS_TOKEN=token)
    assert log.read_text().splitlines() == [request.request_id]
    after = SQLiteRepository(str(db))
    try:
        task = after.get_task(request.task_id)
        assert task.status is TaskStatus.COMPLETED
        assert task.lease_lock is None
        assert task.payload["result"]["parent_acceptance_verified"] is False
        assert len([x for x in after.get_audit_log(task_id=request.task_id)
                    if x["event_type"] == "task_completed"]) == 1
    finally:
        after.close()


def test_os_exit_after_reservation_before_invoke_retains_uncertainty(tmp_path):
    db, log = tmp_path / "before-invoke.sqlite", tmp_path / "effects.log"
    first, request = _init(db)
    token = first.try_claim_execution(
        request.task_id, prearm_external_reconciliation=True,
    )
    assert token
    first.close()
    _run(db, log, "crash-after-reservation", expected=73, AOS_TOKEN=token)
    assert not log.exists()
    _run(db, log, "replay", AOS_TOKEN=token)
    _run(db, log, "reconcile", AOS_TOKEN=token)
    check = SQLiteRepository(str(db))
    try:
        still = check.get_task(request.task_id)
        assert still.status is TaskStatus.RUNNING
        assert still.payload["external_execution_state"] == "dispatch_reserved"
        assert _token(db, request.task_id) == token
    finally:
        check.close()


def test_concurrent_processes_consume_only_one_worker_permit(tmp_path):
    db, log = tmp_path / "race.sqlite", tmp_path / "effects.log"
    first, request = _init(db)
    token = first.try_claim_execution(
        request.task_id, prearm_external_reconciliation=True,
    )
    assert token
    first.close()
    go = tmp_path / "release"
    children = []
    for i in range(2):
        ready = tmp_path / ("ready-" + str(i))
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD],
            env=_env(db, log, "race", AOS_TOKEN=token, AOS_READY=ready, AOS_GO=go),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        children.append((child, ready))
    try:
        deadline = time.monotonic() + 15
        while not all(ready.exists() for _, ready in children):
            if time.monotonic() > deadline:
                raise AssertionError("race children did not reach barrier")
            time.sleep(0.02)
        go.write_text("start")
        for child, _ in children:
            stdout, stderr = child.communicate(timeout=25)
            assert child.returncode == 0, (child.returncode, stdout, stderr)
        assert log.read_text().splitlines() == [request.request_id]
        reopened = SQLiteRepository(str(db))
        try:
            task = reopened.get_task(request.task_id)
            assert task.payload["external_execution_state"] == "dispatch_reserved"
            assert task.status is TaskStatus.RUNNING
        finally:
            reopened.close()
    finally:
        for child, _ in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


def test_installed_wheel_worker_crash_and_reconciliation(tmp_path, installed_runtime):
    """A crash and recovery must use isolated wheels, not checkout import paths.

    The helper source file is test data only; its imports resolve solely from
    the clean installed interpreter. No worker provider or network is invoked.
    """
    python, outside_repository = installed_runtime
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    origin_probe = (
        "import json; "
        "import workflow_scheduler.repository as scheduler; "
        "import agent_os_execution_service.scheduler_coding_worker_adapter as worker; "
        "print(json.dumps([scheduler.__file__, worker.__file__]))"
    )
    probe = subprocess.run(
        [str(python), "-c", origin_probe], cwd=outside_repository,
        env=env, capture_output=True, text=True, timeout=20, check=False,
    )
    assert probe.returncode == 0, (probe.stdout, probe.stderr)
    import json

    origins = [Path(item).resolve() for item in json.loads(probe.stdout)]
    installed_root = python.parent.parent.resolve()
    for origin in origins:
        assert origin.is_relative_to(installed_root), origin
        assert "site-packages" in origin.parts, origin

    db, log = tmp_path / "installed-worker.sqlite", tmp_path / "effect.log"
    setup, request = _init(db)
    setup.close()

    def child(stage, expected=0, **extras):
        child_env = _env(db, log, stage, **extras)
        child_env.pop("PYTHONPATH", None)
        child_env["PYTHONNOUSERSITE"] = "1"
        child_env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [str(python), "-c", _CHILD], cwd=outside_repository,
            env=child_env, capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == expected, (
            stage, result.returncode, result.stdout, result.stderr,
        )

    child("crash-after-effect", expected=72)
    assert log.read_text() == request.request_id + "\n"
    token = _token(db, request.task_id)
    assert token
    child("replay", AOS_TOKEN=token)
    child("reconcile", AOS_TOKEN=token)
    assert log.read_text().splitlines() == [request.request_id]
    check = SQLiteRepository(str(db))
    try:
        actual = check.get_task(request.task_id)
        assert actual.status is TaskStatus.COMPLETED
        assert actual.lease_lock is None
        assert actual.payload["result"]["parent_acceptance_verified"] is False
        events = [
            item for item in check.get_audit_log(task_id=request.task_id)
            if item["event_type"] == "task_completed"
        ]
        assert len(events) == 1
    finally:
        check.close()
