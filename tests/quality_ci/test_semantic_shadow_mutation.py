"""Run the unchanged canonical Phase 5 tests at the root mutmut import path.

The nested manager test directory would add its non-instrumented src path
ahead of mutmut's mutants/src; this adapter keeps all test functions and
all parametrized cases from BOTH semantic suites (discovery shadow and
lesson vectors), with no filtering or rewriting of assertions.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys

_tests = {}
for _name in ("test_semantic_discovery_shadow.py",
              "test_semantic_lesson_vectors.py"):
    _source = (
        Path(__file__).resolve().parents[2]
        / "08_Tooling/agent-memory-context-manager/tests" / _name
    )
    _spec = spec_from_file_location(
        "_canonical_phase5_" + _source.stem, _source)
    assert _spec is not None and _spec.loader is not None
    _canonical = module_from_spec(_spec)
    sys.modules[_spec.name] = _canonical
    _spec.loader.exec_module(_canonical)
    for name, fn in vars(_canonical).items():
        if name.startswith("test_") and callable(fn):
            assert name not in _tests, f"duplicate semantic test name: {name}"
            _tests[name] = fn
        elif getattr(fn, "_fixture_function_marker", None) is not None:
            # Transplant fixtures (e.g. the synthetic-only search gate)
            # unchanged; without them the canonical tests do not run
            # under the same conditions as in their home suite.
            assert name not in globals(), f"duplicate fixture name: {name}"
            globals()[name] = fn
globals().update(_tests)
assert len(_tests) == 134
