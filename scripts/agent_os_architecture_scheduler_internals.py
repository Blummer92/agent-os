"""Exact-commit Scheduler object, method, state and failure-scenario LikeC4 views.

Extends the existing architecture map, not a new call graph, Scheduler or runtime.
Only AST-confirmed method calls are labelled calls; curated state references are
static observations; scenario arrows are illustrative and never runtime evidence.
"""
from __future__ import annotations

import ast
from hashlib import sha256
import json
import re
import subprocess
from typing import Callable

from scripts import agent_os_architecture_live as live

SCHEMA = "agent-os-scheduler-internals/v1"
EXEC = "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py"
TASK = "08_Tooling/workflow-scheduler/src/workflow_scheduler/models/task.py"
REPO = "08_Tooling/workflow-scheduler/src/workflow_scheduler/repository/sqlite_repository.py"
BASE = "08_Tooling/workflow-scheduler/src/workflow_scheduler/adapters/base_adapter.py"
WORKER = "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/scheduler_coding_worker_adapter.py"
CKR = "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/ckr6_scheduler_dispatch.py"

# Stable identifiers, exact source class/member, and readable role labels.
CLASSES = {
    "executor": (EXEC, "Executor", "Executor: policy, claim, settlement"),
    "task": (TASK, "Task", "Task: local lifecycle state"),
    "repository": (REPO, "SQLiteRepository", "SQLiteRepository: durable state"),
    "adapter": (BASE, "TaskAdapter", "TaskAdapter: execution interface"),
    "worker": (WORKER, "GovernedCodingWorkerTaskAdapter", "Governed coding worker adapter"),
}
METHODS = {
    "execute": (EXEC, "Executor.execute", "execute(): preflight then claim"),
    "acquire": (EXEC, "Executor._acquire_lease", "_acquire_lease(): claim + readback"),
    "run_claimed": (EXEC, "Executor._execute_claimed", "_execute_claimed(): adapter invocation"),
    "persist": (EXEC, "Executor._persist_task", "_persist_task(): fenced persistence"),
    "complete": (EXEC, "Executor._complete", "_complete(): completed result"),
    "fail": (EXEC, "Executor._fail", "_fail(): failed result"),
    "settle_task": (EXEC, "Executor._settle", "_settle(): audit and persistence"),
    "claim": (REPO, "SQLiteRepository.try_claim_execution", "try_claim_execution(): atomic one-winner"),
    "reserve": (REPO, "SQLiteRepository.reserve_coding_worker_launch", "reserve_coding_worker_launch(): one-use"),
    "recover": (REPO, "SQLiteRepository.read_unconfirmed_coding_worker_claim", "read_unconfirmed_coding_worker_claim()"),
    "settle": (REPO, "SQLiteRepository.settle_unconfirmed_execution", "settle_unconfirmed_execution(): fenced terminal"),
    "update": (REPO, "SQLiteRepository.update_claimed_task", "update_claimed_task(): token-fenced write"),
    "task_lease": (TASK, "Task.acquire_lease", "Task.acquire_lease(): local state only"),
    "task_release": (TASK, "Task.release_lease", "Task.release_lease(): local state only"),
    "adapter_execute": (BASE, "TaskAdapter.execute", "TaskAdapter.execute(): abstract contract"),
    "worker_claimed": (WORKER, "GovernedCodingWorkerTaskAdapter.execute_claimed", "execute_claimed(): protected adapter"),
    "worker_stage": (WORKER, "GovernedCodingWorkerTaskAdapter._execute_worker_stage", "_execute_worker_stage(): independently verified result"),
    "worker_reconcile": (WORKER, "GovernedCodingWorkerTaskAdapter.reconcile", "reconcile(): original-claim readback"),
    "guidance_record": (REPO, "SQLiteRepository.record_coding_worker_guidance_launch",
                        "record_coding_worker_guidance_launch(): optional pre-provider marker"),
    "ckr_route": (CKR, "_run_claimed_stage", "_run_claimed_stage(): existing CKR6 recovery controller"),
    "claim_token": (CKR, "_claim_token", "_claim_token(): original-claim readback helper"),
}
# A Task attribute is not automatically a persisted column. Explicit location.
STATES = {
    "task_status": (TASK, "Task.status", "Task.status: lifecycle enum", "task-attribute"),
    "task_lease": (TASK, "Task.lease_lock", "Task.lease_lock: local lease mirror", "task-attribute"),
    "task_payload": (TASK, "Task.payload", "Task.payload: task data", "task-attribute"),
    "task_idempotency": (TASK, "Task.idempotency_key", "Task.idempotency_key: request identity", "task-attribute"),
    "db_status": (REPO, "status", "DB tasks.status: persisted lifecycle", "sql-column"),
    "db_lease": (REPO, "lease_lock", "DB tasks.lease_lock: durable lease", "sql-column"),
    "db_payload": (REPO, "payload", "DB tasks.payload: JSON state", "sql-column"),
    "db_idempotency": (REPO, "idempotency_key", "DB tasks.idempotency_key: request", "sql-column"),
    "db_token": (REPO, "execution_claim_token", "DB execution_claim_token: durable fence", "sql-column"),
    "external_state": (REPO, "external_execution_state", "payload.external_execution_state", "json-key"),
    "worker_request": (REPO, "coding_worker_request_id", "payload.coding_worker_request_id", "json-key"),
}

