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
    criterion = "x " * 251 + "Exclude snapshot quarantine retention"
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
