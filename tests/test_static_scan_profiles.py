from importlib import metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

from scripts import agent_os_ci_python_quality as quality
from scripts import pyan3_advisory as pyan
from scripts.agent_os_ci_source_inventory import discover
from scripts.agent_os_static_scan_scope import tracked_python
from scripts.pyan3_advisory import scan


def repository(root, files):
    """Create the checked-out fixture without borrowing host Git config or time."""
    with TemporaryDirectory(prefix="static-fixture-home-") as home:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            HOME=home, XDG_CONFIG_HOME=home, GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
            GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
        )
        subprocess.run(
            ["git", "init", "-q", "-b", "fixture", "--template=", str(root)],
            env=env, timeout=15, check=True,
        )
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "-A"], env=env, timeout=15, check=True)
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.email=fixture@example.invalid",
             "-c", "user.name=QA", "-c", f"core.hooksPath={os.devnull}", "commit", "-qm", "fixture"],
            env=env, timeout=15, check=True,
        )
        return subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], env=env, timeout=15, text=True,
        ).strip()


def require_pinned_pyan():
    try:
        version = metadata.version("pyan3")
    except metadata.PackageNotFoundError:
        pytest.skip("native pyan3 distribution metadata is unavailable")
    if version != pyan.VERSION:
        pytest.skip(f"native pyan3 {pyan.VERSION} required, found {version}")
    pytest.importorskip("pyan")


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
        # These .py suffixes do not make fixture data or generated output scanner inputs.
        "tests/fixtures/shape.py": "this is fixture data, not importable Python\n",
        "scripts/generated/data.py": "this is generated data\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })


def test_exact_scope_roles_and_untracked_exclusion(tmp_path, inputs):
    fs, digest = tracked_python(tmp_path, inputs, "production")
    both, digest2 = tracked_python(tmp_path, inputs, "production-with-tests")
    # Untracked files are outside the committed inventory, even under a source path.
    (tmp_path / "scripts/untracked.py").write_text("import os\n", encoding="utf-8")
    assert tracked_python(tmp_path, inputs, "production") == (fs, digest)
    assert tracked_python(tmp_path, inputs, "production-with-tests") == (both, digest2)
    assert fs == ["08_Tooling/sample/src/sample/core.py", "src/consumer/main.py"]
    assert both == sorted([*fs, "tests/test_sample.py"])
    assert digest != digest2


def test_grafted_index_cannot_hide_a_changed_source(tmp_path, inputs):
    path = "src/consumer/main.py"
    subprocess.run(["git", "-C", str(tmp_path), "update-index", "--skip-worktree", path], check=True)
    (tmp_path / path).write_text("import pathlib\n")
    with pytest.raises(ValueError, match="python-source-blob-mismatch"):
        tracked_python(tmp_path, inputs, "production")
    result = scan(tmp_path, tmp_path / "out", sha=inputs, profile="production")
    assert result["status"] == "scanner-error"
    assert "python-source-blob-mismatch" in result["detail"]
    assert result["analysis_completeness"] == "unobserved-or-incomplete"
    assert result["node_count"] == result["edge_count"] == 0


def test_pyan3_cross_distribution_alias_and_test_caller(tmp_path, inputs):
    require_pinned_pyan()
    out = tmp_path / "out"
    r = scan(tmp_path, out, sha=inputs, profile="production-with-tests")
    assert r["status"] == "ok", r.get("detail")
    assert r["parsed_files"] == r["file_count"] == 3
    graph = json.loads((out / "raw" / "pyan3-graph.json").read_bytes())
    edges = {(e["from"], e["to"]) for e in graph["edges"]}
    assert ("consumer.main.main", "sample.core.live") in edges
    assert ("tests.test_sample.test_target", "sample.core.tested_only") in edges
    by_id = {node["id"]: node for node in graph["nodes"]}
    assert by_id["sample.core.live"]["kind"] == "function"
    assert by_id["sample.core.live"]["line"] == 1
    assert r["test_only_referenced"] == [{
        "id": "sample.core.tested_only", "kind": "function", "file": "08_Tooling/sample/src/sample/core.py",
        "line": 4, "callers": ["tests.test_sample.test_target"],
    }]
    candidates = {c["id"]: c for c in r["candidates"]}
    assert candidates["sample.core.unused"] == {
        "id": "sample.core.unused", "kind": "function",
        "file": "08_Tooling/sample/src/sample/core.py", "line": 7,
    }
    assert not {"sample.core.live", "sample.core.tested_only", "tests.test_sample.test_target"} & candidates.keys()


