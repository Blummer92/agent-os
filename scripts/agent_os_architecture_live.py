"""Read-only, evidence-linked CKR6 architecture explorer.

Reuses scripts.pyan3_advisory's pinned raw graph; does not rerun a new
call-graph engine or infer runtime execution from static source. All source
links are anchored to a verified local Git commit. GitHub run states are
resolved separately, in the browser, from the public Actions API.
"""
from __future__ import annotations

import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from urllib.parse import quote

SCHEMA = "agent-os-linked-architecture/v1"
REPO = "Blummer92/agent-os"
HEAD = re.compile(r"[0-9a-f]{40}\Z")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
WORKFLOWS = (
    ".github/workflows/agent-os-ckr6.yml",
    ".github/workflows/agent-os-ckr6-prewrite.yml",
    ".github/workflows/agent-os-governed-invocation.yml",
    ".github/workflows/agent-os-ckr6-mutation-gate.yml",
    ".github/workflows/agent-os-ckr6-hosted-refresh.yml",
    ".github/workflows/agent-os-ckr6-autonomous-producer.yml",
)
MAX_GRAPH_BYTES = 12_000_000
MAX_SOURCE_BYTES = 1_000_000
MAX_NODES = 12_000
MAX_EDGES = 24_000
MAX_VARIABLES = 8_000
MAX_WORKFLOW_JOBS = 160
MAX_VIEW_NODES = 140
MAX_VISIBLE_PER_VIEW = 28
FOCUS = ("ckr6", "coding_knowledge", "lesson_retrieval", "coding_worker", "lesson_activation",
         "ckr_guidance", "lesson", "issue_start", "scheduler",
         "governed_resume_codespaces", "codespaces_first_route",
         "governed_resume_entrypoint", "production_governed_resume_factory")
MAX_STEP_GUARDS = 60
# Every relationship carries one of three evidence classes. Only committed
# source is read here, so this generator can only ever emit the first one.
SOURCE_DEFINED = "source-defined"
WORKFLOW_OBSERVED = "workflow-observed"
RUNTIME_VERIFIED = "runtime-verified"


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(root), "--no-pager", *args],
        timeout=20, stderr=subprocess.DEVNULL,
    )


def git_head(root: Path) -> str:
    head = _git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
    if not HEAD.fullmatch(head):
        raise ValueError("invalid-source-sha")
    return head


