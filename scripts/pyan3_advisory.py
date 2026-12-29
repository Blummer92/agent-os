"""Report-only Pyan3 call-graph runner for #3689. Never authorizes code removal.

Static call-graph evidence only: a node with no incoming static edge is a
*potentially disconnected* candidate, never proven runtime-unreachable code.
Tests, entrypoints, dynamic/plugin/MCP registration and callers outside the
bounded scope are not visible to this analysis.
"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
from hashlib import sha1, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

from scripts.agent_os_static_scan_scope import (
    MAX_FILES, MAX_SOURCE_BYTES, PROFILES, is_test_path, tracked_python,
)
from scripts.agent_os_pr_remediation.ci_evidence_recovery import (
    sanitize_actionable_failure,
)

_ABSOLUTE_PATH_RE = re.compile(
    r"(?<![\w/])/[^\s\"')\]]+|(?<![\w\\])[A-Za-z]:\\[^\s\"')\]]+"
)


def _safe_detail(exc: BaseException) -> str:
    """Public-safe producer failure text: no host paths, no raw secrets.

    Reuses the existing ``sanitize_actionable_failure`` handling; the
    producer log line and the JSON ``detail`` field both carry only this
    text, never the raw exception.
    """
    raw = _ABSOLUTE_PATH_RE.sub("[path]", f"{type(exc).__name__}: {exc}")
    try:
        text = sanitize_actionable_failure(raw)
    except Exception:
        text = type(exc).__name__
    text = " ".join(text.split())
    if len(text) > 240:
        text = text[:237].rsplit(" ", 1)[0] + "..."
    return text

SCOPE = (
    "scripts/agent_os_issue_acceptance",
    "08_Tooling/agent-os-execution-service/src",
    "08_Tooling/workflow-scheduler/src",
)
VERSION = "2.9.0"
STRUCTURAL = {"module", "class", "function", "method", "staticmethod", "classmethod"}
_SHA = re.compile(r"[0-9a-f]{40}")
_ARG_PLACEHOLDER = "^^^argument^^^"
MAX_CANDIDATES = 100
MAX_UNRESOLVED = 100
MAX_CYCLES = 50
MAX_NODES = 8000
MAX_EDGES = 16000
MAX_PROFILE_NODES = 20_000
MAX_PROFILE_EDGES = 60_000
MAX_RAW_CANDIDATES = 5_000
LIMITATIONS = (
    "Approximate static call graph (Pyan3). Dynamic imports/calls, attribute "
    "dispatch, decorators-as-registration, entrypoints and callers outside the "
    "bounded scope are incompletely visible; an unreferenced static node is "
    "not proof of runtime unreachability and never alone authorizes deletion. "
    "Test-only means all observed callers are tests. AST import cycles and unresolved "
    "endpoints are advisory approximations. Pyan3 may collapse source redefinitions "
    "before graph projection. Files are independently atomic, not a multi-file transaction."
)


def _node_id(node) -> str:
    if node.namespace:
        return f"{node.namespace}.{node.name}"
    return str(node.name)


def _kind(node) -> str:
    return str(node.flavor).rsplit(".", 1)[-1].lower()


def _is_test_file(path: str) -> bool:
    return bool(path) and is_test_path(path)


def _git(root: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.check_output(
        ["git", "--no-pager", "-C", str(root), *args],
        env=env, stderr=subprocess.DEVNULL, timeout=20,
    )


def _head(root: Path) -> str:
    toplevel = _git(root, "rev-parse", "--path-format=absolute", "--show-toplevel")
    if Path(os.fsdecode(toplevel.removesuffix(b"\n"))) != root:
        raise ValueError("checkout-root-mismatch")
    head = _git(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
    if not _SHA.fullmatch(head):
        raise ValueError("invalid-checkout-head")
    return head


def _pilot_inventory(root: Path, head: str, scope: tuple[str, ...]) -> dict[str, str]:
    """Select only regular committed Python blobs in the pilot directories."""
    if not scope or any(
        not rel or any(part in {"", ".", ".."} for part in rel.split("/"))
        or "\\" in rel or rel.startswith(":") for rel in scope
    ):
        raise ValueError("invalid-pilot-scope")
    entries: dict[str, str] = {}
    matched: set[str] = set()
    seen: set[str] = set()
    raw = _git(root, "--literal-pathspecs", "ls-tree", "-rz", head, "--", *scope)
    for row in raw.split(b"\0"):
        if not row:
            continue
        header, _, path = row.partition(b"\t")
        name = path.decode("utf-8")
        matching = {rel for rel in scope if name.startswith(rel + "/")}
        matched.update(matching)
        if not matching or not name.endswith(".py") or "__pycache__" in PurePosixPath(name).parts:
            continue
        mode, kind, oid = header.decode("ascii").split()
        if mode not in {"100644", "100755"} or kind != "blob" or not _SHA.fullmatch(oid):
            raise ValueError("unsupported-pilot-python-file-type")
        if name.casefold() in seen or "\\" in name or any(not char.isprintable() for char in name):
            raise ValueError("unsafe-or-duplicate-pilot-source")
        seen.add(name.casefold())
        entries[name] = oid
        if len(entries) > MAX_FILES:
            raise ValueError("oversized-pilot-scope")
    if not entries or matched != set(scope):
        raise ValueError("scope not found or empty")
    return dict(sorted(entries.items()))


def _source_bytes(root: Path, path: str, oid: str) -> bytes:
    source = root / path
    if source.resolve(strict=True) != source or not source.is_file():
        raise ValueError("unsupported-python-source-path")
    with source.open("rb") as handle:
        raw = handle.read(MAX_SOURCE_BYTES + 1)
    if len(raw) > MAX_SOURCE_BYTES or raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("unsupported-python-source-size-or-encoding")
    if sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() != oid:
        raise ValueError("python-source-blob-mismatch")
    return raw


def _make_visitor(sources: list[tuple[str, str]], _root: Path):
    """Use the same pinned in-memory Pyan3 adapter for both scoped modes."""
    from importlib.metadata import version

    if version("pyan3") != VERSION:
        raise RuntimeError("unexpected-pyan3-version")
    from pyan.analyzer import CallGraphVisitor

    visitor = CallGraphVisitor.from_sources(sources)
    if set(visitor.filenames) != {name for _, name in sources}:
        raise ValueError("scanner-input-coverage-incomplete")
    return visitor


def _package_name(module: str) -> str:
    # Pyan3 needs the suffix for relative imports; reported identities do not.
    return module.removesuffix(".__init__")


def _logical_modules(paths: list[Path], root: Path) -> dict[str, str]:
    """Use matching package source roots in both pilot and expanded mode."""
    modules: dict[str, str] = {}
    identities: set[str] = set()
    for path in paths:
        name = path.relative_to(root).as_posix()
        parts = list(path.relative_to(root).with_suffix("").parts)
        if parts[0] == "src":
            parts = parts[1:]
        elif len(parts) > 3 and parts[0] == "08_Tooling" and parts[2] == "src":
            parts = parts[3:]
        module = ".".join(parts)
        identity = _package_name(module)
        if not identity or identity in identities:
            raise ValueError("ambiguous-logical-python-module")
        identities.add(identity)
        modules[module] = name
    return modules


def _normalize(visitor, root: Path, modules: dict[str, str]) -> tuple[list[dict], list[dict], list[dict], int]:
    """Project only selected source identities, not incidental Pyan nodes."""
    selected = set(modules.values())
    package_aliases = {
        module: _package_name(module) for module in modules if module.endswith(".__init__")
    }

    def node_id(node) -> str:
        raw = _node_id(node)
        namespace = getattr(node, "namespace", None)
        if namespace in package_aliases:
            return f"{package_aliases[namespace]}.{node.name}"
        return package_aliases.get(raw, raw)

    def record(node):
        if _kind(node) not in STRUCTURAL or not node.defined or node.name == _ARG_PLACEHOLDER:
            return None
        raw = getattr(node, "filename", None)
        if not raw:
            return None
        filename = modules.get(raw)
        if filename is None:
            path = Path(raw)
            try:
                filename = path.relative_to(root).as_posix() if path.is_absolute() else path.as_posix()
            except ValueError:
                return None
            if filename not in selected:
                return None
        ast_node = getattr(node, "ast_node", None)
        return {
            "id": node_id(node), "kind": _kind(node), "file": filename,
            "line": getattr(ast_node, "lineno", None),
            "decorated": bool(getattr(ast_node, "decorator_list", None)),
        }

    nodes: dict[str, dict] = {}
    accepted = set()
    for group in visitor.nodes.values():
        for node in group:
            row = record(node)
            if row is None:
                continue
            nid = row["id"]
            if nid in nodes and nodes[nid] != row:
                raise ValueError("ambiguous-normalized-node-id")
            nodes[nid] = row
            accepted.add(node)
    if not nodes:
        raise ValueError("empty-normalized-graph")

    edges: set[tuple[str, str]] = set()
    unresolved: set[tuple[str, str]] = set()
    for source, targets in visitor.uses_edges.items():
        if source not in accepted:
            continue
        sid = node_id(source)
        for target in targets:
            tid = node_id(target)
            if tid == sid or target.name == _ARG_PLACEHOLDER:
                continue
            if target in accepted:
                edges.add((sid, tid))
            else:
                unresolved.add((sid, tid))
    # Pyan3 sometimes emits an unresolved duplicate of the same resolved leaf.
    resolved_leaves: dict[str, set[str]] = defaultdict(set)
    for a, b in edges:
        resolved_leaves[a].add(b.rsplit(".", 1)[-1])
    unresolved = {
        (a, t) for a, t in unresolved if "." in t or t not in resolved_leaves.get(a, set())
    }
    defines = sum(
        1 for source, targets in visitor.defines_edges.items() if source in accepted
        for target in targets if target in accepted
    )
    node_list = [nodes[k] for k in sorted(nodes)]
    edge_list = [{"from": a, "to": b, "type": "uses"} for a, b in sorted(edges)]
    unresolved_list = [{"from": a, "target": b} for a, b in sorted(unresolved)]
    return node_list, edge_list, unresolved_list, defines


def _strongly_connected(graph: dict[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan SCC; returns components of size > 1 plus self-loops."""
    index_counter = [0]
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: defaultdict[str, bool] = defaultdict(bool)
    result: list[list[str]] = []
    for start in sorted(graph):
        if start in index:
            continue
        work = [(start, iter(sorted(graph.get(start, ()))))]
        index[start] = lowlink[start] = index_counter[0]
        index_counter[0] += 1
        stack.append(start)
        on_stack[start] = True
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = lowlink[nxt] = index_counter[0]
                    index_counter[0] += 1
                    stack.append(nxt)
                    on_stack[nxt] = True
                    work.append((nxt, iter(sorted(graph.get(nxt, ())))))
                    advanced = True
                    break
                if on_stack[nxt]:
                    lowlink[node] = min(lowlink[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                lowlink[parent] = min(lowlink[parent], lowlink[node])
            if lowlink[node] == index[node]:
                comp = []
                while True:
                    member = stack.pop()
                    on_stack[member] = False
                    comp.append(member)
                    if member == node:
                        break
                if len(comp) > 1:
                    result.append(sorted(comp))
                elif node in graph.get(node, ()):
                    result.append([node])
    return sorted(result)


def _import_cycles(
    root: Path, files: list[Path], modules: dict[str, str] | None = None,
    *, trees: dict[str, ast.Module] | None = None,
) -> list[list[str]]:
    """Use exact modules first; resolve suffix aliases only when unique."""
    modules = _logical_modules(files, root) if modules is None else modules
    names = {_package_name(key): path for key, path in modules.items()}
    by_suffix: dict[str, set[str]] = defaultdict(set)
    for name in names:
        parts = name.split(".")
        for i in range(1, len(parts)):
            by_suffix[".".join(parts[i:])].add(name)

    def resolve(target: str, *, relative: bool = False) -> str | None:
        if target in names:
            return target
        options = by_suffix.get(target, set())
        return next(iter(options)) if not relative and len(options) == 1 else None

    graph: dict[str, set[str]] = {name: set() for name in names}
    for name, path in names.items():
        tree = trees[path] if trees is not None else ast.parse(
            (root / path).read_text(encoding="utf-8"), filename=path,
        )
        package = name if PurePosixPath(path).name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                targets = {resolve(a.name) for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    parts = package.split(".") if package else []
                    if node.level > len(parts):
                        raise ValueError("invalid-relative-import-level")
                    base = ".".join(parts[:len(parts) - node.level + 1])
                    base = f"{base}.{node.module}" if node.module else base
                else:
                    base = node.module or ""
                # A relative import of a sibling is not itself a package self-cycle.
                targets = {resolve(base, relative=bool(node.level))} if node.module else set()
                targets.update(
                    resolve(f"{base}.{a.name}", relative=bool(node.level))
                    for a in node.names if base and a.name != "*"
                )
            else:
                continue
            graph[name].update(target for target in targets if target is not None)
    return _strongly_connected(graph)


def _classify(
    nodes: list[dict], edges: list[dict], *, test_paths: set[str] | None = None,
) -> tuple[list[dict], list[dict], int]:
    """Split unreferenced nodes into candidates vs test-only-referenced.

    A node is a candidate only when no analyzed caller references it, it is
    production code, and it is not a module, dunder, `main`, or decorated
    (decorated nodes may be plugin/registry entrypoints). Expanded profiles
    use canonical inventory roles; only the legacy pilot uses path heuristics.
    """
    def is_test(path: str) -> bool:
        return _is_test_file(path) if test_paths is None else path in test_paths
    by_id = {n["id"]: n for n in nodes}
    incoming: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        incoming[edge["to"]].add(edge["from"])
    candidates: list[dict] = []
    test_only: list[dict] = []
    decorated_excluded = 0
    for nid in sorted(by_id):
        node = by_id[nid]
        if node["kind"] == "module" or is_test(node["file"]):
            continue
        callers = incoming.get(nid, set())
        if callers:
            if all(c in by_id and is_test(by_id[c]["file"]) for c in callers):
                test_only.append({"id": nid, "kind": node["kind"], "file": node["file"],
                                  "line": node["line"], "callers": sorted(callers)})
            continue
        name = nid.rsplit(".", 1)[-1]
        if (name.startswith("__") and name.endswith("__")) or name == "main":
            continue
        if node["decorated"]:
            decorated_excluded += 1
            continue
        candidates.append({"id": nid, "kind": node["kind"], "file": node["file"], "line": node["line"]})
    return candidates, test_only, decorated_excluded


def _safe_output_directory(path: Path) -> Path:
    path = path.absolute()
    if path.resolve() != path:
        raise ValueError("unsafe-advisory-output-path")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_output_file(path: Path) -> None:
    if path.parent.resolve() != path.parent or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("unsafe-advisory-output-path")


def _atomic_write(path: Path, content: str) -> None:
    _ensure_output_file(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".pyan3-", suffix=".tmp", delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(content)
        _ensure_output_file(path)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def scan(
    root: Path, output: Path, *, sha: str | None = None,
    scope: tuple[str, ...] = SCOPE, profile: str | None = None,
) -> dict:
    """Analyze selected committed bytes and write report-only evidence."""
    output = _safe_output_directory(output)
    raw_dir = _safe_output_directory(output / "raw")
    targets = (
        raw_dir / "pyan3-candidates.json", raw_dir / "pyan3-graph.json",
        output / "pyan3-advisory.md", output / "pyan3-advisory.json",
    )
    for target in targets:
        _ensure_output_file(target)
    status, detail = "ok", None
    valid_sha = sha if isinstance(sha, str) and _SHA.fullmatch(sha) else None
    manifest_digest = None
    nodes: list[dict] = []
    edges: list[dict] = []
    unresolved: list[dict] = []
    defines_count = 0
    import_cycles: list[list[str]] = []
    call_cycles: list[list[str]] = []
    candidates: list[dict] = []
    test_only: list[dict] = []
    decorated_excluded = 0
    names: list[str] = []
    trees: dict[str, ast.Module] = {}
    parse_failures: list[str] = []
    test_paths: set[str] | None = None
    try:
        if sha is not None and valid_sha is None:
            raise ValueError("invalid-head-sha")
        root = root.resolve(strict=True)
        observed_head = _head(root)
        if valid_sha is None:
            valid_sha = observed_head
        if valid_sha != observed_head:
            raise ValueError("checkout-head-mismatch")
        if profile is None:
            entries = _pilot_inventory(root, valid_sha, scope)
            names = list(entries)
            manifest_digest = sha256("".join(
                f"{oid}\0{name}\n" for name, oid in entries.items()
            ).encode("utf-8")).hexdigest()
        else:
            selected_sources = {}
            names, manifest_digest = tracked_python(
                root, valid_sha, profile, selected_sources=selected_sources,
            )
            entries = {name: item.blob for name, item in selected_sources.items()}
            test_paths = {name for name, item in selected_sources.items() if item.profile == "test"}
        files = [root / name for name in names]
        modules = _logical_modules(files, root)
        source_text: dict[str, str] = {}
        for name in names:
            try:
                text = _source_bytes(root, name, entries[name]).decode("utf-8")
                tree = ast.parse(text, filename=name)
                compile(tree, name, "exec")  # Check symbol/scope errors without running source.
                trees[name] = tree
                source_text[name] = text
            except (OSError, SyntaxError, UnicodeError, ValueError):
                parse_failures.append(name)
        if parse_failures or not trees:
            raise ValueError("incomplete-source-read-or-parse")
        visitor = _make_visitor([(source_text[name], key) for key, name in modules.items()], root)
        nodes, edges, unresolved, defines_count = _normalize(visitor, root, modules)
        import_cycles = _import_cycles(root, files, modules, trees=trees)
        call_graph: dict[str, set[str]] = defaultdict(set)
        for edge in edges:
            call_graph[edge["from"]].add(edge["to"])
        call_cycles = _strongly_connected(call_graph)
        candidates, test_only, decorated_excluded = _classify(nodes, edges, test_paths=test_paths)
        if profile is None:
            if _head(root) != valid_sha:
                raise ValueError("source-head-changed")
            for name, oid in entries.items():
                _source_bytes(root, name, oid)
            if _head(root) != valid_sha:
                raise ValueError("source-head-changed")
        elif tracked_python(root, valid_sha, profile)[1] != manifest_digest:
            raise ValueError("source-manifest-changed")
    except Exception as exc:  # Scanner failure is evidence, not gate authority.
        status, detail = "scanner-error", _safe_detail(exc)
        nodes, edges, unresolved = [], [], []
        import_cycles, call_cycles = [], []
        candidates, test_only = [], []
        defines_count = decorated_excluded = 0
    sha = valid_sha
    node_cap = MAX_NODES if profile is None else MAX_PROFILE_NODES
    edge_cap = MAX_EDGES if profile is None else MAX_PROFILE_EDGES
    graph_nodes = nodes[:node_cap]
    displayed = {node["id"] for node in graph_nodes}
    graph_edges = [
        edge for edge in edges if edge["from"] in displayed and edge["to"] in displayed
    ][:edge_cap]
    graph_counts = {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "exported_node_count": len(graph_nodes),
        "exported_edge_count": len(graph_edges),
    }
    evidence = {
        "schema": "agent-os-pyan3-advisory/1",
        "status": status,
        "detail": detail,
        "head_sha": sha,
        "tool": "pyan3",
        "version": VERSION,
        "scope": list(scope),
        "limitations": LIMITATIONS,
        "file_count": len(names),
        "parse_failures": parse_failures,
        **graph_counts,
        "defines_edge_count": defines_count,
        "unresolved_count": len(unresolved),
        "unresolved": unresolved[:MAX_UNRESOLVED],
        "unresolved_truncated": len(unresolved) > MAX_UNRESOLVED,
        "import_cycles": import_cycles[:MAX_CYCLES],
        "import_cycle_count": len(import_cycles),
        "import_cycles_truncated": len(import_cycles) > MAX_CYCLES,
        "call_cycles": call_cycles[:MAX_CYCLES],
        "call_cycle_count": len(call_cycles),
        "call_cycles_truncated": len(call_cycles) > MAX_CYCLES,
        "candidate_count": len(candidates),
        "candidates": candidates[:MAX_CANDIDATES],
        "candidates_truncated": len(candidates) > MAX_CANDIDATES,
        "test_only_count": len(test_only),
        "test_only_referenced": test_only[:MAX_CANDIDATES],
        "decorated_excluded_count": decorated_excluded,
    }
    reported_profile = "pilot" if profile is None else profile
    evidence.update(
        profile=reported_profile,
        manifest_sha256=manifest_digest, sources=names, parsed_files=len(trees),
        analysis_completeness="complete-scoped-input" if status == "ok" else "unobserved-or-incomplete",
    )
    if profile is not None:
        evidence["scope"] = [profile]
    _atomic_write(targets[0], json.dumps({
        "head_sha": sha, "profile": reported_profile, "status": status,
        "manifest_sha256": manifest_digest, "candidate_count": len(candidates),
        "candidates": candidates[:MAX_RAW_CANDIDATES], "truncated": len(candidates) > MAX_RAW_CANDIDATES,
    }, sort_keys=True) + "\n")
    _atomic_write(targets[1], json.dumps({
        "head_sha": sha, "status": status, "manifest_sha256": manifest_digest,
        "nodes": graph_nodes, "edges": graph_edges,
        **graph_counts,
        "nodes_truncated": len(graph_nodes) < len(nodes),
        "edges_truncated": len(graph_edges) < len(edges),
    }, indent=2 if profile is None else None, sort_keys=True) + "\n")
    lines = [
        "# Pyan3 advisory", "",
        f"- SHA: `{sha}`", f"- Tool: pyan3 {VERSION}", f"- Status: {status}",
        f"- Files: {len(names)}; nodes: {len(nodes)}; resolved edges: {len(edges)}; "
        f"unresolved edges: {len(unresolved)}",
        f"- Exported graph: {len(graph_nodes)} nodes; {len(graph_edges)} resolved edges",
        f"- Import cycles: {len(import_cycles)}; call cycles: {len(call_cycles)}",
        f"- Potentially disconnected candidates: {len(candidates)} (first {MAX_CANDIDATES} in JSON); "
        f"test-only referenced: {len(test_only)}; decorated excluded: {decorated_excluded}",
        "", "## Import cycles",
        *(["- " + " <-> ".join(c) for c in import_cycles[:MAX_CYCLES]] or ["- none detected"]),
        "", "## Potentially disconnected candidates",
        *([f"- `{c['id']}` ({c['file']}:{c['line']})" for c in candidates[:MAX_CANDIDATES]] or ["- none"]),
        "", LIMITATIONS, "",
        "Findings require human review under #1729 Wire-or-Retire; a candidate is "
        "not proven unreachable and no code deletion is authorized.", "",
    ]
    _atomic_write(targets[2], "\n".join(lines))
    _atomic_write(targets[3], json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("tmp/pyan3-advisory"))
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--sha")
    parser.add_argument("--profile", choices=PROFILES)
    args = parser.parse_args()
    try:
        result = scan(args.root, args.output, sha=args.sha, profile=args.profile)
    except Exception as exc:
        # An unsafe or unwritable destination cannot safely carry an artifact.
        result = {
            "schema": "agent-os-pyan3-advisory/1", "tool": "pyan3",
            "head_sha": args.sha if args.sha and _SHA.fullmatch(args.sha) else None,
            "status": "scanner-error", "detail": _safe_detail(exc),
            "analysis_completeness": "unobserved-or-incomplete",
        }
    print(json.dumps({k: v for k, v in result.items() if k not in ("candidates", "unresolved")}, sort_keys=True))
    # Advisory: findings and scanner errors never block other validation.
    return 0


if __name__ == "__main__":
    sys.exit(main())
