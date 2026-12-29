"""v10 CKR6 cards state selection timing and selection-basis strength (#4310).

Run 49385929970 selected LL-52 and LL-45 for PR #4352 after head cf6525d had
been committed, yet the card opened with "Before coding". Both lessons matched
only the two generic task terms `canonical` and `evidence`. A request that names
an exact PR head is necessarily made after that code existed, so the card must
say so and must not read as pre-coding guidance. These are presentation facts
derived from the signed projection; they never claim delivery or application.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge

LESSON = "LL-45"
HEAD = "cf6525d2978a94c0e9bd7b6161f42e13a96df7fc"
REVISION = "2026-12-10T15:33:00.000Z"
NOTION = "https://www.notion.so/" + "c" * 32
TOKEN = "test-mac-key"


def payload():
    return {
        "operation": "issue-start", "repository": "Blummer92/agent-os", "issue_number": 4352,
        "status": "sufficient", "selected_lesson_ids": [LESSON],
        "selected_lessons": [{
            "lesson_id": LESSON, "source_revision": REVISION,
            "selection_reason_codes": ["applicability-evidence-text-match"],
        }],
    }


def bound():
    return {**payload(), "request_comment_id": 7712976365}


def projection(*, cases=(0,), terms=("canonical", "evidence"), readback="verified"):
    value = {
        "pr": 4352, "issue": 3690, "head": HEAD, "base": "b" * 40,
        "request": 7712976365, "anchors": [], "sources": {LESSON: [NOTION]},
        "readback": {LESSON: readback},
    }
    if cases is not None and readback == "verified":
        value["match_basis"] = {LESSON: {
            "matched_cases": [{"case_index": i, "source_revision": REVISION} for i in cases],
            "matched_terms": list(terms), "case_count": 3,
        }}
    if readback != "verified":
        value["sources"] = {}
    return evidence.seal_source_projection(value, bound(), TOKEN)


def card(source):
    return bridge.serialize_ckr6_result_comment(
        payload(), request_comment_id=7712976365, presentation_card=True, card_projection=source,
    )


TIMING = (
    "**Selection timing:** Requested for existing PR #4352 head `cf6525d2978a`. That code "
    "existed before this selection, so this card supports review; it is not evidence of "
    "guidance before coding."
)
STRENGTH = (
    "**Match strength:** Minimum lexical overlap: two task terms in one documented case. "
    "Confirm the lesson's situation applies before using it; if it does not, record it as "
    "reviewed and not material."
)


def test_exact_head_card_states_timing_and_drops_pre_coding_lead():
    body = card(projection())
    lines = body.splitlines()
    assert lines[1].startswith(bridge._CARD_V10_PREFIX)
    assert lines.index(TIMING) == lines.index("### 🟢 CKR6 · Applicable guidance selected") + 2
    assert "**Before coding:**" not in body
    assert "> [!TIP]" not in body
    assert bridge.parse_ckr6_result_comment(body) == bound()


def test_minimum_overlap_basis_is_qualified_from_signed_evidence():
    body = card(projection())
    assert "**Matched task terms:** `canonical`, `evidence`" in body
    assert STRENGTH in body.splitlines()
    # Delivery, application and QA remain explicitly unverified.
    assert "**Guidance delivery:** Not verified in this card." in body
    assert "**Independent QA:** Not verified in this result." in body


@pytest.mark.parametrize("cases,terms", [
    ((0, 1), ("canonical", "evidence")),
    ((0,), ("canonical", "evidence", "provenance")),
])
def test_stronger_basis_is_not_called_minimum(cases, terms):
    body = card(projection(cases=cases, terms=terms))
    assert "**Match strength:**" not in body
    assert bridge.parse_ckr6_result_comment(body) == bound()


def test_unverified_source_keeps_timing_without_strength_claim():
    body = card(projection(cases=None, readback="reader-unavailable"))
    assert TIMING in body.splitlines()
    assert "**Match strength:**" not in body
    assert "**Matched case:**" not in body
    assert bridge.parse_ckr6_result_comment(body) == bound()


@pytest.mark.parametrize("tamper", [
    lambda b: b.replace(TIMING, TIMING.replace("existing PR", "upcoming PR"), 1),
    lambda b: b.replace(TIMING + "\n\n", "", 1),
    lambda b: b.replace(STRENGTH + "\n\n", "", 1),
    lambda b: b.replace(bridge._CARD_V10_PREFIX, bridge._CARD_V8_PREFIX, 1),
    lambda b: b.replace(bridge._CARD_V10_PREFIX, bridge._CARD_V6_PREFIX, 1),
    lambda b: b.replace("`cf6525d2978a`", "`000000000000`", 1),
])
def test_visible_timing_and_strength_are_bound_to_canonical_rendering(tamper):
    body = card(projection())
    changed = tamper(body)
    assert changed != body
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(changed)


@pytest.mark.parametrize("compact,marker", [
    (False, bridge._CARD_V7_PREFIX), (True, bridge._CARD_V8_PREFIX),
])
def test_historical_v7_and_v8_renderings_are_unchanged(compact, marker):
    source = projection()
    serialized = bridge._canonical_result_json(bound())
    legacy = bridge._card_result_body(
        bound(), serialized, projection=source, v5=False, v6=True, compact_header=compact,
    )
    assert legacy.splitlines()[1].startswith(marker)
    assert "**Selection timing:**" not in legacy
    assert "**Match strength:**" not in legacy
    assert bridge.parse_ckr6_result_comment(legacy) == bound()


def test_lifecycle_rendering_requires_compact_exact_head_evidence():
    serialized = bridge._canonical_result_json(bound())
    for kwargs in (
        dict(projection=projection(), v5=False, v6=True, compact_header=False, lifecycle=True),
        dict(projection=None, v5=False, v6=False, compact_header=True, lifecycle=True),
    ):
        with pytest.raises(ValueError, match="lifecycle card"):
            bridge._card_result_body(bound(), serialized, **kwargs)
    # A source-only (v5) projection has no PR head to state.
    source_only = evidence.seal_source_projection({
        "issue": 4352, "request": 7712976365, "sources": {}, "readback": {LESSON: "reader-unavailable"},
    }, bound(), TOKEN)
    for kwargs in (
        dict(projection=source_only, v5=True, v6=False, compact_header=True, lifecycle=True),
    ):
        with pytest.raises(ValueError, match="lifecycle card"):
            bridge._card_result_body(bound(), serialized, **kwargs)


def test_issue_card_without_pr_projection_keeps_historical_v4_bytes():
    body = bridge.serialize_ckr6_result_comment(
        payload(), request_comment_id=7712976365, presentation_card=True,
    )
    assert body.splitlines()[1].startswith(bridge._CARD_PAYLOAD_PREFIX)
    assert "**Before coding:** Review the selected guidance; selection alone does not prove use." in body
    assert "**Selection timing:**" not in body


def test_head_shown_is_the_signed_projection_head():
    source = deepcopy(projection())
    body = card(source)
    assert f"`{source['head'][:12]}`" in body
    assert source["head"] == HEAD
