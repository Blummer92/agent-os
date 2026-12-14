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
    reason = (
        "CKR2 matched applicability case 1 using these task capability terms: "
        f"{q}existing{q}, {q}validator{q} (lexical relevance only; not a proven code match)"
        if traced else
        "CKR2 reported an applicability-text match, but its verified case and task "
        "terms were not available; the selection cannot be explained more specifically here"
    )
    if verified and anchored:
        focus = (
            f"Inspect verified changed line 44 in {q}pkg/bridge.py{q}; compare it with "
            "this lesson's Guardrail and What To Do Next Time in the private Notion source. "
            "A code match does not prove the guidance was followed."
        )
    elif verified and traced:
        focus = (
            f"Open the verified Notion lesson and review applicability case 1 and its "
            f"guardrail against {q}existing{q}, {q}validator{q}; then compare with the "
            "linked exact-head PR changes. No changed-code line was verified for this lesson."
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
    for basis in ([], {LESSON: {"case": 9, "tokens": ["existing", "validator"]}}):
        with pytest.raises(ValueError) as error:
            evidence._validate_match_basis(
                basis, {**payload(), "request_comment_id": 777},
                {LESSON: "verified"},
            )
        assert str(error.value) == "CKR6 selection match evidence invalid"


def test_ckr2_match_trace_rejects_noninteger_case_and_invalid_token_types(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(
        matched=True, reason_codes=("applicability-evidence-text-match",),
        satisfied=("0",), evidence=(("0", ("existing", "validator")),),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: fake)
    assert evidence._public_selection_match(request(), candidate()) is None
    fake.satisfied = (0,)
    fake.evidence = ((0, (123, 456)),)
    assert evidence._public_selection_match(request(), candidate()) is None


def test_ckr2_match_trace_shared_token_cap_is_exactly_32(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(
        matched=True, reason_codes=("applicability-evidence-text-match",),
        satisfied=(0,), evidence=((0, ("existing", "validator") * 16),),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: fake)
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 1, "tokens": ["existing", "validator"],
    }
    fake.evidence = ((0, ("existing", "validator") * 16 + ("existing",)),)
    assert evidence._public_selection_match(request(), candidate()) is None


def test_ckr2_match_trace_rejects_repeated_single_distinct_term(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(
        matched=True, reason_codes=("applicability-evidence-text-match",),
        satisfied=(0,), evidence=((0, ("existing", "existing")),),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: fake)
    assert evidence._public_selection_match(request(), candidate()) is None


def test_ckr2_match_trace_continues_after_unsatisfied_prior_cases(monkeypatch):
    from types import SimpleNamespace

    fake = SimpleNamespace(
        matched=True, reason_codes=("applicability-evidence-text-match",),
        satisfied=(0, 1),
        evidence=((0, ("existing",)), (1, ("existing", "validator"))),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: fake)
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 2, "tokens": ["existing", "validator"],
    }
    fake.evidence = (
        (0, ("blue", "yellow")), (1, ("existing", "validator")),
    )
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 2, "tokens": ["existing", "validator"],
    }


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


def test_public_match_skips_bad_token_shape_and_uses_later_satisfied_case(monkeypatch):
    """A poisoned first trace case must not eclipse a later valid match."""
    from types import SimpleNamespace

    trace = SimpleNamespace(
        matched=True,
        reason_codes=("applicability-evidence-text-match",),
        satisfied=(0, 1, 2),
        evidence=(
            (0, ("existing",)),
            (1, (123, "validator")),
            (2, ("existing", "validator")),
        ),
    )
    monkeypatch.setattr(evidence, "evaluate_applicability", lambda *_: trace)
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 3, "tokens": ["existing", "validator"],
    }
    trace.evidence = ((0, ("abc", "def")), (1, ("existing", "validator")))
    assert evidence._public_selection_match(request(), candidate()) == {
        "case": 2, "tokens": ["existing", "validator"],
    }
