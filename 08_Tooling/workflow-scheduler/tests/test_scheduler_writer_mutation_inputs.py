"""F06: real SQLite negative authority and binding mutation tests."""
import json
import sqlite3
import pytest
from workflow_scheduler.models import Task, TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

ID = "different-task"
REQUEST = "different-request"
BINDING = {
    "classification": "launch-bound-provider-receipt-unverified",
    "guidance_identity_sha256": "a" * 64,
    "launch_context_sha256": "b" * 64,
}

@pytest.fixture
def repo(tmp_path):
    db = SQLiteRepository(str(tmp_path / "f06.sqlite"))
    yield db
    db.close()

def claim(repo, *, with_parent=True):
    # Guidance requires an existing active parent workflow (F04).
    if with_parent:
        from workflow_scheduler.models import WorkflowPlan, WorkflowStatus

        repo.create_workflow(WorkflowPlan(workflow_id="workflow", title="t", created_by="owner",
                                          status=WorkflowStatus.RUNNING, tasks=[ID]))
    task = Task(id=ID, workflow_id="workflow", type="test", owner="owner",
                action="coding-worker:fix", idempotency_key="unrelated-idempotency",
                mode=TaskMode.PRODUCTION, production_ready=True,
                payload={"coding_worker_request_id": REQUEST})
    repo.create_task(task)
    token = repo.try_claim_execution(ID, prearm_external_reconciliation=True)
    assert token
    return token

def payload(repo):
    return repo.get_task(ID).payload

def replace_payload(repo, value):
    with sqlite3.connect(repo.db_path) as db:
        db.execute("UPDATE tasks SET payload=? WHERE id=?", (json.dumps(value), ID))

@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("bad", [None, "", 0, False, [], {}])
def test_reservation_rejects_invalid_identity(repo, position, bad):
    token = claim(repo)
    args = [ID, REQUEST, token]
    args[position] = bad
    before = payload(repo)
    assert repo.reserve_coding_worker_launch(*args) is False
    assert payload(repo) == before
    assert repo._get_connection().in_transaction is False

