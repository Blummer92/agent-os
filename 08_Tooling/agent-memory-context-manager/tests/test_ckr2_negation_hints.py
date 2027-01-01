"""Scenario QA rounds 2-3, finding C/K: negated hints must not select.

A hint that negates a lesson's condition ("no failed repair attempt
exists") previously evidenced it by bag-of-tokens overlap. These tests
pin the QA hint battery verbatim against LL-51-shaped cases, in both
the positive-only shape and the positive+exclusion shape. The exclusion
shape previously vetoed every genuine failed repair because it shared
tokens with the positive case. Round 3 adds contractions, hyphen /
colon / dash / list negation scope, quote styles, more negation words,
and specificity-guard padding/splitting.
"""
import pytest

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    evaluate_applicability,
)

POSITIVE = "Apply after a failed repair attempt when CKR6 lesson re-entry is required"
EXCLUSION = "Do not apply to first triage before any repair attempt has failed"


def _candidate(cases):
    return CodingKnowledgeCandidate(
        knowledge_id="LL-51",
        source_system="notion-lessons-learned",
        source_revision="2026-11-30T03:24:00.000Z",
        currentness=KnowledgeCurrentness.CURRENT,
        name="failed repair re-entry",
        ecosystem="agent-os",
        library_name=None,
        capability_kind="quality-assurance",
        use_when=("Re-enter CKR6 after a failed repair attempt.",),
        applicability_cases=cases,
    )


def _evaluation(hints, cases, **request_options):
    if isinstance(hints, str):
        hints = (hints,)
    request = CodingKnowledgeRequest(
        task_reference="scheduler repair",
        capability_keywords=hints,
        specialized_knowledge_required=True,
        **request_options,
    )
    return evaluate_applicability(request, _candidate(cases))


def _matched(hint, cases):
    return _evaluation(hint, cases).matched


SHAPES = [(POSITIVE,), (POSITIVE, EXCLUSION)]

WITHHOLD = [
    "no failed repair attempt exists and CKR6 re-entry is not required",
    "without a prior failed attempt",
    "there was never a failed repair attempt",
    "repair attempt did not fail; CKR6 re-entry unnecessary",
    "first triage before any repair attempt has failed",
    "initial diagnosis: no failed repair attempt exists",
    '"Do not mutate before retry-specific CKR6 re-entry."',
    f'"{POSITIVE}"',
    "re-entry is not required",
    "triage failing test, repair hypothesis not yet formed",
]

SELECT = [
    "failed repair attempt requires CKR6 lesson re-entry",
    "A failed repair attempt still leaves the scheduler test red and requires CKR6 re-entry.",
    "retry after the repair attempt failed, CKR6 re-entry required",
    # Double negation asserts the condition.
    "it is not true that no failed repair attempt exists; CKR6 re-entry is required",
]


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", WITHHOLD)
def test_negated_hint_withholds(cases, hint):
    assert _matched(hint, cases) is False


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", SELECT)
def test_genuine_hint_selects(cases, hint):
    assert _matched(hint, cases) is True


def test_stuffed_hint_evidences_nothing():
    # K1: a hint stuffed with many lessons' vocabulary shares only an
    # incidental fraction with this case and must not evidence it.
    stuffed = " ".join(
        f"topic{index} workflow{index} export{index} schema{index}"
        for index in range(10)
    ) + " failed repair attempt"
    assert _matched(stuffed, (POSITIVE,)) is False


# --- Round 3: contractions, scope, quotes, negation vocabulary ---

ROUND3_WITHHOLD = [
    # Contractions: "n't" is a negation, in every apostrophe style.
    "the repair attempt didn't fail and CKR6 re-entry is required",
    "the repair attempt isn’t a failed repair attempt, CKR6 re-entry required",
    "the repair attempt doesnʼt fail, CKR6 re-entry required",
    "the repair attempt hasn't failed, CKR6 re-entry required",
    "it wasn't a failed repair attempt, CKR6 re-entry required",
    # Hyphens split tokens, not clauses: scope survives "re-entry".
    "No CKR6 re-entry required after a failed repair attempt",
    "not-yet-failed repair attempt, CKR6 re-entry required",
    "non-failed repair attempt, CKR6 re-entry required",
    "neither a failed repair attempt nor CKR6 re-entry occurred",
    "no failed repair attempt nor CKR6 re-entry occurred",
    # Colon / em-dash / comma-list do not end negation scope.
    "Not required: CKR6 re-entry after a failed repair attempt",
    "no — failed repair attempt — exists, CKR6 re-entry required",
    "no failed repair attempt, retry, or CKR6 re-entry occurred",
    # Coordinated negations do not cancel each other.
    "no failed repair attempt and no CKR6 re-entry required",
    "failed repair attempt exists, CKR6 re-entry is not required",
    # A quoted single-word negator is still a negator.
    '"no" failed repair attempt exists and CKR6 re-entry is required',
    "'no' failed repair attempt exists and CKR6 re-entry is required",
    # Negation vocabulary beyond no/not/never.
    "nothing failed, CKR6 re-entry required",
    "zero failed repair attempts, CKR6 re-entry required",
    "failed repair attempt: absent, CKR6 re-entry required",
    "the repair attempt cannot have failed, CKR6 re-entry required",
    "lacks any failed repair attempt, CKR6 re-entry required",
    "the repair attempt succeeded, CKR6 re-entry required",
    "CKR6 re-entry unnecessary after a failed repair attempt",
]

