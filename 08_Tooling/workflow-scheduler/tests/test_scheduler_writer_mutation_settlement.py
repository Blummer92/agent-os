"""F06: terminal writer mutation controls using real SQLite.

Only same-host state, no provider dispatch. Settlement requires the
one-use reservation and the one committed dispatch authorization for the
exact original claim (QA #4437 Q-01), so tests that settle first commit
both through the real writers.
The task's idempotency key equals its coding-worker request ID (owner
policy, QA 4424 N-1); one test simulates a row registered before that rule.
"""
import json
import math
import sqlite3

import pytest
from workflow_scheduler.models import (
    ApprovalDecision, ApprovalRequest, Task, TaskMode, TaskStatus,
)
from workflow_scheduler.repository import SQLiteRepository

TASK_ID = "worker-task"
REQUEST = "worker-request"


@pytest.fixture
def repo(tmp_path):
    database = SQLiteRepository(str(tmp_path / "f06-terminal.sqlite"))
    yield database
    database.close()


def claimed(repo):
    task = Task(
        id=TASK_ID, workflow_id="workflow", type="test", owner="owner",
        action="coding-worker:fix", idempotency_key=REQUEST,
        mode=TaskMode.PRODUCTION, production_ready=True,
        payload={"coding_worker_request_id": REQUEST},
    )
    repo.create_task(task)
    # Reservation requires an existing active parent (QA 4424 E4).
    with sqlite3.connect(repo.db_path) as db:
        db.execute(
            "INSERT INTO workflows (workflow_id, title, created_by, mode, status, "
            "tasks, dependencies, metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("workflow", "test", "owner", "production", "running", f'["{TASK_ID}"]',
             "{}", "{}", "2026-12-18T00:00:00Z", "2026-12-18T00:00:00Z"),
        )
    token = repo.try_claim_execution(task.id, prearm_external_reconciliation=True)
    assert isinstance(token, str) and token
    return token


def authorized(repo, token):
    """Reserve and commit the one provider dispatch decision, as dispatch does."""
    repo.create_approval_request(ApprovalRequest(
        id="approval-" + token, task_id=TASK_ID, requested_by="owner",
        decision=ApprovalDecision.APPROVED,
    ))
    assert repo.reserve_coding_worker_launch(TASK_ID, REQUEST, token) is True
    assert repo.authorize_coding_worker_provider_dispatch(TASK_ID, REQUEST, token) is True
    return token


def state(repo):
    task = repo.get_task(TASK_ID)
    return task.status, task.lease_lock, task.payload


def overwrite(repo, payload):
    with sqlite3.connect(repo.db_path) as db:
        db.execute("UPDATE tasks SET payload=? WHERE id=?", (json.dumps(payload), TASK_ID))


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("invalid", [None, "", 0, False, [], {}])
def test_invalid_settlement_identity_raises_before_any_write(repo, index, invalid):
    token = claimed(repo)
    args = [TASK_ID, REQUEST, token]
    args[index] = invalid
    before = state(repo)
    with pytest.raises(ValueError, match="^unconfirmed settlement input invalid$"):
        repo.settle_unconfirmed_execution(
            args[0], args[1], claim_token=args[2],
            success=True, output={"proof": True},
        )
    assert state(repo) == before


@pytest.mark.parametrize(("success", "output"), [
    (None, {}), (0, {}), (1, {}), ("true", {}), ([], {}),
    (True, None), (True, []), (True, "not-a-dict"), (True, 0),
    (False, {}), (False, []), (False, "not-allowed"),
])
def test_settlement_requires_exact_success_and_output_contract(repo, success, output):
    token = claimed(repo)
    before = state(repo)
    with pytest.raises(ValueError, match="^unconfirmed settlement input invalid$"):
        repo.settle_unconfirmed_execution(
            TASK_ID, REQUEST, claim_token=token, success=success, output=output,
        )
    assert state(repo) == before


@pytest.mark.parametrize("output", [
    {"bad": float("nan")}, {"bad": math.inf}, {"bad": -math.inf},
    {"bad": {1, 2}}, {"bad": object()},
])
def test_nonfinite_or_nonserializable_result_is_refused(repo, output):
    token = claimed(repo)
    before = state(repo)
    with pytest.raises(ValueError, match="^unconfirmed settlement output invalid$"):
        repo.settle_unconfirmed_execution(
            TASK_ID, REQUEST, claim_token=token, success=True, output=output,
        )
    assert state(repo) == before


@pytest.mark.parametrize("bad_payload", [
    {"coding_worker_request_id": REQUEST, "external_execution_state": "UNKNOWN"},
    {"coding_worker_request_id": REQUEST, "external_execution_state": "UNCONFIRMED"},
    {"coding_worker_request_id": "foreign", "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": REQUEST},
    None, [], ["not-a-dict"],
])
def test_unknown_or_foreign_original_claim_is_never_settled(repo, bad_payload):
    token = claimed(repo)
    overwrite(repo, bad_payload)
    before = state(repo)
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token,
        success=True, output={"proof": True},
    ) is False
    assert state(repo) == before
    assert repo._get_connection().in_transaction is False


@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("stage", ["claimed", "reserved"])
def test_unlaunched_claim_is_never_settled(repo, success, stage):
    """Q-01: no reservation, or no committed authorization, means no result."""
    token = claimed(repo)
    if stage == "reserved":
        assert repo.reserve_coding_worker_launch(TASK_ID, REQUEST, token) is True
    before = state(repo)
    output = {"proof": True} if success else None
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=success, output=output,
    ) is False
    assert state(repo) == before
    assert repo._get_connection().in_transaction is False
    assert not any(e["event_type"] in ("task_completed", "task_failed")
                   for e in repo.get_audit_log(task_id=TASK_ID))