# Source-call edges must be proven from AST Call expressions inside the caller.
CLASS_REFERENCES = (
    ("executor", "adapter", "TaskAdapter"),
    ("executor", "repository", "SQLiteRepository"),
    ("executor", "task", "Task"),
    ("repository", "task", "Task"),
    ("worker", "adapter", "TaskAdapter"),
)

# Exact method receiver + name: avoid linking an unrelated object that
# happens to have a method with the same name.
CALLS = (
    ("execute", "acquire", "self"),
    ("execute", "run_claimed", "self"),
    ("acquire", "claim", "self.repository"),
    ("run_claimed", "worker_claimed", "self.adapter"),
    ("worker_claimed", "reserve", "repository"),
    ("worker_claimed", "worker_stage", "self"),
    ("worker_reconcile", "settle", "repository"),
    ("persist", "update", "self.repository"),
    # Ordinary result settlement is distinct from lost-result recovery.
    ("run_claimed", "complete", "self"),
    ("run_claimed", "fail", "self"),
    ("complete", "settle_task", "self"),
    ("fail", "settle_task", "self"),
    ("settle_task", "persist", "self"),
    # This CKR6 controller's already-running branch is read-only on provider.
    ("ckr_route", "claim_token", ""),
    ("claim_token", "recover", "repository"),
    ("ckr_route", "worker_reconcile", "adapter"),
)
# Curated static field references; the analyzer checks the actual method text.
REFERENCES = (
    ("execute", "task_status"), ("execute", "task_lease"),
    ("claim", "db_status"), ("claim", "db_lease"),
    ("claim", "db_token"), ("claim", "external_state"),
    ("reserve", "db_status"), ("reserve", "db_lease"),
    ("reserve", "db_token"), ("reserve", "db_payload"),
    ("reserve", "external_state"), ("reserve", "worker_request"),
    ("recover", "db_status"), ("recover", "db_lease"),
    ("recover", "db_token"), ("recover", "db_payload"),
    ("recover", "db_idempotency"), ("recover", "external_state"),
    ("recover", "worker_request"),
    ("settle", "db_status"), ("settle", "db_lease"),
    ("settle", "db_token"), ("settle", "db_payload"),
    ("settle", "external_state"), ("settle", "worker_request"),
    ("update", "db_status"), ("update", "db_token"),
    ("task_lease", "task_status"), ("task_lease", "task_lease"),
    ("task_release", "task_lease"),
)

# These four mappings are verified from SQLiteRepository.get_task's Task(...)
# keyword values and their exact row[<column>] subscription. The direction
# is DB -> Task (readback); it does not assert an unverified write mapping.
SCHEMA_MAPPINGS = (
    ("db_status", "task_status", "status"),
    ("db_lease", "task_lease", "lease_lock"),
    ("db_payload", "task_payload", "payload"),
    ("db_idempotency", "task_idempotency", "idempotency_key"),
)

