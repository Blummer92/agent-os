"""Issue #4375: distinguish mechanism relevance from generic task vocabulary.

Synthetic, pure CKR2 fixtures. No private lesson text, Notion access or
provider invocation. This PR also changes the production CKR2 selector;
the independent #4026/#4054 applicability review remains a separate gate.
"""

from dataclasses import replace
from unittest.mock import patch

import pytest
from agent_memory_context_manager import coding_knowledge_selection as selection_module

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeCandidate,
    CodingKnowledgeRequest,
    KnowledgeCurrentness,
    SufficiencyStatus,
    select_coding_knowledge,
    evaluate_applicability,
    _strongest_case_evidence,
    _match_candidate,
)
from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus
from agent_memory_context_manager.lesson_retrieval_orchestrator import orchestrate_lesson_retrieval
from test_lesson_retrieval_orchestrator import _lesson_row, _title




def _synthetic_lesson(knowledge_id: str, documented_case: str) -> CodingKnowledgeCandidate:
    """Adapt the existing negation-hint candidate, preserving #4375 provenance."""
    from test_ckr2_negation_hints import _candidate as existing_candidate

    return replace(
        existing_candidate((documented_case,)),
        knowledge_id=knowledge_id,
        source_system="synthetic-fixture",
        source_revision="fixture-revision-1",
        currentness=KnowledgeCurrentness.CURRENT,
        name=knowledge_id,
        ecosystem="agent-os",
        library_name=None,
        capability_kind="historical-review",
        keywords=(),
        use_when=("Review the documented mechanism before changing code.",),
        avoid_when=(),
        canonical_github_refs=("https://github.com/Blummer92/agent-os/issues/4375",),
    )


def _relevance_request() -> CodingKnowledgeRequest:
    """Reuse the same bounded task identity in direct and full-path tests."""
    return CodingKnowledgeRequest(
        task_reference="#4375 canonical CKR2 lesson relevance regression",
        ecosystem_hints=("agent-os",),
        language_hints=("python",),
        capability_keywords=("canonical selector lesson applicability", "exact head"),
        specialized_knowledge_required=True,
    )


def test_4375_specific_applicability_qualifies_but_generic_exact_head_does_not():
    """A generic workflow phrase must not establish lesson/task materiality.

    The task contains "exact head" incidentally; its requested code change
    concerns the canonical CKR2 lesson selector and relevance evidence.
    Both candidate records are valid/current and have a source reference,
    so the contrast isolates applicability rather than provenance or age.
    """
    request = _relevance_request()
    task_specific = _synthetic_lesson(
        "fixture-selector-applicability",
        "canonical selector lesson applicability",
    )
    generic_only = _synthetic_lesson(
        "fixture-unrelated-pr-audit",
        "exact head",
    )

    positive = select_coding_knowledge(request, (task_specific,))
    assert positive.sufficiency_status is SufficiencyStatus.SUFFICIENT
    assert positive.knowledge_refs == ("fixture-selector-applicability",)
    assert positive.selected[0].reason_codes == ("applicability-evidence-text-match",)

    # A source-owned specific mechanism is still selected; the F2 generic
    # negative below is refused by the option-B generic-process scaffold.
    assert positive.selected[0].candidate.knowledge_id == "fixture-selector-applicability"


def test_4375_generic_exact_head_is_not_independently_applicable():
    """Generic process vocabulary alone is not applicability (option B)."""
    request = _relevance_request()
    generic_only = _synthetic_lesson("fixture-unrelated-pr-audit", "exact head")
    task_specific = _synthetic_lesson(
        "fixture-selector-applicability", "canonical selector lesson applicability"
    )
    negative = select_coding_knowledge(request, (generic_only,))
    assert negative.sufficiency_status is SufficiencyStatus.INSUFFICIENT
    assert negative.selected == ()
    assert negative.reason_codes == ("no-relevant-candidate",)
    together = select_coding_knowledge(request, (task_specific, generic_only))
    assert together.knowledge_refs == ("fixture-selector-applicability",)


