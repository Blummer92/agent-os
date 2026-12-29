"""One parametrized mutation-regression runner for all four MAB families.

CASE IDs and independent oracles remain unchanged; the reproduction scripts
can still be executed separately in isolated worktrees.
"""
from __future__ import annotations

import pytest

from repro_mut_ab_identity import CASES as IDENTITY_CASES
from repro_mut_ab_lifecycle import CASES as LIFECYCLE_CASES
from repro_mut_ab_mismatch import CASES as MISMATCH_CASES
from repro_mut_ab_projection import CASES as PROJECTION_CASES


CASES = tuple(
    (family, mutant_id, title, fn)
    for family, source in (
        ("approval-identity", IDENTITY_CASES),
        ("approval-lifecycle", LIFECYCLE_CASES),
        ("binding-mismatch", MISMATCH_CASES),
        ("projection", PROJECTION_CASES),
    )
    for mutant_id, title, fn in source
)


@pytest.mark.parametrize(
    ("family", "mutant_id", "title", "fn"),
    CASES,
    ids=[f"{family}:{mutant_id}" for family, mutant_id, _, _ in CASES],
)
def test_mut_ab_contract(family, mutant_id, title, fn):
    expected, actual = fn()
    assert actual == expected, (
        f"{family}/{mutant_id} ({title}): contract violated -- "
        f"expected {expected!r}, got {actual!r}"
    )
