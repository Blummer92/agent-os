"""SQLite repository for Workflow Scheduler persistence.

Threading contract
-------------------
This repository may be shared by multiple same-process worker threads
(Phase 2E parallel task dispatch). The formal invariant:

  - Every access to the SQLite connection or any cursor object must occur
    either (a) inside a public method while self._lock is held, or
    (b) inside an internal helper method that is called only from a
    public method while self._lock is already held.
  - Public methods (create_workflow, get_workflow, update_workflow,
    create_task, get_task, update_task, list_workflow_tasks,
    create_approval_request, get_approval_request,
    update_approval_decision, log_event, get_audit_log, close) are the
    only lock-acquiring entry points -- each wraps its entire body in
    `with self._lock:`.
  - Internal helpers (_get_connection, _init_db, _migrate_tasks_table)
    assume the lock is already held by their caller and never acquire
    self._lock themselves.
  - self._lock is a threading.RLock (not a plain Lock) so a public
    method that calls an already-locked internal helper -- or, in
    update_approval_decision's case, calls another public method
    (get_approval_request) while its own lock is held -- does not
    deadlock.
  - No code path may touch self._connection or a cursor outside a
    locked context.

This guarantees safe same-process, multi-threaded sharing of one
repository instance. It does not add cross-process locking, which is
out of scope.
"""

import hashlib
import json
import os
import posixpath
import sqlite3
import uuid
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from workflow_scheduler.audit.audit_logger import AuditEvent
from workflow_scheduler.models import (
    ApprovalDecision,
    ApprovalRequest,
    Task,
    TaskMode,
    TaskStatus,
    WorkflowPlan,
    WorkflowMode,
    WorkflowStatus,
)
from workflow_scheduler.time_utils import parse_utc_storage, utc_now, utc_storage_string


def _remember(obj, status: str, stamp: str) -> None:
    # Store exact DB text so legacy ISO spellings still compare byte for byte.
    obj._repository_snapshot = (status, stamp)


def _write_stamp(obj, old_stamp: str | None) -> str:
    value = obj.updated_at
    if old_stamp is not None:
        previous = parse_utc_storage(old_stamp)
        if value <= previous:
            value = max(utc_now(), previous + timedelta(microseconds=1))
    return utc_storage_string(value)


def _exact_sqlite_fields(row: sqlite3.Row | None, required: tuple[str, ...]) -> dict[str, Any] | None:
    """Refuse ambiguous/noncanonical row column identities.

    sqlite3.Row string indexing is case-insensitive, and dict(row)
    re-queries through that same lookup. Materialize exact names and
    positional values instead; no alias is allowed to impersonate a
    protected field.
    """
    if row is None:
        return None
    names = row.keys()
    # Deliberately fail closed on ANY casefold collision in the row, even an
    # unrelated Foo/foo pair (Muse F05 sibling policy). Every protected
    # writer SELECTs its own explicit column list, so a new aliased column
    # pair in one of those SELECTs disables that writer visibly, in tests,
    # instead of silently changing which value is read (QA 4424 N-2: kept
    # as a documented, tested constraint rather than narrowed).
    if len(names) != len({name.casefold() for name in names}):
        return None
    columns = dict(zip(names, row))
    if any(name not in columns for name in required):
        return None
    return columns


def _refuse_nonfinite_json(token: str) -> None:
    """json.loads parse_constant hook: NaN and infinities are not JSON results."""
    raise ValueError("non-finite JSON number")


def _require_one_coding_worker_identity(task: Task) -> None:
    """One coding-worker identity model (owner policy, QA 4424 N-1).

    A task that carries a coding-worker request ID must use that same ID as
    its idempotency key, so reservation, guidance, settlement and the
    protected recovery readback all name one request. A mismatched task is
    refused at registration instead of reserving a launch that its recovery
    could never read back. The shared ID must also be non-empty: every
    protected writer requires a non-empty request ID, so an empty identity
    could claim but never reserve, abort, recover or settle, stranding the
    task RUNNING with no exit (independent Linux QA P2).


    The shared ID must also be an exact ``str`` (QA #4437 Q-08). An int,
    bool or float equal to its idempotency key registered and claimed, then
    every protected writer refused the non-string ID: the same permanent
    RUNNING trap. A dict-subclass payload is checked like a dict, so it
    cannot bypass the rule (Q-12 F3).
    """
    if isinstance(task.payload, dict) and "coding_worker_request_id" in task.payload:
        request_id = task.payload["coding_worker_request_id"]
        if request_id != task.idempotency_key:
            raise ValueError(
                "coding-worker request ID must equal the task idempotency key")
        if request_id == "":
            raise ValueError("coding-worker request ID must be non-empty")
        if type(request_id) is not str or type(task.idempotency_key) is not str:
            raise ValueError("coding-worker request ID must be an exact string")


def _holds_original_execution_claim(row: sqlite3.Row | None, token: str) -> bool:
    """Require an exact original RUNNING claim with a nonempty token."""
    if type(token) is not str or not token:
        return False
    fields = _exact_sqlite_fields(
        row, ("status", "execution_claim_token", "lease_lock"),
    )
    return (fields is not None
            and fields["status"] == TaskStatus.RUNNING.value
            and fields["execution_claim_token"] == token
            and bool(fields["lease_lock"]))

_HEX = frozenset("0123456789abcdef")

# QA #4437 Q-02: holder liveness is read from the kernel, never asserted by a
# caller. The process that takes a coding-worker claim is bound, in the claim
# transaction, to its own cgroup v2 directory as the kernel reports it. Only
# that directory's removal (the kernel refuses rmdir while any process is in
# it) proves the holder terminated. Tests point these at a disposable tree.
_CGROUP_V2_ROOT = "/sys/fs/cgroup"
_PROC_SELF_CGROUP = "/proc/self/cgroup"
_MAX_HOLDER_CGROUP_LENGTH = 1024