def _synthetic_provider_row(number: int, applicability: str) -> dict:
    """Reuse the existing Notion-shaped test row at the injected read seam."""
    row = _lesson_row(f"LL-{number}")
    row["properties"]["Lesson Learned"] = _title(f"Synthetic mechanism {number}")
    row["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [{"type": "text", "text": {"content": applicability}}],
    }
    return row


def test_4375_complete_retrieval_must_not_promote_single_generic_case():
    """One complete CKR11 snapshot should not make lexical overlap sufficient.

    The separate direct-selector regression above isolates the matcher.
    This test covers the canonical orchestrator and its generic-tie
    abstention, without inventing Notion reads or bypassing the source row
    normalization. It uses a complete one-page injected read executor.
    """
    request = _relevance_request()

    def assessed(case: str, number: int):
        row = _synthetic_provider_row(number, case)
        reads = []
        def read(query):
            reads.append(query)
            return {"results": [row], "has_more": False, "next_cursor": None}

        result = orchestrate_lesson_retrieval(request, execute_read=read)
        assert len(reads) == 1
        assert result.retrieval_diagnostics["observed_rows"] == 1
        assert result.retrieval_diagnostics["normalized_rows"] == 1
        return result

    positive = assessed("canonical selector lesson applicability", 43751)
    assert positive.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert positive.selected_lesson_ids == ("LL-43751",)

    # The generic-only full-path condition is independently tested below.


def test_4375_generic_only_full_path_is_not_sufficient():
    request = _relevance_request()
    row = _synthetic_provider_row(43752, "exact head")
    result = orchestrate_lesson_retrieval(
        request,
        execute_read=lambda query: {
            "results": [row], "has_more": False, "next_cursor": None,
        },
    )
    assert result.lesson_retrieval_status is not LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ()


def test_4375_existing_two_term_single_hint_remains_selectable():
    """A single coherent task hint still qualifies its matching case."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 focused existing-mechanism check",
        capability_keywords=("bounded retry",),
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson("fixture-bounded-retry", "bounded retry")
    result = select_coding_knowledge(request, (lesson,))
    assert result.sufficiency_status is SufficiencyStatus.SUFFICIENT
    assert result.knowledge_refs == ("fixture-bounded-retry",)


def test_4375_negated_exclusion_still_vetoes_specific_positive():
    """Do not reduce the existing fail-closed exclusion boundary."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 mechanism with a barred circumstance",
        capability_keywords=(
            "canonical selector lesson applicability",
            "scheduler canary lane quarantined",
        ),
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson(
        "fixture-veto",
        "canonical selector lesson applicability",
    )
    lesson = replace(
        lesson,
        applicability_cases=(
            "canonical selector lesson applicability",
            "Do not apply when scheduler canary lane quarantined",
        ),
    )
    result = select_coding_knowledge(request, (lesson,))
    assert result.sufficiency_status is SufficiencyStatus.INSUFFICIENT
    assert result.selected == ()



