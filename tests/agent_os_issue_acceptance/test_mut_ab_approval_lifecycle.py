"""Regression tests for family-A lifecycle/transition survivors (lane A+B).

Each test pins the contract behavior a surviving mutant violates: it FAILS
on the named mutant and PASSES on the unmodified head. Cases are defined in
repro_mut_ab_lifecycle.py (same (expected, actual) pairs as the standalone
reproduction script).
"""
from __future__ import annotations

import pytest

from repro_mut_ab_lifecycle import CASES


@pytest.mark.parametrize("mutant_id,title,fn", CASES, ids=[c[0] for c in CASES])
def test_mut_ab_lifecycle(mutant_id, title, fn):
    expected, actual = fn()
    assert actual == expected, (
        f"{mutant_id} ({title}): contract violated -- "
        f"expected {expected!r}, got {actual!r}"
    )
