"""Named H01-H10 aggregate obligation, independent of test discovery changes.

These tests exercise the existing completeness verifier with real pytest
collection and JUnit, using a tiny synthetic canonical-shaped checkout.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

# agent_os_ci_test_completeness imports its sibling agent_os_ci_junit_diff as a
# top-level module (it also runs as `python scripts/...`). Put scripts/ on the
# path here so collection does not depend on which module ran first in a lane.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scripts.agent_os_ci_test_completeness import (  # noqa: E402
    _MANDATORY_MUTATION_PROBES,
    _requires_mutation_probes,
    check_suite,
)


def _fixture(tmp_path: Path, *, omit: str = "", skip: str = "") -> tuple[Path, Path]:
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/agent_os_aggregate_gate.py").write_text("# canonical marker\n")
    tests = root / "tests/agent_os_remote_validation"
    tests.mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    (root / "tests/__init__.py").write_text("")
    (tests / "__init__.py").write_text("")
    source = ["import pytest", "", "@pytest.mark.parametrize('name', ["
              + ", ".join(repr(f"H{i:02d}") for i in range(1, 11)) + "])"]
    source += [
        "def test_historical_ci_source_mutation_is_killed(name):",
        "    if name == " + repr(skip) + ":",
        "        pytest.skip('deliberately skipped')",
        "    assert True",
        "",
        "def test_mutation_campaign_uses_ten_distinct_ledger_cases():",
        "    assert True",
    ]
    target = tests / "test_ci_historical_source_mutation_kills.py"
    target.write_text("\n".join(source) + "\n")
    if omit:
        text = target.read_text()
        if omit == "module":
            target.unlink()
            (root / "tests/test_other.py").write_text("def test_other():\n    assert True\n")
        elif omit == "case":
            target.write_text(text.replace("'H10'", "'X10'"))
        elif omit == "identity":
            target.write_text(text.replace(
                "test_mutation_campaign_uses_ten_distinct_ledger_cases",
                "test_renamed_identity"))
    junit = tmp_path / "executed.xml"
    return root, junit


def _verdict(root: Path, junit: Path, *, deselect: str = "") -> dict:
    cmd = [sys.executable, "-m", "pytest", "tests", "-q", f"--junitxml={junit}"]
    if deselect:
        cmd += ["--deselect", deselect]
    run = subprocess.run(cmd, cwd=root, text=True, capture_output=True, timeout=45)
    assert run.returncode == 0, run.stdout + run.stderr
    return check_suite(sys.executable, root, "root", junit, timeout=45,
                       skip_allowlist=root / "scripts/agent_os_ci_skipped_allowlist.json")


def test_campaign_identity_is_fixed_and_unique() -> None:
    assert len(_MANDATORY_MUTATION_PROBES) == 11
    assert len(set(_MANDATORY_MUTATION_PROBES)) == 11
    assert all(any(f"[H{i:02d}]" in node for node in _MANDATORY_MUTATION_PROBES)
               for i in range(1, 11))


def test_canonical_root_only(tmp_path: Path) -> None:
    root, _ = _fixture(tmp_path)
    assert _requires_mutation_probes(root, "root")
    assert not _requires_mutation_probes(root, "package")
    (root / "scripts/agent_os_aggregate_gate.py").unlink()
    assert not _requires_mutation_probes(root, "root")


@pytest.mark.parametrize("omission", ["module", "case", "identity"])
def test_missing_from_both_collections_fails_closed(tmp_path: Path, omission: str) -> None:
    root, junit = _fixture(tmp_path, omit=omission)
    result = _verdict(root, junit)
    assert result["verdict"] == "INCOMPLETE", result
    assert result["mandatory_mutation_missing_reference"]
    assert "mandatory H01-H10" in result["error"]


def test_clean_campaign_is_complete(tmp_path: Path) -> None:
    root, junit = _fixture(tmp_path)
    # A real root checkout still needs only the campaign's eleven identities.
    (root / "scripts/agent_os_ci_test_completeness.py").write_text("# canonical verifier marker\n")
    result = _verdict(root, junit)
    assert result["verdict"] == "COMPLETE", result
    assert result["mandatory_mutation_probe_count"] == 11
    assert not result["mandatory_mutation_missing_reference"]
    assert not result["mandatory_mutation_missing_execution"]


def test_deselected_case_fails_even_when_reference_is_complete(tmp_path: Path) -> None:
    root, junit = _fixture(tmp_path)
    result = _verdict(root, junit, deselect="tests/agent_os_remote_validation/test_ci_historical_source_mutation_kills.py::test_historical_ci_source_mutation_is_killed[H10]")
    assert result["verdict"] == "INCOMPLETE", result
    assert any("[H10]" in node for node in result["mandatory_mutation_missing_execution"])


@pytest.mark.parametrize("allowlisted", [False, True])
def test_skipped_mandatory_case_is_rejected(tmp_path: Path, allowlisted: bool) -> None:
    root, junit = _fixture(tmp_path, skip="H09")
    if allowlisted:
        (root / "scripts/agent_os_ci_skipped_allowlist.json").write_text(json.dumps({
            "schema": "agent-os-ci-skipped-allowlist/1",
            "suites": {"root": [
                "tests.agent_os_remote_validation.test_ci_historical_source_mutation_kills::"
                "test_historical_ci_source_mutation_is_killed"
            ]},
        }))
    result = _verdict(root, junit)
    assert result["verdict"] == "INCOMPLETE", result
    assert any("[H09]" in node for node in result["mandatory_mutation_skipped"])