@pytest.mark.parametrize(
    "case_tokens, task_signals, veto, expected",
    [
        pytest.param(
            {"alpha", "beta", "zeta"}, ({"zeta"}, {"alpha", "beta"}),
            True, ("alpha", "beta"), id="veto-prefers-longest-over-lexical",
        ),
        pytest.param(
            {"alpha", "beta", "zeta"}, ({"zeta"}, {"alpha", "beta"}),
            False, ("alpha", "beta"), id="positive-prefers-longest-over-lexical",
        ),
        pytest.param(
            {"alpha", "beta", "gamma"},
            ({"alpha", "beta", "gamma"}, {"delta", "epsilon"}),
            False, ("alpha", "beta", "gamma"),
            id="substantive-three-term-case-is-not-generic",
        ),
        pytest.param(
            {"exact", "head"},
            ({"exact", "head", "alpha", "beta", "gamma"},),
            False, ("exact", "head"),
            id="single-hint-is-not-multi-hint-refusal",
        ),
        pytest.param(
            {"exact", "head"},
            ({"exact", "head"}, {"selector", "guidance", "evaluation"}),
            False, ("exact", "head"),
            id="unrelated-hint-does-not-invalidate-case",
        ),
        pytest.param(
            {"alpha", "beta", "gamma", "delta"},
            ({"alpha", "beta"}, {f"extra{i}" for i in range(10)}),
            False, ("alpha", "beta"),
            id="twelve-token-boundary-allows-weak-match",
        ),
        pytest.param(
            {"alpha", "beta", "gamma", "delta"},
            ({"alpha", "beta"}, {f"extra{i}" for i in range(11)}),
            False, (), id="thirteen-token-boundary-refuses-weak-match",
        ),
        pytest.param(
            {"alpha", "beta", "gamma", "delta"},
            ({"alpha", "beta", "gamma", "delta"}, {f"extra{i}" for i in range(12)}),
            False, ("alpha", "beta", "delta", "gamma"),
            id="exact-quarter-coverage-is-sufficient",
        ),
        pytest.param(
            {"alpha", "beta"}, (), False, (),
            id="no-task-signals-stays-empty",
        ),
    ],
)
def test_4375_match_strength_and_specificity_boundaries(
    case_tokens, task_signals, veto, expected,
):
    """Keep coherent overlap separate from request-wide specificity and vetoes.

    The primitive selects one strongest case match. Only the complete
    applicability evaluator applies the 12-token / 25% rule and exclusions.
    """
    selected = _strongest_case_evidence(
        frozenset(case_tokens),
        tuple(frozenset(signal) for signal in task_signals),
    )
    # The 13-token case has genuine two-token overlap, but is insufficient
    # when the full request is assessed. Do not make the primitive abstain.
    raw_expected = ("alpha", "beta") if task_signals and not expected else expected
    assert selected == raw_expected

    if case_tokens == {"alpha", "beta", "gamma", "delta"}:
        request = CodingKnowledgeRequest(
            task_reference="#4375 request-wide specificity regression",
            capability_keywords=tuple(" ".join(sorted(tokens)) for tokens in task_signals),
            specialized_knowledge_required=True,
        )
        lesson = _synthetic_lesson(
            "fixture-request-wide-specificity", "alpha beta gamma delta",
        )
        assert evaluate_applicability(request, lesson).matched is bool(expected)

    if veto:
        request = CodingKnowledgeRequest(
            task_reference="#4375 exclusions override positive matches",
            capability_keywords=("alpha beta zeta",),
            specialized_knowledge_required=True,
        )
        lesson = replace(
            _synthetic_lesson("fixture-exclusion", "alpha beta zeta"),
            applicability_cases=(
                "alpha beta zeta", "Do not apply when alpha beta zeta",
            ),
        )
        verdict = evaluate_applicability(request, lesson)
        assert not verdict.matched
        assert verdict.exclusions_fired


def test_4375_direct_match_candidate_evidence_sinks():
    """The CKR2 selector must preserve source-owned structured evidence.

    The two optional consumers are independently allowed; neither can
    silently suppress the other's record of satisfied applicability.
    """
    request = CodingKnowledgeRequest(
        task_reference="#4375 canonical applicability evidence",
        capability_keywords=("canonical selector lesson applicability",),
        specialized_knowledge_required=True,
    )
    candidate = _synthetic_lesson(
        "fixture-evidence",
        "canonical selector lesson applicability",
    )
    trace, matched = [], []
    score, reason = _match_candidate(
        request, candidate,
        applicability_trace=trace,
        matched_task_cases=matched,
    )
    assert score == 2
    assert reason == ("applicability-evidence-text-match",)
    assert trace and trace[0][0] == 0
    assert tuple(trace[0][1]) == tuple(sorted(trace[0][1]))
    assert len(trace[0][1]) >= 2
    assert matched == [trace[0][1]]

    trace_alone = []
    score_trace, reasons_trace = _match_candidate(
        request, candidate, applicability_trace=trace_alone,
    )
    assert (score_trace, reasons_trace) == (score, reason)
    assert trace_alone == trace

    matched_alone = []
    score_matched, reasons_matched = _match_candidate(
        request, candidate, matched_task_cases=matched_alone,
    )
    assert (score_matched, reasons_matched) == (score, reason)
    assert matched_alone == matched


