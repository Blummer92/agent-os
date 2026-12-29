"""Publishable, chat-readable snapshot of the linked Agent OS architecture.

This module never scans source. It projects the ``graph.json`` already made by
``scripts.agent_os_architecture_live`` into small static JSON files that a chat
assistant can fetch one at a time, writes and verifies the snapshot manifest,
reads a published snapshot back through the GitHub REST API, and gives CKR6
admission an advisory, non-authorizing reuse brief.

Evidence classes are kept apart everywhere:
``source-defined`` (committed code or workflow YAML), ``workflow-observed``
(GitHub reported that a run or job executed) and ``runtime-verified`` (an
owner CKR6 request proven answered by the canonical producer run, collected by
``scripts.agent_os_architecture_receipts``; only in ``query/runtime-receipts.json``
and each traced path's ``runtime_evidence``, never on a graph edge). A green
check is never represented as proof that Coder ran, received a lesson or reached
ModelGateway, and no receipt proves any stage it does not name.
"""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any, Callable
from urllib.parse import quote
from urllib.request import Request, urlopen

from scripts import agent_os_architecture_live as live

SNAPSHOT_SCHEMA = "agent-os-architecture-snapshot/v1"
QUERY_SCHEMA = "agent-os-architecture-query/v1"
CONTEXT_SCHEMA = "agent-os-ckr6-architecture-context/v1"
STATUS_SCHEMA = "agent-os-architecture-snapshot-status/v1"  # written by the publishing job
REPO = live.REPO
MAIN_BRANCH = "architecture-snapshot"
PREVIEW_BRANCH = "architecture-snapshot-preview"
BRANCHES = (MAIN_BRANCH, PREVIEW_BRANCH)
API = "https://api.github.com"
MAX_AGE_HOURS = 30
MAX_RELATIONS = 60
MAX_PATH_DEPTH = 8
MAX_FETCH_BYTES = 8_000_000
MAX_CONTEXT_MODULES = 12
MAX_CONTEXT_SYMBOLS = 40
RECEIPTS_FILE = "query/runtime-receipts.json"
MAX_RECEIPTS = 50
# Stages a verified CKR6 issue-start receipt proves, per traced path. The
# canonical producer run's successful execute job needs the classify job and
# runs the bridge; the attestation binds request, run and posted result. The
# lesson source stage counts only when that verified result reports the read.
RECEIPT_STAGES: dict[str, tuple[str, ...]] = {
    "issue-to-coding-task": ("CKR6 request comment", "classify job", "CKR6 bridge", "execute job",
                             "producer attestation"),
    "ckr6-lesson-retrieval-and-delivery": ("CKR6 bridge",),
}
LESSON_SOURCE_STAGE = ("ckr6-lesson-retrieval-and-delivery", "lesson catalogue")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
REFUSAL_CODE = re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
VARIABLE_KINDS = ("parameter", "field")
WORKFLOW_KINDS = ("workflow", "workflow-trigger", "job", "configuration-variable")
TRAVERSABLE = ("static-use", "declares-entrypoint", "needs", "triggers", "defines-job")
# Anything resembling a credential in a published file blocks publication.
LEAK_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bntn_[A-Za-z0-9]{30,}"), re.compile(r"\bsecret_[A-Za-z0-9]{30,}"),
)

# Curated questions answered from the graph. Seeds are exact symbol or job
# ids; a seed missing from the graph is reported, never invented, and a stage
# hop with no static path is reported as unknown.
PATHS: dict[str, dict] = {
    "ckr6-admission": {
        "question": "How is a begin-coding request admitted before any coding starts?",
        "stages": [
            ("begin-coding comment", ["trigger::.github/workflows/agent-os-ckr6-prewrite.yml::issue_comment"]),
            ("prewrite admission job", ["job::.github/workflows/agent-os-ckr6-prewrite.yml::prewrite-admission"]),
            ("prewrite evaluator", ["agent_os_execution_service.ckr6_actions_prewrite.main"]),
            ("prewrite decision", ["agent_os_execution_service.ckr6_actions_prewrite.prewrite_decision"]),
            ("request scope", ["agent_os_execution_service.ckr6_actions_prewrite._request_scope"]),
            ("final CKR6 gate", ["agent_os_execution_service.ckr6_mutation_gate.run_gate"]),
            ("receipt guard", ["agent_os_execution_service.ckr6_actions_receipt_guard.main"]),
            ("receipt admitted", ["agent_os_execution_service.ckr6_actions_receipt_guard.receipt_is_admitted"]),
            ("claim-bound worker", ["agent_os_execution_service.ckr6_actions_receipt_guard.require_claim_bound_worker"]),
            ("protected host job", ["job::.github/workflows/agent-os-ckr6-prewrite.yml::claim-bound-coding"]),
            ("protected host", ["agent_os_execution_service.ckr6_actions_protected_host.main"]),
            ("admitted coding stage", ["agent_os_execution_service.ckr6_scheduler_dispatch.run_admitted_coding_stage"]),
            ("protected Scheduler store", ["agent_os_execution_service.ckr6_scheduler_dispatch.require_protected_scheduler_store"]),
            ("coding worker adapter", ["agent_os_execution_service.scheduler_coding_worker_adapter.GovernedCodingWorkerTaskAdapter"]),
            ("scoped publication", ["agent_os_execution_service.ckr6_scoped_publisher.publish_scoped_result"]),
        ],
    },
    "issue-to-coding-task": {
        "question": "How does a GitHub issue become a coding task?",
        "stages": [
            ("CKR6 request comment", ["trigger::.github/workflows/agent-os-ckr6.yml::issue_comment"]),
            ("classify job", ["job::.github/workflows/agent-os-ckr6.yml::classify"]),
            ("CKR6 bridge", ["agent_os_execution_service.ckr6_github_bridge.main"]),
            ("execute job", ["job::.github/workflows/agent-os-ckr6.yml::execute"]),
            ("producer attestation", ["agent_os_execution_service.ckr6_producer_attestation.main"]),
            ("begin-coding admission", ["job::.github/workflows/agent-os-ckr6-prewrite.yml::prewrite-admission"]),
            ("trusted Coder host", ["agent_os_execution_service.ckr6_production.host.TrustedCoderHost.start_task"]),
            ("admitted coding stage", ["agent_os_execution_service.ckr6_scheduler_dispatch.run_admitted_coding_stage"]),
        ],
    },
    "ckr6-lesson-retrieval-and-delivery": {
        "question": "Where does CKR6 retrieve and verify lessons, and how does ModelGateway deliver guidance?",
        "stages": [
            ("CKR6 bridge", ["agent_os_execution_service.ckr6_github_bridge.main"]),
            ("lesson catalogue", ["agent_os_execution_service.lesson_reader_composition.bind_existing_lesson_catalogue",
                                  "agent_os_execution_service.lesson_reader_composition.resolve_lesson_read_route"]),
            ("guidance resolution", ["agent_os_execution_service.ckr_guidance_delivery.resolve_guidance"]),
            ("context composition", ["agent_os_execution_service.ckr_guidance_delivery.compose_context"]),
            ("ModelGateway", ["agent_os_execution_service.ckr6_model_gateway.gateway.ModelGateway.invoke",
                              "agent_os_execution_service.ckr6_model_gateway.gateway.ModelGateway.dispatch"]),
            ("delivery verification", ["agent_os_execution_service.ckr_guidance_delivery.verify_guidance_delivery"]),
            ("observer", ["agent_os_execution_service.ckr6_production.observability.Ckr6Observer.gateway_outcome"]),
        ],
    },
    "ci-to-pr-update": {
        "question": "What connects CI failures to debugging and PR updates?",
        "stages": [
            ("pull request event", ["trigger::.github/workflows/agent-os-ckr6-mutation-gate.yml::pull_request",
                                    "trigger::.github/workflows/agent-os-ckr6-hosted-refresh.yml::pull_request"]),
            ("mutation gate", ["agent_os_execution_service.ckr6_mutation_gate.main",
                               "agent_os_execution_service.ckr6_mutation_gate.run_gate"]),
            ("hosted refresh plan", ["agent_os_execution_service.ckr6_hosted_refresh.main",
                                     "agent_os_execution_service.ckr6_hosted_refresh.plan_refresh"]),
            ("PR refresh job", ["job::.github/workflows/agent-os-governed-invocation.yml::refresh_pr"]),
            ("autonomous producer", ["job::.github/workflows/agent-os-ckr6-autonomous-producer.yml::produce",
                                     "agent_os_execution_service.ckr6_production.autonomous_dispatch.DurableHeadDispatcher"]),
        ],
    },
    "lesson-publishing": {
        "question": "How are lessons learned and published after a task?",
        "stages": [
            ("learning intake", ["agent_os_execution_service.ckr6_production.learning.EngineeringLearningIntake.after_task"]),
            ("lesson decision", ["agent_os_execution_service.ckr6_production.learning.lesson_decision"]),
            ("scoped publication", ["agent_os_execution_service.ckr6_scoped_publisher.publish_scoped_result"]),
        ],
    },
}


