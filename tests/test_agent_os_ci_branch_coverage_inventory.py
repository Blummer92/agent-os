"""Git-backed inventory and observed report guard controls (advisory only)."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_os_ci_branch_coverage import _measure  # noqa: E402
from agent_os_ci_branch_coverage_inventory import check_report, discover  # noqa: E402


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-q")
    for path in ("src/new_module/__init__.py", "08_Tooling/new-project/src/new_project/core.py",
                 "scripts/check.py", "08_Tooling/new-project/service.py",
                 "08_Tooling/workflow-scheduler/src/workflow_scheduler/owner.py",
                 "tests/test_omit.py"):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("VALUE = 1\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    return root


def test_added_packages_automatically_enter_advisory_source_inventory(repo):
    head = git(repo, "rev-parse", "HEAD")
    result = discover(repo, head)
    assert result["included_source_files"] == 5
    assert result["required_source_files"] == 1
    assert not result["unclassified"]
    assert list(result["suites"]["new-project"]["expected"]) == ["src/new_project/core.py"]
    assert list(result["suites"]["root:new_module"]["expected"]) == ["src/new_module/__init__.py"]
    assert not result["suites"]["new-project"]["required_80_percent_floor"]
    assert result["suites"]["workflow-scheduler"]["required_80_percent_floor"]
    assert result["excluded"][0]["path"] == "tests/test_omit.py"


def test_source_outside_known_layout_cannot_disappear(repo):
    unfamiliar = repo / "newtools" / "run.py"
    unfamiliar.parent.mkdir()
    unfamiliar.write_text("VALUE = 42\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "new top level")
    result = discover(repo, git(repo, "rev-parse", "HEAD"))
    assert result["unclassified"] == ["newtools/run.py"]
    with pytest.raises(ValueError, match="unclassified"):
        check_report(result, "new-project", repo / "missing.json")


def test_untracked_and_wrong_head_evidence_do_not_change_inventory(repo):
    head = git(repo, "rev-parse", "HEAD")
    before = discover(repo, head)
    (repo / "src" / "scratch.py").write_text("VALUE = 1\n")
    assert discover(repo, head) == before
    with pytest.raises(ValueError, match="HEAD"):
        discover(repo, "a" * 40)


def test_missing_report_is_explicitly_not_measurement(repo, tmp_path):
    result = check_report(discover(repo, git(repo, "rev-parse", "HEAD")), "new-project", tmp_path / "missing")
    assert result["status"] == "fail"
    assert result["reason_code"] == "coverage-report-missing"


def test_measured_below_floor_does_not_relax_required_policy(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    inventory = discover(repo, head)
    counts = {"covered_lines": 2, "num_statements": 10, "covered_branches": 1, "num_branches": 4}
    target = "src/new_project/core.py"
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"meta": {"version": "7.16.2", "branch_coverage": True},
                                   "totals": counts, "files": {target: {"summary": counts}}}))
    advisory = check_report(inventory, "new-project", report)
    assert advisory["status"] == "measured" and (advisory["covered"], advisory["total"]) == (3, 14)
    assert not advisory["required_floor_changed"]
    assert _measure(report, {target})["reason_code"] == "coverage-below-floor"


@pytest.mark.parametrize("fault", ["line-only", "substituted-file", "false-total"])
def test_advisory_report_remains_fully_validated(repo, tmp_path, fault):
    counts = {"covered_lines": 2, "num_statements": 10, "covered_branches": 0, "num_branches": 0}
    target = "src/new_project/core.py" if fault != "substituted-file" else "src/new_project/unrelated.py"
    totals = {**counts, "covered_lines": 8} if fault == "false-total" else counts
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"meta": {"version": "7.16.2", "branch_coverage": fault != "line-only"},
                                   "totals": totals, "files": {target: {"summary": counts}}}))
    inventory = discover(repo, git(repo, "rev-parse", "HEAD"))
    assert check_report(inventory, "new-project", report)["status"] == "fail"


def test_additional_package_in_required_project_starts_advisory(repo):
    alternative = repo / "08_Tooling/workflow-scheduler/src/secondary_pkg/new.py"
    alternative.parent.mkdir(parents=True)
    alternative.write_text("VALUE = 42\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "extra package")
    result = discover(repo, git(repo, "rev-parse", "HEAD"))
    assert result["required_source_files"] == 1
    unit = result["suites"]["workflow-scheduler:outside-required-package"]
    assert list(unit["expected"]) == ["src/secondary_pkg/new.py"]
    assert not unit["required_80_percent_floor"]