# A bounded, independently source-proved transaction catalog. The caller and
# policy may check more than the SQL shown here: SQL guards do NOT constitute
# end-to-end authorization or evidence that a cloud host has been deployed.
# Every listed required SQL fragment must occur in an actual execute() literal,
# not comments, docstrings or a similarly named method.
TRANSACTIONS = {
    "admission": {
        "method": "ckr_route", "kind": "control",
        "label": "0. CKR6: fresh admission or held-claim recovery",
        "before": "task subject to independent grant/head checks",
        "after": "fresh dispatch or read-only reconciliation route",
        "owner": "CKR6 protected controller", "writes": (),
        "guard_sql": (),
        "guard_calls": ("require_current", "_claim_token", "reconcile"),
        "refusal": "No provider action if exact-head or owner grant is stale.",
    },
    "claim": {
        "method": "claim", "kind": "write",
        "label": "1. Atomic task claim: one winner",
        "before": "eligible draft/pending/approved/queued/retry_scheduled, no lease or token",
        "after": "RUNNING; lease+claim token set; optional unconfirmed marker",
        "owner": "SQLiteRepository.try_claim_execution",
        "writes": ("tasks.status", "tasks.lease_lock", "tasks.execution_claim_token",
                   "tasks.updated_at", "tasks.payload (optional)"),
        "guard_sql": ("UPDATE tasks SET status", "execution_claim_token IS NULL",
                      "lease_lock IS NULL", "AND status IN"),
        "guard_calls": ("commit",),
        "refusal": "Zero updated rows means no ownership; never infer a claim.",
    },
    "reservation": {
        "method": "reserve", "kind": "write",
        "label": "2. One-use external launch reservation",
        "before": "RUNNING; matching token/request; external state unconfirmed",
        "after": "payload.external_execution_state = dispatch_reserved",
        "owner": "SQLiteRepository.reserve_coding_worker_launch",
        "writes": ("tasks.payload", "tasks.updated_at"),
        "guard_sql": ("BEGIN IMMEDIATE", "SELECT status, payload, execution_claim_token",
                      "UPDATE tasks SET payload", "json_extract(payload, '$.external_execution_state')"),
        "guard_calls": ("commit", "rollback"),
        "refusal": "Already reserved or ambiguous commit never allows relaunch.",
    },
    "guidance": {
        "method": "guidance_record", "kind": "write",
        "label": "2a. Optional guidance binding (NOT provider receipt)",
        "before": "one-use launch already reserved; matching original claim",
        "after": "payload.guidance_delivery recorded once before provider I/O",
        "owner": "SQLiteRepository.record_coding_worker_guidance_launch",
        "writes": ("tasks.payload.guidance_delivery", "tasks.updated_at"),
        "guard_sql": ("BEGIN IMMEDIATE", "UPDATE tasks SET payload",
                      "json_type(payload, '$.guidance_delivery') IS NULL"),
        "guard_calls": ("commit", "rollback"),
        "refusal": "Missing/changed guidance identity blocks launch.",
    },
    "worker": {
        "method": "worker_stage", "kind": "control",
        "label": "3. Worker result classification and independent verification",
        "before": "reserved original worker request",
        "after": "verified outcome OR uncertain held claim",
        "owner": "GovernedCodingWorkerTaskAdapter._execute_worker_stage",
        "writes": (),
        "guard_sql": (),
        "guard_calls": ("_invoke", "_verify"),
        "refusal": "Ambiguous provider/verification result retains held claim.",
    },
    "normal": {
        "method": "update", "kind": "write",
        "label": "4a. Normal fenced task settlement",
        "before": "matching execution_claim_token and nonterminal state",
        "after": "task status/payload/retry updated; terminal release atomic with write",
        "owner": "SQLiteRepository.update_claimed_task",
        "writes": ("tasks.status", "tasks.payload", "tasks.retry_count",
                   "tasks.lease_lock (terminal)", "tasks.execution_claim_token (terminal)"),
        "guard_sql": ("UPDATE tasks SET status", "WHERE id = ? AND execution_claim_token = ?",
                      "AND retry_count <= ?"),
        "guard_calls": ("commit", "rollback"),
        "refusal": "Stale token, terminal row or retrograde retry refuses write.",
    },
    "readback": {
        "method": "recover", "kind": "read",
        "label": "4b. Read ORIGINAL held claim (no write)",
        "before": "RUNNING; same workflow, owner, mode, request, lease and marker",
        "after": "original opaque token OR refusal; no provider redispatch",
        "owner": "SQLiteRepository.read_unconfirmed_coding_worker_claim",
        "writes": (),
        "guard_sql": ("SELECT workflow_id, owner, action, mode, production_ready",
                      "FROM tasks WHERE id = ? AND idempotency_key = ?"),
        "guard_calls": (),
        "refusal": "No matching original claim means no recovery token.",
    },
    "reconcile": {
        "method": "worker_reconcile", "kind": "control",
        "label": "5. Independent result readback (no provider launch)",
        "before": "held original token, current grant and exact-head binding",
        "after": "verified outcome, still blocked, or uncertain without settlement",
        "owner": "GovernedCodingWorkerTaskAdapter.reconcile",
        "writes": (),
        "guard_sql": (),
        "guard_calls": ("_verify", "settle_unconfirmed_execution"),
        "refusal": "Missing independent readback or invalid binding preserves claim.",
    },
    "terminal": {
        "method": "settle", "kind": "write",
        "label": "6. Recover and settle under the SAME original token",
        "before": "RUNNING; matching token, lease, request and external marker",
        "after": "COMPLETED/FAILED; lease+token cleared; audit stored atomically",
        "owner": "SQLiteRepository.settle_unconfirmed_execution",
        "writes": ("tasks.status", "tasks.payload", "tasks.lease_lock",
                   "tasks.execution_claim_token", "audit event"),
        "guard_sql": ("BEGIN IMMEDIATE", "UPDATE tasks SET status",
                      "lease_lock = NULL, execution_claim_token = NULL",
                      "AND status = ? AND execution_claim_token = ?"),
        "guard_calls": ("commit", "rollback", "_insert_event"),
        "refusal": "Missing/changed claim or uncertain result returns refusal; no new attempt.",
    },
}
# These arrows connect source-validated operations by documented execution
# possibilities. They are NOT direct Python call edges or observed runtime runs.
TRANSACTION_FLOW = (
    ("admission", "claim", "SCENARIO: new admitted attempt via Executor"),
    ("admission", "readback", "SCENARIO: already RUNNING; no new claim"),
    ("claim", "reservation", "SCENARIO: one winner proceeds under held claim"),
    ("reservation", "guidance", "OPTIONAL: prompt identity recorded once"),
    ("reservation", "worker", "SCENARIO: no guidance, reserved worker stage"),
    ("guidance", "worker", "SCENARIO: verified guidance, then provider stage"),
    ("worker", "normal", "SCENARIO: independently verified normal outcome"),
    ("worker", "readback", "SCENARIO: uncertain result; later trusted restart"),
    ("readback", "reconcile", "SCENARIO: original token and independent read"),
    ("reconcile", "terminal", "SCENARIO: verified result, same-token CAS"),
)

