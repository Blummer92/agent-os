"""Fail-closed sharding and JUnit merge for the parallel baseline comparison."""
from pathlib import Path
import importlib.util
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


merge_mod = _load("ckr6_merge", "agent_os_ckr6_merge_junit.py")
shard_mod = _load("ckr6_shard", "agent_os_ckr6_shard_files.py")


def _junit(path, cases):
    root = ET.Element("testsuite")
    for classname, name, result in cases:
        node = ET.SubElement(root, "testcase", classname=classname, name=name)
        if result:
            ET.SubElement(node, result, message="failure description")
    ET.ElementTree(root).write(path)


def test_merge_preserves_exact_identities_and_failures(tmp_path):
    _junit(tmp_path / "s0.xml", [("tests.a", "test_one", None),
                                 ("tests.a", "test_two", "failure")])
    _junit(tmp_path / "s1.xml", [("tests.b", "test_three", "error")])
    out = tmp_path / "merged.xml"
    assert merge_mod.merge([str(tmp_path / "s0.xml"), str(tmp_path / "s1.xml")],
                           str(out)) == 3
    cases = {(c.get("classname"), c.get("name")):
             [e.tag for e in c] for c in ET.parse(out).getroot().iter("testcase")}
    assert cases == {("tests.a", "test_one"): [],
                     ("tests.a", "test_two"): ["failure"],
                     ("tests.b", "test_three"): ["error"]}


def test_merge_rejects_duplicate_identity_across_shards(tmp_path):
    _junit(tmp_path / "s0.xml", [("tests.a", "test_one", None)])
    _junit(tmp_path / "s1.xml", [("tests.a", "test_one", "failure")])
    with pytest.raises(ValueError, match="duplicate-test-identity"):
        merge_mod.merge([str(tmp_path / "s0.xml"), str(tmp_path / "s1.xml")],
                        str(tmp_path / "merged.xml"))


def test_merge_rejects_empty_shard_and_no_shards(tmp_path):
    _junit(tmp_path / "s0.xml", [])
    with pytest.raises(ValueError, match="empty-shard"):
        merge_mod.merge([str(tmp_path / "s0.xml")], str(tmp_path / "merged.xml"))
    with pytest.raises(ValueError, match="no-shards"):
        merge_mod.merge([], str(tmp_path / "merged.xml"))


def test_shards_partition_every_file_exactly_once(tmp_path):
    for i in range(37):
        (tmp_path / f"test_{i:02d}.py").write_text("x" * (i * 13 % 500 + 1))
    (tmp_path / "helper.py").write_text("not a test")
    shards = [shard_mod.shard_files(tmp_path, i, 8) for i in range(8)]
    flat = [p for shard in shards for p in shard]
    assert sorted(flat) == sorted(tmp_path.glob("test_*.py"))
    assert len(flat) == len(set(flat)) == 37
    assert all(shards)


def test_shard_assignment_is_deterministic(tmp_path):
    for i in range(20):
        (tmp_path / f"test_{i:02d}.py").write_text("x" * (100 - i))
    first = [shard_mod.shard_files(tmp_path, i, 4) for i in range(4)]
    second = [shard_mod.shard_files(tmp_path, i, 4) for i in range(4)]
    assert first == second


def test_shard_rejects_invalid_coordinates_and_empty_suite(tmp_path):
    (tmp_path / "test_a.py").write_text("x")
    with pytest.raises(ValueError, match="invalid-shard-coordinates"):
        shard_mod.shard_files(tmp_path, 4, 4)
    with pytest.raises(ValueError, match="no-test-files"):
        shard_mod.shard_files(tmp_path / "missing", 0, 4)

def test_autonomy_families_are_partitioned_into_existing_eight_shards():
    suite = ROOT / "08_Tooling/agent-os-execution-service/tests"
    expected = {"test_ckr6_autonomy_" + f + ".py" for f in (
        "lifecycle", "authorization", "producer", "recovery", "scheduler", "completion")}
    assignments = [p.name for i in range(8) for p in shard_mod.shard_files(suite, i, 8)]
    assert all(assignments.count(f) == 1 for f in expected)


