import json
from pathlib import Path
import subprocess

import pytest

from scripts import agent_os_ci_python_quality as quality
from scripts.agent_os_static_scan_scope import tracked_python
from scripts.pyan3_advisory import scan


def repository(root, files):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=fixture@example.invalid",
         "-c", "user.name=QA", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture"],
        check=True,
    )
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


@pytest.fixture
def inputs(tmp_path):
    return repository(tmp_path, {
        "08_Tooling/sample/src/sample/core.py": (
            "def live():\n    return 10\n\n"
            "def tested_only():\n    return 20\n\n"
            "def unused():\n    return 30\n"
        ),
        "src/consumer/main.py": (
            "from sample.core import live as alias\n\n"
            "def main():\n    return alias()\n"
        ),
        "tests/test_sample.py": (
            "from sample.core import tested_only\n\n"
            "def test_target():\n    assert tested_only() == 20\n"
        ),
        "tests/fixtures/shape.py": "this is fixture data, not importable Python\n",
        "scripts/generated/data.py": "this is generated data\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })


def test_exact_scope_roles_and_untracked_exclusion(tmp_path, inputs):
    (tmp_path / "scripts/untracked.py").write_text("import os\n")
    fs, digest = tracked_python(tmp_path, inputs, "production")
    assert fs == ["08_Tooling/sample/src/sample/core.py", "src/consumer/main.py"]
    both, digest2 = tracked_python(tmp_path, inputs, "production-with-tests")
    assert both == fs + ["tests/test_sample.py"]
    assert digest != digest2


def test_grafted_index_cannot_hide_a_changed_source(tmp_path, inputs):
    path = "src/consumer/main.py"
    subprocess.run(["git", "-C", str(tmp_path), "update-index", "--skip-worktree", path], check=True)
    (tmp_path / path).write_text("import pathlib\n")
    with pytest.raises(ValueError, match="python-source-blob-mismatch"):
        tracked_python(tmp_path, inputs, "production")
    result = scan(tmp_path, tmp_path / "out", sha=inputs, profile="production")
    assert result["status"] == "scanner-error"
    assert result["analysis_completeness"] == "unobserved-or-incomplete"


def test_pyan3_cross_distribution_alias_and_test_caller(tmp_path, inputs):
    pytest.importorskip("pyan")
    out = tmp_path / "out"
    r = scan(tmp_path, out, sha=inputs, profile="production-with-tests")
    assert r["status"] == "ok", r.get("detail")
    assert r["parsed_files"] == r["file_count"] == 3
    graph = json.loads((out / "raw" / "pyan3-graph.json").read_bytes())
    edges = {(e["from"], e["to"]) for e in graph["edges"]}
    assert ("consumer.main.main", "sample.core.live") in edges
    assert ("tests.test_sample.test_target", "sample.core.tested_only") in edges
    assert {c["id"] for c in r["test_only_referenced"]} == {"sample.core.tested_only"}
    candidates = {c["id"]: c for c in r["candidates"]}
    assert candidates["sample.core.unused"]["file"] == "08_Tooling/sample/src/sample/core.py"
    assert "sample.core.live" not in candidates


def test_pyan_expanded_profiles_keep_canonical_test_roles(tmp_path):
    pytest.importorskip("pyan")
    sha = repository(tmp_path, {
        "src/demo.py": (
            "def only_e2e():\n    return 1\n\n"
            "def mixed():\n    return 2\n"
        ),
        "e2e/check.py": (
            "from demo import only_e2e, mixed\n\n"
            "def verify():\n    return only_e2e() + mixed()\n"
        ),
        "testing/probe.py": (
            "from demo import mixed\n\n"
            "def production_probe():\n    return mixed()\n"
        ),
    })
    both = scan(tmp_path, tmp_path / "both", sha=sha, profile="production-with-tests")
    assert both["status"] == "ok", both["detail"]
    assert both["sources"] == ["e2e/check.py", "src/demo.py", "testing/probe.py"]
    assert {row["id"]: row["callers"] for row in both["test_only_referenced"]} == {
        "demo.only_e2e": ["e2e.check.verify"],
    }
    assert {row["id"] for row in both["candidates"]} == {"testing.probe.production_probe"}

    production = scan(tmp_path, tmp_path / "production", sha=sha, profile="production")
    assert production["status"] == "ok", production["detail"]
    assert production["sources"] == ["src/demo.py", "testing/probe.py"]
    assert production["test_only_referenced"] == []
    assert {row["id"] for row in production["candidates"]} == {
        "demo.only_e2e", "testing.probe.production_probe",
    }


def test_pyan_wide_source_parse_failure_refuses(tmp_path):
    sha = repository(tmp_path, {"src/invalid.py": "not Python on this line\n"})
    r = scan(tmp_path, tmp_path / "out", sha=sha, profile="production")
    assert r["status"] == "scanner-error"
    assert r["parse_failures"] == ["src/invalid.py"]
    assert r["node_count"] == 0


def test_vulture_real_line_count_output(tmp_path, monkeypatch):
    pytest.importorskip("vulture")
    sha = repository(tmp_path, {
        "src/module.py": "import os\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })
    monkeypatch.chdir(tmp_path)
    r = quality.build_report(sha, 1, 1, vulture_profile="production")
    assert r["status"] == "findings"
    assert r["tools"]["vulture"]["finding_count"] == 1
    assert "90% confidence, 1 line" in r["tools"]["vulture"]["diagnostics"]
    assert set(r["tools"]) == {"vulture"}


def test_vulture_mixed_syntax_and_findings_is_incomplete(tmp_path, monkeypatch):
    pytest.importorskip("vulture")
    sha = repository(tmp_path, {
        "src/module.py": "import os\n",
        "tests/test_invalid.py": "not Python on this line\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })
    monkeypatch.chdir(tmp_path)
    r = quality.build_report(sha, 1, 1, vulture_profile="production-with-tests")
    assert r["status"] == "scanner-error"
    assert "invalid syntax" in r["tools"]["vulture"]["diagnostics"]


def test_stale_git_sha_abstains_before_scanner(tmp_path, inputs, monkeypatch):
    def unexpected(*args):
        pytest.fail("stale revision reached scanner")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(quality, "run_check", unexpected)
    r = quality.build_report("a" * 40, 1, 1, vulture_profile="production")
    assert r["status"] == "scanner-error"
    assert not r["tools"]


def test_dynamic_dispatch_does_not_turn_candidate_into_authority(tmp_path):
    pytest.importorskip("pyan")
    sha = repository(tmp_path, {
        "src/registry.py": (
            "def dynamic_entry():\n    return 17\n\n"
            "def dispatch(name):\n    return globals()[name]()\n"
        ),
    })
    r = scan(tmp_path, tmp_path / "out", sha=sha, profile="production")
    assert r["status"] == "ok"
    assert "not proof of runtime unreachability" in r["limitations"]
    assert "never alone authorizes deletion" in r["limitations"]
    assert any(c["id"] == "registry.dynamic_entry" for c in r["candidates"])


def test_vulture_cannot_accept_warning_or_wrong_path_as_clean():
    from unittest.mock import patch

    def result(*args, stdout, **kwargs):
        stdout.write(b"outside.py:1: unused import 'os' (90% confidence, 1 line)\n")
        return subprocess.CompletedProcess(args, 3)
    with patch.object(quality.importlib.metadata, "version", return_value="2.16"), patch.object(
        quality.subprocess, "run", side_effect=result
    ):
        r = quality.run_check("vulture", "2.16", ["inside.py"])
    assert r["status"] == "scanner-error"
    assert r["reason_code"] == "scanner-exit-unexpected"


def test_pyan_pilot_graph_edges_reference_only_exported_nodes(tmp_path, monkeypatch):
    from scripts import pyan3_advisory as pyan

    sha = repository(tmp_path, {"src/sample.py": "pass\n"})
    nodes = [
        {"id": f"sample.n{i:04d}", "kind": "module", "file": "src/sample.py"}
        for i in range(5_001)
    ]
    surviving = {"from": nodes[0]["id"], "to": nodes[1]["id"]}
    dangling = {"from": nodes[0]["id"], "to": nodes[-1]["id"]}
    monkeypatch.setattr(pyan, "_make_visitor", lambda *_: object())
    monkeypatch.setattr(pyan, "_normalize", lambda *_: (nodes, [dangling, surviving], [], 0))

    out = tmp_path / "out"
    result = scan(tmp_path, out, sha=sha, scope=("src",))
    graph = json.loads((out / "raw" / "pyan3-graph.json").read_bytes())
    assert result["status"] == "ok"
    assert graph["edges"] == [surviving], "every exported edge must reference two exported nodes"
    assert graph["node_count"] == result["node_count"] == 5_001
    assert graph["edge_count"] == result["edge_count"] == 2
    assert graph["exported_node_count"] == result["exported_node_count"] == len(graph["nodes"]) == 5_000
    assert graph["exported_edge_count"] == result["exported_edge_count"] == 1
    assert graph["nodes_truncated"] and graph["edges_truncated"]
