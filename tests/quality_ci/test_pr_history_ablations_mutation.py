"""Canonical Phase 2 ablation tests imported from the root mutmut test path.

Mutmut's disposable checkout must import its instrumented src, not the
manager's uninstrumented source. Preserve all original test functions.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

_root = Path(__file__).resolve().parents[2]
_source = (_root / "08_Tooling/agent-memory-context-manager/tests"
           / "test_pr_history_synthetic_ablations.py")
_spec = spec_from_file_location("_canonical_pr4458_ablations_tests", _source)
assert _spec is not None and _spec.loader is not None
_canonical = module_from_spec(_spec)
sys.modules[_spec.name] = _canonical
_spec.loader.exec_module(_canonical)

for _name, _item in vars(_canonical).items():
    if _name.startswith("test_") and callable(_item):
        globals()[_name] = _item

assert len([key for key in globals() if key.startswith("test_")]) >= 6
