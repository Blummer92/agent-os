"""Exact-head hosted execution of the private CKR PR-4 synthetic regressions.

The normal repository pytest discovery includes tests/ but not
scripts/ckr_pr4_private/. This test executes that suite as an isolated child
so a green aggregate proves the new provider/receipt controls ran.
No Notion credentials or private snapshots are needed.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
PRIVATE_TEST = ROOT / "scripts" / "ckr_pr4_private" / "test_agent_os_ckr_fts5_private_handoff.py"


def test_ckr_pr4_private_synthetic_regressions_execute_in_hosted_suite():
    assert PRIVATE_TEST.is_file(), "private regression suite is absent"
    completed = subprocess.run(
        [
            sys.executable, "-m", "unittest", "discover",
            "-s", str(PRIVATE_TEST.parent),
            "-p", PRIVATE_TEST.name,
            "-q",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    transcript = completed.stdout + "\n" + completed.stderr
    observed = re.search(r"Ran ([0-9]+) tests? in ", transcript)
    assert observed is not None, "private test suite did not execute"
    assert int(observed.group(1)) >= 30, "private regression coverage disappeared"
    assert completed.returncode == 0, (
        "private synthetic handoff regression tests failed:\n" + transcript[-6000:]
    )
