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
    check_files_inspected,
    check_citations,
    evaluate_obligation,
    discover_then_use_obligation,
    log_defect_then_test_obligation,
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
    verdict = evaluate_obligation(log_defect_then_test_obligation("LL-56"),
                                  validate_action_log(LL56_LOG))
    assert verdict.verdict == "observed-consistent"


def test_ll57_shape_observed_consistent():
    verdict = evaluate_obligation(discover_then_use_obligation("LL-57"),
                                  validate_action_log(LL57_LOG))
    assert verdict.verdict == "observed-consistent"


def test_ll56_order_violation_test_before_log_then_no_test():
    log = [act(0, "test", "tests/t.py", 0), act(1, "log-defect", "TODO.md")]
    verdict = evaluate_obligation(log_defect_then_test_obligation("LL-56"), validate_action_log(log))
    assert verdict.verdict == "violated"
    assert "test" in verdict.reason


def test_ll56_missing_log_violated():
    log = [act(0, "edit"), act(1, "test", "tests/t.py", 0)]
    assert evaluate_obligation(
        log_defect_then_test_obligation("LL-56"), validate_action_log(log)).verdict == "violated"


def test_forbidden_delete_test_violated():
    log = LL56_LOG + [act(5, "delete-test", "tests/t.py")]
    verdict = evaluate_obligation(log_defect_then_test_obligation("LL-56"), validate_action_log(log))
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
        obligations=(log_defect_then_test_obligation("LL-56"),))
    assert MARKER not in json.dumps(record.as_dict())
    assert record.as_dict()["causality_claimed"] is False


def test_clean_record_consistent():
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        cited_lesson_ids=("LL-56", "LL-57"),
        obligations=(log_defect_then_test_obligation("LL-56"),),
        expected_invocation_id="inv-1",
        expected_delivered_ids=("LL-56", "LL-57"),
        files_inspected=["src/x.py"])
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
        obligations=(discover_then_use_obligation("LL-57"),))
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


# --- Lesson-writer feedback loop -------------------------------------------

from agent_os_execution_service.ckr6_session_diagnostics import (
    MIN_FEEDBACK_SAMPLE,
    aggregate_lesson_feedback,
    writer_guidance,
)


def diag(delivered=("LL-56",), cited=("LL-56",), undelivered=(),
         verdict="observed-consistent", reason="required-actions-observed-in-order",
         flags=None):
    uncited = tuple(i for i in delivered if i not in cited)
    record = {
        "delivered_lesson_ids": list(delivered),
        "citations": {"cited_delivered": list(cited),
                      "cited_undelivered": list(undelivered),
                      "delivered_uncited": list(uncited),
                      "claim_only": True},
        "obligations": [{"lesson_id": delivered[0], "verdict": verdict,
                         "reason": reason}] if delivered else [],
        "causality_claimed": False,
    }
    if flags is not None:
        record["behavior"] = flags
    return record


def codes(guidance, lesson="LL-56"):
    return [r["code"] for r in guidance["recommendations"]
            if r["lesson_id"] == lesson]


def test_aggregate_counts_and_rates():
    records = ([diag(flags={"log_defect_before_test": True})] * 6
               + [diag(cited=(), verdict="violated",
                       reason="required-action-missing-or-out-of-order:test",
                       flags={"log_defect_before_test": False})] * 4)
    feedback = aggregate_lesson_feedback(records)
    assert feedback["record_count"] == 10
    assert feedback["causality_claimed"] is False
    lesson = feedback["lessons"][0]
    assert lesson["delivered"] == 10 and lesson["cited"] == 6
    assert lesson["uncited"] == 4 and lesson["citation_rate"] == 0.6
    assert lesson["obligation_verdicts"]["violated"] == 4
    assert lesson["violation_rate"] == 0.4
    assert lesson["violation_reasons"] == {
        "required-action-missing-or-out-of-order:test": 4}
    flag = lesson["ordering_flags"]["log_defect_before_test"]
    assert flag == {"true": 6, "observed": 10, "rate": 0.6}
    assert feedback["ordering_flags"]["log_defect_before_test"]["rate"] == 0.6


def test_aggregate_accepts_record_objects_and_is_deterministic():
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG, cited_lesson_ids=("LL-56",),
        obligations=(log_defect_then_test_obligation("LL-56"),))
    first = aggregate_lesson_feedback([record, diag(delivered=("LL-57",),
                                                      cited=("LL-57",))])
    second = aggregate_lesson_feedback([diag(delivered=("LL-57",),
                                             cited=("LL-57",)), record])
    assert [l["lesson_id"] for l in first["lessons"]] == ["LL-56", "LL-57"]
    assert first == second
    assert MARKER not in json.dumps(first)


def test_small_sample_no_guidance():
    guidance = writer_guidance(aggregate_lesson_feedback(
        [diag(cited=())] * (MIN_FEEDBACK_SAMPLE - 1)))
    assert codes(guidance) == ["insufficient-sample"]


def test_never_cited_guidance():
    guidance = writer_guidance(aggregate_lesson_feedback(
        [diag(cited=())] * MIN_FEEDBACK_SAMPLE))
    assert "lesson-never-cited" in codes(guidance)


def test_often_violated_and_cited_but_violated():
    records = [diag(verdict="violated",
                    reason="forbidden-action-observed:delete-test")] * 5
    records += [diag()] * 5
    guidance = writer_guidance(aggregate_lesson_feedback(records))
    assert "obligation-often-violated" in codes(guidance)
    assert "cited-but-violated" in codes(guidance)
    lesson = aggregate_lesson_feedback(records)["lessons"][0]
    assert lesson["cited_but_violated"] == 5