class SnapshotInvalid(ValueError):
    """A snapshot is incomplete, corrupted, stale or unsafe to publish."""


def _json(value: object) -> str:
    return json.dumps(value, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def shard_name(path: str) -> str:
    """Stable, guessable shard file for one source file."""
    live.safe_path(path)
    return "query/files/" + path.replace("/", "__") + ".json"


def _relation(edge: dict, head: str) -> dict:
    row = {"source": edge["from"], "target": edge["to"], "type": edge["type"],
           "evidence_class": edge.get("evidence_class", live.SOURCE_DEFINED),
           "evidence": edge["evidence"], "commit": head, "url": edge["url"]}
    if type(edge.get("line")) is int:
        row["line"] = edge["line"]
    if edge.get("location"):
        row["location"] = edge["location"]
    return row


def _bounded(rows: list[dict]) -> tuple[list[dict], int]:
    return rows[:MAX_RELATIONS], max(0, len(rows) - MAX_RELATIONS)


def build_query(model: dict) -> dict[str, object]:
    """Deterministic projections of one graph; every relationship is sourced."""
    head = model["head_sha"]
    if not SHA.fullmatch(head or ""):
        raise SnapshotInvalid("graph-head-invalid")
    nodes = {n["id"]: n for n in model["nodes"]}
    outgoing: dict[str, list[dict]] = {}
    incoming: dict[str, list[dict]] = {}
    for edge in model["edges"]:
        rel = _relation(edge, head)
        outgoing.setdefault(edge["from"], []).append(rel)
        incoming.setdefault(edge["to"], []).append(rel)
    files: dict[str, list[dict]] = {}
    labels: dict[str, list[list[str]]] = {}
    for node in model["nodes"]:
        if node["kind"] in VARIABLE_KINDS or node["kind"] in WORKFLOW_KINDS:
            continue
        declared = [r for r in outgoing.get(node["id"], ()) if r["type"].startswith("declares-")]
        out, out_more = _bounded([r for r in outgoing.get(node["id"], ()) if not r["type"].startswith("declares-")])
        inc, inc_more = _bounded(incoming.get(node["id"], []))
        row = {k: node[k] for k in ("id", "label", "kind", "file", "line", "url")}
        row.update({
            "parameters": [nodes[r["target"]]["label"] for r in declared if r["type"] == "declares-parameter"],
            "fields": [nodes[r["target"]]["label"] for r in declared if r["type"] == "declares-field"],
            "outgoing": out, "incoming": inc,
            "outgoing_not_shown": out_more, "incoming_not_shown": inc_more,
        })
        files.setdefault(node["file"], []).append(row)
        labels.setdefault(node["label"], []).append([node["id"], shard_name(node["file"]), node["kind"]])
    out: dict[str, object] = {}
    for path, rows in sorted(files.items()):
        out[shard_name(path)] = {
            "schema": QUERY_SCHEMA, "repository": model["repository"], "commit": head,
            "file": path, "source_url": live.permalink(model["repository"], head, path),
            "symbols": sorted(rows, key=lambda r: (r["line"] or 0, r["id"])),
        }
    out["query/symbols.json"] = {
        "schema": QUERY_SCHEMA, "repository": model["repository"], "commit": head,
        "note": "Short name -> [symbol id, shard file, kind]. Open the shard for relationships.",
        "symbols": {k: sorted(v) for k, v in sorted(labels.items())},
    }
    out["query/workflows.json"] = _workflow_projection(model, nodes, outgoing, incoming)
    from scripts import agent_os_architecture_reachability as reachability
    out["query/reachability.json"] = reachability.analyze(model)
    path_index = []
    for name, spec in PATHS.items():
        out[f"query/paths/{name}.json"] = trace_path(model, name, spec, nodes, outgoing)
        path_index.append({"name": name, "question": spec["question"], "file": f"query/paths/{name}.json"})
    # This is a vetted decision overlay from the same pinned Git commit.
    # It never adds proposed connections to the static Pyan3 call graph.
    storage = model.get("scheduler_storage_decision")
    if type(storage) is dict:
        if (storage.get("commit") != head
                or storage.get("repository") != model["repository"]
                or storage.get("runtime_verified") is not False
                or storage.get("execution_authorized") is not False):
            raise SnapshotInvalid("storage-options-evidence-invalid")
        out["query/paths/scheduler-state-options.json"] = storage
        path_index.append({
            "name": "scheduler-state-options",
            "question": storage["question"],
            "file": "query/paths/scheduler-state-options.json",
            "kind": "source-linked-design-comparison",
        })
    internals = model.get("scheduler_internals")
    if type(internals) is dict:
        if (internals.get("commit") != head
                or internals.get("repository") != model["repository"]
                or internals.get("runtime_verified") is not False
                or internals.get("execution_authorized") is not False
                or internals.get("cross_runner_claim_verified") is not False):
            raise SnapshotInvalid("scheduler-internals-evidence-invalid")
        # Each published transaction row must remain a non-authorizing
        # source observation; the map cannot silently assert real execution.
        transactions = internals.get("transaction_boundaries")
        sequence = internals.get("transaction_sequence_edges")
        if (type(transactions) is not list or type(sequence) is not list
                or any(type(t) is not dict
                       or t.get("runtime_verified") is not False
                       or t.get("execution_authorized") is not False
                       for t in transactions)
                or any(type(e) is not dict
                       or e.get("runtime_verified") is not False
                       or e.get("type") != "illustrative-conditional-sequence"
                       for e in sequence)):
            raise SnapshotInvalid("scheduler-transactions-evidence-invalid")
        out["query/paths/scheduler-internals.json"] = internals
        path_index.append({
            "name": "scheduler-internals",
            "question": "Which Scheduler objects, state fields, atomic transaction guards and recovery paths exist in source?",
            "file": "query/paths/scheduler-internals.json",
            "kind": "source-linked-scheduler-internals-and-transaction-ownership",
        })
    out["query/index.json"] = {
        "schema": QUERY_SCHEMA, "repository": model["repository"], "commit": head,
        "evidence_classes": model.get("evidence_classes", {}),
        "runtime_receipts": model.get("runtime_receipts", {"status": "not-connected"}),
        "symbol_index": "query/symbols.json", "workflows": "query/workflows.json",
        "reachability": "query/reachability.json",
        "workflow_observations": "query/workflow-observations.json",
        "paths": path_index,
        "files": [{"file": p, "shard": shard_name(p), "symbols": len(r)} for p, r in sorted(files.items())],
        "counts": {"nodes": len(model["nodes"]), "edges": len(model["edges"]),
                   "source_files": len(files)},
        "limitations": model.get("limitations", []),
    }
    return out


def _workflow_projection(model: dict, nodes: dict, outgoing: dict, incoming: dict) -> dict:
    head = model["head_sha"]
    flows = []
    for wf in sorted((n for n in model["nodes"] if n["kind"] == "workflow"), key=lambda n: n["id"]):
        jobs = []
        for rel in outgoing.get(wf["id"], []):
            if rel["type"] != "defines-job":
                continue
            job = nodes[rel["target"]]
            jobs.append({
                "id": job["id"], "key": job["label"], "name": job.get("display_name"),
                "line": job["line"], "url": job["url"],
                "guard": ({"expression": job["guard_expression"], "line": job.get("guard_line"),
                           "url": job.get("guard_url", job["url"])} if job.get("guard_expression") else None),
                "step_guards": job.get("step_guards", []),
                "needs": [r for r in incoming.get(job["id"], []) if r["type"] == "needs"],
                "conditioned_by": [r for r in incoming.get(job["id"], []) if r["type"] == "conditions"],
                "entrypoints": [r for r in outgoing.get(job["id"], []) if r["type"] == "declares-entrypoint"],
            })
        flows.append({"id": wf["id"], "file": wf["file"], "url": wf["url"],
                      "triggers": [dict(_relation_row(r), label=nodes[r["source"]]["label"])
                                   for r in incoming.get(wf["id"], []) if r["type"] == "triggers"],
                      "jobs": sorted(jobs, key=lambda j: j["line"] or 0)})
    return {"schema": QUERY_SCHEMA, "repository": model["repository"], "commit": head,
            "note": ("Declared triggers, jobs, needs and if-guards read from committed YAML. "
                     "Variable values are never read; a declared guard says nothing about its live value."),
            "workflows": flows}


def _relation_row(rel: dict) -> dict:
    return dict(rel)


def _shortest(start: set[str], goal: set[str], outgoing: dict) -> list[dict] | None:
    queue = deque((s, []) for s in sorted(start))
    seen = set(start)
    while queue:
        current, chain = queue.popleft()
        if current in goal and chain:
            return chain
        if len(chain) >= MAX_PATH_DEPTH:
            continue
        for rel in sorted(outgoing.get(current, []), key=lambda r: (r["target"], r["type"])):
            if rel["type"] not in TRAVERSABLE:
                continue
            if rel["target"] in goal:
                return chain + [rel]
            if rel["target"] not in seen:
                seen.add(rel["target"])
                queue.append((rel["target"], chain + [rel]))
    return None


def trace_path(model: dict, name: str, spec: dict, nodes: dict | None = None,
               outgoing: dict | None = None) -> dict:
    """Stage-to-stage source paths; a hop with no static path stays unknown."""
    head = model["head_sha"]
    nodes = nodes if nodes is not None else {n["id"]: n for n in model["nodes"]}
    if outgoing is None:
        outgoing = {}
        for edge in model["edges"]:
            outgoing.setdefault(edge["from"], []).append(_relation(edge, head))
    stages = []
    for label, seeds in spec["stages"]:
        present = [s for s in seeds if s in nodes]
        stages.append({"stage": label,
                       "symbols": [{k: nodes[s].get(k) for k in ("id", "kind", "url", "guard_expression", "guard_url",
                                                                  "step_guards") if nodes[s].get(k) is not None}
                                   for s in present],
                       "missing_from_graph": [s for s in seeds if s not in nodes],
                       "status": "found" if present else "not-in-graph"})
    hops = []
    for index in range(1, len(stages)):
        after = stages[index]
        goal = {s["id"] for s in after["symbols"]}
        chain, origin = None, stages[index - 1]
        # Nearest earlier stage first; an earlier stage may reach this one directly.
        for back in range(index - 1, -1, -1):
            start = {s["id"] for s in stages[back]["symbols"]}
            chain = _shortest(start, goal, outgoing) if start and goal else None
            if chain:
                origin = stages[back]
                break
        hops.append({"from_stage": origin["stage"], "to_stage": after["stage"],
                     "status": "source-path-found" if chain else "unknown",
                     "relationships": chain or [],
                     **({} if chain else {"meaning": (
                         "No static path within %d hops from any earlier stage in the approximate graph. "
                         "Unknown, not proof that no connection exists; check the source links of the "
                         "stages." % MAX_PATH_DEPTH)})})
    guards = sorted({(s["id"], s.get("guard_expression") or "") for st in stages for s in st["symbols"]
                     if s.get("guard_expression") or s.get("step_guards")})
    return {"schema": QUERY_SCHEMA, "repository": model["repository"], "commit": head,
            "path": name, "question": spec["question"],
            "evidence_class": live.SOURCE_DEFINED,
            "runtime_evidence": {"status": "not-connected",
                                 "meaning": ("Nothing here proves that Coder executed, received a lesson or contacted "
                                             "ModelGateway. See query/workflow-observations.json for what GitHub "
                                             "reported running.")},
            "stages": stages, "hops": hops,
            "execution_guards": [{"job": j, "expression": e} for j, e in guards],
            "summary": {"stages": len(stages),
                        "stages_missing": sum(s["status"] != "found" for s in stages),
                        "hops_found": sum(h["status"] == "source-path-found" for h in hops),
                        "hops_unknown": sum(h["status"] == "unknown" for h in hops)}}


def write_query(model: dict, output: Path) -> None:
    for rel, value in build_query(model).items():
        target = output / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_json(value), encoding="utf-8")


