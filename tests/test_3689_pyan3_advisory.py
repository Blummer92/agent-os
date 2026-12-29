"""Tests for the #3689 Pyan3 advisory runner.

Graph-logic tests run offline with stub visitors; integration tests use the
real pinned Pyan3 on deterministic fixtures and skip when it is not installed.
"""
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.pyan3_advisory import (
    SCOPE,
    VERSION,
    _classify,
    _import_cycles,
    _pilot_inventory,
    _safe_detail,
    _strongly_connected,
    scan,
)


def test_safe_detail_redacts_host_paths_and_secrets() -> None:
    detail = _safe_detail(
        OSError(13, "Permission denied", "/home/runner/token.json")
    )
    assert "/home/runner" not in detail
    assert "[path]" in detail
    secret = _safe_detail(ValueError("token=abc123secret"))
    assert "abc123secret" not in secret


class _FakeNode:
    __hash__ = object.__hash__

    def __init__(self, namespace, name, flavor, defined, filename, lineno, decorated):
        self.namespace = namespace
        self.name = name
        self.flavor = flavor
        self.defined = defined
        self.filename = filename
        self.ast_node = SimpleNamespace(
            lineno=lineno, decorator_list=[object()] if decorated else [])


def _node(namespace, name, flavor="Flavor.FUNCTION", defined=True, filename="pkg/a.py",
          lineno=1, decorated=False):
    return _FakeNode(namespace, name, flavor, defined, filename, lineno, decorated)


class _Visitor:
    def __init__(self, nodes, uses):
        self.nodes = {}
        for node in nodes:
            self.nodes.setdefault(node.name, []).append(node)
        self.uses_edges = uses
        self.defines_edges = {}


def _patch_visitor(monkeypatch, visitor=None, exc=None):
    def fake(files, root):
        if exc is not None:
            raise exc
        return visitor

    monkeypatch.setattr("scripts.pyan3_advisory._make_visitor", fake)


def _commit(root):
    subprocess.check_call(["git", "init", "-q", str(root)])
    subprocess.check_call(["git", "-C", str(root), "add", "-A"])
    subprocess.check_call([
        "git", "-C", str(root), "-c", "user.name=QA", "-c", "user.email=qa@example.test",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture",
    ])
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def _write_pkg(root: Path) -> None:
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text(
        "import importlib\nimport pkg.b as b\nfrom pkg.b import helper as h\n\n"
        "def main():\n    b.work()\n    h()\n    helper_local()\n    unknown_dynamic()\n\n"
        "def helper_local():\n    return 42\n\n"
        "def unused_fn():\n    return 'nobody'\n\n"
        "def dynamic_caller():\n    mod = importlib.import_module('pkg.b')\n    return mod.work2()\n\n"
        "def cycle_x():\n    return cycle_y()\n\n"
        "def cycle_y():\n    return cycle_x()\n\n"
        "def test_only_target():\n    return 'tests only'\n\n"
        "REGISTRY = {}\n"
        "def register(fn):\n    REGISTRY[fn.__name__] = fn\n    return fn\n\n"
        "@register\ndef plugin_entry():\n    return 'registered'\n",
        encoding="utf-8")
    (root / "pkg" / "b.py").write_text(
        "import pkg.a as a\n\n"
        "def work():\n    return helper()\n\n"
        "def helper():\n    return work2()\n\n"
        "def work2():\n    return a is not None\n",
        encoding="utf-8")
    (root / "tests" / "test_a.py").write_text(
        "import pkg.a as a\n\ndef test_target():\n    assert a.test_only_target()\n",
        encoding="utf-8")


# --- pure graph logic (no Pyan3 required) ---

def test_scc_finds_cycle_self_loop_and_ignores_acyclic():
    graph = {"a": {"b"}, "b": {"a"}, "c": {"c"}, "d": {"a"}, "e": set()}
    assert _strongly_connected(graph) == [["a", "b"], ["c"]]


def test_import_cycles_from_ast(tmp_path):
    _write_pkg(tmp_path)
    files = sorted(tmp_path.rglob("*.py"))
    assert _import_cycles(tmp_path, files) == [["pkg.a", "pkg.b"]]


