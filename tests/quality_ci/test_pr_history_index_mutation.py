"""Collect canonical Phase 2 tests from a root-level mutmut import path.

Pytest treats a test file inside the manager package as an independent root
and adds that package's uninstrumented src directory ahead of mutmut/src.
This wrapper loads *exactly* the existing canonical test definitions without
changing assertions, fixtures or their expected outcomes. It avoids loading a
second uninstrumented copy of the library in mutmut's disposable worktree.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

_root = Path(__file__).resolve().parents[2]
_source = (_root / "08_Tooling/agent-memory-context-manager/tests"
           / "test_pr_history_index.py")
_spec = spec_from_file_location("_canonical_pr4454_history_tests", _source)
assert _spec is not None and _spec.loader is not None
_canonical = module_from_spec(_spec)
sys.modules[_spec.name] = _canonical
_spec.loader.exec_module(_canonical)

for _name, _item in vars(_canonical).items():
    if _name.startswith("test_") and callable(_item):
        globals()[_name] = _item

assert len([key for key in globals() if key.startswith("test_")]) >= 18
