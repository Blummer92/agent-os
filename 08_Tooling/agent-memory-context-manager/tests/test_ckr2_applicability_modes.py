"""Opt-in positive modes, with no provider writes or forced lesson IDs."""

from dataclasses import replace
import json

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    evaluate_applicability,
    select_coding_knowledge,
)
from agent_memory_context_manager.lesson_activation_bridge import (
    LessonActivationSkip,
    _as_selection_candidate,
    normalize_lesson_row,
    orchestrate_lesson_activation,
)
from agent_memory_context_manager.lesson_retrieval_orchestrator import orchestrate_lesson_retrieval
from test_broad_ckr2_controls import _example, _pages
from test_ckr2_applicability_evidence import LL102_REQUEST, ll102_candidate, ll102_row
from test_ckr2_exact_revision_evidence import REQUEST as REVISION_REQUEST, row as revision_row

LL98_CASES = (
    "When a CKR6 issue-comment result was produced by main rather than the PR head; "
    "when constructing mechanism-specific CKR6 capability hints; "
    "when qualifying CKR2 relevance fixes in a PR"
)
MODE_PREFIX = "@applicability "
MATCHING_HINT = "CKR6 issue-comment produced by main"


def authored(lesson, content):
    lesson["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [{"type": "text", "text": {"content": content}}],
    }
    return lesson


@pytest.mark.parametrize("route", [orchestrate_lesson_retrieval, orchestrate_lesson_activation])
@pytest.mark.parametrize(("mode", "expected"), [
    (None, ()),
    ("all-of", ()),
    ("any-of", ("LL-98",)),
])
def test_ll98_relevant_main_vs_pr_revision_case_without_forcing_id(route, mode, expected):
    candidate = authored(revision_row("LL-98"), (MODE_PREFIX + mode + "\n" if mode else "") + LL98_CASES)
    request = replace(
        REVISION_REQUEST, task_reference="Check the workflow's actual checkout for #4166",
        capability_keywords=(*REVISION_REQUEST.capability_keywords, MATCHING_HINT),
    )
    assert request.known_knowledge_refs == ()
    result = route(request, execute_read=_pages([candidate]))
    assert result.selected_lesson_ids == expected
    if expected:
        item = result.selection.selected[0]
        assert item.reason_codes == ("executed-revision-evidence-text-match",)
        evaluation = evaluate_applicability(request, item.candidate)
        assert evaluation.matched and evaluation.satisfied == (0,)
        assert evaluation.unsatisfied == (1, 2)
        assert item.to_dict()["applicability_mode"] == mode
        assert not result.authority_created


def test_ll98_alternatives_do_not_rescue_the_unmodified_4165_request():
    candidate = authored(revision_row("LL-98"), MODE_PREFIX + "any-of\n" + LL98_CASES)
    req = replace(REVISION_REQUEST, task_reference="PR #4165: CI evidence summary",
                  target_path_hints=("scripts/ci_perf/check_summary.py",))
    normalized = _as_selection_candidate(normalize_lesson_row(candidate))
    result = evaluate_applicability(req, normalized)
    assert result.unsatisfied == (0, 1, 2)
    assert select_coding_knowledge(req, (normalized,)).selected == ()


def test_ll102_legacy_discovery_and_near_miss_are_unchanged():
    req = replace(LL102_REQUEST, known_knowledge_refs=(),
                  capability_keywords=("trusted post-merge reporting",))
    match = orchestrate_lesson_retrieval(req, execute_read=_pages([ll102_row()]))
    near = orchestrate_lesson_retrieval(
        replace(req, target_path_hints=(".github/workflows/pr-tests.yml",)),
        execute_read=_pages([ll102_row()]),
    )
    assert match.selected_lesson_ids == ("LL-102",)
    assert near.selected_lesson_ids == ()
    assert "applicability_mode" not in json.loads(match.selection.to_json())["selected"][0]


@pytest.mark.parametrize(("hints", "paths", "guardrail", "reason"), [
    (("review durable evidence",), ("docs/release.md",), "Keep a receipt", "applicability-evidence-text-match"),
    (("review durable evidence",), ("docs/other.md",), "Keep a receipt", "applicability-conditions-unsatisfied"),
    (("review durable evidence", "prototype pipeline"), ("docs/release.md",), "Keep a receipt", "applicability-exclusion-fired"),
    (("review durable evidence",), ("docs/release.md",), "Never review durable evidence.", "applicability-contradicted-guidance"),
    (("unrelated workflow",), ("docs/release.md",), "Keep a receipt", "applicability-conditions-unsatisfied"),
])
def test_any_of_varies_only_the_positive_topic_obligation(hints, paths, guardrail, reason):
    row = _example(201)
    row["properties"]["Guardrail"]["rich_text"][0]["text"]["content"] = guardrail
    row["properties"]["Guardrail"]["rich_text"][0]["plain_text"] = guardrail
    row = authored(row, MODE_PREFIX + "any-of\ndocs/release.md; review durable evidence;"
                   "inspect delivery receipts; Never apply to prototype pipeline")
    lesson = _as_selection_candidate(normalize_lesson_row(row))
    req = replace(LL102_REQUEST, capability_keywords=hints, target_path_hints=paths)
    outcome = evaluate_applicability(req, lesson)
    assert outcome.reason_codes == (reason,)
    if outcome.matched:
        assert outcome.satisfied == (0, 1)
        assert outcome.unsatisfied == (2,)


