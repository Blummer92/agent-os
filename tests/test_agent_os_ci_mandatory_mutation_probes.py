"""Named H01-H10 aggregate obligation, independent of test discovery changes.

These tests exercise the existing completeness verifier with real pytest
collection and JUnit, using a tiny synthetic canonical-shaped checkout.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.agent_os_ci_test_completeness import (
    _MANDATORY_MUTATION_PROBES,
    _HISTORICAL_LEDGER_CASE_IDS,
    _MANDATORY_HISTORICAL_ROOT_PROBES,
    _requires_historical_root_probes,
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
                       skip_allowlist=root / "scripts/nonexistent-skip-allowlist.json")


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


def test_skipped_mandatory_case_is_rejected(tmp_path: Path) -> None:
    root, junit = _fixture(tmp_path, skip="H09")
    result = _verdict(root, junit)
    assert result["verdict"] == "INCOMPLETE", result
    assert any("[H09]" in node for node in result["mandatory_mutation_skipped"])


def _historical_fixture(
    tmp_path: Path, *, omit: str = "", skip_case: str = ""
) -> tuple[Path, Path]:
    """Generate real pytest/JUnit identities matching the pinned root obligations."""
    root, junit = _fixture(tmp_path)
    # Required canonical verifier source: independent of the test files.
    (root / "scripts/agent_os_ci_test_completeness.py").write_text("# marker\n")
    modules: dict[str, dict[str, list[str]]] = {}
    for node in _MANDATORY_HISTORICAL_ROOT_PROBES:
        module, name = node.split("::", 1)
        function = name.split("[", 1)[0]
        params = modules.setdefault(module, {}).setdefault(function, [])
        if "[" in name:
            params.append(name.split("[", 1)[1].removesuffix("]"))
    for module, functions in sorted(modules.items()):
        path = root / (module.replace(".", "/") + ".py")
        if omit == "ledger-module" and path.name == "test_ci_negative_ledger.py":
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        source = ["import pytest", ""]
        for function, params in sorted(functions.items()):
            if omit == "d133-name" and function == (
                "test_d133_health_receipt_preserves_run_id_exact_field"
            ):
                function = "test_renamed_d133_receipt_field"
            if params:
                if omit == "ledger-case":
                    params = [p for p in params if p != "NC09-counter-lie-veto"]
                if omit == "ledger-substitute":
                    params = [
                        "NC09-altered-oracle" if p == "NC09-counter-lie-veto" else p
                        for p in params
                    ]
                source.append("@pytest.mark.parametrize('case', [")
                source.extend(
                    f"    pytest.param({p!r}, id={p!r})," for p in sorted(params)
                )
                source.extend([
                    "])",
                    f"def {function}(case):",
                    f"    if case == {skip_case!r}:",
                    "        pytest.skip('deliberately skipped')",
                    "    assert True",
                    "",
                ])
            else:
                source.extend([f"def {function}():", "    assert True", ""])
        path.write_text("\n".join(source) + "\n")
    return root, junit


def test_historical_registry_pins_reviewed_identity_set() -> None:
    assert len(_HISTORICAL_LEDGER_CASE_IDS) == 35
    assert len(set(_HISTORICAL_LEDGER_CASE_IDS)) == 35
    assert len(_MANDATORY_HISTORICAL_ROOT_PROBES) == 53
    assert len(_MANDATORY_HISTORICAL_ROOT_PROBES & _MANDATORY_MUTATION_PROBES) == 0
    assert all(
        any(node.endswith(f"[{case}]") for node in _MANDATORY_HISTORICAL_ROOT_PROBES)
        for case in _HISTORICAL_LEDGER_CASE_IDS
    )


def test_historical_probes_only_apply_to_canonical_root(tmp_path: Path) -> None:
    root, _ = _fixture(tmp_path)
    assert not _requires_historical_root_probes(root, "root")
    (root / "scripts/agent_os_ci_test_completeness.py").write_text("# marker\n")
    assert _requires_historical_root_probes(root, "root")
    assert not _requires_historical_root_probes(root, "package")


def test_historical_clean_root_is_complete(tmp_path: Path) -> None:
    root, junit = _historical_fixture(tmp_path)
    result = _verdict(root, junit)
    assert result["verdict"] == "COMPLETE", result
    assert result["mandatory_mutation_probe_count"] == 11
    assert result["mandatory_historical_probe_count"] == len(_MANDATORY_HISTORICAL_ROOT_PROBES)
    assert not result["mandatory_historical_missing_reference"]
    assert not result["mandatory_historical_missing_execution"]
    assert not result["mandatory_historical_skipped"]


@pytest.mark.parametrize("omit", [
    "ledger-module", "ledger-case", "ledger-substitute", "d133-name",
])
def test_historical_deletion_or_substitution_fails_closed(
    tmp_path: Path, omit: str
) -> None:
    root, junit = _historical_fixture(tmp_path, omit=omit)
    result = _verdict(root, junit)
    assert result["verdict"] == "INCOMPLETE", result
    assert result["mandatory_historical_missing_reference"]
    assert "mandatory historical CI regression" in result["error"]


def test_historical_deselection_fails_closed(tmp_path: Path) -> None:
    root, junit = _historical_fixture(tmp_path)
    deselect = (
        "tests/agent_os_remote_validation/test_ci_negative_ledger.py::"
        "test_ledger_negative_and_recovery_oracles[NC09-counter-lie-veto]"
    )
    result = _verdict(root, junit, deselect=deselect)
    assert result["verdict"] == "INCOMPLETE", result
    assert any("NC09-counter-lie-veto" in node
               for node in result["mandatory_historical_missing_execution"])


def test_historical_skipped_case_is_rejected_even_if_allowlisted(tmp_path: Path) -> None:
    import json

    root, junit = _historical_fixture(tmp_path, skip_case="NC09-counter-lie-veto")
    allowlist = root / "scripts/agent_os_ci_skipped_allowlist.json"
    allowlist.write_text(json.dumps({
        "schema": "agent-os-ci-skipped-allowlist/1",
        "suites": {
            "root": [
                "tests.agent_os_remote_validation.test_ci_negative_ledger::"
                "test_ledger_negative_and_recovery_oracles"
            ]
        },
    }))
    run = subprocess.run([
        sys.executable, "-m", "pytest", "tests", "-q", f"--junitxml={junit}",
    ], cwd=root, text=True, capture_output=True, timeout=45)
    assert run.returncode == 0, run.stdout + run.stderr
    result = check_suite(
        sys.executable, root, "root", junit, timeout=45, skip_allowlist=allowlist
    )
    assert result["verdict"] == "INCOMPLETE", result
    assert any("NC09-counter-lie-veto" in node
               for node in result["mandatory_historical_skipped"])