@pytest.mark.parametrize(
    "request_kwargs, candidate_kwargs, expected",
    [
        pytest.param(
            {"library_hints": ("library-x",), "target_path_hints": ("src/library-x/entry.py",)},
            {"library_name": "library-x"},
            (3, ("exact-library-match", "target-path-match")),
            id="library-and-path-signal",
        ),
        pytest.param(
            {"ecosystem_hints": ("agent-os",), "capability_keywords": ("historical-review",)},
            {},
            (2, ("ecosystem-capability-match",)),
            id="ecosystem-and-capability-match",
        ),
        pytest.param(
            {"ecosystem_hints": ("other",), "capability_keywords": ("historical-review",)},
            {},
            (1, ("keyword-overlap",)),
            id="capability-only-match",
        ),
        pytest.param(
            {"target_path_hints": ("src/library-x/entry.py",)},
            {"library_name": "library-x"},
            (1, ("target-path-match",)),
            id="path-only-match",
        ),
        pytest.param(
            {"ecosystem_hints": ("other",), "capability_keywords": ("unrelated",)},
            {},
            (0, ()),
            id="unrelated-lesson-abstains",
        ),
    ],
)
def test_4375_direct_match_candidate_rank_boundaries(
    request_kwargs, candidate_kwargs, expected,
):
    """Source-owned library, path and capability matches have distinct rank."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 selector fallback precedence",
        specialized_knowledge_required=True,
        **request_kwargs,
    )
    candidate = replace(
        _synthetic_lesson("fixture-rank", "unrelated applicability case"),
        applicability_cases=(),
        **candidate_kwargs,
    )
    assert _match_candidate(request, candidate) == expected


def test_4375_mixed_path_case_does_not_hide_positive_evidence():
    """A satisfied path case cannot swallow the following positive evidence."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 path and mechanism evidence",
        target_path_hints=("src/relevance.py",),
        capability_keywords=("canonical selector lesson applicability",),
        specialized_knowledge_required=True,
    )
    candidate = replace(
        _synthetic_lesson("fixture-mixed", "canonical selector lesson applicability"),
        applicability_cases=("src/relevance.py", "canonical selector lesson applicability"),
    )
    trace, matched = [], []
    score, reasons = _match_candidate(
        request, candidate,
        applicability_trace=trace, matched_task_cases=matched,
    )
    assert (score, reasons) == (2, ("applicability-evidence-text-match",))
    assert [index for index, _ in trace] == [1]
    assert matched == [trace[0][1]]


def test_4375_exact_revision_title_period_and_minimal_signals():
    """Reuse the canonical reviewed fixture, including its exact request pair."""
    from agent_memory_context_manager.lesson_activation_bridge import (
        normalize_lesson_row, _as_selection_candidate,
    )
    from test_ckr2_exact_revision_evidence import (
        REQUEST as reviewed_request, row as reviewed_row,
    )
    reviewed = _as_selection_candidate(normalize_lesson_row(reviewed_row("LL-98")))
    request = replace(
        reviewed_request,
        capability_keywords=("exact-head evidence", "lesson preflight"),
    )
    with_period = replace(reviewed, name=reviewed.name.rstrip(".") + ".")
    expected = (2, ("executed-revision-evidence-text-match",))
    assert _match_candidate(request, reviewed) == expected
    assert _match_candidate(request, with_period) == expected


