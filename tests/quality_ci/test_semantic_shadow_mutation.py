"""Run the unchanged canonical Phase 5 tests at the root mutmut import path.

The nested manager test directory would add its non-instrumented src path
ahead of mutmut's mutants/src; this adapter keeps all test functions and
all parametrized cases, with no filtering or rewriting of assertions.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

_source = (
    Path(__file__).resolve().parents[2]
    / "08_Tooling/agent-memory-context-manager/tests/test_semantic_discovery_shadow.py"
)
_spec = spec_from_file_location("_canonical_phase5_semantic_shadow_tests", _source)
assert _spec is not None and _spec.loader is not None
_canonical = module_from_spec(_spec)
sys.modules[_spec.name] = _canonical
_spec.loader.exec_module(_canonical)
_tests = {
    name: fn for name, fn in vars(_canonical).items()
    if name.startswith("test_") and callable(fn)
}
globals().update(_tests)
assert len(_tests) == 47