# -------------------------------------------------------------- runtime receipts

def _receipt_row(raw: object, repository: str) -> dict | None:
    """One receipt rebuilt from checked identifiers; links are constructed, never copied."""
    if type(raw) is not dict or raw.get("evidence_class") != live.RUNTIME_VERIFIED:
        return None
    ints = ("thread", "request_comment_id", "result_comment_id", "producer_run_id",
            "producer_run_attempt", "selected_lesson_count")
    times = ("request_created_at", "result_created_at", "verified_at")
    if (any(type(raw.get(k)) is not int or raw[k] < (0 if k == "selected_lesson_count" else 1) for k in ints)
            or any(not TIMESTAMP.fullmatch(str(raw.get(k))) for k in times)
            or raw.get("thread_kind") not in ("issue", "pr")
            or raw.get("operation") != "issue-start"
            or type(raw.get("lesson_source_read")) is not bool
            or not DIGEST.fullmatch(str(raw.get("result_sha256")))
            or not raw["request_created_at"] <= raw["result_created_at"] <= raw["verified_at"]
            or raw["selected_lesson_count"] > 100):
        return None
    thread_path = "pull" if raw["thread_kind"] == "pr" else "issues"
    proves = {path: list(stages) for path, stages in RECEIPT_STAGES.items()}
    if raw["lesson_source_read"]:
        proves[LESSON_SOURCE_STAGE[0]].append(LESSON_SOURCE_STAGE[1])
    row = {k: raw[k] for k in ints + times + ("thread_kind", "operation", "lesson_source_read", "result_sha256")}
    row.update({
        "evidence_class": live.RUNTIME_VERIFIED,
        "request_url": f"https://github.com/{repository}/{thread_path}/{raw['thread']}#issuecomment-{raw['request_comment_id']}",
        "result_url": f"https://github.com/{repository}/{thread_path}/{raw['thread']}#issuecomment-{raw['result_comment_id']}",
        "producer_run_url": f"https://github.com/{repository}/actions/runs/{raw['producer_run_id']}",
        "proves": proves,
    })
    return row


