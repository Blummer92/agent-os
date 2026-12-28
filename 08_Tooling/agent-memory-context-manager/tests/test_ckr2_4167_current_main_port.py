"""#4167 current-main port: explicit positive any-of cannot dilute source constraints.

These are isolated contract regressions; no live Notion/provider claims.
"""
from dataclasses import replace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    evaluate_applicability, select_coding_knowledge,
)
from agent_memory_context_manager.lesson_activation_bridge import (
    LessonActivationSkip, normalize_lesson_row,
)
from test_ckr2_applicability_evidence import LL102_REQUEST, ll102_candidate, ll102_row
from test_ast_grep_ckr_structural_context import (
    _candidate as structural_candidate,
    _finding, _request as structural_request, DEF_CASE, POSITIVE_CASE,
)
from test_agent_native_lesson_relevance import lesson, packet, reply, submit
from agent_memory_context_manager.agent_native_lesson_relevance import AgentLessonProtocolError

CASES = ("review durable artifact", "inspect delivery receipts")
FILE = "docs/release.md"


def test_any_of_allows_one_proven_positive_but_legacy_and_all_of_require_both():
    req = replace(LL102_REQUEST, capability_keywords=(CASES[0],))
    any_of = ll102_candidate(applicability_cases=CASES, applicability_mode="any-of")
    for mode in (None, "all-of"):
        original = replace(any_of, applicability_mode=mode)
        assert evaluate_applicability(req, original).matched is False
    evaluation = evaluate_applicability(req, any_of)
    assert evaluation.matched is True
    assert evaluation.satisfied == (0,)
    assert evaluation.unsatisfied == (1,)
    assert select_coding_knowledge(req, (any_of,)).selected_count == 1


def test_any_of_still_requires_all_path_constraints():
    candidate = ll102_candidate(
        applicability_cases=(FILE, "docs/extra.md", *CASES),
        applicability_mode="any-of",
    )
    req = replace(LL102_REQUEST, capability_keywords=(CASES[0],),
                  target_path_hints=(FILE,))
    failed = evaluate_applicability(req, candidate)
    assert not failed.matched
    assert failed.unsatisfied == (1, 3)
    allowed = replace(req, target_path_hints=(FILE, "docs/extra.md"))
    assert evaluate_applicability(allowed, candidate).matched is True


def test_any_of_never_bypasses_verified_definition_mismatch():
    candidate = structural_candidate(
        (DEF_CASE, POSITIVE_CASE, "inspect delivery receipts"),
        applicability_mode="any-of",
    )
    req = structural_request(findings=(_finding(name="different_function"),))
    failed = evaluate_applicability(req, candidate)
    assert failed.matched is False
    assert failed.reason_codes == ("applicability-conditions-unsatisfied",)
    assert 0 in failed.unsatisfied
    assert select_coding_knowledge(req, (candidate,)).selected_count == 0
    permitted = structural_request(findings=(_finding(),))
    assert evaluate_applicability(permitted, candidate).matched is True


def test_explicit_any_of_cannot_create_positive_evidence_from_definition_or_file():
    candidate = structural_candidate((DEF_CASE, FILE), applicability_mode="any-of")
    req = structural_request(findings=(_finding(),), target_path_hints=(FILE,))
    assert evaluate_applicability(req, candidate).reason_codes == (
        "applicability-positive-case-missing",
    )


def test_any_of_still_obeys_strict_exclusion_and_contradiction():
    excluded = ll102_candidate(
        applicability_cases=(*CASES, "Never apply to prototype pipeline"),
        applicability_mode="any-of",
    )
    req = replace(LL102_REQUEST, capability_keywords=(CASES[0], "prototype pipeline"))
    assert evaluate_applicability(req, excluded).reason_codes == (
        "applicability-exclusion-fired",)
    contradicted = ll102_candidate(
        applicability_cases=CASES, applicability_mode="any-of",
        avoid_when=("Never inspect delivery receipts.",),
    )
    req = replace(LL102_REQUEST, capability_keywords=CASES)
    assert evaluate_applicability(req, contradicted).reason_codes == (
        "applicability-contradicted-guidance",)


def test_mode_rejects_unknown_and_empty_direct_input():
    with pytest.raises(ValueError, match="requires cases"):
        ll102_candidate(applicability_cases=(), applicability_mode="any-of")
    with pytest.raises(ValueError, match="must be all-of or any-of"):
        ll102_candidate(applicability_mode="xor")


@pytest.mark.parametrize("text", [
    "@applicability any-of",
    "@applicability xor\nreview durable artifact",
    "@APPLICABILITY ANY-OF\nreview durable artifact",
    "@applicability any-of; review durable artifact",
    "review durable artifact\n@applicability any-of",
])
def test_malformed_or_misplaced_directive_refused(text):
    record = ll102_row(cases=text)
    assert normalize_lesson_row(record) == LessonActivationSkip(
        "LL-102", "invalid-supporting-cases")


