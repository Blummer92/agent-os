"""Collect canonical Phase 2 index tests from the root mutmut import path.

The loader preserves every original test and its assertions, while keeping
uninstrumented manager sources out of the disposable mutation import path.
"""
from pathlib import Path
from pr_history_canonical_loader import collect_canonical_tests

collect_canonical_tests(
    globals(), root=Path(__file__).resolve().parents[2],
    relative_path="08_Tooling/agent-memory-context-manager/tests/test_pr_history_index.py",
    module_name="_canonical_pr4454_history_tests", minimum=18,
)
