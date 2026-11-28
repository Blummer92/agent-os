"""Minimal additional mutation controls for the draft applicability pilot."""
from dataclasses import replace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    evaluate_applicability,
    select_coding_knowledge,
)
from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus
from agent_memory_context_manager.lesson_retrieval_orchestrator import (
    orchestrate_lesson_retrieval,
)
from test_ckr2_applicability_evidence import LL102_REQUEST, ll102_candidate, row


@pytest.mark.parametrize(
    ("case", "warning", "reason"),
    [
        ("retry budget", "Avoid retry budget", "applicability-evidence-text-match"),
        (
            "webhook delivery retry budget",
            "Do not use webhook delivery retry",
            "applicability-contradicted-guidance",
        ),
    ],
)
def test_contradiction_requires_near_verbatim_overlap_with_floor_three(case, warning, reason):
    candidate = ll102_candidate(
        applicability_cases=(case,), use_when=("Persist the observed record",), avoid_when=(warning,)
    )
    request = replace(LL102_REQUEST, capability_keywords=(case,))
    assert evaluate_applicability(request, candidate).reason_codes == (reason,)


def test_structured_only_tie_abstains_at_workspace_boundary():
    rows = [
        row(i, title="Check a receipt", guidance="Persist the record",
            guardrail="Require independent evidence", cases="Review durable run evidence")
        for i in range(201, 205)
    ]
    request = replace(LL102_REQUEST, known_knowledge_refs=(),
                      capability_keywords=("review durable run evidence",))
    result = orchestrate_lesson_retrieval(
        request, execute_read=lambda query: {"results": rows, "has_more": False}
    )
    assert result.lesson_retrieval_status is LessonRetrievalStatus.MANUAL_REVIEW
    assert result.selected_lesson_ids == ()
    assert result.selection_reason_codes == ("generic-relevance-unverified",)
    assert result.retrieval_diagnostics["selection_basis"] == "generic-tie-lexical-cut"


def test_authority_conflict_in_fourth_winning_candidate_blocks_before_final_cut():
    candidates = tuple(
        ll102_candidate(knowledge_id=f"LL-{i}", authority_conflict=i == 204)
        for i in range(201, 205)
    )
    full = select_coding_knowledge(LL102_REQUEST, candidates)
    control = select_coding_knowledge(LL102_REQUEST, candidates[:-1])
    assert len(control.selected) == 3
    assert full.selected == ()
    assert full.reason_codes == ("canonical-authority-conflict",)


def _pages(*rows):
    def read(query):
        index = int(query.get("start_cursor", "0"))
        more = index + 1 < len(rows)
        return {
            "results": rows[index],
            "has_more": more,
            "next_cursor": str(index + 1) if more else None,
        }

    return read


def _example(number, cases="Review durable run evidence"):
    return row(
        number, title="Check a receipt", guidance="Persist the record",
        guardrail="Require independent evidence", cases=cases,
    )


def test_ineligible_matches_do_not_create_a_tie_for_the_one_eligible_lesson():
    rows = [_example(i) for i in range(201, 205)]
    for item in rows[:-1]:
        item["properties"]["Surface Before Work?"]["checkbox"] = False
    request = replace(LL102_REQUEST, known_knowledge_refs=(),
                      capability_keywords=("review durable run evidence",))
    value = orchestrate_lesson_retrieval(request, execute_read=_pages(rows))
    assert value.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert value.selected_lesson_ids == ("LL-204",)
    assert value.retrieval_diagnostics["best_bucket_tied_identities"] == 1


@pytest.mark.parametrize("route", ["workspace", "known", "activation"])
@pytest.mark.parametrize("reverse", [False, True])
def test_invalid_revision_does_not_make_a_legacy_copy_eligible(route, reverse):
    from agent_memory_context_manager.lesson_activation_bridge import orchestrate_lesson_activation

    valid = _example(201, cases=None)
    malformed = _example(201)
    malformed["properties"]["Supporting Cases"] = {"type": "select", "select": {"name": "broken"}}
    keeper = _example(202, cases=None)
    pair = [valid, malformed]
    if reverse:
        pair.reverse()
    request = replace(
        LL102_REQUEST, known_knowledge_refs=("LL-201", "LL-202") if route == "known" else (),
        capability_keywords=("quality-assurance",),
    )
    retrieve = orchestrate_lesson_activation if route == "activation" else orchestrate_lesson_retrieval
    result = retrieve(request, execute_read=_pages([pair[0]], [pair[1], keeper]))
    assert result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ("LL-202",)


def test_case_refusal_survives_known_reference_to_workspace_fallback():
    malformed = _example(201)
    malformed["properties"]["Supporting Cases"] = {"type": "select"}
    valid = _example(201, cases=None)
    keeper = _example(202, cases=None)
    request = replace(LL102_REQUEST, known_knowledge_refs=("LL-201",),
                      capability_keywords=("quality-assurance",))
    responses = iter([[malformed], [valid, keeper]])
    queries = []

    def read(query):
        queries.append(query)
        return {"results": next(responses), "has_more": False}

    result = orchestrate_lesson_retrieval(request, execute_read=read)
    assert len(queries) == 2
    assert result.selected_lesson_ids == ("LL-202",)
    assert result.retrieval_diagnostics["skip_reasons"] == {"invalid-supporting-cases": 1}


@pytest.mark.parametrize("label", ["durable run evidence", "Untitled"])
def test_mention_rendering_is_never_applicability_evidence(label):
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )

    item = _example(201)
    item["properties"]["Supporting Cases"]["rich_text"] = [
        {"type": "text", "text": {"content": "Never apply to "}, "plain_text": "Never apply to "},
        {"type": "mention", "mention": {"type": "page", "page": {"id": "same-page"}}, "plain_text": label},
        {"type": "text", "text": {"content": "; Review durable run evidence"},
         "plain_text": "; Review durable run evidence"},
    ]
    assert normalize_lesson_row(item) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


