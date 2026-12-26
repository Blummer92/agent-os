"""Read-only, scope-aware production-reference candidates for linked architecture.

This is a projection of the existing Pyan3-backed source graph, NOT a second
scanner, an entrypoint registry, an execution observer, or a dead-code detector.
A missing link never authorizes code deletion or a new runtime connection.
"""
from __future__ import annotations

from collections import Counter, deque
from hashlib import sha256

SCHEMA = "agent-os-architecture-reachability/v1"
CALLABLE_KINDS = frozenset({"function", "method", "class"})
STATIC_EDGE = "static-use"
ENTRY_EDGE = "declares-entrypoint"

# Ordering influences the bounded LikeC4 drill-down, never the analysis.
REVIEW_PRIORITIES = (
    "TrustedCoderHost.spawn_worker",
    "ModelGateway.dispatch",
    "GovernedCodingWorkerTaskAdapter.execute_claimed",
    "bind_ci_repair_runner",
    "publish_scoped_result",
    "AssignmentConnection.publish",
    "Ckr6AutonomyService.receive_webhook",
    "TrustedCoderHost.on_ci_run_completed",
    "ModelGateway.invoke_stream",
    "ProtectedClaudeCodingWorkerHost.reconcile",
)


def analyze(model: dict) -> dict:
    """Project evidence from the exact passed graph, with no filesystem reads."""
    node_by_id = {n["id"]: n for n in model["nodes"]}
    if len(node_by_id) != len(model["nodes"]):
        raise ValueError("reachability-duplicate-symbol")

    adjacency: dict[str, set[str]] = {}
    # Callers outside the focused projection still count as references.
    referenced: set[str] = set(model.get("referenced_outside_scope", ()))
    roots: set[str] = set()
    entrypoint_edges: list[dict] = []
    for edge in model["edges"]:
        start, end = edge["from"], edge["to"]
        if start not in node_by_id or end not in node_by_id:
            continue  # A partial source graph cannot establish the omitted end.
        if edge["type"] == STATIC_EDGE and edge.get("evidence_class") == "source-defined":
            referenced.add(end)
            adjacency.setdefault(start, set()).add(end)
        elif (edge["type"] == ENTRY_EDGE and edge.get("evidence_class") == "source-defined"
              and node_by_id[start]["kind"] == "job"):
            referenced.add(end)
            roots.add(end)
            entrypoint_edges.append(edge)

    visited = set(roots)
    queue = deque(sorted(roots))
    while queue:
        for target in sorted(adjacency.get(queue.popleft(), ())):
            if target not in visited:
                visited.add(target)
                queue.append(target)

    symbols = [n for n in model["nodes"] if n["kind"] in CALLABLE_KINDS]
    candidates = []
    for n in sorted(symbols, key=lambda row: (row.get("file", ""), row["id"])):
        if n["id"] in referenced:
            continue
        name = n["id"].rsplit(".", 1)[-1]
        protocol_hint = name.startswith("__") and name.endswith("__")
        candidates.append({
            "symbol": n["id"], "kind": n["kind"], "file": n["file"],
            "line": n.get("line"), "source_url": n["url"],
            "classification": "no-incoming-reference-within-snapshot-scope",
            "possible_implicit_protocol": protocol_hint,
            "production_dead_code_verified": False,
            "safe_to_delete": False,
        })

    kinds = Counter(n["kind"] for n in candidates)
    entrypoints = [
        {"job": e["from"], "symbol": e["to"], "source_url": e["url"]}
        for e in sorted(entrypoint_edges, key=lambda e: (e["from"], e["to"]))
    ]
    return {
        "schema": SCHEMA,
        "repository": model.get("repository", "unknown"),
        "commit": model["head_sha"],
        "scope": model.get("scope", "unknown"),
        "evidence_class": "source-defined",
        "status": "advisory-only-no-deletion-authority",
        "counts": {
            "symbols_in_scope": len(symbols),
            "workflow_declared_entrypoints": len(roots),
            "workflow_declared_entrypoint_edges": len(entrypoint_edges),
            "statically_reachable_from_workflow_entrypoints": sum(n["id"] in visited for n in symbols),
            "no_incoming_reference_candidates": len(candidates),
            "candidate_kinds": {kind: kinds[kind] for kind in sorted(kinds)},
        },
        "workflow_entrypoints": entrypoints,
        "candidates": candidates,
        "limitations": [
            "No incoming edge means no edge in the scanned source, not absence of production callers.",
            "Pyan3 static-use links are approximate and may be name matches rather than executable calls.",
            "Only workflow commands explicitly mapped to Python symbols are used as declared roots.",
            "CLI entrypoints, imports, dynamic dispatch, protocols, plugins, owner-installed bindings and external consumers may be outside scope.",
            "A static route does not prove deployment, an authorized host run, provider delivery or a live receipt.",
            "Candidate records do not prove dead code and must not authorize deletion or production wiring changes.",
        ],
    }


def review_subset(report: dict, *, limit: int = 16) -> list[dict]:
    """Select a readable, deterministic candidate-only LikeC4 drill-down."""
    if type(limit) is not int or not 1 <= limit <= 24:
        raise ValueError("reachability-view-limit-invalid")

    def priority(candidate: dict) -> tuple[int, str]:
        symbol = candidate["symbol"]
        index = next((i for i, name in enumerate(REVIEW_PRIORITIES) if symbol.endswith(name)),
                     len(REVIEW_PRIORITIES))
        return index, symbol

    return sorted(report["candidates"], key=priority)[:limit]


def render_likec4(report: dict, *, limit: int = 16) -> tuple[list[str], list[str]]:
    """Add one non-authorizing view to the existing generated LikeC4 model."""
    rows = review_subset(report, limit=limit)
    declarations: list[str] = []
    shown: list[str] = []
    for row in rows:
        identifier = "unref_" + sha256(row["symbol"].encode("utf-8")).hexdigest()[:16]
        shown.append(identifier)
        label = row["symbol"].split(".")[-1]
        declarations.extend([
            f'  {identifier} = code "{label}" {{',
            "    #candidate",
            '    description "NO SCOPED INCOMING REFERENCE; dynamic or external caller UNKNOWN; not deletion proof."',
            f'    link {row["source_url"]} "Pinned source"',
            "  }",
        ])
    return declarations, shown


def render_view(shown: list[str]) -> list[str]:
    if not shown:
        return []
    return [
        "  view unreferenced_candidates {",
        '    title "No incoming scoped references - investigation only"',
        *[f"    include {identifier}" for identifier in shown],
        "    autoLayout TopBottom",
        "  }",
    ]