def receipts_projection(raw: object, *, repository: str, head: str) -> dict:
    """``query/runtime-receipts.json``: verified receipts only, newest first, bounded."""
    collected = raw if type(raw) is dict else {}
    rows, seen, dropped = [], set(), 0
    for item in collected.get("receipts") or []:
        row = _receipt_row(item, repository)
        if row is None:
            dropped += 1
        elif row["result_comment_id"] not in seen:
            seen.add(row["result_comment_id"])
            rows.append(row)
    rows.sort(key=lambda r: (r["result_created_at"], r["result_comment_id"]), reverse=True)
    status = str(collected.get("status")) if type(raw) is dict else "not-collected"
    refused = collected.get("refused") if type(collected.get("refused")) is dict else {}
    collection = {
        "status": status if status in ("collected", "unavailable") else "not-collected",
        "collected_at": collected.get("collected_at") if TIMESTAMP.fullmatch(str(collected.get("collected_at"))) else None,
        "refused": {k: v for k, v in sorted(refused.items())
                    if REFUSAL_CODE.fullmatch(str(k)) and type(v) is int and 0 < v <= 1000},
        "malformed_dropped": dropped,
    }
    if collection["status"] == "unavailable" and REFUSAL_CODE.fullmatch(str(collected.get("reason", "")).lower()):
        collection["reason"] = str(collected["reason"]).lower()
    return {
        "schema": QUERY_SCHEMA, "repository": repository, "commit": head,
        "evidence_class": live.RUNTIME_VERIFIED,
        "status": "connected" if rows else ("unavailable" if collection["status"] == "unavailable"
                                            else "no-receipts" if collection["status"] == "collected"
                                            else "not-collected"),
        "meaning": ("Each receipt is one owner CKR6 issue-start request whose result was proven posted by the "
                    "canonical agent-os-ckr6.yml run on main (run, execute job, run attestation and exact result "
                    "bytes). It proves only the stages in its 'proves' list. It never proves that Coder executed, "
                    "that a lesson reached a model, or that ModelGateway was contacted. Receipts are collected "
                    "within 24 hours of the result and carried forward from the published main snapshot."),
        "collection": collection,
        "receipts": rows[:MAX_RECEIPTS],
    }


def receipts_summary(projection: dict) -> dict:
    rows = projection["receipts"]
    proven: dict[str, list[str]] = {}
    for row in rows:
        for path, stages in row["proves"].items():
            proven.setdefault(path, [])
            proven[path] += [s for s in stages if s not in proven[path]]
    return {"status": projection["status"], "count": len(rows), "file": RECEIPTS_FILE,
            "latest_verified_at": max((r["verified_at"] for r in rows), default=None),
            "proven_stages": {k: v for k, v in sorted(proven.items())}}


def _path_runtime_evidence(name: str, stage_order: list[str], rows: list[dict]) -> dict:
    proving = [r for r in rows if r["proves"].get(name)]
    if not proving:
        return {"status": "not-connected",
                "meaning": ("No runtime receipt covers this path. Nothing here proves that Coder executed, received "
                            "a lesson or contacted ModelGateway. See query/workflow-observations.json for what "
                            "GitHub reported running.")}
    proven = {s for r in proving for s in r["proves"][name]}
    latest = proving[0]
    return {"status": "partial", "evidence_class": live.RUNTIME_VERIFIED, "receipts": len(proving),
            "proven_stages": [s for s in stage_order if s in proven],
            "not_proven_stages": [s for s in stage_order if s not in proven],
            "latest_receipt": {k: latest[k] for k in ("request_url", "result_url", "producer_run_url",
                                                      "verified_at")},
            "details": RECEIPTS_FILE,
            "meaning": ("Receipts prove only the stages listed as proven. Every other stage, including Coder "
                        "execution, lesson delivery to a model and ModelGateway, is unproven here.")}


