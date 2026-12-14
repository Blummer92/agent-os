"""Git-backed inventory and observed report guard controls (advisory only)."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_os_ci_branch_coverage import _measure  # noqa: E402
from agent_os_ci_branch_coverage_inventory import check_report, discover  # noqa: E402


def git(root, *args):
    home = root.parent / "inventory-fixture-git-home"
    home.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", f"core.hooksPath={os.devnull}",
         "-c", "core.autocrlf=false", *args], env=env, text=True,
    ).strip()


def commit_fixture(root, message):
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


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
    commit_fixture(root, "fixture")
    return root


def test_added_packages_automatically_enter_advisory_source_inventory(repo):
    head = git(repo, "rev-parse", "HEAD")
    result = discover(repo, head)
    assert result["included_source_files"] == 5
    assert result["required_source_files"] == 1
    assert not result["unclassified"]
    suites = result["suites"]
    assert set(suites) == {"new-project", "root:new_module", "root:scripts", "tool:new-project", "workflow-scheduler"}
    assert suites["root:scripts"]["role"] == "scripts"
    assert list(suites["root:scripts"]["expected"]) == ["scripts/check.py"]
    assert suites["root:scripts"]["tracked"] == {"scripts/check.py": "scripts/check.py"}
    assert suites["tool:new-project"]["role"] == "standalone-tooling"
    assert list(suites["tool:new-project"]["expected"]) == ["service.py"]
    assert suites["tool:new-project"]["tracked"] == {"service.py": "08_Tooling/new-project/service.py"}
    assert list(result["suites"]["new-project"]["expected"]) == ["src/new_project/core.py"]
    assert list(result["suites"]["root:new_module"]["expected"]) == ["src/new_module/__init__.py"]
    assert not result["suites"]["new-project"]["required_80_percent_floor"]
    assert result["suites"]["workflow-scheduler"]["required_80_percent_floor"]
    assert result["excluded"][0]["path"] == "tests/test_omit.py"


def _write_valid_report(path, source="src/new_project/core.py"):
    counts = {"covered_lines": 2, "num_statements": 2, "covered_branches": 0, "num_branches": 0}
    path.write_text(json.dumps({"meta": {"version": "7.16.2", "branch_coverage": True},
                               "totals": counts, "files": {source: {"summary": counts}}}))


def test_source_outside_known_layout_cannot_disappear(repo, tmp_path):
    report = tmp_path / "valid.json"
    _write_valid_report(report)
    prior = discover(repo, git(repo, "rev-parse", "HEAD"))
    assert check_report(prior, "new-project", report)["status"] == "measured"
    unfamiliar = repo / "newtools" / "run.py"
    unfamiliar.parent.mkdir()
    unfamiliar.write_text("VALUE = 42\n")
    head = commit_fixture(repo, "new top level")
    result = discover(repo, head)
    assert result["unclassified"] == ["newtools/run.py"]
    with pytest.raises(ValueError, match="unclassified"):
        check_report(result, "new-project", report)


def test_untracked_and_wrong_head_evidence_do_not_change_inventory(repo):
    head = git(repo, "rev-parse", "HEAD")
    before = discover(repo, head)
    (repo / "src" / "scratch.py").write_text("VALUE = 1\n")
    assert discover(repo, head) == before
    with pytest.raises(ValueError, match="HEAD"):
        discover(repo, "a" * 40)


def test_missing_report_is_explicitly_not_measurement(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    result = check_report(discover(repo, head), "new-project", tmp_path / "missing")
    assert result["status"] == "fail"
    assert (result["head_sha"], result["suite"], result["origin"]) == (
        head, "new-project", "local-analysis-not-hosted-attested"
    )
    assert result["required_80_percent_floor"] is False
    assert result["required_floor_changed"] is False
    assert result["reason_code"] == "coverage-report-missing"


def test_measured_below_floor_does_not_relax_required_policy(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    inventory = discover(repo, head)
    counts = {"covered_lines": 2, "num_statements": 10, "covered_branches": 1, "num_branches": 4}
    target = "src/workflow_scheduler/owner.py"
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"meta": {"version": "7.16.2", "branch_coverage": True},
                                   "totals": counts, "files": {target: {"summary": counts}}}))
    advisory = check_report(inventory, "workflow-scheduler", report)
    assert inventory["suites"]["workflow-scheduler"]["required_80_percent_floor"] is True
    assert advisory["status"] == "measured" and (advisory["covered"], advisory["total"]) == (3, 14)
    assert (advisory["head_sha"], advisory["suite"], advisory["origin"]) == (
        head, "workflow-scheduler", "local-analysis-not-hosted-attested"
    )
    assert advisory["required_80_percent_floor"] is True
    assert advisory["required_floor_changed"] is False
    assert _measure(report, {target})["reason_code"] == "coverage-below-floor"


@pytest.mark.parametrize(("fault", "reason"), [
    ("line-only", "coverage-report-invalid"),
    ("substituted-file", "coverage-report-file-set-mismatch"),
    ("false-total", "coverage-report-invalid"),
])
def test_advisory_report_remains_fully_validated(repo, tmp_path, fault, reason):
    counts = {"covered_lines": 2, "num_statements": 10, "covered_branches": 0, "num_branches": 0}
    target = "src/new_project/core.py" if fault != "substituted-file" else "src/new_project/unrelated.py"
    totals = {**counts, "covered_lines": 8} if fault == "false-total" else counts
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"meta": {"version": "7.16.2", "branch_coverage": fault != "line-only"},
                                   "totals": totals, "files": {target: {"summary": counts}}}))
    inventory = discover(repo, git(repo, "rev-parse", "HEAD"))
    result = check_report(inventory, "new-project", report)
    assert (result["status"], result["reason_code"]) == ("fail", reason)


def test_additional_package_in_required_project_starts_advisory(repo):
    alternative = repo / "08_Tooling/workflow-scheduler/src/secondary_pkg/new.py"
    alternative.parent.mkdir(parents=True)
    alternative.write_text("VALUE = 42\n")
    head = commit_fixture(repo, "extra package")
    result = discover(repo, head)
    assert result["required_source_files"] == 1
    assert result["included_source_files"] == 6
    required = result["suites"]["workflow-scheduler"]
    assert required["required_80_percent_floor"] is True
    assert list(required["expected"]) == ["src/workflow_scheduler/owner.py"]
    unit = result["suites"]["workflow-scheduler:outside-required-package"]
    assert list(unit["expected"]) == ["src/secondary_pkg/new.py"]
    assert not unit["required_80_percent_floor"]


def test_required_module_association_is_not_a_required_run_or_floor(repo, tmp_path):
    source = "08_Tooling/workflow-scheduler/src/workflow_scheduler.py"
    (repo / source).write_text("VALUE = 11\n")
    head = commit_fixture(repo, "module layout")
    inventory = discover(repo, head)
    assert inventory["required_source_files"] == 1
    suite = inventory["suites"]["workflow-scheduler:required-module-file"]
    assert suite["expected"] == {"src/workflow_scheduler.py": git(repo, "rev-parse", "HEAD:" + source)}
    assert suite["required_scope_association"] is True
    assert suite["required_80_percent_floor"] is False
    outcome = check_report(inventory, "workflow-scheduler:required-module-file", tmp_path / "absent.json")
    assert outcome["required_scope_association"] is True
    assert outcome["required_80_percent_floor"] is False
    assert outcome["required_floor_changed"] is False


def test_inventory_counts_order_and_runner_provenance(repo):
    import hashlib

    loaded = discover(repo, git(repo, "rev-parse", "HEAD"))
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    assert loaded["runner_sha256"] == hashlib.sha256((scripts / "validate-all.sh").read_bytes()).hexdigest()
    assert loaded["coverage_scope_sha256"] == hashlib.sha256((scripts / "ci-coverage-suites.tsv").read_bytes()).hexdigest()
    assert list(loaded["suites"]) == sorted(loaded["suites"])
    assert loaded["excluded_source_files"] == len(loaded["excluded"]) == 1
    assert loaded["unclassified_source_files"] == len(loaded["unclassified"]) == 0


@pytest.mark.parametrize(("suite", "reason"), [("", "invalid coverage suite"), (None, "invalid coverage suite"),
                                                  ("absent", "unknown coverage suite")])
def test_missing_or_invalid_suite_is_explained(repo, tmp_path, suite, reason):
    inventory = discover(repo, git(repo, "rev-parse", "HEAD"))
    with pytest.raises(ValueError, match=reason):
        check_report(inventory, suite, tmp_path / "empty")


def test_public_measure_keeps_legacy_alias_and_floor_default():
    from agent_os_ci_branch_coverage import measure_report
    assert measure_report is _measure


def test_inventory_relative_root_is_resolved_before_discovery(repo, monkeypatch):
    import agent_os_ci_branch_coverage_inventory as module

    original = module.discover_sources
    def verified_root(root, *args, **kwargs):
        assert root == repo.resolve() and root.is_absolute()
        return original(root, *args, **kwargs)
    monkeypatch.chdir(repo.parent)
    monkeypatch.setattr(module, "discover_sources", verified_root)
    assert discover(Path(repo.name), git(repo, "rev-parse", "HEAD"))["included_source_files"] == 5


@pytest.mark.parametrize("fault", ["unsafe-path", "uppercase-blob", "numeric-blob", "duplicate", "role-mix"])
def test_inconsistent_inventory_does_not_qualify_source_provenance(repo, monkeypatch, fault):
    from dataclasses import replace
    import agent_os_ci_branch_coverage_inventory as module

    head = git(repo, "rev-parse", "HEAD")
    inventory = module.discover_sources(repo)
    source = next(s for s in inventory.files if s.path == "scripts/check.py")
    if fault == "unsafe-path":
        rows = (*inventory.files, replace(source, path="src/../check.py"))
    elif fault == "uppercase-blob":
        rows = (*inventory.files, replace(source, path="scripts/other.py", blob="A" * 40))
    elif fault == "numeric-blob":
        rows = (*inventory.files, replace(source, path="scripts/other.py", blob=17))
    elif fault == "duplicate":
        rows = (*inventory.files, replace(source, blob="b" * 40))
    else:
        rows = (*inventory.files, replace(source, path="08_Tooling/tool:new-project/src/pkg/foo.py"))
    monkeypatch.setattr(module, "discover_sources", lambda *args, **kwargs: replace(inventory, files=rows))
    with pytest.raises(ValueError, match="invalid inventory|duplicate|conflicting suite roles"):
        discover(repo, head)


def test_inventory_uses_committed_blobs_not_dirty_tracked_source(repo):
    head = git(repo, "rev-parse", "HEAD")
    before = discover(repo, head)
    file = repo / "src" / "new_module" / "__init__.py"
    file.write_text("VALUE = 'dirty working tree'\n")
    assert git(repo, "status", "--porcelain").startswith("M ")
    assert discover(repo, head) == before
    expected = before["suites"]["root:new_module"]["expected"]
    assert expected == {"src/new_module/__init__.py": git(repo, "rev-parse", "HEAD:src/new_module/__init__.py")}


@pytest.mark.parametrize("head", ["abcd", "A" * 40, "z" * 40], ids=["short", "uppercase", "nonhex"])
def test_invalid_head_shape_is_rejected_before_discovery(repo, head):
    with pytest.raises(ValueError, match="invalid pinned commit"):
        discover(repo, head)


def test_inventory_and_report_cli_exit_contract(repo, tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "agent_os_ci_branch_coverage_inventory.py"
    report = tmp_path / "reviewed.json"
    _write_valid_report(report)
    head = git(repo, "rev-parse", "HEAD")

    def cli(*flags, pinned=None):
        return subprocess.run(
            [sys.executable, str(script), "--root", str(repo), "--head", pinned or head, *map(str, flags)],
            cwd=tmp_path, check=False, capture_output=True, text=True, timeout=10,
        )

    clean = cli()
    assert clean.returncode == 0 and json.loads(clean.stdout)["head_sha"] == head
    ok = cli("--suite", "new-project", "--report", report)
    assert ok.returncode == 0 and json.loads(ok.stdout)["status"] == "measured"
    missing = cli("--suite", "new-project", "--report", tmp_path / "missing")
    assert missing.returncode == 1 and json.loads(missing.stdout)["reason_code"] == "coverage-report-missing"
    for args in [("--suite", "new-project"), ("--report", report)]:
        unpaired = cli(*args)
        assert unpaired.returncode == 2 and not unpaired.stdout
        assert "--suite and --report are required together" in unpaired.stderr
    wrong = cli(pinned="f" * 40)
    assert wrong.returncode == 2 and not wrong.stdout and "coverage inventory/refusal" in wrong.stderr
    invalid = cli(pinned="not-a-sha")
    assert invalid.returncode == 2 and not invalid.stdout and "invalid pinned commit" in invalid.stderr
    unknown = repo / "newtools" / "another.py"
    unknown.parent.mkdir()
    unknown.write_text("VALUE = 1\n")
    head = commit_fixture(repo, "unclassified")
    blocked = cli()
    assert blocked.returncode == 1 and json.loads(blocked.stdout)["unclassified"] == ["newtools/another.py"]
    incomplete = cli("--allow-unclassified")
    assert incomplete.returncode == 0 and json.loads(incomplete.stdout)["unclassified"] == ["newtools/another.py"]
    refused = cli("--suite", "new-project", "--report", report)
    assert refused.returncode == 2 and not refused.stdout and "unclassified" in refused.stderr
    flag = cli("--allow-unclassified", "--suite", "new-project", "--report", report)
    assert flag.returncode == 2 and "only applies when printing inventory" in flag.stderr


def test_review_python_is_excluded_and_unclassified_non_python_is_outside_scope(repo, monkeypatch):
    from dataclasses import replace
    import agent_os_ci_branch_coverage_inventory as module

    (repo / "scripts" / "other.js").write_text("const useful = true;\n")
    head = commit_fixture(repo, "javascript excluded from Python scope")
    shared = module.discover_sources(repo)
    rows = tuple(
        replace(row, profile="review", reason="test-review-classification")
        if row.path == "scripts/check.py" else row for row in shared.files
    )
    monkeypatch.setattr(module, "discover_sources", lambda *args, **kwargs: replace(shared, files=rows))
    result = discover(repo, head)
    assert result["included_source_files"] == 4
    assert result["unclassified"] == ["scripts/check.py"]
    assert result["excluded"] == [
        {"path": "scripts/check.py", "reason": "test-review-classification"},
        {"path": "tests/test_omit.py", "reason": "maintained-test-or-test-support"},
    ]
    assert all("scripts/other.js" not in suite["tracked"].values() for suite in result["suites"].values())


def test_inventory_owner_paths_include_files_and_packages_at_supported_layouts(repo):
    paths = (
        "src/top.py", "src/deep_pkg/__init__.py", "scripts/sub/nested.py",
        "08_Tooling/plugin/src/module.py", "08_Tooling/plugin/src/plugin/core.py",
        "08_Tooling/plugin/standalone.py",
    )
    for name in paths:
        item = repo / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("VALUE = 1\n")
    result = discover(repo, commit_fixture(repo, "owner layout cases"))
    checks = {
        "root:src": ("package", {"src/top.py": "src/top.py"}),
        "root:deep_pkg": ("package", {"src/deep_pkg/__init__.py": "src/deep_pkg/__init__.py"}),
        "root:scripts": ("scripts", {"scripts/check.py": "scripts/check.py", "scripts/sub/nested.py": "scripts/sub/nested.py"}),
        "plugin": ("package", {"src/module.py": "08_Tooling/plugin/src/module.py",
                               "src/plugin/core.py": "08_Tooling/plugin/src/plugin/core.py"}),
        "tool:plugin": ("standalone-tooling", {"standalone.py": "08_Tooling/plugin/standalone.py"}),
    }
    for name, (role, tracked) in checks.items():
        assert result["suites"][name]["role"] == role
        assert result["suites"][name]["tracked"] == tracked
    assert result["included_source_files"] == 11 and not result["unclassified"]


def test_repeated_discovery_returns_deterministic_sorted_rosters(repo):
    paths = ("zztools/one.py", "aatools/two.py", "tests/test_zzz.py", "tests/test_aaa.py",
             "scripts/zzz.py", "scripts/aaa.py")
    for name in paths:
        item = repo / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("VALUE = 1\n")
    head = commit_fixture(repo, "deterministic roster")
    first = discover(repo, head)
    second = discover(repo, head)
    assert json.dumps(first) == json.dumps(second)
    assert list(first["suites"]) == sorted(first["suites"])
    assert first["unclassified"] == ["aatools/two.py", "zztools/one.py"]
    assert [row["path"] for row in first["excluded"]] == [
        "tests/test_aaa.py", "tests/test_omit.py", "tests/test_zzz.py",
    ]
    for unit in first["suites"].values():
        assert list(unit["expected"]) == list(unit["tracked"]) == sorted(unit["expected"])
