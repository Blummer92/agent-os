"""CKR6 v6 selection rationale must be derived from signed, bounded CKR2 evidence.

These tests do not assert that Coder read or applied private lesson guidance.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate, CodingKnowledgeRequest, KnowledgeCurrentness, select_coding_knowledge,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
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



def validated_lesson():
    """A complete verified row; exercise real CKR2 candidate conversion."""
    return LessonRecordEvidence(
        lesson_id=LESSON,
        source_revision=REVISION,
        title="Verified reusable validator lesson",
        ecosystem="python",
        capability_kind="validation",
        status="Applied",
        surface_before_work=True,
        currentness=KnowledgeCurrentness.CURRENT,
        what_to_do_next_time="Reuse the validator before adding a new one",
        guardrail="Do not bypass existing validation",
        canonical_github_refs=(),
        evidence_refs=(),
        applicability_cases=("existing validator",),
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
            {"lesson_id": LESSON, "source_revision": REVISION,
             "selection_reason_codes": ["applicability-evidence-text-match"]},
        ],
    }


def captured_basis(case, tokens, *, revision=REVISION, count=8):
    return {
        "matched_cases": [{"case_index": case - 1 if type(case) is int else case,
                           "source_revision": revision}],
        "matched_terms": tokens,
        "case_count": count,
    }


def projection(basis=None):
    row = {
        "pr": 4308, "issue": 4190, "head": HEAD, "base": "b" * 40,
        "request": 777, "anchors": [],
        "sources": {LESSON: [NOTION]},
        "readback": {LESSON: "verified"},
    }
    if basis is not None:
        value = captured_basis(basis["case"], basis["tokens"])
        value.update({key: value for key, value in basis.items() if key not in {"case", "tokens"}})
        row["match_basis"] = {LESSON: value}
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
    selected = select_coding_knowledge(request(), (candidate(),)).selected[0]
    observed = evidence.selection_match_provenance(request(), selected)
    expected = captured_basis(1, ["existing", "validator"], count=1)
    assert observed == {key: expected[key] for key in ("matched_cases", "matched_terms")}
    assert evidence._public_selection_match(request(), {**observed, "source_revision": REVISION}, 1) == expected
    assert "Private" not in str(observed)
    assert "duplicate" not in str(observed)  # Lesson-only word, not task-supplied.


def test_verified_case_adds_evidence_and_actionable_review():
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(source)
    assert "agent-os-ckr6-card-data:v10 " in card
    assert "**Matched case:** 1" in card
    assert "**Matched task terms:** `existing`, `validator`" in card
    assert "The lesson's documented applicability evidence matched this task" in card
    assert "No changed code line has been verified" in card
    assert "Guidance delivery:** Not verified" in card
    assert "Independent QA:** Not verified" in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }



def test_v8_compact_header_deduplicates_selection_without_losing_evidence():
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(source)
    assert "agent-os-ckr6-card-data:v10 " in card
    assert "> [!TIP]" not in card
    assert "Lessons selected for review" not in card
    assert "**Before coding:**" not in card
    assert card.count("**Why selected:**") == 1
    assert "**Matched case:** 1" in card
    assert "**Matched task terms:** `existing`, `validator`" in card
    assert "<summary>📚 Lessons and match reasons</summary>" in card
    assert "<summary>🔗 Evidence and source links</summary>" in card
    assert "<summary>🧪 QA and next steps</summary>" in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(card.replace("**Matched case:** 1", "**Matched case:** 2", 1))


def test_historical_v7_selection_card_stays_byte_compatible():
    result = {**payload(), "request_comment_id": 777}
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    serialized = bridge._canonical_result_json(result)
    legacy = bridge._card_result_body(
        result, serialized, projection=source, v5=False, v6=True,
        compact_header=False,
    )
    assert "agent-os-ckr6-card-data:v7 " in legacy
    assert "> [!TIP]" in legacy
    assert bridge.parse_ckr6_result_comment(legacy) == result



def test_v6_missing_trace_keeps_original_fallback():
    card = serialize(sealed())
    assert "**Matched case:**" not in card
    assert "The lesson's documented applicability evidence matched this task" in card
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
    selected = select_coding_knowledge(request(), (candidate(),)).selected[0]
    record = {"source_revision": REVISION, **evidence.selection_match_provenance(request(), selected)}
    assert evidence._public_selection_match(no_match, record, 1) is None


def test_v6_tampered_markdown_or_signed_trace_is_rejected():
    source = sealed({"case": 1, "tokens": ["existing", "validator"]})
    card = serialize(source)
    with pytest.raises(ValueError):
        bridge.parse_ckr6_result_comment(
            card.replace("**Matched case:** 1", "**Matched case:** 2", 1),
        )
    changed = deepcopy(source)
    changed["match_basis"][LESSON]["matched_terms"] = ["existing", "modified"]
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


def test_postback_public_terms_are_bound_to_original_owner_hints(monkeypatch):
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
    assert evidence.projection_is_current(event, split, signed, object())
    missing = deepcopy(signed)
    missing["match_basis"][LESSON]["matched_terms"] = ["external", "validator"]
    assert not evidence.projection_is_current(event, yes, missing, object())
    malformed = deepcopy(signed)
    malformed["match_basis"][LESSON]["matched_terms"] = None
    assert not evidence.projection_is_current(event, yes, malformed, object())


def test_match_basis_validation_exact_case_and_token_count_boundaries():
    """Case eight and five task terms are valid; case nine/six terms are not."""
    valid = {"case": 8, "tokens": ["alpha", "bravo", "charlie", "delta", "echo"]}
    assert evidence.seal_source_projection(
        projection(valid), {**payload(), "request_comment_id": 777},
        "test-mac-key",
    )["match_basis"][LESSON] == captured_basis(**valid)
    for bad in (
        {"case": 9, "tokens": ["alpha", "bravo", "charlie", "delta"]},
        {"case": 8, "tokens": ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]},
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


def test_captured_case_must_bind_verified_revision_and_case_count():
    record = {"source_revision": REVISION, **captured_basis(2, ["existing", "validator"])}
    assert evidence._public_selection_match(request(), record, 2) == captured_basis(
        2, ["existing", "validator"], count=2,
    )
    assert evidence._public_selection_match(request(), record, 1) is None
    assert evidence._public_selection_match(request(), {**record, "source_revision": "old"}, 2) is None
    assert evidence._public_selection_match(request(), None, 2) is None


def test_original_trace_keeps_three_cases_and_five_terms():
    from dataclasses import replace

    lesson = replace(candidate(), applicability_cases=(
        "existing validator alpha",
        "existing validator bravo",
        "existing validator charlie",
        "existing validator delta",
    ))
    req = CodingKnowledgeRequest(
        task_reference="Review all requested mechanisms",
        capability_keywords=tuple(lesson.applicability_cases),
    )
    original = select_coding_knowledge(req, (lesson,)).selected[0]
    actual = evidence.selection_match_provenance(req, original)
    assert [x["case_index"] for x in actual["matched_cases"]] == [0, 1, 2]
    assert actual["matched_terms"] == ["alpha", "bravo", "charlie", "existing", "validator"]


def test_match_basis_maximum_four_selected_lessons_exact_boundary():
    """Reject the >4 shape mutation without changing finite production limits."""
    all_rows = [
        {"lesson_id": f"LL-{i}", "source_revision": REVISION,
         "selection_reason_codes": ["applicability-evidence-text-match"]}
        for i in range(1, 6)
    ]
    readbacks = {row["lesson_id"]: "verified" for row in all_rows}
    four = {
        row["lesson_id"]: captured_basis(1, ["existing", "validator"])
        for row in all_rows[:4]
    }
    result = {"selected_lessons": all_rows}
    evidence._validate_match_basis(four, result, readbacks)
    five = {
        row["lesson_id"]: captured_basis(1, ["existing", "validator"])
        for row in all_rows
    }
    with pytest.raises(ValueError, match="selection match evidence"):
        evidence._validate_match_basis(five, result, readbacks)


def test_match_basis_nonlist_selection_does_not_iterate_untrusted_rows():
    for malformed in ("a dict", {"lesson_id": LESSON}, None, 17):
        with pytest.raises(ValueError, match="selection match evidence"):
            evidence._validate_match_basis(
                {LESSON: captured_basis(1, ["existing", "validator"])},
                {"selected_lessons": malformed}, {LESSON: "verified"},
            )


@pytest.mark.parametrize("verified, anchored, traced", [
    (True, True, True), (True, False, True), (True, True, False),
    (True, False, False), (False, True, False), (False, False, False),
])
def test_v6_source_code_and_selection_evidence_matrix_is_exact(
    verified, anchored, traced,
):
    """One canonical renderer, every source/anchor state, no invented authority."""
    q = chr(96)
    view = projection({"case": 1, "tokens": ["existing", "validator"]} if traced else None)
    if not verified:
        view["readback"][LESSON] = "reader-unavailable"
        view["sources"] = {}
    anchor = {
        "lesson": LESSON, "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44, "blob": "d" * 40,
    }
    view["anchors"] = [anchor] if anchored else []
    body = bridge._admission_card(
        {**payload(), "request_comment_id": 777},
        title="Lesson selected", ids=[LESSON],
        request="[Request #777](#issuecomment-777)",
        projection=view, v5=True, v6=True,
    )
    reason = "The lesson's documented applicability evidence matched this task"
    assert ("**Matched case:** 1" in body) is traced
    if verified and anchored:
        focus = (
            f"Inspect verified changed line 44 in {q}pkg/bridge.py{q}; compare it with "
            "this lesson's Guardrail and What To Do Next Time in the private Notion source. "
            "A code match does not prove the guidance was followed."
        )
    elif verified:
        focus = (
            "Read the verified Notion lesson and compare its guardrail and next-time "
            "instructions with this PR; no changed-code line has been verified for the lesson."
        )
    elif anchored:
        focus = (
            "The Notion source has not been verified for this selection. "
            f"Changed code line 44 in {q}pkg/bridge.py{q} is verified, but its compliance "
            "with the private lesson guidance cannot be assessed until the source readback succeeds."
        )
    else:
        focus = (
            "The Notion source has not been verified for this selection. "
            "Resolve the source readback before comparing its private instructions "
            "with this PR; no changed-code line is verified."
        )
    next_step = (
        "Resolve unverified selected-lesson source readbacks before reviewing "
        "private guidance or claiming lesson compliance."
        if not verified else
        "Review the linked changed-code line against the verified lesson instructions "
        "in protected context; obtain independent exact-head QA before claiming compliance."
        if anchored else
        "Review the verified Notion source against the exact PR/head; obtain "
        "changed-code evidence and independent QA before claiming compliance."
    )
    expected_code = (
        f"**Code evidence:** The PR changes the function {q}refresh{q} in "
        f"{q}pkg/bridge.py{q}. See the verified line link under Evidence. "
        "A code match does not prove the lesson was followed."
        if anchored else
        "**Code evidence:** No changed code line has been verified for this lesson."
    )
    for fragment in (
        f"**Why selected:** {reason}.",
        f"**Review focus:** {focus}",
        f"**Next step:** {next_step}",
        expected_code,
        "**Guidance delivery:** Not verified in this card. ",
        "**Independent QA:** Not verified in this result.",
    ):
        assert fragment in body
    if not verified:
        assert (
            "**Lesson source:** Original Notion link was not verified in this result. "
            "The selected lesson ID is not a Notion URL; a trusted selected-row "
            "readback is required."
        ) in body
    assert body.count("<details>") == body.count("</details>") == 3
    assert body.count("**Why selected:**") == 1
    assert body.count("**Review focus:**") == 1
    assert body.count("**Code evidence:**") == 1
    assert "XXXX" not in body


def test_canonical_v4_rendering_reuses_existing_github_links_and_safe_next_step():
    result = {**payload(), "request_comment_id": 777,
              "canonical_github_refs": [
                  "https://github.com/Blummer92/agent-os/issues/4190",
                  "https://github.com/Blummer92/agent-os/pull/4308",
              ]}
    card = bridge._admission_card(
        result, title="Lesson selected", ids=[LESSON],
        request="[Request #777](#issuecomment-777)",
        projection=None, v5=False, v6=False,
    )
    assert "The lesson's documented applicability evidence matched this task." in card
    assert "- [Issue #4190](https://github.com/Blummer92/agent-os/issues/4190)" in card
    assert "- [PR #4308](https://github.com/Blummer92/agent-os/pull/4308)" in card
    assert (
        "**Next step:** Read the selected lessons and review the PR changes "
        "manually; no changed-line link was verified."
    ) in card
    assert "Guidance delivery" not in card
    assert "XXXX" not in card
    none = bridge._admission_card(
        {**result, "status": "insufficient", "reason_codes": ["no-relevant-candidate"],
         "selected_lesson_ids": [], "selected_lessons": []},
        title="No lesson selected", ids=[], request="#777",
        projection=None, v5=False, v6=False,
    )
    assert "**Before coding:** No lesson was selected in this result." in none
    assert "**Next step:** No lesson-specific code link is available for this result." in none
    assert none.count("<details>") == none.count("</details>") == 3
    assert "XXXX" not in none


def test_match_basis_both_error_branches_return_exact_finite_code():
    for basis in ([], {LESSON: captured_basis(9, ["existing", "validator"])}):
        with pytest.raises(ValueError) as error:
            evidence._validate_match_basis(
                basis, {**payload(), "request_comment_id": 777},
                {LESSON: "verified"},
            )
        assert str(error.value) == "CKR6 selection match evidence invalid"


def test_captured_evidence_rejects_bad_case_and_token_types():
    for corrupt in (
        captured_basis(True, ["existing", "validator"]),
        captured_basis(1, [123, "validator"]),
        captured_basis(1, ["existing", "existing"]),
        captured_basis(1, ["existing", "validator\n"]),
        captured_basis(1, ["existing", "z" * 41]),
    ):
        record = {"source_revision": REVISION, **corrupt}
        assert evidence._public_selection_match(request(), record, 8) is None


def test_legacy_v4_presentation_ignores_v6_specific_match_basis(monkeypatch):
    # Direct presentation contract: historical v4 must not read any v6-only
    # per-case projection that a future caller accidentally supplies.
    legacy = projection({"case": 1, "tokens": ["existing", "validator"]})
    body = bridge._admission_card(
        {**payload(), "request_comment_id": 777},
        title="Lesson selected", ids=[LESSON], request="#777",
        projection=legacy, v5=False, v6=False,
    )
    assert "CKR2 matched applicability case" not in body
    assert "The lesson's documented applicability evidence matched this task" in body


def test_completed_no_selection_reuses_existing_lesson_proposal_contract(monkeypatch):
    """No-match proposal is neither an admission nor a Notion write."""
    monkeypatch.setattr(bridge, "result_proves_complete_assessment", lambda result: True)
    empty = {**payload(), "request_comment_id": 777,
             "status": "not-needed", "selected_lesson_ids": [],
             "selected_lessons": []}
    body = bridge._admission_card(
        empty, title="No lesson selected", ids=[], request="#777",
        projection=None, v5=False, v6=False,
    )
    assert "A new lesson requires independently reviewed reusable evidence for this task and commit." in body
    expected = (
        "https://github.com/Blummer92/agent-os/blob/main/"
        "08_Tooling/agent-os-execution-service/"
        "CKR6_GITHUB_BRIDGE.md#learning-loop-operations-3418"
    )
    assert expected in body
    assert " (instructions only; this link does not create a lesson)." in body
    assert "**Before coding:** No lesson was selected in this result." in body
    assert body.count("<details>") == body.count("</details>") == 3
    assert "XXXX" not in body


def test_v4_matched_code_uses_existing_warning_not_unverified_qa_approval():
    view = projection()
    view["anchors"] = [{
        "lesson": LESSON, "path": "pkg/bridge.py",
        "kind": "function_definition", "name": "refresh",
        "start": 40, "end": 61, "changed_line": 44,
        "blob": "d" * 40,
    }]
    body = bridge._admission_card(
        {**payload(), "request_comment_id": 777},
        title="Lesson selected", ids=[LESSON], request="#777",
        projection=view, v5=False, v6=False,
    )
    assert (
        "**Next step:** Review the changed code links against the selected "
        "lessons; a match does not prove compliance."
    ) in body
    assert "**Independent QA:** Not verified in this result. Passing CI alone does not establish lesson compliance." in body
    assert "**Code evidence:** The PR changes the function" in body
    assert "#### " in body
    assert "XXXX" not in body


def test_v6_readback_and_qa_text_are_complete_not_just_status_prefix():
    body = bridge._admission_card(
        {**payload(), "request_comment_id": 777},
        title="Lesson selected", ids=[LESSON], request="#777",
        projection=projection({"case": 1, "tokens": ["existing", "validator"]}),
        v5=True, v6=True,
    )
    assert (
        "**Guidance delivery:** Not verified in this card. A source readback "
        "does not establish provider receipt or application."
    ) in body
    assert (
        "**Independent QA:** Not verified in this result. Passing CI alone "
        "does not establish lesson compliance."
    ) in body
    assert "<details>\n<summary>🧪 QA and next steps</summary>" in body
    assert "<details>\n<summary>🔗 Evidence and source links</summary>" in body
    assert body.endswith("</details>")


def test_forwarded_case_does_not_recompute_applicability(monkeypatch):
    selected = select_coding_knowledge(request(), (candidate(),)).selected[0]
    record = {"source_revision": REVISION, **evidence.selection_match_provenance(request(), selected)}

    def unexpected(*_):
        raise AssertionError("card must not rerun selection")

    monkeypatch.setattr(evidence, "evaluate_applicability", unexpected)
    assert evidence._public_selection_match(request(), record, 1) == captured_basis(
        1, ["existing", "validator"], count=1,
    )


def test_projection_rejects_missing_or_nonmapping_captured_trace(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    item = SimpleNamespace(lesson_id=LESSON)
    lesson = validated_lesson()
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: projection())
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda *_: (item,))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda reader: lambda lesson_id: [object()])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows", lambda *args: lesson)
    monkeypatch.setattr(evidence, "_original_notion_link", lambda rows: NOTION)
    for captured in (None, [], "malformed", 4):
        projected = evidence.build_projection(
            {"comment": {"id": 777}}, SimpleNamespace(repository="Blummer92/agent-os"),
            request(), payload(), Mock(), object(), combined_sources=True,
            selection_matches={LESSON: captured},
        )
        assert projected["readback"][LESSON] == "verified"
        assert "match_basis" not in projected


def test_projection_ignores_malformed_selection_reason_codes(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    item = SimpleNamespace(lesson_id=LESSON)
    lesson = validated_lesson()
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *args: projection())
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda *_: (item,))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda reader: lambda lesson_id: [object()])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *args: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows", lambda *args: lesson)
    monkeypatch.setattr(evidence, "_original_notion_link", lambda rows: NOTION)
    result = payload()
    result["selected_lessons"][0]["selection_reason_codes"] = None
    projected = evidence.build_projection(
        {"comment": {"id": 777}}, SimpleNamespace(repository="Blummer92/agent-os"),
        request(), result, Mock(), object(), combined_sources=True,
        selection_matches={LESSON: captured_basis(1, ["existing", "validator"])},
    )
    assert projected["readback"][LESSON] == "verified"
    assert "match_basis" not in projected


def test_mutmut_card_presentation_contract_and_legacy_boundary(monkeypatch):
    """Exercise exact visible lines, default header and v4/v6 evidence isolation."""
    source = projection({"case": 1, "tokens": ["existing", "validator"]})
    result = {**payload(), "request_comment_id": 777}
    kwargs = dict(
        title="Lesson selected", ids=[LESSON], request="#777",
        projection=source,
    )
    standard = bridge._admission_card(result, **kwargs, v5=True, v6=True)
    lines = standard.splitlines()
    assert "> [!TIP]" in lines  # The compact v8 header is opt-in, not the default.
    assert (
        "**Before coding:** Review the selected guidance; selection alone does not prove use."
    ) in lines
    assert (
        "**Code evidence:** No changed code line has been verified for this lesson."
    ) in lines
    assert (
        "**Independent QA:** Not verified in this result. Passing CI alone does not establish lesson compliance."
    ) in lines
    assert lines.count("</details>") == lines.count("<details>") == 3
    # No phantom Evidence subsections when locations and issue context are empty.
    monkeypatch.setattr(evidence, "render_locations", lambda *_: [])
    no_locations = bridge._admission_card(result, **kwargs, v5=True, v6=True)
    assert no_locations.split("**CKR6 request:** #777", 1)[1].split("</details>", 1)[0] == "\n\n\n"

    historical = bridge._admission_card(result, **kwargs, v5=False, v6=False)
    assert "**Matched case:**" not in historical
    assert "**Matched task terms:**" not in historical

    multiple = deepcopy(source)
    multiple["match_basis"][LESSON]["matched_cases"] = [
        {"case_index": 0, "source_revision": REVISION},
        {"case_index": 2, "source_revision": REVISION},
    ]
    cases = bridge._admission_card(
        result, **{**kwargs, "projection": multiple}, v5=True, v6=True,
    )
    assert "**Matched case:** 1, 3" in cases.splitlines()

    monkeypatch.setattr(bridge, "result_proves_complete_assessment", lambda _result: True)
    empty = {
        **result, "status": "not-needed",
        "selected_lesson_ids": [], "selected_lessons": [],
    }
    none = bridge._admission_card(
        empty, title="No lesson selected", ids=[], request="#777",
        projection=None, v5=False, v6=False,
    )
    empty_lines = none.splitlines()
    assert "**Before coding:** No lesson was selected in this result." in empty_lines
    assert (
        "A new lesson requires independently reviewed reusable evidence for this task and commit."
    ) in empty_lines
    assert next(
        line for line in empty_lines if "CKR6_GITHUB_BRIDGE.md" in line
    ).endswith(" (instructions only; this link does not create a lesson).")
    assert empty_lines.count("</details>") == empty_lines.count("<details>") == 3


def test_projection_never_attaches_case_without_verified_original_url(monkeypatch):
    """A subject and combined flag alone cannot authorize source match evidence."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    item = SimpleNamespace(lesson_id=LESSON)
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: projection())
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda *_: (item,))
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda reader: lambda _: [object()])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *_: None)
    monkeypatch.setattr(evidence, "validate_selected_lesson_rows", lambda *_: validated_lesson())
    monkeypatch.setattr(evidence, "_original_notion_link", lambda _: None)

    projected = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(repository="Blummer92/agent-os"),
        request(), payload(), Mock(), object(), combined_sources=True,
        selection_matches={LESSON: captured_basis(1, ["existing", "validator"])},
    )
    assert projected["readback"][LESSON] == "url-unavailable"
    assert "match_basis" not in projected