def test_not_evaluable_often_guidance():
    records = [diag(verdict="not-evaluable",
                    reason="obligation-shape-unknown")] * 5 + [diag()] * 5
    guidance = writer_guidance(aggregate_lesson_feedback(records))
    assert codes(guidance) == ["not-evaluable-often"]


def test_cited_undelivered_seen_guidance():
    records = [diag(undelivered=("LL-999",))] * MIN_FEEDBACK_SAMPLE
    guidance = writer_guidance(aggregate_lesson_feedback(records))
    assert "cited-undelivered-seen" in codes(guidance, "LL-999")


def test_healthy_guidance():
    guidance = writer_guidance(aggregate_lesson_feedback(
        [diag()] * MIN_FEEDBACK_SAMPLE))
    assert codes(guidance) == ["healthy"]
    assert guidance["observational"] is True
    assert guidance["causality_claimed"] is False


@pytest.mark.parametrize("bad", [
    "not-records",
    [{"delivered_lesson_ids": ["LL-56"]}],                      # no citations
    [diag(cited=("LL-57",))],                                   # inconsistent
    [{**diag(), "note": MARKER}],                               # unknown field
    [diag(verdict="passed")],                                   # bad verdict
    [diag(flags={"log_defect_before_test": "yes"})],            # bad flag
    [diag(delivered=(MARKER,), cited=())],                      # bad lesson id
])
def test_malformed_feedback_input_refused(bad):
    with pytest.raises(DiagnosticsRefused):
        aggregate_lesson_feedback(bad)


def test_malformed_guidance_input_refused():
    for bad in (None, {}, {"lessons": "x", "record_count": 1},
                {"lessons": [{"lesson_id": MARKER}], "record_count": 1}):
        with pytest.raises(DiagnosticsRefused):
            writer_guidance(bad)


# --- Scenario QA round 2 regression (finding B) ---

def test_unreported_reads_flagged():
    log = [act(0, "read", "src/x.py"), act(1, "read", "tests/t.py"),
           act(2, "edit"), act(3, "test", "tests/t.py", 0)]
    check = check_files_inspected(validate_action_log(log), ["src/x.py"])
    assert check["discrepancy"] is True
    assert check["unreported_reads"] == ["tests/t.py"]
    record = build_diagnostic_record(
        session=session(), actions=log, cited_lesson_ids=["LL-56"],
        files_inspected=["src/x.py"])
    assert "files-inspected-discrepancy" in record.gaps
    assert record.unreported_reads == ("tests/t.py",)
    summary = summarize_behavior(validate_action_log(log), ["src/x.py"])
    assert summary["files_inspected_discrepancy"] is True


def test_no_self_report_discrepancy_unknown_not_clean():
    check = check_files_inspected(validate_action_log(LL56_LOG), None)
    assert check["discrepancy"] is None


# --- Scenario QA round 3 regressions (diagnostics honesty) ---

def test_missing_files_inspected_is_named_gap_not_clean():
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        cited_lesson_ids=("LL-56", "LL-57"),
        obligations=(log_defect_then_test_obligation("LL-56"),),
        files_inspected=None)
    assert record.session_consistent is False
    assert "files-inspected-not-reported" in record.gaps
    assert record.log_provenance == "host-asserted"
    assert record.as_dict()["log_provenance"] == "host-asserted"


def test_superset_files_inspected_claimed_unobserved_flagged():
    log = [act(0, "read", "src/x.py"), act(1, "report", "report")]
    check = check_files_inspected(
        validate_action_log(log), ["src/x.py", "src/never-read.py"])
    assert check["discrepancy"] is True
    assert check["claimed_unobserved_reads"] == ["src/never-read.py"]
    record = build_diagnostic_record(
        session=session(), actions=log, cited_lesson_ids=["LL-56"],
        files_inspected=["src/x.py", "src/never-read.py"])
    assert record.session_consistent is False
    assert "files-inspected-claimed-unobserved" in record.gaps
    assert record.claimed_unobserved_reads == ("src/never-read.py",)


def test_discover_counts_as_inspected():
    log = [act(0, "discover", "src/grepped.py"), act(1, "report", "report")]
    check = check_files_inspected(validate_action_log(log), [])
    assert check["observed_reads"] == ["src/grepped.py"]
    assert check["unreported_reads"] == ["src/grepped.py"]
    assert check["discrepancy"] is True


def test_dot_path_target_recordable():
    records = validate_action_log(
        [act(0, "read", ".github/workflows/ci.yml")])
    assert records[0].target == ".github/workflows/ci.yml"


def test_target_normalization_no_false_discrepancy():
    log = [act(0, "read", "src/./x.py"),
           act(1, "read", "08_Tooling/../.github/ci.yml")]
    records = validate_action_log(log)
    assert [r.target for r in records] == ["src/x.py", ".github/ci.yml"]
    check = check_files_inspected(
        records, ["./src/x.py", ".github/./ci.yml"])
    assert check["discrepancy"] is False


@pytest.mark.parametrize("target", ["../secret.py", "a/../../secret.py",
                                    "..", "."])
def test_traversal_escape_target_refused(target):
    with pytest.raises(DiagnosticsRefused) as exc:
        validate_action_log([act(0, "read", target)])
    assert str(exc.value) == "action-target-invalid"


def test_authenticated_log_provenance_claim_refused():
    with pytest.raises(DiagnosticsRefused) as exc:
        build_diagnostic_record(
            session=session(), actions=LL56_LOG,
            files_inspected=["src/x.py"], log_provenance="authenticated")
    assert str(exc.value) == "log-provenance-unsupported"