def test_focused_ckr6_and_protected_dispatch_workflows_include_real_autonomy_cases():
    """A focused green job must not point only at the empty fixture compatibility file."""
    expected = "08_Tooling/agent-os-execution-service/tests/test_ckr6_autonomy_*.py"
    for path in (
        ".github/workflows/agent-os-ckr6-mutation-gate.yml",
        ".github/workflows/scheduler-protected-dispatch-last-mile.yml",
    ):
        workflow = (ROOT / path).read_text()
        assert expected in workflow, path
        assert "python -m pytest -q" in workflow, path
    scope = (ROOT / ".github/workflows/agent-os-ckr6-mutation-gate.yml").read_text()
    assert "08_Tooling/agent-os-execution-service/tests/ckr6_autonomy_cases/*" in scope
    assert "08_Tooling/agent-os-execution-service/tests/test_ckr6_autonomy_*.py|" in scope


def test_mutation_selectors_cover_moved_autonomy_cases():
    expected = {f"test_ckr6_autonomy_{family}.py" for family in (
        "lifecycle", "authorization", "producer", "recovery", "scheduler", "completion")}
    for path in ("scripts/quality_ci/mutmut_campaign.py",
                 "scripts/quality_ci/pr4470_refactor_mutmut.py"):
        data = (ROOT / path).read_text()
        assert all(name in data for name in expected), path


def test_measured_heavy_files_are_isolated_by_shard(tmp_path):
    """A slow file must not hide among lightweight files again."""
    heavy = ("test_ckr6_production_connection.py",
             "test_ckr6_installed_assignment.py")
    for name in heavy:
        (tmp_path / name).write_text("")
    for i in range(40):
        (tmp_path / f"test_small_{i:03d}.py").write_text("")
    # These values come from real per-file JUnit timing, not test count guesses.
    assert sum(shard_mod.FILE_WEIGHTS["test_ckr6_production_" + family] for family in (
        "worker", "publication", "qa", "lesson_selection",
        "lesson_worker", "connection_runtime", "repair")) >= 150
    assert shard_mod.FILE_WEIGHTS["test_ckr6_installed_assignment"] >= 100
    shards = [shard_mod.shard_files(tmp_path, i, 8) for i in range(8)]
    assigned = [[p.name for p in paths] for paths in shards]
    assert sum(name in shard for shard in assigned for name in heavy) == 2
    assert not any(set(heavy) <= set(shard) for shard in assigned)
    assert all(shards)
    assert sum(map(len, shards)) == 42


def test_production_connection_seven_modules_partition_once_and_separate_slow_lanes():
    suite = ROOT / "08_Tooling/agent-os-execution-service/tests"
    family_names = ["test_ckr6_production_" + family + ".py" for family in (
        "worker", "publication", "qa", "lesson_selection",
        "lesson_worker", "connection_runtime", "repair")]
    shards = [shard_mod.shard_files(suite, i, 8) for i in range(8)]
    names = [p.name for shard in shards for p in shard]
    assert all(names.count(name) == 1 for name in family_names)
    # The former slow 183-second module is now only a fixture compatibility shim.
    legacy = suite / "test_ckr6_production_connection.py"
    import ast
    tree = ast.parse(legacy.read_text())
    assert not any(isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
                   for node in tree.body)
    assert all(shard_mod.FILE_WEIGHTS["test_ckr6_production_" + family] > 0
               for family in ("lesson_selection", "lesson_worker", "publication"))
    assert len({i for i, shard in enumerate(shards)
                if any(p.name in family_names for p in shard)}) > 1


def test_production_connection_shard_migrations_are_complete():
    import ast
    source = ROOT / "08_Tooling/agent-os-execution-service/tests/ckr6_production_connection_cases"
    count = 0
    for family in ("worker", "publication", "qa", "lesson_selection",
                   "lesson_worker", "connection", "repair"):
        tree = ast.parse((source / (family + ".py")).read_text())
        count += sum(isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
                     for n in tree.body)
    assert count == 74



def test_sharder_distinguishes_full_legacy_modules_from_candidate_shims(tmp_path):
    connection = tmp_path / "test_ckr6_production_connection.py"
    autonomy = tmp_path / "test_ckr6_autonomous_e2e.py"
    for file in (connection, autonomy):
        file.touch()
    assert shard_mod._weight(connection) >= 100
    assert shard_mod._weight(autonomy) >= 20
    for name in ("test_ckr6_production_connection_runtime.py", "test_ckr6_autonomy_lifecycle.py",
                 "test_ckr6_autonomy_recovery.py"):
        wrapper = tmp_path / name
        wrapper.touch()
        assert shard_mod._weight(wrapper) > shard_mod.DEFAULT_WEIGHT
    assert shard_mod._weight(connection) == 3.0
    assert shard_mod._weight(autonomy) == shard_mod.DEFAULT_WEIGHT