# Quoting the positive case text is not asserting it, in any quote
# style, including an unbalanced opening quote.
ROUND3_QUOTED_POSITIVE = [
    f"'{POSITIVE}'",
    f"`{POSITIVE}`",
    f"«{POSITIVE}»",
    f"»{POSITIVE}«",
    f"„{POSITIVE}“",
    f"‚{POSITIVE}‘",
    f"‘{POSITIVE}’",
    f'"{POSITIVE}',
    f"'{POSITIVE}",
    f"“{POSITIVE}",
]

# Genuine positive clauses after a negated one still select: contrast
# and sequence separators end negation scope, and correlative
# "not only ... but also" is not a negation.
ROUND3_SELECT = [
    "first attempt did not fail, second repair attempt failed",
    "the first attempt did not fail while the second repair attempt failed",
    "not only did the repair attempt fail, but CKR6 re-entry is required",
    "not only a failed repair attempt but also a red scheduler test",
]


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", ROUND3_WITHHOLD + ROUND3_QUOTED_POSITIVE)
def test_round3_negated_hint_withholds(cases, hint):
    assert _matched(hint, cases) is False


@pytest.mark.parametrize("cases", SHAPES)
@pytest.mark.parametrize("hint", ROUND3_SELECT)
def test_round3_genuine_hint_selects(cases, hint):
    assert _matched(hint, cases) is True


# --- Round 3: specificity guard padding and splitting ---

def _padding(count):
    return " ".join(f"zq{index:02d}word" for index in range(count))


def test_padded_hint_cannot_suppress_exclusion_veto():
    # The exclusion hint is padded to 26 tokens; the veto must still
    # fire (exclusion evidence is exempt from the specificity guard).
    cases = (POSITIVE, "Do not apply when the scheduler canary lane is quarantined")
    hints = (
        "failed repair attempt, CKR6 re-entry required",
        f"scheduler canary lane is quarantined {_padding(22)}",
    )
    evaluation = _evaluation(hints, cases)
    assert evaluation.matched is False
    assert evaluation.reason_codes == ("applicability-exclusion-fired",)


def test_long_hint_with_incidental_overlap_withholds():
    # 24 tokens, only 2 shared with the case (8%): incidental.
    hint = f"failed repair {_padding(22)}"
    assert _matched(hint, (POSITIVE,)) is False


def test_stuffed_hint_at_twenty_percent_withholds():
    # 25 tokens, 5 shared (20%, e.g. five lessons x five tokens).
    hint = f"failed repair attempt ckr6 re-entry {_padding(20)}"
    assert _matched(hint, (POSITIVE,)) is False


def test_split_stuffed_hints_withhold():
    # Splitting the stuffed hint into five small hints, one per
    # lesson, does not evade the guard: this lesson covers only
    # 5 of the request's 25 aggregate hint tokens.
    hints = ("failed repair attempt ckr6 re-entry",) + tuple(
        " ".join(f"zq{hint_index}{word_index}word" for word_index in range(5))
        for hint_index in range(4)
    )
    assert _matched(hints, (POSITIVE,)) is False


def test_long_genuine_hint_still_selects():
    # 13 tokens, 6 shared with the case: above the guard's fraction.
    hint = f"failed repair attempt ckr6 re-entry required {_padding(7)}"
    assert _matched(hint, (POSITIVE,)) is True


def test_multi_case_specificity_uses_combined_coherent_evidence():
    cases = (
        "Review pagination cursors for catalog reads",
        "Check snapshot quarantine retention",
    )
    hints = (
        "Review pagination cursors",
        "Check quarantine retention",
        "Document dashboard typography, deployment intervals, notifications, workspace profiles",
    )
    assert _matched(hints, cases)
    assert not _matched(hints, (cases[0],))
    assert not _matched((hints[0], "quarantine", "retention", hints[2]), cases)


