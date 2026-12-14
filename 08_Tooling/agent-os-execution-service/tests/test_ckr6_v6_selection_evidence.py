"""CKR6 v6 selection rationale must be derived from signed, bounded CKR2 evidence.

These tests do not assert that Coder read or applied private lesson guidance.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate, CodingKnowledgeRequest, KnowledgeCurrentness,
)
from agent_os_execution_service import ckr6_card_evidence as evidence
from agent_os_execution_service import ckr6_github_bridge as bridge


LESSON = "LL-15"
HEAD = "a" * 40
NOTION = "https://www.notion.so/" + "c" * 32
REVISION = "2026-12-10T14:04:00.000Z"


def candidate():
    return CodingKnowledgeCandidate(
        knowledge_id=LESSON,
        source_system="notion",
        source_revision=REVISION,
        currentness=KnowledgeCurrentness.CURRENT,
        name="Private lesson",
        ecosystem="python",
        library_name=None,
        capability_kind="validation",
        applicability_cases=(
            "Apply when new work could duplicate an existing parser or validator",
        ),
    )


def request():
    return CodingKnowledgeRequest(
        task_reference="Read-only PR review",
        capability_keywords=("reuse existing validator",),
    )


def payload():
    return {
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 4190,
        "status": "sufficient",
        "selected_lesson_ids": [LESSON],
        "selected_lessons": [
            {"lesson_id": LESSON,
             "selection_reason_codes": ["applicability-evidence-text-match"]},
        ],
    }


def projection(basis=None):
    row = {
        "pr": 4308, "issue": 4190, "head": HEAD, "base": "b" * 40,
        "request": 777, "anchors": [],
        "sources": {LESSON: [NOTION]},
        "readback": {LESSON: "verified"},
    }
    if basis is not None:
        row["match_basis"] = {LESSON: basis}
    return row


def sealed(basis=None):
    return evidence.seal_source_projection(
        projection(basis), {**payload(), "request_comment_id": 777}, "test-mac-key",
    )


def serialize(source):
    return bridge.serialize_ckr6_result_comment(
        payload(), request_comment_id=777, presentation_card=True,
        card_projection=source,
    )


def test_ckr2_actual_trace_yields_bounded_task_terms_and_one_case():
    observed = evidence._public_selection_match(request(), candidate())
    assert observed == {"case": 1, "tokens": ["existing", "validator"]}
    assert "Private" not in str(observed)
    assert "duplicate" not in str(observed)  # Lesson-only word, not task-supplied.


def test_verified_v6_case_replaces_generic_phrase_with_actionable_review():
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(source)
    assert "agent-os-ckr6-card-data:v6 " in card
    assert "CKR2 matched applicability case 1" in card
    assert "task capability terms: `existing`, `validator`" in card
    assert "review applicability case 1 and its guardrail" in card
    assert "lexical relevance only; not a proven code match" in card
    assert "The lesson's documented applicability evidence matched this task" not in card
    assert "No changed code line has been verified" in card
    assert "Guidance delivery:** Not verified" in card
    assert "Independent QA:** Not verified" in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }


def test_v6_missing_trace_abstains_not_generic_approval():
    card = serialize(sealed())
    assert "verified case and task terms were not available" in card
    assert "The lesson's documented applicability evidence matched this task" not in card
    assert bridge.parse_ckr6_result_comment(card)["selected_lesson_ids"] == [LESSON]


@pytest.mark.parametrize("basis", [
    {"case": 0, "tokens": ["existing", "validator"]},
    {"case": 9, "tokens": ["existing", "validator"]},
    {"case": True, "tokens": ["existing", "validator"]},
    {"case": 1, "tokens": ["existing"]},
    {"case": 1, "tokens": ["existing", "existing"]},
    {"case": 1, "tokens": ["validator", "existing"]},
    {"case": 1, "tokens": ["<script>", "validator"]},
    {"case": 1, "tokens": ["existing", "validator"], "raw_case": "private"},
])
def test_signed_projection_rejects_untrusted_selection_match_proof(basis):
    with pytest.raises(ValueError, match="selection match evidence"):
        sealed(basis)


def test_selection_reasons_must_contain_text_match_and_source_must_be_verified():
    result = payload()
    result["selected_lessons"][0]["selection_reason_codes"] = ["target-path-match"]
    with pytest.raises(ValueError, match="selection match evidence"):
        evidence.seal_source_projection(
            projection({"case": 1, "tokens": ["existing", "validator"]}),
            {**result, "request_comment_id": 777}, "test-mac-key",
        )
    wrong = projection({"case": 1, "tokens": ["existing", "validator"]})
    wrong["readback"][LESSON] = "url-unavailable"
    wrong["sources"][LESSON] = ["https://github.com/Blummer92/agent-os/issues/4190"]
    with pytest.raises(ValueError, match="selection match evidence"):
        evidence.seal_source_projection(
            wrong, {**payload(), "request_comment_id": 777}, "test-mac-key",
        )


def test_public_trace_abstains_when_no_verified_task_match():
    no_match = CodingKnowledgeRequest(
        task_reference="Unrelated request", capability_keywords=("blue yellow",),
    )
    assert evidence._public_selection_match(no_match, candidate()) is None


def test_v6_tampered_markdown_or_signed_trace_is_rejected():
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(source)
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(
            card.replace("applicability case 1", "applicability case 2", 1),
        )
    changed = deepcopy(source)
    changed["match_basis"][LESSON]["tokens"] = ["existing", "modified"]
    assert not evidence.verify_source_projection(
        changed, {**payload(), "request_comment_id": 777}, "test-mac-key",
    )


def test_v4_reason_contract_stays_unchanged():
    result = payload()
    card = bridge.serialize_ckr6_result_comment(
        result, request_comment_id=777, presentation_card=True,
    )
    assert "agent-os-ckr6-card-data:v4" in card
    assert "The lesson's documented applicability evidence matched this task" in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }
