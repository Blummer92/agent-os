"""Strict public-safe CKR6 source evidence diagnostics and malformed input guards.

These are finite outcome contracts: changing a refusal reason can mislead the
caller even when rejection itself survives. No provider data or live writes.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from agent_os_execution_service import ckr6_card_evidence as evidence

NOTION = "https://www.notion.so/" + "c" * 32
GH_ISSUE = "https://github.com/Blummer92/agent-os/issues/4190"
GH_PR = "https://github.com/Blummer92/agent-os/pull/4333"


def _payload():
    return {
        "operation": "issue-start", "status": "sufficient",
        "issue_number": 4308, "request_comment_id": 777,
        "selected_lesson_ids": ["LL-53"],
        "selected_lessons": [{"lesson_id": "LL-53", "selection_reason_codes": ["target-path-match"]}],
    }


def _v5():
    return evidence.seal_source_projection({
        "issue": 4308, "request": 777,
        "sources": {"LL-53": [NOTION]},
        "readback": {"LL-53": "verified"},
    }, _payload(), "bounded-test-token")


def _v4():
    return {
        "pr": 4308, "issue": 4190,
        "head": "a" * 40, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {},
    }


def _anchor():
    return {
        "lesson": "LL-53", "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44,
        "blob": "d" * 40,
    }


@pytest.mark.parametrize(("fault", "expected"), [
    ("v5-core", "CKR6 source-only evidence is invalid"),
    ("v5-status", "CKR6 source-only readback status is invalid"),
    ("v5-links", "CKR6 source-only link is invalid"),
    ("v5-contradiction", "CKR6 source-only verification contradicts its links"),
    ("v4-core", "CKR6 card evidence is invalid"),
    ("v4-selection", "CKR6 card selection is invalid"),
    ("v4-source", "CKR6 card lesson source is invalid"),
    ("v4-anchor", "CKR6 card anchor is invalid"),
    ("v4-duplicate", "CKR6 card anchor is duplicated"),
    ("v4-scope", "CKR6 issue scope evidence is invalid"),
    ("v4-nonselection", "CKR6 card anchors require a selection"),
])
def test_rejection_preserves_exact_public_safe_reason(fault, expected):
    payload = _payload()
    if fault.startswith("v5-"):
        candidate = _v5()
        if fault == "v5-core":
            candidate["issue"] = 4309
        elif fault == "v5-status":
            candidate["readback"] = {"LL-53": "untrusted-provider-text"}
        elif fault == "v5-links":
            candidate["sources"] = {"LL-53": [NOTION, NOTION]}
        elif fault == "v5-contradiction":
            candidate["sources"] = {"LL-53": []}
    else:
        candidate = _v4()
        if fault == "v4-core":
            candidate["head"] = "not-a-sha"
        elif fault == "v4-selection":
            payload["selected_lesson_ids"] = None
        elif fault == "v4-source":
            candidate["sources"] = {"LL-54": [GH_ISSUE]}
        elif fault == "v4-anchor":
            candidate["anchors"] = [{**_anchor(), "kind": "unknown-kind"}]
        elif fault == "v4-duplicate":
            candidate["anchors"] = [_anchor(), _anchor()]
        elif fault == "v4-scope":
            candidate["issue_scope"] = {"issue": 4190}
        elif fault == "v4-nonselection":
            candidate["sources"] = {"LL-53": [GH_ISSUE]}
            payload["status"] = "manual-review"
    with pytest.raises(ValueError) as caught:
        evidence.validate_projection(candidate, payload)
    assert str(caught.value) == expected


def test_v5_rejects_duplicate_public_github_refs_even_without_notion_url():
    candidate = _v5()
    candidate["readback"] = {"LL-53": "reader-unavailable"}
    candidate["sources"] = {"LL-53": [GH_ISSUE, GH_ISSUE]}
    with pytest.raises(ValueError, match="^CKR6 source-only link is invalid$"):
        evidence.validate_projection(candidate, _payload())


def test_v4_nonlist_public_sources_rejected_by_exact_schema():
    candidate = _v4()
    candidate["sources"] = {"LL-53": (GH_ISSUE,)}
    with pytest.raises(ValueError, match="^CKR6 card lesson source is invalid$"):
        evidence.validate_projection(candidate, _payload())


def test_v4_nontext_lesson_identity_does_not_escape_as_typeerror():
    candidate = _v4()
    candidate["sources"] = {53: [GH_ISSUE]}
    with pytest.raises(ValueError, match="^CKR6 card lesson source is invalid$"):
        evidence.validate_projection(candidate, _payload())


def test_v4_four_public_links_for_one_lesson_exceeds_three_link_cap():
    candidate = _v4()
    candidate["sources"] = {"LL-53": [
        GH_ISSUE, GH_PR,
        "https://github.com/Blummer92/agent-os/issues/4308",
        "https://github.com/Blummer92/agent-os/issues/4309",
    ]}
    with pytest.raises(ValueError, match="^CKR6 card lesson source is invalid$"):
        evidence.validate_projection(candidate, _payload())


def test_v4_partial_issue_scope_is_a_valueerror_not_an_attributeerror():
    candidate = _v4()
    candidate["issue_scope"] = []
    with pytest.raises(ValueError, match="^CKR6 issue scope evidence is invalid$"):
        evidence.validate_projection(candidate, _payload())


def test_v5_source_rendering_preserves_github_issue_and_pr_types():
    candidate = _v5()
    candidate["sources"] = {"LL-53": [NOTION, GH_ISSUE, GH_PR]}
    assert evidence.validate_projection(candidate, _payload()) == candidate
    lines = evidence.render_locations("Blummer92/agent-os", candidate, ["LL-53"])
    text = "\n".join(lines)
    assert "[Issue #4190](" + GH_ISSUE + ")" in text
    assert "[PR #4333](" + GH_PR + ")" in text
    assert "Related GitHub records: [Issue #4190](" + GH_ISSUE + "), [PR #4333](" + GH_PR + ")" in text
    assert "[Lesson LL-53 · Notion](" + NOTION + ")" in text


def test_v4_issue_scope_requires_exact_key_and_preserves_original_issue_link():
    candidate = _v4()
    candidate["issue_scope"] = {
        "issue": 4190, "updated_at": "2026-12-13T00:00:00Z",
        "body_sha256": "a" * 64, "required_files": ["pkg/bridge.py"],
    }
    assert evidence.validate_projection(candidate, _payload()) == candidate
    lines = evidence.render_locations("Blummer92/agent-os", candidate, ["LL-53"])
    assert lines[0].startswith("**Current change:** [PR #4308]")
    assert all("[Issue #4190]" not in line for line in lines)
    candidate["issue_scope"]["extra"] = "not-a-field"
    with pytest.raises(ValueError, match="^CKR6 issue scope evidence is invalid$"):
        evidence.validate_projection(candidate, _payload())