@pytest.mark.parametrize("bad_payload", [
    {"coding_worker_request_id": REQUEST, "external_execution_state": "dispatch_reserved"},
    {"coding_worker_request_id": "foreign", "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": REQUEST, "external_execution_state": "UNCONFIRMED"},
    {"coding_worker_request_id": REQUEST, "external_execution_state": "unconfirmed", "extra": 1},
    {"coding_worker_request_id": REQUEST},
    {"external_execution_state": "unconfirmed"},
    None, [], "not-a-dict",
])
def test_reservation_rejects_corrupt_or_foreign_payload(repo, bad_payload):
    token = claim(repo)
    replace_payload(repo, bad_payload)
    before = payload(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is False
    assert payload(repo) == before

@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("bad", [None, "", 0, False, [], {}])
def test_guidance_rejects_invalid_identity(repo, position, bad):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    args = [ID, REQUEST, token]
    args[position] = bad
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(*args, dict(BINDING)) is False
    assert payload(repo) == before

def malformed_bindings():
    yield None
    yield []
    yield {}
    yield {**BINDING, "extra": "unexpected"}
    yield {k: v for k, v in BINDING.items() if k != "classification"}
    yield {**BINDING, "classification": "wrong"}
    for key in ("guidance_identity_sha256", "launch_context_sha256"):
        for bad in (None, 0, "", "a"*63, "a"*65, "X"+"a"*63, "A"*64, "g"*64, "0"*62+"XX"):
            yield {**BINDING, key: bad}

@pytest.mark.parametrize("binding", list(malformed_bindings()))
def test_guidance_rejects_bad_binding(repo, binding):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(ID, REQUEST, token, binding) is False
    assert payload(repo) == before
    assert repo._get_connection().in_transaction is False

@pytest.mark.parametrize("bad_payload", [
    {"coding_worker_request_id": REQUEST, "external_execution_state": "unconfirmed"},
    {"coding_worker_request_id": "wrong", "external_execution_state": "dispatch_reserved"},
    {"coding_worker_request_id": REQUEST, "external_execution_state": "DISPATCH_RESERVED"},
    {"coding_worker_request_id": REQUEST, "external_execution_state": "dispatch_reserved", "extra": True},
    {"coding_worker_request_id": REQUEST},
    None, [], "not-a-dict",
])
def test_guidance_rejects_unreserved_or_corrupt_state(repo, bad_payload):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    replace_payload(repo, bad_payload)
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(ID, REQUEST, token, dict(BINDING)) is False
    assert payload(repo) == before

def test_guidance_records_exact_binding_once_with_distinct_idempotency(repo):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    assert repo.record_coding_worker_guidance_launch(ID, REQUEST, token, dict(BINDING)) is True
    assert payload(repo) == {
        "coding_worker_request_id": REQUEST,
        "external_execution_state": "dispatch_reserved",
        "guidance_delivery": BINDING,
    }
    assert repo.record_coding_worker_guidance_launch(ID, REQUEST, token, dict(BINDING)) is False

def test_guidance_rejects_wrong_request_and_token(repo):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(ID, "wrong", token, dict(BINDING)) is False
    assert repo.record_coding_worker_guidance_launch(ID, REQUEST, "wrong", dict(BINDING)) is False
    assert payload(repo) == before

def test_sqlite_case_folding_is_equivalent_except_json_object_keys():
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE sample (status TEXT, payload TEXT)")
        db.execute("INSERT INTO sample VALUES ('running', '{\"guidance_delivery\": 1}')")
        assert db.execute("SELECT STATUS FROM SAMPLE").fetchone() == db.execute("select status from sample").fetchone()
        assert db.execute("SELECT json_type(payload, '$.guidance_delivery') FROM sample").fetchone()[0] == "integer"
        assert db.execute("SELECT json_type(payload, '$.GUIDANCE_DELIVERY') FROM sample").fetchone()[0] is None
    finally:
        db.close()


@pytest.mark.parametrize("writer", ["reserve", "guidance"])
def test_silent_sqlite_write_ignore_must_not_report_success(repo, writer):
    token = claim(repo)
    if writer == "guidance":
        assert repo.reserve_coding_worker_launch(ID, REQUEST, token)
    before = payload(repo)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER ignore_writer_update BEFORE UPDATE ON tasks "
            "WHEN NEW.id='different-task' "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
    try:
        if writer == "reserve":
            assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is False
        else:
            assert repo.record_coding_worker_guidance_launch(
                ID, REQUEST, token, dict(BINDING),
            ) is False
        assert payload(repo) == before
        assert repo._get_connection().in_transaction is False
    finally:
        with sqlite3.connect(repo.db_path) as conn:
            conn.execute("DROP TRIGGER ignore_writer_update")


class StringSubclass(str):
    """SQLite accepts string subclasses; authority validation must not."""


@pytest.mark.parametrize("position", [0, 1, 2])
def test_reservation_never_grants_string_subclass_identity(repo, position):
    token = claim(repo)
    inputs = [ID, REQUEST, token]
    inputs[position] = StringSubclass(inputs[position])
    before = payload(repo)
    assert repo.reserve_coding_worker_launch(*inputs) is False
    assert payload(repo) == before


@pytest.mark.parametrize("position", [0, 1, 2])
def test_guidance_never_grants_string_subclass_identity(repo, position):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    inputs = [ID, REQUEST, token]
    inputs[position] = StringSubclass(inputs[position])
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(
        *inputs, dict(BINDING)
    ) is False
    assert payload(repo) == before


def test_guidance_never_grants_dictionary_subclass_binding(repo):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    before = payload(repo)
    class DictionarySubclass(dict):
        pass
    assert repo.record_coding_worker_guidance_launch(
        ID, REQUEST, token, DictionarySubclass(BINDING)
    ) is False
    assert payload(repo) == before


@pytest.mark.parametrize("key", ["guidance_identity_sha256", "launch_context_sha256"])
def test_guidance_rejects_string_subclasses_in_digest(repo, key):
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    binding = dict(BINDING)
    binding[key] = StringSubclass(binding[key])
    before = payload(repo)
    assert repo.record_coding_worker_guidance_launch(
        ID, REQUEST, token, binding
    ) is False
    assert payload(repo) == before


@pytest.mark.parametrize("workflow_status", ["draft", "pending", "running"])
def test_reserved_launch_still_allowed_for_nonstopped_registered_workflow(repo, workflow_status):
    # F04 protects cancellation without denying a legitimate active parent.
    token = claim(repo, with_parent=False)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(
            "INSERT INTO workflows (workflow_id, title, created_by, mode, status, "
            "tasks, dependencies, metadata, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("workflow", "fixture", "owner", "production", workflow_status,
             "[]", "{}", "{}", "2026-12-18T00:00:00Z", "2026-12-18T00:00:00Z"),
        )
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    assert payload(repo)["external_execution_state"] == "dispatch_reserved"


def test_guidance_stored_bytes_are_deterministically_sorted(repo):
    # Determinism matters for downstream evidence snapshots and byte comparisons.
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    assert repo.record_coding_worker_guidance_launch(
        ID, REQUEST, token, dict(BINDING),
    ) is True
    expected = {
        "coding_worker_request_id": REQUEST,
        "external_execution_state": "dispatch_reserved",
        "guidance_delivery": BINDING,
    }
    with sqlite3.connect(repo.db_path) as connection:
        raw = connection.execute(
            "SELECT payload FROM tasks WHERE id=?", (ID,),
        ).fetchone()[0]
    assert raw == json.dumps(expected, sort_keys=True)
    assert json.loads(raw)["guidance_delivery"] == BINDING


def test_guidance_json_canonicalization_sorts_reverse_order_binding(repo):
    # Mutating sort_keys=True otherwise survives when fixtures happen to
    # insert all keys alphabetically. Real callers may use any key order.
    token = claim(repo)
    assert repo.reserve_coding_worker_launch(ID, REQUEST, token) is True
    reverse_binding = {key: BINDING[key] for key in reversed(tuple(BINDING))}
    assert list(reverse_binding) != sorted(reverse_binding)
    assert repo.record_coding_worker_guidance_launch(
        ID, REQUEST, token, reverse_binding,
    ) is True
    expected = {
        "coding_worker_request_id": REQUEST,
        "external_execution_state": "dispatch_reserved",
        "guidance_delivery": reverse_binding,
    }
    with sqlite3.connect(repo.db_path) as db:
        raw = db.execute("SELECT payload FROM tasks WHERE id=?", (ID,)).fetchone()[0]
    assert raw == json.dumps(expected, sort_keys=True)
    assert json.loads(raw)["guidance_delivery"] == BINDING
