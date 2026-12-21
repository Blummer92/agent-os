from dataclasses import replace

import pytest

from agent_os_execution_service.ckr6_lesson_fulfillment import (
    ApprovedCriterion,
    CriterionProof,
    LandingSubject,
    LookupEvidence,
    RequirementPlan,
    check_lesson_fulfillment,
)
from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson

CURRENT = LandingSubject("Blummer92/agent-os", (4190,), 4188, "a" * 40, "T.1")
LESSON = SelectedLesson("LL-110", "2026-12-02T13:00:00Z", "b" * 64)
CRITERIA = (ApprovedCriterion("regression", "c" * 64), ApprovedCriterion("timing", "d" * 64))
LOOKUP = LookupEvidence(CURRENT, 123, "e" * 64, (LESSON,))
PLAN = RequirementPlan(LESSON, CRITERIA)


def make_proof(lookup, lesson, criterion):
    return CriterionProof(lookup, lesson, criterion, 1, 2, 3, 4, "f" * 64)


def run(
    subject=CURRENT,
    *,
    read_lookup=lambda _: LOOKUP,
    read_requirements=lambda _: PLAN,
    verify=make_proof,
):
    return check_lesson_fulfillment(
        subject,
        read_complete_lookup=read_lookup,
        read_approved_requirements=read_requirements,
        verify_criterion=verify,
    )


def unexpected(*args):
    pytest.fail(f"unexpected adapter call: {args!r}")


def test_complete_no_match_does_not_execute_requirement_verifiers():
    result = run(
        read_lookup=lambda _: replace(LOOKUP, selected=()),
        read_requirements=unexpected,
        verify=unexpected,
    )
    assert result.passed
    assert result.reason == "verified-complete-no-match"
    assert not result.proofs


def test_every_explicit_criterion_is_verified_against_the_current_lookup():
    observed = []

    def verify(lookup, lesson, criterion):
        observed.append((lookup, lesson, criterion))
        return make_proof(lookup, lesson, criterion)

    result = run(verify=verify)
    assert result.passed
    assert observed == [(LOOKUP, LESSON, criterion) for criterion in CRITERIA]
    assert tuple(proof.criterion for proof in result.proofs) == CRITERIA


@pytest.mark.parametrize("evidence", [None, True, {"fulfilled": True}, {"delivered": True}])
def test_missing_proof_self_report_and_delivery_never_count(evidence):
    result = run(verify=lambda *_: evidence)
    assert not result.passed
    assert result.reason == "criterion-not-independently-verified"
    assert not result.proofs


def test_proof_for_one_requirement_cannot_satisfy_the_second():
    result = run(verify=lambda lookup, lesson, _: make_proof(lookup, lesson, CRITERIA[0]))
    assert not result.passed
    assert not result.proofs


@pytest.mark.parametrize("lookup", [None, {"complete": True, "selected": []}])
def test_lookup_unavailable_or_unproven_is_not_a_no_match(lookup):
    result = run(read_lookup=lambda _: lookup, read_requirements=unexpected, verify=unexpected)
    assert not result.passed
    assert result.reason == "lookup-unavailable"


@pytest.mark.parametrize("issues", [(), (4190, 4191), (True,)])
def test_missing_ambiguous_and_invalid_linkage_refuse_before_reads(issues):
    result = run(replace(CURRENT, linked_issue_numbers=issues), read_lookup=unexpected)
    assert not result.passed
    assert result.reason == "missing-or-ambiguous-issue"


def test_a_changed_head_requires_both_a_new_lookup_and_new_criterion_proofs():
    new_head = replace(CURRENT, head_sha="f" * 40)
    assert run(new_head, read_requirements=unexpected).reason == "lookup-not-current"
    result = run(
        new_head,
        read_lookup=lambda _: replace(LOOKUP, subject=new_head),
        verify=lambda _, lesson, criterion: make_proof(LOOKUP, lesson, criterion),
    )
    assert not result.passed
    assert result.reason == "criterion-not-independently-verified"
    assert run(new_head, read_lookup=lambda _: replace(LOOKUP, subject=new_head)).passed


@pytest.mark.parametrize(
    "old_lookup",
    [
        replace(LOOKUP, request_comment_id=1),
        replace(LOOKUP, result_sha256="a" * 64),
        replace(LOOKUP, subject=replace(CURRENT, task_id="T.2")),
        replace(LOOKUP, selected=(replace(LESSON, source_revision="2026-12-01T00:00:00Z"),)),
        replace(LOOKUP, selected=(replace(LESSON, guidance_sha256="a" * 64),)),
    ],
)
def test_stale_proof_bindings_do_not_pass(old_lookup):
    result = run(verify=lambda _, lesson, criterion: make_proof(old_lookup, lesson, criterion))
    assert not result.passed
    assert result.reason == "criterion-not-independently-verified"


@pytest.mark.parametrize("criteria", [(), (CRITERIA[0], CRITERIA[0])])
def test_missing_or_conflicting_requirement_plan_never_passes(criteria):
    result = run(read_requirements=lambda _: replace(PLAN, criteria=criteria), verify=unexpected)
    assert not result.passed
    assert result.reason == "invalid-requirement-plan"
