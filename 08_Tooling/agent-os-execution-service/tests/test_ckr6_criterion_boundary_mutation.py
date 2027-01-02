"""Boundary-sensitive owner criterion tests; no live authorization or Notion IO."""
from __future__ import annotations

import textwrap
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production.autonomous_producer import (
    DirectCkr6Blocked, _criterion_hint_groups,
)
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_memory_context_manager.coding_knowledge_selection import _hint_tokens


def _group(text: str) -> tuple[str, ...]:
    (parts,) = _criterion_hint_groups((SimpleNamespace(text=text),))
    return parts


@pytest.mark.parametrize("padding", [511, 512, 513])
def test_boundary_split_never_turns_exclusion_into_positive_evidence(padding):
    criterion = "x" * padding + " Exclude snapshot quarantine retention"
    pieces = tuple(textwrap.wrap(criterion, bridge.MAX_TEXT))
    assert len(pieces) > 1
    assert _hint_tokens(criterion) != frozenset().union(
        *(_hint_tokens(piece) for piece in pieces)
    )
    with pytest.raises(DirectCkr6Blocked, match="unsafe-split"):
        _group(criterion)


def test_real_word_boundary_cannot_detach_exclusion_scope():
    criterion = "x " * 250 + "x. Exclude snapshot quarantine retention"
    pieces = tuple(textwrap.wrap(criterion, bridge.MAX_TEXT))
    assert pieces[0].endswith("Exclude")
    assert pieces[1].startswith("snapshot quarantine retention")
    with pytest.raises(DirectCkr6Blocked, match="unsafe-split"):
        _group(criterion)


@pytest.mark.parametrize("directive", [
    "Exclude snapshot quarantine retention",
    "No failed repair attempt exists",
    "Not required: CKR6 re-entry after failed repair",
    "Before any failed repair attempt exists",
    'Exclude "snapshot quarantine retention" from scope',
])
def test_long_scope_directive_is_not_reinterpreted_as_positive(directive):
    criterion = "irrelevant " * 55 + directive
    pieces = tuple(textwrap.wrap(criterion, bridge.MAX_TEXT))
    assert len(pieces) > 1
    original = (_hint_tokens(criterion), _hint_tokens(criterion, exclusion=True))
    fragments = (
        frozenset().union(*(_hint_tokens(piece) for piece in pieces)),
        frozenset().union(*(_hint_tokens(piece, exclusion=True) for piece in pieces)),
    )
    if original != fragments:
        with pytest.raises(DirectCkr6Blocked, match="unsafe-split"):
            _group(criterion)
    else:
        assert " ".join(_group(criterion)) == " ".join(pieces)


def test_safe_multihint_positive_criteria_keep_exact_terms():
    text = " ".join(f"word{i}" for i in range(300))
    pieces = _group(text)
    assert len(pieces) > 1
    assert all(len(piece) <= bridge.MAX_TEXT for piece in pieces)
    assert " ".join(pieces) == text
    assert _hint_tokens(text) == frozenset().union(*(_hint_tokens(piece) for piece in pieces))


def test_short_exclusions_remain_single_coherent_hint():
    assert _group("Exclude snapshot quarantine retention") == (
        "Exclude snapshot quarantine retention",
    )


def test_oversized_approved_criteria_fail_closed():
    criteria = tuple(SimpleNamespace(text=f"Criterion {n}") for n in range(bridge.MAX_HINTS + 1))
    with pytest.raises(DirectCkr6Blocked, match="criteria-oversized"):
        _criterion_hint_groups(criteria)


def test_split_that_changes_only_positive_projection_refuses():
    # An original owner criterion can carry a post-comma "only" assertion
    # usable for veto without asserting those words positively. Textwrap
    # detaches the assertion at 512; keeping veto parity alone is insufficient.
    criterion = "x " * 246 + "No live run, only snapshot quarantine retention"
    parts = tuple(textwrap.wrap(criterion, bridge.MAX_TEXT))
    assert len(parts) == 2
    assert parts[0].endswith("only")
    assert parts[1].startswith("snapshot quarantine retention")
    assert _hint_tokens(criterion, exclusion=True) == frozenset().union(
        *(_hint_tokens(part, exclusion=True) for part in parts)
    )
    assert _hint_tokens(criterion) != frozenset().union(
        *(_hint_tokens(part) for part in parts)
    )
    with pytest.raises(DirectCkr6Blocked) as exc:
        _group(criterion)
    assert str(exc.value) == "ckr6-direct-criteria-unsafe-split"


def test_split_that_changes_only_exclusion_projection_refuses():
    # validation/evidence are generic positive tokens but still distinct
    # exclusion tokens. The positive projection alone cannot detect this.
    criterion = "x " * 251 + "No validation evidence"
    parts = tuple(textwrap.wrap(criterion, bridge.MAX_TEXT))
    assert len(parts) == 2 and parts[0].endswith("No")
    assert parts[1] == "validation evidence"
    assert _hint_tokens(criterion) == frozenset().union(
        *(_hint_tokens(part) for part in parts)
    )
    assert _hint_tokens(criterion, exclusion=True) != frozenset().union(
        *(_hint_tokens(part, exclusion=True) for part in parts)
    )
    with pytest.raises(DirectCkr6Blocked) as exc:
        _group(criterion)
    assert str(exc.value) == "ckr6-direct-criteria-unsafe-split"