def apply_receipts(bundle: Path, projection: dict) -> dict:
    """Write the receipts file and point the index and traced paths at it."""
    (bundle / RECEIPTS_FILE).write_text(_json(projection), encoding="utf-8")
    summary = receipts_summary(projection)
    index_path = bundle / "query/index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index["runtime_receipts"] = summary
        index_path.write_text(_json(index), encoding="utf-8")
    for name, spec in PATHS.items():
        target = bundle / f"query/paths/{name}.json"
        if target.exists():
            traced = json.loads(target.read_text(encoding="utf-8"))
            traced["runtime_evidence"] = _path_runtime_evidence(
                name, [label for label, _ in spec["stages"]], projection["receipts"])
            target.write_text(_json(traced), encoding="utf-8")
    return summary


# ----------------------------------------------------------------- observations

def _api_get(path: str, *, token: str | None = None, accept: str = "application/vnd.github+json",
             opener: Callable[..., Any] = urlopen, limit: int = MAX_FETCH_BYTES) -> bytes:
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agent-os-architecture"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with opener(Request(API + path, headers=headers), timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise SnapshotInvalid("github-response-too-large")
    return data


def _api_json(path: str, **kw: Any) -> Any:
    return json.loads(_api_get(path, **kw).decode("utf-8"))


def observe_workflows(model: dict, *, token: str | None, runs_per_workflow: int = 5,
                      opener: Callable[..., Any] = urlopen) -> dict:
    """What GitHub reports ran: run and job conclusions only, never logs."""
    repo = model["repository"]
    jobs_by_name = {}
    for node in model["nodes"]:
        if node["kind"] == "job":
            jobs_by_name.setdefault((node["file"], node.get("display_name") or node["label"]), node["id"])
            jobs_by_name.setdefault((node["file"], node["label"]), node["id"])
    flows = []
    for wf in sorted(n["file"] for n in model["nodes"] if n["kind"] == "workflow"):
        name = PurePosixPath(wf).name
        entry: dict[str, Any] = {"workflow": wf, "runs": []}
        try:
            runs = _api_json(f"/repos/{repo}/actions/workflows/{quote(name)}/runs?per_page={runs_per_workflow}",
                             token=token, opener=opener)
            for run in (runs.get("workflow_runs") or [])[:runs_per_workflow]:
                jobs = _api_json(f"/repos/{repo}/actions/runs/{int(run['id'])}/jobs?per_page=100",
                                 token=token, opener=opener)
                entry["runs"].append({
                    "evidence_class": live.WORKFLOW_OBSERVED,
                    "run_id": int(run["id"]), "url": f"https://github.com/{repo}/actions/runs/{int(run['id'])}",
                    "event": str(run.get("event"))[:40], "status": str(run.get("status"))[:20],
                    "conclusion": (str(run["conclusion"])[:20] if run.get("conclusion") else None),
                    "head_sha": run.get("head_sha") if SHA.fullmatch(str(run.get("head_sha"))) else None,
                    "created_at": str(run.get("created_at"))[:25],
                    "jobs": [{"name": str(j.get("name"))[:200],
                              "job": jobs_by_name.get((wf, str(j.get("name")))),
                              "status": str(j.get("status"))[:20],
                              "conclusion": (str(j["conclusion"])[:20] if j.get("conclusion") else None)}
                             for j in (jobs.get("jobs") or [])[:60]],
                })
            entry["status"] = "observed"
        except Exception as exc:  # unavailable is recorded, never treated as pass
            entry["status"] = "unavailable"
            entry["reason"] = type(exc).__name__
        flows.append(entry)
    return {"schema": QUERY_SCHEMA, "repository": repo, "commit": model["head_sha"],
            "evidence_class": live.WORKFLOW_OBSERVED,
            "observed_at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "meaning": ("GitHub reported these runs and job results. A successful or skipped job proves only "
                        "that GitHub ran or skipped it; it never proves that Coder executed, received a lesson "
                        "or contacted ModelGateway."),
            "workflows": flows}


# --------------------------------------------------------------------- manifest

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _bundle_files(bundle: Path) -> list[str]:
    rows = []
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink():
            raise SnapshotInvalid("snapshot-symlink")
        if path.is_file():
            rel = path.relative_to(bundle).as_posix()
            if rel not in ("manifest.json", "status.json") and not rel.startswith("_pyan3/"):
                rows.append(rel)
    return rows


def render_readme(manifest: dict) -> str:
    branch = manifest["channel_branch"]
    base = f"https://raw.githubusercontent.com/{manifest['repository']}/{branch}"
    return f"""# Agent OS architecture snapshot ({manifest['channel']})

Generated, read-only data. Do not edit by hand; the workflow
`.github/workflows/agent-os-architecture-live.yml` replaces it.

- Source commit: `{manifest['source_commit']}` ({manifest['source_ref']})
- Generated: {manifest['generated_at']}

## Retrieval contract

1. Read `manifest.json` first. `source_commit` is the exact commit the graph describes.
2. Check freshness: the snapshot is current only when `source_commit` equals the
   current commit of `main` (`GET {API}/repos/{manifest['repository']}/commits/main`)
   and `generated_at` is less than {manifest['freshness']['max_age_hours']} hours old.
   Otherwise say it is stale and name both commits. `status.json` reports the last
   publication attempt, including failures that left this snapshot in place.
3. For a consistent read, pin every later fetch to the commit of this branch you read
   the manifest from, and compare each file's sha256 with `manifest.json`.
4. Start from `query/index.json`. Do not download `graph.json` for a single question.
   - Find a symbol: `query/symbols.json` (short name -> id and shard file).
   - Its callers, callees, parameters and fields: `query/files/<path with / as __>.json`.
   - Workflows, triggers, jobs, `needs` and `if` guards: `query/workflows.json`.
   - Scoped incoming-reference candidates: `query/reachability.json`; this is not
     proof of dead code, a deployment trace or permission to delete functions.
   - Traced paths (admission, issue to task, lesson delivery, CI to PR, publishing):
     `query/paths/*.json`. A hop marked `unknown` has no static path; never fill it in.
   - What GitHub reported running: `query/workflow-observations.json`.
   - Verified run receipts (CKR6 requests proven answered by the canonical producer run):
     `query/runtime-receipts.json`. Each traced path's `runtime_evidence` names only
     the stages a receipt proves.
5. Every relationship names its source, target, type, evidence class, commit and a
   permalink. Follow the permalink before relying on it.

## Evidence classes

- `source-defined`: present in committed code or workflow YAML. Pyan3 call edges are approximate.
- `workflow-observed`: GitHub reported that a run or job executed or was skipped.
- `runtime-verified`: an owner CKR6 request proven answered by the canonical producer run.
  Only in `query/runtime-receipts.json` and each path's `runtime_evidence`; never on a graph edge.
  Receipts: {manifest['runtime_receipts']['status']} ({manifest['runtime_receipts']['count']}).

A green check is never proof that Coder executed, received a lesson or contacted ModelGateway,
and no receipt proves a stage it does not name.

Raw base URL: {base}/
"""