def test_pyan_expanded_profiles_keep_canonical_test_roles(tmp_path, monkeypatch):
    require_pinned_pyan()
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
    # Expanded profiles take these roles from the canonical inventory, not path-name heuristics.
    roles = {item.path: item.profile for item in discover(tmp_path, sha).files}
    assert roles["testing/probe.py"] == "production"
    assert roles["e2e/check.py"] == "test"
    from scripts import agent_os_ci_source_inventory as inventory

    tree_walks = []
    real_git = inventory._git

    def observed_git(root, *args):
        if args and args[0] == "ls-tree":
            tree_walks.append(args[-1])
        return real_git(root, *args)

    monkeypatch.setattr(inventory, "_git", observed_git)
    both = scan(tmp_path, tmp_path / "both", sha=sha, profile="production-with-tests")
    assert both["status"] == "ok", both["detail"]
    # The first pass feeds both source selection and test roles; the second
    # independently checks no selected working-tree bytes changed.
    assert tree_walks == [sha, sha]
    assert both["sources"] == ["e2e/check.py", "src/demo.py", "testing/probe.py"]
    assert {row["id"]: row["callers"] for row in both["test_only_referenced"]} == {
        "demo.only_e2e": ["e2e.check.verify"],
    }
    assert {row["id"] for row in both["candidates"]} == {"testing.probe.production_probe"}
    # A mixed caller is not mislabeled as test-only or disconnected.
    assert not any(row["id"] == "demo.mixed" for row in both["test_only_referenced"] + both["candidates"])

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
    assert "incomplete-source-read-or-parse" in r["detail"]
    assert r["analysis_completeness"] == "unobserved-or-incomplete"
    assert r["node_count"] == r["parsed_files"] == 0


