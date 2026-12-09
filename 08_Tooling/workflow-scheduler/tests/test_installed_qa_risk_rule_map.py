"""Installed-wheel regression: the canonical QA rule map must ship in the wheel.

This test builds from the Scheduler's declared distribution, installs it into a
separate target, and executes the zero-argument loader outside the checkout.
It must not pass a checkout file path or inject the source tree into sys.path.
"""

import subprocess
import sys
from pathlib import Path


def test_out_of_tree_installed_rule_map_uses_canonical_loader(tmp_path):
    project = Path(__file__).resolve().parents[1]
    wheels = tmp_path / "wheelhouse"
    wheels.mkdir()
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps",
         "--no-build-isolation", "--wheel-dir", str(wheels), str(project)],
        check=True, capture_output=True, text=True,
    )
    candidates = tuple(wheels.glob("workflow_scheduler-*.whl"))
    assert len(candidates) == 1
    target = tmp_path / "installed"
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-deps", "--target",
         str(target), str(candidates[0])],
        check=True, capture_output=True, text=True,
    )
    elsewhere = tmp_path / "outside_checkout"
    elsewhere.mkdir()
    script = (
        "import pathlib,sys\n"
        "target=pathlib.Path(sys.argv[1]).resolve()\n"
        "sys.path.insert(0,str(target))\n"
        "from scripts.agent_os_remote_validation import load_rule_map\n"
        "from scripts.agent_os_remote_validation import selector\n"
        "assert pathlib.Path(selector.__file__).resolve().is_relative_to(target)\n"
        "assert selector._RULES.is_file()\n"
        "assert selector._RULES.resolve().is_relative_to(target)\n"
        "rules=load_rule_map()\n"
        "assert isinstance(rules,dict) and rules\n"
    )
    subprocess.run(
        [sys.executable, "-I", "-c", script, str(target)],
        cwd=elsewhere, check=True, capture_output=True, text=True,
    )
