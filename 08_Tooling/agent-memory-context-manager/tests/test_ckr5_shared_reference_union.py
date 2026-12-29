"""Shared reference arithmetic must preserve CKR5/CKR7 refusal thresholds."""

import pytest

from agent_memory_context_manager import (
    ci_review_learning,
    coding_failure_learning,
    lesson_enrichment,
)
from agent_memory_context_manager.learning_reference_union import bounded_reference_union


@pytest.mark.parametrize("count", [0, 1, 19, 20, 21])
def test_shared_union_preserves_inclusive_reference_budget(count: int) -> None:
    left = tuple(f"ref-{n:02d}" for n in range(count))
    expected = left if count <= 20 else None
    assert bounded_reference_union(left, max_items=20) == expected


def test_union_is_sorted_unique_and_does_not_mutate_sources() -> None:
    first = ("z", "b", "b")
    second = ("a", "z")
    assert bounded_reference_union(first, second, max_items=20) == ("a", "b", "z")
    assert first == ("z", "b", "b")
    assert second == ("a", "z")
    assert bounded_reference_union(max_items=20) == ()


@pytest.mark.parametrize("count", [20, 21])
def test_three_owner_wrappers_keep_their_own_budget(count: int) -> None:
    refs = tuple(f"ref-{n:02d}" for n in range(count))
    expected = refs if count == 20 else None
    assert coding_failure_learning._union(refs[:10], refs[10:]) == expected
    assert ci_review_learning._bounded_union(refs[:10], refs[10:]) == expected
    assert lesson_enrichment._union(refs[:10], refs[10:]) == expected


def test_validation_profiles_remain_distinct() -> None:
    # Do not silently unify these functions: CKR5 rejects control chars,
    # while the structured CI producer and enrichment schema do not.
    with pytest.raises(ValueError, match="contains control characters"):
        coding_failure_learning._text("valid\ntext", "source_reference")
    assert ci_review_learning._bounded_text("valid\ntext", "source_reference") is None
    assert lesson_enrichment._text("valid\ntext", "source_reference") is None
    with pytest.raises(TypeError, match="must be a string"):
        coding_failure_learning._text(7, "source_reference")
    with pytest.raises(ValueError, match="non-empty text"):
        ci_review_learning._bounded_text(7, "source_reference")
