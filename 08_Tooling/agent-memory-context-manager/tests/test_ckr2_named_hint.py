"""CKR2: the named-matcher control phrase is not applicability evidence.

Synthetic lessons. "CKR6 mutation boundary" asks for its own dedicated matcher;
read as free words it satisfied any lesson phrased around a mutation or a
boundary. Withholding it may only ever remove a match.
"""
from dataclasses import replace

import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    _match_candidate,
    evaluate_applicability,
)

CASE = "Apply when validating gateway rollback across the regional boundary after a subordinate mutation"
NAMED = "CKR6 mutation boundary"
STRONG = "regional gateway rollback"


def _candidate(cases, name="gateway rollback", use_when=("Validate rollback at the gateway.",)):
    return CodingKnowledgeCandidate(
        knowledge_id="LL-SYNTHETIC",
        source_system="notion-lessons-learned",
        source_revision="2026-12-01T00:00:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT,
        name=name,
        ecosystem="agent-os",
        library_name=None,
        capability_kind="quality-assurance",
        use_when=use_when,
        applicability_cases=cases,
    )


def _request(*hints):
    return CodingKnowledgeRequest(
        task_reference="synthetic task",
        ecosystem_hints=("agent-os",),
        capability_keywords=hints,
        specialized_knowledge_required=True,
    )


@pytest.mark.parametrize("hint", [NAMED, "  ckr6 MUTATION boundary "])
def test_named_matcher_phrase_is_not_applicability_evidence(hint):
    assert evaluate_applicability(_request(hint), _candidate((CASE,))).matched is False


def test_named_phrase_does_not_hide_evidence_from_other_hints():
    assert evaluate_applicability(_request(NAMED, STRONG), _candidate((CASE,))).matched is True


def test_same_words_in_a_descriptive_hint_still_count():
    hint = "gateway mutation boundary defect"
    assert evaluate_applicability(_request(hint), _candidate((CASE,))).matched is True


def test_named_phrase_can_still_fire_an_exclusion():
    cases = ("Apply when validating gateway rollback across the regional edge",
             "Do not apply to a CKR6 mutation boundary review")
    evaluation = evaluate_applicability(_request(NAMED, STRONG), _candidate(cases))
    assert evaluation.reason_codes == ("applicability-exclusion-fired",)


def test_named_matcher_itself_is_unchanged():
    candidate = _candidate((), name="CKR6 mutation boundary gate", use_when=("Check the CKR6 mutation gate.",))
    assert _match_candidate(_request(NAMED), candidate) == (2, ("verified-ckr6-mutation-context-match",))


def test_internal_spacing_does_not_change_the_named_phrase_trace():
    candidate = _candidate((CASE,))
    plain = evaluate_applicability(_request(NAMED), candidate)
    spaced = evaluate_applicability(_request("CKR6   mutation   boundary"), candidate)
    assert plain == spaced


def test_named_phrase_still_counts_towards_padding_specificity():
    """Withholding it as evidence must never let another lesson start matching."""
    candidate = _candidate(("Apply when validating gateway rollback across the regional edge",))
    padding = "alpha bravo charlie delta echo foxtrot golf hotel"
    assert evaluate_applicability(_request(STRONG, padding), candidate).matched is True
    assert evaluate_applicability(_request(NAMED, STRONG, padding), candidate).matched is False


def test_named_phrase_in_an_approved_criterion_group_never_adds_a_match():
    candidate = _candidate(("Apply when validating gateway rollback across the regional edge",))
    group = (NAMED, "gateway rollback alpha bravo charlie delta echo foxtrot golf hotel india")
    request = CodingKnowledgeRequest(
        task_reference="synthetic task",
        ecosystem_hints=("agent-os",),
        capability_keywords=group,
        approved_criterion_groups=(group,),
        specialized_knowledge_required=True,
    )
    assert evaluate_applicability(request, candidate).matched is False


def test_replacing_named_tokens_cannot_grow_the_specificity_credit():
    """Two cases that both leaned on the named phrase must not earn more by losing it."""
    # On the base the phrase wins both ties, so the two cases share one pair of
    # words. Their next-best hints are different pairs and would add up to more.
    cases = (
        "Apply when checking the mutation boundary of an account audit",
        "Apply when checking the mutation boundary of an agent billing",
    )
    padding = "alpha bravo charlie delta echo foxtrot golf"
    request = _request(NAMED, "account audit", "agent billing", padding)
    assert evaluate_applicability(request, _candidate(cases)).matched is False