def test_vulture_real_line_count_output(tmp_path):
    pytest.importorskip("vulture")
    sha = repository(tmp_path, {
        "src/module.py": "import os\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })
    r = quality.build_report(head=sha, run_id=1, attempt=1, vulture_profile="production", root=tmp_path)
    assert r["status"] == "findings"
    assert r["tools"]["vulture"]["finding_count"] == 1
    assert "90% confidence, 1 line" in r["tools"]["vulture"]["diagnostics"]
    assert set(r["tools"]) == {"vulture"}


def test_vulture_mixed_syntax_and_findings_is_incomplete(tmp_path):
    pytest.importorskip("vulture")
    sha = repository(tmp_path, {
        "src/module.py": "import os\n",
        "tests/test_invalid.py": "not Python on this line\n",
        quality.CONFIG: "[tool.vulture]\nmin_confidence=90\nsort_by_size=true\n",
        quality.REQUIREMENTS: "vulture==2.16\n",
    })
    r = quality.build_report(
        head=sha, run_id=1, attempt=1, vulture_profile="production-with-tests", root=tmp_path,
    )
    assert r["status"] == "scanner-error"
    assert "invalid syntax" in r["tools"]["vulture"]["diagnostics"]


def test_stale_git_sha_abstains_before_scanner(tmp_path, inputs, monkeypatch):
    def unexpected(*args):
        pytest.fail("stale revision reached scanner")
    monkeypatch.setattr(quality, "run_check", unexpected)
    r = quality.build_report(head="a" * 40, run_id=1, attempt=1, vulture_profile="production", root=tmp_path)
    assert r["status"] == "scanner-error"
    assert r["reason_code"] == "invalid-checkout"
    assert not r["tools"]


def test_dynamic_dispatch_does_not_turn_candidate_into_authority(tmp_path):
    require_pinned_pyan()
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
    candidates = {row["id"]: row for row in r["candidates"]}
    assert candidates["registry.dynamic_entry"]["kind"] == "function"
    assert candidates["registry.dynamic_entry"]["line"] == 1
    assert "registry.dispatch" in candidates


@pytest.mark.parametrize(("exit_code", "payload", "status", "count"), [
    (0, b"", "clean", 0),
    (0, b"warning: partial scan\n", "scanner-error", None),
    (3, b"outside.py:1: unused import 'os' (90% confidence, 1 line)\n", "scanner-error", None),
    (3, b"inside.py:3: unused import 'os' (90% confidence, 1 line)\n", "findings", 1),
    (1, b"inside.py:3: unused import 'os' (90% confidence, 1 line)\n", "scanner-error", None),
])
def test_vulture_result_must_match_exit_and_source_scope(monkeypatch, exit_code, payload, status, count):
    def result(args, *, stdout, **kwargs):
        if stdout == subprocess.PIPE:
            return subprocess.CompletedProcess(args, exit_code, stdout=payload)
        stdout.write(payload)
        return subprocess.CompletedProcess(args, exit_code)

    monkeypatch.setattr(quality.importlib.metadata, "version", lambda _: "2.16")
    monkeypatch.setattr(quality.subprocess, "run", result)
    r = quality.run_check("vulture", "2.16", ["inside.py"])
    assert r["status"] == status
    assert r["finding_count"] == count
    assert r["diagnostics"] == payload.decode()
    assert r["reason_code"] == ("scanner-exit-unexpected" if status == "scanner-error" else None)


def test_pyan_pilot_graph_edges_reference_only_exported_nodes(tmp_path, monkeypatch):
    sha = repository(tmp_path, {"src/sample.py": "pass\n"})
    node_cap = pyan.MAX_NODES
    nodes = [
        {"id": f"sample.n{i:04d}", "kind": "module", "file": "src/sample.py", "line": 1, "decorated": False}
        for i in range(node_cap + 1)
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
    assert graph["node_count"] == result["node_count"] == node_cap + 1
    assert graph["edge_count"] == result["edge_count"] == 2
    assert graph["exported_node_count"] == result["exported_node_count"] == len(graph["nodes"]) == node_cap
    assert graph["exported_edge_count"] == result["exported_edge_count"] == 1
    assert graph["nodes_truncated"] and graph["edges_truncated"]


def test_pyan_aliases_connect_import_and_static_call_cycles(tmp_path):
    require_pinned_pyan()
    sha = repository(tmp_path, {
        "src/left.py": "from right import pong as next_step\n\ndef ping():\n    return next_step()\n",
        "src/right.py": "from left import ping as previous_step\n\ndef pong():\n    return previous_step()\n",
    })
    (tmp_path / "src/untracked.py").write_text("this untracked module should not be parsed\n", encoding="utf-8")
    files, digest = tracked_python(tmp_path, sha, "production")
    output = tmp_path / "out"
    result = scan(tmp_path, output, sha=sha, profile="production")
    assert result["status"] == "ok", result["detail"]
    assert result["sources"] == files == ["src/left.py", "src/right.py"]
    assert result["manifest_sha256"] == digest
    assert result["import_cycles"] == [["left", "right"]]
    assert result["call_cycles"] == [["left.ping", "right.pong"]]
    assert not result["parse_failures"]
    assert not result["candidates"]


def test_fixture_commits_are_deterministic_across_checkouts(tmp_path):
    files = {"src/sample.py": "def check():\n    return 1\n"}
    left = repository(tmp_path / "left", files)
    right = repository(tmp_path / "right", files)
    assert left == right
    assert tracked_python(tmp_path / "left", left, "production") == tracked_python(
        tmp_path / "right", right, "production"
    )


# The source-scope and Pyan3 suites cover malformed rows, dependency failures and
# identity drift independently. These two cases bind the profile selection to
# the producer without requiring a native visitor.
@pytest.mark.parametrize(("profile", "reason"), [
    ("typo-profile", "invalid-profile-or-head"),
    ("production", "empty-or-oversized-static-profile"),
])
def test_rejected_profile_never_reaches_pyan_visitor(tmp_path, monkeypatch, profile, reason):
    sha = repository(tmp_path, {"e2e/check.py": "pass\n"})
    monkeypatch.setattr(pyan, "_make_visitor", lambda *_: pytest.fail("invalid scope reached native Pyan"))
    with pytest.raises(ValueError, match=reason):
        tracked_python(tmp_path, sha, profile)
    result = scan(tmp_path, tmp_path / "out", sha=sha, profile=profile)
    assert result["status"] == "scanner-error"
    assert reason in result["detail"]
    assert result["analysis_completeness"] == "unobserved-or-incomplete"
    assert result["node_count"] == result["edge_count"] == 0
    assert result["sources"] == []


def test_pyan_main_reports_refusal_but_keeps_advisory_exit_zero(tmp_path, monkeypatch, capsys):
    root = tmp_path / "repo"
    repository(root, {"src/example.py": "pass\n"})
    output = tmp_path / "out"
    requested = "f" * 40
    monkeypatch.setattr(sys, "argv", [
        "pyan3_advisory", "--root", str(root), "--output", str(output),
        "--profile", "production", "--sha", requested,
    ])
    assert pyan.main() == 0
    receipt = json.loads((output / "pyan3-advisory.json").read_bytes())
    stdout = json.loads(capsys.readouterr().out)
    assert receipt["schema"] == stdout["schema"] == "agent-os-pyan3-advisory/1"
    assert receipt["head_sha"] == stdout["head_sha"] == requested
    assert receipt["status"] == stdout["status"] == "scanner-error"
    assert "checkout-head-mismatch" in receipt["detail"]
    assert receipt["analysis_completeness"] == "unobserved-or-incomplete"
    markdown = (output / "pyan3-advisory.md").read_text(encoding="utf-8")
    assert "# Pyan3 advisory" in markdown
    assert "Status: scanner-error" in markdown
    assert "no code deletion is authorized" in markdown