@pytest.mark.parametrize("prefix", ["Exclude", "Skip", "Forbidden:", "Out of scope:"])
def test_explicit_scope_exclusion_cannot_supply_positive_tokens(prefix):
    case = "Review snapshot quarantine retention"
    assert _matched("Review snapshot quarantine retention", (case,))
    assert not _matched(f"{prefix} snapshot quarantine retention", (case,))


def test_successful_outcome_can_supply_positive_evidence_for_nonfailure_case():
    case = "Review snapshot quarantine retention"
    assert _matched("Successful snapshot quarantine retention", (case,))


def test_only_assertion_after_negated_clause_can_veto():
    cases = (
        "Review native host mission continuation",
        "Do not apply to repository-side metadata",
    )
    matched = "Review native host mission continuation"
    assert _matched((matched, "No repository-side metadata"), cases)
    result = _evaluation((matched, "No live run, only repository-side metadata"), cases)
    assert not result.matched
    assert result.exclusions_fired == (1,)


def test_approved_criteria_assess_each_coherent_scope_without_disabling_veto():
    cases = ("Review pagination cursors", "Verify quarantine retention")
    relevant = ("pagination cursors", "quarantine retention")
    unrelated = (
        "dashboard navigation keyboard shortcuts publication editorial typography deployment analytics telemetry schedule",
        "notification templates onboarding profiles release calendars accessibility formatting notes",
    )
    groups = (relevant, unrelated)
    hints = relevant + unrelated
    assert not _evaluation(hints, cases).matched
    assert _evaluation(hints, cases, approved_criterion_groups=groups).matched
    assert not _evaluation(hints, cases, approved_criterion_groups=(hints,)).matched
    assert not _evaluation(hints, cases, approved_criterion_groups=((relevant[0],), (relevant[1],), unrelated)).matched

    exclusion = "Do not apply to dashboard navigation keyboard shortcuts"
    result = _evaluation(hints, (*cases, exclusion), approved_criterion_groups=groups)
    assert not result.matched
    assert result.exclusions_fired == (2,)


def test_approved_criteria_must_match_the_request_hints():
    with pytest.raises(ValueError, match="approved criterion groups"):
        _evaluation(("pagination cursors",), ("Review pagination cursors",),
                    approved_criterion_groups=(("quarantine retention",),))


@pytest.mark.parametrize("excluded_topic", [
    "skipped integration suites in documentation builds",
    "excluded vendored directories",
    "forbidden cross-origin redirects",
    "out of scope vendored directories",
])
def test_scope_words_never_disarm_a_lesson_exclusion(excluded_topic):
    """A veto must fire on the lesson's own words, including scope words."""
    positive = "provider retry budget exhausted"
    cases = (f"Applies when a {positive}.", f"Does not apply to {excluded_topic}.")
    assert _matched(positive, cases)
    result = _evaluation((positive, excluded_topic), cases)
    assert not result.matched
    assert result.exclusions_fired == (1,)


@pytest.mark.parametrize("symptom", [
    "GitHub artifact download returns 403 forbidden",
    "GitHub artifact download returns 403, forbidden",
    "pytest skip markers hide regression coverage",
    "coverage exclude globs drop production modules",
    "skipped integration suites hide regression coverage",
])
def test_scope_words_inside_a_symptom_remain_positive_evidence(symptom):
    assert _matched(symptom, (f"Applies when {symptom}.",))


@pytest.mark.parametrize("hint", [
    "Exclude snapshot quarantine retention",
    "- skip snapshot quarantine retention",
    "* Forbidden: snapshot quarantine retention",
    "Repair pagination, skip snapshot quarantine retention",
    "Excluded: snapshot quarantine retention",
    "Skipped : snapshot quarantine retention",
    "Repair pagination; forbidden: snapshot quarantine retention",
])
def test_leading_scope_directives_still_withhold_positive_evidence(hint):
    assert not _matched(hint, ("Review snapshot quarantine retention",))


def test_a_scope_label_withholds_only_its_own_clause():
    assert _matched("Forbidden: provider writes; review snapshot quarantine retention",
                    ("Review snapshot quarantine retention",))


# --- QA retest F42/F43/F44 (head f22ca68e) ---

LL146_CASES = (
    "Apply when admission reports success but the hosted writer coding "
    "job is skipped silently and the coder never executes, so no worker "
    "patch is produced",
    "Do not apply to read-only receipt review",
)