@pytest.mark.parametrize("unqualified_first", ["wrong-reason", "missing-capture"])
def test_projection_skips_unqualified_lesson_without_losing_later_match(
    monkeypatch, unqualified_first,
):
    """Each selection is independent; a bad first lesson must not stop later ones."""
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    first, second = LESSON, "LL-16"
    scope = {
        "pr": 4308, "issue": 4190, "head": HEAD, "base": "b" * 40,
        "request": 777, "anchors": [], "sources": {},
    }
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: dict(scope))
    monkeypatch.setattr(
        evidence, "selection_from_verified_result",
        lambda *_: (SimpleNamespace(lesson_id=first), SimpleNamespace(lesson_id=second)),
    )
    monkeypatch.setattr(evidence, "bind_selected_lesson_row_reader", lambda reader: lambda _: [object()])
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *_: None)
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda lesson_id, _rows: replace(validated_lesson(), lesson_id=lesson_id),
    )
    monkeypatch.setattr(evidence, "_original_notion_link", lambda _: NOTION)

    result = payload()
    result["selected_lesson_ids"] = [first, second]
    result["selected_lessons"] = [
        {
            "lesson_id": lesson_id, "source_revision": REVISION,
            "selection_reason_codes": (
                ["target-path-match"]
                if lesson_id == first and unqualified_first == "wrong-reason"
                else ["applicability-evidence-text-match"]
            ),
        }
        for lesson_id in (first, second)
    ]
    matches = {second: captured_basis(1, ["existing", "validator"])}
    if unqualified_first == "wrong-reason":
        matches[first] = captured_basis(1, ["existing", "validator"])
    projected = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(repository="Blummer92/agent-os"),
        request(), result, Mock(), object(), combined_sources=True,
        selection_matches=matches,
    )
    assert projected["readback"] == {first: "verified", second: "verified"}
    assert projected["match_basis"] == {
        second: captured_basis(1, ["existing", "validator"], count=1),
    }


