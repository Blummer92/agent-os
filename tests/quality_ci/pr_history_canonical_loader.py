"""Shared loader for canonical PR-history tests in disposable mutmut runs.

Keep the original test functions and assertions as the sole source of truth.
Only re-export test callables into the root test collection path so mutmut
can import its instrumented sources, not the uninstrumented local package.
"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys


def collect_canonical_tests(namespace: dict, *, root: Path, relative_path: str,
                            module_name: str, minimum: int) -> None:
    source = root / relative_path
    spec = spec_from_file_location(module_name, source)
    assert spec is not None and spec.loader is not None
    canonical = module_from_spec(spec)
    sys.modules[spec.name] = canonical
    spec.loader.exec_module(canonical)
    tests = {
        name: item for name, item in vars(canonical).items()
        if name.startswith("test_") and callable(item)
    }
    namespace.update(tests)
    assert len(tests) >= minimum
