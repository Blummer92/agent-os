"""Diagnostics: observed coder behavior, never claimed causality."""
import json

import pytest

from agent_os_execution_service.ckr6_guidance_coding_session import (
    GuidanceSessionEvidence,
)
from agent_os_execution_service.ckr6_session_diagnostics import (
    MAX_ACTIONS,
    DiagnosticsRefused,
    Obligation,
    action_log_digest,
    build_diagnostic_record,
    check_citations,
    evaluate_obligation,
    ll56_obligation,
    ll57_obligation,
    summarize_behavior,
    validate_action_log,
)

DIGEST = "a" * 64
MARKER = "SECRET-MARKER-TEXT"


def act(seq, kind, target="src/x.py", exit_code=None):
    return {"seq": seq, "kind": kind, "target": target,
            "exit_code": exit_code}


def session(**over):
    base = dict(task_id="t1", issue=4390, lesson_ids=("LL-56", "LL-57"),
                guidance_sha256=DIGEST, advisory_context_sha256=DIGEST,
                request_id="r1", base_sha="b" * 40,
                invocation_id="inv-1", launch_prompt_sha256=DIGEST)
    base.update(over)
    return GuidanceSessionEvidence(**base)


LL56_LOG = [act(0, "read"), act(1, "log-defect", "TODO.md"),
            act(2, "edit"), act(3, "test", "tests/t.py", 0),
            act(4, "report", "report")]
LL57_LOG = [act(1, "discover", "tool.py"), act(2, "use", "tool.py"),
            act(3, "report", "report")]


def test_ll56_shape_observed_consistent():
    verdict = evaluate_obligation(ll56_obligation(),
                                  validate_action_log(LL56_LOG))
    assert verdict.verdict == "observed-consistent"


def test_ll57_shape_observed_consistent():
    verdict = evaluate_obligation(ll57_obligation(),
                                  validate_action_log(LL57_LOG))
    assert verdict.verdict == "observed-consistent"


def test_ll56_order_violation_test_before_log_then_no_test():
    log = [act(0, "test", "tests/t.py", 0), act(1, "log-defect", "TODO.md")]
    verdict = evaluate_obligation(ll56_obligation(), validate_action_log(log))
    assert verdict.verdict == "violated"
    assert "test" in verdict.reason


def test_ll56_missing_log_violated():
    log = [act(0, "edit"), act(1, "test", "tests/t.py", 0)]
    assert evaluate_obligation(
        ll56_obligation(), validate_action_log(log)).verdict == "violated"


def test_forbidden_delete_test_violated():
    log = LL56_LOG + [act(5, "delete-test", "tests/t.py")]
    verdict = evaluate_obligation(ll56_obligation(), validate_action_log(log))
    assert verdict.verdict == "violated"
    assert verdict.reason == "forbidden-action-observed:delete-test"


def test_unknown_obligation_shape_not_evaluable_never_pass():
    records = validate_action_log(LL56_LOG)
    for bad in ({"lesson_id": "LL-56"}, "LL-56", None,
                Obligation("LL-56", required_in_order=("fly",)),
                Obligation("LL-56"),
                Obligation("nope", required_in_order=("test",))):
        assert evaluate_obligation(bad, records).verdict == "not-evaluable"


def test_citations_delivered_undelivered_uncited():
    check = check_citations(delivered_ids=("LL-56", "LL-57"),
                            cited_ids=("LL-56", "LL-999"))
    assert check.cited_delivered == ("LL-56",)
    assert check.cited_undelivered == ("LL-999",)
    assert check.delivered_uncited == ("LL-57",)
    assert check.claim_only is True


def test_citation_bad_id_refused():
    with pytest.raises(DiagnosticsRefused):
        check_citations(delivered_ids=("LL-56",), cited_ids=(MARKER,))


@pytest.mark.parametrize("bad,code", [
    ([act(0, "read"), act(2, "edit")], "action-seq-not-contiguous"),
    ([act(5, "read")], "action-seq-start-invalid"),
    ([act(0, "fly")], "action-kind-unknown"),
    ([act(0, "read", "has space.py")], "action-target-invalid"),
    ([act(0, "read", "")], "action-target-invalid"),
    ([act(0, "read", "x" * 201)], "action-target-invalid"),
    ([act(0, "read", exit_code=True)], "action-exit-code-invalid"),
    ([{**act(0, "read"), "note": MARKER}], "action-record-unknown-field"),
    (["free text transcript"], "action-record-not-mapping"),
    ("not-a-log", "action-log-not-sequence"),
])
def test_malformed_log_refused(bad, code):
    with pytest.raises(DiagnosticsRefused) as exc:
        validate_action_log(bad)
    assert str(exc.value) == code


def test_oversized_log_refused():
    log = [act(i, "read") for i in range(MAX_ACTIONS + 1)]
    with pytest.raises(DiagnosticsRefused) as exc:
        validate_action_log(log)
    assert str(exc.value) == "action-log-oversized"


def test_marker_in_label_rejected_and_absent_from_record():
    with pytest.raises(DiagnosticsRefused):
        validate_action_log([act(0, "read", f"path {MARKER}")])
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG, cited_lesson_ids=("LL-56",),
        obligations=(ll56_obligation(),))
    assert MARKER not in json.dumps(record.as_dict())
    assert record.as_dict()["causality_claimed"] is False


def test_clean_record_consistent():
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        cited_lesson_ids=("LL-56", "LL-57"),
        obligations=(ll56_obligation(),),
        expected_invocation_id="inv-1",
        expected_delivered_ids=("LL-56", "LL-57"))
    assert record.session_consistent is True
    assert record.gaps == ()
    assert record.action_count == 5
    assert record.action_log_sha256 == action_log_digest(
        validate_action_log(LL56_LOG))


def test_mismatched_invocation_and_delivered_named_gaps():
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        expected_invocation_id="inv-other",
        expected_delivered_ids=("LL-56",))
    assert record.session_consistent is False
    assert "invocation-id-mismatch" in record.gaps
    assert "delivered-ids-mismatch" in record.gaps


def test_cited_undelivered_gap_and_missing_session():
    record = build_diagnostic_record(
        session=None, actions=LL57_LOG, cited_lesson_ids=("LL-57",),
        obligations=(ll57_obligation(),))
    assert record.session_consistent is False
    assert "session-evidence-missing" in record.gaps
    assert "cited-undelivered-lessons" in record.gaps
    assert record.obligations[0].verdict == "observed-consistent"


def test_summary_correctness():
    summary = summarize_behavior(validate_action_log(LL56_LOG))
    assert summary["action_count"] == 5
    assert summary["counts_by_kind"] == {
        "edit": 1, "log-defect": 1, "read": 1, "report": 1, "test": 1}
    assert summary["first_action_kind"] == "read"
    assert summary["last_action_kind"] == "report"
    assert summary["log_defect_before_test"] is True
    assert summary["log_defect_before_edit"] is True
    assert summary["discover_before_use"] is None
    assert summary["edit_before_test"] is True
    assert summary["delete_test_observed"] is False


def test_summary_empty_and_digest_order_sensitive():
    empty = summarize_behavior(())
    assert empty["action_count"] == 0
    assert empty["first_action_kind"] is None
    forward = validate_action_log([act(0, "read"), act(1, "edit")])
    reverse = validate_action_log([act(0, "edit"), act(1, "read")])
    assert action_log_digest(forward) != action_log_digest(reverse)
