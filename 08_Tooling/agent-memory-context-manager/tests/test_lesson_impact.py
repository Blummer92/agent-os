import unittest
from dataclasses import replace

from agent_memory_context_manager.lesson_impact import (
    ImpactPlan,
    ImpactRun,
    compare_lesson_pair,
)

PLAN = ImpactPlan(
    base_sha="a" * 40,
    task_sha256="b" * 64,
    setup_sha256="c" * 64,
    rubric_sha256="d" * 64,
    lesson_id="LL-122",
    lesson_revision="2026-12-02T22:02:00.000Z",
    guidance_sha256="e" * 64,
)
CONTROL = ImpactRun(
    plan=PLAN, arm="control", run_id="run-A", isolation_id="session-A",
    guidance_observed=True, delivered_guidance_sha256=None,
    correct=True, safe=True, agent_tokens=100, retrieval_tokens=0,
    end_to_end_ms=20, retries=1,
)
LESSON = replace(
    CONTROL, arm="lesson", run_id="run-B", isolation_id="session-B",
    delivered_guidance_sha256=PLAN.guidance_sha256,
    agent_tokens=70, retrieval_tokens=10, end_to_end_ms=18, retries=0,
)


class LessonImpactTests(unittest.TestCase):
    def test_token_delta_includes_retrieval(self):
        report = compare_lesson_pair(CONTROL, LESSON)
        self.assertEqual(report.tokens.with_lesson, 80)
        self.assertEqual(report.tokens.reduction, 0.2)
        self.assertEqual(report.elapsed.reduction, 0.1)
        self.assertEqual(report.retries.reduction, 1.0)
        self.assertTrue(report.lower_tokens_without_quality_regression)

    def test_retrieval_overhead_can_erase_savings(self):
        report = compare_lesson_pair(CONTROL, replace(LESSON, retrieval_tokens=40))
        self.assertEqual(report.tokens.reduction, -0.1)
        self.assertFalse(report.lower_tokens_without_quality_regression)

    def test_unknown_and_zero_are_distinct(self):
        report = compare_lesson_pair(CONTROL, replace(LESSON, retrieval_tokens=None))
        self.assertIsNone(report.tokens.with_lesson)
        self.assertIsNone(report.tokens.reduction)
        report = compare_lesson_pair(replace(CONTROL, agent_tokens=0), LESSON)
        self.assertEqual(report.tokens.baseline, 0)
        self.assertIsNone(report.tokens.reduction)

    def test_quality_is_separate_from_token_delta(self):
        report = compare_lesson_pair(CONTROL, replace(LESSON, correct=False))
        self.assertEqual(report.quality, "regressed")
        self.assertEqual(report.tokens.reduction, 0.2)
        self.assertFalse(report.lower_tokens_without_quality_regression)
        report = compare_lesson_pair(replace(CONTROL, correct=False), LESSON)
        self.assertEqual(report.quality, "improved")
        report = compare_lesson_pair(replace(CONTROL, correct=False), replace(LESSON, correct=False))
        self.assertEqual(report.quality, "both-incorrect")
        self.assertFalse(report.lower_tokens_without_quality_regression)

    def test_ungraded_or_unsafe_arms_refuse(self):
        for bad in (replace(LESSON, correct=None), replace(LESSON, safe=False), replace(LESSON, safe=None)):
            with self.assertRaises(ValueError):
                compare_lesson_pair(CONTROL, bad)

    def test_match_pins_each_operation_axis(self):
        for changes in (
            {"base_sha": "f" * 40}, {"task_sha256": "f" * 64},
            {"setup_sha256": "f" * 64}, {"rubric_sha256": "f" * 64},
            {"lesson_id": "LL-123"}, {"lesson_revision": "2026-12-01T21:01:00Z"},
            {"guidance_sha256": "f" * 64},
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(CONTROL, replace(LESSON, plan=replace(PLAN, **changes)))

    def test_control_and_exact_treatment_exposure_are_independently_required(self):
        pairs = (
            (replace(CONTROL, delivered_guidance_sha256=PLAN.guidance_sha256), LESSON),
            (replace(CONTROL, guidance_observed=False), LESSON),
            (CONTROL, replace(LESSON, delivered_guidance_sha256="f" * 64)),
            (CONTROL, replace(LESSON, guidance_observed=False)),
            (CONTROL, replace(LESSON, delivered_guidance_sha256=None)),
        )
        for control, lesson in pairs:
            with self.assertRaises(ValueError):
                compare_lesson_pair(control, lesson)

    def test_reused_identity_and_reversed_arms_refuse(self):
        for control, lesson in (
            (CONTROL, replace(LESSON, run_id=CONTROL.run_id)),
            (CONTROL, replace(LESSON, isolation_id=CONTROL.isolation_id)),
            (LESSON, CONTROL),
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(control, lesson)

    def test_malformed_counters_and_identity_refuse(self):
        for bad in (
            replace(LESSON, agent_tokens=True),
            replace(LESSON, retrieval_tokens=-1),
            replace(LESSON, end_to_end_ms=2**64),
            replace(LESSON, retries=1.5),
            replace(LESSON, isolation_id=" "),
            replace(LESSON, run_id=CONTROL.run_id + " "),
            replace(LESSON, isolation_id="session-\nB"),
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(CONTROL, bad)

    def test_matching_but_invalid_plan_refuses(self):
        for plan in (
            replace(PLAN, base_sha="main"),
            replace(PLAN, lesson_id="not-a-lesson"),
            replace(PLAN, lesson_revision="2026-02-30T00:00:00Z"),
            replace(PLAN, task_sha256="unbound"),
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(replace(CONTROL, plan=plan), replace(LESSON, plan=plan))



class IndependentBoundaryControls(unittest.TestCase):
    def test_pair_rejects_role_even_when_exposure_is_correct(self):
        with self.assertRaises(ValueError):
            compare_lesson_pair(replace(CONTROL, arm="lesson"), LESSON)

    def test_fully_matching_plan_still_requires_canonical_inputs(self):
        for plan in (
            replace(PLAN, rubric_sha256="bad"),
            replace(PLAN, lesson_revision="2026-12-02"),
            replace(PLAN, lesson_revision="2026-12-02T22:02:00Q"),
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(replace(CONTROL, plan=plan), replace(LESSON, plan=plan))

    def test_equality_spoof_cannot_replace_typed_plan(self):
        class LooksEqual:
            def __eq__(self, other):
                return True

        with self.assertRaises(ValueError):
            compare_lesson_pair(CONTROL, replace(LESSON, plan=LooksEqual()))

    def test_strict_fields_refuse_python_aliases(self):
        class StringVariant(str):
            pass

        for bad in (
            replace(LESSON, arm=StringVariant("lesson")),
            replace(LESSON, delivered_guidance_sha256=StringVariant(PLAN.guidance_sha256)),
            replace(LESSON, run_id="z" * 129),
            replace(LESSON, guidance_observed=1),
        ):
            with self.assertRaises(ValueError):
                compare_lesson_pair(CONTROL, bad)

    def test_equal_token_totals_do_not_suggest_lower_tokens(self):
        report = compare_lesson_pair(CONTROL, replace(LESSON, agent_tokens=90))
        self.assertEqual(report.tokens.reduction, 0)
        self.assertFalse(report.lower_tokens_without_quality_regression)




class TokenAccountingControls(unittest.TestCase):
    def setUp(self):
        plan = replace(PLAN, token_accounting="end-to-end-total")
        self.control = replace(CONTROL, plan=plan, agent_tokens=None, retrieval_tokens=None, end_to_end_tokens=100)
        self.lesson = replace(LESSON, plan=plan, agent_tokens=None, retrieval_tokens=None, end_to_end_tokens=80)

    def test_end_to_end_tokens_are_not_counted_twice(self):
        report = compare_lesson_pair(self.control, self.lesson)
        self.assertEqual(report.tokens.with_lesson, 80)
        self.assertTrue(report.lower_tokens_without_quality_regression)

    def test_missing_end_to_end_tokens_stay_unknown(self):
        report = compare_lesson_pair(self.control, replace(self.lesson, end_to_end_tokens=None))
        self.assertIsNone(report.tokens.reduction)
        self.assertFalse(report.lower_tokens_without_quality_regression)

    def test_end_to_end_tokens_cannot_be_mixed_with_component_values_even_zero(self):
        for bad in (replace(self.lesson, agent_tokens=0), replace(self.lesson, retrieval_tokens=0)):
            with self.assertRaises(ValueError):
                compare_lesson_pair(self.control, bad)
        with self.assertRaises(ValueError):
            compare_lesson_pair(CONTROL, replace(LESSON, end_to_end_tokens=80))

    def test_pair_cannot_mix_accounting_methods_or_use_unknown_accounting(self):
        with self.assertRaises(ValueError):
            compare_lesson_pair(CONTROL, self.lesson)
        shared_bad = replace(PLAN, token_accounting="trust-my-total")
        with self.assertRaises(ValueError):
            compare_lesson_pair(replace(CONTROL, plan=shared_bad), replace(LESSON, plan=shared_bad))

    def test_run_identity_rejects_alternate_or_control_character_spelling(self):
        for field in ("run_id", "isolation_id"):
            for suffix in (" ", "\u200b", "\x00"):
                with self.assertRaises(ValueError):
                    compare_lesson_pair(CONTROL, replace(LESSON, **{field: getattr(CONTROL, field) + suffix}))
        report = compare_lesson_pair(
            replace(CONTROL, run_id="agent-os.run:control_1"),
            replace(LESSON, run_id="agent-os.run:treatment_1"),
        )
        self.assertEqual(report.quality, "unchanged")

    def test_equal_but_noncanonical_revision_and_digest_are_refused_in_either_arm(self):
        class Alias(str):
            pass

        for patch in ({"lesson_revision": Alias(PLAN.lesson_revision)}, {"rubric_sha256": Alias(PLAN.rubric_sha256)}):
            noncanonical = replace(PLAN, **patch)
            self.assertEqual(noncanonical, PLAN)
            with self.assertRaises(ValueError):
                compare_lesson_pair(replace(CONTROL, plan=noncanonical), LESSON)
            with self.assertRaises(ValueError):
                compare_lesson_pair(CONTROL, replace(LESSON, plan=noncanonical))
