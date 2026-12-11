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