def test_explicit_all_of_needs_both_topics_and_preserves_provenance_gate():
    lesson = ll102_candidate(applicability_mode="all-of",
                             applicability_cases=("review durable evidence", "inspect delivery receipts"))
    req = replace(LL102_REQUEST, capability_keywords=("review durable evidence",))
    assert select_coding_knowledge(req, (lesson,)).selected == ()
    req = replace(req, capability_keywords=(*req.capability_keywords, "inspect delivery receipts"))
    assert select_coding_knowledge(req, (lesson,)).knowledge_refs == (lesson.knowledge_id,)
    result = select_coding_knowledge(req, (replace(lesson, canonical_github_refs=()),))
    assert result.reason_codes == ("canonical-reference-missing",)


@pytest.mark.parametrize("text", [
    "@applicability xor\nreview durable evidence",
    "@applicability any-of",
    "@applicability any-of; review durable evidence",
    "review durable evidence\n@applicability any-of",
    "@applicability any-of\nreview durable evidence; @applicability all-of",
    "@applicability any-of\n" + ";".join(f"positive option {i}" for i in range(9)),
])
def test_bad_mode_or_too_many_cases_refuses_normalization(text):
    row = authored(_example(201), text)
    assert normalize_lesson_row(row) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


def test_parser_rejoins_authored_runs_but_never_reads_display_directives():
    row = authored(_example(201), "")
    row["properties"]["Supporting Cases"]["rich_text"] = [
        {"type": "text", "text": {"content": "@appli"}, "plain_text": "ignored"},
        {"type": "text", "text": {"content": "cability any-of\nreview durable evidence"},
         "plain_text": "@applicability all-of\ninspect delivery receipts"},
    ]
    candidate = _as_selection_candidate(normalize_lesson_row(row))
    assert candidate.applicability_mode == "any-of"
    assert candidate.applicability_cases == ("review durable evidence",)


def test_direct_empty_and_unknown_modes_are_refused():
    with pytest.raises(ValueError, match="requires cases"):
        ll102_candidate(applicability_mode="any-of", applicability_cases=())
    with pytest.raises(ValueError, match="must be all-of or any-of"):
        ll102_candidate(applicability_mode="unrecognized")


def test_modes_on_same_id_are_a_conflict_not_a_fallback():
    cases = ("review durable evidence", "inspect delivery receipts")
    any_of = ll102_candidate(applicability_mode="any-of", applicability_cases=cases)
    all_of = replace(any_of, applicability_mode="all-of")
    req = replace(LL102_REQUEST, capability_keywords=cases)
    for pair in ((any_of, all_of), (all_of, any_of)):
        assert select_coding_knowledge(req, pair).reason_codes == ("duplicate-identity-conflict",)


def test_any_of_does_not_turn_path_or_exclusion_into_a_positive_case():
    lesson = ll102_candidate(
        applicability_mode="any-of",
        applicability_cases=("docs/release.md", "Never apply to prototype pipeline"),
    )
    req = replace(LL102_REQUEST, target_path_hints=("docs/release.md",),
                  capability_keywords=("review durable evidence",))
    assert evaluate_applicability(req, lesson).reason_codes == ("applicability-positive-case-missing",)


def test_any_of_preserves_each_mandatory_path_scope():
    lesson = ll102_candidate(
        applicability_mode="any-of",
        applicability_cases=("docs/release.md", "docs/history.md",
                             "review durable evidence", "inspect delivery receipts"),
    )
    req = replace(LL102_REQUEST, target_path_hints=("docs/release.md",),
                  capability_keywords=("review durable evidence",))
    assert not evaluate_applicability(req, lesson).matched
    req = replace(req, target_path_hints=(*req.target_path_hints, "docs/history.md"))
    assert evaluate_applicability(req, lesson).matched


def test_noncanonical_case_header_cannot_silently_turn_on_any_of():
    item = authored(_example(201), "@APPLICABILITY ANY-OF\nreview durable evidence")
    assert normalize_lesson_row(item) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


def test_directive_does_not_consume_one_of_the_eight_case_slots():
    cases = tuple(f"inspect delivery option {i}" for i in range(8))
    item = authored(_example(201), "@applicability any-of\n" + ";".join(cases))
    evidence = normalize_lesson_row(item)
    assert evidence.applicability_cases == cases
    assert evidence.applicability_mode == "any-of"


def test_any_of_does_not_bypass_stale_hold():
    from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness

    candidate = ll102_candidate(applicability_mode="any-of",
        applicability_cases=("review durable evidence", "inspect delivery receipts"),
        currentness=KnowledgeCurrentness.STALE)
    req = replace(LL102_REQUEST, capability_keywords=("review durable evidence",))
    result = select_coding_knowledge(req, (candidate,))
    assert result.selected == ()
    assert result.reason_codes == ("stale-relevant-candidate",)