def safe_path(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 300 or "\\" in value:
        raise ValueError("unsafe-source-path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("unsafe-source-path")
    return value


def committed_source(root: Path, head: str, path: str) -> str:
    path = safe_path(path)
    data = _git(root, "show", f"{head}:{path}")
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("source-too-large")
    return data.decode("utf-8")


def permalink(repo: str, head: str, path: str, line: int | None = None) -> str:
    path = safe_path(path)
    url = f"https://github.com/{repo}/blob/{head}/{quote(path, safe='/')}"
    return url + (f"#L{line}" if type(line) is int and line > 0 else "")


def _node(identifier: str, kind: str, path: str, line: int | None, repo: str, head: str) -> dict:
    return {
        "id": identifier, "label": identifier.rsplit(".", 1)[-1], "kind": kind,
        "file": path, "line": line,
        "url": permalink(repo, head, path, line), "evidence": "source-defined",
    }


def _graph(path: Path, head: str) -> tuple[list[dict], list[dict]]:
    if not path.is_file() or path.stat().st_size > MAX_GRAPH_BYTES:
        raise ValueError("pyan-graph-unavailable-or-oversized")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if (type(raw) is not dict or raw.get("status") != "ok"
            or raw.get("head_sha") != head or raw.get("nodes_truncated") is not False
            or raw.get("edges_truncated") is not False):
        raise ValueError("pyan-graph-incomplete-or-mismatched-head")
    nodes, edges = raw.get("nodes"), raw.get("edges")
    if (type(nodes) is not list or type(edges) is not list
            or len(nodes) > MAX_NODES or len(edges) > MAX_EDGES
            or raw.get("node_count") != len(nodes) or raw.get("edge_count") != len(edges)):
        raise ValueError("pyan-graph-counts-untrusted")
    for n in nodes:
        if (type(n) is not dict or type(n.get("id")) is not str or not n["id"]
                or type(n.get("file")) is not str
                or n.get("kind") not in ("module", "class", "function", "method", "staticmethod", "classmethod")
                or type(n.get("line")) not in (int, type(None))):
            raise ValueError("pyan-node-invalid")
        safe_path(n["file"])
    for e in edges:
        if (type(e) is not dict or e.get("type") != "uses"
                or type(e.get("from")) is not str or type(e.get("to")) is not str):
            raise ValueError("pyan-edge-invalid")
    return nodes, edges


def _find_ast_symbol(tree: ast.Module, name: str, lineno: int | None) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    if lineno is None:
        return None
    found = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name == name and n.lineno == lineno]
    return found[0] if len(found) == 1 else None


def _variables(symbols: dict[str, dict], root: Path, head: str, repo: str) -> tuple[dict[str, dict], list[dict]]:
    """Discover parameter names and self fields; never emit defaults or values."""
    asts: dict[str, ast.Module] = {}
    added: dict[str, dict] = {}
    rels: list[dict] = []
    found: dict[str, ast.AST] = {}
    for identifier, symbol in list(symbols.items()):
        if symbol["kind"] not in ("function", "method", "staticmethod", "classmethod"):
            continue
        path = symbol["file"]
        if path not in asts:
            asts[path] = ast.parse(committed_source(root, head, path), filename=path)
        node = _find_ast_symbol(asts[path], symbol["label"], symbol["line"])
        if node is None:
            continue  # disagreement is unobserved, never invented
        found[identifier] = node
        args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        if node.args.vararg:
            args.append(node.args.vararg)
        if node.args.kwarg:
            args.append(node.args.kwarg)
        for arg in args:
            if arg.arg in ("self", "cls"):
                continue
            nid = f"{identifier}::param::{arg.arg}"
            if len(added) >= MAX_VARIABLES:
                raise ValueError("variable-cap-exceeded")
            if nid not in added:
                added[nid] = _node(nid, "parameter", path, arg.lineno, repo, head)
                added[nid]["label"] = arg.arg
                rels.append({"from": identifier, "to": nid, "type": "declares-parameter", "evidence": "ast-definition"})
        # Capture fields declared by a __init__ method (no assigned values).
        if symbol["label"] != "__init__":
            continue
        owner = identifier.rsplit(".", 1)[0]
        if owner not in symbols or symbols[owner]["kind"] != "class":
            continue
        for item in ast.walk(node):
            targets = item.targets if isinstance(item, ast.Assign) else ([item.target] if isinstance(item, ast.AnnAssign) else [])
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                    nid = f"{owner}::field::{target.attr}"
                    if nid in added:
                        continue
                    if len(added) >= MAX_VARIABLES:
                        raise ValueError("variable-cap-exceeded")
                    added[nid] = _node(nid, "field", path, item.lineno, repo, head)
                    added[nid]["label"] = target.attr
                    rels.append({"from": owner, "to": nid, "type": "declares-field", "evidence": "ast-assignment"})
    return added, rels, found


def _reference_line(node: ast.AST, target: str) -> int | None:
    """First line inside ``node`` that names ``target`` (never a value)."""
    name = target.rsplit(".", 1)[-1]
    if name == "__init__":
        name = target.rsplit(".", 2)[-2]
    lines = [n.lineno for n in ast.walk(node)
             if (isinstance(n, ast.Name) and n.id == name)
             or (isinstance(n, ast.Attribute) and n.attr == name)]
    own = getattr(node, "lineno", None)
    lines = [ln for ln in lines if ln != own]
    return min(lines) if lines else None


def _block(lines: list[str], start: int, indent: str) -> str:
    """Join a folded/literal YAML scalar continuation, bounded."""
    parts = []
    for continuation in lines[start:]:
        if continuation.strip() and not continuation.startswith(indent):
            break
        parts.append(continuation.strip())
    return " ".join(p for p in parts if p)


def _workflow_triggers(lines: list[str]) -> list[tuple[str, int, list[str]]]:
    """Read `on:` events (names and declared types only) from committed YAML."""
    for index, line in enumerate(lines):
        match = re.match(r"""^(?:on|'on'|"on"):\s*(.*?)\s*(?:#.*)?$""", line)
        if match:
            break
    else:
        raise ValueError("workflow-triggers-not-found")
    inline = match.group(1)
    if inline:
        return [(ev.strip().strip("'\""), index + 1, [])
                for ev in inline.strip("[]").split(",") if ev.strip()]
    events: list[tuple[str, int, list[str]]] = []
    for offset in range(index + 1, len(lines)):
        line = lines[offset]
        if line.strip() and not line.startswith(" ") and not line.startswith("#"):
            break
        event = re.match(r"^  ([A-Za-z_]+):", line)
        if not event:
            continue
        types: list[str] = []
        for inner in lines[offset + 1:]:
            if inner.strip() and not inner.startswith("    "):
                break
            declared = re.match(r"^    types:\s*\[(.*)\]", inner)
            if declared:
                types = [t.strip().strip("'\"") for t in declared.group(1).split(",") if t.strip()]
        events.append((event.group(1), offset + 1, types))
    if not events:
        raise ValueError("workflow-triggers-not-found")
    return events


def _workflow_jobs(source: str, path: str, head: str, repo: str) -> tuple[dict[str, dict], list[dict], list[str]]:
    """Extract GitHub Actions job declarations, not claim actual dispatch."""
    lines = source.splitlines()
    root = next((i for i, ln in enumerate(lines) if ln == "jobs:"), None)
    if root is None:
        raise ValueError("workflow-jobs-not-found")
    workflow_id = f"workflow::{path}"
    nodes = {workflow_id: _node(workflow_id, "workflow", path, 1, repo, head)}
    edges: list[dict] = []
    entrypoints: list[str] = []
    for event, lineno, types in _workflow_triggers(lines):
        tid = f"trigger::{path}::{event}"
        nodes[tid] = _node(tid, "workflow-trigger", path, lineno, repo, head)
        nodes[tid]["label"] = event + (f" ({', '.join(types)})" if types else "")
        edges.append({"from": tid, "to": workflow_id, "type": "triggers",
                      "evidence": "workflow-definition", "line": lineno})
    positions = [(i, re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", ln).group(1))
                 for i, ln in enumerate(lines[root + 1:], start=root + 1)
                 if re.match(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$", ln)]
    if len(positions) > MAX_WORKFLOW_JOBS:
        raise ValueError("too-many-workflow-jobs")
    for ordinal, (start, job) in enumerate(positions):
        stop = positions[ordinal + 1][0] if ordinal + 1 < len(positions) else len(lines)
        body = lines[start + 1:stop]
        jid = f"job::{path}::{job}"
        nodes[jid] = _node(jid, "job", path, start + 1, repo, head)
        nodes[jid]["label"] = job
        edges.append({"from": workflow_id, "to": jid, "type": "defines-job",
                      "evidence": "workflow-definition", "line": start + 1})
        display = next((m.group(1).strip().strip("'\"") for m in
                        (re.match(r"^    name:\s*(.+?)\s*$", ln) for ln in body) if m), None)
        if display:
            nodes[jid]["display_name"] = display[:200]
        for line in body:
            m = re.match(r"^    needs:\s*(.*)$", line)
            if not m:
                continue
            needs = m.group(1).split("#", 1)[0].strip().strip("[]")
            for dependency in needs.split(","):
                dependency = dependency.strip().strip("'\"")
                if dependency:
                    edges.append({"from": f"job::{path}::{dependency}", "to": jid,
                                  "type": "needs", "evidence": "workflow-definition",
                                  "line": start + 1 + body.index(line) + 1})
        # Preserve conditional text, but never evaluate variable values.
        step_guards: list[dict] = []
        step_name = None
        for ix, line in enumerate(body):
            step = re.match(r"^      - (?:name:\s*(.+?)\s*)?$", line) or re.match(r"^      - ", line)
            if step:
                step_name = step.group(1) if step.re.groups else None
            named = re.match(r"^        name:\s*(.+?)\s*$", line)
            if named:
                step_name = named.group(1)
            cond = re.match(r"^(    |        )if:\s*(.*?)\s*$", line)
            if not cond:
                continue
            value = cond.group(2)
            if value in (">-", "|", ">", "|-"):
                value = _block(body, ix + 1, cond.group(1) + "  ")
            lineno = start + 2 + ix
            if cond.group(1) == "    ":
                nodes[jid]["guard_expression"] = value[:700]
                nodes[jid]["guard_line"] = lineno
                nodes[jid]["guard_url"] = permalink(repo, head, path, lineno)
            elif len(step_guards) < MAX_STEP_GUARDS:
                step_guards.append({"step": (step_name or "unnamed step").strip("'\"")[:200],
                                    "expression": value[:500], "line": lineno,
                                    "url": permalink(repo, head, path, lineno)})
            for variable in sorted(set(re.findall(r"\bvars\.([A-Z0-9_]+)\b", value))):
                vid = f"variable::vars.{variable}"
                if vid not in nodes:
                    nodes[vid] = _node(vid, "configuration-variable", path, lineno, repo, head)
                    nodes[vid]["label"] = f"vars.{variable}"
                edges.append({"from": vid, "to": jid, "type": "conditions",
                              "evidence": "workflow-condition", "line": lineno})
        if step_guards:
            nodes[jid]["step_guards"] = step_guards
        for offset, line in enumerate(body, start + 2):
            for mod in re.findall(r"\bpython(?:3(?:\.\d+)?)?\s+-m\s+([A-Za-z_][A-Za-z0-9_.]+)", line):
                entrypoints.append(f"{jid}|{mod}.main|{offset}")
    return nodes, edges, entrypoints


# Explicit, source-checked cross-process and callback links for the
# governed-resume entrypoint. These are NOT observed runtime invocations.
RESUME_BOUNDARY_NODES = (
    "job::.github/workflows/agent-os-governed-invocation.yml::ingress",
    "workflow_scheduler.governance.codespaces_first_route.main",
    "workflow_scheduler.governance.governed_resume_codespaces._execute_resume_cli",
    "workflow_scheduler.governance.governed_resume_codespaces.execute_governed_resume",
    "agent_os_execution_service.governed_resume_entrypoint.main",
    "agent_os_execution_service.governed_resume_entrypoint.run_governed_resume",
    "agent_os_execution_service.production_host_composition.build_production_governed_resume_bindings.dispatch",
    "workflow_scheduler.execution.single_issue_pilot.run_single_issue_pilot",
    "agent_os_execution_service.governed_resume_entrypoint._pilot_evidence",
    "agent_os_execution_service.governed_resume_entrypoint._host_evidence",
    "workflow_scheduler.governance.governed_resume_codespaces._verify_host_evidence",
)


def _declared_resume_boundaries(nodes: dict, read_committed) -> list[dict]:
    """Add only call/transport boundaries explicitly declared by pinned source.

    Pyan3 cannot infer a Python module launched through SSH or resolve an
    injected dispatch callback. Neither relation is a runtime attestation.
    Missing code, source identity, or marker means no edge, never a guess.
    """
    if not all(symbol in nodes for symbol in RESUME_BOUNDARY_NODES):
        return []
    transport_path = "08_Tooling/workflow-scheduler/src/workflow_scheduler/governance/governed_resume_codespaces.py"
    cli_path = "08_Tooling/workflow-scheduler/src/workflow_scheduler/governance/codespaces_first_route.py"
    host_path = "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/governed_resume_entrypoint.py"
    composition_path = "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/production_host_composition.py"
    transport = read_committed(transport_path)
    cli = read_committed(cli_path)
    host = read_committed(host_path)
    composition = read_committed(composition_path)

    def unique_line(source: str, phrase: str) -> int | None:
        positions = [i for i, line in enumerate(source.splitlines(), 1) if phrase in line]
        return positions[0] if len(positions) == 1 else None

    declared = []
    handler_line = unique_line(
        cli, '"resume": ("governed_resume_codespaces", "_execute_resume_cli"'
    )
    if (handler_line and "getattr(target, handler)(args)" in cli
            and "def _execute_resume_cli(" in transport):
        declared.append({
            "from": RESUME_BOUNDARY_NODES[1],
            "to": RESUME_BOUNDARY_NODES[2],
            "type": "declares-fixed-cli-handler",
            "evidence": "fixed-operation-table",
            "line": handler_line,
        })
    ssh_line = unique_line(transport, "python3 -m agent_os_execution_service.governed_resume_entrypoint")
    if ssh_line and '"gh", "codespace", "ssh"' in transport and "--handoff-id" in transport:
        declared.append({
            "from": RESUME_BOUNDARY_NODES[3],
            "to": RESUME_BOUNDARY_NODES[4],
            "type": "declares-ssh-module-entry",
            "evidence": "ssh-command-declaration",
            "line": ssh_line,
        })

    callback_line = unique_line(host, "pilot_result = bindings.dispatch(pilot_input)")
    if (callback_line and "def dispatch(pilot_input: object)" in composition
            and "return GovernedResumeBindings(" in composition
            and "return run_single_issue_pilot(" in composition):
        declared.append({
            "from": RESUME_BOUNDARY_NODES[5],
            "to": RESUME_BOUNDARY_NODES[6],
            "type": "declares-bound-dispatch-callback",
            "evidence": "host-callback-declaration",
            "line": callback_line,
        })

    stdout_line = unique_line(host, "print(run_governed_resume(argv, bindings=bindings))")
    if (stdout_line
            and "payload = json.loads(completed.stdout)" in transport
            and "host = _verify_host_evidence(payload," in transport
            and "_pilot_evidence(" in host and "_host_evidence(" in host):
        declared.append({
            "from": RESUME_BOUNDARY_NODES[9],
            "to": RESUME_BOUNDARY_NODES[10],
            "type": "declares-ssh-stdout-evidence",
            "evidence": "stdout-json-contract",
            "line": stdout_line,
        })
    return declared


def _governed_resume_path(model: dict) -> list[dict]:
    """Small route view only if all source-defined boundary links exist."""
    by_id = {n["id"]: n for n in model["nodes"]}
    needed = {
        "declares-fixed-cli-handler",
        "declares-ssh-module-entry",
        "declares-bound-dispatch-callback",
        "declares-ssh-stdout-evidence",
    }
    present = {e["type"] for e in model["edges"]}
    if not needed.issubset(present) or not all(k in by_id for k in RESUME_BOUNDARY_NODES):
        return []
    return [by_id[k] for k in RESUME_BOUNDARY_NODES]


def build(root: Path, graph_path: Path, *, repo: str = REPO,
          workflows: tuple[str, ...] = WORKFLOWS, watch_runs: tuple[int, ...] = ()) -> dict:
    root = root.resolve(strict=True)
    if not REPO_RE.fullmatch(repo) or repo != REPO:
        raise ValueError("invalid-or-unsupported-repository")
    head = git_head(root)
    raw_nodes, raw_edges = _graph(graph_path, head)
    # A scoped view: retain matched nodes and one hop of *actual static edges*.
    all_nodes = {n["id"]: n for n in raw_nodes}
    if len(all_nodes) != len(raw_nodes):
        raise ValueError("duplicate-pyan-symbol")
    focus = {n["id"] for n in raw_nodes if any(s in (n["id"] + " " + n["file"]).lower() for s in FOCUS)}
    selected = set(focus)
    for e in raw_edges:
        if e["from"] in focus or e["to"] in focus:
            selected.update([e["from"], e["to"]])
    selected &= all_nodes.keys()
    if len(selected) > MAX_NODES:
        raise ValueError("focused-graph-too-large")
    nodes = {nid: _node(nid, all_nodes[nid]["kind"], all_nodes[nid]["file"], all_nodes[nid]["line"], repo, head)
             for nid in sorted(selected)}
    edges = [{"from": e["from"], "to": e["to"], "type": "static-use", "evidence": "pyan3-approximate"}
             for e in raw_edges if e["from"] in nodes and e["to"] in nodes]
    # Lexical containment is distinct from a runtime call. Only connect a
    # scanner-declared module/class and its same-file child declaration.
    # Never use same-name matching across unrelated classes or modules.
    for ident, child in nodes.items():
        parent = nodes.get(ident.rpartition(".")[0])
        if parent is None or parent["file"] != child["file"]:
            continue
        if ((parent["kind"] == "module" and child["kind"] in {"class", "function"})
                or (parent["kind"] == "class" and child["kind"] in {
                    "method", "staticmethod", "classmethod",
                })):
            edges.append({"from": parent["id"], "to": ident, "type": "declares-symbol",
                          "evidence": "pyan3-declared-hierarchy"})
    variables, variable_edges, definitions = _variables(nodes, root, head, repo)
    for edge in edges:
        # Anchor a static use at the first line in the caller that names the
        # target. It is a name match in committed source, still not a call.
        definition = definitions.get(edge["from"])
        line = _reference_line(definition, edge["to"]) if definition is not None else None
        if line is not None:
            edge["line"] = line
            edge["location"] = "reference-in-source"
        else:
            edge["location"] = "source-symbol-definition"
    nodes.update(variables)
    edges.extend(variable_edges)
    for path in workflows:
        path = safe_path(path)
        w_nodes, w_edges, entrypoints = _workflow_jobs(committed_source(root, head, path), path, head, repo)
        for nid, row in w_nodes.items():
            if nid in nodes and row["kind"] == "configuration-variable":
                continue  # one variable may guard jobs in several workflows
            if nid in nodes and nodes[nid] != row:
                raise ValueError("duplicate-workflow-node")
            nodes[nid] = row
        edges.extend(w_edges)
        for entry in entrypoints:
            job, symbol, lineno = entry.split("|")
            if symbol in nodes:
                edges.append({"from": job, "to": symbol, "type": "declares-entrypoint",
                              "evidence": "workflow-command", "line": int(lineno)})
    # Verified command / callback / stdout declarations connect the exact
    # workflow and Python graph without inventing runtime call evidence.
    edges.extend(_declared_resume_boundaries(
        nodes, lambda path: committed_source(root, head, path)
    ))
    edges = sorted({(e["from"], e["to"], e["type"]): e for e in edges
                    if e["from"] in nodes and e["to"] in nodes}.values(),
                   key=lambda x: (x["from"], x["to"], x["type"]))
    for edge in edges:
        edge["evidence_class"] = SOURCE_DEFINED
        if type(edge.get("line")) is int:
            anchor = nodes[edge["to" if edge["type"] == "conditions" else "from"]]["file"]
            edge["url"] = permalink(repo, head, anchor, edge["line"])
        else:
            edge["url"] = nodes[edge["from"]]["url"]
        if edge["type"] in ("declares-parameter", "declares-field"):
            edge["url"] = nodes[edge["to"]]["url"]
    if any(type(r) is not int or r <= 0 for r in watch_runs) or len(watch_runs) > 20:
        raise ValueError("invalid-run-watch-list")
    # Reuse the exact committed-source reader and existing graph. The storage
    # overlay is a source-validated decision map, NOT runtime call telemetry.
    from scripts import agent_os_architecture_storage_choices as storage_choices
    storage_profile = storage_choices.build(
        head=head, repo=repo,
        read_committed=lambda path: committed_source(root, head, path),
    )
    from scripts import agent_os_architecture_scheduler_internals as internals
    try:
        internal_profile = internals.build(
            head=head, repo=repo,
            read_committed=lambda path: committed_source(root, head, path),
        )
    except ValueError as exc:
        # Emit only stable, known internal error codes, never source text.
        reason = str(exc)
        supported = {
            "internals-anchor-kind-invalid", "internals-source-invalid",
            "internals-identity-invalid", "unsafe-source-path",
        }
        raise ValueError(reason if reason in supported else "internals-build-unclassified") from None
    return {
        "schema": SCHEMA, "repository": repo, "head_sha": head,
        "scope": "pyan3 CKR6-focused symbols plus one-hop static dependencies and declared workflows",
        "evidence_classes": {
            SOURCE_DEFINED: "The relationship exists in committed code or workflow YAML at head_sha.",
            WORKFLOW_OBSERVED: "GitHub reported that a workflow run or job executed (only in query/workflow-observations.json, never on graph edges).",
            RUNTIME_VERIFIED: ("An owner CKR6 request proven answered by the canonical producer run (only in "
                               "query/runtime-receipts.json and path runtime_evidence, never on graph edges)."),
        },
        "runtime_receipts": {"status": "not-in-graph", "file": "query/runtime-receipts.json"},
        "limitations": [
            "Pyan3 uses-edges are approximate static relationships, not observed function calls.",
            "A static-use line is the first line in the caller naming the target; it is a name match, not a resolved call.",
            "Unknown relationships stay absent: a missing edge is unknown, never proof that no call exists.",
            "Workflow jobs/guards are parsed declarations. Configuration values and host installation are not inferred.",
            "Runtime state is queried live from GitHub Actions; protected host/model telemetry is NOT connected.",
            "No input grants execution, approval, merge, provider contact or lesson disclosure.",
        ],
        "source_provenance": {"scanner": "existing scripts.pyan3_advisory raw/pyan3-graph.json",
                              "full_nodes": len(raw_nodes), "full_edges": len(raw_edges),
                              "selected_nodes": len(nodes), "selected_edges": len(edges)},
        "nodes": [nodes[n] for n in sorted(nodes)], "edges": edges,
        # Static uses with targets in scope but callers outside its boundary.
        "referenced_outside_scope": sorted(
            {e["to"] for e in raw_edges if e["to"] in nodes and e["from"] not in nodes}),
        "watch_run_ids": sorted(set(watch_runs)),
        "scheduler_storage_decision": storage_profile,
        "scheduler_internals": internal_profile,
    }


def _dsl_string(s: str) -> str:
    # DSL supports double-quoted text, but literal controls are not needed.
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ") + '"'


def _connected_selection(ranked: list[dict], edges: list[dict], limit: int) -> list[dict]:
    """Keep the best-ranked nodes, each with a modeled neighbour when it has one.

    A plain cut at the limit drew real, called code as isolated boxes. No edge
    is added: a node without a modeled neighbour is still shown alone.
    """
    rank = {n["id"]: i for i, n in enumerate(ranked)}
    neighbours: dict[str, set[int]] = {}
    for e in edges:
        if e["from"] != e["to"] and e["from"] in rank and e["to"] in rank:
            neighbours.setdefault(e["from"], set()).add(rank[e["to"]])
            neighbours.setdefault(e["to"], set()).add(rank[e["from"]])
    chosen: set[int] = set()
    for i, n in enumerate(ranked):
        linked = neighbours.get(n["id"], set())
        needed = {i} if not linked or linked & chosen else {i, min(linked)}
        if len(chosen | needed) <= limit:
            chosen |= needed
    return [ranked[i] for i in sorted(chosen)]


def _resume_source_zoom(model: dict, *, names: frozenset[str],
                        limit: int = MAX_VISIBLE_PER_VIEW) -> list[dict]:
    """One connected component of the exact-head Pyan3/workflow graph.

    Never connect disconnected symbols to improve layout. Walk the existing
    graph from the actual transport or host entrypoint; unreachable source
    symbols stay out of this zoom and remain discoverable in the complete
    architecture or in another source-defined view.
    """
    candidates = {n["id"]: n for n in model["nodes"]
                  if n["kind"] not in ("parameter", "field")}
    basenames = (
        "governed_resume_codespaces.py", "codespaces_first_route.py",
        "dev_validation_codespaces.py", "governed_resume_entrypoint.py",
        "production_governed_resume_factory.py", "production_host_composition.py",
    )
    seeds = {nid for nid, n in candidates.items()
             if n["label"] in names
             and any(n["file"].endswith("/" + name) for name in basenames)}
    if not seeds:
        return []
    entry = "execute_governed_resume" if "execute_governed_resume" in names else "run_governed_resume"
    start = min(seeds, key=lambda nid: (
        candidates[nid]["label"] != entry, candidates[nid]["file"], nid))
    adjacency: dict[str, set[str]] = {}
    for edge in model["edges"]:
        source, target = edge["from"], edge["to"]
        if source in candidates and target in candidates and source != target:
            adjacency.setdefault(source, set()).add(target)
            adjacency.setdefault(target, set()).add(source)
    chosen: list[str] = []
    seen = {start}
    queue = [start]
    while queue and len(chosen) < limit:
        current = queue.pop(0)
        chosen.append(current)
        for neighbour in sorted(adjacency.get(current, ()),
                                key=lambda nid: (nid not in seeds, nid)):
            if neighbour not in seen:
                seen.add(neighbour)
                queue.append(neighbour)
    return [candidates[nid] for nid in chosen]


def generate_likec4(model: dict) -> str:
    """Generate a source-linked, bounded genuine LikeC4 DSL model and view.

    The comprehensive JSON remains the evidence source of truth. The LikeC4
    overview is a bounded projection with an explicit count, not a full scan.
    """
    candidates = [n for n in model["nodes"] if n["kind"] not in ("parameter", "field")]
    def relevance(n: dict) -> tuple[int, str]:
        kind = n["kind"]
        ident = n["id"].lower()
        if kind in ("workflow", "job", "configuration-variable"):
            return (0, ident)
        if "trustedcoderhost" in ident or "modelgateway" in ident:
            return (1, ident)
        if "prewrite" in ident or "verify_producer" in ident or "observe_task_start" in ident:
            return (2, ident)
        return (3, ident)

    base_keep = _connected_selection(sorted(candidates, key=relevance), model["edges"], MAX_VIEW_NODES)
    # Zooms reuse canonical Pyan3/workflow edges and their exact source links.
    resume_transport = _resume_source_zoom(
        model, names=frozenset({
            "execute_governed_resume", "resolve_ingress_route", "_valid_ingress",
            "_trusted_host_bindings", "_verify_host_evidence",
            "resolve_current_codespace", "main",
        }),
    )
    resume_host = _resume_source_zoom(
        model, names=frozenset({
            "run_governed_resume", "build_production_host_bootstrap_for_handoff",
            "build_production_governed_resume_bindings_for_handoff",
            "build_production_governed_resume_bindings",
        }),
    )
    resume_path = _governed_resume_path(model)
    keep = list({n["id"]: n for n in
                 [*base_keep, *resume_transport, *resume_host, *resume_path]}.values())
    keys = {n["id"]: "n_" + sha256(n["id"].encode()).hexdigest()[:16] for n in keep}
    lines = [
        "// GENERATED: source-defined static evidence only, NOT runtime tracing.",
        "// Source SHA: " + model["head_sha"],
        f"// Projection: {len(keep)} / {len(candidates)} eligible nodes (truncated={len(candidates)>len(keep)}).",
        "specification {", "  element code", "  element workflow", "  element job", "  element configuration",
        "  element option", "  element object", "  element method",
        "  element state", "  element scenario", "  element transaction", "  element checkpoint",
        "  tag source_defined { color green }",
        "  tag candidate { color indigo }",
        "  tag illustrative { color amber }", "}",
        "model {",
    ]
    kinds = {"workflow": "workflow", "job": "job", "configuration-variable": "configuration"}
    for n in keep:
        kind = kinds.get(n["kind"], "code")
        label = n["label"] if len(n["label"]) <= 60 else n["label"][:57] + "..."
        lines.extend([f'  {keys[n["id"]]} = {kind} {_dsl_string(label)} {{',
                      "    #source_defined",
                      f'    description {_dsl_string(n["id"])}',
                      f'    link {n["url"]} "Pinned source"', "  }"])
    for e in model["edges"]:
        if e["from"] in keys and e["to"] in keys:
            # Every actual modeled edge also links to pinned source evidence.
            # Pyan3 usage is static, not an authenticated runtime invocation.
            lines.extend([
                f'  {keys[e["from"]]} -> {keys[e["to"]]} {_dsl_string(e["type"])} {{',
                f'    link {e["url"]} "Source evidence"',
                "  }",
            ])
    # A second *view* of this same generated LikeC4 project. Keep options
    # visibly marked as candidates and original call graph edges untouched.
    profile = model.get("scheduler_storage_decision")
    shown = []
    if type(profile) is dict:
        from scripts import agent_os_architecture_storage_choices as storage_choices
        option_elements, shown = storage_choices.render_elements(profile)
        lines.extend(option_elements)
    # Detailed method/state diagrams use the same source SHA and never
    # manufacture runtime invocations. Keep each view readable and bounded.
    detail_views = []
    detail = model.get("scheduler_internals")
    if type(detail) is dict:
        from scripts import agent_os_architecture_scheduler_internals as internals
        try:
            detail_elements, detail_views = internals.render(detail)
        except ValueError:
            raise ValueError("internals-render-invalid") from None
        lines.extend(detail_elements)
    # Drill-down candidates are advisory copies, never proof of dead code.
    from scripts import agent_os_architecture_reachability as reachability
    unreferenced_declarations, unreferenced_shown = reachability.render_likec4(
        reachability.analyze(model)
    )
    lines.extend(unreferenced_declarations)
    # One huge wildcard landscape hid links in a very wide layout and mixed
    # static source with design candidates. All modeled edges remain intact;
    # presentation is partitioned into bounded, explicit source-only views.
    # A bounded view cannot draw an edge that leaves it, so one complete
    # source view keeps every edge visible.
    lines.extend(["}", "views {", "  view source_all {",
                  '    title "CKR6 source definitions, complete"'])
    lines.extend(f'    include {keys[n["id"]]}' for n in keep)
    lines.append("  }")
    for index, offset in enumerate(range(0, max(1, len(keep)), MAX_VISIBLE_PER_VIEW)):
        subset = keep[offset:offset + MAX_VISIBLE_PER_VIEW]
        name = "index" if index == 0 else f"source_{index + 1:02d}"
        lines.extend([f"  view {name} {{",
                      f'    title {_dsl_string(f"CKR6 source definitions {index + 1} (partial, see complete view)")}',
                      "    autoLayout TopBottom 90 90"])
        lines.extend(f'    include {keys[n["id"]]}' for n in subset)
        lines.append("  }")
    for name, title, shown_nodes in (
        ("governed_resume_execution_path", "Governed resume: source-declared execution boundaries", resume_path),
        ("codespaces_resume_transport", "Source-derived Codespaces resume transport", resume_transport),
        ("codespaces_resume_host", "Source-derived production resume host", resume_host),
    ):
        if shown_nodes:
            lines.extend([f"  view {name} {{",
                          f"    title {_dsl_string(title)}",
                          "    autoLayout LeftRight"])
            lines.extend(f'    include {keys[n["id"]]}' for n in shown_nodes)
            lines.append("  }")
    if shown:
        lines.extend(storage_choices.render_view(profile, shown))
    for view in detail_views:
        lines.extend(view)
    lines.extend(reachability.render_view(unreferenced_shown))
    lines.extend(["}", ""])
    return "\n".join(lines)


def _viewer_template() -> str:
    return (Path(__file__).resolve().parent / "agent_os_architecture_viewer.html").read_text(encoding="utf-8")


def write(model: dict, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(model, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    (output / "graph.json").write_text(json.dumps(model, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output / "architecture.c4").write_text(generate_likec4(model), encoding="utf-8")
    # Escape '<' so a source symbol can never terminate the script element.
    escaped = raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = _viewer_template()
    if "__AGENT_OS_GRAPH_JSON__" not in template:
        raise ValueError("viewer-template-unavailable")
    (output / "index.html").write_text(template.replace("__AGENT_OS_GRAPH_JSON__", escaped), encoding="utf-8")
    # Bounded per-question projections of this same model (no second scan).
    from scripts.agent_os_architecture_snapshot import write_query
    write_query(model, output)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, default=Path("tmp/agent-os-architecture"))
    parser.add_argument("--pyan-graph", type=Path, help="Reuse existing pinned raw/pyan3-graph.json")
    parser.add_argument("--repository", default=REPO)
    parser.add_argument("--watch-run", action="append", type=int, default=[])
    args = parser.parse_args(argv)
    try:
        root = args.root.resolve(strict=True)
        if args.pyan_graph is None:
            from scripts.pyan3_advisory import scan
            scan_dir = args.output / "_pyan3"
            result = scan(root, scan_dir)
            if result.get("status") != "ok":
                raise ValueError("pyan-scanner-unavailable-or-incomplete")
            graph_path = scan_dir / "raw/pyan3-graph.json"
        else:
            graph_path = args.pyan_graph
        model = build(root, graph_path, repo=args.repository, watch_runs=tuple(args.watch_run))
        write(model, args.output)
    except (OSError, ValueError, KeyError, SyntaxError, UnicodeError, subprocess.CalledProcessError) as exc:
        reason = str(exc)
        # Print bounded internal codes only; never exception messages containing paths or secrets.
        allowed = {"focused-graph-too-large", "variable-cap-exceeded",
                   "source-too-large", "pyan-graph-incomplete-or-mismatched-head",
                   "workflow-jobs-not-found", "workflow-triggers-not-found",
                   "unsafe-source-path", "graph-head-invalid",
                   "too-many-workflow-jobs", "invalid-run-watch-list",
                   "invalid-or-unsupported-repository",
                   "internals-build-invalid", "internals-render-invalid",
                   "internals-anchor-kind-invalid", "internals-source-invalid",
                   "internals-identity-invalid", "internals-build-unclassified"}
        code = reason if reason in allowed else type(exc).__name__
        print(f"architecture-generation-blocked:{code}", file=sys.stderr)
        return 1
    print(json.dumps({"status": "ok", "head_sha": model["head_sha"],
                      "nodes": len(model["nodes"]), "edges": len(model["edges"]),
                      "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
