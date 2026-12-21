"""Qualification-only properties for CKR6 v6 signed selection projections.

The CI campaign installs one exact Hypothesis version. The repository itself
does not depend on Hypothesis at runtime.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

from test_ckr6_v6_selection_evidence import (
    HEAD, LESSON, NOTION, captured_basis, payload, projection, sealed, serialize,
)

QUALIFIED_VERSION = "6.165.9"
PROPERTY_SETTINGS = settings(max_examples=50, deadline=None, database=None, derandomize=True)
SAFE_TOKEN = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=4, max_size=20)
VALID_TERMS = st.lists(SAFE_TOKEN, min_size=2, max_size=5, unique=True).map(sorted)


def test_pinned_hypothesis_version():
    from importlib.metadata import version
    assert version("hypothesis") == QUALIFIED_VERSION


@PROPERTY_SETTINGS
@given(case=st.integers(min_value=1, max_value=8), terms=VALID_TERMS)
def test_signed_selection_basis_round_trip_for_bounded_public_evidence(case, terms):
    signed = sealed({"case": case, "tokens": terms})
    card = serialize(signed)
    assert "ckr6-card-data:v8" in card
    assert "The lesson's documented applicability evidence matched this task" in card
    assert f"**Matched case:** {case}" in card
    assert "**Matched task terms:**" in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }
    assert evidence.verify_source_projection(
        signed, {**payload(), "request_comment_id": 777}, "test-mac-key"
    )


@PROPERTY_SETTINGS
@given(bad=st.one_of(
    st.none(), st.booleans(), st.integers(), st.floats(allow_nan=False),
    st.binary(max_size=5), st.lists(st.integers(), max_size=5),
    st.dictionaries(st.text(max_size=5), st.integers(), max_size=2),
))
def test_heterogeneous_or_nonstr_tokens_fail_with_finite_validation_error(bad):
    for tokens in ([bad, "validator"], ["validator", bad]):
        with pytest.raises(ValueError, match="selection match evidence"):
            sealed({"case": 1, "tokens": tokens})


@PROPERTY_SETTINGS
@given(lesson=st.from_regex(r"LL-[1-9][0-9]{0,4}", fullmatch=True).filter(lambda x: x != LESSON))
def test_wrong_lesson_identity_never_gets_signed_match_evidence(lesson):
    wrong = projection({"case": 1, "tokens": ["existing", "validator"]})
    wrong["match_basis"] = {lesson: captured_basis(1, ["existing", "validator"])}
    with pytest.raises(ValueError, match="selection match evidence"):
        evidence.seal_source_projection(
            wrong, {**payload(), "request_comment_id": 777}, "test-mac-key",
        )


@PROPERTY_SETTINGS
@given(reason=st.sampled_from(["reader-unavailable", "digest-mismatch", "url-unavailable", "notion-malformed"]))
def test_unverified_notion_readback_cannot_authorize_match_basis(reason):
    bad = projection({"case": 1, "tokens": ["existing", "validator"]})
    bad["readback"][LESSON] = reason
    with pytest.raises(ValueError):
        evidence.seal_source_projection(
            bad, {**payload(), "request_comment_id": 777}, "test-mac-key",
        )


@PROPERTY_SETTINGS
@given(terms=VALID_TERMS)
def test_tampered_signed_terms_are_rejected_even_when_shape_stays_valid(terms):
    canonical = sealed({"case": 1, "tokens": ["existing", "validator"]})
    changed = deepcopy(canonical)
    if terms == ["existing", "validator"]:
        terms = ["different", "validator"]
    changed["match_basis"][LESSON]["matched_terms"] = terms
    assert not evidence.verify_source_projection(
        changed, {**payload(), "request_comment_id": 777}, "test-mac-key",
    )


@PROPERTY_SETTINGS
@given(terms=VALID_TERMS)
def test_postback_accepts_only_terms_present_in_original_owner_hints(terms):
    candidate = projection({"case": 1, "tokens": terms})
    subset = {key: candidate[key] for key in ("pr", "issue", "head", "base", "request")}
    # Per-example patch scope: Hypothesis must restore the dependency for
    # every generated input, rather than reuse a function-scoped fixture.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(evidence, "build_issue_scope_projection", lambda *args: subset)
        yes = SimpleNamespace(capability_keywords=(" ".join(terms),), repository="Blummer92/agent-os")
        no = SimpleNamespace(capability_keywords=("unrelated discussion",), repository="Blummer92/agent-os")
        assert evidence.projection_is_current({}, yes, candidate, object())
        assert not evidence.projection_is_current({}, no, candidate, object())


@PROPERTY_SETTINGS
@given(text=st.text(max_size=32))
def test_v6_card_has_no_untrusted_public_markup_from_private_lesson_text(text):
    signed = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(signed)
    assert NOTION in card
    assert "Private lesson" not in card
    assert "<script>" not in card
    assert bridge.parse_ckr6_result_comment(card)["selected_lesson_ids"] == [LESSON]


@PROPERTY_SETTINGS
@given(case=st.integers(min_value=1, max_value=8))
def test_legacy_v4_and_v5_envelopes_remain_machine_readable(case):
    result = payload()
    v4 = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
    )
    assert "ckr6-card-data:v4" in v4
    assert bridge.parse_ckr6_result_comment(v4) == {**result, "request_comment_id": 777}
    source = {
        "issue": 4190, "request": 777,
        "sources": {LESSON: [NOTION]}, "readback": {LESSON: "verified"},
    }
    signed_v5 = evidence.seal_source_projection(
        source, {**result, "request_comment_id": 777}, "test-mac-key",
    )
    v5 = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
        card_projection=signed_v5,
    )
    assert "ckr6-card-data:v5" in v5
    assert bridge.parse_ckr6_result_comment(v5) == {**result, "request_comment_id": 777}