@pytest.mark.parametrize(
    "title",
    ("prefixckr6 mutation boundary", "ckr6suffix mutation boundary"),
)
def test_4375_mutation_boundary_requires_whole_lesson_words(title):
    """A CKR6 substring inside an unrelated word is not source evidence."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 unrelated lexical near miss",
        capability_keywords=("ckr6 mutation boundary",),
        specialized_knowledge_required=True,
    )
    candidate = replace(
        _synthetic_lesson("fixture-ckr6-near-miss", "unrelated"),
        name=title, applicability_cases=(), use_when=(),
    )
    assert _match_candidate(request, candidate) == (0, ())


@pytest.mark.parametrize(
    "warning",
    (
        "Prohibit independent readback",
        "Forbid independent readback",
        "Cannot perform independent readback",
        "Can't perform independent readback",
        "Don't perform independent readback",
        "Mustn't perform independent readback",
        "Wouldn't perform independent readback",
        "Won't perform independent readback",
        "Isn't safe to perform independent readback",
    ),
)
def test_4375_notion_readback_warning_variants_veto(warning):
    """Reuse #4026's reviewed Notion factory to test real veto vocabulary."""
    from test_ckr2_4026_notion_writer_readback import (
        candidate as notion_candidate,
        request as notion_request,
    )
    candidate = notion_candidate(avoid_when=(warning,))
    assert _match_candidate(notion_request(), candidate) == (0, ())


def test_4375_notion_readback_requires_guidance_and_word_boundaries():
    from test_ckr2_4026_notion_writer_readback import (
        candidate as notion_candidate,
        request as notion_request,
    )
    request = notion_request()
    assert _match_candidate(request, notion_candidate(use_when=())) == (0, ())
    assert _match_candidate(
        request,
        notion_candidate(name="prefixnotion writer persistence readback"),
    ) == (0, ())


