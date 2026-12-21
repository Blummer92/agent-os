"""Suite lanes for ``scripts/validate-all.sh`` (``scripts/agent_os_ci_root_lanes.py``).

The root and execution-service suites may each run as several concurrent plain-pytest
processes over disjoint whole test modules. These tests run the real runner, the real
helpers and real pytest on a small repository and prove that lanes publish the same
evidence as one process, and that every way a lane can go wrong (a failing test, a
dead lane, a module in no lane, a module in two lanes, an interrupted run) is visible
instead of green.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import agent_os_ci_root_lanes as lanes
from scripts.agent_os_ci_junit_subtest_receipt import parse_pytest_summary

SCRIPTS = Path(__file__).parents[1] / "scripts"
COPIED = (
    "validate-all.sh", "agent_os_ci_test_completeness.py", "agent_os_ci_junit_diff.py",
    "agent_os_ci_junit_validate.py", "agent_os_ci_junit_subtest_receipt.py",
    "agent_os_ci_evidence_health.py", "advisory_evidence_guard.py",
    "agent_os_ci_root_lanes.py", "ci-coverage-suites.tsv",
)
MODULE = (
    "import pytest\n\n"
    "def test_a():\n    assert True\n\n"
    "@pytest.mark.parametrize('x', [1, 2])\ndef test_b(x):\n    assert x\n\n"
    "def test_sub(subtests):\n"
    "    for i in range(2):\n        with subtests.test(i=i):\n            assert True\n"
)


@pytest.fixture
def lane_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "scripts" / "ci_perf").mkdir(parents=True)
    for name in COPIED:
        shutil.copy2(SCRIPTS / name, root / "scripts" / name)
    shutil.copy2(SCRIPTS / "ci_perf" / "root_shadow.py", root / "scripts" / "ci_perf" / "root_shadow.py")
    structural = root / "07_Agent_Tests" / "validate-repo-structure.sh"
    structural.parent.mkdir()
    structural.write_text("#!/usr/bin/env bash\necho STRUCTURE\n", encoding="utf-8")
    (root / "ruff.toml").write_text('[lint]\nselect = ["E9"]\n', encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\naddopts = -v\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    for number in range(6):
        (root / "tests" / f"test_m{number}.py").write_text(MODULE, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def run_aggregate(
    repo: Path, tmp_path: Path, *, lanes_setting: str, junit: str, extra: dict[str, str] | None = None,
    exec_lanes_setting: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in {"CI_JUNIT_DIR", "CI_COVERAGE_DIR", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST",
                        "PYTHONPATH", "VALIDATE_ALL_EXECUTION_SERVICE_LANES"}}
    (tmp_path / "tmp").mkdir(exist_ok=True)
    env.update(PYTHON_BIN=sys.executable, CI_JUNIT_DIR=str(tmp_path / junit),
               VALIDATE_ALL_ROOT_LANES=lanes_setting, TMPDIR=str(tmp_path / "tmp"))
    if exec_lanes_setting is not None:
        env["VALIDATE_ALL_EXECUTION_SERVICE_LANES"] = exec_lanes_setting
    env.update(extra or {})
    return subprocess.run(
        ["bash", str(repo / "scripts" / "validate-all.sh")], cwd=repo, env=env, text=True,
        capture_output=True, check=False, timeout=240,
    )


def testcases(junit: Path) -> dict[tuple[str, str], str]:
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None
    outcomes = {}
    for case in suite.findall("testcase"):
        kind = next((child.tag for child in case if child.tag in {"failure", "error", "skipped"}), "passed")
        outcomes[(case.get("classname", ""), case.get("name", ""))] = kind
    return outcomes


def manifest_rows(junit_dir: Path) -> dict[str, list[str]]:
    lines = (junit_dir / "manifest.tsv").read_text(encoding="utf-8").splitlines()[1:]
    return {fields[0]: fields[3:6] for fields in (line.split("\t") for line in lines)}


def test_lanes_publish_the_same_evidence_as_one_process(lane_repo: Path, tmp_path: Path) -> None:
    single = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="one")
    split = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="three")
    assert single.returncode == 0, single.stdout + single.stderr
    assert split.returncode == 0, split.stdout + split.stderr
    assert "ROOT LANES" not in single.stdout
    assert "ROOT LANES: 3 concurrent pytest processes" in split.stdout
    one, three = tmp_path / "one", tmp_path / "three"
    assert testcases(one / "root.xml") == testcases(three / "root.xml")
    assert len(testcases(three / "root.xml")) == 24
    totals = [ET.parse(d / "root.xml").getroot().find("testsuite").attrib for d in (one, three)]
    for key in ("tests", "failures", "errors", "skipped"):
        assert totals[0][key] == totals[1][key]
    assert manifest_rows(one) == manifest_rows(three)
    assert manifest_rows(three)["root"] == ["PASS", "0", "EXECUTED_PASS"]
    receipts = [json.loads((d / "test-completeness-root.json").read_text()) for d in (one, three)]
    assert receipts[0] == receipts[1]
    assert receipts[1]["verdict"] == "COMPLETE" and receipts[1]["executed_count"] == 24
    subtests = [json.loads((d / "junit-subtest-receipt-root.json").read_text()) for d in (one, three)]
    for key in ("subtests_passed", "passed", "junit_tests", "junit_testcase_elements"):
        assert subtests[0][key] == subtests[1][key]
    assert subtests[1]["subtests_passed"] == 12


def test_failing_test_in_one_lane_fails_the_aggregate_and_keeps_every_lane_result(
    lane_repo: Path, tmp_path: Path
) -> None:
    (lane_repo / "tests" / "test_m3.py").write_text(MODULE + "\ndef test_broken():\n    assert False\n", encoding="utf-8")
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="junit")
    assert result.returncode == 1, result.stdout + result.stderr
    junit = tmp_path / "junit"
    outcomes = testcases(junit / "root.xml")
    assert len(outcomes) == 25
    assert [key for key, kind in outcomes.items() if kind == "failure"] == [("tests.test_m3", "test_broken")]
    assert manifest_rows(junit)["root"] == ["FAIL", "1", "EXECUTED_FAIL"]
    assert "OVERALL STATUS\nFAIL" in result.stdout


def test_a_lane_that_dies_publishes_no_root_junit(lane_repo: Path, tmp_path: Path) -> None:
    (lane_repo / "tests" / "test_m2.py").write_text("import os\nos._exit(7)\n", encoding="utf-8")
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="junit")
    assert result.returncode == 1, result.stdout + result.stderr
    junit = tmp_path / "junit"
    assert not (junit / "root.xml").exists()
    status, _code, classification = manifest_rows(junit)["root"]
    assert (status, classification) == ("FAIL", "NOT_EXECUTED_SETUP_FAILURE")
    assert "lane evidence could not be merged" in result.stdout + result.stderr


def _mutate_helper(repo: Path, old: str, new: str) -> None:
    path = repo / "scripts" / "agent_os_ci_root_lanes.py"
    source = path.read_text(encoding="utf-8")
    assert source.count(old) == 1
    path.write_text(source.replace(old, new), encoding="utf-8")


PLAN_WRITE = '(out / f"lane-{index}.paths").write_text("\\n".join(lane) + "\\n", encoding="utf-8")'


def test_a_plan_that_omits_a_module_cannot_be_complete(lane_repo: Path, tmp_path: Path) -> None:
    _mutate_helper(
        lane_repo, PLAN_WRITE,
        '(out / f"lane-{index}.paths").write_text("\\n".join(lane[1:] if index == 0 else lane) + "\\n", encoding="utf-8")',
    )
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="junit")
    assert result.returncode == 1, result.stdout + result.stderr
    junit = tmp_path / "junit"
    receipt = json.loads((junit / "test-completeness-root.json").read_text())
    assert receipt["verdict"] == "INCOMPLETE" and receipt["missing_count"] == 4
    rows = manifest_rows(junit)
    assert rows["test selection completeness: root"][2] == "TEST_SELECTION_INCOMPLETE"


def test_a_plan_that_runs_a_module_twice_is_refused(lane_repo: Path, tmp_path: Path) -> None:
    _mutate_helper(
        lane_repo, PLAN_WRITE,
        '(out / f"lane-{index}.paths").write_text("\\n".join(lane + ([first] if index == 1 else [])) + "\\n", '
        'encoding="utf-8")',
    )
    _mutate_helper(lane_repo, "    for index, lane in enumerate(split):\n",
                   "    first = split[0][0]\n    for index, lane in enumerate(split):\n")
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="junit")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "appears in two lanes" in result.stdout + result.stderr
    junit = tmp_path / "junit"
    assert not (junit / "root.xml").exists()
    assert manifest_rows(junit)["root"][0] == "FAIL"


def test_an_unusable_plan_falls_back_to_the_single_process_run(lane_repo: Path, tmp_path: Path) -> None:
    _mutate_helper(lane_repo, "    lanes = choose_lane_count(requested, len(modules), min_modules)\n",
                   "    raise LaneError('planner broken')\n")
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="3", junit="junit")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "planner unavailable; running the root suite as one process" in result.stdout + result.stderr
    assert "ROOT LANES" not in result.stdout
    assert manifest_rows(tmp_path / "junit")["root"] == ["PASS", "0", "EXECUTED_PASS"]


def test_small_root_suites_are_not_split_in_auto_mode(lane_repo: Path, tmp_path: Path) -> None:
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="auto", junit="junit")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ROOT LANES" not in result.stdout


@pytest.mark.parametrize("value", ["0", "5", "x", ""])
def test_invalid_lane_setting_is_rejected_before_validation(lane_repo: Path, tmp_path: Path, value: str) -> None:
    result = run_aggregate(lane_repo, tmp_path, lanes_setting=value, junit="junit",
                           extra={"VALIDATE_ALL_ROOT_LANES": value})
    # An empty value takes the default (auto); everything else is a runner error.
    if value == "":
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 2
        assert "VALIDATE_ALL_ROOT_LANES must be auto or an integer from 1 to 4" in result.stderr


def _parent(pid: int) -> int:
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return int(out.stdout.strip() or 0)


def _alive(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                           check=False).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_terminating_the_lane_runner_stops_every_lane_and_nested_process(
    lane_repo: Path, tmp_path: Path
) -> None:
    pids = tmp_path / "pids"
    pids.mkdir()
    sleeper = (
        "import os, subprocess, time\n"
        "from pathlib import Path\n"
        "def test_never_finishes():\n"
        "    child = subprocess.Popen(['sleep', '120'])\n"
        f"    marker = Path({str(pids)!r}) / __name__.split('.')[-1]\n"
        "    temporary = marker.with_suffix('.tmp')\n"
        "    temporary.write_text(f'{os.getpid()} {child.pid}')\n"
        "    temporary.replace(marker)\n"
        "    time.sleep(120)\n"
    )
    # Independent collection imports these modules too. Block only in the
    # test body, so marker PIDs always describe execution rather than collection.
    for number in range(3):
        (lane_repo / "tests" / f"test_m{number}.py").write_text(sleeper, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in {"CI_JUNIT_DIR", "PYTEST_ADDOPTS", "PYTHONPATH"}}
    env.update(PYTHON_BIN=sys.executable, VALIDATE_ALL_ROOT_LANES="3", TMPDIR=str(tmp_path))
    runner = subprocess.Popen(
        ["bash", str(lane_repo / "scripts" / "validate-all.sh")], cwd=lane_repo, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 90
        while len(list(pids.glob("test_m[0-2]"))) < 3 and time.monotonic() < deadline:
            time.sleep(0.2)
        recorded = [tuple(map(int, path.read_text().split())) for path in pids.glob("test_m[0-2]")]
        assert len(recorded) == 3, "every lane should be running its blocking test"
        # pytest -> lane subshell -> the subshell executing run_suite_lanes (its TERM trap).
        lane_runner = {_parent(_parent(pytest_pid)) for pytest_pid, _ in recorded}
        assert len(lane_runner) == 1
        os.kill(lane_runner.pop(), signal.SIGTERM)
        deadline = time.monotonic() + 30
        everything = [pid for pair in recorded for pid in pair]
        while any(_alive(pid) for pid in everything) and time.monotonic() < deadline:
            time.sleep(0.2)
        survivors = [pid for pid in everything if _alive(pid)]
        assert survivors == [], f"processes left behind: {survivors}"
    finally:
        if runner.poll() is None:
            runner.terminate()
        runner.communicate(timeout=15)


# --- execution-service lanes --------------------------------------------------------


EXEC_SUITE = "08_Tooling/agent-os-execution-service"
EXEC_KEY = "08_Tooling__agent-os-execution-service"


def add_execution_service(repo: Path) -> Path:
    """A synthetic execution-service suite: tests plus a src package, no coverage
    target in the copied ci-coverage-suites.tsv, no pytest inifile of its own."""
    suite = repo / EXEC_SUITE
    (suite / "src" / "agent_os_execution_service").mkdir(parents=True)
    (suite / "src" / "agent_os_execution_service" / "__init__.py").write_text("", encoding="utf-8")
    (suite / "tests").mkdir()
    (suite / "tests" / "__init__.py").write_text("", encoding="utf-8")
    for number in range(6):
        (suite / "tests" / f"test_e{number}.py").write_text(MODULE, encoding="utf-8")
    return suite


def test_execution_service_lanes_publish_the_same_evidence_as_one_process(
    lane_repo: Path, tmp_path: Path
) -> None:
    add_execution_service(lane_repo)
    single = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="one", exec_lanes_setting="1")
    split = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="three", exec_lanes_setting="3")
    assert single.returncode == 0, single.stdout + single.stderr
    assert split.returncode == 0, split.stdout + split.stderr
    assert "EXECUTION-SERVICE LANES" not in single.stdout
    assert "EXECUTION-SERVICE LANES: 3 concurrent pytest processes" in split.stdout
    one, three = tmp_path / "one", tmp_path / "three"
    assert testcases(one / f"{EXEC_KEY}.xml") == testcases(three / f"{EXEC_KEY}.xml")
    assert len(testcases(three / f"{EXEC_KEY}.xml")) == 24
    totals = [ET.parse(d / f"{EXEC_KEY}.xml").getroot().find("testsuite").attrib for d in (one, three)]
    for key in ("tests", "failures", "errors", "skipped"):
        assert totals[0][key] == totals[1][key]
    assert manifest_rows(one) == manifest_rows(three)
    assert manifest_rows(three)[EXEC_SUITE] == ["PASS", "0", "EXECUTED_PASS"]
    receipts = [json.loads((d / f"test-completeness-{EXEC_KEY}.json").read_text()) for d in (one, three)]
    assert receipts[0] == receipts[1]
    assert receipts[1]["verdict"] == "COMPLETE" and receipts[1]["executed_count"] == 24
    subtests = [json.loads((d / f"junit-subtest-receipt-{EXEC_KEY}.json").read_text()) for d in (one, three)]
    for key in ("subtests_passed", "passed", "junit_tests", "junit_testcase_elements"):
        assert subtests[0][key] == subtests[1][key]
    assert subtests[1]["subtests_passed"] == 12


def test_execution_service_lanes_resolve_repo_root_scripts_imports(
    lane_repo: Path, tmp_path: Path
) -> None:
    # The real execution-service src imports repo-root "scripts.*" packages,
    # which single-process collection resolves only because alphabetically
    # earlier test modules insert the root into sys.path at import time. A
    # lane must not depend on containing such a module first.
    suite = add_execution_service(lane_repo)
    # Mirror the real suite: an alphabetically early module inserts the repo
    # root into sys.path (so single-process and reference collections resolve
    # scripts.*), while the count-only partition puts the scripts-importing
    # module in a different lane than the bootstrapper.
    (suite / "tests" / "test_a_bootstrap.py").write_text(
        "import sys\nfrom pathlib import Path\n\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[3]))\n\n"
        "def test_bootstrap():\n    assert True\n",
        encoding="utf-8",
    )
    (suite / "tests" / "test_z_scripts_import.py").write_text(
        "from scripts import agent_os_ci_root_lanes\n\n"
        "def test_scripts_import():\n    assert agent_os_ci_root_lanes.MAX_LANES == 4\n",
        encoding="utf-8",
    )
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="junit", exec_lanes_setting="3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EXECUTION-SERVICE LANES: 3 concurrent pytest processes" in result.stdout
    assert manifest_rows(tmp_path / "junit")[EXEC_SUITE] == ["PASS", "0", "EXECUTED_PASS"]


def test_execution_service_planner_failure_falls_back_to_the_single_process_run(
    lane_repo: Path, tmp_path: Path
) -> None:
    add_execution_service(lane_repo)
    _mutate_helper(lane_repo, "    lanes = choose_lane_count(requested, len(modules), min_modules)\n",
                   "    raise LaneError('planner broken')\n")
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="junit", exec_lanes_setting="3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "execution-service lanes: planner unavailable; running the execution-service suite as one process" \
        in result.stdout + result.stderr
    assert "EXECUTION-SERVICE LANES" not in result.stdout
    assert manifest_rows(tmp_path / "junit")[EXEC_SUITE] == ["PASS", "0", "EXECUTED_PASS"]


def test_a_coverage_target_keeps_execution_service_single_process(
    lane_repo: Path, tmp_path: Path
) -> None:
    pytest.importorskip("pytest_cov")
    add_execution_service(lane_repo)
    tsv = lane_repo / "scripts" / "ci-coverage-suites.tsv"
    tsv.write_text(
        tsv.read_text(encoding="utf-8") + "agent-os-execution-service\tagent_os_execution_service\tterm\n",
        encoding="utf-8",
    )
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="junit", exec_lanes_setting="3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EXECUTION-SERVICE LANES" not in result.stdout
    assert "--cov=src/agent_os_execution_service" in result.stdout
    assert manifest_rows(tmp_path / "junit")[EXEC_SUITE] == ["PASS", "0", "EXECUTED_PASS"]


@pytest.mark.parametrize("value", ["0", "5", "x", ""])
def test_invalid_execution_service_lane_setting_is_rejected_before_validation(
    lane_repo: Path, tmp_path: Path, value: str
) -> None:
    result = run_aggregate(lane_repo, tmp_path, lanes_setting="1", junit="junit",
                           exec_lanes_setting=value)
    # An empty value takes the default (auto); everything else is a runner error.
    if value == "":
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 2
        assert "VALIDATE_ALL_EXECUTION_SERVICE_LANES must be auto or an integer from 1 to 4" in result.stderr


# --- the helper itself --------------------------------------------------------------


def _write_modules(tmp_path: Path, count: int) -> Path:
    for number in range(count):
        path = tmp_path / "tests" / f"sub{number % 3}" / f"test_file{number}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_one():\n    pass\n\ndef test_two():\n    pass\n", encoding="utf-8")
    (tmp_path / "tests" / "helper.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "__pycache__").mkdir()
    (tmp_path / "tests" / "__pycache__" / "test_stale.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "build" / "lib").mkdir(parents=True)
    (tmp_path / "tests" / "build" / "lib" / "test_built.py").write_text("", encoding="utf-8")
    return tmp_path


def test_plan_is_a_disjoint_cover_of_exactly_the_collected_modules(tmp_path: Path) -> None:
    repo = _write_modules(tmp_path, 12)
    out = tmp_path / "plan"
    assert lanes.plan(repo, "4", 64, None, out) == 4
    seen = [line for k in range(4) for line in (out / f"lane-{k}.paths").read_text().split()]
    assert sorted(seen) == lanes.root_test_modules(repo) and len(set(seen)) == 12 == len(seen)
    assert not any("helper" in name or "__pycache__" in name or "build" in name for name in seen)


def test_weights_balance_lanes_but_never_change_membership(tmp_path: Path) -> None:
    repo = _write_modules(tmp_path, 8)
    heavy = "tests/sub0/test_file0.py"
    weights = tmp_path / "w.json"
    light = {m: 1.0 for m in lanes.root_test_modules(repo)}
    weights.write_text(json.dumps({"modules": {**light, heavy: 500.0}}), encoding="utf-8")
    out = tmp_path / "plan"
    assert lanes.plan(repo, "2", 64, weights, out) == 2
    groups = [(out / f"lane-{k}.paths").read_text().split() for k in range(2)]
    assert sorted(groups[0] + groups[1]) == lanes.root_test_modules(repo)
    assert [heavy] in groups
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    assert lanes.read_weights(bad) == {} and lanes.read_weights(tmp_path / "missing.json") == {}


def test_auto_lane_count_is_conservative(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lanes, "available_memory_mib", lambda: 16000)
    for cpus, modules, expected in ((2, 700, 1), (3, 700, 3), (4, 700, 4), (8, 700, 4), (4, 10, 1), (4, 64, 4)):
        monkeypatch.setattr(lanes, "cpu_count", lambda cpus=cpus: cpus)
        assert lanes.choose_lane_count("auto", modules, 64) == expected, (cpus, modules)
    monkeypatch.setattr(lanes, "cpu_count", lambda: 8)
    monkeypatch.setattr(lanes, "available_memory_mib", lambda: 2500)
    assert lanes.choose_lane_count("auto", 700, 64) == 2
    monkeypatch.setattr(lanes, "available_memory_mib", lambda: 500)
    assert lanes.choose_lane_count("auto", 700, 64) == 1
    monkeypatch.setattr(lanes, "available_memory_mib", lambda: None)
    assert lanes.choose_lane_count("auto", 700, 64) == 4
    # An explicit count is honoured but never exceeds the module count or four lanes.
    assert lanes.choose_lane_count("3", 2, 64) == 2 and lanes.choose_lane_count("4", 700, 64) == 4


def _lane_files(directory: Path, index: int, cases: list[tuple[str, str]], *, tests: int | None = None,
                failures: int = 0, summary: str | None = "=== 2 passed in 1.50s ===") -> None:
    rows = "".join(f'<testcase classname="{c}" name="{n}" time="0.001"/>' for c, n in cases)
    (directory / f"lane-{index}.xml").write_text(
        f'<?xml version="1.0"?><testsuites name="pytest tests"><testsuite name="pytest" errors="0" '
        f'failures="{failures}" skipped="0" tests="{tests if tests is not None else len(cases)}" time="1.5" '
        f'timestamp="2026-01-0{index + 1}T00:00:00" hostname="h">{rows}</testsuite></testsuites>',
        encoding="utf-8")
    if summary is not None:
        (directory / f"lane-{index}.out").write_text(f"noise\n{summary}\n", encoding="utf-8")


def test_merge_sums_counts_keeps_every_case_and_one_parsable_summary(tmp_path: Path) -> None:
    _lane_files(tmp_path, 0, [("a", "t1"), ("a", "t2")], tests=5, summary="=== 2 passed, 3 subtests passed in 1.50s ===")
    _lane_files(tmp_path, 1, [("b", "t1")], failures=1, summary="=== 1 failed, 1 skipped, 1 warning in 2.25s (0:00:02) ===")
    output = tmp_path / "root.xml"
    summary = lanes.merge(tmp_path, 2, output)
    suite = ET.parse(output).getroot().find("testsuite")
    assert suite is not None
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors"), suite.get("skipped")) == ("6", "1", "0", "0")
    assert [(c.get("classname"), c.get("name")) for c in suite.findall("testcase")] == [("a", "t1"), ("a", "t2"), ("b", "t1")]
    assert suite.get("time") == "1.500" and suite.get("timestamp") == "2026-01-01T00:00:00"
    assert summary == "=== 1 failed, 2 passed, 1 skipped, 3 subtests passed, 1 warning in 2.25s ==="
    assert parse_pytest_summary("log\n" + summary) == {
        "passed": 2, "failed": 1, "skipped": 1, "subtests_passed": 3, "warnings": 1,
        "xfailed": 0, "xpassed": 0, "errors": 0,
    }


@pytest.mark.parametrize("problem", ["duplicate", "missing-xml", "malformed-xml", "no-summary", "bad-segment", "two-suites"])
def test_merge_fails_closed_and_publishes_nothing(tmp_path: Path, problem: str) -> None:
    _lane_files(tmp_path, 0, [("a", "t1")])
    _lane_files(tmp_path, 1, [("a", "t1") if problem == "duplicate" else ("b", "t1")])
    if problem == "missing-xml":
        (tmp_path / "lane-1.xml").unlink()
    elif problem == "malformed-xml":
        (tmp_path / "lane-1.xml").write_text("<testsuites><testsuite", encoding="utf-8")
    elif problem == "no-summary":
        (tmp_path / "lane-1.out").write_text("crashed\n", encoding="utf-8")
    elif problem == "bad-segment":
        (tmp_path / "lane-1.out").write_text("=== 2 passed, 1 mystery in 1.00s ===\n", encoding="utf-8")
    elif problem == "two-suites":
        (tmp_path / "lane-1.xml").write_text(
            '<testsuites><testsuite tests="0" failures="0" errors="0" skipped="0"/>'
            '<testsuite tests="0" failures="0" errors="0" skipped="0"/></testsuites>', encoding="utf-8")
    output = tmp_path / "root.xml"
    with pytest.raises(lanes.LaneError):
        lanes.merge(tmp_path, 2, output)
    assert not output.exists() and not list(tmp_path.glob("*.merge-tmp"))
    assert lanes.main(["merge", "--dir", str(tmp_path), "--lanes", "2", "--junit-out", str(output)]) == 2


def test_root_lane_timeout_does_not_publish_partial_junit(lane_repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "lane.pid"
    (lane_repo / "tests" / "test_hanging_lane.py").write_text(
        "import os, signal, time\nfrom pathlib import Path\n"
        "def test_hang():\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"    Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "    time.sleep(60)\n", encoding="utf-8",
    )
    result = run_aggregate(
        lane_repo, tmp_path, lanes_setting="3", junit="junit",
        extra={"VALIDATE_ALL_SUITE_TIMEOUT": "5"},
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "suite timed out" in result.stdout
    junit_dir = tmp_path / "junit"
    assert manifest_rows(junit_dir)["root"] == ["FAIL", "124", "NOT_EXECUTED_SETUP_FAILURE"]
    assert not (junit_dir / "root.xml").exists()
    pid = marker.read_text(encoding="utf-8").strip()
    assert not _alive(int(pid))


def test_count_only_plan_ignores_root_weights_and_slow_file_bias(tmp_path: Path) -> None:
    # One module carries the root slow-file name and a huge root weight; a
    # count-only (non-root) plan must balance by test count alone, so the
    # grouping equals the plain count partition and membership is the cover.
    from collections import Counter

    from scripts.ci_perf.root_shadow import partition

    names = ["test_agent_os_ci_test_completeness.py"] + [f"test_file{n}.py" for n in range(7)]
    for name in names:
        path = tmp_path / "tests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_one():\n    pass\n", encoding="utf-8")
    weights = tmp_path / "w.json"
    weights.write_text(
        json.dumps({"modules": {
            **{f"tests/test_file{n}.py": 1.0 for n in range(7)},
            "tests/test_agent_os_ci_test_completeness.py": 100000.0,
        }}),
        encoding="utf-8",
    )
    out = tmp_path / "plan"
    assert lanes.plan(tmp_path, "2", 64, weights, out, count_only=True) == 2
    groups = [(out / f"lane-{k}.paths").read_text().split() for k in range(2)]
    modules = lanes.suite_test_modules(tmp_path)
    assert sorted(groups[0] + groups[1]) == modules
    counts = Counter({m: 1 for m in modules})
    assert groups == partition(counts, None, count_only=True, lanes=2)
    # The same inputs without count_only do apply the root bias/weights.
    biased = tmp_path / "biased"
    assert lanes.plan(tmp_path, "2", 64, weights, biased) == 2
    biased_groups = [(biased / f"lane-{k}.paths").read_text().split() for k in range(2)]
    assert biased_groups != groups
    assert ["tests/test_agent_os_ci_test_completeness.py"] in biased_groups


def test_discovery_matches_python_files_and_excludes_suffix_test_modules(tmp_path: Path) -> None:
    # pytest.ini sets python_files = test_*.py, so *_test.py is not collected
    # by the reference collection and must not be laned either.
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_real.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    (tmp_path / "tests" / "helper_test.py").write_text("def test_two():\n    pass\n", encoding="utf-8")
    assert lanes.suite_test_modules(tmp_path) == ["tests/test_real.py"]
    assert lanes.root_test_modules(tmp_path) == ["tests/test_real.py"]
