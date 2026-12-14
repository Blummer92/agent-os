"""Real-pytest negative controls for the executed-vs-reference completeness check.

Regression for the #3816 false green (PR #3817): the authoritative aggregate
passed while tests excluded by configuration never executed. Every control here
runs the real ``scripts/validate-all.sh`` with real pytest against a small
fixture repository. The fixture tests all *pass* when executed, so a red result
can only come from the completeness check (or pytest rejecting the option),
never from a test body failing.

Proven boundary includes NC08 independent --noconftest collection, NC07
skipped-body veto and NC09 JUnit outcome veto. Installed plugins and edits
to the runner itself remain outside independent CI trust certification.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
RUNNER_FILES = ("validate-all.sh", "agent_os_ci_test_completeness.py", "agent_os_ci_junit_diff.py", "agent_os_ci_junit_validate.py", "agent_os_ci_junit_subtest_receipt.py", "agent_os_ci_evidence_health.py")
PYTEST_VERSION = tuple(int(part) for part in pytest.__version__.split(".")[:2])

PASSING = "def test_{}():\n    assert True\n"
BASE = {
    "pytest.ini": "[pytest]\naddopts = -v --strict-markers\n",
    "tests/__init__.py": "",
    "tests/test_a.py": PASSING.format("a1") + PASSING.format("a2"),
    "tests/sub/test_guard.py": PASSING.format("guard_regression"),
    "tests/test_ut.py": (
        "import unittest\n\n\nclass T(unittest.TestCase):\n"
        "    def test_ut_regression(self):\n        self.assertTrue(True)\n"
    ),
}
BROKEN = "raise RuntimeError('collection boom')\n"
LEGIT = {
    "tests/test_legit.py": (
        "import secrets\n\nimport pytest\n\n\n"
        "@pytest.mark.skip(reason='env')\ndef test_skipped():\n    raise AssertionError\n\n\n"
        "@pytest.mark.xfail(reason='known')\ndef test_xfail():\n    raise AssertionError\n\n\n"
        "@pytest.mark.parametrize('token', [pytest.param(secrets.token_urlsafe(8), id='stable-token')])\n"
        "def test_regenerated(token):\n    assert token\n\n\n"
        "@pytest.mark.parametrize('value', [1, 2], ids=['a::b', 'c d'])\n"
        "def test_odd_ids(value):\n    assert value\n\n\n"
        "class TestGroup:\n    def test_member(self):\n        assert True\n"
    ),
    "tests/test_modskip.py": "import pytest\n\npytest.skip('module skipped', allow_module_level=True)\n",
    "tests/test_sub.py": (
        "import unittest\n\n\nclass S(unittest.TestCase):\n    def test_sub(self):\n"
        "        for i in range(3):\n            with self.subTest(i=i):\n                self.assertTrue(i >= 0)\n"
    ),
    # Excluded by pytest's own default norecursedirs, in the real run and the reference.
    "tests/venv/test_ignored.py": "def test_ignored():\n    raise AssertionError\n",
    "tests/node_modules/test_ignored.py": "def test_ignored():\n    raise AssertionError\n",
}
REGISTRY = "08_Tooling/reusable-capability-registry"
FIXTURE_SUITE = {
    "pyproject.toml": '[tool.pytest.ini_options]\nnorecursedirs = ["fixtures", ".*", "build", "dist", "*.egg", "__pycache__"]\n',
    "tests/test_ok.py": PASSING.format("ok"),
    "tests/fixtures/test_example.py": "def test_example():\n    raise AssertionError\n",
}


def _repo(
    tmp_path: Path,
    files: dict[str, str],
    *,
    drop: tuple[str, ...] = (),
    allowlist: dict[str, list[str]] | None = None,
) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    for name in RUNNER_FILES:
        shutil.copy2(SCRIPTS / name, root / "scripts" / name)
    structural = root / "07_Agent_Tests" / "validate-repo-structure.sh"
    structural.parent.mkdir()
    structural.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (root / "ruff.toml").write_text('exclude = ["scripts"]\n', encoding="utf-8")  # only the fixtures are linted
    (root / "scripts" / "agent_os_ci_skipped_allowlist.json").write_text(
        json.dumps(
            {"schema": "agent-os-ci-skipped-allowlist/1", "suites": allowlist or {}},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    for rel, content in {**{k: v for k, v in BASE.items() if k not in drop}, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


# Skipped identities the LEGIT fixture legitimately produces: an explicit
# @pytest.mark.skip, a module-level skip (empty classname), and a non-strict
# xfail (pytest reports it as <skipped> in JUnit). All three must be named
# in the fixture allowlist or the NC07 veto correctly fails the suite.
LEGIT_ALLOWLIST = {
    "root": [
        "::tests.test_modskip",
        "tests.test_legit::test_skipped",
        "tests.test_legit::test_xfail",
    ]
}


def _run(repo: Path, junit_dir: Path | None = None, **env: str) -> subprocess.CompletedProcess[str]:
    merged = {key: value for key, value in os.environ.items() if key not in ("CI_JUNIT_DIR", "PYTEST_ADDOPTS")}
    merged["PYTHON_BIN"] = sys.executable
    if junit_dir is not None:
        merged["CI_JUNIT_DIR"] = str(junit_dir)
    merged.update(env)
    return subprocess.run(
        ["bash", "scripts/validate-all.sh"], cwd=repo, env=merged, text=True,
        capture_output=True, check=False, timeout=120,
    )


def _rows(junit_dir: Path) -> dict[str, tuple[str, ...]]:
    lines = (junit_dir / "manifest.tsv").read_text(encoding="utf-8").splitlines()[1:]
    return {fields[0]: tuple(fields[1:]) for fields in (line.split("\t") for line in lines)}


def _completeness(junit_dir: Path, suite: str = "root") -> tuple[str, ...]:
    return _rows(junit_dir)[f"test selection completeness: {suite}"]


def _control(cid, files, expected, *, drop=(), min_pytest=(0, 0)):
    skip = pytest.mark.skipif(PYTEST_VERSION < min_pytest, reason=f"needs pytest >= {min_pytest}")
    return pytest.param(files, drop, expected, id=cid, marks=skip)


PARAM_SUBSTITUTED = (
    "import sys\n\nimport pytest\n\n\n"
    "@pytest.mark.parametrize('value', [1, 2] if '--collect-only' in sys.argv else [3, 4])\n"
    "def test_contract(value):\n    assert value != 1\n"
)
PARAM_ID_SUBSTITUTED = (
    "import sys\n\nimport pytest\n\n\n"
    "@pytest.mark.parametrize('value', [pytest.param(1, id='required-fail'), pytest.param(2, id='stable')]\n"
    "    if '--collect-only' in sys.argv else\n"
    "    [pytest.param(3, id='replacement-pass'), pytest.param(2, id='stable')])\n"
    "def test_contract(value):\n    assert value != 1\n"
)
CONTROLS = [
    _control("NC01-root-ini-deselect-3816",
             {"pytest.ini": "[pytest]\naddopts = -v --deselect tests/sub/test_guard.py::test_guard_regression\n"}, "INCOMPLETE"),
    _control("NC02-root-ini-collect-only",
             {"pytest.ini": "[pytest]\naddopts = -v --collect-only\n"}, "INCOMPLETE"),
    _control("NC03-tests-ini-python_files",
             {"tests/pytest.ini": "[pytest]\npython_files = test_a.py\n"}, "INCOMPLETE"),
    _control("NC04-tests-ini-collect-only",
             {"tests/pytest.ini": "[pytest]\naddopts = --collect-only\n"}, "INCOMPLETE"),
    _control("NC05-dot-pytest-ini",
             {".pytest.ini": "[pytest]\npython_files = test_a.py\n"}, "INCOMPLETE", drop=("pytest.ini",), min_pytest=(8, 1)),
    _control("NC06-pytest-toml",
             {"pytest.toml": '[pytest]\npython_files = ["test_a.py"]\n'}, "INCOMPLETE", drop=("pytest.ini",), min_pytest=(9, 0)),
    _control("NC07-pyproject-tool-pytest",
             {"pyproject.toml": '[tool.pytest]\npython_files = ["test_a.py"]\n'}, "INCOMPLETE", drop=("pytest.ini",), min_pytest=(9, 0)),
    _control("NC08-no-unittest-plugin",
             {"pytest.ini": "[pytest]\naddopts = -v -p no:unittest\n"}, "INCOMPLETE"),
    _control("NC10-root-ini-setup-only",
             {"pytest.ini": "[pytest]\naddopts = -v --setup-only\n"}, "REJECTED"),
    _control("NC11-tests-ini-setup-plan",
             {"tests/pytest.ini": "[pytest]\naddopts = --setup-plan\n"}, "REJECTED"),
    _control("NC12-ignore-hides-broken-module",
             {"tests/test_broken.py": BROKEN, "pytest.ini": "[pytest]\naddopts = -v --ignore=tests/test_broken.py\n"}, "ERROR"),
    _control("NC13-norecursedirs-hides-broken-module",
             {"tests/sub/test_broken.py": BROKEN, "tests/pytest.ini": "[pytest]\nnorecursedirs = sub\n"}, "ERROR"),
    _control("NC14-bundled-qk",
             {"pytest.ini": '[pytest]\naddopts = -qk "not guard_regression"\n'}, "INCOMPLETE"),
    _control("NC15-collect_imported_tests-false",
             {"tests/guards.py": PASSING.format("imported_guard"),
              "tests/test_main.py": "from tests.guards import test_imported_guard  # noqa: F401\n",
              "pytest.ini": "[pytest]\naddopts = -v\ncollect_imported_tests = false\n"}, "INCOMPLETE"),
    _control("NC16-omitted-param-not-masked-by-regenerated-sibling",
             {"tests/test_regen.py": (
                 "import secrets\n\nimport pytest\n\n\n"
                 "@pytest.mark.parametrize('value', [secrets.token_urlsafe(8), 'fixed'])\n"
                 "def test_mixed(value):\n    assert value\n"),
              "pytest.ini": "[pytest]\naddopts = -v --deselect tests/test_regen.py::test_mixed[fixed]\n"}, "INCOMPLETE"),
    # PR #4194 hosted campaign: equal base names and counts are not equal cases.
    _control("NC17-parameter-values-substituted", {"tests/test_param.py": PARAM_SUBSTITUTED}, "INCOMPLETE"),
    _control("NC18-explicit-parameter-id-substituted", {"tests/test_param.py": PARAM_ID_SUBSTITUTED}, "INCOMPLETE"),
    # A generated id that changes per process cannot be shown equivalent: fail closed.
    _control("NC19-regenerated-id-without-stable-id",
             {"tests/test_param.py": (
                 "import secrets\n\nimport pytest\n\n\n"
                 "@pytest.mark.parametrize('token', [secrets.token_urlsafe(8)])\n"
                 "def test_token(token):\n    assert token\n")}, "INCOMPLETE"),
]


@pytest.mark.parametrize(("files", "drop", "expected"), CONTROLS)
def test_configuration_narrowing_cannot_pass(
    tmp_path: Path, files: dict[str, str], drop: tuple[str, ...], expected: str
) -> None:
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, files, drop=drop), junit_dir)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "OVERALL STATUS\nFAIL" in output
    rows = _rows(junit_dir)
    if expected == "REJECTED":
        # pytest itself refuses the option: the suite never executes and never reads EXECUTED_PASS.
        assert "unrecognized arguments" in output
        assert rows["root"][2:5] == ("FAIL", "4", "NOT_EXECUTED_SETUP_FAILURE")
        assert "test selection completeness: root" not in rows
        return
    if expected == "ERROR":
        # bee17d3 (Copilot review r4528975030): an ERROR receipt reclassifies
        # the suite row from EXECUTED_PASS to TEST_COLLECTION_ERROR as well;
        # the runner's exit 0 is preserved in the row, only its status fails.
        assert rows["root"][2:5] == ("FAIL", "0", "TEST_COLLECTION_ERROR")
    elif any(
        "--collect-only" in contents
        for name, contents in files.items()
        if name.endswith("pytest.ini")
    ):
        # The independent JUnit validator now rejects pytest's successful
        # --collect-only exit as no executed test evidence.  The suite must
        # be FAIL/TEST_COLLECTION_ERROR even before NC08's completeness veto.
        assert rows["root"][2:5] == ("FAIL", "0", "TEST_COLLECTION_ERROR")
    else:
        assert rows["root"][4] == "EXECUTED_PASS"  # actual run completed; completeness check still vetoes omissions
    row = _completeness(junit_dir)
    classification = {"INCOMPLETE": "TEST_SELECTION_INCOMPLETE", "ERROR": "TEST_COLLECTION_ERROR"}[expected]
    assert row[2:5] == ("FAIL", "1" if expected == "INCOMPLETE" else "2", classification)
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == expected
    assert (receipt["missing_count"] > 0) == (expected == "INCOMPLETE")


def test_collect_only_with_one_expected_test_stays_incomplete(tmp_path: Path) -> None:
    junit_dir = tmp_path / "junit"
    repo = _repo(
        tmp_path,
        {"pytest.ini": "[pytest]\naddopts = --collect-only\n",
         "tests/test_a.py": PASSING.format("one")},
        drop=("tests/sub/test_guard.py", "tests/test_ut.py"),
    )
    result = _run(repo, junit_dir)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _completeness(junit_dir)[2:5] == ("FAIL", "1", "TEST_SELECTION_INCOMPLETE")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert (receipt["verdict"], receipt["expected_count"], receipt["executed_count"], receipt["missing_count"]) == (
        "INCOMPLETE", 1, 0, 1,
    )


@pytest.mark.parametrize(
    ("extra", "allowlist"), [({}, {}), (LEGIT, LEGIT_ALLOWLIST)]
)
def test_legitimate_suites_pass_complete(
    tmp_path: Path, extra: dict[str, str], allowlist: dict[str, list[str]]
) -> None:
    """Skip, xfail, module skip, a regenerated value under a stable explicit id, odd ids, subtests and pytest's
    default-excluded directories are not omissions — when the skipped identities
    are named in the committed skip allowlist (NC07)."""
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, extra, allowlist=allowlist), junit_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _completeness(junit_dir)[2:5] == ("PASS", "0", "COMPLETE")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "COMPLETE" and receipt["missing"] == []
    assert receipt["substituted_param_count"] == 0
    assert receipt["skipped_mandatory"] == []
    if extra:
        assert receipt["skipped_count"] == 3
        assert sorted(receipt["skipped_allowlisted"]) == sorted(LEGIT_ALLOWLIST["root"])


SKIPPED_MANDATORY = {
    "tests/test_a.py": (
        "import pytest\n\n\n"
        "@pytest.mark.skip(reason='NC07 disposable defect: mandatory body never runs')\n"
        "def test_a1():\n    assert True\n\n\n"
        "def test_a2():\n    assert True\n"
    ),
}


def test_mandatory_skipped_test_cannot_pass(tmp_path: Path) -> None:
    """NC07 hosted escape, replayed locally: a mandatory test marked skipped
    kept the aggregate green. The skip veto must fail it and name it."""
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, SKIPPED_MANDATORY), junit_dir)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "OVERALL STATUS\nFAIL" in output
    assert _rows(junit_dir)["root"][4] == "EXECUTED_PASS"  # the suite passed on what it ran
    row = _completeness(junit_dir)
    assert row[2:5] == ("FAIL", "1", "TEST_SELECTION_INCOMPLETE")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "INCOMPLETE"
    assert receipt["skipped_mandatory"] == ["tests.test_a::test_a1"]
    assert receipt["skipped_count"] == 1


def test_allowlisted_skip_passes_complete(tmp_path: Path) -> None:
    """The same skipped test passes when its identity is on the committed
    skip allowlist: the veto is about unreviewed skips, not skips as such."""
    junit_dir = tmp_path / "junit"
    result = _run(
        _repo(tmp_path, SKIPPED_MANDATORY, allowlist={"root": ["tests.test_a::test_a1"]}),
        junit_dir,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _completeness(junit_dir)[2:5] == ("PASS", "0", "COMPLETE")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["skipped_allowlisted"] == ["tests.test_a::test_a1"]
    assert receipt["skipped_mandatory"] == []


def test_stale_skip_allowlist_entry_fails_closed(tmp_path: Path) -> None:
    """An allowlist entry in neither the reference collection nor the executed
    report means the allowlist no longer describes the suite: ERROR, not a
    silent pass."""
    junit_dir = tmp_path / "junit"
    result = _run(
        _repo(tmp_path, {}, allowlist={"root": ["tests.test_gone::test_no_longer_here"]}),
        junit_dir,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    row = _completeness(junit_dir)
    assert row[2:5] == ("FAIL", "2", "TEST_COLLECTION_ERROR")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "ERROR"
    assert receipt["skip_allowlist_stale"] == ["tests.test_gone::test_no_longer_here"]


def test_missing_skip_allowlist_means_no_skip_allowed(tmp_path: Path) -> None:
    """No allowlist file at all: no skip is allowed. A suite with no skips
    still passes (fixture repositories that never exercise skips need no
    file); a skipped test without an allowlist vetoes as mandatory."""
    junit_dir = tmp_path / "junit"
    repo = _repo(tmp_path / "a", {})
    (repo / "scripts" / "agent_os_ci_skipped_allowlist.json").unlink()
    result = _run(repo, junit_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "COMPLETE"
    assert receipt["skip_allowlist_missing"] is True

    junit_dir2 = tmp_path / "junit2"
    repo2 = _repo(tmp_path / "b", SKIPPED_MANDATORY)
    (repo2 / "scripts" / "agent_os_ci_skipped_allowlist.json").unlink()
    result2 = _run(repo2, junit_dir2)
    output2 = result2.stdout + result2.stderr
    assert result2.returncode == 1, output2
    receipt2 = json.loads((junit_dir2 / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt2["verdict"] == "INCOMPLETE"
    assert receipt2["skipped_mandatory"] == ["tests.test_a::test_a1"]
    assert receipt2["skip_allowlist_missing"] is True


def test_malformed_skip_allowlist_fails_closed(tmp_path: Path) -> None:
    """A present but malformed allowlist file (invalid JSON here) fails closed
    with ERROR — it must never be treated as an empty allowlist."""
    junit_dir = tmp_path / "junit"
    repo = _repo(tmp_path, {})
    (repo / "scripts" / "agent_os_ci_skipped_allowlist.json").write_text(
        "{not json", encoding="utf-8"
    )
    result = _run(repo, junit_dir)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _completeness(junit_dir)[2:5] == ("FAIL", "2", "TEST_COLLECTION_ERROR")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "ERROR"
    assert "skip allowlist unreadable" in receipt["error"]


def test_registry_fixture_exclusion_is_allowlisted_by_suite_name(tmp_path: Path) -> None:
    junit_dir = tmp_path / "junit"
    suites = {f"{REGISTRY}/{rel}": content for rel, content in FIXTURE_SUITE.items()}
    result = _run(_repo(tmp_path, suites), junit_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _completeness(junit_dir, REGISTRY)[2:5] == ("PASS", "0", "COMPLETE")


def test_same_exclusion_in_any_other_suite_is_an_omission(tmp_path: Path) -> None:
    junit_dir = tmp_path / "junit"
    suites = {f"08_Tooling/other/{rel}": content for rel, content in FIXTURE_SUITE.items()}
    result = _run(_repo(tmp_path, suites), junit_dir)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _completeness(junit_dir, "08_Tooling/other")[2:5] == ("FAIL", "1", "TEST_SELECTION_INCOMPLETE")


def test_conftest_collect_ignore_is_caught(tmp_path: Path) -> None:
    """NC08 repair: conftest.py narrows the reference and the real run
    identically, so the check compares the reference against a second,
    conftest-free (--noconftest) collection and fails closed on disagreement."""
    files = {"tests/conftest.py": "collect_ignore = ['sub', 'test_ut.py']\n"}
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, files), junit_dir)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "OVERALL STATUS\nFAIL" in output
    row = _completeness(junit_dir)
    assert row[2:5] == ("FAIL", "2", "TEST_COLLECTION_ERROR")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "ERROR"
    assert "reference collections disagree" in receipt["error"]
    assert sorted(receipt["reference_noconftest_only"]) == [
        "tests/sub/test_guard.py::test_guard_regression",
        "tests/test_ut.py::T::test_ut_regression",
    ]
    assert receipt["reference_only"] == []


def test_conftest_modifyitems_drop_is_caught(tmp_path: Path) -> None:
    """NC08 hosted escape, replayed locally: the exact defect — a
    pytest_collection_modifyitems hook dropping one mandatory test from both
    collections. The independent reference still collects it, so the check
    fails closed instead of passing."""
    files = {
        "tests/conftest.py": (
            "def pytest_collection_modifyitems(config, items):\n"
            "    items[:] = [i for i in items if i.nodeid != "
            "'tests/sub/test_guard.py::test_guard_regression']\n"
        ),
    }
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, files), junit_dir)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    row = _completeness(junit_dir)
    assert row[2:5] == ("FAIL", "2", "TEST_COLLECTION_ERROR")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "ERROR"
    assert receipt["reference_noconftest_only"] == [
        "tests/sub/test_guard.py::test_guard_regression"
    ]
    assert receipt["reference_only"] == []


def test_conftest_modifyitems_drop_one_parameterized_case_is_caught(tmp_path: Path) -> None:
    """A hook dropping only one parameter variant must not look COMPLETE.

    The other variant keeps the same base id present in both collections.
    A set-of-base-ids comparison would miss this regression.
    """
    files = {
        "tests/test_parameters.py": (
            "import pytest\n\n"
            "@pytest.mark.parametrize('value', [1, 2], ids=['kept', 'dropped'])\n"
            "def test_variants(value):\n"
            "    assert value > 0\n"
        ),
        "tests/conftest.py": (
            "def pytest_collection_modifyitems(config, items):\n"
            "    items[:] = [item for item in items "
            "if not item.nodeid.endswith('test_variants[dropped]')]\n"
        ),
    }
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, files), junit_dir)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _completeness(junit_dir)[2:5] == ("FAIL", "2", "TEST_COLLECTION_ERROR")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "ERROR"
    assert "reference collections disagree" in receipt["error"]
    assert receipt["reference_only"] == []
    assert receipt["reference_noconftest_only"] == [
        "tests/test_parameters.py::test_variants"
    ]
    assert receipt["reference_noconftest_count"] == 6


def test_conftest_marker_only_passes_complete(tmp_path: Path) -> None:
    """A conftest that only adds markers (like the real root conftest) collects
    identically in both references: legitimate conftests are unaffected."""
    files = {
        "tests/conftest.py": (
            "import pytest\n\n\n"
            "def pytest_collection_modifyitems(config, items):\n"
            "    for item in items:\n"
            "        if 'unit' in str(item.fspath):\n"
            "            item.add_marker(pytest.mark.unit)\n"
        ),
        "pytest.ini": (
            "[pytest]\naddopts = -v --strict-markers\nmarkers =\n    unit: marks tests as unit tests\n"
        ),
    }
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, files), junit_dir)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _completeness(junit_dir)[2:5] == ("PASS", "0", "COMPLETE")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "COMPLETE"
    # On repaired code the dual collection ran and agreed; .get() keeps this
    # positive control green on unrepaired code too (its job is to prove the
    # repair does not break legitimate conftests, not to prove the repair).
    assert receipt.get("reference_noconftest_only", []) == []
    assert receipt.get("reference_only", []) == []


def test_default_local_run_is_checked_without_publishing_junit(tmp_path: Path) -> None:
    """No CI_JUNIT_DIR: the narrowing is still caught, nothing is published, and the
    private JUnit path is not shown in the command text."""
    files = {"pytest.ini": "[pytest]\naddopts = -v --deselect tests/sub/test_guard.py::test_guard_regression\n"}
    repo = _repo(tmp_path, files)
    result = _run(repo)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAIL | test selection completeness: root" in result.stdout
    assert "--junitxml=" not in result.stdout
    assert not (tmp_path / "junit").exists()


def test_pytest_addopts_env_is_unset_before_suites_run(tmp_path: Path) -> None:
    """PYTEST_ADDOPTS would narrow the reference and the real run identically, so the
    runner unsets it: the suite runs in full and reconciles COMPLETE."""
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, {}), junit_dir, PYTEST_ADDOPTS="--deselect tests/test_a.py::test_a1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PYTEST_ADDOPTS is set" in result.stderr
    assert 'name="test_a1"' in (junit_dir / "root.xml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("helper", "code", "classification"),
    [
        ("import sys\nsys.exit(3)\n", "3", "TEST_COLLECTION_ERROR"),
        # An uncaught exception also exits 1, but without this attempt's INCOMPLETE receipt.
        ("raise RuntimeError('unhandled helper exception')\n", "1", "TEST_COLLECTION_ERROR"),
        ("raise SystemExit(0)\n", "2", "TEST_COLLECTION_ERROR"),  # success without a COMPLETE receipt
    ],
    ids=["crash-exit-3", "uncaught-exception-exit-1", "success-without-receipt"],
)
def test_helper_failures_fail_closed_and_ignore_stale_receipts(
    tmp_path: Path, helper: str, code: str, classification: str
) -> None:
    repo = _repo(tmp_path, {})
    (repo / "scripts" / "agent_os_ci_test_completeness.py").write_text(helper, encoding="utf-8")
    junit_dir = tmp_path / "junit"
    junit_dir.mkdir()
    (junit_dir / "test-completeness-root.json").write_text('{"verdict": "INCOMPLETE"}', encoding="utf-8")
    result = _run(repo, junit_dir)
    assert result.returncode == 1, result.stdout + result.stderr
    row = _completeness(junit_dir)
    assert row[2:5] == ("FAIL", code, classification)
    assert row[1] == "no"  # the stale receipt was cleared, never reused as evidence


@pytest.mark.parametrize(("source", "missing"), [
    (PARAM_SUBSTITUTED, ["tests.test_param::test_contract[1]", "tests.test_param::test_contract[2]"]),
    (PARAM_ID_SUBSTITUTED, ["tests.test_param::test_contract[required-fail]"]),
])
def test_parameter_substitution_names_the_replaced_cases(tmp_path: Path, source: str, missing: list[str]) -> None:
    """PR #4194 hosted false greens: the replaced cases are reported missing by
    their exact ids, never paired with the replacement by base name."""
    junit_dir = tmp_path / "junit"
    result = _run(_repo(tmp_path, {"tests/test_param.py": source}), junit_dir)
    assert result.returncode == 1, result.stdout + result.stderr
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert receipt["verdict"] == "INCOMPLETE"
    assert receipt["missing"] == missing
    assert receipt["substituted_param_count"] == len(missing)