@pytest.mark.parametrize("success", [True, False])
def test_cancelled_parent_without_authorization_is_never_settled(repo, success):
    """Q-01 B3: claim, then cancel, then settle-success must refuse."""
    token = claimed(repo)
    with sqlite3.connect(repo.db_path) as db:
        db.execute("UPDATE workflows SET status='cancelled' WHERE workflow_id='workflow'")
    before = state(repo)
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=success,
        output={"proof": True} if success else None,
    ) is False
    assert state(repo) == before


@pytest.mark.parametrize("column,value", [
    ("request_id", "foreign-request"),
    ("claim_token_sha256", "0" * 64),
])
def test_authorization_for_another_request_or_claim_does_not_settle(repo, column, value):
    """Q-01: the authorization row must bind this request and this claim."""
    token = authorized(repo, claimed(repo))
    with sqlite3.connect(repo.db_path) as db:
        db.execute(f"UPDATE coding_worker_dispatch_authorizations SET {column}=?", (value,))
    before = state(repo)
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=True, output={"proof": True},
    ) is False
    assert state(repo) == before


def test_authorized_launch_settles_once_after_a_later_cancel(repo):
    """Q-01 B2: a stop committed after authorization is ordered after launch."""
    token = authorized(repo, claimed(repo))
    with sqlite3.connect(repo.db_path) as db:
        db.execute("UPDATE workflows SET status='cancelled' WHERE workflow_id='workflow'")
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=True, output={"proof": True},
    ) is True
    assert repo.get_task(TASK_ID).status is TaskStatus.COMPLETED
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=True, output={"proof": True},
    ) is False


@pytest.mark.parametrize("success", [True, False])
def test_terminal_settlement_payload_and_audit_are_exactly_once(repo, success):
    token = authorized(repo, claimed(repo))
    output = {"nested": {"safe": True}, "values": [1, 2]} if success else None
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=success, output=output,
    ) is True
    task = repo.get_task(TASK_ID)
    assert task.status is (TaskStatus.COMPLETED if success else TaskStatus.FAILED)
    assert task.lease_lock is None
    assert "external_execution_state" not in task.payload
    if success:
        assert task.payload["result"] == output
        assert "RESULT" not in task.payload
    else:
        assert task.payload["error"] == "coding-worker-independently-verified-failure"
        assert "ERROR" not in task.payload
    events = [entry for entry in repo.get_audit_log(task_id=TASK_ID)
              if entry["event_type"] in ("task_completed", "task_failed")]
    assert len(events) == 1
    e = events[0]
    kind = "task_completed" if success else "task_failed"
    assert e["event_type"] == kind
    assert e["task_id"] == TASK_ID
    assert e["workflow_id"] == "workflow"
    envelope = json.loads(e["details"])
    assert envelope == {
        "__workflow_scheduler_audit_envelope_version__": 1,
        "timestamp": envelope["timestamp"],
        "event_type": kind,
        "task_id": TASK_ID,
        "workflow_id": "workflow",
        "status_before": "running",
        "status_after": "completed" if success else "failed",
        "details": ({"result": output} if success else {
            "error": "coding-worker-independently-verified-failure",
            "is_transient": False,
        }),
    }
    assert isinstance(envelope["timestamp"], str)
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token, success=success, output=output,
    ) is False
    assert len([entry for entry in repo.get_audit_log(task_id=TASK_ID)
                if entry["event_type"] in ("task_completed", "task_failed")]) == 1


def test_correct_request_differs_from_idempotency_and_wrong_claim_is_refused(repo):
    """A row registered before the one-identity rule can still be settled."""
    token = authorized(repo, claimed(repo))
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE tasks SET idempotency_key='legacy-idempotency' WHERE id=?",
                     (TASK_ID,))
    before = state(repo)
    assert repo.settle_unconfirmed_execution(
        TASK_ID, "wrong-request", claim_token=token,
        success=True, output={"proof": True},
    ) is False
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token="wrong-token",
        success=True, output={"proof": True},
    ) is False
    assert state(repo) == before
    assert repo.settle_unconfirmed_execution(
        TASK_ID, REQUEST, claim_token=token,
        success=True, output={"proof": True},
    ) is True
    assert repo.get_task(TASK_ID).payload["result"] == {"proof": True}


def test_sqlite_ignored_settlement_update_never_reports_success_or_audit(repo):
    token = authorized(repo, claimed(repo))
    before = state(repo)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER ignore_settlement_update BEFORE UPDATE ON tasks "
            "WHEN NEW.id='worker-task' "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
    try:
        assert repo.settle_unconfirmed_execution(
            TASK_ID, REQUEST, claim_token=token,
            success=True, output={"proof": True},
        ) is False
        assert state(repo) == before
        assert repo._get_connection().in_transaction is False
        assert not any(
            e["event_type"] == "task_completed"
            for e in repo.get_audit_log(task_id=TASK_ID)
        )
    finally:
        with sqlite3.connect(repo.db_path) as conn:
            conn.execute("DROP TRIGGER ignore_settlement_update")


class StringSubclass(str):
    """Only canonical strings can identify a protected settlement."""


@pytest.mark.parametrize("position", [0, 1, 2])
def test_settlement_rejects_string_subclasses(repo, position):
    token = claimed(repo)
    values = [TASK_ID, REQUEST, token]
    values[position] = StringSubclass(values[position])
    previous = state(repo)
    with pytest.raises(ValueError, match="^unconfirmed settlement input invalid$"):
        repo.settle_unconfirmed_execution(
            values[0], values[1], claim_token=values[2],
            success=True, output={"proof": True},
        )
    assert state(repo) == previous
