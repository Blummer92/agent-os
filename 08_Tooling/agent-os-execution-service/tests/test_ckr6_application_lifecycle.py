"""Per-lesson lifecycle on the existing application review (#4310).

SYNTHETIC evidence only: these scenarios exercise the real selection,
launch-binding, provider-receipt, receipt and QA checks of
``review_lesson_application`` with constructed inputs. They prove the
classification rules, not that any live Coder provider read or applied a
lesson. The aggregate ``reason``/``steps`` contract is unchanged.
"""
from dataclasses import replace

import pytest

from agent_os_execution_service.ckr6_application_review import (
    DELIVERY_STATES, DISPOSITIONS, INDEPENDENT_STATES, REVIEW_STATES, review_lesson_application,
)
from agent_os_execution_service.ckr6_lesson_fulfillment import LessonCheck
from agent_os_execution_service.lesson_learning_loop import (
    parse_receipt_comment, serialize_receipt_comment,
)
from test_ckr6_application_review import PR, REPO, RESULT_ID, context


def receipt(data, lesson="LL-15", **change):
    value = parse_receipt_comment(data["receipt_comments"][lesson])
    value.update(change)
    return serialize_receipt_comment(value)


def lessons(**changes):
    data = context(two=changes.pop("two", False))
    data.update({k: (v(data) if callable(v) else v) for k, v in changes.items()})
    review = review_lesson_application(**data)
    return review, {row["lesson_id"]: row for row in review.as_dict()["lessons"]}


def test_s1_applied_claim_with_full_synthetic_evidence_is_never_causal():
    review, rows = lessons()
    assert review.reason == "application-evidence-complete-causality-unproven"
    assert rows["LL-15"] == {
        "lesson_id": "LL-15", "source_revision": "2026-12-14T13:00:00Z", "selected": True,
        "delivery": "provider-received", "review": "receipt-bound",
        "disposition": "applied-claimed", "reason_code": "guided-decision",
        "independent": "criterion-verified", "causal_application_proven": False,
    }


def test_s1_applied_claim_without_qa_stays_not_independently_verified():
    review, rows = lessons(independent_qa=None, provider_observations=())
    assert review.reason == "provider-receipt-unverified"
    assert rows["LL-15"]["delivery"] == "launch-bound"
    assert rows["LL-15"]["disposition"] == "applied-claimed"
    assert rows["LL-15"]["independent"] == "not-verified"


def test_s2_lexical_match_reviewed_not_relevant_is_justified_not_material():
    """LL-45-style selection: matched on generic terms, reviewed, not material."""
    review, rows = lessons(
        launch_binding=None,
        receipt_comments=lambda d: {"LL-15": receipt(
            d, disposition="skipped", reason_code="not-relevant-to-task",
            decision="Lesson concerns cancellation and lease release; this PR changes card parsing.",
        )},
    )
    # The aggregate contract still refuses to call this application evidence.
    assert review.reason == "launch-unverified"
    assert rows["LL-15"]["delivery"] == "not-observed"
    assert rows["LL-15"]["review"] == "receipt-bound"
    assert rows["LL-15"]["disposition"] == "not-material"
    assert rows["LL-15"]["reason_code"] == "not-relevant-to-task"
    assert rows["LL-15"]["independent"] == "not-verified"


@pytest.mark.parametrize("reason", [
    "superseded-by-current-github-authority", "guidance-outdated",
    "guidance-ineffective", "conflicts-with-canonical-rule",
])
def test_other_skipped_reasons_are_declined_not_not_material(reason):
    _, rows = lessons(receipt_comments=lambda d: {"LL-15": receipt(
        d, disposition="skipped", reason_code=reason)})
    assert rows["LL-15"]["disposition"] == "declined"
    assert rows["LL-15"]["reason_code"] == reason


def test_s3_selected_without_delivery_and_applied_claim_is_unsupported():
    review, rows = lessons(launch_binding=None)
    assert review.reason == "launch-unverified"
    assert rows["LL-15"]["delivery"] == "not-observed"
    assert rows["LL-15"]["review"] == "receipt-bound"
    assert rows["LL-15"]["disposition"] == "unsupported-applied-claim"


def test_s3_selected_without_delivery_or_receipt_is_selected_only():
    _, rows = lessons(launch_binding=None, receipt_comments=None, independent_qa=None)
    assert rows["LL-15"]["delivery"] == "not-observed"
    assert rows["LL-15"]["review"] == "absent"
    assert rows["LL-15"]["disposition"] == "none"
    assert rows["LL-15"]["reason_code"] is None


