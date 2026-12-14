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


def test_postback_public_terms_are_bound_to_single_original_owner_hint(monkeypatch):
    """Mutating the postback projection verification must not bypass task binding."""
    from types import SimpleNamespace

    signed = sealed({"case": 1, "tokens": ["existing", "validator"]})
    expected = {key: signed[key] for key in ("pr", "issue", "head", "base", "request")}
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: expected)
    event = {"comment": {"id": 777}}
    yes = SimpleNamespace(capability_keywords=("reuse existing validator",))
    no = SimpleNamespace(capability_keywords=("unrelated words",))
    split = SimpleNamespace(capability_keywords=("existing", "validator"))
    assert evidence.projection_is_current(event, yes, signed, object())
    assert not evidence.projection_is_current(event, no, signed, object())
    assert not evidence.projection_is_current(event, split, signed, object())
    missing = deepcopy(signed)
    missing["match_basis"][LESSON]["tokens"] = ["external", "validator"]
    assert not evidence.projection_is_current(event, yes, missing, object())
    malformed = deepcopy(signed)
    malformed["match_basis"][LESSON]["tokens"] = None
    assert not evidence.projection_is_current(event, yes, malformed, object())


def test_match_basis_validation_exact_case_and_token_count_boundaries():
    """Case eight and four task terms are valid; case nine/five terms are not."""
    valid = {"case": 8, "tokens": ["alpha", "bravo", "charlie", "delta"]}
    assert evidence.seal_source_projection(
        projection(valid), {**payload(), "request_comment_id": 777},
        "test-mac-key",
    )["match_basis"][LESSON] == valid
    for bad in (
        {"case": 9, "tokens": ["alpha", "bravo", "charlie", "delta"]},
        {"case": 8, "tokens": ["alpha", "bravo", "charlie", "delta", "echo"]},
        {"case": 8, "tokens": ["alpha"]},
    ):
        with pytest.raises(ValueError):
            evidence.seal_source_projection(
                projection(bad), {**payload(), "request_comment_id": 777},
                "test-mac-key",
            )


def test_match_basis_rejects_nondict_and_excessive_lessons_before_signing():
    p = projection()
    p["match_basis"] = []
    with pytest.raises(ValueError):
        evidence.seal_source_projection(
            p, {**payload(), "request_comment_id": 777}, "test-mac-key",
        )
    p["match_basis"] = {
        f"LL-{i}": {"case": 1, "tokens": ["alpha", "bravo"]}
        for i in range(1, 6)
    }
    with pytest.raises(ValueError):
        evidence.seal_source_projection(
            p, {**payload(), "request_comment_id": 777}, "test-mac-key",
        )


def test_public_match_trace_skips_invalid_cases_then_uses_satisfied_case(monkeypatch):
    from types import SimpleNamespace

    trace = SimpleNamespace(
        matched=True,
        reason_codes=("applicability-evidence-text-match",),
        satisfied=(1,),
        evidence=((0, ("private", "only")), (1, ("existing", "validator"))),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *args: trace)
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 2, "tokens": ["existing", "validator"],
    }
    trace.matched = False
    assert evidence._public_selection_match(request(), candidate()) is None
    trace.matched = True
    trace.reason_codes = ()
    assert evidence._public_selection_match(request(), candidate()) is None


def test_public_match_trace_respects_case_and_shared_token_bounds(monkeypatch):
    from types import SimpleNamespace

    trace = SimpleNamespace(
        matched=True, reason_codes=("applicability-evidence-text-match",),
        satisfied=(7, 8, 1),
        evidence=((8, ("existing", "validator")),
                  (7, ("existing", "validator"))),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *args: trace)
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 8, "tokens": ["existing", "validator"],
    }
    trace.evidence = ((1, ("existing",)), (7, ("existing", "validator")))
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 8, "tokens": ["existing", "validator"],
    }
    trace.evidence = ((1, ("existing",) * 33), (7, ("existing", "validator")))
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 8, "tokens": ["existing", "validator"],
    }
    trace.evidence = ((7, ("private", "validator")),)
    assert evidence._public_selection_match(request(), candidate()) is None


def test_match_basis_maximum_four_selected_lessons_exact_boundary():
    """Reject the >4 shape mutation without changing finite production limits."""
    all_rows = [
        {"lesson_id": f"LL-{i}",
         "selection_reason_codes": ["applicability-evidence-text-match"]}
        for i in range(1, 6)
    ]
    readbacks = {row["lesson_id"]: "verified" for row in all_rows}
    four = {
        row["lesson_id"]: {"case": 1, "tokens": ["existing", "validator"]}
        for row in all_rows[:4]
    }
    result = {"selected_lessons": all_rows}
    evidence._validate_match_basis(four, result, readbacks)
    five = {
        row["lesson_id"]: {"case": 1, "tokens": ["existing", "validator"]}
        for row in all_rows
    }
    with pytest.raises(ValueError, match="selection match evidence"):
        evidence._validate_match_basis(five, result, readbacks)


def test_match_basis_nonlist_selection_does_not_iterate_untrusted_rows():
    for malformed in ("a dict", {"lesson_id": LESSON}, None, 17):
        with pytest.raises(ValueError, match="selection match evidence"):
            evidence._validate_match_basis(
                {LESSON: {"case": 1, "tokens": ["existing", "validator"]}},
                {"selected_lessons": malformed}, {LESSON: "verified"},
            )