# Not actual distributed runs: illustrative scenario to clarify safety.
SCENARIO = (
    ("01", "Trusted admission and original task", "execute",
     "Original owner and CKR6 admission must occur before the real task"),
    ("02", "Atomic claim on one shared DB", "claim",
     "Only one writer acquires the durable claim; independent local copies are unsafe"),
    ("03", "Duplicate attempt refuses", "claim",
     "The same store rejects a competing claim; no second launch"),
    ("04", "Consume one-use worker reservation", "reserve",
     "A successful reservation is not provider delivery"),
    ("05", "External outcome becomes uncertain", "execute",
     "Retain the running claim; never infer success from a lost response"),
    ("06", "Read original held claim", "recover",
     "Requires independent grant and exact-head revalidation"),
    ("07", "Independently verify then settle", "settle",
     "Settle once under the original token, no fresh dispatch"),
)


def _parse(source: str) -> ast.Module:
    if type(source) is not str or len(source.encode("utf-8")) > live.MAX_SOURCE_BYTES:
        raise ValueError("internals-source-invalid")
    return ast.parse(source)


def _node(tree: ast.Module, qualified: str) -> ast.AST | None:
    parts = qualified.split(".")
    members = tree.body
    selected = None
    for pos, name in enumerate(parts):
        found = [x for x in members if isinstance(x, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                 and x.name == name]
        if len(found) != 1:
            return None
        selected = found[0]
        members = selected.body if isinstance(selected, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) else []
    return selected


def _location(tree: ast.Module, source: str, symbol: str, kind: str) -> int | None:
    if kind in ("class", "method"):
        found = _node(tree, symbol)
        return getattr(found, "lineno", None) if found is not None else None
    if kind == "task-attribute":
        owner, attr = symbol.split(".")
        found = _node(tree, owner)
        if not isinstance(found, ast.ClassDef):
            return None
        declared = [x.lineno for x in found.body if isinstance(x, ast.AnnAssign)
                    and isinstance(x.target, ast.Name) and x.target.id == attr]
        return declared[0] if len(declared) == 1 else None
    # SQL column anchors must point into the tasks schema, never a comment,
    # workflow column or similar-named Task attribute.
    if kind == "sql-column":
        lines = source.splitlines()
        if symbol == "execution_claim_token":
            found = [i for i, line in enumerate(lines, 1)
                     if "ADD COLUMN execution_claim_token" in line]
            return found[0] if len(found) == 1 else None
        start = next((i for i, line in enumerate(lines)
                      if "CREATE TABLE IF NOT EXISTS tasks (" in line), None)
        if start is None:
            return None
        after = next((i for i in range(start + 1, len(lines))
                      if '"""' in lines[i]), None)
        if after is None:
            return None
        matches = [i + 1 for i in range(start + 1, after)
                   if re.match(r"\s*" + re.escape(symbol) + r"\s+", lines[i])]
        return matches[0] if len(matches) == 1 else None
    if kind == "json-key":
        matches = [i for i, line in enumerate(source.splitlines(), 1) if symbol in line]
        return matches[0] if matches else None
    raise ValueError("internals-anchor-kind-invalid")


def _row_to_task_mapping(tree: ast.Module | None, field: str) -> int | None:
    """Prove one DB-to-Task mapping at SQLiteRepository.get_task()."""
    method = _node(tree, "SQLiteRepository.get_task") if tree is not None else None
    if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    constructors = [n for n in ast.walk(method)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "Task"]
    if len(constructors) != 1:
        return None
    matches = [kw for kw in constructors[0].keywords if kw.arg == field]
    if len(matches) != 1:
        return None
    value = matches[0].value
    row_reads = [n for n in ast.walk(value)
                 if isinstance(n, ast.Subscript)
                 and isinstance(n.value, ast.Name) and n.value.id == "row"
                 and isinstance(n.slice, ast.Constant)
                 and n.slice.value == field]
    return value.lineno if row_reads else None


def _transaction_checks(tree: ast.Module | None, source: str,
                        qualified: str, spec: dict) -> dict[str, object] | None:
    """Inspect actual SQL literals and AST calls, never docstrings/comments."""
    method = _node(tree, qualified) if tree is not None else None
    if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    sql: list[str] = []
    called: list[str] = []
    for node in ast.walk(method):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute):
            called.append(node.func.attr)
            if (node.func.attr == "execute" and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and type(node.args[0].value) is str):
                sql.append(node.args[0].value)
        elif isinstance(node.func, ast.Name):
            called.append(node.func.id)
    matched_sql = [token for token in spec["guard_sql"]
                   if any(token in statement for statement in sql)]
    matched_calls = [name for name in spec["guard_calls"] if name in called]
    if (len(matched_sql) != len(spec["guard_sql"])
            or len(matched_calls) != len(spec["guard_calls"])):
        return None
    # A linked source declaration proves a method exists; these independent
    # literal and AST checks further support the authored boundary summary.
    return {"sql_fragments_verified": matched_sql,
            "method_calls_verified": matched_calls,
            "method_line": method.lineno}