def _current_holder_cgroup() -> str | None:
    """This process's own cgroup v2 directory, or None when it cannot be known.

    Read from the kernel's per-process record, never from a caller argument.
    Only the unified (``0::``) hierarchy counts; a host without cgroup v2
    mounted at ``_CGROUP_V2_ROOT`` can bind no holder that recovery could
    ever prove terminated.
    """
    try:
        with open(_PROC_SELF_CGROUP, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if not os.path.isfile(posixpath.join(_CGROUP_V2_ROOT, "cgroup.controllers")):
        return None
    for line in lines:
        if line.startswith("0::"):
            relative = line[3:]
            if (not relative.startswith("/") or "\x00" in relative
                    or posixpath.normpath(relative) != relative):
                return None
            path = _CGROUP_V2_ROOT if relative == "/" else _CGROUP_V2_ROOT + relative
            return path if len(path) <= _MAX_HOLDER_CGROUP_LENGTH else None
    return None


def current_holder_cgroup() -> str | None:
    """The cgroup a claim taken by this process would be bound to (read-only).

    Host preflight uses it to refuse a host where a claim could never be
    recovered: ``None`` means unknown, and the cgroup v2 root is never removed.
    """
    path = _current_holder_cgroup()
    return None if path == _CGROUP_V2_ROOT else path


def _holder_cgroup_removed(path: object) -> bool:
    """Kernel proof that the bound holder cgroup is empty and gone.

    The cgroup v2 root itself can never be removed, so a holder that ran in
    it can never be proven terminated. Anything that is not the exact form
    ``_current_holder_cgroup`` records is refused.
    """
    if (type(path) is not str
            or not path.startswith(_CGROUP_V2_ROOT + "/")
            or posixpath.normpath(path) != path
            or len(path) > _MAX_HOLDER_CGROUP_LENGTH
            or not os.path.isfile(posixpath.join(_CGROUP_V2_ROOT, "cgroup.controllers"))):
        return False
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False  # unreadable is not removed
    return False


def _is_sha256_hex(value: object) -> bool:
    return type(value) is str and len(value) == 64 and set(value) <= _HEX


@dataclass(frozen=True, slots=True, kw_only=True)
class HolderTerminationAttestation:
    """A recovery controller's claim that the process holding ONE claim terminated.

    The protected recovery controller binds the exact task, request and
    original claim token (by digest) to the canonical contained-termination
    evidence of the holder's invocation plus the review that authorized the
    recovery. Any caller can construct this object, so it is NOT proof on
    its own (QA #4437 Q-02): recovery also requires that the attested
    invocation cgroup is the one the repository bound when the claim was
    taken, and that the kernel shows that cgroup removed. As in ``OrphanedLeaseRecoveryRequest``, there is no field for
    lease age, heartbeat absence, PID absence or a belief that the holder is
    probably dead, because none of those prove termination.
    """

    task_id: str
    request_id: str
    claim_token_sha256: str
    termination_evidence: object
    review_evidence_identity: str

    def __post_init__(self) -> None:
        from workflow_scheduler.execution.posix_process_adapter import (
            ContainedTerminationEvidence,
            ServiceInvocationTerminationEvidence,
        )

        for name in ("task_id", "request_id", "review_evidence_identity"):
            value = getattr(self, name)
            if type(value) is not str or not value or len(value) > 512:
                raise ValueError(f"{name} must be a bounded non-empty string")
        if not _is_sha256_hex(self.claim_token_sha256):
            raise ValueError("claim_token_sha256 must be lowercase sha256 hex")
        if type(self.termination_evidence) not in (
                ContainedTerminationEvidence, ServiceInvocationTerminationEvidence):
            raise TypeError(
                "termination_evidence must be an exact ContainedTerminationEvidence "
                "or ServiceInvocationTerminationEvidence")

    def proves_termination_of(self, task_id: str, request_id: str, claim_token: str) -> bool:
        return (self.task_id == task_id
                and self.request_id == request_id
                and self.claim_token_sha256
                == hashlib.sha256(claim_token.encode()).hexdigest()
                and self.termination_evidence.termination_proven is True)


class SQLiteRepository:
    """SQLite-backed persistence layer for workflows, tasks, and audit events."""

    @contextmanager
    def _write_transaction(self):
        """Begin write immediately; roll back on all exceptions and lock timeouts.

        Callers hold self._lock. This is not an execution-authorization grant.
        """
        conn = self._get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def __init__(self, db_path: str = ":memory:"):
        """Initialize repository with SQLite database."""
        self.db_path = db_path
        self._connection: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()
        try:
            self._init_db()
        except BaseException:
            # A failed migration/concurrent schema lock must not retain the
            # constructor's SQLite connection or its transaction.
            self.close()
            raise

    def _init_db(self) -> None:
        """Initialize database schema.

        Acquires self._lock itself: construction is inherently
        single-threaded (no other thread can hold a reference to `self`
        until __init__ returns), but locking here anyway keeps the
        invariant uniformly true -- every connection/cursor access in
        this class happens under self._lock, with no exceptions to audit.
        """
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            cursor = conn.cursor()
            # Serialize every schema check and additive migration (tasks and
            # approval_requests) across processes: PRAGMA-then-ALTER is only
            # safe inside one write transaction.


            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    tasks TEXT NOT NULL,
                    dependencies TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    action TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    approval_required BOOLEAN NOT NULL,
                    depends_on TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    lease_lock TEXT,
                    production_ready BOOLEAN NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT,
                    max_retries INTEGER NOT NULL DEFAULT 3,
                    paused_from_status TEXT,
                    batch_id TEXT,
                    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id)
                )
                """
            )
            self._migrate_tasks_table(cursor)

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_requests (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    requested_by TEXT NOT NULL,
                    approver TEXT,
                    decision TEXT NOT NULL,
                    reason TEXT,
                    created_at TEXT NOT NULL,
                    decided_at TEXT,
                    workflow_wait INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (task_id) REFERENCES tasks(id)
                )
                """
            )

            cursor.execute("PRAGMA table_info(approval_requests)")
            if "workflow_wait" not in {row[1] for row in cursor.fetchall()}:
                cursor.execute(
                    "ALTER TABLE approval_requests "
                    "ADD COLUMN workflow_wait INTEGER NOT NULL DEFAULT 0"
                )

            # F04: one row per task records the single committed provider
            # dispatch authorization. Additive; the task row is unchanged.
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS coding_worker_dispatch_authorizations (
                    task_id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    claim_token_sha256 TEXT NOT NULL,
                    authorized_at TEXT NOT NULL
                )
                """
            )

            # Q-02: the kernel-reported cgroup of the process that took each
            # prearmed coding-worker claim, bound to that claim's token digest.
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS coding_worker_claim_holders (
                    task_id TEXT PRIMARY KEY,
                    claim_token_sha256 TEXT NOT NULL,
                    holder_cgroup TEXT,
                    bound_at TEXT NOT NULL
                )
                """
            )

            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    task_id TEXT,
                    workflow_id TEXT,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )


    def _migrate_tasks_table(self, cursor: sqlite3.Cursor) -> None:
        """Add columns to a pre-existing tasks table that predate them.

        Internal helper: assumes self._lock is already held by the
        caller (_init_db). Does not acquire the lock itself.
        """
        cursor.execute("PRAGMA table_info(tasks)")
        existing_columns = {row[1] for row in cursor.fetchall()}

        if "retry_count" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
        if "next_retry_at" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN next_retry_at TEXT")
        if "max_retries" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 3")
        if "paused_from_status" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN paused_from_status TEXT")
        if "batch_id" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN batch_id TEXT")
        if "execution_claim_token" not in existing_columns:
            cursor.execute("ALTER TABLE tasks ADD COLUMN execution_claim_token TEXT")

    def _get_connection(self) -> sqlite3.Connection:
        """Get or create database connection.

        Internal helper: assumes self._lock is already held by the
        caller. Does not acquire the lock itself. check_same_thread=False
        is required so worker threads other than the one that created
        the connection may use it -- safety across threads is provided
        entirely by self._lock serializing all access, not by SQLite's
        own same-thread check.
        """
        if self._connection is None:
            self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
            self._connection.row_factory = sqlite3.Row
        return self._connection

    def close(self) -> None:
        """Close database connection. Safe to call concurrently from
        multiple threads, and safe to call more than once."""
        with self._lock:
            if self._connection:
                self._connection.close()
                self._connection = None

    def create_workflow(self, workflow: WorkflowPlan) -> None:
        """Store workflow in database."""
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            cursor = conn.cursor()

            self._insert_workflow(cursor, workflow)
            conn.commit()
            _remember(workflow, workflow.status.value, utc_storage_string(workflow.updated_at))

    def create_workflow_with_tasks(self, workflow: WorkflowPlan, tasks: List[Task]) -> bool:
        """Commit a complete validated workflow and its creation audit, or none."""
        ids = [task.id for task in tasks]
        if not ids or ids != workflow.tasks or len(ids) != len(set(ids)) or any(
            task.workflow_id != workflow.workflow_id or task.depends_on != workflow.dependencies.get(task.id, [])
            for task in tasks
        ):
            raise ValueError("Workflow task set does not match the plan")
        with self._lock:
            conn = self._get_connection()
            try:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    cursor = conn.cursor()
                    self._insert_workflow(cursor, workflow)
                    for task in tasks:
                        self._insert_task(cursor, task)
                    event = AuditEvent(
                        timestamp=utc_storage_string(utc_now()),
                        event_type="workflow_created",
                        task_id=None,
                        workflow_id=workflow.workflow_id,
                        status_before=None,
                        status_after=workflow.status.value,
                        details={"title": workflow.title, "created_by": workflow.created_by},
                    )
                    self._insert_event(
                        cursor, event.event_type, event.task_id, event.workflow_id,
                        event.to_record_details(),
                    )
            except (sqlite3.IntegrityError, sqlite3.OperationalError):
                return False
            _remember(workflow, workflow.status.value, utc_storage_string(workflow.updated_at))
            for task in tasks:
                _remember(task, task.status.value, utc_storage_string(task.updated_at))
            return True

    def list_workflows(self) -> List[Dict[str, Any]]:
        """Read only the workflow summary fields, in stable ID order."""
        with self._lock:
            conn = self._get_connection()
            rows = conn.execute("SELECT workflow_id, title, status, mode FROM workflows ORDER BY workflow_id")
            return [dict(row) for row in rows]

    @staticmethod
    def _insert_workflow(cursor, workflow: WorkflowPlan) -> None:
        cursor.execute(
            """
            INSERT INTO workflows
            (workflow_id, title, created_by, mode, status, tasks, dependencies, metadata, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                workflow.workflow_id,
                workflow.title,
                workflow.created_by,
                workflow.mode.value,
                workflow.status.value,
                json.dumps(workflow.tasks),
                json.dumps(workflow.dependencies),
                json.dumps(workflow.metadata),
                utc_storage_string(workflow.created_at),
                utc_storage_string(workflow.updated_at),
            ),
        )

    def get_workflow(self, workflow_id: str) -> Optional[WorkflowPlan]:
        """Retrieve workflow from database."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT * FROM workflows WHERE workflow_id = ?", (workflow_id,))
            row = cursor.fetchone()

            if not row:
                return None

            workflow = WorkflowPlan(
                workflow_id=row["workflow_id"],
                title=row["title"],
                created_by=row["created_by"],
                mode=WorkflowMode(row["mode"]),
                status=WorkflowStatus(row["status"]),
                tasks=json.loads(row["tasks"]),
                dependencies=json.loads(row["dependencies"]),
                metadata=json.loads(row["metadata"]),
                created_at=parse_utc_storage(row["created_at"]),
                updated_at=parse_utc_storage(row["updated_at"]),
            )
            _remember(workflow, row["status"], row["updated_at"])
            return workflow

    def update_workflow(
        self, workflow: WorkflowPlan, *,
        audit_events: tuple[AuditEvent, ...] | None = None,
    ) -> bool:
        """Update workflow in database.

        Conditional transition guard (Repair B): a terminal workflow is
        never overwritten, and a non-terminal workflow may only stay in
        place (metadata-only write) or move forward along a legitimate
        transition (draft -> pending, draft/pending -> running/paused/cancelled,
        running -> paused/completed/failed/cancelled/governance_blocked,
        paused -> running/cancelled). A stale snapshot that would reverse
        a workflow (e.g. completed -> running, paused -> draft) is
        refused as a no-op; the return value reports whether the write
        landed. Existing callers that ignore the return value keep
        working, with the DB row unchanged on refusal. A repository-loaded
        snapshot must still match both the status and timestamp it read.
        Completion compares actual settled task identities under a SQLite
        write transaction; the number of completed tasks alone is not proof.

        ``audit_events`` (one ``workflow_cancelled`` event for a cancel)
        commits with the status write in the same transaction (QA #4437 Q-07).
        """
        if audit_events is not None and (
                workflow.status is not WorkflowStatus.CANCELLED
                or type(audit_events) is not tuple or len(audit_events) != 1
                or type(audit_events[0]) is not AuditEvent
                or audit_events[0].event_type != "workflow_cancelled"
                or audit_events[0].task_id is not None
                or audit_events[0].workflow_id != workflow.workflow_id
                or audit_events[0].status_after != WorkflowStatus.CANCELLED.value
                or type(audit_events[0].details) is not dict):
            raise ValueError("Workflow and transition audit mismatch")
        with self._lock:
            old_status, old_stamp = getattr(workflow, "_repository_snapshot", (None, None))
            new_stamp = _write_stamp(workflow, old_stamp)
            conn = self._get_connection()
            cursor = conn.cursor()

            task_ids = workflow.tasks
            with conn:
                # The status UPDATE and its audit INSERT share the implicit
                # transaction that this `with conn` block commits or rolls back.
                if workflow.status is WorkflowStatus.COMPLETED:
                    conn.execute("BEGIN IMMEDIATE")
                    if not self._completion_matches_persisted_tasks(cursor, workflow.workflow_id, task_ids):
                        return False
                cursor.execute(
                    """
                    UPDATE workflows
                    SET status = ?, tasks = ?, dependencies = ?, metadata = ?, updated_at = ?
                    WHERE workflow_id = ?
                      AND (? IS NULL OR (status = ? AND updated_at = ?))
                      AND status NOT IN ('completed','failed','cancelled','governance_blocked')
                      AND (
                        status = ?
                        OR (status = 'draft' AND ? = 'pending')
                        OR (status IN ('draft','pending') AND ? IN ('running','paused','cancelled'))
                        OR (status = 'running' AND ? IN ('paused','completed','failed','cancelled','governance_blocked'))
                        OR (status = 'paused' AND ? IN ('running','cancelled'))
                      )
                    """,
                    (
                        workflow.status.value,
                        json.dumps(task_ids),
                        json.dumps(workflow.dependencies),
                        json.dumps(workflow.metadata),
                        new_stamp,
                        workflow.workflow_id,
                        old_status, old_status, old_stamp,
                        workflow.status.value,
                        workflow.status.value,
                        workflow.status.value,
                        workflow.status.value,
                        workflow.status.value,
                    ),
                )
                if audit_events is not None and cursor.rowcount == 1:
                    event = audit_events[0]
                    self._insert_event(conn.cursor(), event.event_type, None,
                                       event.workflow_id, event.to_record_details())
            if cursor.rowcount != 1:
                return False
            _remember(workflow, workflow.status.value, new_stamp)
            workflow.updated_at = parse_utc_storage(new_stamp)
            return True

    @staticmethod
    def _completion_matches_persisted_tasks(cursor, workflow_id: str, task_ids: list[str]) -> bool:
        if not task_ids:
            return False
        plan = cursor.execute(
            "SELECT tasks FROM workflows WHERE workflow_id = ?", (workflow_id,),
        ).fetchone()
        if plan is None or json.loads(plan["tasks"]) != task_ids:
            return False
        rows = cursor.execute(
            "SELECT id, status, execution_claim_token, lease_lock FROM tasks WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchall()
        return {row["id"] for row in rows} == set(task_ids) and all(
            row["status"] == TaskStatus.COMPLETED.value
            and row["execution_claim_token"] is None and row["lease_lock"] is None
            for row in rows
        )

    def create_task(self, task: Task) -> None:
        """Store task in database."""
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            cursor = conn.cursor()

            self._insert_task(cursor, task)
            conn.commit()
            _remember(task, task.status.value, utc_storage_string(task.updated_at))

    @staticmethod
    def _insert_task(cursor, task: Task) -> None:
        _require_one_coding_worker_identity(task)
        cursor.execute(
            """
            INSERT INTO tasks
            (id, workflow_id, type, owner, action, idempotency_key, status, mode, priority,
             approval_required, depends_on, payload, lease_lock, production_ready, created_at, updated_at,
             retry_count, next_retry_at, max_retries, paused_from_status, batch_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task.id,
                task.workflow_id,
                task.type,
                task.owner,
                task.action,
                task.idempotency_key,
                task.status.value,
                task.mode.value,
                task.priority,
                task.approval_required,
                json.dumps(task.depends_on),
                json.dumps(task.payload),
                utc_storage_string(task.lease_lock) if task.lease_lock else None,
                task.production_ready,
                utc_storage_string(task.created_at),
                utc_storage_string(task.updated_at),
                task.retry_count,
                utc_storage_string(task.next_retry_at) if task.next_retry_at else None,
                task.max_retries,
                task.paused_from_status,
                task.batch_id,
            ),
        )

    def get_task(self, task_id: str) -> Optional[Task]:
        """Retrieve task from database."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = cursor.fetchone()

            if not row:
                return None

            task = Task(
                id=row["id"],
                workflow_id=row["workflow_id"],
                type=row["type"],
                owner=row["owner"],
                action=row["action"],
                idempotency_key=row["idempotency_key"],
                status=TaskStatus(row["status"]),
                mode=TaskMode(row["mode"]),
                priority=row["priority"],
                approval_required=bool(row["approval_required"]),
                depends_on=json.loads(row["depends_on"]),
                payload=json.loads(row["payload"]),
                lease_lock=parse_utc_storage(row["lease_lock"]) if row["lease_lock"] else None,
                production_ready=bool(row["production_ready"]),
                created_at=parse_utc_storage(row["created_at"]),
                updated_at=parse_utc_storage(row["updated_at"]),
                retry_count=row["retry_count"],
                next_retry_at=parse_utc_storage(row["next_retry_at"]) if row["next_retry_at"] else None,
                max_retries=row["max_retries"],
                paused_from_status=row["paused_from_status"],
                batch_id=row["batch_id"],
            )
            _remember(task, row["status"], row["updated_at"])
            return task

    def _validate_transition_audits(
        self, task: Task, audit_events: tuple[AuditEvent, ...], *, claimed: bool = True,
    ) -> None:
        # An ordinary method (not a staticmethod) so mutation testing can
        # instrument it; it reads no instance state.
        if type(audit_events) is not tuple or not audit_events:
            raise ValueError("At least one exact audit event required")
        # Exact ordered sequences the Executor emits. A duplicate or reordered
        # event would persist a second or contradictory audit row (F07).
        expected_sequences = {
            TaskStatus.COMPLETED: {("task_completed",)},
            TaskStatus.FAILED: {
                ("task_failed",), ("retry_exhausted", "task_failed"),
                ("adapter_result_invalid",),
            },
            TaskStatus.RETRY_SCHEDULED: {("retry_scheduled",)},
            TaskStatus.GOVERNANCE_BLOCKED: {("governance_blocked",)},
            TaskStatus.APPROVAL_PENDING: {("approval_requested",)},
        }
        if claimed is False:
            # Operator transitions persisted by update_task with their audit
            # in the same transaction (QA #4437 Q-07). A held claim never
            # pauses, resumes or cancels, so these stay off the claimed path.
            expected_sequences[TaskStatus.PAUSED] = {("task_paused",)}
            expected_sequences[TaskStatus.CANCELLED] = {("task_cancelled",)}
            for restored in (TaskStatus.DRAFT, TaskStatus.PENDING, TaskStatus.APPROVED,
                             TaskStatus.QUEUED, TaskStatus.RUNNING,
                             TaskStatus.RETRY_SCHEDULED, TaskStatus.APPROVAL_PENDING):
                expected_sequences[restored] = (
                    expected_sequences.get(restored, set()) | {("task_resumed",)})
        if task.status not in expected_sequences:
            raise ValueError("Unsupported atomic audit target status")
        expected_events = {
            status: {name for sequence in sequences for name in sequence}
            for status, sequences in expected_sequences.items()
        }
        for event in audit_events:
            if (type(event) is not AuditEvent
                    or type(event.event_type) is not str or not event.event_type
                    or type(event.details) is not dict
                    or type(event.timestamp) is not str or not event.timestamp
                    or event.task_id != task.id
                    or event.workflow_id != task.workflow_id
                    or event.status_after != task.status.value
                    or event.event_type not in expected_events[task.status]):
                raise ValueError("Task and transition audit mismatch")
        if tuple(event.event_type for event in audit_events) not in expected_sequences[task.status]:
            raise ValueError("Duplicate or unsupported transition audit sequence")

    def update_task(
        self, task: Task, *, approval_request: ApprovalRequest | None = None,
        audit_events: tuple[AuditEvent, ...] | None = None,
    ) -> bool:
        """Update task in database.

        Conditional transition guard (Repair B): the write is a single
        conditional UPDATE, so it holds across separate connections and
        processes, not just in-process locks. It is refused when:
        - the task currently holds an execution claim (the claim holder
          must use update_claimed_task instead);
        - the current status is terminal (completed, failed, cancelled,
          governance_blocked) — no stale writer may revive it;
        - the current status is paused and the new status is neither the
          recorded paused_from_status (a legitimate resume) nor cancelled
          (a legitimate cancel, including workflow-cascade cancel);
        - the new retry_count would move backwards (retry state may only
          stay or advance).
        All other transitions that existing code performs are preserved:
        draft/pending/approved/queued/retry_scheduled movement, approval
        pending and governance-blocked entry, pause, resume, cancel, and
        same-status field updates. Returns True when the write landed.
        An optional new approval request is committed in the same transaction
        as the pending transition, not created on a refused write.
        """
        if approval_request is not None and approval_request.task_id != task.id:
            raise ValueError("Approval request belongs to a different task")
        if audit_events is not None:
            self._validate_transition_audits(task, audit_events, claimed=False)
        # Read once: the SQL fence and the approval provenance write below
        # must agree on whether this write requires a running workflow.
        require_running = getattr(task, "_require_running_workflow", False)
        with self._lock, self._write_transaction():
            old_status, old_stamp = getattr(task, "_repository_snapshot", (None, None))
            new_stamp = _write_stamp(task, old_stamp)
            conn = self._get_connection()
            cursor = conn.cursor()

            cursor.execute(
                """
                UPDATE tasks
                SET status = ?, payload = ?, lease_lock = ?, updated_at = ?,
                    retry_count = ?, next_retry_at = ?, max_retries = ?, paused_from_status = ?, batch_id = ?
                WHERE id = ? AND execution_claim_token IS NULL
                  AND (? IS NULL OR (status = ? AND updated_at = ?))
                  AND (NOT ? OR EXISTS (
                    SELECT 1 FROM workflows
                    WHERE workflow_id = tasks.workflow_id AND status = 'running'
                  ))
                  AND status NOT IN ('completed','failed','cancelled','governance_blocked')
                  AND retry_count <= ?
                  AND (status != 'paused' OR ? = paused_from_status OR ? = 'cancelled')
                """,
                (
                    task.status.value,
                    json.dumps(task.payload),
                    utc_storage_string(task.lease_lock) if task.lease_lock else None,
                    new_stamp,
                    task.retry_count,
                    utc_storage_string(task.next_retry_at) if task.next_retry_at else None,
                    task.max_retries,
                    task.paused_from_status,
                    task.batch_id,
                    task.id,
                    old_status, old_status, old_stamp,
                    require_running,
                    task.retry_count,
                    task.status.value,
                    task.status.value,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                return False
            try:
                if approval_request is not None:
                    self._insert_approval_request(cursor, approval_request)
                if (
                    task.status == TaskStatus.APPROVAL_PENDING
                    and require_running
                ):
                    # Persist workflow provenance on the specific current
                    # request before any other connection can approve it.
                    result = cursor.execute(
                        """UPDATE approval_requests SET workflow_wait = 1
                        WHERE id = (
                            SELECT id FROM approval_requests WHERE task_id = ?
                            ORDER BY created_at DESC, id DESC LIMIT 1
                        ) AND decision = 'pending'""",
                        (task.id,),
                    )
                    if result.rowcount != 1:
                        conn.rollback()
                        return False
                if audit_events is not None:
                    for event in audit_events:
                        self._insert_event(
                            cursor, event.event_type, event.task_id,
                            event.workflow_id, event.to_record_details(),
                        )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            _remember(task, task.status.value, new_stamp)
            task.updated_at = parse_utc_storage(new_stamp)
            return True


    def try_claim_execution(
        self, task_id: str, *, require_running_workflow: bool = False,
        snapshot: tuple[str, str] | None = None,
        prearm_external_reconciliation: bool = False,
        forbid_simulated_production: bool = False,
    ) -> str | None:
        """Single-winner claim across connections and processes.

        Direct/legacy callers can still claim standalone tasks and tasks in
        draft or pending plans. A registered stopped parent always fences new
        dispatch. CLI dispatch additionally requires RUNNING. Running tasks
        are not automatically stolen after a timeout.
        """
        if type(prearm_external_reconciliation) is not bool:
            raise ValueError("external recovery prearm must be a bool")
        if type(forbid_simulated_production) is not bool:
            raise ValueError("simulation production fence must be a bool")
        token = uuid.uuid4().hex
        now = utc_storage_string(utc_now())
        old_status, old_stamp = snapshot or (None, None)
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            result = conn.execute(
                "UPDATE tasks SET status = ?, lease_lock = ?, "
                "execution_claim_token = ?, updated_at = ?, "
                "payload = CASE WHEN ? THEN json_set(payload, '$.external_execution_state', 'unconfirmed') "
                "ELSE payload END "
                "WHERE id = ? AND execution_claim_token IS NULL "
                "AND lease_lock IS NULL "
                "AND (? IS NULL OR (status = ? AND updated_at = ?)) "
                "AND (NOT ? OR EXISTS (SELECT 1 FROM workflows "
                "WHERE workflow_id = tasks.workflow_id AND status = 'running')) "
                "AND NOT EXISTS (SELECT 1 FROM workflows "
                "WHERE workflow_id = tasks.workflow_id "
                "AND status NOT IN ('draft','pending','running')) "
                "AND (NOT ? OR (mode != ? AND production_ready = 0 "
                "AND NOT EXISTS (SELECT 1 FROM workflows "
                "WHERE workflow_id = tasks.workflow_id AND mode = ?))) "
                "AND status IN (?, ?, ?, ?, ?)",
                (
                    TaskStatus.RUNNING.value, now, token, now,
                    prearm_external_reconciliation, task_id,
                    old_status, old_status, old_stamp, require_running_workflow,
                    forbid_simulated_production, TaskMode.PRODUCTION.value,
                    WorkflowMode.PRODUCTION.value,
                    TaskStatus.DRAFT.value, TaskStatus.PENDING.value,
                    TaskStatus.APPROVED.value, TaskStatus.QUEUED.value,
                    TaskStatus.RETRY_SCHEDULED.value,
                ),
            )
            if result.rowcount == 1 and prearm_external_reconciliation:
                # Bind this claim to the claiming process's own cgroup in the
                # SAME transaction, so no later caller can choose the holder
                # whose removal would "prove" termination (Q-02).
                conn.execute(
                    "INSERT OR REPLACE INTO coding_worker_claim_holders "
                    "(task_id, claim_token_sha256, holder_cgroup, bound_at) "
                    "VALUES (?, ?, ?, ?)",
                    (task_id, hashlib.sha256(token.encode()).hexdigest(),
                     _current_holder_cgroup(), now),
                )
            conn.commit()
            return token if result.rowcount == 1 else None

    def update_claimed_task(
        self, task: Task, token: str, *, approval_request: ApprovalRequest | None = None,
        completion_audit: AuditEvent | None = None,
        audit_events: tuple[AuditEvent, ...] | None = None,
    ) -> bool:
        """Only the execution claim holder can persist its result.

        Repair B extension: even the holder may not write over a
        terminal status or move retry_count backwards. The holder's
        legitimate path starts from RUNNING and moves retry_count only
        forward, so this guard changes no legitimate execution outcome;
        it fails closed (False, so the executor raises) if the row was
        terminalized or its retry state advanced by another writer.
        """
        if approval_request is not None and (
            task.status != TaskStatus.APPROVAL_PENDING
            or not task.approval_required
            or approval_request.task_id != task.id
            or approval_request.decision != ApprovalDecision.PENDING
        ):
            raise ValueError("Claimed approval does not match the pending task")
        if audit_events is not None:
            if completion_audit is not None:
                raise ValueError("Choose exactly one audit write mode")
            self._validate_transition_audits(task, audit_events)
        if completion_audit is not None:
            if (
                type(completion_audit) is not AuditEvent
                or task.status is not TaskStatus.COMPLETED
                or completion_audit.event_type != "task_completed"
                or completion_audit.task_id != task.id
                or completion_audit.workflow_id != task.workflow_id
                or completion_audit.status_before != TaskStatus.RUNNING.value
                or completion_audit.status_after != TaskStatus.COMPLETED.value
                or completion_audit.details != {"result": task.payload.get("result") or {}}
                or approval_request is not None
            ):
                raise ValueError("completion audit does not match claimed task")
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            new_stamp = utc_storage_string(task.updated_at)
            # A settled (non-RUNNING) result releases the claim in the same
            # commit, so a crash between persistence and release cannot leave
            # a settled row fenced by a claim that no live holder owns.
            release = task.status != TaskStatus.RUNNING
            result = conn.execute(
                "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                "retry_count = ?, next_retry_at = ?, max_retries = ?, "
                "paused_from_status = ?, batch_id = ?, approval_required = ?, "
                "lease_lock = CASE WHEN ? THEN NULL ELSE lease_lock END, "
                "execution_claim_token = CASE WHEN ? THEN NULL ELSE execution_claim_token END "
                "WHERE id = ? AND execution_claim_token = ? "
                "AND status NOT IN ('completed','failed','cancelled','governance_blocked') "
                "AND retry_count <= ?",
                (
                    task.status.value, json.dumps(task.payload),
                    new_stamp,
                    task.retry_count,
                    utc_storage_string(task.next_retry_at)
                    if task.next_retry_at else None,
                    task.max_retries, task.paused_from_status, task.batch_id, task.approval_required,
                    release, release,
                    task.id, token, task.retry_count,
                ),
            )
            if result.rowcount != 1:
                conn.rollback()
                return False
            try:
                if approval_request is not None:
                    # The task-ID-only approval command cannot bind a delayed
                    # decision to a new request. Only publish a first request.
                    existing = result.execute(
                        "SELECT 1 FROM approval_requests WHERE task_id = ? LIMIT 1",
                        (task.id,),
                    ).fetchone()
                    if existing is not None:
                        conn.rollback()
                        return False
                    self._insert_approval_request(
                        result, approval_request,
                        workflow_wait=getattr(task, "_require_running_workflow", False),
                    )
                if completion_audit is not None:
                    # The task release and its completion audit share ONE
                    # transaction. Audit insertion failure rolls back both.
                    self._insert_event(
                        conn.cursor(), completion_audit.event_type,
                        completion_audit.task_id, completion_audit.workflow_id,
                        completion_audit.to_record_details(),
                    )
                if audit_events is not None:
                    for event in audit_events:
                        self._insert_event(
                            conn.cursor(), event.event_type, event.task_id,
                            event.workflow_id, event.to_record_details(),
                        )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            _remember(task, task.status.value, new_stamp)
            return True

    def reserve_ruleset_enforcement_put(
        self, task_id: str, authorization_id: str, prestate_sha256: str,
        claim_token: str,
    ) -> bool:
        """Consume one durable, claim-bound ruleset PUT permit before effects."""
        if any(type(x) is not str or not x for x in (
            task_id, authorization_id, prestate_sha256, claim_token,
        )):
            return False
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, payload, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                if (row is None or row["status"] != TaskStatus.RUNNING.value
                        or row["execution_claim_token"] != claim_token
                        or not row["lease_lock"]):
                    conn.rollback()
                    return False
                payload = json.loads(row["payload"])
                if (
                    type(payload) is not dict
                    or set(payload) != {
                        "action", "repository", "ruleset_id",
                        "expected_prestate_sha256", "authorization_id",
                        "external_execution_state",
                    }
                    or payload.get("action") != "activate_protect_main_enforcement"
                    or payload.get("repository") != "Blummer92/agent-os"
                    or type(payload.get("ruleset_id")) is not int
                    or payload["ruleset_id"] != 19123362
                    or payload.get("authorization_id") != authorization_id
                    or payload.get("expected_prestate_sha256") != prestate_sha256
                    or payload.get("external_execution_state") != "unconfirmed"
                ):
                    conn.rollback()
                    return False
                payload["external_execution_state"] = "dispatch_reserved"
                changed = conn.execute(
                    "UPDATE tasks SET payload = ?, updated_at = ? "
                    "WHERE id = ? AND status = ? AND execution_claim_token = ? "
                    "AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'unconfirmed' "
                    "AND json_extract(payload, '$.authorization_id') = ? "
                    "AND json_extract(payload, '$.expected_prestate_sha256') = ?",
                    (json.dumps(payload), utc_storage_string(utc_now()),
                     task_id, TaskStatus.RUNNING.value, claim_token,
                     authorization_id, prestate_sha256),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def has_unconfirmed_enforcement_claim(
        self, task_id: str, claim_token: str,
    ) -> bool:
        """Authenticate the original prearmed claim before external readback."""
        if type(task_id) is not str or not task_id or type(claim_token) is not str or not claim_token:
            return False
        with self._lock:
            row = self._get_connection().execute(
                "SELECT status, lease_lock, payload FROM tasks "
                "WHERE id = ? AND execution_claim_token = ?",
                (task_id, claim_token),
            ).fetchone()
            if row is None or row["status"] != TaskStatus.RUNNING.value or not row["lease_lock"]:
                return False
            try:
                payload = json.loads(row["payload"])
            except (ValueError, TypeError):
                return False
            return type(payload) is dict and payload.get("external_execution_state") in ("unconfirmed", "dispatch_reserved")

    def settle_unconfirmed_enforcement(
        self, task_id: str, *, claim_token: str, output: dict,
    ) -> bool:
        """CAS verified recovery and audit together; never send another PUT.

        The caller must independently authenticate the grant and the external
        receipt. Neither a task payload nor this method is an admission source.
        """
        if (type(task_id) is not str or not task_id
                or type(claim_token) is not str or not claim_token
                or type(output) is not dict
                or output.get("reconciled_without_mutation") is not True
                or output.get("ruleset_readback_verified") is not True
                or output.get("effective_protection_verified") is not True):
            raise ValueError("unconfirmed enforcement settlement input invalid")
        try:
            clean = json.loads(json.dumps(output, allow_nan=False))
        except (TypeError, ValueError, OverflowError, RecursionError):
            raise ValueError("unconfirmed enforcement output invalid") from None
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, payload, workflow_id, lease_lock, execution_claim_token "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                if (row is None or row["status"] != TaskStatus.RUNNING.value
                        or not row["lease_lock"] or row["execution_claim_token"] != claim_token):
                    conn.rollback()
                    return False
                payload = json.loads(row["payload"])
                if (type(payload) is not dict
                        or payload.get("external_execution_state") not in ("unconfirmed", "dispatch_reserved")
                        or payload.get("authorization_id") != clean.get("authorization_id")
                        or payload.get("expected_prestate_sha256") != clean.get("before")
                        or payload.get("ruleset_id") != clean.get("ruleset_id")
                        or payload.get("action") != "activate_protect_main_enforcement"):
                    conn.rollback()
                    return False
                payload.pop("external_execution_state", None)
                payload["result"] = clean
                now = utc_storage_string(utc_now())
                changed = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                    "lease_lock = NULL, execution_claim_token = NULL "
                    "WHERE id = ? AND status = ? AND execution_claim_token = ? "
                    "AND lease_lock IS NOT NULL",
                    (TaskStatus.COMPLETED.value, json.dumps(payload), now,
                     task_id, TaskStatus.RUNNING.value, claim_token),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                self._insert_event(conn.cursor(), "task_completed", task_id, row["workflow_id"], {
                    "__workflow_scheduler_audit_envelope_version__": 1,
                    "timestamp": now, "event_type": "task_completed",
                    "task_id": task_id, "workflow_id": row["workflow_id"],
                    "status_before": TaskStatus.RUNNING.value,
                    "status_after": TaskStatus.COMPLETED.value,
                    "details": {"result": clean},
                })
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def reserve_coding_worker_launch(self, task_id: str, request_id: str, claim_token: str) -> bool:
        """Atomically consume one launch permit on the original held claim.

        A crash after this transaction cannot rearm or redispatch the worker.
        Even the original claim token can only reserve once. Unknown outcomes
        require independent read-only reconciliation.
        """
        if any(type(v) is not str or not v for v in (task_id, request_id, claim_token)):
            return False
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, payload, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                fields = _exact_sqlite_fields(
                    row, ("status", "payload", "execution_claim_token", "lease_lock"),
                )
                if fields is None or not _holds_original_execution_claim(row, claim_token):
                    conn.rollback()
                    return False
                payload = json.loads(fields["payload"])
                # The exact request ID and the 'unconfirmed' state are both
                # enforced by the conditional UPDATE below, in this same
                # transaction; repeating them here was an untestable
                # duplicate (PR #4437 writer mutation lane).
                if (type(payload) is not dict
                        or set(payload) != {"coding_worker_request_id", "external_execution_state"}):
                    conn.rollback()
                    return False
                payload["external_execution_state"] = "dispatch_reserved"
                changed = conn.execute(
                    "UPDATE tasks SET payload = ?, updated_at = ? "
                    "WHERE id = ? AND status = ? AND execution_claim_token = ? "
                    "AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'unconfirmed' " 
                    "AND json_extract(payload, '$.coding_worker_request_id') = ? "
                    # A row registered before the one-identity rule cannot
                    # reserve a launch its recovery could never read (N-1).
                    "AND idempotency_key = json_extract(payload, '$.coding_worker_request_id') "
                    # A missing or stopped parent is not an active parent (F04).
                    "AND EXISTS (SELECT 1 FROM workflows "
                    "WHERE workflow_id = tasks.workflow_id "
                    "AND status IN ('draft','pending','running'))",
                    (json.dumps(payload), utc_storage_string(utc_now()), task_id,
                     TaskStatus.RUNNING.value, claim_token, request_id),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def read_unconfirmed_coding_worker_claim(
        self, task_id: str, request_id: str, *, workflow_id: str,
        owner: str, operation: str,
    ) -> str | None:
        """Read the original durable claim for a trusted recovery controller.

        Callers must have independently reverified the protected owner grant
        and exact PR head before requesting this opaque token. This is only
        for read-only reconciliation; it never reserves or launches work.
        """
        if any(type(v) is not str or not v for v in (
            task_id, request_id, workflow_id, owner, operation,
        )):
            return None
        with self._lock:
            row = self._get_connection().execute(
                "SELECT workflow_id, owner, action, mode, production_ready, "
                "status, payload, lease_lock, execution_claim_token "
                "FROM tasks WHERE id = ? AND idempotency_key = ?",
                (task_id, request_id),
            ).fetchone()
            fields = _exact_sqlite_fields(row, (
                "workflow_id", "owner", "action", "mode", "production_ready",
                "status", "payload", "lease_lock", "execution_claim_token",
            ))
            if (fields is None or fields["workflow_id"] != workflow_id
                    or fields["owner"] != owner
                    or fields["action"] != "coding-worker:" + operation
                    or fields["mode"] != TaskMode.PRODUCTION.value
                    or fields["production_ready"] != 1
                    or fields["status"] != TaskStatus.RUNNING.value
                    or not fields["lease_lock"]
                    or type(fields["execution_claim_token"]) is not str
                    or not fields["execution_claim_token"]):
                return None
            try:
                payload = json.loads(fields["payload"])
            except (TypeError, ValueError):
                return None
            if (type(payload) is not dict
                    or set(payload) not in (
                        {"coding_worker_request_id", "external_execution_state"},
                        {"coding_worker_request_id", "external_execution_state", "guidance_delivery"},
                    )
                    or payload["coding_worker_request_id"] != request_id
                    or payload["external_execution_state"] not in (
                        "unconfirmed", "dispatch_reserved",
                    )):
                return None
            token = fields["execution_claim_token"]
            # Q-02: the opaque token goes only to the bound holder's own
            # cgroup, or to a successor once the kernel shows that cgroup
            # removed. Knowing task, request, workflow, owner and operation
            # is not authority. A claim with no holder binding (taken before
            # binding existed, or without prearm) is never read back.
            holder = self._get_connection().execute(
                "SELECT holder_cgroup FROM coding_worker_claim_holders "
                "WHERE task_id = ? AND claim_token_sha256 = ?",
                (task_id, hashlib.sha256(token.encode()).hexdigest()),
            ).fetchone()
            holder = _exact_sqlite_fields(holder, ("holder_cgroup",))
            if holder is None:
                return None
            bound = holder["holder_cgroup"]
            if bound != _current_holder_cgroup() and not _holder_cgroup_removed(bound):
                return None
            return token

    def record_coding_worker_guidance_launch(
        self, task_id: str, request_id: str, claim_token: str,
        binding: dict[str, str],
    ) -> bool:
        """Durably mark a locally verified launch prompt before provider I/O.

        This is NOT evidence of provider receipt or lesson application. The
        existing one-use launch reservation must already be consumed. A lost
        acknowledgement leaves the original held claim for read-only recovery.
        """
        if (any(type(v) is not str or not v for v in (
            task_id, request_id, claim_token,
        ))
                or type(binding) is not dict
                or set(binding) != {
                    "classification", "guidance_identity_sha256", "launch_context_sha256",
                }
                or binding["classification"] != "launch-bound-provider-receipt-unverified"
                or any(type(binding[k]) is not str
                       or len(binding[k]) != 64
                       or any(ch not in "0123456789abcdef" for ch in binding[k])
                       for k in ("guidance_identity_sha256", "launch_context_sha256"))):
            return False
        with self._lock:
            con = self._get_connection()
            con.execute("BEGIN IMMEDIATE")
            try:
                row = con.execute(
                    "SELECT status, payload, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id=?",
                    (task_id,),
                ).fetchone()
                fields = _exact_sqlite_fields(
                    row, ("status", "payload", "execution_claim_token", "lease_lock"),
                )
                if fields is None or not _holds_original_execution_claim(row, claim_token):
                    con.rollback()
                    return False
                payload = json.loads(fields["payload"])
                # The exact request ID is enforced by the conditional UPDATE
                # below, in this same transaction; repeating it here was an
                # untestable duplicate (PR #4435 writer mutation lane).
                if (type(payload) is not dict
                        or set(payload) != {
                            "coding_worker_request_id", "external_execution_state",
                        }
                        or payload["external_execution_state"] != "dispatch_reserved"):
                    con.rollback()
                    return False
                payload["guidance_delivery"] = dict(binding)
                changed = con.execute(
                    "UPDATE tasks SET payload=?, updated_at=? "
                    "WHERE id=? AND status=? "
                    "AND execution_claim_token=? AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state')='dispatch_reserved' "
                    "AND json_type(payload, '$.guidance_delivery') IS NULL "
                    "AND json_extract(payload, '$.coding_worker_request_id')=? "
                    # A missing parent is not an active parent (F04).
                    "AND EXISTS (SELECT 1 FROM workflows "
                    "WHERE workflow_id = tasks.workflow_id "
                    "AND status IN ('draft','pending','running')) "
                    # Guidance precedes the one provider authorization.
                    "AND NOT EXISTS (SELECT 1 FROM coding_worker_dispatch_authorizations "
                    "WHERE task_id = tasks.id)",
                    (json.dumps(payload, sort_keys=True), utc_storage_string(utc_now()),
                     task_id, TaskStatus.RUNNING.value, claim_token, request_id),
                )
                if changed.rowcount != 1:
                    con.rollback()
                    return False
                con.commit()
                return True
            except BaseException:
                con.rollback()
                raise

    def authorize_coding_worker_provider_dispatch(
        self, task_id: str, request_id: str, claim_token: str,
    ) -> bool:
        """Commit the ONE provider dispatch decision, or refuse it (F04).

        This transaction is the linearization point between a Scheduler stop
        and provider start. A workflow cancel or approval change committed
        first makes it refuse, so the caller never invokes the provider. A
        stop committed afterwards is ordered after an authorized launch: the
        original claim stays held for reconciliation and is never released
        by the stop. Remote provider I/O itself cannot join this SQLite
        transaction, so a stop after commit cannot un-start the launch.
        """
        if any(type(v) is not str or not v for v in (task_id, request_id, claim_token)):
            return False
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, payload, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                fields = _exact_sqlite_fields(
                    row, ("status", "payload", "execution_claim_token", "lease_lock"),
                )
                if fields is None or not _holds_original_execution_claim(row, claim_token):
                    conn.rollback()
                    return False
                payload = json.loads(fields["payload"])
                if (type(payload) is not dict
                        or set(payload) not in (
                            {"coding_worker_request_id", "external_execution_state"},
                            {"coding_worker_request_id", "external_execution_state",
                             "guidance_delivery"},
                        )
                        or payload["external_execution_state"] != "dispatch_reserved"):
                    # The exact request ID is enforced by the conditional
                    # INSERT below, in this same transaction.
                    conn.rollback()
                    return False
                inserted = conn.execute(
                    "INSERT INTO coding_worker_dispatch_authorizations "
                    "(task_id, request_id, claim_token_sha256, authorized_at) "
                    "SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM tasks "
                    "WHERE id = ? AND status = ? AND execution_claim_token = ? "
                    "AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'dispatch_reserved' "
                    "AND json_extract(payload, '$.coding_worker_request_id') = ? "
                    "AND EXISTS (SELECT 1 FROM workflows "
                    "WHERE workflow_id = tasks.workflow_id AND status = 'running') "
                    "AND EXISTS (SELECT 1 FROM approval_requests WHERE id = ("
                    "SELECT id FROM approval_requests WHERE task_id = tasks.id "
                    "ORDER BY created_at DESC, id DESC LIMIT 1) AND decision = 'approved')) "
                    "AND NOT EXISTS (SELECT 1 FROM coding_worker_dispatch_authorizations "
                    "WHERE task_id = ?)",
                    (task_id, request_id,
                     hashlib.sha256(claim_token.encode()).hexdigest(),
                     utc_storage_string(utc_now()),
                     task_id, TaskStatus.RUNNING.value, claim_token, request_id, task_id),
                )
                if inserted.rowcount != 1:
                    conn.rollback()
                    return False
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def coding_worker_provider_dispatch_authorized(self, task_id: str, request_id: str) -> bool:
        """Read-only: whether the one provider dispatch decision was committed."""
        if any(type(v) is not str or not v for v in (task_id, request_id)):
            return False
        with self._lock:
            found = self._get_connection().execute(
                "SELECT 1 FROM coding_worker_dispatch_authorizations "
                "WHERE task_id = ? AND request_id = ?", (task_id, request_id),
            ).fetchone()
            return found is not None

    def _claim_of_terminated_holder(
        self, conn: sqlite3.Connection, task_id: str, request_id: str,
        attestation: HolderTerminationAttestation,
    ) -> tuple[dict[str, Any], str, dict[str, Any]] | None:
        """(row, claim token, payload) of a held claim whose holder is provably gone.

        Shared by both recovery writers and called inside their transaction,
        so the holder proof and the write see one row.
        """
        row = conn.execute(
            "SELECT status, payload, workflow_id, action, mode, "
            "execution_claim_token, lease_lock FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        fields = _exact_sqlite_fields(row, (
            "status", "payload", "workflow_id", "action", "mode",
            "execution_claim_token", "lease_lock",
        ))
        claim_token = None if fields is None else fields["execution_claim_token"]
        # _holds_original_execution_claim already refuses a non-string
        # or empty token, so the attestation only ever sees a held one.
        if (fields is None
                or not _holds_original_execution_claim(row, claim_token)
                or not attestation.proves_termination_of(task_id, request_id, claim_token)
                or fields["mode"] != TaskMode.PRODUCTION.value
                or type(fields["action"]) is not str
                or not fields["action"].startswith("coding-worker:")):
            return None
        try:
            payload = json.loads(fields["payload"])
        except (TypeError, ValueError):
            return None
        if type(payload) is not dict:
            return None
        # Q-02: the attestation is a caller-built object, so it is
        # never proof by itself. The holder is the cgroup bound when
        # this exact claim was taken; the attested invocation must be
        # that cgroup, and the kernel must show it removed now.
        holder = conn.execute(
            "SELECT holder_cgroup FROM coding_worker_claim_holders "
            "WHERE task_id = ? AND claim_token_sha256 = ?",
            (task_id, hashlib.sha256(claim_token.encode()).hexdigest()),
        ).fetchone()
        holder = _exact_sqlite_fields(holder, ("holder_cgroup",))
        if (holder is None
                or holder["holder_cgroup"]
                != attestation.termination_evidence.invocation_cgroup_path
                or not _holder_cgroup_removed(holder["holder_cgroup"])):
            return None
        return fields, claim_token, payload

    def _audit_claim_blocked(
        self, conn: sqlite3.Connection, task_id: str, workflow_id: object, stamp: str,
        attestation: HolderTerminationAttestation, details: dict[str, Any],
    ) -> None:
        """The one audit row of a recovery writer, inside its transaction."""
        self._insert_event(
            # workflow_id None: _insert_event takes it from this same
            # locked task row, so the audit row cannot disagree with it.
            conn.cursor(), "task_governance_blocked", task_id, None, {
                "__workflow_scheduler_audit_envelope_version__": 1,
                "timestamp": stamp,
                "event_type": "task_governance_blocked",
                "task_id": task_id,
                "workflow_id": workflow_id,
                "status_before": TaskStatus.RUNNING.value,
                "status_after": TaskStatus.GOVERNANCE_BLOCKED.value,
                "details": {
                    **details,
                    "review_evidence_identity": attestation.review_evidence_identity,
                    "holder_invocation":
                        attestation.termination_evidence.invocation_cgroup_path,
                },
            },
        )

    def recover_stranded_coding_worker_claim(
        self, task_id: str, request_id: str, *,
        attestation: HolderTerminationAttestation,
    ) -> bool:
        """Recover one pre-reservation claim whose holder provably terminated (F03).

        Only a claim still in the 'unconfirmed' pre-reservation state, with no
        committed dispatch authorization, qualifies: its provider was never
        invoked. The claim is released ONCE into a terminal governance block,
        audited in the same transaction, and never re-dispatched. A live
        holder, a stale attestation, a reserved/authorized launch or an
        unproven termination leaves the original claim untouched. Unexpected
        payload keys are preserved for review instead of stranding the claim.
        The controller never handles the opaque token: the attestation binds
        the digest of the exact claim whose holder terminated, so a proof for
        an earlier claim can never release a newer, live holder.
        """
        if type(attestation) is not HolderTerminationAttestation:
            raise TypeError("an exact HolderTerminationAttestation is required")
        if any(type(v) is not str or not v for v in (task_id, request_id)):
            return False
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                held = self._claim_of_terminated_holder(conn, task_id, request_id, attestation)
                # The exact request ID and the 'unconfirmed' state are both
                # enforced by the conditional UPDATE below, in this same
                # transaction (PR #4437 writer mutation lane).
                if held is None or "guidance_delivery" in held[2]:
                    conn.rollback()
                    return False
                fields, claim_token, payload = held
                reason = "stranded-original-claim-recovered-after-holder-termination"
                unexpected = sorted(
                    set(payload) - {"coding_worker_request_id", "external_execution_state"})
                # A missing state key is refused by the conditional UPDATE.
                payload.pop("external_execution_state", None)
                payload["error"] = reason
                stamp = utc_storage_string(utc_now())
                changed = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                    "execution_claim_token = NULL, lease_lock = NULL "
                    "WHERE id = ? AND status = ? "
                    "AND execution_claim_token = ? AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'unconfirmed' "
                    "AND json_extract(payload, '$.coding_worker_request_id') = ? "
                    "AND NOT EXISTS (SELECT 1 FROM coding_worker_dispatch_authorizations "
                    "WHERE task_id = tasks.id)",
                    (TaskStatus.GOVERNANCE_BLOCKED.value, json.dumps(payload), stamp,
                     task_id, TaskStatus.RUNNING.value, claim_token, request_id),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                self._audit_claim_blocked(conn, task_id, fields["workflow_id"], stamp, attestation, {
                    "reason": reason, "unexpected_payload_keys": unexpected,
                })
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def quarantine_unreceipted_coding_worker_claim(
        self, task_id: str, request_id: str, *,
        attestation: HolderTerminationAttestation, receipt_absent: bool,
        result_unsettled: bool = False,
    ) -> bool:
        """Block one reserved claim whose holder terminated and that cannot be settled.

        A reserved launch may have reached the provider, so its outcome is
        unknown and stays unknown: the claim moves ONCE to a terminal
        governance block, audited in the same transaction as
        ``provider-outcome-unknown``. It is never released for another launch,
        settled as a result or published. ``receipt_absent`` is the caller's
        own completed read of the output store. A claim with a receipt belongs to
        ordinary settlement, so it is refused unless the operator instead
        states ``result_unsettled``: the receipt exists, but settlement can no
        longer accept it. That block is audited as ``worker-result-not-settled``
        and the receipt stays where it is. Exactly one of the two must be
        ``True``. The holder proof is the one
        ``recover_stranded_coding_worker_claim`` needs.
        """
        if type(attestation) is not HolderTerminationAttestation:
            raise TypeError("an exact HolderTerminationAttestation is required")
        if (type(receipt_absent) is not bool or type(result_unsettled) is not bool
                or receipt_absent is result_unsettled
                or any(type(v) is not str or not v for v in (task_id, request_id))):
            return False
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                held = self._claim_of_terminated_holder(conn, task_id, request_id, attestation)
                if held is None:
                    conn.rollback()
                    return False
                fields, claim_token, payload = held
                # Refuse missing or altered reservation state before editing
                # the candidate payload. The conditional SQL UPDATE remains
                # the independent atomic check of the persisted reservation.
                if payload.get("external_execution_state") != "dispatch_reserved":
                    conn.rollback()
                    return False
                reason = ("worker-result-not-settled" if result_unsettled
                          else "provider-outcome-unknown")
                payload.pop("external_execution_state")
                payload["error"] = reason
                stamp = utc_storage_string(utc_now())
                changed = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                    "execution_claim_token = NULL, lease_lock = NULL "
                    "WHERE id = ? AND status = ? "
                    "AND execution_claim_token = ? AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'dispatch_reserved' "
                    "AND json_extract(payload, '$.coding_worker_request_id') = ?",
                    (TaskStatus.GOVERNANCE_BLOCKED.value, json.dumps(payload), stamp,
                     task_id, TaskStatus.RUNNING.value, claim_token, request_id),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                authorized = conn.execute(
                    "SELECT 1 FROM coding_worker_dispatch_authorizations WHERE task_id = ?",
                    (task_id,),
                ).fetchone() is not None
                self._audit_claim_blocked(conn, task_id, fields["workflow_id"], stamp, attestation, {
                    "reason": reason, "provider_dispatch_authorized": authorized,
                })
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def has_unconfirmed_execution_claim(
        self, task_id: str, request_id: str, claim_token: str,
    ) -> bool:
        """Read-only exact claim check before external receipt inspection.

        The protected recovery host must already possess the original opaque
        token. Neither a task ID nor a request ID can replace that authority.
        This check does not permit settlement; settlement rechecks atomically.
        """
        if any(type(v) is not str or not v for v in (task_id, request_id, claim_token)):
            return False
        with self._lock:
            row = self._get_connection().execute(
                "SELECT status, payload, lease_lock, execution_claim_token FROM tasks "
                "WHERE id = ? AND execution_claim_token = ?",
                (task_id, claim_token),
            ).fetchone()
            fields = _exact_sqlite_fields(
                row, ("status", "payload", "lease_lock", "execution_claim_token"),
            )
            if fields is None or not _holds_original_execution_claim(row, claim_token):
                return False
            try:
                payload = json.loads(fields["payload"])
            except (ValueError, TypeError):
                return False
            return (
                type(payload) is dict
                and payload.get("external_execution_state") in ("unconfirmed", "dispatch_reserved")
                and payload.get("coding_worker_request_id") == request_id
            )

    def settle_unconfirmed_execution(
        self, task_id: str, request_id: str, *, claim_token: str,
        success: bool, output: dict[str, object] | None = None,
    ) -> bool:
        """CAS one independently verified external result without re-dispatch.

        This writer is for a protected host after a separate independent
        verification step. Task input, worker reports and this method do not
        confer authorization. Only the exact persisted request may be
        settled, once, while its original claim remains held.

        A result can exist only for a provider that was actually started, so
        settlement (success or failure) requires the one-use launch
        reservation AND the one committed provider dispatch authorization
        for this exact task, request and original claim token (QA #4437
        Q-01). Authorization was itself committed only while the parent was
        running and the latest approval was approved; a stop committed after
        it is ordered after the launch, so the held claim still settles
        once. A claim that was never reserved or never authorized cannot be
        completed or failed here: its provider was never invoked.
        """
        if (
            type(task_id) is not str or not task_id
            or type(request_id) is not str or not request_id
            or type(claim_token) is not str or not claim_token
            or type(success) is not bool
            or (success and type(output) is not dict)
            or (not success and output is not None)
        ):
            raise ValueError("unconfirmed settlement input invalid")
        if success:
            try:
                # NaN and infinities are refused when the text is parsed back.
                payload_output = json.loads(
                    json.dumps(output), parse_constant=_refuse_nonfinite_json)
            except (TypeError, ValueError, OverflowError, RecursionError):
                raise ValueError("unconfirmed settlement output invalid") from None
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT status, payload, workflow_id, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone()
                fields = _exact_sqlite_fields(row, (
                    "status", "payload", "workflow_id", "execution_claim_token", "lease_lock",
                ))
                if fields is None or not _holds_original_execution_claim(row, claim_token):
                    conn.rollback()
                    return False
                payload = json.loads(fields["payload"])
                # The exact request ID and the 'dispatch_reserved' state are
                # enforced by the conditional UPDATE below, in this same
                # transaction (PR #4437 writer mutation lane).
                if type(payload) is not dict:
                    conn.rollback()
                    return False
                payload.pop("external_execution_state", None)
                if success:
                    payload["result"] = payload_output
                else:
                    payload["error"] = "coding-worker-independently-verified-failure"
                status = TaskStatus.COMPLETED if success else TaskStatus.FAILED
                updated = utc_storage_string(utc_now())
                changed = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                    "lease_lock = NULL, execution_claim_token = NULL "
                    "WHERE id = ? AND status = ? AND execution_claim_token = ? "
                    "AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'dispatch_reserved' "
                    "AND json_extract(payload, '$.coding_worker_request_id') = ? "
                    # Only a provider launch that was committed by the ONE
                    # dispatch authorization for this exact original claim
                    # can have produced a result to settle (Q-01).
                    "AND EXISTS (SELECT 1 FROM coding_worker_dispatch_authorizations "
                    "WHERE task_id = tasks.id AND request_id = ? "
                    "AND claim_token_sha256 = ?)",
                    (status.value, json.dumps(payload), updated, task_id,
                     TaskStatus.RUNNING.value, claim_token, request_id,
                     request_id, hashlib.sha256(claim_token.encode()).hexdigest()),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                # Persist terminal evidence in the SAME transaction as claim
                # release. A crash cannot produce an unaudited settlement.
                event = "task_completed" if success else "task_failed"
                detail = (
                    {"result": payload_output}
                    if success else
                    {"error": "coding-worker-independently-verified-failure",
                     "is_transient": False}
                )
                self._insert_event(
                    # workflow_id None: _insert_event takes it from this same
                    # locked task row, so the audit row cannot disagree with it.
                    conn.cursor(), event, task_id, None, {
                        "__workflow_scheduler_audit_envelope_version__": 1,
                        "timestamp": updated,
                        "event_type": event,
                        "task_id": task_id,
                        "workflow_id": fields["workflow_id"],
                        "status_before": TaskStatus.RUNNING.value,
                        "status_after": status.value,
                        "details": detail,
                    },
                )
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def abort_unlaunched_coding_worker_claim(
        self, task_id: str, request_id: str, *, claim_token: str,
    ) -> bool:
        """Block an unreserved original claim and audit the one-use release.

        The caller must independently establish protected owner authorization,
        current assignment and exact PR head. The opaque original token must
        come from trusted readback, never task input or an untrusted worker.
        Only the persisted 'unconfirmed' *pre-reservation* state qualifies;
        a dispatch_reserved/unknown outcome is never released or retried.

        An empty request_id is accepted for one legacy case only: a row
        registered before registration refused the empty coding-worker
        identity. The conditional UPDATE's payload equality means "" can
        match only such a row, and reservation, guidance and dispatch
        authorization all require a non-empty request ID, so that row can
        never have authorized a provider launch. The exact original claim
        token is still required; this is its one audited exit instead of a
        permanently stranded RUNNING claim.
        """
        if (type(task_id) is not str or not task_id
                or type(request_id) is not str
                or type(claim_token) is not str or not claim_token):
            return False
        with self._lock:
            conn = self._get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT status, payload, workflow_id, action, mode, "
                    "idempotency_key, execution_claim_token, lease_lock "
                    "FROM tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                fields = _exact_sqlite_fields(row, (
                    "status", "payload", "workflow_id", "action", "mode",
                    "idempotency_key", "execution_claim_token", "lease_lock",
                ))
                if (
                    fields is None
                    or not _holds_original_execution_claim(row, claim_token)
                    or fields["mode"] != TaskMode.PRODUCTION.value
                    or type(fields["action"]) is not str
                    or not fields["action"].startswith("coding-worker:")
                ):
                    conn.rollback()
                    return False
                payload = json.loads(fields["payload"])
                if (
                    type(payload) is not dict
                    or set(payload) != {"coding_worker_request_id", "external_execution_state"}
                    or payload["external_execution_state"] != "unconfirmed"
                ):
                    # The exact request ID is enforced by the conditional
                    # UPDATE below, in this same transaction.
                    conn.rollback()
                    return False
                payload.pop("external_execution_state")
                payload["error"] = "unlaunched-original-claim-blocked"
                stamp = utc_storage_string(utc_now())
                changed = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ?, "
                    "execution_claim_token = NULL, lease_lock = NULL "
                    "WHERE id = ? AND status = ? "
                    "AND execution_claim_token = ? AND lease_lock IS NOT NULL "
                    "AND json_extract(payload, '$.external_execution_state') = 'unconfirmed' "
                    "AND json_extract(payload, '$.coding_worker_request_id') = ?",
                    (TaskStatus.GOVERNANCE_BLOCKED.value, json.dumps(payload), stamp,
                     task_id, TaskStatus.RUNNING.value, claim_token, request_id),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return False
                self._insert_event(
                    # workflow_id None: _insert_event takes it from this same
                    # locked task row, so the audit row cannot disagree with it.
                    conn.cursor(), "task_governance_blocked", task_id, None, {
                        "__workflow_scheduler_audit_envelope_version__": 1,
                        "timestamp": stamp,
                        "event_type": "task_governance_blocked",
                        "task_id": task_id,
                        "workflow_id": fields["workflow_id"],
                        "status_before": TaskStatus.RUNNING.value,
                        "status_after": TaskStatus.GOVERNANCE_BLOCKED.value,
                        "details": {"reason": "unlaunched-original-claim-blocked"},
                    },
                )
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def release_execution_claim(self, task_id: str, token: str) -> bool:
        """The holder gives up an unstarted claim; the task is claimable again.

        A different or superseded worker cannot release this claim, and an
        external coding-worker claim never takes this path (its outcome may be
        unknown). A released RUNNING task returns to PENDING so it is never
        left running with no holder and no way to be claimed (F-03, D3).
        A None or empty token never equals a held claim token in SQL.
        """
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            result = conn.execute(
                "UPDATE tasks SET lease_lock = NULL, "
                "execution_claim_token = NULL, "
                "status = CASE WHEN status = ? THEN ? ELSE status END, "
                "updated_at = ? "
                "WHERE id = ? AND execution_claim_token = ? "
                "AND json_type(payload, '$.external_execution_state') IS NULL",
                (TaskStatus.RUNNING.value, TaskStatus.PENDING.value,
                 utc_storage_string(utc_now()), task_id, token),
            )
            conn.commit()
            return result.rowcount == 1

    def list_workflow_tasks(self, workflow_id: str) -> List[Task]:
        """List all tasks in a workflow."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT * FROM tasks WHERE workflow_id = ? ORDER BY priority DESC", (workflow_id,))
            rows = cursor.fetchall()

            tasks = []
            for row in rows:
                task = Task(
                        id=row["id"],
                        workflow_id=row["workflow_id"],
                        type=row["type"],
                        owner=row["owner"],
                        action=row["action"],
                        idempotency_key=row["idempotency_key"],
                        status=TaskStatus(row["status"]),
                        mode=TaskMode(row["mode"]),
                        priority=row["priority"],
                        approval_required=bool(row["approval_required"]),
                        depends_on=json.loads(row["depends_on"]),
                        payload=json.loads(row["payload"]),
                        lease_lock=parse_utc_storage(row["lease_lock"]) if row["lease_lock"] else None,
                        production_ready=bool(row["production_ready"]),
                        created_at=parse_utc_storage(row["created_at"]),
                        updated_at=parse_utc_storage(row["updated_at"]),
                        retry_count=row["retry_count"],
                        next_retry_at=(
                            parse_utc_storage(row["next_retry_at"]) if row["next_retry_at"] else None
                        ),
                        max_retries=row["max_retries"],
                        paused_from_status=row["paused_from_status"],
                        batch_id=row["batch_id"],
                )
                _remember(task, row["status"], row["updated_at"])
                tasks.append(task)
            return tasks

    def create_approval_request(self, approval: ApprovalRequest) -> None:
        """Store approval request in database."""
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            cursor = conn.cursor()
            self._insert_approval_request(cursor, approval)
            conn.commit()

    def _insert_approval_request(
        self, cursor: sqlite3.Cursor, approval: ApprovalRequest, *, workflow_wait: bool = False,
    ) -> None:
        cursor.execute(
                """
                INSERT INTO approval_requests
                (id, task_id, requested_by, approver, decision, reason, created_at, decided_at, workflow_wait)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval.id,
                    approval.task_id,
                    approval.requested_by,
                    approval.approver,
                    approval.decision.value,
                    approval.reason,
                    utc_storage_string(approval.created_at),
                    utc_storage_string(approval.decided_at) if approval.decided_at else None,
                    workflow_wait,
                ),
        )

    def get_approval_request(self, task_id: str) -> Optional[ApprovalRequest]:
        """Retrieve the most recent approval request for a task."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            cursor.execute(
                "SELECT * FROM approval_requests WHERE task_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
                (task_id,),
            )
            row = cursor.fetchone()

            if not row:
                return None

            return ApprovalRequest(
                id=row["id"],
                task_id=row["task_id"],
                requested_by=row["requested_by"],
                approver=row["approver"],
                decision=ApprovalDecision(row["decision"]),
                reason=row["reason"],
                created_at=parse_utc_storage(row["created_at"]),
                decided_at=parse_utc_storage(row["decided_at"]) if row["decided_at"] else None,
            )

    def workflow_approval_waits(self, workflow_id: str) -> tuple[set[str], set[str]]:
        """Return (current wait IDs, all IDs with request-bound wait history).

        A standalone competing request is visible via get_approval_request
        but cannot authorize continuation. Only a guarded transition that
        persisted workflow_wait alongside the task can bind a workflow wait.
        """
        with self._lock:
            rows = self._get_connection().execute(
                """SELECT tasks.id, approval.workflow_wait AND (
                    (tasks.status = 'approval_pending' AND approval.decision = 'pending')
                    OR (tasks.status IN ('approved','running')
                        AND approval.decision = 'approved')
                    OR (tasks.status = 'queued' AND tasks.retry_count = 0
                        AND approval.decision = 'approved')
                ) AS current_wait
                FROM tasks
                JOIN approval_requests AS approval ON approval.id = (
                    SELECT id FROM approval_requests WHERE task_id = tasks.id
                    ORDER BY created_at DESC, id DESC LIMIT 1
                )
                WHERE tasks.workflow_id = ? AND EXISTS (
                    SELECT 1 FROM approval_requests AS history
                    WHERE history.task_id = tasks.id AND history.workflow_wait = 1
                )""",
                (workflow_id,),
            ).fetchall()
            return (
                {row["id"] for row in rows if row["current_wait"]},
                {row["id"] for row in rows},
            )

    def update_approval_decision(
        self,
        task_id: str,
        decision: ApprovalDecision,
        approver: str,
        reason: Optional[str] = None,
    ) -> Optional[ApprovalRequest]:
        """Decide a task's latest approval request, only while it is pending.

        Not an operator path: it writes no audit and moves no task status
        (the CLI decides through try_decide_pending_approval). It changes
        only the task's most recent request and only while that request is
        still pending; an older request or a decided one is never flipped
        (QA #4437 Q-07). Returns the latest request either way.

        Calls the public get_approval_request() to build the return
        value while still holding self._lock. Safe only because
        self._lock is an RLock -- a plain Lock would deadlock here.
        """
        with self._lock, self._write_transaction():
            conn = self._get_connection()
            cursor = conn.cursor()

            now = utc_storage_string(utc_now())
            cursor.execute(
                """
                UPDATE approval_requests
                SET decision = ?, approver = ?, reason = ?, decided_at = ?
                WHERE id = (
                    SELECT id FROM approval_requests WHERE task_id = ?
                    ORDER BY created_at DESC, id DESC LIMIT 1
                ) AND decision = 'pending'
                """,
                (decision.value, approver, reason, now, task_id),
            )
            conn.commit()
            return self.get_approval_request(task_id)


    def try_decide_pending_approval(
        self, task_id: str, approver: str,
        decision: ApprovalDecision, reason: Optional[str] = None,
        *, audit_events: tuple[AuditEvent, ...] | None = None,
    ) -> bool:
        """One durable winner for an existing pending task approval.

        With ``audit_events`` (the CLI always passes them), the decision, the
        task transition and its exact audit commit in ONE transaction, so an
        audit write failure leaves the task undecided (QA #4437 Q-07).
        """
        if decision not in (ApprovalDecision.APPROVED, ApprovalDecision.REJECTED):
            raise ValueError("Unsupported approval decision")
        if audit_events is not None:
            expected = ("task_approved" if decision == ApprovalDecision.APPROVED
                        else "task_cancelled")
            status_after = (TaskStatus.APPROVED if decision == ApprovalDecision.APPROVED
                            else TaskStatus.CANCELLED).value
            if (type(audit_events) is not tuple or len(audit_events) != 1
                    or type(audit_events[0]) is not AuditEvent
                    or audit_events[0].event_type != expected
                    or audit_events[0].task_id != task_id
                    or type(audit_events[0].workflow_id) is not str
                    or audit_events[0].status_after != status_after
                    or type(audit_events[0].details) is not dict):
                raise ValueError("Task and transition audit mismatch")
        with self._lock:
            conn = self._get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = _exact_sqlite_fields(conn.execute(
                    "SELECT status, payload, execution_claim_token, workflow_id "
                    "FROM tasks WHERE id = ?", (task_id,),
                ).fetchone(), ("status", "payload", "execution_claim_token", "workflow_id"))
                if (
                    row is None
                    or row["status"] != TaskStatus.APPROVAL_PENDING.value
                    or row["execution_claim_token"] is not None
                ):
                    conn.rollback()
                    return False
                if audit_events is not None and audit_events[0].workflow_id != row["workflow_id"]:
                    raise ValueError("Task and transition audit mismatch")

                approval = _exact_sqlite_fields(conn.execute(
                    "SELECT id, decision FROM approval_requests "
                    "WHERE task_id = ? "
                    "ORDER BY created_at DESC, id DESC LIMIT 1",
                    (task_id,),
                ).fetchone(), ("id", "decision"))
                if approval and approval["decision"] != ApprovalDecision.PENDING.value:
                    conn.rollback()
                    return False

                now = utc_storage_string(utc_now())
                if approval is None:
                    approval_id = uuid.uuid4().hex
                    conn.execute(
                        "INSERT INTO approval_requests "
                        "(id, task_id, requested_by, decision, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (approval_id, task_id, approver,
                         ApprovalDecision.PENDING.value, now),
                    )
                else:
                    approval_id = approval["id"]

                update = conn.execute(
                    "UPDATE approval_requests "
                    "SET decision = ?, approver = ?, reason = ?, decided_at = ? "
                    "WHERE id = ? AND decision = ?",
                    (decision.value, approver, reason, now, approval_id,
                     ApprovalDecision.PENDING.value),
                )
                if update.rowcount != 1:
                    conn.rollback()
                    return False

                status = (
                    TaskStatus.APPROVED
                    if decision == ApprovalDecision.APPROVED
                    else TaskStatus.CANCELLED
                )
                payload = json.loads(row["payload"])
                if decision == ApprovalDecision.REJECTED and reason:
                    payload["cancellation_reason"] = reason

                update = conn.execute(
                    "UPDATE tasks SET status = ?, payload = ?, updated_at = ? "
                    "WHERE id = ? AND status = ? "
                    "AND execution_claim_token IS NULL",
                    (
                        status.value, json.dumps(payload),
                        now, task_id, TaskStatus.APPROVAL_PENDING.value,
                    ),
                )
                if update.rowcount != 1:
                    conn.rollback()
                    return False
                if audit_events is not None:
                    # workflow_id None: taken from this same locked task row,
                    # which the event's own workflow ID was checked against.
                    self._insert_event(conn.cursor(), audit_events[0].event_type, task_id,
                                       None, audit_events[0].to_record_details())

                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise

    def log_event(
        self,
        event_type: str,
        task_id: Optional[str] = None,
        workflow_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Log audit event."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            with conn:
                self._insert_event(cursor, event_type, task_id, workflow_id, details)

    @staticmethod
    def _insert_event(cursor, event_type, task_id, workflow_id, details):
        details_json = json.dumps(details or {})
        now = utc_storage_string(utc_now())

        # Keep the ownership check at the write boundary. Legacy callers
        # may omit a workflow ID: infer it atomically for known tasks,
        # leave unknown historical tasks unattributed, and reject any
        # explicit ownership contradiction.
        cursor.execute(
            """
            INSERT INTO audit_log (timestamp, event_type, task_id, workflow_id, details, created_at)
            SELECT :now, :event_type, :task_id,
                   COALESCE(
                       :workflow_id,
                       (SELECT workflow_id FROM tasks WHERE id = :task_id)
                   ), :details, :now
            WHERE NOT EXISTS (
                SELECT 1 FROM tasks
                WHERE id = :task_id
                  AND :workflow_id IS NOT NULL
                  AND workflow_id IS NOT :workflow_id
            )
            """,
            {
                "now": now,
                "event_type": event_type,
                "task_id": task_id,
                "workflow_id": workflow_id,
                "details": details_json,
            },
        )
        if cursor.rowcount != 1:
            raise ValueError("Task and persisted workflow audit identities disagree")

    def get_audit_log(
        self,
        workflow_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve audit log events."""
        with self._lock:
            conn = self._get_connection()
            cursor = conn.cursor()

            filters = []
            values = []
            if workflow_id:
                filters.append("workflow_id = ?")
                values.append(workflow_id)
            if task_id:
                filters.append("task_id = ?")
                values.append(task_id)
            where = " WHERE " + " AND ".join(filters) if filters else ""
            cursor.execute(
                f"SELECT * FROM audit_log{where} ORDER BY created_at DESC, id DESC",
                values,
            )

            rows = cursor.fetchall()
            return [dict(row) for row in rows]
