"""Recorded reference collections for the completeness check.

``validate-all.sh`` records each suite's two reference collections while the suite runs
and judges them afterwards. These tests prove the recorded path is the same check: it
yields the identical receipt, detects the same omissions and collection failures, and a
record that does not belong to the suite being judged is ignored rather than trusted.
Everything runs real pytest on a small suite.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"


def _load_completeness():
    """Load the helper the way ``python scripts/...`` does (sibling modules import by bare name)."""
    spec = importlib.util.spec_from_file_location(
        "agent_os_ci_test_completeness_recorded_reference_under_test",
        SCRIPTS / "agent_os_ci_test_completeness.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    saved = list(sys.path)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = saved
    return module


completeness = _load_completeness()
RUN_ID = "fixture-run"

TESTS = (
    "def test_one():\n    assert True\n\n"
    "def test_two():\n    assert True\n\n"
    "def test_three():\n    assert True\n"
)


@pytest.fixture(autouse=True)
def _plain_pytest_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)


def make_suite(tmp_path: Path, tests: str = TESTS) -> Path:
    suite = tmp_path / "suite"
    (suite / "tests").mkdir(parents=True)
    (suite / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (suite / "tests" / "test_cases.py").write_text(tests, encoding="utf-8")
    return suite


def execute(suite: Path, junit: Path, *selection: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "pytest", "tests", f"--junitxml={junit}", "-p", "no:cacheprovider", "-q", *selection],
        cwd=suite, check=True, capture_output=True,
    )


def verdicts(suite: Path, junit: Path, record: Path | None) -> tuple[dict, dict]:
    fresh = completeness.check_suite(sys.executable, suite, "fixture", junit)
    recorded = completeness.check_suite(sys.executable, suite, "fixture", junit, recorded_reference=record, reference_run_id=RUN_ID)
    return fresh, recorded


def test_recorded_reference_gives_the_identical_receipt(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    fresh, recorded = verdicts(suite, junit, record)
    assert fresh["verdict"] == "COMPLETE" and fresh["expected_count"] == fresh["executed_count"] == 3
    assert recorded == fresh


def test_recorded_reference_still_detects_an_omitted_test(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit, "-k", "not three")
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    fresh, recorded = verdicts(suite, junit, record)
    assert fresh["verdict"] == "INCOMPLETE" and fresh["missing_count"] == 1
    assert recorded == fresh


def test_recorded_collection_failure_is_the_same_error_as_a_fresh_one(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    (suite / "tests" / "test_broken.py").write_text("raise RuntimeError('collection boom')\n", encoding="utf-8")
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    fresh, recorded = verdicts(suite, junit, record)
    assert fresh["verdict"] == "ERROR" and "reference collection exited" in fresh["error"]
    # The error quotes pytest's own elapsed time ("in 0.14s"), which differs run to run.
    elapsed = re.compile(r" in [0-9.]+s")
    for result in (fresh, recorded):
        result["error"] = elapsed.sub(" in <t>s", result["error"])
    assert recorded == fresh


@pytest.mark.parametrize("which, message", [
    ("ordinary", "reference collection did not run: boom"),
    ("noconftest", "independent reference collection did not run: boom"),
])
def test_recorded_collection_that_did_not_run_is_an_error(tmp_path: Path, which: str, message: str) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    document = json.loads(record.read_text(encoding="utf-8"))
    document[which] = {"error": "boom"}
    record.write_text(json.dumps(document), encoding="utf-8")
    result = completeness.check_suite(sys.executable, suite, "fixture", junit, recorded_reference=record, reference_run_id=RUN_ID)
    assert result["verdict"] == "ERROR" and result["error"] == message


@pytest.mark.parametrize("tamper", ["suite_name", "cwd", "argv", "noconftest_argv", "schema", "run_id", "garbage", "shape"])
def test_a_record_for_something_else_is_ignored_and_collected_afresh(tmp_path: Path, tamper: str) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    document = json.loads(record.read_text(encoding="utf-8"))
    # Every tampered record would, if trusted, certify an empty reference (no test missing)
    # or fail the check; a correct verdict can only come from a fresh collection.
    document["ordinary"] = {"returncode": 0, "stdout": "", "stderr": ""}
    document["noconftest"] = {"returncode": 0, "stdout": "", "stderr": ""}
    if tamper == "garbage":
        record.write_text("{not json", encoding="utf-8")
    elif tamper == "shape":
        document["ordinary"] = {"returncode": "0"}
        record.write_text(json.dumps(document), encoding="utf-8")
    else:
        document[tamper] = "elsewhere" if tamper != "argv" and tamper != "noconftest_argv" else ["x"]
        record.write_text(json.dumps(document), encoding="utf-8")
    result = completeness.check_suite(sys.executable, suite, "fixture", junit, recorded_reference=record, reference_run_id=RUN_ID)
    assert result["verdict"] == "COMPLETE" and result["expected_count"] == 3


def test_a_missing_record_falls_back_to_a_fresh_collection(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    result = completeness.check_suite(
        sys.executable, suite, "fixture", junit, recorded_reference=tmp_path / "never-written.json")
    assert result["verdict"] == "COMPLETE"


def test_command_line_records_then_judges(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record, receipt = tmp_path / "reference.json", tmp_path / "receipt.json"
    base = ["--suite-dir", str(suite), "--suite-name", "fixture", "--python-bin", sys.executable,
            "--reference-run-id", RUN_ID]
    assert completeness.main([*base, "--record-reference", str(record)]) == 0
    assert record.is_file() and not list(tmp_path.glob("*.tmp"))
    assert completeness.main(
        [*base, "--junit", str(junit), "--recorded-reference", str(record), "--receipt", str(receipt)]) == 0
    assert json.loads(receipt.read_text(encoding="utf-8"))["verdict"] == "COMPLETE"
    with pytest.raises(SystemExit):
        completeness.main([*base, "--record-reference", str(record), "--junit", str(junit)])
    with pytest.raises(SystemExit):
        completeness.main(base)


@pytest.mark.parametrize("previous_run_id", [None, "earlier-invocation"])
def test_prior_collection_cannot_hide_a_new_test(tmp_path: Path, previous_run_id: str | None) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record = tmp_path / "reference.json"
    completeness.record_references(
        sys.executable, suite, "fixture", record, run_id=previous_run_id or RUN_ID,
    )
    case_file = suite / "tests" / "test_cases.py"
    case_file.write_text(TESTS + "\ndef test_added():\n    assert True\n", encoding="utf-8")
    result = completeness.check_suite(
        sys.executable, suite, "fixture", junit, recorded_reference=record,
        reference_run_id=RUN_ID if previous_run_id else None,
    )
    assert result["verdict"] == "INCOMPLETE"
    assert result["expected_count"] == 4 and result["missing_count"] == 1


def test_matching_record_is_consumed_once(tmp_path: Path) -> None:
    suite = make_suite(tmp_path)
    junit = tmp_path / "junit.xml"
    execute(suite, junit)
    record = tmp_path / "reference.json"
    completeness.record_references(sys.executable, suite, "fixture", record, run_id=RUN_ID)
    result = completeness.check_suite(
        sys.executable, suite, "fixture", junit, recorded_reference=record, reference_run_id=RUN_ID,
    )
    assert result["verdict"] == "COMPLETE"
    assert not record.exists()