def test_classify_candidate_test_only_and_exclusions():
    nodes = [
        {"id": "pkg.a.used", "kind": "function", "file": "pkg/a.py", "line": 1, "decorated": False},
        {"id": "pkg.a.tested", "kind": "function", "file": "pkg/a.py", "line": 2, "decorated": False},
        {"id": "pkg.a.orphan", "kind": "function", "file": "pkg/a.py", "line": 3, "decorated": False},
        {"id": "pkg.a.plugin", "kind": "function", "file": "pkg/a.py", "line": 4, "decorated": True},
        {"id": "pkg.a.main", "kind": "function", "file": "pkg/a.py", "line": 5, "decorated": False},
        {"id": "tests.test_a.t", "kind": "function", "file": "tests/test_a.py", "line": 1, "decorated": False},
    ]
    edges = [
        {"from": "pkg.a.used", "to": "pkg.a.used", "type": "uses"},
        {"from": "pkg.a.main", "to": "pkg.a.used", "type": "uses"},
        {"from": "tests.test_a.t", "to": "pkg.a.tested", "type": "uses"},
    ]
    candidates, test_only, decorated = _classify(nodes, edges)
    assert [c["id"] for c in candidates] == ["pkg.a.orphan"]
    assert [t["id"] for t in test_only] == ["pkg.a.tested"]
    assert decorated == 1


def test_scan_scanner_failure_is_evidence_not_fatal(tmp_path, monkeypatch):
    _write_pkg(tmp_path)
    _patch_visitor(monkeypatch, exc=RuntimeError("boom"))
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg", "tests"))
    assert result["status"] == "scanner-error"
    assert "boom" in result["detail"]
    assert json.loads((tmp_path / "out" / "pyan3-advisory.json").read_text())["status"] == "scanner-error"
    assert (tmp_path / "out" / "pyan3-advisory.md").exists()


def test_scan_missing_tool_is_scanner_error(tmp_path, monkeypatch):
    _write_pkg(tmp_path)
    _patch_visitor(monkeypatch, exc=ImportError("No module named 'pyan'"))
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg", "tests"))
    assert result["status"] == "scanner-error"


