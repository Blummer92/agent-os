"""Reason mapping contract tests for issue draft dispatch rules."""
from types import SimpleNamespace
import pytest
from scripts.agent_os_issue_labels import validation


@pytest.mark.parametrize("reason,expected", [
    ("required field is missing", validation.DraftReasonCode.MISSING_REQUIRED_EVIDENCE),
    ("required checkbox is not checked", validation.DraftReasonCode.MISSING_REQUIRED_EVIDENCE),
    ("must be a mapping", validation.DraftReasonCode.MALFORMED_STRUCTURED_INPUT),
    ("duplicate canonical field", validation.DraftReasonCode.DUPLICATE_CANONICAL_FIELD),
    ("repository label is unavailable", validation.DraftReasonCode.UNAVAILABLE_LABEL),
    ("owner: multiple values", validation.DraftReasonCode.CONFLICTING_OWNER),
    ("external-write: unsafe request", validation.DraftReasonCode.UNSAFE_EXTERNAL_WRITE),
    ("unsupported control", validation.DraftReasonCode.ISSUE_FORM_SCHEMA_DRIFT),
    ("unknown synthetic review reason", validation.DraftReasonCode.UNKNOWN_OR_UNSUPPORTED_VALUE),
], ids=["missing-field","missing-checkbox","malformed-map","duplicate-field","unavailable-label","owner-conflict","unsafe-write","schema-drift","unknown"])
def test_draft_reason_selection_is_exact_and_ordered(reason, expected):
    draft = SimpleNamespace(
        manual_review_reasons=(reason,),
        report=SimpleNamespace(overall_status=validation.Status.PASS))
    source = SimpleNamespace(input_issues=())
    assert validation._draft_reason_codes(draft, source) == (expected,)


@pytest.mark.parametrize("status,issues", [
    (validation.Status.PASS, ("invalid source",)),
    (validation.Status.FAIL, ()),
    (validation.Status.FAIL, ("invalid source",)),
])
def test_structural_failure_and_input_issues_are_not_dropped(status, issues):
    draft = SimpleNamespace(
        manual_review_reasons=(),
        report=SimpleNamespace(overall_status=status))
    source = SimpleNamespace(input_issues=issues)
    assert validation._draft_reason_codes(draft, source) == (
        validation.DraftReasonCode.MALFORMED_STRUCTURED_INPUT,)


def test_duplicate_input_reasons_yield_distinct_reason_codes_in_fixed_order():
    draft = SimpleNamespace(
        manual_review_reasons=("required field is missing",
                               "repository label is unavailable",
                               "required field is missing"),
        report=SimpleNamespace(overall_status=validation.Status.PASS))
    source = SimpleNamespace(input_issues=())
    assert validation._draft_reason_codes(draft, source) == (
        validation.DraftReasonCode.MISSING_REQUIRED_EVIDENCE,
        validation.DraftReasonCode.UNAVAILABLE_LABEL,
    )