def finalize(bundle: Path, *, source_ref: str, channel: str, pull_request: int | None = None,
             likec4_version: str | None = None, observations: dict | None = None,
             run: dict | None = None, now: datetime | None = None, receipts: dict | None = None) -> dict:
    """Write README and manifest last; the manifest seals every other file.

    ``receipts`` is the collector's output, treated as data: only checked
    identifiers survive, and links are rebuilt from them.
    """
    graph = json.loads((bundle / "graph.json").read_text(encoding="utf-8"))
    head = graph.get("head_sha", "")
    if not SHA.fullmatch(head):
        raise SnapshotInvalid("graph-head-invalid")
    if channel not in ("main", "preview"):
        raise SnapshotInvalid("channel-invalid")
    if observations is not None:
        (bundle / "query/workflow-observations.json").write_text(_json(observations), encoding="utf-8")
    elif not (bundle / "query/workflow-observations.json").exists():
        (bundle / "query/workflow-observations.json").write_text(_json({
            "schema": QUERY_SCHEMA, "repository": graph["repository"], "commit": head,
            "evidence_class": live.WORKFLOW_OBSERVED, "status": "not-collected", "workflows": []}),
            encoding="utf-8")
    summary = apply_receipts(bundle, receipts_projection(receipts, repository=graph["repository"], head=head))
    manifest = {
        "schema": SNAPSHOT_SCHEMA, "repository": graph["repository"],
        "source_commit": head, "source_ref": source_ref, "source_pull_request": pull_request,
        "channel": channel, "channel_branch": MAIN_BRANCH if channel == "main" else PREVIEW_BRANCH,
        "generated_at": (now or _now()).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "producer": run or {"local": True},
        "graph_schema": graph.get("schema"), "complete": True,
        "likec4": {"validated": bool(likec4_version), "compiler": f"likec4@{likec4_version}" if likec4_version else None},
        "evidence_classes": graph.get("evidence_classes", {}),
        "runtime_receipts": summary,
        "freshness": {"current_when": "source_commit equals the current commit of refs/heads/main",
                      "check": f"GET {API}/repos/{graph['repository']}/commits/main",
                      "max_age_hours": MAX_AGE_HOURS},
        "entrypoints": {"start": "query/index.json", "readme": "README.md", "graph": "graph.json",
                        "likec4": "architecture.c4", "explorer": "index.html"},
    }
    (bundle / "README.md").write_text(render_readme(manifest), encoding="utf-8")
    manifest["files"] = {rel: {"sha256": _digest((bundle / rel).read_bytes()),
                               "bytes": (bundle / rel).stat().st_size} for rel in _bundle_files(bundle)}
    (bundle / "manifest.json").write_text(_json(manifest), encoding="utf-8")
    return manifest


def leak_findings(text: str) -> list[str]:
    return sorted({p.pattern for p in LEAK_PATTERNS if p.search(text)})