def test_scan_truncates_large_candidate_set(tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    nodes = [_node("pkg.a", f"fn{i}", filename=str(tmp_path / "pkg" / "a.py")) for i in range(105)]
    _patch_visitor(monkeypatch, visitor=_Visitor(nodes, {}))
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg",))
    assert result["candidate_count"] == 105
    assert len(result["candidates"]) == 100
    assert result["candidates_truncated"]
    raw = json.loads((tmp_path / "out/raw/pyan3-candidates.json").read_text())
    assert raw["candidate_count"] == len(raw["candidates"]) == 105
    assert not raw["truncated"]


def test_scan_stub_graph_edges_and_unresolved(tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    caller = _node("pkg.a", "main", filename=str(tmp_path / "pkg" / "a.py"))
    callee = _node("pkg.a", "work", filename=str(tmp_path / "pkg" / "a.py"))
    ghost = _node("*", "mystery", flavor="Flavor.UNKNOWN", defined=False)
    _patch_visitor(monkeypatch, visitor=_Visitor([caller, callee], {caller: {callee, ghost}}))
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg",))
    assert result["status"] == "ok"
    assert result["edge_count"] == 1
    assert result["unresolved"] == [{"from": "pkg.a.main", "target": "*.mystery"}]
    assert result["version"] == VERSION
    assert result["head_sha"] == head


def test_scan_dedupes_bare_unresolved_duplicate_of_resolved_edge(tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    caller = _node("pkg.a", "main", filename=str(tmp_path / "pkg" / "a.py"))
    callee = _node("pkg.a", "work", filename=str(tmp_path / "pkg" / "a.py"))
    bare_dup = _node(None, "work", flavor="Flavor.UNKNOWN", defined=False)
    bare_kept = _node(None, "other", flavor="Flavor.UNKNOWN", defined=False)
    _patch_visitor(monkeypatch, visitor=_Visitor([caller, callee], {caller: {callee, bare_dup, bare_kept}}))
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg",))
    assert result["unresolved"] == [{"from": "pkg.a.main", "target": "other"}]
    assert result["unresolved_count"] == 1


# --- real Pyan3 integration on deterministic fixtures ---

def test_real_pyan_fixture_end_to_end(tmp_path):
    pytest.importorskip("pyan", reason="pyan3 not installed in this environment")
    from importlib.metadata import version

    if version("pyan3") != VERSION:
        pytest.skip(f"pinned pyan3 {VERSION} not installed")
    _write_pkg(tmp_path)
    head = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg", "tests"))
    assert result["status"] == "ok"
    assert result["file_count"] == 3
    graph = json.loads((tmp_path / "out" / "raw" / "pyan3-graph.json").read_text())
    edge_pairs = {(e["from"], e["to"]) for e in graph["edges"]}
    # direct call and import alias both resolve to real edges
    assert ("pkg.a.main", "pkg.b.work") in edge_pairs
    assert ("pkg.a.main", "pkg.b.helper") in edge_pairs
    assert ("pkg.a.main", "pkg.a.helper_local") in edge_pairs
    # cycles: import cycle and call cycle are distinct findings
    assert result["import_cycles"] == [["pkg.a", "pkg.b"]]
    assert ["pkg.a.cycle_x", "pkg.a.cycle_y"] in result["call_cycles"]
    # unresolved dynamic/unresolvable calls are recorded, not hidden
    targets = {u["target"] for u in result["unresolved"]}
    assert "unknown_dynamic" in targets
    assert result["unresolved_count"] >= 2
    # disconnected candidate, test-only reference, decorated plugin are distinct
    candidate_ids = {c["id"] for c in result["candidates"]}
    assert "pkg.a.unused_fn" in candidate_ids
    assert "pkg.a.test_only_target" not in candidate_ids
    assert "pkg.a.plugin_entry" not in candidate_ids
    assert [t["id"] for t in result["test_only_referenced"]] == ["pkg.a.test_only_target"]
    assert result["decorated_excluded_count"] == 1
    # advisory language: candidates are never asserted unreachable
    assert "not proof of runtime unreachability" in result["limitations"]
    report = (tmp_path / "out" / "pyan3-advisory.md").read_text()
    assert "#1729" in report


@pytest.mark.parametrize("changed, expected", [
    ("untracked", "ok"), ("dirty", "scanner-error"), ("wrong-head", "scanner-error"),
    ("upper-head", "scanner-error"), ("scope-error", "scanner-error"),
])
def test_pilot_evidence_is_bound_to_committed_selected_python(tmp_path, monkeypatch, changed, expected):
    _write_pkg(tmp_path)
    sha = _commit(tmp_path)
    caller = _node("pkg.a", "probe")
    _patch_visitor(monkeypatch, visitor=_Visitor([caller], {}))
    if changed == "untracked":
        (tmp_path / "pkg" / "extra.py").write_text("not valid Python syntax")
    if changed == "dirty":
        (tmp_path / "pkg" / "a.py").write_text("pass\n")
    if changed == "wrong-head":
        sha = "8" * 40
    if changed == "upper-head":
        sha = "A" * 40
    if changed == "scope-error":
        (tmp_path / "pkg" / "a.py").write_text("return 42\n")
        sha = _commit(tmp_path)
    result = scan(tmp_path, tmp_path / "out", sha=sha, scope=("pkg", "tests"))
    assert result["status"] == expected, result
    if expected == "ok":
        assert result["sources"] == ["pkg/a.py", "pkg/b.py", "tests/test_a.py"]
        assert result["parsed_files"] == 3
        assert result["analysis_completeness"] == "complete-scoped-input"
        from scripts.advisory_evidence_guard import classify

        status, detail = classify("pyan3", tmp_path / "out/pyan3-advisory.json", sha)
        assert status == "ok", detail
        assert result["profile"] == "pilot"
        assert result["scope"] == ["pkg", "tests"]
        assert json.loads((tmp_path / "out/raw/pyan3-candidates.json").read_text())["candidate_count"] == 1
    else:
        assert result["candidate_count"] == result["node_count"] == 0
        assert result["analysis_completeness"] == "unobserved-or-incomplete"
        if changed == "upper-head":
            assert result["head_sha"] is None


def test_pilot_rechecks_selected_worktree_after_analysis(tmp_path, monkeypatch):
    _write_pkg(tmp_path)
    sha = _commit(tmp_path)
    caller = _node("pkg.a", "probe")

    def scanner(_sources, _root):
        (tmp_path / "pkg" / "a.py").write_text("pass\n")
        return _Visitor([caller], {})

    monkeypatch.setattr("scripts.pyan3_advisory._make_visitor", scanner)
    result = scan(tmp_path, tmp_path / "out", sha=sha, scope=("pkg",))
    assert result["status"] == "scanner-error"
    assert "python-source-blob-mismatch" in result["detail"]
    assert result["candidate_count"] == 0


@pytest.mark.parametrize("delta", [{"filename": "pkg/b.py"}, {"lineno": 5}])
def test_normalized_id_with_distinct_source_location_abstains(tmp_path, delta):
    from scripts.pyan3_advisory import _normalize
    nodes = [_node("pkg.a", "same"), _node("pkg.a", "same", **delta)]
    with pytest.raises(ValueError, match="ambiguous-normalized-node-id"):
        _normalize(_Visitor(nodes, {}), tmp_path, {"pkg.a": "pkg/a.py", "pkg.b": "pkg/b.py"})


def test_normalized_scope_and_unknown_edge_endpoints(tmp_path):
    from scripts.pyan3_advisory import _normalize
    selected = _node("pkg.a", "selected")
    outside = _node("pkg.outside", "outside", filename="pkg/outside.py")
    absent = _node("pkg.a", "absent", filename="")
    arg = _node("pkg.a", "^^^argument^^^")
    missing_endpoint = _node("pkg.a", "omitted-from-graph")
    alias_of_selected = _node("pkg.a", "selected")
    nodes, edges, unresolved, _ = _normalize(
        _Visitor([selected, outside, arg, absent], {selected: {
            outside, absent, selected, arg, missing_endpoint, alias_of_selected,
        }, outside: {selected}}), tmp_path, {"pkg.a": "pkg/a.py"},
    )
    assert [n["id"] for n in nodes] == ["pkg.a.selected"]
    assert edges == []
    assert {u["target"] for u in unresolved} == {
        "pkg.a.absent", "pkg.a.omitted-from-graph", "pkg.outside.outside",
    }
    with pytest.raises(ValueError, match="empty-normalized-graph"):
        _normalize(_Visitor([outside, absent], {}), tmp_path, {"pkg.a": "pkg/a.py"})


def test_test_only_requires_all_callers_known(tmp_path):
    production = {"file": "pkg/a.py", "kind": "function", "line": 1, "decorated": False}
    nodes = [dict(production, id=a) for a in ("found", "mixed", "unknown")]
    nodes.append(dict(production, id="test", file="e2e/check.py"))
    _, solely, _ = _classify(nodes, [
        {"from": "test", "to": "found"},
        {"from": "test", "to": "mixed"}, {"from": "not-observed", "to": "mixed"},
        {"from": "not-observed", "to": "unknown"},
    ], test_paths={"e2e/check.py"})
    assert [(r["id"], r["kind"]) for r in solely] == [("found", "function")]


def test_only_unique_suffix_and_valid_relative_imports(tmp_path):
    files = {
        "src/package/__init__.py": "from . import child\n",
        "src/package/child.py": "from package.child import marker\n",
        "alpha/leaf.py": "import consumer\n",
        "beta/leaf.py": "pass\n",
        "src/consumer.py": "import leaf\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    paths = sorted(tmp_path.rglob("*.py"))
    assert _import_cycles(tmp_path, paths) == [["package.child"]]
    paths.remove(tmp_path / "beta/leaf.py")
    assert _import_cycles(tmp_path, paths) == [["alpha.leaf", "consumer"], ["package.child"]]
    (tmp_path / "src/package/child.py").write_text("from ...root import item\n")
    with pytest.raises(ValueError, match="invalid-relative-import-level"):
        _import_cycles(tmp_path, paths)


def test_pinned_native_package_descriptors_and_clean_paths(tmp_path):
    from importlib.metadata import version
    pytest.importorskip("pyan")
    assert version("pyan3") == VERSION
    pkg = tmp_path / "src" / "package"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .work import A\n")
    (pkg / "work.py").write_text(
        "class A:\n"
        "    @staticmethod\n    def static(): return 1\n"
        "    @classmethod\n    def klass(cls): return 2\n"
        "    @property\n    def value(self): return 3\n"
        "    def instance(self): return 4\n"
        "def call(): return A.static() + A.klass() + A().value\n"
    )
    sha = _commit(tmp_path)
    results = [
        scan(tmp_path, tmp_path / "pilot", sha=sha, scope=("src",)),
        scan(tmp_path, tmp_path / "expanded", sha=sha, profile="production"),
    ]
    assert all(r["status"] == "ok" for r in results), results
    graphs = [json.loads((tmp_path / name / "raw/pyan3-graph.json").read_text()) for name in ("pilot", "expanded")]
    assert graphs[0]["nodes"] == graphs[1]["nodes"]
    by_id = {row["id"]: row for row in graphs[0]["nodes"]}
    assert by_id["package"]["file"] == "src/package/__init__.py"
    assert by_id["package.work.A.static"]["kind"] == "staticmethod"
    assert by_id["package.work.A.klass"]["kind"] == "classmethod"
    assert by_id["package.work.A.value"]["kind"] == "method"
    assert by_id["package.work.A.value"]["decorated"]
    assert by_id["package.work.A.instance"]["kind"] == "method"
    assert all(".__init__" not in row["id"] for row in graphs[0]["nodes"])


def test_raw_counts_keep_cycle_export_truncation_separate(tmp_path, monkeypatch):
    from scripts import pyan3_advisory as pyan
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("from pkg.a import alias\n")
    (pkg / "b.py").write_text("import pkg.b\n")
    head = _commit(tmp_path)
    caller, callee = _node("pkg.a", "first"), _node("pkg.a", "second")
    _patch_visitor(monkeypatch, visitor=_Visitor([caller, callee], {caller: {callee}, callee: {caller}}))
    monkeypatch.setattr(pyan, "MAX_CYCLES", 1)
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("pkg",))
    assert result["status"] == "ok", result
    assert result["import_cycles"] == [["pkg.a"]]
    assert result["import_cycles_truncated"] and result["import_cycle_count"] == 2
    assert result["call_cycles"] == [["pkg.a.first", "pkg.a.second"]]
    assert not result["call_cycles_truncated"] and result["call_cycle_count"] == 1
    assert result["analysis_completeness"] == "complete-scoped-input"


def test_output_symlink_refused_and_cli_failure_structured(tmp_path, monkeypatch, capsys):
    import sys
    from scripts import pyan3_advisory as pyan
    standing = tmp_path / "standing"
    standing.mkdir()
    keep = standing / "keep"
    keep.write_text("unchanged")
    out = tmp_path / "out"
    out.symlink_to(standing, target_is_directory=True)
    monkeypatch.setattr(sys, "argv", ["pyan3_advisory", "--root", str(tmp_path), "--output", str(out)])
    assert pyan.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "scanner-error"
    out.unlink()
    out.mkdir()
    (out / "pyan3-advisory.json").symlink_to(keep)
    assert pyan.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "scanner-error"
    assert keep.read_text() == "unchanged"
    assert not (out / "raw/pyan3-graph.json").exists()


def test_atomic_failure_preserves_existing_complete_bytes(tmp_path, monkeypatch):
    from scripts import pyan3_advisory as pyan
    target = tmp_path / "existing.json"
    target.write_text('{"previous": true}\n')

    def fail(_source, _target):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(pyan.os, "replace", fail)
    with pytest.raises(OSError, match="simulated replace failure"):
        pyan._atomic_write(target, '{"next": true}\n')
    assert json.loads(target.read_text()) == {"previous": True}
    assert list(tmp_path.iterdir()) == [target]


def test_safe_detail_shortens_at_word_boundary():
    detail = _safe_detail(ValueError(("word " * 60) + "inaccessible"))
    assert len(detail) <= 240
    assert re.fullmatch(r"ValueError:( word)+\.\.\.", detail)


def test_git_commands_do_not_inherit_git_environment(tmp_path, monkeypatch):
    from scripts import pyan3_advisory as pyan
    monkeypatch.setenv("GIT_DIR", "different")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "8")
    seen = {}

    def fake(_command, **kwargs):
        seen.update(kwargs)
        return b"ok\n"

    monkeypatch.setattr(pyan.subprocess, "check_output", fake)
    assert pyan._git(tmp_path, "rev-parse", "HEAD") == b"ok\n"
    assert "GIT_DIR" not in seen["env"] and "GIT_CONFIG_COUNT" not in seen["env"]
    assert seen["env"]["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert seen["timeout"] == 20


def test_module_and_package_identity_collision_refuses(tmp_path, monkeypatch):
    src = tmp_path / "src"
    (src / "same").mkdir(parents=True)
    (src / "same.py").write_text("pass\n")
    (src / "same/__init__.py").write_text("pass\n")
    head = _commit(tmp_path)
    monkeypatch.setattr("scripts.pyan3_advisory._make_visitor", lambda *_: pytest.fail("ambiguous sources reached scanner"))
    result = scan(tmp_path, tmp_path / "out", sha=head, scope=("src",))
    assert result["status"] == "scanner-error"
    assert "ambiguous-logical-python-module" in result["detail"]


def test_default_inventory_includes_committed_scheduler_sources(tmp_path):
    for path in (
        "scripts/agent_os_issue_acceptance/validation.py",
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/host.py",
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py",
    ):
        source = tmp_path / path
        source.parent.mkdir(parents=True)
        source.write_text("def run():\n    return None\n")
    head = _commit(tmp_path)
    inventory = _pilot_inventory(tmp_path, head, SCOPE)
    assert "08_Tooling/workflow-scheduler/src/workflow_scheduler/execution/executor.py" in inventory