def test_4375_ckr6_mutation_mechanism_matches_at_rank_two():
    """A source-owned two-term mechanism is relevant but not an exact library."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 CKR6 mutation regression",
        capability_keywords=("ckr6 mutation boundary",),
        specialized_knowledge_required=True,
    )
    candidate = replace(
        _synthetic_lesson("fixture-ckr6", "unrelated"),
        name="CKR6 mutation boundary",
        use_when=("Review the mutation boundary before editing.",),
        applicability_cases=(),
    )
    assert _match_candidate(request, candidate) == (
        2, ("verified-ckr6-mutation-context-match",)
    )


@pytest.mark.parametrize("unrequested_library", ("unknown-package", "XXXX", "other-library"))
def test_4375_missing_library_field_never_matches_arbitrary_library_hint(
    unrequested_library,
):
    """No invented library-name match when source metadata has no library."""
    request = CodingKnowledgeRequest(
        task_reference="#4375 missing library-name provenance",
        library_hints=(unrequested_library,),
        target_path_hints=(f"src/{unrequested_library}/module.py",),
        specialized_knowledge_required=True,
    )
    candidate = replace(
        _synthetic_lesson("fixture-no-library", "unrelated applicability case"),
        library_name=None, applicability_cases=(),
    )
    assert _match_candidate(request, candidate) == (0, ())


def test_4375_pr_refresh_without_primary_guidance_does_not_qualify():
    """Reuse the reviewed PR-refresh fixture; no source guidance means no match."""
    from test_coding_knowledge_selection import (
        _LL61_REFRESH as reviewed_candidate,
        _pr_refresh_request as reviewed_request,
    )
    no_guidance = replace(reviewed_candidate, use_when=())
    assert _match_candidate(reviewed_request(), no_guidance) == (0, ())


def test_4375_fragmented_notion_readback_guardrails_remain_fail_closed():
    """Source fields may split a negation at their boundary.

    The reviewed matcher currently combines them with a separator. Preserve
    its fail-closed behavior even if a storage record fragments "can't" into
    "can" and "t" or "read back" into "read" and "back".
    """
    from test_ckr2_4026_notion_writer_readback import (
        GUIDANCE, candidate as notion_candidate, request as notion_request,
    )
    fragments = (
        {"name": "Notion writer persistence readback can",
         "use_when": ("t. " + GUIDANCE,)},
        {"use_when": (GUIDANCE + " can", "t happen safely.")},
        {"avoid_when": ("Never use an independent read", "back for persistence.")},
    )
    for altered_fields in fragments:
        assert _match_candidate(
            notion_request(), notion_candidate(**altered_fields)
        ) == (0, ())


# Independent Claude QA F1: a second hint cannot arbitrarily suppress a
# previously satisfied source-owned positive case. The former branch depended
# on len(task_signals) rather than the content of the matching signal.
@pytest.mark.parametrize(
    "hints,positive",
    (
        (("bounded retry", "scheduler admission gate"), "bounded retry"),
        (("bounded retry budget policy window", "ci"), "bounded retry"),
        (("exact-head evidence", "lesson preflight"), "lesson preflight"),
        (("bounded retry", "no failed repair attempt exists"), "bounded retry"),
    ),
)
def test_4416_f1_short_case_survives_unrelated_or_negated_hints(hints, positive):
    request = CodingKnowledgeRequest(
        task_reference="#4416 independent F1 positive-case preservation",
        capability_keywords=hints,
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson("fixture-positive-short-case", positive)
    assert _match_candidate(request, lesson) == (
        2, ("applicability-evidence-text-match",)
    )


def test_4416_f1_exact_library_metadata_cannot_be_masked_by_hint_count():
    request = CodingKnowledgeRequest(
        task_reference="#4416 library and case must be independently evaluated",
        capability_keywords=("bounded retry", "scheduler admission gate"),
        library_hints=("retry-budget",),
        specialized_knowledge_required=True,
    )
    lesson = replace(
        _synthetic_lesson("fixture-budget", "bounded retry"),
        library_name="retry-budget",
    )
    score, reasons = _match_candidate(request, lesson)
    assert score == 3
    assert reasons == ("exact-library-match",)


def test_4416_f1_empty_secondary_signal_does_not_change_case_match():
    case = frozenset(("bounded", "retry"))
    primary = frozenset(("bounded", "retry", "budget", "policy", "window"))
    assert _strongest_case_evidence(case, (primary,)) == ("bounded", "retry")
    assert _strongest_case_evidence(case, (primary, frozenset())) == (
        "bounded", "retry"
    )


# F2 probes, resolved by owner-ratified option B (2026-12-20): generic
# process vocabulary (exact/head/validation/evidence) is scaffold,
# not distinctive positive evidence. One-hint merging and partial
# long-case overlap on those tokens alone must not qualify a lesson.
# This is a vocabulary rule, not semantic proof (basis: generic-unique);
# the vector alternative (option D) was evaluated and killed under the
# ratified #4054 criteria before B was chosen.
def test_4416_f2_merged_hints_must_not_make_generic_case_applicable():
    request = replace(
        _relevance_request(),
        capability_keywords=("canonical selector lesson applicability exact head",),
    )
    candidate = _synthetic_lesson("fixture-generic-merged", "exact head")
    assert _match_candidate(request, candidate)[0] == 0


@pytest.mark.parametrize(
    "case",
    (
        "exact head provenance mismatch",
        "Apply when a merge conclusion depends on validation evidence for an exact head",
    ),
)
def test_4416_f2_partial_long_case_must_not_qualify(case):
    request = CodingKnowledgeRequest(
        task_reference="#4416 documentation only",
        capability_keywords=(
            "canonical selector lesson applicability exact head",
            "validation evidence",
        ),
        specialized_knowledge_required=True,
    )
    assert _match_candidate(
        request, _synthetic_lesson("fixture-partial-overlap", case)
    )[0] == 0


def test_4416_f5_hint_tokenization_once_for_bounded_candidate_pool():
    """No repeat parsing of request hints for each matching lesson row."""
    request = CodingKnowledgeRequest(
        task_reference="#4416 tokenization reuse",
        capability_keywords=("bounded retry", "scheduler admission gate"),
        specialized_knowledge_required=True,
    )
    rows = tuple(
        _synthetic_lesson(f"reused-token-{number}", "bounded retry")
        for number in range(4)
    )
    direct = tuple(
        _match_candidate(request, row) for row in rows
    )
    with patch.object(
        selection_module, "_hint_tokens", wraps=selection_module._hint_tokens
    ) as token_reader:
        result = select_coding_knowledge(request, rows)
    # Two positive + two exclusion signal parses, independent of row count.
    assert token_reader.call_count == 2 * len(request.capability_keywords)
    assert all(score == 2 for score, _ in direct)
    assert result.sufficiency_status is SufficiencyStatus.SUFFICIENT


def test_4416_f5_public_applicability_does_not_accept_fabricated_signals():
    """Only the validated request, never caller-supplied token tuples, is evidence."""
    request = CodingKnowledgeRequest(
        task_reference="#4416 private evidence override",
        capability_keywords=("unrelated task",),
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson("fixture-no-injection", "bounded retry")
    assert not evaluate_applicability(request, lesson).matched
    fabricated = ((frozenset(("bounded", "retry")),), ())
    with pytest.raises(TypeError):
        evaluate_applicability(request, lesson, _request_signals=fabricated)


# Selection outcomes through the complete retrieval path, with vocabulary that
# is independent of the five F2 probes. These are synthetic development
# cases, not #4054 labels, and do not establish production applicability.
def _retrieve(hints, *cases):
    rows = [
        _synthetic_provider_row(44160 + number, case)
        for number, case in enumerate(cases)
    ]
    return orchestrate_lesson_retrieval(
        CodingKnowledgeRequest(
            task_reference="#4416 selection outcome",
            capability_keywords=hints,
            specialized_knowledge_required=True,
        ),
        execute_read=lambda query: {
            "results": rows, "has_more": False, "next_cursor": None,
        },
    )


@pytest.mark.parametrize(
    "hints,case",
    (
        pytest.param(("cursor drift", "pull request review"), "cursor drift",
                     id="short-case-beside-generic-hint"),
        pytest.param(("pull request review", "cursor drift"), "cursor drift",
                     id="hint-order-is-irrelevant"),
        pytest.param(("pull request", "cursor drift"),
                     "cursor drift found during pull request review",
                     id="generic-hint-does-not-mask-specific-hint"),
        pytest.param(("cursor drift pagination token",),
                     "Apply when cursor drift breaks a paginated provider read",
                     id="legitimate-partial-overlap-of-a-long-case"),
    ),
)
def test_4416_applicable_lesson_is_selected(hints, case):
    result = _retrieve(hints, case, "font licence renewal")
    assert result.lesson_retrieval_status is LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ("LL-44160",)


@pytest.mark.parametrize(
    "hints,case",
    (
        pytest.param(("cursor review", "drift report"), "cursor drift",
                     id="case-assembled-from-separate-hints"),
        pytest.param(("validation report", "merge queue"),
                     "Apply when validation finishes before the merge decision",
                     id="one-incidental-word-per-hint-of-a-long-case"),
        pytest.param(
            ("cursor drift schema rollback queue lease worker token budget "
             "branch label review artifact",),
            "cursor drift", id="merged-hint-naming-everything"),
        pytest.param(("cursor drift", "archived provider snapshot"),
                     "cursor drift; Do not apply when archived provider snapshot",
                     id="exclusion-wins-over-a-real-match"),
    ),
)
def test_4416_inapplicable_lesson_is_not_selected(hints, case):
    result = _retrieve(hints, case)
    assert result.lesson_retrieval_status is not LessonRetrievalStatus.SUFFICIENT
    assert result.selected_lesson_ids == ()


def test_4416_f5_retrieval_hint_parsing_does_not_grow_with_the_pool(monkeypatch):
    import agent_memory_context_manager.coding_knowledge_selection as selection

    original, calls = selection._hint_tokens, []

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(selection, "_hint_tokens", counted)
    counts = []
    for pool in (1, 40):
        calls.clear()
        _retrieve(("cursor drift", "pull request review"), *["cursor drift"] * pool)
        counts.append(len(calls))
    assert counts[0] == counts[1] > 0


# Option-B hard negatives: incidental generic process mentions, stuffed
# generic hints and negated generic phrases must not qualify a lesson;
# vetoes phrased in generic vocabulary must still fire; a genuine
# exact-head lesson remains selectable through distinctive companions.
@pytest.mark.parametrize(
    "hints,case",
    (
        pytest.param(
            ("bounded retry scheduler admission", "exact head"),
            "exact head", id="incidental-exact-head-beside-mechanism"),
        pytest.param(
            ("cursor drift pagination", "validation evidence"),
            "validation evidence", id="incidental-validation-evidence"),
        pytest.param(
            ("font licence renewal", "merge validation evidence"),
            "merge queue validation evidence",
            id="partial-long-case-generic-overlap-only"),
        pytest.param(
            ("exact head", "validation evidence", "merge merged merging",
             "heads exact validation"),
            "exact head merge validation evidence",
            id="stuffed-generic-hints"),
        pytest.param(
            ("bounded retry", "no exact head validation evidence required"),
            "exact head validation evidence",
            id="negated-generic-phrase"),
        pytest.param(
            ("exact head provenance",),
            "exact head provenance",
            id="one-distinctive-companion-is-not-enough"),
    ),
)
def test_4416_b_generic_process_vocabulary_is_not_applicability(hints, case):
    request = CodingKnowledgeRequest(
        task_reference="#4416 option-B hard negative",
        capability_keywords=hints,
        specialized_knowledge_required=True,
    )
    assert _match_candidate(
        request, _synthetic_lesson("fixture-generic-process", case)
    )[0] == 0


def test_4416_b_genuine_exact_head_lesson_selectable_via_distinctive_tokens():
    """Known B cost is bounded: distinctive companions still evidence."""
    request = CodingKnowledgeRequest(
        task_reference="#4416 option-B positive control",
        capability_keywords=("exact head provenance mismatch",),
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson(
        "fixture-genuine-exact-head", "exact head provenance mismatch")
    assert _match_candidate(request, lesson) == (
        2, ("applicability-evidence-text-match",))
    evaluation = evaluate_applicability(request, lesson)
    assert evaluation.matched
    # Generic tokens never appear as positive evidence.
    assert evaluation.evidence == ((0, ("mismatch", "provenance")),)


def test_4416_b_stuffed_generic_hints_do_not_mask_specific_case():
    request = CodingKnowledgeRequest(
        task_reference="#4416 option-B stuffed generic beside mechanism",
        capability_keywords=(
            "bounded retry",
            "exact head validation evidence merge merged merging heads",
        ),
        specialized_knowledge_required=True,
    )
    assert _match_candidate(
        request, _synthetic_lesson("fixture-specific", "bounded retry")
    ) == (2, ("applicability-evidence-text-match",))


def test_4416_b_exclusion_in_generic_vocabulary_still_vetoes():
    """Veto tokenization retains generic tokens (fail-closed direction)."""
    request = CodingKnowledgeRequest(
        task_reference="#4416 option-B veto retention",
        capability_keywords=("bounded retry", "merge validation evidence"),
        specialized_knowledge_required=True,
    )
    lesson = replace(
        _synthetic_lesson("fixture-veto-generic", "bounded retry"),
        applicability_cases=(
            "bounded retry",
            "Do not apply when merge validation evidence is missing",
        ),
    )
    score, reasons = _match_candidate(request, lesson)
    assert score == 0
    assert reasons == ("applicability-exclusion-fired",)


def test_4416_b_merge_is_retained_as_mechanism_bearing():
    """Post-merge compounds keep qualifying (reviewed LL-102 shape)."""
    request = CodingKnowledgeRequest(
        task_reference="#4416 option-B merge retention",
        capability_keywords=("post-merge-learning",),
        specialized_knowledge_required=True,
    )
    lesson = _synthetic_lesson(
        "fixture-post-merge", "trusted post-merge evidence")
    assert _match_candidate(request, lesson) == (
        2, ("applicability-evidence-text-match",))
