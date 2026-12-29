"""Verify MAB stand-alone replay scripts retain their portable file contract.

The subprocess sees an isolated scripts directory, not this repository's test
directory. A replay bundle must now include approval_projection_fixtures.py,
as well as mut_ab_fixtures.py and the selected repro scripts.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).resolve().parent
REPROS = (
    "repro_mut_ab_identity.py",
    "repro_mut_ab_lifecycle.py",
    "repro_mut_ab_mismatch.py",
    "repro_mut_ab_projection.py",
)


@pytest.mark.parametrize("repro", REPROS)
def test_standalone_replay_with_only_declared_fixture_bundle(tmp_path, repro):
    # No test suite module is imported from the original tests directory.
    for name in (*REPROS, "mut_ab_fixtures.py", "approval_projection_fixtures.py"):
        shutil.copyfile(SOURCE / name, tmp_path / name)
    scheduler = ROOT / "08_Tooling/workflow-scheduler/src"
    env = os.environ.copy()
    env["MUT_AB_REPO_ROOT"] = str(ROOT)
    env["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(scheduler)))
    process = subprocess.run(
        [sys.executable, str(tmp_path / repro)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert process.returncode == 0, (
        f"{repro}: exit={process.returncode}\n"
        f"stdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    )
    assert "cases match contract" in process.stdout, (
        f"{repro}: missing reproduction execution evidence: {process.stdout}"
    )


def test_missing_shared_fixture_fails_closed(tmp_path):
    shutil.copyfile(SOURCE / "mut_ab_fixtures.py", tmp_path / "mut_ab_fixtures.py")
    shutil.copyfile(SOURCE / REPROS[0], tmp_path / REPROS[0])
    env = os.environ.copy()
    env["MUT_AB_REPO_ROOT"] = str(ROOT)
    env["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT), str(ROOT / "08_Tooling/workflow-scheduler/src"))
    )
    result = subprocess.run(
        [sys.executable, str(tmp_path / REPROS[0])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode != 0
    assert "approval_projection_fixtures" in result.stderr