def _call_line(caller: ast.AST | None, target: str, receiver: str) -> int | None:
    """Static call evidence: match the exact receiver, never name alone."""
    if not isinstance(caller, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    name = target.rsplit(".", 1)[-1]

    def dotted(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parent = dotted(node.value)
            return f"{parent}.{node.attr}" if parent else None
        return None

    expected = receiver + "." + name if receiver else name
    calls = [n.lineno for n in ast.walk(caller)
             if isinstance(n, ast.Call) and dotted(n.func) == expected]
    return min(calls) if calls else None


def build(*, head: str, read_committed: Callable[[str], str],
          repo: str = live.REPO) -> dict[str, object]:
    if (type(head) is not str or live.HEAD.fullmatch(head) is None or repo != live.REPO
            or not callable(read_committed)):
        raise ValueError("internals-identity-invalid")
    trees: dict[str, ast.Module | None] = {}
    sources: dict[str, str] = {}
    for path in sorted(set(x[0] for x in [*CLASSES.values(), *METHODS.values(), *STATES.values()])):
        try:
            body = read_committed(path)
            sources[path] = body
            trees[path] = _parse(body)
        except (OSError, ValueError, SyntaxError, subprocess.CalledProcessError):
            trees[path] = None
    def anchor(key: str, path: str, symbol: str, label: str, kind: str) -> dict:
        tree = trees.get(path)
        line = _location(tree, sources[path], symbol, kind) if tree is not None else None
        return {"id": key, "label": label, "symbol": symbol, "file": path,
                "line": line, "status": "source-defined" if line else "unverified",
                "url": live.permalink(repo, head, path, line) if line else None}
    objects = [anchor(key, path, name, label, "class")
               for key, (path, name, label) in CLASSES.items()]
    methods = [anchor(key, path, name, label, "method")
               for key, (path, name, label) in METHODS.items()]
    fields = [anchor(key, path, name, label, kind)
              for key, (path, name, label, kind) in STATES.items()]
    methods_by_id = {x["id"]: x for x in methods}
    fields_by_id = {x["id"]: x for x in fields}
    # A row-to-Task link must have exact AST evidence, not just a matching
    # name in the Task schema. Missing mappings stay missing, never guessed.
    row_mappings = []
    for db_id, task_id, column in SCHEMA_MAPPINGS:
        if fields_by_id[db_id]["line"] is None or fields_by_id[task_id]["line"] is None:
            continue
        line = _row_to_task_mapping(trees.get(REPO), column)
        if line is not None:
            row_mappings.append({
                "from": db_id, "to": task_id, "type": "verified-db-to-task-readback",
                "source_method": "SQLiteRepository.get_task",
                "source_line": line, "url": live.permalink(repo, head, REPO, line),
            })
    objects_by_id = {x["id"]: x for x in objects}
    object_links = []
    for from_id, to_id, ref_name in CLASS_REFERENCES:
        source_obj, dest_obj = objects_by_id[from_id], objects_by_id[to_id]
        tree = trees.get(source_obj["file"])
        src_node = _node(tree, source_obj["symbol"]) if tree else None
        if src_node is None or dest_obj["line"] is None:
            continue
        refs = [n.lineno for n in ast.walk(src_node)
                if isinstance(n, ast.Name) and n.id == ref_name]
        if refs:
            line = min(refs)
            object_links.append({
                "from": from_id, "to": to_id, "type": "source-type-reference",
                "source_line": line,
                "url": live.permalink(repo, head, source_obj["file"], line),
            })
    links = []
    for caller_id, callee_id, receiver in CALLS:
        caller, callee = methods_by_id[caller_id], methods_by_id[callee_id]
        if caller["line"] is None or callee["line"] is None:
            continue
        tree = trees[caller["file"]]
        line = _call_line(_node(tree, caller["symbol"]), callee["symbol"], receiver) if tree else None
        if line is not None:
            links.append({"from": caller_id, "to": callee_id, "type": "ast-call-name",
                          "receiver": receiver, "source_line": line,
                          "url": live.permalink(repo, head, caller["file"], line)})
    refs = []
    for method_id, field_id in REFERENCES:
        method, field = methods_by_id[method_id], fields_by_id[field_id]
        if method["line"] is None or field["line"] is None:
            continue
        tree = trees[method["file"]]
        node = _node(tree, method["symbol"]) if tree else None
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # Includes SQL and JSON member names in string literals; these are
        # *references*, not proof that the method reads or writes this field.
        token = field["symbol"].split(".")[-1]
        matches = [n.lineno for n in ast.walk(node)
                   if ((isinstance(n, ast.Attribute) and n.attr == token)
                       or (isinstance(n, ast.Constant) and type(n.value) is str
                           and re.search(r"\b" + re.escape(token) + r"\b", n.value)))]
        if matches:
            line = min(matches)
            refs.append({"from": method_id, "to": field_id, "type": "static-reference",
                         "source_line": line, "url": live.permalink(repo, head, method["file"], line)})
    # Store per-boundary guard evidence in the existing source-linked query.
    # Incomplete static evidence stays explicitly unverified and is not drawn
    # as a source-proven transaction. Author descriptions are not runtime logs.
    transactions = []
    for name, spec in TRANSACTIONS.items():
        method = methods_by_id[spec["method"]]
        source = sources.get(method["file"])
        check = _transaction_checks(trees.get(method["file"]), source, method["symbol"], spec) if source is not None else None
        verified = method["url"] is not None and check is not None
        transactions.append({
            "id": name, "linked_method_id": spec["method"],
            "label": spec["label"], "kind": spec["kind"], "owner": spec["owner"],
            "before": spec["before"], "after": spec["after"],
            "writes": list(spec["writes"]), "refusal": spec["refusal"],
            "guard_sql": list(spec["guard_sql"]),
            "guard_calls": list(spec["guard_calls"]),
            "guard_proof": check if verified else None,
            "status": "source-guard-verified" if verified else "unverified",
            "url": method["url"] if verified else None,
            "evidence_class": "source-defined-guard" if verified else "unverified",
            "runtime_verified": False,
            "execution_authorized": False,
        })
    allowed = {t["id"] for t in transactions if t["url"] is not None}
    transaction_edges = [
        {"from": left, "to": right, "type": "illustrative-conditional-sequence",
         "label": label, "runtime_verified": False}
        for left, right, label in TRANSACTION_FLOW if left in allowed and right in allowed
    ]
    sequence = []
    for ordinal, title, method, meaning in SCENARIO:
        row = methods_by_id[method]
        sequence.append({"id": "s" + ordinal, "label": ordinal + "  " + title,
                         "source_method": method, "meaning": meaning,
                         "status": "illustrative-not-runtime",
                         "url": row["url"]})
    result: dict[str, object] = {
        "schema": SCHEMA, "repository": repo, "commit": head,
        "objects": objects, "methods": methods, "state_fields": fields,
        "object_references": object_links,
        "verified_static_calls": links, "static_state_references": refs,
        "db_to_task_mappings": row_mappings,
        "transaction_boundaries": transactions,
        "transaction_sequence_edges": transaction_edges,
        "transaction_source_defined": sum(t["status"] == "source-guard-verified"
                                         for t in transactions),
        "illustrative_claim_recovery": sequence,
        "views": [
            "scheduler_objects", "scheduler_method_calls",
            "scheduler_normal_settlement", "scheduler_interrupted_recovery",
            "scheduler_state_variables", "scheduler_task_state",
            "scheduler_db_claim_state", "scheduler_worker_recovery_state",
            "scheduler_claim_recovery",
            "scheduler_transaction_ownership",
            "scheduler_transaction_claim",
            "scheduler_transaction_recovery",
        ],
        "runtime_verified": False, "cross_runner_claim_verified": False,
        "provider_delivery_verified": False, "execution_authorized": False,
        "limitations": [
            "Receiver-matched AST calls and static field references are source approximations, not runtime invocations.",
            "Task lifecycle fields and SQLite-only execution_claim_token are separate objects.",
            "The seven-step walkthrough is an illustrative sequence, not an observed distributed run.",
            "No managed DB or GitHub-native claim backend is implemented or deployed.",
            "Transaction guards are checked from static SQL literals and AST calls only; "
            "their semantics are unproven under a live multi-host deployment.",
            "Transaction arrows show conditional possible order, NOT direct calls or verified execution.",
        ],
    }
    canonical = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    result["evidence_sha256"] = sha256(canonical).hexdigest()
    return result


def render(profile: dict) -> tuple[list[str], list[list[str]]]:
    """Return one source-linked LikeC4 project and bounded views."""
    def key(kind: str, ident: str) -> str:
        return "internal_" + kind + "_" + ident
    lines: list[str] = []
    selected: dict[str, list[str]] = {"objects": [], "methods": [], "fields": [], "scenario": []}
    for slot, kind in (("objects", "object"), ("methods", "method"), ("state_fields", "state")):
        group = "fields" if slot == "state_fields" else slot
        for item in profile[slot]:
            if item["url"] is None:
                continue
            name = key(kind, item["id"])
            selected[group].append(name)
            lines.extend([
                f'  {name} = {kind} {json.dumps(item["label"])} {{',
                "    #source_defined",
                f'    link {item["url"]} "Exact-commit code"',
                "  }",
            ])
    for ref in profile["object_references"]:
        lines.append(
            f'  {key("object", ref["from"])} -> {key("object", ref["to"])} "source type reference"'
        )
    # Source-defined state ownership: Task class declarations and the
    # repository's SQL schema are distinct layers. Nested JSON members belong
    # to DB payload; these are ownership/membership links, NOT method calls.
    available_objects = {x["id"] for x in profile["objects"] if x["url"] is not None}
    available_fields = {x["id"] for x in profile["state_fields"] if x["url"] is not None}
    for field in profile["state_fields"]:
        if field["url"] is None:
            continue
        field_id = key("state", field["id"])
        if field["id"].startswith("task_") and "task" in available_objects:
            lines.append(f'  {key("object", "task")} -> {field_id} "declares field"')
        elif field["id"].startswith("db_") and "repository" in available_objects:
            lines.append(f'  {key("object", "repository")} -> {field_id} "persisted schema"')
        elif field["id"] in ("external_state", "worker_request") and "db_payload" in available_fields:
            lines.append(f'  {key("state", "db_payload")} -> {field_id} "JSON payload member"')
    # Exact SQLite get_task() mappings; direction is DB readback -> Task.
    for edge in profile["db_to_task_mappings"]:
        lines.append(f'  {key("state", edge["from"])} -> {key("state", edge["to"])} "get_task() readback"')
    # Class ownership / declarations only. No runtime edges manufactured.
    for meth in profile["methods"]:
        if meth["url"] is None:
            continue
        owner = next((x for x in profile["objects"]
                      if x["file"] == meth["file"]
                      and meth["symbol"].startswith(x["symbol"] + ".")), None)
        if owner is not None and owner["url"] is not None:
            lines.append(
                f'  {key("object", owner["id"])} -> {key("method", meth["id"])} "declares method"'
            )
    for call in profile["verified_static_calls"]:
        lines.append(f'  {key("method", call["from"])} -> {key("method", call["to"])} "AST call-name only"')
    for ref in profile["static_state_references"]:
        lines.append(f'  {key("method", ref["from"])} -> {key("state", ref["to"])} "references (static)"')
    for item in profile["illustrative_claim_recovery"]:
        name = key("scenario", item["id"])
        selected["scenario"].append(name)
        lines.extend([
            f'  {name} = scenario {json.dumps(item["label"])} {{',
            "    #illustrative",
            f'    description {json.dumps(item["meaning"])}',
            *([f'    link {item["url"]} "Source for this step"'] if item["url"] else []),
            "  }",
        ])
    for left, right in zip(selected["scenario"], selected["scenario"][1:]):
        lines.append(f'  {left} -> {right} "ILLUSTRATIVE order - not a runtime trace"')
    # Reuse the same pinned method sources but render TRANSACTION boundaries
    # as a different projection. They are not duplicate Python methods.
    # Conditional arrows have a distinct type so they cannot be mistaken
    # for the source AST's direct method-call edges.
    rendered_tx = set()
    for tx in profile["transaction_boundaries"]:
        if tx["url"] is None:
            continue
        name = key("tx", tx["id"])
        rendered_tx.add(tx["id"])
        element = "transaction" if tx["kind"] == "write" else "checkpoint"
        summary = (
            f"OWNER: {tx['owner']} | BEFORE: {tx['before']} | AFTER: {tx['after']} "
            f"| WRITES: {', '.join(tx['writes']) or 'NONE'} | "
            f"REFUSAL: {tx['refusal']} | SOURCE ONLY, NOT RUNTIME"
        )
        lines.extend([
            f'  {name} = {element} {json.dumps(tx["label"])} {{',
            "    #source_defined",
            f'    description {json.dumps(summary)}',
            f'    link {tx["url"]} "Exact-commit method and SQL guards"',
            "  }",
        ])
    for edge in profile["transaction_sequence_edges"]:
        if edge["from"] in rendered_tx and edge["to"] in rendered_tx:
            lines.append(
                f'  {key("tx", edge["from"])} -> {key("tx", edge["to"])} '
                f'{json.dumps(edge["label"])}'
            )
    # Every operational view is one cohesive call path. The full catalog
    # remains in the sealed query, while Task local helpers and abstract
    # methods belong only in the class/state views.
    present = {key("method", m["id"]) for m in profile["methods"] if m["url"] is not None}
    present_fields = {key("state", s["id"]) for s in profile["state_fields"] if s["url"] is not None}
    referenced_method_ids = {ref["from"] for ref in profile["static_state_references"]}
    referenced_field_ids = {ref["to"] for ref in profile["static_state_references"]}
    def ids(*names: str) -> list[str]:
        return [key("method", x) for x in names if key("method", x) in present]
    def object_ids(*names: str) -> list[str]:
        existing = {key("object", x["id"]) for x in profile["objects"] if x["url"] is not None}
        return [key("object", n) for n in names if key("object", n) in existing]

    def state_ids(*names: str) -> list[str]:
        return [key("state", n) for n in names if key("state", n) in present_fields]

    # Overview: show how the TWO layers correspond, not all 30 method reads.
    # More detailed reads are isolated in small task, claim and recovery views.
    groups = {
        "scheduler_objects": selected["objects"] + ids(
            "task_lease", "task_release", "adapter_execute"
        ),
        "scheduler_method_calls": ids(
            "execute", "acquire", "claim", "run_claimed",
            "worker_claimed", "reserve", "worker_stage"
        ),
        "scheduler_normal_settlement": ids(
            "run_claimed", "complete", "fail", "settle_task", "persist", "update"
        ),
        "scheduler_interrupted_recovery": ids(
            "ckr_route", "claim_token", "recover", "worker_reconcile", "settle"
        ),
        "scheduler_state_variables": (
            object_ids("task", "repository") + selected["fields"]
        ),
        "scheduler_task_state": (
            object_ids("task")
            + state_ids("task_status", "task_lease", "task_payload", "task_idempotency")
            + ids("execute", "task_lease", "task_release")
        ),
        "scheduler_db_claim_state": (
            object_ids("repository")
            + state_ids("db_status", "db_lease", "db_idempotency", "db_token")
            + ids("claim", "update")
        ),
        "scheduler_worker_recovery_state": (
            object_ids("repository")
            + state_ids("db_payload", "db_token", "external_state", "worker_request")
            + ids("reserve", "recover", "settle")
        ),
        "scheduler_claim_recovery": selected["scenario"],
        "scheduler_transaction_ownership": [
            key("tx", x["id"]) for x in profile["transaction_boundaries"]
            if x["id"] in rendered_tx
        ],
        "scheduler_transaction_claim": [
            key("tx", name) for name in
            ("admission", "claim", "reservation", "guidance", "worker")
            if name in rendered_tx
        ],
        "scheduler_transaction_recovery": [
            key("tx", name) for name in
            ("admission", "readback", "reconcile", "terminal")
            if name in rendered_tx
        ],
    }
    titles = {
        "scheduler_objects": "1 / Classes and local API contracts",
        "scheduler_method_calls": "2 / Claim-bound dispatch: one task, one launch",
        "scheduler_normal_settlement": "3 / Ordinary result settlement",
        "scheduler_interrupted_recovery": "4 / Uncertain result recovery",
        "scheduler_state_variables": "5 / State mapping: Task vs persisted DB",
        "scheduler_task_state": "5a / In-memory Task state",
        "scheduler_db_claim_state": "5b / Persisted claim and lease",
        "scheduler_worker_recovery_state": "5c / Worker recovery JSON keys",
        "scheduler_claim_recovery": "6 / Illustrative crash and recovery",
        "scheduler_transaction_ownership": "7 / State transitions: who owns the write?",
        "scheduler_transaction_claim": "7a / Atomic claim and one-use reservation",
        "scheduler_transaction_recovery": "7b / Original-token readback and terminal recovery",
    }
    views: list[list[str]] = []
    for name in profile["views"]:
        lines_for_view = [
            f"  view {name} {{",
            f"    title {json.dumps(titles[name])}",
            "    // Source links are pinned; call edges are static; the scenario is not runtime evidence.",
        ]
        lines_for_view.extend(f"    include {node}" for node in groups[name])
        direction = "TopBottom" if name in ("scheduler_claim_recovery", "scheduler_worker_recovery_state") else "LeftRight"
        lines_for_view.extend([f"    autoLayout {direction}", "  }"])
        views.append(lines_for_view)
    return lines, views
