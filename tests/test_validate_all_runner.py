from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.ci_aggregate_contract import assert_single_hosted_aggregate


SOURCE_SCRIPT = Path(__file__).parents[1] / "scripts" / "validate-all.sh"
RUNNER_HELPERS = ("agent_os_ci_test_completeness.py", "agent_os_ci_junit_diff.py", "agent_os_ci_junit_validate.py", "agent_os_ci_junit_subtest_receipt.py", "agent_os_ci_evidence_health.py", "advisory_evidence_guard.py")


def _write_test(path: Path, *, failing: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    assertion = "assert False" if failing else "assert True"
    path.write_text(f"def test_example():\n    {assertion}\n", encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(SOURCE_SCRIPT, root / "scripts" / "validate-all.sh")
    for helper in RUNNER_HELPERS:
        shutil.copy2(SOURCE_SCRIPT.parent / helper, root / "scripts" / helper)
    shutil.copy2(SOURCE_SCRIPT.parent / "ci-coverage-suites.tsv", root / "scripts")
    os.chmod(root / "scripts" / "validate-all.sh", 0o755)
    structural = root / "07_Agent_Tests" / "validate-repo-structure.sh"
    structural.parent.mkdir(parents=True)
    structural.write_text(
        '#!/usr/bin/env bash\necho "STRUCTURE_MARKER"\necho "STRUCTURE_PYTHON_BIN=${PYTHON_BIN:-}"\nexit "${STRUCTURE_EXIT:-0}"\n',
        encoding="utf-8",
    )
    os.chmod(structural, 0o755)
    _write_test(root / "tests" / "test_root.py")
    shim = root / "fake-python"
    shim.write_text(
        "#!" + sys._base_executable + "\n"
        "import os, pathlib, sys, time\n"
        "args = sys.argv[1:]\n"
        "if args and args[0] == '-':\n"
        "    sys.argv = args\n"
        "    exec(compile(sys.stdin.read(), '<stdin>', 'exec'))\n"
        "    raise SystemExit(0)\n"
        "def change_junit():\n"
        "    target = os.environ.get('FIXTURE_CHANGE_JUNIT')\n"
        "    if target and pathlib.Path(target).exists():\n"
        "        path = pathlib.Path(target)\n"
        "        raw = path.read_text()\n"
        "        if 'hostname=' not in raw: path.write_text(raw.replace('name=\"pytest\"', 'name=\"pytest\" hostname=\"changed\"'))\n"
        "if args and args[0].endswith('.py') and pathlib.Path(args[0]).is_file():\n"
        "    # The completeness judge runs after the suite, while reference collections are recorded\n"
        "    # concurrently with it, so a post-suite artifact change can only be simulated here:\n"
        "    # a collection-time change would race the suite writing its JUnit.\n"
        "    if args[0].endswith('agent_os_ci_test_completeness.py') and '--record-reference' not in args: change_junit()\n"
        "    import runpy\n"
        "    sys.path.insert(0, str(pathlib.Path(args[0]).resolve().parent))  # like `python script.py`\n"
        "    sys.argv = args\n"
        "    runpy.run_path(args[0], run_name='__main__')\n"
        "    raise SystemExit(0)\n"
        "if len(args) >= 3 and args[:2] == ['-m', 'pytest'] and '--collect-only' in args:\n"
        "    print('m.py::t')  # the one test the shim's JUnit reports\n"
        "    raise SystemExit(0)\n"
        "if args == ['-m', 'pytest', '--version']:\n"
        "    print('pytest 9.0')\n"
        "    raise SystemExit(0)\n"
        "if args == ['-m', 'ruff', 'check', '.']:\n"
        "    print('RUFF_MARKER')\n"
        "    raise SystemExit(0)\n"
        "if len(args) >= 3 and args[:2] == ['-m', 'pytest']:\n"
        "    target = args[2]\n"
        "    print('PYTEST_MARKER ' + target)\n"
        "    print('CWD_MARKER ' + os.getcwd())\n"
        "    print('PYTHONPATH_MARKER ' + os.environ.get('PYTHONPATH', ''))\n"
        "    print('COVERAGE_FILE_MARKER ' + os.environ.get('COVERAGE_FILE', ''))\n"
        "    if 'CI_COVERAGE_DIR' in os.environ or 'CI_JUNIT_DIR' in os.environ: raise SystemExit(42)\n"
        "    for arg in args:\n"
        "        if arg.startswith('--cov-'): print('COVERAGE_ARGUMENT ' + arg)\n"
        "    barrier = os.environ.get('PYTEST_BARRIER_DIR')\n"
        "    cwd_name = pathlib.Path.cwd().name\n"
        "    if barrier and cwd_name.startswith('pkg-'):\n"
        "        barrier_path = pathlib.Path(barrier)\n"
        "        barrier_path.mkdir(parents=True, exist_ok=True)\n"
        "        (barrier_path / cwd_name).touch()\n"
        "        deadline = time.monotonic() + 3\n"
        "        while len(list(barrier_path.iterdir())) < 2 and time.monotonic() < deadline:\n"
        "            time.sleep(0.02)\n"
        "        if len(list(barrier_path.iterdir())) < 2:\n"
        "            print('BARRIER_TIMEOUT ' + cwd_name)\n"
        "            raise SystemExit(6)\n"
        "    for arg in args:\n"
        "        if arg.startswith('--junitxml='):\n"
        "            junit = pathlib.Path(arg.split('=', 1)[1])\n"
        "            junit.parent.mkdir(parents=True, exist_ok=True)\n"
        "            junit.write_text('<testsuites><testsuite name=\"pytest\" tests=\"1\" failures=\"0\" errors=\"0\" skipped=\"0\"><testcase classname=\"m\" name=\"t\"/></testsuite></testsuites>')\n"
        "    if os.environ.get('FIXTURE_SUBTEST_SUMMARY'): print('=== 1 passed, 1 subtests passed in 0.01s ===')\n"
        "    should_fail = 'fail' in target\n"
        "    if pathlib.Path(target).is_dir():\n"
        "        should_fail = should_fail or any(pathlib.Path(target).rglob('test_*fail.py'))\n"
        "    if should_fail:\n"
        "        raise SystemExit(1)\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(3)\n",
        encoding="utf-8",
    )
    os.chmod(shim, 0o755)
    return root


def run(
    repo: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged["PYTHON_BIN"] = str(repo / "fake-python")
    # Never let a CI_JUNIT_DIR inherited from the outer run leak fixture
    # receipts into the production artifact directory: these tests assert
    # on stdout, not on receipts, so drop it unless a caller sets it
    # explicitly for this invocation.
    merged.pop("CI_JUNIT_DIR", None)
    if env:
        merged.update(env)
    return subprocess.run(
        [str(repo / "scripts" / "validate-all.sh"), *args],
        cwd=repo,
        env=merged,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def test_runner_does_not_leak_into_inherited_ci_junit_dir(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted CI on PR #3817 showed fixture receipts (1-test collections
    from this file's fake repos) overwriting the production receipts in
    the aggregate artifact: run() inherited CI_JUNIT_DIR from the outer
    run. The runner must drop it unless a caller sets it explicitly."""
    junit_dir = tmp_path / "junit"
    junit_dir.mkdir()
    monkeypatch.setenv("CI_JUNIT_DIR", str(junit_dir))
    result = run(repo)
    assert result.returncode == 0, result.stderr + result.stdout
    assert list(junit_dir.iterdir()) == []


def test_no_argument_behavior_runs_structure_and_root_once(repo: Path) -> None:
    result = run(repo)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.count("STRUCTURE_MARKER") == 1
    assert f"STRUCTURE_PYTHON_BIN={repo / 'fake-python'}" in result.stdout
    assert result.stdout.count("==> root") == 1
    assert "focused:" not in result.stdout
    assert "OVERALL STATUS\nPASS" in result.stdout


def test_one_focused_target_runs_before_structure(repo: Path) -> None:
    result = run(
        repo,
        "--focused",
        "tests/test_root.py",
        "--focused-maxfail",
        "1",
    )
    assert result.returncode == 0
    assert result.stdout.index("==> focused: tests/test_root.py") < result.stdout.index(
        "STRUCTURE_MARKER"
    )
    assert "--maxfail=1" in result.stdout
    assert result.stdout.count("==> root") == 1


def test_multiple_focused_targets_preserve_declared_order(repo: Path) -> None:
    _write_test(repo / "tests" / "test_second.py")
    result = run(
        repo,
        "--focused",
        "tests/test_second.py",
        "--focused",
        "tests/test_root.py",
    )
    assert result.returncode == 0
    assert result.stdout.index("focused: tests/test_second.py") < result.stdout.index(
        "focused: tests/test_root.py"
    )


def test_valid_nested_package_target_uses_package_src(repo: Path) -> None:
    _write_test(repo / "pkg" / "tests" / "test_pkg.py")
    (repo / "pkg" / "src").mkdir(parents=True)
    result = run(repo, "--focused", "pkg/tests/test_pkg.py")
    assert result.returncode == 0, result.stderr + result.stdout
    assert "cd pkg && PYTHONPATH=src" in result.stdout
    assert result.stdout.count("==> pkg") == 1


def test_exact_tests_segment_ignores_tests_prefixed_parent(repo: Path) -> None:
    package_root = repo / "alpha" / "tests_support"
    _write_test(package_root / "tests" / "test_pkg.py")
    (package_root / "src" / "example_package").mkdir(parents=True)

    result = run(
        repo,
        "--focused",
        "alpha/tests_support/tests/test_pkg.py",
    )

    assert result.returncode == 0, result.stderr + result.stdout
    assert "cd alpha/tests_support && PYTHONPATH=src" in result.stdout
    assert f"CWD_MARKER {package_root}" in result.stdout
    assert str(package_root / "src") in result.stdout


@pytest.mark.parametrize(
    "target",
    [
        "alpha/tests_support/tests",
        "alpha/tests_support/tests/unit",
    ],
)
def test_package_tests_directories_use_exact_tests_segment(
    repo: Path, target: str
) -> None:
    package_root = repo / "alpha" / "tests_support"
    _write_test(package_root / "tests" / "unit" / "test_pkg.py")
    (package_root / "src" / "example_package").mkdir(parents=True)

    result = run(repo, "--focused", target)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "cd alpha/tests_support && PYTHONPATH=src" in result.stdout
    assert f"CWD_MARKER {package_root}" in result.stdout
    assert str(package_root / "src") in result.stdout


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--focused", ""), "cannot be empty"),
        (("--focused", "missing.py"), "does not exist"),
        (("--focused", "/tmp/test_bad.py"), "repository-relative"),
        (("--focused", "../test_bad.py"), "cannot contain '..'"),
        (("--focused", "-k"), "cannot begin with"),
        (("--focused", "tests/test_root.py;echo"), "unsupported characters"),
        (("--unknown",), "unsupported option"),
        (("positional",), "unexpected positional"),
        (("--focused-maxfail", "1"), "requires at least one"),
        (
            ("--focused", "tests/test_root.py", "--focused-maxfail", "0"),
            "between 1 and 100",
        ),
        (
            ("--focused", "tests/test_root.py", "--focused-maxfail", "-1"),
            "positive integer",
        ),
        (
            ("--focused", "tests/test_root.py", "--focused-maxfail", "101"),
            "between 1 and 100",
        ),
        (
            (
                "--focused",
                "tests/test_root.py",
                "--focused-maxfail",
                "999999999999999999999999",
            ),
            "between 1 and 100",
        ),
        (
            ("--focused", "tests/test_root.py", "--focused-maxfail", "abc"),
            "positive integer",
        ),
    ],
)
def test_invalid_arguments_fail_before_validation(
    repo: Path, args: tuple[str, ...], message: str
) -> None:
    result = run(repo, *args)
    assert result.returncode == 2
    assert message in result.stderr
    assert "STRUCTURE_MARKER" not in result.stdout


@pytest.mark.parametrize("target", [".", "tests", "tests/"])
def test_complete_root_collection_is_rejected_before_execution(
    repo: Path, target: str
) -> None:
    result = run(repo, "--focused", target)
    assert result.returncode == 2
    assert "complete root test suite" in result.stderr
    assert "STRUCTURE_MARKER" not in result.stdout
    assert "PYTEST_MARKER" not in result.stdout


def test_duplicate_focused_target_is_rejected(repo: Path) -> None:
    result = run(
        repo,
        "--focused",
        "tests/test_root.py",
        "--focused",
        "tests/./test_root.py",
    )
    assert result.returncode == 2
    assert "duplicate focused target" in result.stderr


def test_symlink_escape_is_rejected(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write_test(outside / "test_escape.py")
    (repo / "tests" / "escape.py").symlink_to(outside / "test_escape.py")
    result = run(repo, "--focused", "tests/escape.py")
    assert result.returncode == 2
    assert "escapes the repository" in result.stderr


def test_directory_with_symlinked_descendant_is_rejected_before_execution(
    repo: Path, tmp_path: Path
) -> None:
    focused = repo / "tests" / "focused"
    _write_test(focused / "test_safe.py")
    outside = tmp_path / "outside"
    _write_test(outside / "test_escape.py")
    (focused / "test_escape.py").symlink_to(outside / "test_escape.py")

    result = run(repo, "--focused", "tests/focused")

    assert result.returncode == 2
    assert "symlink or repository-escaping test path" in result.stderr
    assert "STRUCTURE_MARKER" not in result.stdout
    assert "PYTEST_MARKER" not in result.stdout


def test_directory_with_symlinked_subdirectory_is_rejected_before_execution(
    repo: Path, tmp_path: Path
) -> None:
    focused = repo / "tests" / "focused"
    _write_test(focused / "test_safe.py")
    outside = tmp_path / "outside"
    _write_test(outside / "test_escape.py")
    (focused / "linked").symlink_to(outside, target_is_directory=True)

    result = run(repo, "--focused", "tests/focused")

    assert result.returncode == 2
    assert "symlink or repository-escaping test path" in result.stderr
    assert "STRUCTURE_MARKER" not in result.stdout
    assert "PYTEST_MARKER" not in result.stdout


def test_non_test_python_file_is_rejected(repo: Path) -> None:
    path = repo / "tests" / "helper.py"
    path.write_text("VALUE = 1\n", encoding="utf-8")
    result = run(repo, "--focused", "tests/helper.py")
    assert result.returncode == 2
    assert "not a pytest test module" in result.stderr


def test_empty_directory_is_rejected(repo: Path) -> None:
    (repo / "tests" / "empty").mkdir()
    result = run(repo, "--focused", "tests/empty")
    assert result.returncode == 2
    assert "contains no pytest test modules" in result.stderr


def test_focused_failure_is_recorded_and_aggregate_continues(repo: Path) -> None:
    _write_test(repo / "tests" / "test_focused_fail.py", failing=True)
    result = run(
        repo,
        "--focused",
        "tests/test_focused_fail.py",
        "--focused-maxfail",
        "1",
    )
    assert result.returncode == 1
    assert "FAIL|focused" not in result.stdout
    assert "FAIL | focused: tests/test_focused_fail.py" in result.stdout
    assert "STRUCTURE_MARKER" in result.stdout
    assert "==> root" in result.stdout
    assert "OVERALL STATUS\nFAIL" in result.stdout


def test_structural_failure_is_recorded_and_aggregate_continues(repo: Path) -> None:
    result = run(repo, env={"STRUCTURE_EXIT": "7"})
    assert result.returncode == 1
    assert "FAIL | structural validation | exit 7" in result.stdout
    assert "==> root" in result.stdout


def test_multiple_failures_remain_visible(repo: Path) -> None:
    _write_test(repo / "tests" / "test_focused_fail.py", failing=True)
    result = run(
        repo,
        "--focused",
        "tests/test_focused_fail.py",
        env={"STRUCTURE_EXIT": "9"},
    )
    assert result.returncode == 1
    assert "focused: tests/test_focused_fail.py" in result.stdout
    assert "structural validation" in result.stdout
    assert result.stdout.count("FAIL |") >= 3


def test_script_contains_no_eval_or_shell_string_execution() -> None:
    content = SOURCE_SCRIPT.read_text(encoding="utf-8")
    assert "eval " not in content
    assert "bash -c" not in content
    assert "sh -c" not in content
    assert 'command=("$PYTHON_BIN" -m pytest' in content


def test_governed_lanes_keep_one_canonical_runner_invocation() -> None:
    root = Path(__file__).parents[1]
    workflow = (root / ".github/workflows/agent-os-validation.yml").read_text(
        encoding="utf-8"
    )
    cloud_build = (root / "cloudbuild.yaml").read_text(encoding="utf-8")
    jobs = yaml.safe_load(workflow)["jobs"]
    scripts = [s.get("run", "") for j in jobs.values() for s in j.get("steps", [])]
    assert_single_hosted_aggregate(root)
    assert cloud_build.count("./scripts/validate-all.sh") == 1
    assert all("bash 07_Agent_Tests/validate-repo-structure.sh" not in run for run in [*scripts, cloud_build])


def test_pr_template_names_focused_and_aggregate_evidence_without_duplication() -> None:
    root = Path(__file__).parents[1]
    template = (root / ".github/PULL_REQUEST_TEMPLATE.md").read_text(
        encoding="utf-8"
    )
    assert "--focused" in template
    assert "synthetic-merge SHA" in template
    assert "bash 07_Agent_Tests/validate-repo-structure.sh" not in template
    assert template.count("./scripts/validate-all.sh") == 1


def test_aggregate_runs_isolated_suites_concurrently_and_reports_discovery_order(
    repo: Path, tmp_path: Path
) -> None:
    _write_test(repo / "pkg-a" / "tests" / "test_a.py")
    _write_test(repo / "pkg-b" / "tests" / "test_b.py")
    barrier = tmp_path / "barrier"

    result = run(
        repo,
        env={
            "PYTEST_BARRIER_DIR": str(barrier),
            "VALIDATE_ALL_MAX_PARALLEL": "2",
        },
    )

    assert result.returncode == 0, result.stderr + result.stdout
    assert "BARRIER_TIMEOUT" not in result.stdout
    checks = result.stdout.split("CHECK RESULTS\n", 1)[1].split("\nTIMING RESULTS", 1)[0]
    assert checks.index("PASS | pkg-a") < checks.index("PASS | pkg-b") < checks.index("PASS | root")


@pytest.mark.parametrize("value", ["0", "9", "abc"])
def test_invalid_parallelism_fails_before_validation(repo: Path, value: str) -> None:
    result = run(repo, env={"VALIDATE_ALL_MAX_PARALLEL": value})
    assert result.returncode == 2
    assert "VALIDATE_ALL_MAX_PARALLEL" in result.stderr
    assert "STRUCTURE_MARKER" not in result.stdout


def test_instructional_materials_suite_is_explicitly_kept_out_of_parallel_batch() -> None:
    content = SOURCE_SCRIPT.read_text(encoding="utf-8")
    assert 'if [ "$suite_name" = "08_Tooling/instructional-materials-coach" ]; then' in content
    assert "flush_parallel_batch" in content


def test_3432_bounded_coverage_in_existing_pytest_invocations(repo: Path) -> None:
    """Coverage augments exactly three suites; no collection is rerun."""
    for name, module in (
        ("workflow-scheduler", "workflow_scheduler"),
        ("reusable-capability-registry", "reusable_capability_registry"),
        ("visual-asset-intake", "visual_asset_intake"),
        ("untargeted-package", "other"),
    ):
        package = repo / "08_Tooling" / name
        _write_test(package / "tests" / "test_package.py")
        (package / "src" / module).mkdir(parents=True)

    result = run(repo, env={"VALIDATE_ALL_MAX_PARALLEL": "3"})

    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.count("PYTEST_MARKER tests") == 5
    checks = result.stdout.split("CHECK RESULTS\n", 1)[1].split("\nTIMING RESULTS", 1)[0]
    for name in (
        "workflow-scheduler",
        "reusable-capability-registry",
        "visual-asset-intake",
        "untargeted-package",
    ):
        assert checks.count("PASS | 08_Tooling/" + name + " |") == 1
    assert "--cov=src/workflow_scheduler --cov-report=term" in checks
    assert "--cov=src/reusable_capability_registry --cov-report=term-missing" in checks
    assert "--cov=src/visual_asset_intake --cov-report=term-missing" in checks
    untargeted = next(line for line in checks.splitlines() if "PASS | 08_Tooling/untargeted-package |" in line)
    assert "--cov=" not in untargeted


def test_3432_parallel_coverage_uses_per_suite_temporary_files(repo: Path) -> None:
    """No parallel suites write the same coverage file or leave files behind."""
    for name, module in (
        ("workflow-scheduler", "workflow_scheduler"),
        ("reusable-capability-registry", "reusable_capability_registry"),
        ("visual-asset-intake", "visual_asset_intake"),
    ):
        package = repo / "08_Tooling" / name
        _write_test(package / "tests" / "test_package.py")
        (package / "src" / module).mkdir(parents=True)

    result = run(repo, env={"VALIDATE_ALL_MAX_PARALLEL": "3"})

    assert result.returncode == 0, result.stderr + result.stdout
    paths = [
        Path(line.removeprefix("COVERAGE_FILE_MARKER "))
        for line in result.stdout.splitlines()
        if line.startswith("COVERAGE_FILE_MARKER ") and line != "COVERAGE_FILE_MARKER "
    ]
    assert len(paths) == 3
    assert len(set(paths)) == 3
    assert all(p.is_absolute() and p.name == ".coverage" for p in paths)
    assert all("agent-os-validate." in str(p) for p in paths)
    assert all(not p.exists() for p in paths)
    assert {p.parent.name for p in paths} == {
        "workflow-scheduler",
        "reusable-capability-registry",
        "visual-asset-intake",
    }


def _install_schedule_trace(repo: Path) -> None:
    """Instrument the fixture Python shim, not production source or real pytest."""
    shim = repo / "fake-python"
    text = shim.read_text(encoding="utf-8")
    anchor = "    cwd_name = pathlib.Path.cwd().name\n"
    injected = (
        "    trace = os.environ.get('PYTEST_SCHEDULE_TRACE_DIR')\n"
        "    if trace and (cwd_name.startswith('pkg-') or cwd_name == 'repo' "
        "or cwd_name == 'instructional-materials-coach'):\n"
        "        import time\n"
        "        trace_path = pathlib.Path(trace)\n"
        "        trace_path.mkdir(parents=True, exist_ok=True)\n"
        "        (trace_path / (cwd_name + '.start')).write_text(str(time.monotonic_ns()))\n"
        "        for item in os.environ.get('PYTEST_SCHEDULE_AWAIT', '').split(','):\n"
        "            if '=' in item:\n"
        "                suite, marker = item.split('=', 1)\n"
        "                if suite == cwd_name:\n"
        "                    deadline = time.monotonic() + 10\n"
        "                    while not (trace_path / marker).exists() and time.monotonic() < deadline:\n"
        "                        time.sleep(0.01)\n"
        "        for item in os.environ.get('PYTEST_SCHEDULE_DELAYS', '').split(','):\n"
        "            if '=' in item:\n"
        "                suite, delay = item.split('=', 1)\n"
        "                if suite == cwd_name:\n"
        "                    time.sleep(float(delay))\n"
        "        (trace_path / (cwd_name + '.end')).write_text(str(time.monotonic_ns()))\n"
    )
    assert text.count(anchor) == 1
    shim.write_text(text.replace(anchor, anchor + injected), encoding="utf-8")


def _trace_ns(directory: Path, name: str, event: str) -> int:
    return int((directory / f"{name}.{event}").read_text(encoding="utf-8"))


def test_scheduler_refills_worker_slots_without_waiting_for_long_suite(
    repo: Path, tmp_path: Path
) -> None:
    """A third suite starts while the long first suite still runs.

    The long suite stays running until the third suite has started (bounded at
    10 s) instead of for a fixed 0.9 s, so the proof no longer depends on
    process-startup latency under load. A scheduler that waited for the long
    suite would never start the third one in that window, and the ordering
    assertion below still fails.
    """
    for name in ("pkg-a", "pkg-b", "pkg-c", "pkg-d"):
        _write_test(repo / name / "tests" / "test_ok.py")
    _install_schedule_trace(repo)
    trace = tmp_path / "trace"
    result = run(repo, env={
        "VALIDATE_ALL_MAX_PARALLEL": "2",
        "PYTEST_SCHEDULE_TRACE_DIR": str(trace),
        "PYTEST_SCHEDULE_AWAIT": "pkg-a=pkg-c.start",
        "PYTEST_SCHEDULE_DELAYS": "pkg-a=0.1,pkg-b=0.1,pkg-c=0.1,pkg-d=0.1",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    assert _trace_ns(trace, "pkg-c", "start") < _trace_ns(trace, "pkg-a", "end")
    records = [
        (name, _trace_ns(trace, name, "start"), _trace_ns(trace, name, "end"))
        for name in ("pkg-a", "pkg-b", "pkg-c", "pkg-d")
    ]
    # Concurrent-worker bound; ties are ordered with completions first.
    events = sorted(
        [(start, 1) for _, start, _ in records]
        + [(end, -1) for _, _, end in records],
        key=lambda event: (event[0], event[1]),
    )
    active = peak = 0
    for _, delta in events:
        active += delta
        peak = max(peak, active)
        assert 0 <= active <= 2
    assert peak == 2
    checks = result.stdout.split("CHECK RESULTS\n", 1)[1].split("\nTIMING RESULTS", 1)[0]
    assert [
        name for name in ("pkg-a", "pkg-b", "pkg-c", "pkg-d", "root")
        if f"PASS | {name} |" in checks
    ] == ["pkg-a", "pkg-b", "pkg-c", "pkg-d", "root"]
    assert checks.index("PASS | pkg-a |") < checks.index("PASS | pkg-b |")
    assert checks.index("PASS | pkg-b |") < checks.index("PASS | pkg-c |")
    assert checks.index("PASS | pkg-c |") < checks.index("PASS | pkg-d |")


def test_scheduler_starts_root_early_and_preserves_coach_exclusivity(
    repo: Path, tmp_path: Path
) -> None:
    coach = repo / "08_Tooling" / "instructional-materials-coach"
    _write_test(coach / "tests" / "test_ok.py")
    for name in ("pkg-a", "pkg-b"):
        _write_test(repo / name / "tests" / "test_ok.py")
    _install_schedule_trace(repo)
    trace = tmp_path / "trace"
    result = run(repo, env={
        "VALIDATE_ALL_MAX_PARALLEL": "2",
        "PYTEST_SCHEDULE_TRACE_DIR": str(trace),
        "PYTEST_SCHEDULE_DELAYS": "repo=0.25,pkg-a=0.15,pkg-b=0.15,"
                                  "instructional-materials-coach=0.15",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    # Foreground coach is completed before any other pytest starts.
    coach_end = _trace_ns(trace, "instructional-materials-coach", "end")
    for name in ("repo", "pkg-a", "pkg-b"):
        assert coach_end <= _trace_ns(trace, name, "start")
    # The scheduler dispatches root first, but OS process startup can race:
    # a later-launched package can enter Python before root does. Assert the
    # intended overlap instead of assuming subprocess startup order.
    assert _trace_ns(trace, "repo", "start") < _trace_ns(trace, "pkg-a", "end")
    script = (repo / "scripts" / "validate-all.sh").read_text(encoding="utf-8")
    root_dispatch = '[ "${suite_names[$i]}" = "root" ] && schedule_indices+=("$i")'
    assert script.index(root_dispatch) < script.index('case "${suite_names[$i]}" in')
    checks = result.stdout.split("CHECK RESULTS\n", 1)[1].split("\nTIMING RESULTS", 1)[0]
    assert checks.index("PASS | 08_Tooling/instructional-materials-coach |") < checks.index(
        "PASS | pkg-a |"
    )
    assert checks.index("PASS | pkg-b |") < checks.index("PASS | root |")


def test_scheduler_preserves_junit_manifest_and_failure_propagation(
    repo: Path, tmp_path: Path
) -> None:
    _write_test(repo / "pkg-pass" / "tests" / "test_ok.py")
    _write_test(repo / "pkg-fail" / "tests" / "test_fail.py", failing=True)
    junit = tmp_path / "junit"
    result = run(repo, env={
        "VALIDATE_ALL_MAX_PARALLEL": "2", "CI_JUNIT_DIR": str(junit),
    })
    assert result.returncode == 1, result.stdout + result.stderr
    assert "OVERALL STATUS\nFAIL" in result.stdout
    assert "PASS | pkg-pass |" in result.stdout
    assert "FAIL | pkg-fail | exit 1" in result.stdout
    assert "PASS | root |" in result.stdout
    manifest = (junit / "manifest.tsv").read_text(encoding="utf-8")
    rows = {
        fields[0]: fields for fields in (
            line.split("\t") for line in manifest.splitlines()[1:]
        )
    }
    assert rows["pkg-pass"][3:6] == ["PASS", "0", "EXECUTED_PASS"]
    assert rows["pkg-fail"][3:6] == ["FAIL", "1", "EXECUTED_FAIL"]
    assert rows["root"][3:6] == ["PASS", "0", "EXECUTED_PASS"]
    assert (junit / "pkg-pass.xml").is_file()
    assert (junit / "pkg-fail.xml").is_file()
    assert (junit / "root.xml").is_file()
    for name in ("pkg-pass", "root"):
        receipt = junit / ("test-completeness-" + name + ".json")
        assert receipt.is_file()
    assert manifest.index("pkg-fail\t") < manifest.index("pkg-pass\t") < manifest.index("root\t")


def test_scheduler_preserves_manifest_when_exclusive_coach_wrapper_has_no_receipt(
    repo: Path, tmp_path: Path
) -> None:
    """Lose the coach worker before its receipt, not just a normal pytest failure."""
    coach_name = "08_Tooling/instructional-materials-coach"
    _write_test(repo / coach_name / "tests" / "test_ok.py")
    _write_test(repo / "pkg-pass" / "tests" / "test_ok.py")
    runner = repo / "scripts" / "validate-all.sh"
    text = runner.read_text(encoding="utf-8")
    anchor = '  run_pytest_suite "$suite_dir" "$suite_name" >"$output_file" 2>&1\n'
    assert text.count(anchor) == 1
    # Inject only into the disposable worker body; it exits before logs/JUnit or
    # status are written. All other workflow and evidence paths are unchanged.
    runner.write_text(
        text.replace(anchor, f'  [ "$suite_name" != "{coach_name}" ] || exit 2\n' + anchor),
        encoding="utf-8",
    )
    junit_dir = tmp_path / "junit"
    result = run(repo, env={"CI_JUNIT_DIR": str(junit_dir)})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "OVERALL STATUS\nFAIL" in result.stdout
    assert f"suite subprocess ended without a valid status receipt: {coach_name}" in result.stderr
    assert f"FAIL | {coach_name} | exit 2" in result.stdout
    assert "PASS | pkg-pass | exit 0" in result.stdout
    assert "PASS | root | exit 0" in result.stdout
    manifest = (junit_dir / "manifest.tsv").read_text(encoding="utf-8")
    suites = [line.split("\t") for line in manifest.splitlines()[1:]]
    rows = {row[0]: row for row in suites}
    assert rows[coach_name][2:] == ["no", "FAIL", "2", "NOT_EXECUTED_SETUP_FAILURE"]
    for name in ("pkg-pass", "root"):
        assert rows[name][2:] == ["yes", "PASS", "0", "EXECUTED_PASS"]
    assert manifest.index(coach_name + "\t") < manifest.index("pkg-pass\t") < manifest.index("root\t")


def test_hosted_coverage_reports_are_named_and_do_not_reach_nested_pytest(repo, tmp_path):
    scope_path = repo / "scripts/ci-coverage-suites.tsv"
    with scope_path.open("a") as scope_file:
        scope_file.write("new-package\tnew_package\tterm\n")
    names = []
    for line in scope_path.read_text().splitlines():
        name, module, _ = line.split("\t")
        names.append(name)
        package = repo / "08_Tooling" / name
        _write_test(package / "tests" / "test_package.py")
        (package / "src" / module).mkdir(parents=True)
    coverage_dir = tmp_path / "coverage"
    junit_dir = tmp_path / "published-junit"
    result = run(repo, env={"CI_COVERAGE_DIR": str(coverage_dir), "CI_JUNIT_DIR": str(junit_dir)})
    assert result.returncode == 0, result.stderr + result.stdout
    arguments = [line.removeprefix("COVERAGE_ARGUMENT ") for line in result.stdout.splitlines()
                 if line.startswith("COVERAGE_ARGUMENT ")]
    paths = {arg.removeprefix("--cov-report=json:") for arg in arguments
             if arg.startswith("--cov-report=json:")}
    assert paths == {
        str(coverage_dir / f"{name}.json")
        for name in names
    }
    assert arguments.count("--cov-branch") == len(names)
    assert result.stdout.count("PYTEST_MARKER tests") == len(names) + 1
    summary = result.stdout.split("CHECK RESULTS\n", 1)[1].split("\nTIMING RESULTS", 1)[0]
    with (junit_dir / "manifest.tsv").open(newline="") as manifest:
        rows = {row["suite_name"]: row for row in csv.DictReader(manifest, delimiter="\t")}
    for name in names:
        row = next(line for line in summary.splitlines() if f"PASS | 08_Tooling/{name} |" in line)
        for option in (
            f"--cov-config={repo}/scripts/ci-branch-coverage.ini", "--cov-branch",
            f"--cov-report=json:{coverage_dir}/{name}.json",
        ):
            assert option in arguments
            assert option in row
            assert option in rows[f"08_Tooling/{name}"]["command"]
        manifest_row = rows[f"08_Tooling/{name}"]
        junit = junit_dir / manifest_row["junit_file"]
        assert manifest_row["junit_sha256"] == hashlib.sha256(junit.read_bytes()).hexdigest()


def test_artifact_changed_after_suite_does_not_pass_manifest(repo, tmp_path):
    junit = tmp_path / "junit"
    result = run(repo, env={
        "CI_JUNIT_DIR": str(junit), "CI_COVERAGE_DIR": str(tmp_path / "coverage"),
        "FIXTURE_CHANGE_JUNIT": str(junit / "root.xml"),
    })
    assert result.returncode == 1, result.stderr + result.stdout
    with (junit / "manifest.tsv").open(newline="") as evidence:
        root = next(row for row in csv.DictReader(evidence, delimiter="\t") if row["suite_name"] == "root")
    assert root["status"] == "FAIL"
    assert root["classification"] == "TEST_COLLECTION_ERROR"
    assert root["junit_sha256"] == "unverified"
    assert "artifact changed or fingerprint missing" in result.stdout


def test_entrypoint_writes_bound_subtest_receipt_without_exporting_output_path(repo, tmp_path):
    junit = tmp_path / "junit"
    result = run(repo, env={
        "CI_JUNIT_DIR": str(junit),
        "CI_JUNIT_RUN_ID": "123",
        "CI_JUNIT_RUN_ATTEMPT": "2",
        "CI_JUNIT_HEAD_SHA": "a" * 40,
        "FIXTURE_SUBTEST_SUMMARY": "1",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AGENT_OS_JUNIT_SUBTEST_RECEIPT" in result.stdout, result.stdout + result.stderr
    receipt = json.loads((junit / "junit-subtest-receipt-root.json").read_text())
    assert receipt["source_run_id"] == 123
    assert receipt["source_run_attempt"] == 2
    assert receipt["source_head_sha"] == "a" * 40
    assert receipt["subtests_passed"] == 1
    assert receipt["junit_sha256"] == hashlib.sha256((junit / "root.xml").read_bytes()).hexdigest()


@pytest.mark.parametrize("tamper", ["wrong-suite", "nonzero-reference", "zero-executed", "truncated"])
def test_runner_rejects_invalid_complete_receipt(repo: Path, tmp_path: Path, tamper: str) -> None:
    helper = repo / "scripts" / "agent_os_ci_test_completeness.py"
    original = helper.read_text(encoding="utf-8")
    # Test the runner's receipt boundary independently of the normal producer.
    receipt_line = '        args.receipt.write_text(text, encoding="utf-8")'
    assert original.count(receipt_line) == 1
    changes = {
        "wrong-suite": 'result["suite_name"] = "different-suite"',
        "nonzero-reference": 'result["reference_returncode"] = 2',
        "zero-executed": 'result["executed_count"] = 0',
        "truncated": "",
    }
    if tamper == "truncated":
        updated = '        args.receipt.write_text(\'{\\n  "verdict": "COMPLETE"\\n\', encoding="utf-8")'
    else:
        updated = f"        {changes[tamper]}\n        text = json.dumps(result, indent=2, sort_keys=True)\n{receipt_line}"
    helper.write_text(original.replace(receipt_line, updated), encoding="utf-8")
    junit = tmp_path / "junit"
    result = run(repo, env={"CI_JUNIT_DIR": str(junit)})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "without a valid COMPLETE receipt" in result.stderr
    manifest = (junit / "manifest.tsv").read_text(encoding="utf-8")
    rows = {row[0]: row for row in csv.reader(manifest.splitlines()[1:], delimiter="\t")}
    assert rows["test selection completeness: root"][3:6] == ["FAIL", "2", "TEST_COLLECTION_ERROR"]
    assert rows["root"][3] == "FAIL"
    assert rows["root"][5] == "TEST_COLLECTION_ERROR"


@pytest.mark.parametrize("suite", ["pkg-hang", "08_Tooling/instructional-materials-coach"])
def test_suite_timeout_reaps_descendants_and_keeps_sibling_results(
    repo: Path, tmp_path: Path, suite: str,
) -> None:
    _write_test(repo / suite / "tests" / "test_ok.py")
    _write_test(repo / "pkg-pass" / "tests" / "test_ok.py")
    shim = repo / "fake-python"
    text = shim.read_text(encoding="utf-8")
    anchor = "    target = args[2]\n"
    assert text.count(anchor) == 1
    marker = tmp_path / "child.pid"
    child_code = (
        "import os, pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"pathlib.Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    shim.write_text(text.replace(anchor, anchor + (
        f"    if pathlib.Path.cwd().name == {Path(suite).name!r}:\n"
        "        import subprocess\n"
        "        for arg in args:\n"
        "            if arg.startswith('--junitxml='):\n"
        "                pathlib.Path(arg.split('=', 1)[1]).write_text('<partial')\n"
        f"        subprocess.run([sys.executable, '-c', {child_code!r}])\n"
    )), encoding="utf-8")
    junit = tmp_path / "junit"
    result = run(repo, env={"VALIDATE_ALL_SUITE_TIMEOUT": "2", "CI_JUNIT_DIR": str(junit)})
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"FAIL | {suite} | exit 124" in result.stdout
    assert "PASS | pkg-pass | exit 0" in result.stdout
    with (junit / "manifest.tsv").open(encoding="utf-8") as manifest:
        rows = {row[0]: row for row in list(csv.reader(manifest, delimiter="\t"))[1:]}
    assert rows[suite][3:6] == ["FAIL", "124", "NOT_EXECUTED_SETUP_FAILURE"]
    pid = marker.read_text(encoding="utf-8").strip()
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True)
    assert not state.stdout.strip() or state.stdout.strip().startswith("Z")


@pytest.mark.parametrize("value", ["0", "3601", "99999999999", "bad"])
def test_invalid_suite_timeout_is_refused(repo: Path, value: str) -> None:
    result = run(repo, env={"VALIDATE_ALL_SUITE_TIMEOUT": value})
    assert result.returncode == 2
    assert "VALIDATE_ALL_SUITE_TIMEOUT" in result.stderr
    assert "PYTEST_MARKER" not in result.stdout