def test_source_only_projection_does_not_gain_pr_bound_match_basis(monkeypatch):
    """A source-only read cannot upgrade source links into signed PR match evidence."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    item = SimpleNamespace(lesson_id=LESSON)
    monkeypatch.setattr(evidence, "build_issue_scope_projection", lambda *_: None)
    monkeypatch.setattr(evidence, "source_only_allowed", lambda *_: True)
    monkeypatch.setattr(evidence, "selection_from_verified_result", lambda *_: (item,))
    monkeypatch.setattr(
        evidence, "bind_selected_lesson_row_reader",
        lambda reader: lambda _: [object()],
    )
    monkeypatch.setattr(evidence, "resolve_guidance", lambda *_: None)
    monkeypatch.setattr(
        evidence, "validate_selected_lesson_rows",
        lambda *_: validated_lesson(),
    )
    monkeypatch.setattr(evidence, "_original_notion_link", lambda _: NOTION)
    projected = evidence.build_projection(
        {"comment": {"id": 777}},
        SimpleNamespace(issue_number=4190, repository="Blummer92/agent-os"),
        request(), payload(), Mock(), object(), combined_sources=True,
        selection_matches={LESSON: captured_basis(1, ["existing", "validator"])},
    )
    assert projected["readback"][LESSON] == "verified"
    assert projected["sources"][LESSON] == [NOTION]
    assert "pr" not in projected
    assert "match_basis" not in projected


def test_v8_match_basis_takes_precedence_over_legacy_v7_matches_when_both_signed():
    """The case trace is canonical even when an older v7 projection is also present."""
    source = projection({"case": 1, "tokens": ["existing", "validator"]})
    source["matches"] = {LESSON: ["cursor", "pagination"]}
    signed = evidence.seal_source_projection(
        source, {**payload(), "request_comment_id": 777}, "test-mac-key",
    )
    assert evidence.verify_source_projection(
        signed, {**payload(), "request_comment_id": 777}, "test-mac-key",
    )
    card = serialize(signed)
    assert "agent-os-ckr6-card-data:v10 " in card
    assert (
        "**Why selected:** The lesson's documented applicability evidence matched this task."
        in card
    )
    assert "**Matched case:** 1" in card
    assert "**Matched task terms:** `existing`, `validator`" in card
    assert "reviewed applicability matched public task signals:" not in card
    assert bridge.parse_ckr6_result_comment(card) == {
        **payload(), "request_comment_id": 777,
    }
