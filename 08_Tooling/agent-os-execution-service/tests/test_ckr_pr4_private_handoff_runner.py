"""Hosted CKR6 regression boundary for the private FTS5 handoff.

The CKR6 exact-ID full-suite comparison runs execution-service tests. This
wrapper executes the otherwise undiscovered private script's synthetic
unittest suite, so the private provider/receipt controls are verified on the
same candidate checkout. It never loads Notion credentials or live data.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
PRIVATE_SUITE = ROOT / "scripts" / "ckr_pr4_private"
PRIVATE_TEST = "test_agent_os_ckr_fts5_private_handoff.py"


def test_private_fts5_handoff_regressions_run_in_exact_head_suite():
    assert (PRIVATE_SUITE / PRIVATE_TEST).is_file(), "private handoff tests missing"
    result = subprocess.run(
        [
            sys.executable, "-m", "unittest", "discover",
            "-s", str(PRIVATE_SUITE), "-p", PRIVATE_TEST, "-q",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (
            str(ROOT / "08_Tooling" / "agent-os-execution-service" / "src"),
            str(ROOT / "08_Tooling" / "agent-memory-context-manager" / "src"),
            str(ROOT / "08_Tooling" / "workflow-scheduler" / "src"),
            os.environ.get("PYTHONPATH", ""),
        )))},
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    log = result.stdout + "\n" + result.stderr
    count = re.search(r"Ran ([0-9]+) tests? in ", log)
    assert count, "private handoff tests were not executed"
    assert int(count.group(1)) >= 36, "private handoff regression cases disappeared"
    assert result.returncode == 0, (
        "private offline handoff test regressions failed:\n" + log[-6000:]
    )
