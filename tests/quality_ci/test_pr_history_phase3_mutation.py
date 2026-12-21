"""Canonical Phase 3 history tests from root mutmut collection path."""
from pathlib import Path
from pr_history_canonical_loader import collect_canonical_tests

collect_canonical_tests(
    globals(), root=Path(__file__).resolve().parents[2],
    relative_path="08_Tooling/agent-memory-context-manager/tests/test_pr_history_phase3.py",
    module_name="_canonical_pr_history_phase3_tests", minimum=12,
)