def test_notions_authored_mode_survives_normalization_with_legacy_shape():
    source = ll102_row(cases="@applicability any-of\n" + ";".join(CASES))
    normalized = normalize_lesson_row(source)
    assert normalized.applicability_cases == CASES
    assert normalized.applicability_mode == "any-of"
    assert normalize_lesson_row(ll102_row()).applicability_mode is None


def test_mode_serialized_only_when_explicit():
    req = replace(LL102_REQUEST, capability_keywords=CASES)
    selected = select_coding_knowledge(req, (
        ll102_candidate(applicability_cases=CASES, applicability_mode="any-of"),))
    assert selected.selected[0].to_dict()["applicability_mode"] == "any-of"
    legacy = select_coding_knowledge(req, (
        ll102_candidate(applicability_cases=CASES),))
    assert "applicability_mode" not in legacy.selected[0].to_dict()


def test_native_packet_binds_mode_into_preview_and_packet_digests():
    record = lesson(applicability_cases=CASES, applicability_mode="any-of")
    any_packet = packet((record,))
    other = replace(record, applicability_mode="all-of")
    all_packet = packet((other,))
    assert any_packet.packet_id != all_packet.packet_id
    assert any_packet.candidates[0].preview_digest != all_packet.candidates[0].preview_digest
    assert any_packet.to_dict()["candidates"][0]["applicability_mode"] == "any-of"
    assert "applicability_mode" not in packet((replace(record, applicability_mode=None),)).to_dict()["candidates"][0]
    with pytest.raises(AgentLessonProtocolError):
        submit(any_packet, (other,), reply(any_packet, {"LL-10"}))


def test_new_mode_does_not_overrule_stale_provenance_or_tie():
    from agent_memory_context_manager.coding_knowledge_selection import KnowledgeCurrentness
    req = replace(LL102_REQUEST, capability_keywords=CASES)
    candidate = ll102_candidate(applicability_cases=CASES, applicability_mode="any-of",
                                currentness=KnowledgeCurrentness.STALE)
    assert select_coding_knowledge(req, (candidate,)).selected_count == 0
    without_provenance = replace(candidate, currentness=KnowledgeCurrentness.CURRENT,
                                 canonical_github_refs=())
    outcome = select_coding_knowledge(req, (without_provenance,))
    # A candidate can remain in the diagnostic shortlist; it must not
    # convert to SUFFICIENT without its own canonical source reference.
    assert outcome.selected_count == 1
    assert outcome.sufficiency_status.value == "insufficient"
    assert outcome.reason_codes == ("canonical-reference-missing",)
    assert outcome.authority_created is False


# LL-98 / prior #4167 QA: prove the new mode does not resurrect the
# historically rejected negated hints or assume different case wording
# cannot be satisfied by one coherent observation.
from test_ckr2_negation_hints import (
    POSITIVE as REENTRY_CASE,
    WITHHOLD as NEGATED_REENTRY_HINTS,
    SELECT as POSITIVE_REENTRY_HINTS,
    _candidate as reentry_candidate,
)


@pytest.mark.parametrize("hint", NEGATED_REENTRY_HINTS)
def test_any_of_does_not_convert_negated_hints_into_positive_evidence(hint):
    req = replace(LL102_REQUEST, capability_keywords=(hint,), known_knowledge_refs=())
    candidate = replace(
        reentry_candidate((REENTRY_CASE, "Inspect durable delivery receipts")),
        applicability_mode="any-of",
    )
    assert not evaluate_applicability(req, candidate).matched


@pytest.mark.parametrize("hint", POSITIVE_REENTRY_HINTS)
def test_any_of_keeps_genuinely_proven_positive_reentry(hint):
    req = replace(LL102_REQUEST, capability_keywords=(hint,), known_knowledge_refs=())
    candidate = replace(
        reentry_candidate((REENTRY_CASE, "Inspect durable delivery receipts")),
        applicability_mode="any-of",
    )
    assert evaluate_applicability(req, candidate).matched


def test_one_coherent_hint_can_satisfy_two_overlapping_cases_without_new_authority():
    cases = ("Review durable run evidence", "Review run evidence for durable artifacts")
    req = replace(LL102_REQUEST,
                  capability_keywords=("Review durable run evidence for artifacts",),
                  known_knowledge_refs=())
    candidate = ll102_candidate(applicability_cases=cases, applicability_mode="any-of")
    all_of = replace(candidate, applicability_mode="all-of")
    # Overlapping vocabulary can legitimately evidence both positives.
    assert evaluate_applicability(req, all_of).matched
    assert evaluate_applicability(req, candidate).matched
    assert not select_coding_knowledge(req, (candidate,)).authority_created