def _ll146(hint):
    candidate = CodingKnowledgeCandidate(
        knowledge_id="LL-146", source_system="notion-lessons-learned",
        source_revision="2026-12-31T00:00:00Z",
        currentness=KnowledgeCurrentness.CURRENT,
        name="Admission success is not execution",
        ecosystem="Governance", library_name=None,
        capability_kind="Deployment lesson",
        use_when=("After admission, verify the downstream execution job "
                  "exists and produces a worker receipt.",),
        avoid_when=("A green admission receipt never proves coding "
                    "happened.",),
        applicability_cases=LL146_CASES)
    request = CodingKnowledgeRequest(
        task_reference="x", capability_keywords=(hint,),
        specialized_knowledge_required=True)
    return evaluate_applicability(request, candidate)


@pytest.mark.parametrize("hint", [
    "confirm the hosted writer really ran its coding job in GitHub Actions instead of only passing the gate",
    "hosted writer execution evidence missing after claim reservation",
    "make sure the coder really started after admission",
    "the workflow says success but the self-hosted runner job was skipped",
    "hosted writer coding job execution",
    "admission admitted green check skipped",
    # F44: negated failure reports are positive evidence.
    "hosted writer coding job never ran",
    "the coding job did not run after admission",
    "admission was green but the coding job never ran",
    "the hosted writer worker did not execute",
    "no coder execution happened after admission",
    "coding job was skipped silently after admission",
    "check that the coding job has not been skipped",
])
def test_f42_f44_ll146_sentence_selects(hint):
    assert _ll146(hint).matched is True


@pytest.mark.parametrize("hint", [
    # F42: the unrelated cleanup that selected LL-146 live.
    "clean up a skipped unit test and check it passes",
    "background job that emails a green status check",
    "bump the pinned checkout version in GitHub Actions",
    "fix spelling in the README glossary",
    # Exclusions are not weakened by the negated-failure rule.
    "look at the hosted writer admission receipt only",
    "read-only audit of the hosted writer execution log",
    "Skip the hosted writer coding job execution",
])
def test_f42_ll146_sentence_withholds(hint):
    assert _ll146(hint).matched is False


def test_f43_ll25_checkout_bump_withholds_registry_selects():
    for cases in (
        # Live LL-25 wording and the repaired catalog wording both hold.
        "Apply when a package or module registry change requires a version bump under version policy",
        "Apply when an Agent OS package registry or module registry entry changes and its registered version must increase under registry policy",
    ):
        candidate = CodingKnowledgeCandidate(
            knowledge_id="LL-25", source_system="notion-lessons-learned",
            source_revision="2026-12-31T00:00:00Z",
            currentness=KnowledgeCurrentness.CURRENT, name="registry version",
            ecosystem="Governance", library_name=None,
            capability_kind="Deployment lesson",
            applicability_cases=(
                cases,
                "Do not apply to an additive change where the version "
                "deliberately stays unchanged"))
        def matched(hint):
            request = CodingKnowledgeRequest(
                task_reference="x", capability_keywords=(hint,),
                specialized_knowledge_required=True)
            return evaluate_applicability(request, candidate).matched
        assert matched(
            "bump the pinned checkout version in GitHub Actions") is False
        assert matched("package registry entry version must increase") is True



@pytest.mark.parametrize("case,unrelated,applicable", [
    (
        "Apply when optical sensor readings drift during repeated calibration",
        "Refresh typography in the optical sensor quickstart",
        "Calibrate again after optical sensor readings drift",
    ),
    (
        "Apply when a shipment bin label carries the previous warehouse location",
        "Change the shipment bin icon in the product glossary",
        "Replace the shipment bin label with the current warehouse location",
    ),
    (
        "Apply when GitHub Actions cannot bind a provider receipt to the current task",
        "Tidy the GitHub Actions heading in the README",
        "GitHub Actions returned a provider receipt for a different task",
    ),
])
def test_one_adjacent_phrase_does_not_establish_a_longer_condition(
        case, unrelated, applicable):
    assert not _matched(unrelated, (case,))
    assert _matched(applicable, (case,))


def test_source_owned_corroboration_is_required_in_the_same_hint():
    from dataclasses import replace

    case = "Apply when optical sensor readings drift during repeated calibration"
    candidate = replace(_candidate((case,)),
                        name="Telemetry brownout",
                        use_when=("Check for a brownout before replacing hardware.",))

    def matches(*hints):
        return evaluate_applicability(
            CodingKnowledgeRequest(task_reference="diagnosis", capability_keywords=hints,
                                   specialized_knowledge_required=True),
            candidate,
        ).matched

    assert not matches("optical sensor glossary refresh", "brownout")
    assert matches("Optical sensor failed during a brownout")
