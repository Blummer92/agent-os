"""Read-only, exact-head comparison of historical and candidate CKR6 execution-service tests.

The two versions run in separate Python environments with independent JUnit
reports. Baseline failures are not waived: exact IDs are reported, and any
newly failed or missing shared test blocks acceptance.
"""
from pathlib import Path
import importlib.util
import xml.etree.ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ckr6_compare", ROOT / "scripts" / "agent_os_ckr6_compare_junit.py"
)
mod = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(mod)


def _junit(path, cases):
    root = ET.Element("testsuite")
    for name, result in cases:
        node = ET.SubElement(root, "testcase", classname="tests.test_scope", name=name)
        if result:
            ET.SubElement(node, result, message="failure description")
    ET.ElementTree(root).write(path)


def test_preexisting_failures_remain_reported_without_becoming_new_regressions(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    _junit(old, [("a", "failure"), ("b", None)])
    _junit(new, [("a", "failure"), ("b", None), ("new_test", None)])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is True
    assert report["preexisting_failures"] == ["tests.test_scope::a"]
    assert len(report["baseline_failures"]) == 1
    assert report["new_failures"] == []


def test_new_error_and_missing_baseline_coverage_block(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    _junit(old, [("a", "failure"), ("b", None), ("c", None)])
    _junit(new, [("a", None), ("b", "error")])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is False
    assert report["resolved_failures"] == ["tests.test_scope::a"]
    assert report["new_failures"] == [{"test_id": "tests.test_scope::b", "kind": "error"}]
    assert report["missing_baseline_tests"] == ["tests.test_scope::c"]


@pytest.mark.parametrize("invalid", ["empty", "duplicate"])
def test_invalid_reports_fail_closed(tmp_path, invalid):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    if invalid == "empty":
        _junit(old, [])
    else:
        _junit(old, [("a", None), ("a", None)])
    _junit(new, [("b", None)])
    with pytest.raises(ValueError):
        mod.compare(str(old), str(new))


def _junit_exact_ids(path, cases):
    root = ET.Element("testsuite")
    for test_id, result in cases:
        classname, name = test_id.split("::", 1)
        node = ET.SubElement(root, "testcase", classname=classname, name=name)
        if result:
            ET.SubElement(node, result, message="failure description")
    ET.ElementTree(root).write(path)


def test_page_budget_migration_only_waives_a_real_passing_replacement(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    before, after = next(iter(mod.REVIEWED_TEST_MIGRATIONS.items()))
    assert before.endswith("[page-bound-page-bound-exceeded-5]")
    assert after.endswith("[page-bound-page-bound-exceeded-32]")
    _junit_exact_ids(old, [(before, None)])
    _junit_exact_ids(new, [(after, None)])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is True
    assert report["missing_baseline_tests"] == []
    assert report["verified_test_migrations"] == [
        {"baseline_test_id": before, "candidate_test_id": after}
    ]


@pytest.mark.parametrize("replacement", ["missing", "failure", "error", "skipped", "different"])
def test_page_budget_migration_never_hides_missing_or_failed_coverage(tmp_path, replacement):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    before, after = next(iter(mod.REVIEWED_TEST_MIGRATIONS.items()))
    _junit_exact_ids(old, [(before, None)])
    actual = after if replacement in ("failure", "error", "skipped") else (
        after + "-unreviewed" if replacement == "different" else "tests.other::unrelated"
    )
    _junit_exact_ids(new, [(actual, replacement if replacement in ("failure", "error", "skipped") else None)])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is False
    assert report["missing_baseline_tests"] == [before]
    assert report["verified_test_migrations"] == []
    assert len(report["new_failures"]) == (1 if replacement in ("failure", "error") else 0)


def test_page_budget_mapping_does_not_waive_other_missing_tests(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    before, after = next(iter(mod.REVIEWED_TEST_MIGRATIONS.items()))
    _junit_exact_ids(old, [(before, None), ("tests.other::security_check", None)])
    _junit_exact_ids(new, [(after, None)])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is False
    assert report["missing_baseline_tests"] == ["tests.other::security_check"]
    assert len(report["verified_test_migrations"]) == 1


def test_reviewed_retirements_waive_only_their_exact_ids(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    retired = sorted(mod.REVIEWED_TEST_RETIREMENTS)[0]
    _junit_exact_ids(old, [(retired, None), ("tests.other::security_check", None)])
    _junit_exact_ids(new, [("tests.other::unrelated", None)])
    report = mod.compare(str(old), str(new))
    assert report["comparison_passed"] is False
    assert report["missing_baseline_tests"] == ["tests.other::security_check"]
    assert report["verified_test_retirements"] == [retired]


def test_every_reviewed_replacement_names_a_test_that_exists():
    import ast

    def defined(test_id):
        module, name = test_id.split("::", 1)
        path = ROOT.joinpath(*module.split(".")[:-1], module.split(".")[-1] + ".py")
        name = name.split("[", 1)[0]

        def exports(source):
            return any(isinstance(node, ast.FunctionDef) and node.name == name
                       for node in source.body)

        source = ast.parse(path.read_text())
        if exports(source):
            return True
        # The collected test module re-exports the cases to preserve JUnit IDs.
        for node in source.body:
            if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                continue
            if not any(alias.name == "*" or (alias.asname or alias.name) == name
                       for alias in node.names):
                continue
            imported = path.parent.joinpath(*node.module.split(".")).with_suffix(".py")
            if imported.is_file() and exports(ast.parse(imported.read_text())):
                return True
        return False

    # The first entry is the older page-budget migration, whose old and new
    # parameter sets both exist only in their own revisions.
    for previous, replacement in list(mod.REVIEWED_TEST_MIGRATIONS.items())[1:]:
        assert defined(replacement), replacement

def test_autonomy_file_migrations_are_exact_and_complete():
    moves = mod._AUTONOMY_MOVES
    assert len(moves) == len(set(moves.values())) == 85
    assert all(old.split("::", 1)[1] == new.split("::", 1)[1]
               for old, new in moves.items())


def test_autonomy_migration_handles_parameters_and_rejects_failure(tmp_path):
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    before, after = next(iter(mod._AUTONOMY_MOVES.items()))
    for suffix in ("", "[restart]"):
        _junit_exact_ids(old, [(before + suffix, None)])
        _junit_exact_ids(new, [(after + suffix, None)])
        report = mod.compare(str(old), str(new))
        assert report["comparison_passed"]
        for outcome in ("failure", "skipped"):
            _junit_exact_ids(new, [(after + suffix, outcome)])
            report = mod.compare(str(old), str(new))
            assert not report["comparison_passed"]
            assert report["missing_baseline_tests"] == [before + suffix]


def test_production_connection_moves_preserve_all_74_exact_tests():
    moves = mod._PRODUCTION_CONNECTION_MOVES
    assert len(moves) == len(set(moves.values())) == 74
    assert all(a.split("::", 1)[1] == b.split("::", 1)[1]
               for a, b in moves.items())


@pytest.mark.parametrize("suffix", ["", "[lesson-exists]", "[False]"])
def test_production_connection_moves_preserve_parameters_and_reject_missing_or_failed(tmp_path, suffix):
    before, after = next((old, new) for old, new in mod._PRODUCTION_CONNECTION_MOVES.items()
                         if ".test_ckr6_production_connection_runtime::" in new)
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    _junit_exact_ids(old, [(before + suffix, None)])
    _junit_exact_ids(new, [(after + suffix, None)])
    assert mod.compare(str(old), str(new))["comparison_passed"]
    for candidate in [(after + suffix, "failure"), (after + suffix, "skipped"),
                      (after + suffix + "-wrong", None)]:
        _junit_exact_ids(new, [candidate])
        result = mod.compare(str(old), str(new))
        assert not result["comparison_passed"]
        assert result["missing_baseline_tests"] == [before + suffix]

def test_focused_ckr6_test_split_maps_only_real_moved_functions():
    moves = mod._FOCUSED_SPLIT_MOVES
    assert len(moves) == len(set(moves.values())) == 107
    by_target = {
        "test_ckr6_actions_hosted_writer_repair_contracts": 85,
        "test_ckr6_assignment_completion_terminal": 12,
        "test_ckr6_chat_writer_binding_contracts": 10,
    }
    for module, expected in by_target.items():
        assert sum(("." + module + "::") in new for new in moves.values()) == expected
    assert all(old.split("::", 1)[1] == new.split("::", 1)[1]
               for old, new in moves.items())


@pytest.mark.parametrize("suffix", ["", "[restart]"])
def test_focused_split_requires_present_passing_exact_replacement(tmp_path, suffix):
    previous, replacement = next(iter(mod._FOCUSED_SPLIT_MOVES.items()))
    old, new = tmp_path / "old.xml", tmp_path / "new.xml"
    _junit_exact_ids(old, [(previous + suffix, None)])
    _junit_exact_ids(new, [(replacement + suffix, None)])
    assert mod.compare(str(old), str(new))["comparison_passed"]
    for name, outcome in (
        (replacement + suffix, "failure"),
        (replacement + suffix, "skipped"),
        (replacement + suffix + "-wrong", None),
    ):
        _junit_exact_ids(new, [(name, outcome)])
        report = mod.compare(str(old), str(new))
        assert report["comparison_passed"] is False
        assert report["missing_baseline_tests"] == [previous + suffix]