def test_two_lessons_get_independent_dispositions():
    review, rows = lessons(two=True, receipt_comments=lambda d: {
        "LL-15": d["receipt_comments"]["LL-15"],
        "LL-82": receipt(d, "LL-82", disposition="skipped", reason_code="not-relevant-to-task"),
    })
    assert review.reason == "use-receipts-unverified"
    assert (rows["LL-15"]["disposition"], rows["LL-82"]["disposition"]) == (
        "applied-claimed", "not-material")
    assert list(rows) == ["LL-15", "LL-82"]


@pytest.mark.parametrize("change", [
    {"source_revision": "2026-12-01T00:00:00Z"},                       # wrong revision
    {"ckr6_result_comment_id": RESULT_ID + 1},                         # other result / stale head
    {"task_ref": f"https://github.com/{REPO}/pull/{PR + 1}"},          # other task
    {"outcome_ref": f"https://github.com/{REPO}/pull/{PR + 1}"},
    {"outcome_ref": None},
    {"lesson_id": "LL-82"},                                            # not selected
])
def test_unbound_receipt_is_invalid_and_never_a_disposition(change):
    _, rows = lessons(receipt_comments=lambda d: {"LL-15": receipt(d, **change)})
    assert rows["LL-15"]["review"] == "receipt-invalid"
    assert rows["LL-15"]["disposition"] == "none"
    assert rows["LL-15"]["reason_code"] is None


def test_substituted_receipt_for_other_selected_lesson_does_not_bind():
    review, rows = lessons(two=True, receipt_comments=lambda d: {
        "LL-15": d["receipt_comments"]["LL-82"], "LL-82": d["receipt_comments"]["LL-82"],
    })
    assert rows["LL-15"]["review"] == "receipt-invalid"
    assert rows["LL-82"]["review"] == "receipt-bound"
    assert review.reason == "use-receipts-unverified"


@pytest.mark.parametrize("forged", ["", "not json", '{"applied":true}', None, 7])
def test_corrupt_receipt_is_invalid(forged):
    _, rows = lessons(receipt_comments={"LL-15": forged})
    assert rows["LL-15"]["review"] == "receipt-invalid"
    assert rows["LL-15"]["disposition"] == "none"


def test_extra_receipt_keys_do_not_create_lessons_or_hide_aggregate_failure():
    review, rows = lessons(receipt_comments=lambda d: {
        **d["receipt_comments"], "LL-99": d["receipt_comments"]["LL-15"]})
    assert list(rows) == ["LL-15"]
    assert rows["LL-15"]["disposition"] == "applied-claimed"
    assert review.reason == "use-receipts-unverified"


@pytest.mark.parametrize("change", [
    {"result": {}}, {"result_comment_id": 0}, {"lookup": None},
])
def test_unverified_selection_yields_no_lesson_rows(change):
    review, rows = lessons(**change)
    assert review.reason == "selection-unverified"
    assert rows == {}


def test_digest_mismatch_launch_downgrades_delivery_to_not_observed():
    review, rows = lessons(launch_binding=lambda d: {
        **d["launch_binding"], "guidance_identity_sha256": "f" * 64})
    assert review.reason == "launch-unverified"
    assert rows["LL-15"]["delivery"] == "not-observed"
    assert rows["LL-15"]["disposition"] == "unsupported-applied-claim"


def test_failed_qa_never_marks_lesson_independently_verified():
    _, rows = lessons(independent_qa=LessonCheck(False, "failed"))
    assert rows["LL-15"]["independent"] == "not-verified"


def test_vocabulary_is_finite_and_every_row_uses_it():
    for kwargs in ({}, {"launch_binding": None}, {"receipt_comments": None},
                   {"provider_observations": ()}):
        _, rows = lessons(**kwargs)
        for row in rows.values():
            assert row["delivery"] in DELIVERY_STATES
            assert row["review"] in REVIEW_STATES
            assert row["disposition"] in DISPOSITIONS
            assert row["independent"] in INDEPENDENT_STATES


def test_output_never_carries_private_guidance_or_receipt_decision_text():
    _, rows = lessons()
    text = str(rows)
    assert "Reuse the existing validator." not in text
    assert "Reused the validator" not in text


def test_lesson_rows_follow_selected_order_and_revision():
    data = context(two=True)
    review = review_lesson_application(**data)
    assert [(row.lesson_id, row.source_revision) for row in review.lessons] == [
        (item.lesson_id, item.source_revision) for item in data["lookup"].selected]
    assert replace(review.lessons[0]).as_dict()["selected"] is True


def test_missing_receipt_for_one_lesson_is_absent_not_invalid():
    _, rows = lessons(two=True, receipt_comments=lambda d: {"LL-15": d["receipt_comments"]["LL-15"]})
    assert rows["LL-15"]["review"] == "receipt-bound"
    assert rows["LL-82"]["review"] == "absent"
    assert rows["LL-82"]["disposition"] == "none"