def test_any_of_does_not_bypass_candidate_owned_provenance():
    candidate = ll102_candidate(applicability_mode="any-of",
        applicability_cases=("review durable evidence", "inspect delivery receipts"),
        canonical_github_refs=())
    req = replace(LL102_REQUEST, capability_keywords=("review durable evidence",))
    result = select_coding_knowledge(req, (candidate,))
    assert result.reason_codes == ("canonical-reference-missing",)


def test_any_of_does_not_turn_a_generic_tie_into_admission():
    items = [authored(_example(i), "@applicability any-of\nreview durable evidence; inspect delivery receipts")
             for i in range(201, 205)]
    req = replace(LL102_REQUEST, known_knowledge_refs=(), capability_keywords=("review durable evidence",))
    result = orchestrate_lesson_retrieval(req, execute_read=_pages(items))
    assert result.lesson_retrieval_status.value == "manual-review"
    assert result.selected_lesson_ids == ()
    assert result.selection_reason_codes == ("generic-relevance-unverified",)


def test_directive_with_trailing_prose_is_not_an_exact_opt_in():
    item = authored(_example(201), "@applicability any-of please\nreview durable evidence")
    assert normalize_lesson_row(item) == LessonActivationSkip("LL-201", "invalid-supporting-cases")


def test_any_of_cannot_hide_a_contradicted_later_matching_case():
    cases = ("review durable evidence", "inspect delivery receipts")
    item = ll102_candidate(applicability_mode="any-of", applicability_cases=cases,
                           avoid_when=("Never inspect delivery receipts.",))
    req = replace(LL102_REQUEST, capability_keywords=cases)
    result = evaluate_applicability(req, item)
    assert not result.matched
    assert result.contradicted == (1,)



# LL-101-shaped replay: these are synthetic, reviewed mechanisms rather than
# a claim that a live Notion row has been migrated to the explicit mode.
_PYTEST_ID_CASES = (
    "When pytest IDs differ between processes because randomized fixture values change generated IDs",
    "When comparing exact JUnit IDs and outcomes across fresh processes for process-generated inputs",
)


def _pytest_id_candidate(mode):
    return replace(
        ll102_candidate(),
        knowledge_id="LL-9101",
        name="Keep pytest parameter IDs stable across processes",
        ecosystem="python",
        capability_kind="quality-assurance",
        keywords=(),
        applicability_cases=_PYTEST_ID_CASES,
        applicability_mode=mode,
        use_when=(
            "Use stable parameter identifiers for deterministic cross-process test evidence.",
            "Keep the independent process comparisons and existing test assertions.",
        ),
    )


@pytest.mark.parametrize("hint", [
    "pytest IDs differ because randomized fixture values generate different IDs",
    "compare exact JUnit IDs and outcomes across fresh processes with process-generated inputs",
])
def test_opted_in_alternatives_admit_independently_evidenced_pytest_id_mechanisms(hint):
    req = replace(
        LL102_REQUEST,
        task_reference="Investigate unstable cross-process pytest parameter IDs",
        ecosystem_hints=("python",),
        language_hints=("python",),
        library_hints=(),
        capability_keywords=(hint,),
        target_path_hints=(),
        known_knowledge_refs=(),
    )
    any_of = _pytest_id_candidate("any-of")
    all_of = _pytest_id_candidate(None)
    assert evaluate_applicability(req, any_of).matched is True
    assert select_coding_knowledge(req, (any_of,)).knowledge_refs == ("LL-9101",)
    assert evaluate_applicability(req, all_of).matched is False
    assert select_coding_knowledge(req, (all_of,)).knowledge_refs == ()


@pytest.mark.parametrize("hints", [
    (),
    ("quality-assurance",),
    ("review unrelated CI jobs and test duration",),
    ("pytest IDs do not differ because randomized fixture values are absent",),
])
def test_opted_in_pytest_id_alternatives_reject_absent_or_negated_observations(hints):
    req = replace(
        LL102_REQUEST,
        task_reference="pytest IDs differ due to randomized fixture values",
        ecosystem_hints=("python",),
        language_hints=("python",),
        library_hints=(),
        capability_keywords=hints,
        target_path_hints=(),
        known_knowledge_refs=(),
    )
    # The task prose, known identity, and generic capability cannot assert
    # an observed applicability condition; the actual capability hint must.
    candidate = _pytest_id_candidate("any-of")
    assert evaluate_applicability(req, candidate).matched is False
    assert select_coding_knowledge(req, (candidate,)).knowledge_refs == ()


def test_pytest_id_opt_in_preserves_candidate_owned_provenance():
    req = replace(
        LL102_REQUEST,
        ecosystem_hints=("python",),
        capability_keywords=("pytest IDs differ because randomized fixture values change IDs",),
        known_knowledge_refs=(),
    )
    missing_refs = replace(_pytest_id_candidate("any-of"), canonical_github_refs=())
    result = select_coding_knowledge(req, (missing_refs,))
    assert result.reason_codes == ("canonical-reference-missing",)
    assert result.knowledge_refs == ("LL-9101",)