def verify(bundle: Path, *, expected_commit: str | None = None, require_likec4: bool = False,
           now: datetime | None = None, max_age_hours: int | None = None) -> dict:
    """Refuse a corrupted, truncated, mismatched, stale or leaking snapshot."""
    try:
        manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SnapshotInvalid("manifest-unreadable") from None
    if (type(manifest) is not dict or manifest.get("schema") != SNAPSHOT_SCHEMA
            or manifest.get("complete") is not True or manifest.get("repository") != REPO
            or not SHA.fullmatch(str(manifest.get("source_commit")))
            or type(manifest.get("files")) is not dict):
        raise SnapshotInvalid("manifest-invalid")
    head = manifest["source_commit"]
    if expected_commit is not None and head != expected_commit:
        raise SnapshotInvalid("snapshot-commit-mismatch")
    listed = set(manifest["files"])
    present = set(_bundle_files(bundle))
    required = {"graph.json", "architecture.c4", "index.html", "README.md", "query/index.json",
                "query/symbols.json", "query/workflows.json", "query/reachability.json",
                "query/workflow-observations.json",
                RECEIPTS_FILE}
    if not required <= listed or listed != present:
        raise SnapshotInvalid("snapshot-files-incomplete")
    for rel, meta in manifest["files"].items():
        live.safe_path(rel)
        data = (bundle / rel).read_bytes()
        if _digest(data) != meta.get("sha256") or len(data) != meta.get("bytes"):
            raise SnapshotInvalid("snapshot-file-corrupted")
        text = data.decode("utf-8")
        if leak_findings(text):
            raise SnapshotInvalid("snapshot-secret-pattern")
        if rel.endswith(".json"):
            value = json.loads(text)
            committed = value.get("head_sha", value.get("commit")) if type(value) is dict else None
            if committed != head:
                raise SnapshotInvalid("snapshot-file-commit-mismatch")
    receipts = json.loads((bundle / RECEIPTS_FILE).read_text(encoding="utf-8"))
    if (type(receipts) is not dict or receipts.get("evidence_class") != live.RUNTIME_VERIFIED
            or type(receipts.get("receipts")) is not list
            or [_receipt_row(r, REPO) for r in receipts["receipts"]] != receipts["receipts"]
            or manifest.get("runtime_receipts", {}).get("count") != len(receipts["receipts"])):
        raise SnapshotInvalid("runtime-receipts-invalid")
    graph = json.loads((bundle / "graph.json").read_text(encoding="utf-8"))
    from scripts import agent_os_architecture_reachability as reachability
    if json.loads((bundle / "query/reachability.json").read_text(encoding="utf-8")) != reachability.analyze(graph):
        raise SnapshotInvalid("reachability-projection-invalid")
    if graph.get("schema") != live.SCHEMA or any(
            e.get("evidence_class") != live.SOURCE_DEFINED for e in graph.get("edges", [])):
        raise SnapshotInvalid("graph-evidence-invalid")
    if require_likec4 and manifest.get("likec4", {}).get("validated") is not True:
        raise SnapshotInvalid("likec4-not-validated")
    if max_age_hours is not None:
        generated = datetime.strptime(manifest["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if (now or _now()) - generated > timedelta(hours=max_age_hours):
            raise SnapshotInvalid("snapshot-stale-age")
    return manifest


def freshness(manifest: dict, main_commit: str | None, *, now: datetime | None = None,
              last_attempt: dict | None = None) -> dict:
    """current only when the snapshot describes main HEAD and is recent enough."""
    if last_attempt and last_attempt.get("result") != "published" and \
            last_attempt.get("attempted_commit") != manifest.get("source_commit"):
        return {"status": "stale", "reason": "last-publication-" + str(last_attempt.get("result"))[:40],
                "snapshot_commit": manifest.get("source_commit"),
                "attempted_commit": last_attempt.get("attempted_commit")}
    if not main_commit or not SHA.fullmatch(main_commit):
        return {"status": "unknown", "reason": "main-commit-unavailable"}
    generated = datetime.strptime(manifest["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    age = (now or _now()) - generated
    if manifest["source_commit"] != main_commit:
        return {"status": "stale", "reason": "source-commit-is-not-main-head",
                "snapshot_commit": manifest["source_commit"], "main_commit": main_commit}
    if age > timedelta(hours=manifest.get("freshness", {}).get("max_age_hours", MAX_AGE_HOURS)):
        return {"status": "stale", "reason": "snapshot-too-old", "main_commit": main_commit}
    return {"status": "current", "main_commit": main_commit}


# ---------------------------------------------------------------- GitHub reads

class PublishedSnapshot:
    """Read a published snapshot pinned to one branch commit, digest-checked."""

    def __init__(self, branch: str, *, token: str | None = None, repo: str = REPO,
                 opener: Callable[..., Any] = urlopen) -> None:
        if branch not in BRANCHES or repo != REPO:
            raise SnapshotInvalid("snapshot-branch-invalid")
        self.repo, self.token, self.opener = repo, token, opener
        ref = _api_json(f"/repos/{repo}/branches/{branch}", token=token, opener=opener)
        commit = ref.get("commit", {}).get("sha") if type(ref) is dict else None
        if not SHA.fullmatch(str(commit)):
            raise SnapshotInvalid("snapshot-branch-unavailable")
        self.branch, self.commit = branch, commit
        self.manifest = json.loads(self._raw("manifest.json"))
        if self.manifest.get("schema") != SNAPSHOT_SCHEMA or self.manifest.get("complete") is not True:
            raise SnapshotInvalid("manifest-invalid")

    def _raw(self, rel: str) -> bytes:
        live.safe_path(rel)
        return _api_get(f"/repos/{self.repo}/contents/{quote(rel)}?ref={self.commit}", token=self.token,
                        accept="application/vnd.github.raw", opener=self.opener)

    def read(self, rel: str) -> Any:
        meta = self.manifest.get("files", {}).get(rel)
        if type(meta) is not dict:
            raise SnapshotInvalid("snapshot-file-unlisted")
        data = self._raw(rel)
        if _digest(data) != meta.get("sha256"):
            raise SnapshotInvalid("snapshot-file-corrupted")
        return json.loads(data.decode("utf-8")) if rel.endswith(".json") else data.decode("utf-8")

    def last_attempt(self) -> dict | None:
        """Unsealed report of the latest publication attempt, if any."""
        try:
            value = json.loads(self._raw("status.json"))
        except Exception:
            return None
        attempt = value.get("last_attempt") if type(value) is dict and value.get("schema") == STATUS_SCHEMA else None
        return attempt if type(attempt) is dict else None

    def main_commit(self) -> str | None:
        try:
            value = _api_json(f"/repos/{self.repo}/commits/main", token=self.token, opener=self.opener)
            return value.get("sha") if type(value) is dict else None
        except Exception:
            return None


def readback(branch: str, *, expected_commit: str | None, token: str | None,
             opener: Callable[..., Any] = urlopen) -> dict:
    """End-to-end check through the GitHub API, as a connector would read it."""
    snap = PublishedSnapshot(branch, token=token, opener=opener)
    if expected_commit and snap.manifest["source_commit"] != expected_commit:
        raise SnapshotInvalid("published-commit-mismatch")
    index = snap.read("query/index.json")
    first = index["files"][0]["shard"] if index.get("files") else None
    checked = ["manifest.json", "query/index.json"]
    for rel in ("query/symbols.json", "query/workflows.json", "query/paths/ckr6-admission.json",
                RECEIPTS_FILE) + ((first,) if first else ()):
        value = snap.read(rel)
        if value.get("commit") != snap.manifest["source_commit"]:
            raise SnapshotInvalid("published-file-commit-mismatch")
        checked.append(rel)
    return {"status": "ok", "branch": branch, "branch_commit": snap.commit,
            "channel": snap.manifest.get("channel"),
            "source_commit": snap.manifest["source_commit"], "files_checked": checked,
            "freshness": freshness(snap.manifest, snap.main_commit(), last_attempt=snap.last_attempt())}


# ------------------------------------------------------- CKR6 admission context

def _request_hints(body: str) -> tuple[list[str], list[str]]:
    """Target paths and capability keywords from an owner CKR6 request; nothing else."""
    if not body.startswith("/agent-os ckr6 "):
        return [], []
    payload = json.loads(body[len("/agent-os ckr6 "):].strip()[:65_536])
    if type(payload) is not dict:
        return [], []
    paths = [p for p in payload.get("target_path_hints") or [] if type(p) is str][:20]
    words = [w for w in payload.get("capability_keywords") or [] if type(w) is str][:20]
    safe = []
    for p in paths:
        try:
            safe.append(live.safe_path(p.strip()))
        except ValueError:
            continue
    return safe, [w[:80] for w in words]


def admission_context(receipt: dict, *, branch: str = MAIN_BRANCH, expected_main: str | None,
                      token: str | None, opener: Callable[..., Any] = urlopen,
                      now: datetime | None = None) -> dict:
    """Advisory reuse brief for an admitted task. Never changes admission."""
    base = {"schema": CONTEXT_SCHEMA, "advisory_only": True, "admission_changed": False,
            "grants": "none",
            "instruction": ("Before writing new code, check these existing Agent OS components and reuse or "
                            "extend them. This brief grants no authority and is not lesson guidance.")}
    if type(receipt) is not dict or receipt.get("admitted") is not True:
        return {**base, "status": "not-applicable", "reason": "receipt-not-admitted"}
    pr, head, request = receipt.get("pr_number"), receipt.get("head_sha"), receipt.get("request_comment_id")
    if type(pr) is not int or not SHA.fullmatch(str(head)) or type(request) is not int:
        return {**base, "status": "unavailable", "reason": "receipt-fields-invalid"}
    task = {"pr_number": pr, "head_sha": head, "request_comment_id": request}
    try:
        snap = PublishedSnapshot(branch, token=token, opener=opener)
        index = snap.read("query/index.json")
        comment = _api_json(f"/repos/{REPO}/issues/comments/{request}", token=token, opener=opener)
        targets, keywords = _request_hints(str(comment.get("body") or ""))
        changed = [f.get("filename") for f in _api_json(f"/repos/{REPO}/pulls/{pr}/files?per_page=100",
                                                         token=token, opener=opener) if type(f) is dict]
        changed = [c for c in changed if type(c) is str][:100]
    except Exception as exc:
        return {**base, "status": "unavailable", "reason": type(exc).__name__ if not isinstance(
            exc, SnapshotInvalid) else str(exc), "task": task}
    fresh = freshness(snap.manifest, expected_main, now=now, last_attempt=snap.last_attempt())
    wanted = targets + [c for c in changed if c not in targets]
    shards = {row["file"]: row["shard"] for row in index.get("files", [])}
    matched_files = []
    for path in wanted:
        for file in sorted(shards):
            if (file == path or file.startswith(path.rstrip("/") + "/")) and file not in matched_files:
                matched_files.append(file)
    candidates: list[dict] = []
    for file in matched_files[:MAX_CONTEXT_MODULES]:
        for sym in snap.read(shards[file]).get("symbols", []):
            if len(candidates) >= MAX_CONTEXT_SYMBOLS:
                break
            candidates.append({"id": sym["id"], "kind": sym["kind"], "url": sym["url"], "reason": "target-file",
                               "called_by": len(sym["incoming"]) + sym["incoming_not_shown"],
                               "calls": len(sym["outgoing"]) + sym["outgoing_not_shown"]})
    tokens = sorted({t for w in keywords for t in re.findall(r"[a-z0-9]{4,}", w.lower())})
    if tokens and len(candidates) < MAX_CONTEXT_SYMBOLS:
        names = snap.read("query/symbols.json").get("symbols", {})
        for name in sorted(names):
            if any(t in name.lower() for t in tokens):
                for ident, shard, kind in names[name]:
                    if len(candidates) >= MAX_CONTEXT_SYMBOLS:
                        break
                    if all(c["id"] != ident for c in candidates):
                        candidates.append({"id": ident, "kind": kind, "shard": shard, "reason": "keyword-match"})
    status = "available" if fresh.get("status") == "current" else "stale" if fresh.get("status") == "stale" else "available-unverified-freshness"
    return {**base, "status": status, "task": task,
            "snapshot": {"branch": branch, "branch_commit": snap.commit,
                         "source_commit": snap.manifest["source_commit"],
                         "generated_at": snap.manifest["generated_at"], "freshness": fresh},
            "inputs": {"target_paths": targets, "keywords": keywords, "changed_files": len(changed)},
            "reuse_candidates": candidates,
            "traced_paths": [p["file"] for p in index.get("paths", [])],
            "evidence_class": live.SOURCE_DEFINED}


def check_context(path: Path) -> dict:
    """Validate a context file before work; malformed or authorizing input is refused."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise SnapshotInvalid("context-unreadable")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (type(value) is not dict or value.get("schema") != CONTEXT_SCHEMA or value.get("advisory_only") is not True
            or value.get("admission_changed") is not False or value.get("grants") != "none"):
        raise SnapshotInvalid("context-invalid")
    return value


def _run_from_env() -> dict | None:
    run_id, attempt = os.environ.get("GITHUB_RUN_ID"), os.environ.get("GITHUB_RUN_ATTEMPT")
    if not (run_id and run_id.isdigit()):
        return None
    return {"workflow": ".github/workflows/agent-os-architecture-live.yml", "run_id": int(run_id),
            "run_attempt": int(attempt) if attempt and attempt.isdigit() else None,
            "run_url": f"https://github.com/{REPO}/actions/runs/{int(run_id)}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    fin = sub.add_parser("finalize")
    fin.add_argument("--bundle", type=Path, required=True)
    fin.add_argument("--source-ref", required=True)
    fin.add_argument("--channel", choices=("main", "preview"), required=True)
    fin.add_argument("--pull-request", type=int)
    fin.add_argument("--likec4-version")
    fin.add_argument("--observe", action="store_true")
    fin.add_argument("--receipts", type=Path, help="collector output from scripts.agent_os_architecture_receipts")
    ver = sub.add_parser("verify")
    ver.add_argument("--bundle", type=Path, required=True)
    ver.add_argument("--expected-commit")
    ver.add_argument("--require-likec4", action="store_true")
    rb = sub.add_parser("readback")
    rb.add_argument("--branch", choices=BRANCHES, required=True)
    rb.add_argument("--expected-commit")
    ac = sub.add_parser("admission-context")
    ac.add_argument("--receipt", type=Path, required=True)
    ac.add_argument("--expected-main")
    ac.add_argument("--branch", choices=BRANCHES, default=MAIN_BRANCH)
    ac.add_argument("--output", type=Path, required=True)
    cc = sub.add_parser("check-context")
    cc.add_argument("--context", type=Path, required=True)
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN") or None
    try:
        if args.command == "finalize":
            graph = json.loads((args.bundle / "graph.json").read_text(encoding="utf-8"))
            observations = observe_workflows(graph, token=token) if args.observe else None
            receipts = None
            if args.receipts is not None:
                try:
                    receipts = json.loads(args.receipts.read_text(encoding="utf-8")[:2_000_000])
                except (OSError, ValueError):
                    receipts = {"status": "unavailable", "reason": "receipts-unreadable"}
            result = finalize(args.bundle, source_ref=args.source_ref, channel=args.channel,
                              pull_request=args.pull_request, likec4_version=args.likec4_version,
                              observations=observations, run=_run_from_env(), receipts=receipts)
            out = {"status": "ok", "source_commit": result["source_commit"], "files": len(result["files"])}
        elif args.command == "verify":
            result = verify(args.bundle, expected_commit=args.expected_commit, require_likec4=args.require_likec4)
            out = {"status": "ok", "source_commit": result["source_commit"], "files": len(result["files"])}
        elif args.command == "readback":
            out = readback(args.branch, expected_commit=args.expected_commit, token=token)
        elif args.command == "admission-context":
            try:
                receipt = json.loads(args.receipt.read_text(encoding="utf-8")[:1_000_000])
            except (OSError, ValueError):
                receipt = None
            context = admission_context(receipt, branch=args.branch, expected_main=args.expected_main, token=token)
            args.output.write_text(_json(context), encoding="utf-8")
            out = {"status": context["status"], "candidates": len(context.get("reuse_candidates", []))}
        else:
            value = check_context(args.context)
            out = {"status": value["status"], "candidates": len(value.get("reuse_candidates", [])),
                   "snapshot": value.get("snapshot", {}).get("source_commit")}
    except (SnapshotInvalid, ValueError, OSError, KeyError) as exc:
        code = str(exc) if isinstance(exc, SnapshotInvalid) else type(exc).__name__
        print(f"architecture-snapshot-blocked:{code}", file=sys.stderr)
        return 1
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