def test_blank_criterion_refuses_with_exact_reason():
    with pytest.raises(DirectCkr6Blocked) as exc:
        _group("")
    assert str(exc.value) == "ckr6-direct-criteria-oversized"


def test_exactly_twenty_short_criteria_remain_valid():
    criteria = tuple(SimpleNamespace(text=f"Criterion {i}") for i in range(bridge.MAX_HINTS))
    groups = _criterion_hint_groups(criteria)
    assert len(groups) == bridge.MAX_HINTS
    assert all(len(group) == 1 for group in groups)


def test_oversized_criteria_refusal_code_is_stable():
    criteria = tuple(SimpleNamespace(text=f"Criterion {i}") for i in range(bridge.MAX_HINTS + 1))
    with pytest.raises(DirectCkr6Blocked) as exc:
        _criterion_hint_groups(criteria)
    assert str(exc.value) == "ckr6-direct-criteria-oversized"


def test_failed_execution_report_preserves_previous_clause_evidence():
    """A later failure report must add tokens, not replace earlier evidence.

    This kills x__hint_tokens__mutmut_63 (set union changed to assignment).
    """
    positive = "Review snapshot quarantine retention"
    failed_execution = "hosted writer coding job never ran"
    initial = _hint_tokens(positive)
    failure = _hint_tokens(failed_execution)
    assert initial and failure
    both = initial | failure

    assert _hint_tokens(f"{positive}; {failed_execution}") == both
    assert _hint_tokens(f"{failed_execution}; {positive}") == both

    # Negating the failure condition must still withhold its own evidence.
    excluded = "no failed repair attempt exists"
    assert _hint_tokens(excluded) == frozenset()
    assert _hint_tokens(f"{positive}; {excluded}") == initial


def test_contractions_nonfailed_and_generic_tokens_remain_well_scoped():
    assert _hint_tokens("doesn't apply to snapshot quarantine retention") == frozenset()
    assert _hint_tokens("non-failed repair attempt for snapshot quarantine") == frozenset()
    assert "validation" not in _hint_tokens("snapshot validation evidence")
    assert "validation" in _hint_tokens("snapshot validation evidence", exclusion=True)


def test_only_assertion_veto_projection_is_exact():
    assert _hint_tokens("No live run, only repository metadata") == frozenset()
    assert _hint_tokens("No live run, only repository metadata", exclusion=True) == frozenset({
        "only", "repository", "metadata",
    })


def test_double_negation_is_a_narrow_exception_not_arbitrary_marker_count():
    assert _hint_tokens("no missing snapshot quarantine retention") == frozenset()
    assert _hint_tokens("No out of scope snapshot quarantine retention") == frozenset()
    assert _hint_tokens("not true that snapshot quarantine retention exists") == frozenset()
    assert {"snapshot","quarantine","retention"} <= _hint_tokens(
        "not true that no snapshot quarantine retention exists"
    )



def test_long_criterion_checks_both_original_and_fragment_modes(monkeypatch):
    """A veto-only tokenizer mode must never default to positive tokens."""
    import agent_os_execution_service.ckr6_production.autonomous_producer as producer
    observed = []
    canonical = producer._hint_tokens

    def inspect(text, *, exclusion=False):
        observed.append((text, exclusion))
        return canonical(text, exclusion=exclusion)

    monkeypatch.setattr(producer, "_hint_tokens", inspect)
    text = " ".join(f"word{i}" for i in range(180))
    pieces = tuple(textwrap.wrap(text, bridge.MAX_TEXT))
    assert len(pieces) > 1
    assert _group(text) == pieces
    assert observed == (
        [(text, False)] + [(part, False) for part in pieces] +
        [(text, True)] + [(part, True) for part in pieces]
    )


@pytest.mark.parametrize(("hint", "normalized_part"), [
    ("doesn't apply to snapshot quarantine retention", "does not apply"),
    ("wasn't required for the repaired writer", "was not required"),
    ("non-failed repair attempt", "not failed repair"),
    ("non-required snapshot retention", "not required snapshot"),
])
def test_negation_normalization_preserves_recognized_markers(
    monkeypatch, hint, normalized_part,
):
    """Capture input to the real segment parser, not just bag-of-words output."""
    import agent_memory_context_manager.coding_knowledge_selection as selection
    original = selection._HINT_CLAUSE_SPLIT
    seen = []

    class CapturingSplitter:
        def split(self, value):
            seen.append(value)
            return original.split(value)

    monkeypatch.setattr(selection, "_HINT_CLAUSE_SPLIT", CapturingSplitter())
    selection._hint_tokens(hint)
    assert len(seen) == 1
    assert normalized_part in seen[0]

