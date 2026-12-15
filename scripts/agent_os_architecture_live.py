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
)
MAX_GRAPH_BYTES = 12_000_000
MAX_SOURCE_BYTES = 1_000_000
MAX_NODES = 12_000
MAX_EDGES = 24_000
MAX_VARIABLES = 8_000
MAX_WORKFLOW_JOBS = 160
MAX_VIEW_NODES = 140
FOCUS = ("ckr6", "coding_knowledge", "lesson_retrieval", "coding_worker", "lesson_activation")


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
    for identifier, symbol in list(symbols.items()):
        if symbol["kind"] not in ("function", "method", "staticmethod", "classmethod"):
            continue
        path = symbol["file"]
        if path not in asts:
            asts[path] = ast.parse(committed_source(root, head, path), filename=path)
        node = _find_ast_symbol(asts[path], symbol["label"], symbol["line"])
        if node is None:
            continue  # disagreement is unobserved, never invented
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
    return added, rels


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
        edges.append({"from": workflow_id, "to": jid, "type": "defines-job", "evidence": "workflow-definition"})
        for line in body:
            m = re.match(r"^    needs:\s*(.*)$", line)
            if not m:
                continue
            needs = m.group(1).split("#", 1)[0].strip().strip("[]")
            for dependency in needs.split(","):
                dependency = dependency.strip().strip("'\"")
                if dependency:
                    edges.append({"from": f"job::{path}::{dependency}", "to": jid,
                                  "type": "needs", "evidence": "workflow-definition"})
        # preserve conditional text, but do not evaluate variable values
        for ix, line in enumerate(body):
            cond = re.match(r"^    if:\s*(.*?)\s*$", line)
            if not cond:
                continue
            value = cond.group(1)
            if value in (">-", "|", ">", "|-"):
                parts = []
                for continuation in body[ix + 1:]:
                    if continuation and not continuation.startswith("      "):
                        break
                    parts.append(continuation.strip())
                value = " ".join(parts)
            nodes[jid]["guard_expression"] = value[:700]
            for variable in sorted(set(re.findall(r"\bvars\.([A-Z0-9_]+)\b", value))):
                vid = f"variable::vars.{variable}"
                if vid not in nodes:
                    nodes[vid] = _node(vid, "configuration-variable", path, start + 1, repo, head)
                    nodes[vid]["label"] = f"vars.{variable}"
                edges.append({"from": vid, "to": jid, "type": "conditions", "evidence": "workflow-condition"})
            break
        for offset, line in enumerate(body, start + 2):
            for mod in re.findall(r"\bpython(?:3(?:\.\d+)?)?\s+-m\s+([A-Za-z_][A-Za-z0-9_.]+)", line):
                entrypoints.append(f"{jid}|{mod}.main|{offset}")
    return nodes, edges, entrypoints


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
    variables, variable_edges = _variables(nodes, root, head, repo)
    nodes.update(variables)
    edges.extend(variable_edges)
    for path in workflows:
        path = safe_path(path)
        w_nodes, w_edges, entrypoints = _workflow_jobs(committed_source(root, head, path), path, head, repo)
        for nid, row in w_nodes.items():
            if nid in nodes and nodes[nid] != row:
                raise ValueError("duplicate-workflow-node")
            nodes[nid] = row
        edges.extend(w_edges)
        for entry in entrypoints:
            job, symbol, lineno = entry.split("|")
            if symbol in nodes:
                edges.append({"from": job, "to": symbol, "type": "declares-entrypoint",
                              "evidence": "workflow-command", "line": int(lineno)})
    edges = sorted({(e["from"], e["to"], e["type"]): e for e in edges
                    if e["from"] in nodes and e["to"] in nodes}.values(),
                   key=lambda x: (x["from"], x["to"], x["type"]))
    if any(type(r) is not int or r <= 0 for r in watch_runs) or len(watch_runs) > 20:
        raise ValueError("invalid-run-watch-list")
    return {
        "schema": SCHEMA, "repository": repo, "head_sha": head,
        "scope": "pyan3 CKR6-focused symbols plus one-hop static dependencies and declared workflows",
        "limitations": [
            "Pyan3 uses-edges are approximate static relationships, not observed function calls.",
            "Workflow jobs/guards are parsed declarations. Configuration values and host installation are not inferred.",
            "Runtime state is queried live from GitHub Actions; protected host/model telemetry is NOT connected.",
            "No input grants execution, approval, merge, provider contact or lesson disclosure.",
        ],
        "source_provenance": {"scanner": "existing scripts.pyan3_advisory raw/pyan3-graph.json",
                              "full_nodes": len(raw_nodes), "full_edges": len(raw_edges),
                              "selected_nodes": len(nodes), "selected_edges": len(edges)},
        "nodes": [nodes[n] for n in sorted(nodes)], "edges": edges,
        "watch_run_ids": sorted(set(watch_runs)),
    }


def _dsl_string(s: str) -> str:
    # DSL supports double-quoted text, but literal controls are not needed.
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ") + '"'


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

    keep = sorted(candidates, key=relevance)[:MAX_VIEW_NODES]
    keys = {n["id"]: "n_" + sha256(n["id"].encode()).hexdigest()[:16] for n in keep}
    lines = [
        "// GENERATED: source-defined static evidence only, NOT runtime tracing.",
        "// Source SHA: " + model["head_sha"],
        f"// Projection: {len(keep)} / {len(candidates)} eligible nodes (truncated={len(candidates)>len(keep)}).",
        "specification {", "  element code", "  element workflow", "  element job", "  element configuration", "}",
        "model {",
    ]
    kinds = {"workflow": "workflow", "job": "job", "configuration-variable": "configuration"}
    for n in keep:
        kind = kinds.get(n["kind"], "code")
        lines.extend([f'  {keys[n["id"]]} = {kind} {_dsl_string(n["label"])} {{',
                      f'    link {n["url"]} "Pinned source"', "  }"])
    for e in model["edges"]:
        if e["from"] in keys and e["to"] in keys:
            lines.append(f'  {keys[e["from"]]} -> {keys[e["to"]]} {_dsl_string(e["type"])}')
    lines.extend(["}", "views {", "  view index {", "    include *", "  }", "}", ""])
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
                   "workflow-jobs-not-found", "unsafe-source-path",
                   "too-many-workflow-jobs", "invalid-run-watch-list",
                   "invalid-or-unsupported-repository"}
        code = reason if reason in allowed else type(exc).__name__
        print(f"architecture-generation-blocked:{code}", file=sys.stderr)
        return 1
    print(json.dumps({"status": "ok", "head_sha": model["head_sha"],
                      "nodes": len(model["nodes"]), "edges": len(model["edges"]),
                      "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