def test_authored_text_not_display_text_defines_applicability_case():
    from agent_memory_context_manager.lesson_activation_bridge import normalize_lesson_row

    item = _example(201)
    segment = item["properties"]["Supporting Cases"]["rich_text"][0]
    segment["plain_text"] = "Different rendering"
    assert normalize_lesson_row(item).applicability_cases == ("Review durable run evidence",)


@pytest.mark.parametrize("marker", [{"has_more": True}, {"has_more": "false"}, {"next_cursor": "more"}])
def test_partial_supporting_case_property_does_not_become_a_candidate(marker):
    from agent_memory_context_manager.lesson_activation_bridge import (
        LessonActivationSkip, normalize_lesson_row,
    )

    item = _example(201)
    item["properties"]["Supporting Cases"].update(marker)
    assert normalize_lesson_row(item) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


@pytest.mark.parametrize("omitted", ["last_edited_time", "Lesson Learned", "Learning Type"])
def test_bad_case_refusal_survives_another_normalization_failure(omitted):
    valid = _example(201, cases=None)
    malformed = _example(201)
    malformed["properties"]["Supporting Cases"] = {"type": "select"}
    if omitted == "last_edited_time":
        del malformed[omitted]
    else:
        del malformed["properties"][omitted]
    request = replace(
        LL102_REQUEST, known_knowledge_refs=(), capability_keywords=("quality-assurance",),
    )
    result = orchestrate_lesson_retrieval(
        request, execute_read=_pages([valid], [malformed, _example(202, cases=None)]),
    )
    assert result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ("LL-202",)
    assert result.retrieval_diagnostics["skip_reasons"] == {"invalid-supporting-cases": 1}


def test_bad_case_copy_also_refuses_a_structured_twin():
    valid = _example(201)
    malformed = _example(201)
    malformed["properties"]["Supporting Cases"] = {"type": "select"}
    request = replace(
        LL102_REQUEST, known_knowledge_refs=(),
        capability_keywords=("review durable run evidence",),
    )
    result = orchestrate_lesson_retrieval(
        request, execute_read=_pages([valid], [malformed, _example(202)]),
    )
    assert result.selected_lesson_ids == ("LL-202",)


def test_invalid_cases_cannot_bypass_known_identity_scope():
    unrelated = _example(202)
    unrelated["properties"]["Supporting Cases"] = {"type": "select"}
    request = replace(
        LL102_REQUEST, known_knowledge_refs=("LL-201",),
        capability_keywords=("review durable run evidence",),
    )
    result = orchestrate_lesson_retrieval(request, execute_read=_pages([_example(201), unrelated]))
    assert result.selected_lesson_ids == ()
    assert result.retrieval_diagnostics["selection_basis"] == "not-evaluated"


@pytest.mark.parametrize("sizes", [[0] * 20 + [18], [410] * 5], ids=["segment-count", "aggregate-length"])
def test_case_budget_is_checked_before_any_case_can_surface(sizes):
    from agent_memory_context_manager.lesson_activation_bridge import LessonActivationSkip, normalize_lesson_row

    item = _example(201)
    values = [("x" * size) + (";" if size else "") for size in sizes]
    item["properties"]["Supporting Cases"]["rich_text"] = [
        {"type": "text", "text":{"content": value}, "plain_text": value} for value in values
    ]
    assert normalize_lesson_row(item) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("route", ["workspace", "activation"])
def test_disabled_rows_do_not_take_any_of_the_five_shortlist_slots(route, reverse):
    from agent_memory_context_manager.lesson_activation_bridge import orchestrate_lesson_activation

    rows = [_example(i) for i in range(201, 207)]
    for item in rows[:-1]:
        item["properties"]["Surface Before Work?"]["checkbox"] = False
    retrieve = orchestrate_lesson_activation if route == "activation" else orchestrate_lesson_retrieval
    req = replace(
        LL102_REQUEST, known_knowledge_refs=(),
        capability_keywords=("review durable run evidence",),
    )
    control = retrieve(req, execute_read=_pages([rows[-1]]))
    result = retrieve(req, execute_read=_pages(rows[::-1] if reverse else rows))
    assert control.selected_lesson_ids == ("LL-206",)
    assert result.selected_lesson_ids == control.selected_lesson_ids
    assert result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT


def test_shortlist_backfill_preserves_the_eligible_ineligible_conflict():
    first = [_example(i) for i in range(201, 206)]
    for row in first:
        row["properties"]["Surface Before Work?"]["checkbox"] = False
    ineligible = _example(206)
    ineligible["properties"]["Surface Before Work?"]["checkbox"] = False
    request = replace(
        LL102_REQUEST, known_knowledge_refs=(),
        capability_keywords=("review durable run evidence",),
    )
    result = orchestrate_lesson_retrieval(
        request, execute_read=_pages(first, [_example(206), ineligible]),
    )
    assert result.lesson_retrieval_status is LessonRetrievalStatus.MANUAL_REVIEW
    assert result.selection_reason_codes == ("duplicate-identity-conflict",)
    assert result.selected_lesson_ids == ()


def test_negated_partial_overlap_does_not_contradict_a_long_positive_case():
    case = "webhook delivery retry budget telemetry metrics"
    lesson = ll102_candidate(
        applicability_cases=(case,), use_when=("Persist the observed record",),
        avoid_when=("Do not use webhook delivery retry budget",),
    )
    result = evaluate_applicability(replace(LL102_REQUEST, capability_keywords=(case,)), lesson)
    assert result.matched and not result.contradicted, (
        "four shared terms cannot veto a six-term positive case"
    )