def test_named_phrase_criterion_path_credits_no_more_words_than_the_base():
    """The approved-criterion fallback measures its words the way the base does."""
    hints = (
        "lima hotel golf kilo juliet echo bravo india",
        "ckr6 mutation",
        "  ckr6 MUTATION boundary ",
        "account audit foxtrot alpha delta lima",
        "audit agent",
    )
    cases = (
        "Apply when billing account boundary audit rollback agent mutation",
        "Apply when agent gateway mutation ckr6",
    )
    request = CodingKnowledgeRequest(
        task_reference="synthetic task",
        ecosystem_hints=("agent-os",),
        capability_keywords=hints,
        approved_criterion_groups=(hints[:4], hints[4:]),
        specialized_knowledge_required=True,
    )
    assert evaluate_applicability(request, _candidate(cases)).matched is False


@pytest.mark.parametrize("split", [False, True])
def test_named_hint_preserves_group_offsets_and_exact_evidence(split):
    padding = "lima hotel golf kilo juliet echo bravo india alpha delta foxtrot charlie"
    gateway, account = "gateway rollback", "account audit"
    groups = ((NAMED, gateway), (account,)) if split else ((NAMED,), (gateway, account))
    request = replace(
        _request(padding, NAMED, gateway, account),
        approved_criterion_groups=groups,
    )
    candidate = _candidate((
        "Apply when gateway rollback",
        "Apply when account audit mutation boundary",
    ))
    result = evaluate_applicability(request, candidate)
    expected = () if split else ((0, ("gateway", "rollback")), (1, ("account", "audit")))
    assert result.matched is (not split)
    assert result.evidence == expected


def test_named_dispatch_does_not_override_applicability_veto():
    candidate = _candidate(
        ("Apply when gateway rollback", "Do not apply to CKR6 mutation boundary"),
        name="CKR6 mutation gate",
    )
    assert _match_candidate(_request(NAMED, STRONG), candidate) == (
        0, ("applicability-exclusion-fired",),
    )


@pytest.mark.parametrize("hints, positive", [
    (("CKR6   mutation boundary",), False),
    (("CKR6 mutation-boundary",), True),
    (("ckr6", "mutation", "boundary"), False),
])
def test_named_hint_spelling_contract(hints, positive):
    request = _request(*hints)
    assert evaluate_applicability(request, _candidate((CASE,))).matched is positive
    assert _match_candidate(request, _candidate((), name="CKR6 mutation gate")) == (0, ())


def test_specificity_accepts_equality_and_rejects_extra_padding():
    request = _request(
        NAMED, "gateway rollback", "account audit",
        "alpha bravo charlie delta echo foxtrot golf hotel india",
    )
    candidate = _candidate(("Apply when gateway rollback", "Apply when account audit"))
    result = evaluate_applicability(request, candidate)
    assert result.matched and len(result.evidence) == 2
    padded = replace(request, capability_keywords=(*request.capability_keywords, "november"))
    assert evaluate_applicability(padded, candidate).matched is False


def test_positive_applicability_explanation_preserves_satisfied_and_no_veto_slots():
    """Kill historical survivors mutmut_2 and mutmut_28 (reason slots)."""
    result = evaluate_applicability(
        _request(STRONG), _candidate(("Apply when gateway rollback",)),
    )
    assert result.matched
    assert result.explanation == (
        "applicability: satisfied=[0] unsatisfied=[-] exclusions=[-] "
        "contradicted=[-] abstained=[-]"
    )


def test_explicit_revision_request_without_source_owned_evidence_returns_no_match():
    """Kill historical _match_candidate mutmut_1 (fallback=None)."""
    request = _request("exact-head evidence", "lesson preflight")
    candidate = _candidate((), name="Unrelated test case")
    assert _match_candidate(request, candidate) == (0, ())


def test_matched_positive_case_is_forwarded_to_exact_trace_and_task_cases():
    """Kill historical _match_candidate mutmut_23 (inverted positive filter)."""
    trace = []
    matched_cases = []
    result = _match_candidate(
        _request(STRONG),
        _candidate(("Apply when gateway rollback",)),
        applicability_trace=trace,
        matched_task_cases=matched_cases,
    )
    assert result == (2, ("applicability-evidence-text-match",))
    assert trace == [(0, ("gateway", "rollback"))]
    assert matched_cases == [("gateway", "rollback")]
