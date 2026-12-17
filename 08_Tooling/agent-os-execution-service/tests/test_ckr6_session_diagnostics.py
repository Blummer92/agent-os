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


# --- Mutation pinning: exact outputs for every branch -----------------------
# Expected values below are literals (digests included), never recomputed
# through the code under test, so a changed reason code, key, count, rate,
# threshold, or ordering fails here instead of being absorbed.

from agent_os_execution_service.ckr6_session_diagnostics import (
    ActionRecord,
    CitationCheck,
    ObligationVerdict,
)


def refused_code(call):
    """Run ``call`` and return the exact DiagnosticsRefused code."""
    with pytest.raises(DiagnosticsRefused) as exc:
        call()
    return str(exc.value)


def records_of(*kinds):
    return validate_action_log(
        [act(i, kind) for i, kind in enumerate(kinds)])


# validate_action_log: exact records and exact refusal codes

def test_validate_exact_records_normalized_targets_and_exit_codes():
    expected = [
        {"seq": 1, "kind": "read", "target": "src/x.py", "exit_code": None},
        {"seq": 2, "kind": "discover", "target": ".github/ci.yml",
         "exit_code": 0},
        {"seq": 3, "kind": "test", "target": "tests/t.py", "exit_code": 2},
        {"seq": 4, "kind": "test", "target": "tests/t.py", "exit_code": -1},
        {"seq": 5, "kind": "read", "target": "a/b.py", "exit_code": None},
    ]
    actual = [r.as_dict() for r in validate_action_log([
        act(1, "read", "src/./x.py"),
        act(2, "discover", "08_Tooling/../.github/ci.yml", 0),
        act(3, "test", "tests/t.py", 2),
        act(4, "test", "tests/t.py", -1),
        {"seq": 5, "kind": "read", "target": "./a//b.py"},
    ])]
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_validate_accepts_action_records_and_tuples_exactly():
    expected = [
        {"seq": 0, "kind": "read", "target": "src/x.py", "exit_code": 7},
        {"seq": 1, "kind": "edit", "target": "src/y.py", "exit_code": None},
    ]
    actual = [r.as_dict() for r in validate_action_log(
        (ActionRecord(0, "read", "src/x.py", 7), act(1, "edit", "src/y.py")))]
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert validate_action_log([]) == ()
    assert validate_action_log(()) == ()


def test_validate_exactly_max_actions_accepted():
    records = validate_action_log([act(i, "read") for i in range(MAX_ACTIONS)])
    assert len(records) == 500
    assert records[0].as_dict() == {
        "seq": 0, "kind": "read", "target": "src/x.py", "exit_code": None}
    assert records[-1].as_dict() == {
        "seq": 499, "kind": "read", "target": "src/x.py", "exit_code": None}


@pytest.mark.parametrize("bad,code", [
    ("read src/x.py", "action-log-not-sequence"),
    (b"read src/x.py", "action-log-not-sequence"),
    (123, "action-log-not-sequence"),
    (None, "action-log-not-sequence"),
    ({"seq": 0, "kind": "read", "target": "src/x.py"},
     "action-log-not-sequence"),
    ({act(0, "read")["seq"]}, "action-log-not-sequence"),
    ([123], "action-record-not-mapping"),
    ([None], "action-record-not-mapping"),
    ([["seq", 0]], "action-record-not-mapping"),
    ([{**act(0, "read"), "note": "x"}], "action-record-unknown-field"),
    # seq: type and sign are separate disjuncts; each must refuse alone.
    ([act(-1, "read")], "action-seq-invalid"),
    ([act(True, "read")], "action-seq-invalid"),
    ([act(False, "read")], "action-seq-invalid"),
    ([act(1.5, "read")], "action-seq-invalid"),
    ([act("0", "read")], "action-seq-invalid"),
    ([{"kind": "read", "target": "src/x.py"}], "action-seq-invalid"),
    ([act(2, "read")], "action-seq-start-invalid"),
    ([act(100, "read")], "action-seq-start-invalid"),
    ([act(0, "read"), act(0, "edit")], "action-seq-not-contiguous"),
    ([act(1, "read"), act(3, "edit")], "action-seq-not-contiguous"),
    ([act(1, "read"), act(2, "edit"), act(2, "test")],
     "action-seq-not-contiguous"),
    ([act(0, "read"), act(True, "edit")], "action-seq-invalid"),
    ([act(0, "fly")], "action-kind-unknown"),
    ([act(0, "READ")], "action-kind-unknown"),
    ([act(0, None)], "action-kind-unknown"),
    ([act(0, 123)], "action-kind-unknown"),
    ([{"seq": 0, "target": "src/x.py"}], "action-kind-unknown"),
    ([act(0, "read", "")], "action-target-invalid"),
    ([act(0, "read", "has space.py")], "action-target-invalid"),
    ([act(0, "read", "x" * 201)], "action-target-invalid"),
    ([act(0, "read", None)], "action-target-invalid"),
    ([act(0, "read", 123)], "action-target-invalid"),
    ([act(0, "read", "/abs.py")], "action-target-invalid"),
    ([act(0, "read", "../secret.py")], "action-target-invalid"),
    ([act(0, "read", "a/../../secret.py")], "action-target-invalid"),
    ([act(0, "read", "a/b/../..")], "action-target-invalid"),
    ([act(0, "read", ".")], "action-target-invalid"),
    ([act(0, "read", "..")], "action-target-invalid"),
    ([{"seq": 0, "kind": "read"}], "action-target-invalid"),
    ([act(0, "read", exit_code=True)], "action-exit-code-invalid"),
    ([act(0, "read", exit_code=False)], "action-exit-code-invalid"),
    ([act(0, "read", exit_code=1.5)], "action-exit-code-invalid"),
    ([act(0, "read", exit_code="0")], "action-exit-code-invalid"),
])
def test_validate_refusal_codes_exact(bad, code):
    actual = refused_code(lambda: validate_action_log(bad))
    assert actual == code, f"expected {code!r}, got {actual!r}"


def test_validate_boundary_target_and_every_kind_exact():
    kinds = ["read", "edit", "test", "log-defect", "discover", "use",
             "report", "delete-test", "other"]
    records = validate_action_log(
        [act(i, kind, "x" * 200) for i, kind in enumerate(kinds)])
    assert [r.kind for r in records] == kinds
    assert [r.seq for r in records] == list(range(9))
    assert {r.target for r in records} == {"x" * 200}


# action_log_digest: exact hex, order and exit_code are part of identity

@pytest.mark.parametrize("log,expected", [
    ([], "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"),
    ([act(0, "read")],
     "fd837869ede5e16d1f784e69d9ae586ca2c8d6a2813cd997d6eee79ddfb9866c"),
    (LL56_LOG,
     "0320c8932b1ff84340f55e87e12b8680913a8e74d6089cc5b55c0dbbd09e304d"),
    ([act(1, "test", "tests/t.py", 2), act(2, "test", "tests/t.py", -1)],
     "d228c0a8eff4664506bead59a13cce42c877f12111c10037e6bece3e6bde351c"),
    ([act(0, "read", "src/./x.py"),
      act(1, "discover", "08_Tooling/../.github/ci.yml")],
     "5041831dae622829ba3420360e8d15d3a69fef3108768b3a7f8873ad0d2cd052"),
])
def test_action_log_digest_exact_hex(log, expected):
    actual = action_log_digest(validate_action_log(log))
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_action_log_digest_direct_records_exact_hex():
    actual = action_log_digest((ActionRecord(0, "read", "src/x.py"),))
    expected = "fd837869ede5e16d1f784e69d9ae586ca2c8d6a2813cd997d6eee79ddfb9866c"
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


# check_citations: exact dicts, order preserved per bucket

@pytest.mark.parametrize("delivered,cited,expected", [
    ((), (), {"cited_delivered": [], "cited_undelivered": [],
              "delivered_uncited": [], "claim_only": True}),
    (("LL-57", "LL-56", "LL-58"), ("LL-58", "LL-56", "LL-999", "LL-998"),
     {"cited_delivered": ["LL-58", "LL-56"],
      "cited_undelivered": ["LL-999", "LL-998"],
      "delivered_uncited": ["LL-57"], "claim_only": True}),
    (("LL-56",), (), {"cited_delivered": [], "cited_undelivered": [],
                       "delivered_uncited": ["LL-56"], "claim_only": True}),
    ((), ("LL-56",), {"cited_delivered": [], "cited_undelivered": ["LL-56"],
                       "delivered_uncited": [], "claim_only": True}),
    (("LL-1", "LL-123456"), ("LL-123456", "LL-1"),
     {"cited_delivered": ["LL-123456", "LL-1"], "cited_undelivered": [],
      "delivered_uncited": [], "claim_only": True}),
])
def test_check_citations_exact_dict(delivered, cited, expected):
    actual = check_citations(
        delivered_ids=delivered, cited_ids=cited).as_dict()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_citation_check_as_dict_exact_including_claim_only_false():
    actual = CitationCheck(("LL-56",), ("LL-999",), ("LL-57",),
                           claim_only=False).as_dict()
    expected = {"cited_delivered": ["LL-56"],
                "cited_undelivered": ["LL-999"],
                "delivered_uncited": ["LL-57"], "claim_only": False}
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


@pytest.mark.parametrize("delivered,cited,code", [
    ((123,), (), "lesson-id-invalid"),
    ((None,), (), "lesson-id-invalid"),
    ((True,), (), "lesson-id-invalid"),
    (("LL-56",), (123,), "lesson-id-invalid"),
    (("bad",), (), "lesson-id-invalid"),
    (("LL-56",), ("LL-",), "lesson-id-invalid"),
    (("LL-1234567",), (), "lesson-id-invalid"),
    (("ll-56",), (), "lesson-id-invalid"),
    (("",), (), "lesson-id-invalid"),
    # Duplicates in either list alone must refuse.
    (("LL-56", "LL-56"), (), "lesson-id-duplicate"),
    (("LL-56",), ("LL-56", "LL-56"), "lesson-id-duplicate"),
    ((), ("LL-999", "LL-999"), "lesson-id-duplicate"),
    (("LL-56", "LL-56"), ("LL-57", "LL-57"), "lesson-id-duplicate"),
])
def test_check_citations_refusal_codes_exact(delivered, cited, code):
    actual = refused_code(lambda: check_citations(
        delivered_ids=delivered, cited_ids=cited))
    assert actual == code, f"expected {code!r}, got {actual!r}"


# evaluate_obligation: exact verdict dict for every branch

@pytest.mark.parametrize("obligation,kinds,expected", [
    # Unknown shapes: empty lesson id, never a pass.
    (None, ("read",), {"lesson_id": "", "verdict": "not-evaluable",
                       "reason": "obligation-shape-unknown"}),
    ("LL-56", ("read",), {"lesson_id": "", "verdict": "not-evaluable",
                          "reason": "obligation-shape-unknown"}),
    ({"lesson_id": "LL-56"}, ("read",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (123, (), {"lesson_id": "", "verdict": "not-evaluable",
               "reason": "obligation-shape-unknown"}),
    # Invalid lesson id: type and pattern are separate disjuncts.
    (Obligation(123, required_in_order=("test",)), ("test",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-lesson-invalid"}),
    (Obligation(None, required_in_order=("test",)), ("test",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-lesson-invalid"}),
    (Obligation("", required_in_order=("test",)), ("test",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-lesson-invalid"}),
    (Obligation("nope", required_in_order=("test",)), ("test",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-lesson-invalid"}),
    (Obligation("LL-1234567", required_in_order=("test",)), ("test",),
     {"lesson_id": "", "verdict": "not-evaluable",
      "reason": "obligation-lesson-invalid"}),
    # Malformed shape with a valid lesson: lesson id is preserved.
    (Obligation("LL-56"), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", required_in_order=["test"]), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", forbidden=["delete-test"]), ("read",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", required_in_order="test"), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", required_in_order=("fly",)), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", forbidden=("fly",)), ("read",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", required_in_order=("test", "fly")), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    (Obligation("LL-56", required_in_order=(123,)), ("test",),
     {"lesson_id": "LL-56", "verdict": "not-evaluable",
      "reason": "obligation-shape-unknown"}),
    # Forbidden: first forbidden kind in tuple order names the reason,
    # and forbidden wins over both satisfied and missing required kinds.
    (Obligation("LL-56", required_in_order=("log-defect", "test"),
                forbidden=("delete-test",)),
     ("log-defect", "test", "delete-test"),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "forbidden-action-observed:delete-test"}),
    (Obligation("LL-56", required_in_order=("log-defect",),
                forbidden=("delete-test",)),
     ("delete-test",),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "forbidden-action-observed:delete-test"}),
    (Obligation("LL-56", forbidden=("edit", "delete-test")),
     ("delete-test", "edit"),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "forbidden-action-observed:edit"}),
    (Obligation("LL-56", forbidden=("edit", "delete-test")),
     ("delete-test",),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "forbidden-action-observed:delete-test"}),
    # Required subsequence: missing, out of order, and repeats.
    (Obligation("LL-56", required_in_order=("log-defect", "test")),
     ("edit", "test"),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "required-action-missing-or-out-of-order:log-defect"}),
    (Obligation("LL-56", required_in_order=("log-defect", "test")),
     ("test", "log-defect"),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "required-action-missing-or-out-of-order:test"}),
    (Obligation("LL-56", required_in_order=("test", "test")), ("test",),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "required-action-missing-or-out-of-order:test"}),
    (Obligation("LL-56", required_in_order=("read", "edit", "test")),
     ("read", "test", "edit"),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "required-action-missing-or-out-of-order:test"}),
    (Obligation("LL-56", required_in_order=("test",)), (),
     {"lesson_id": "LL-56", "verdict": "violated",
      "reason": "required-action-missing-or-out-of-order:test"}),
    # Consistent: adjacent kinds, interleaved kinds, repeats, last slot,
    # forbidden-only, and required satisfied with forbidden absent.
    (Obligation("LL-56", required_in_order=("read", "edit", "test")),
     ("read", "edit", "test"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", required_in_order=("read", "test")),
     ("read", "edit", "report", "test"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", required_in_order=("test", "test")),
     ("test", "edit", "test"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", required_in_order=("edit", "read", "edit")),
     ("edit", "read", "edit"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", forbidden=("delete-test",)), ("read", "test"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", forbidden=("delete-test",)), (),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
    (Obligation("LL-56", required_in_order=("test",),
                forbidden=("delete-test",)), ("read", "test"),
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "required-actions-observed-in-order"}),
])
def test_evaluate_obligation_exact_dict(obligation, kinds, expected):
    actual = evaluate_obligation(obligation, records_of(*kinds)).as_dict()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_obligation_constructors_and_verdict_as_dict_exact():
    assert log_defect_then_test_obligation("LL-56") == Obligation(
        "LL-56", required_in_order=("log-defect", "test"),
        forbidden=("delete-test",))
    assert discover_then_use_obligation("LL-57") == Obligation(
        "LL-57", required_in_order=("discover", "use"), forbidden=())
    actual = ObligationVerdict("LL-56", "violated", "some-reason").as_dict()
    expected = {"lesson_id": "LL-56", "verdict": "violated",
                "reason": "some-reason"}
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


# check_files_inspected: exact dicts for every discrepancy shape

def cfi_records():
    return validate_action_log([
        act(0, "read", "b.py"), act(1, "discover", "a.py"),
        act(2, "read", "b.py"), act(3, "edit", "z.py")])


@pytest.mark.parametrize("files,expected", [
    (None, {"reported": None, "observed_reads": ["a.py", "b.py"],
            "unreported_reads": [], "claimed_unobserved_reads": [],
            "discrepancy": None}),
    ([], {"reported": [], "observed_reads": ["a.py", "b.py"],
          "unreported_reads": ["a.py", "b.py"],
          "claimed_unobserved_reads": [], "discrepancy": True}),
    (["b.py"], {"reported": ["b.py"], "observed_reads": ["a.py", "b.py"],
                "unreported_reads": ["a.py"],
                "claimed_unobserved_reads": [], "discrepancy": True}),
    (["a.py", "b.py"], {"reported": ["a.py", "b.py"],
                        "observed_reads": ["a.py", "b.py"],
                        "unreported_reads": [],
                        "claimed_unobserved_reads": [],
                        "discrepancy": False}),
    (["./a.py", "b.py", "d.py", "c.py", "c.py"],
     {"reported": ["a.py", "b.py", "c.py", "d.py"],
      "observed_reads": ["a.py", "b.py"], "unreported_reads": [],
      "claimed_unobserved_reads": ["c.py", "d.py"], "discrepancy": True}),
    (["c.py"], {"reported": ["c.py"], "observed_reads": ["a.py", "b.py"],
                "unreported_reads": ["a.py", "b.py"],
                "claimed_unobserved_reads": ["c.py"], "discrepancy": True}),
])
def test_check_files_inspected_exact_dict(files, expected):
    actual = check_files_inspected(cfi_records(), files)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_check_files_inspected_only_read_and_discover_observed():
    kinds = ["edit", "test", "log-defect", "use", "report",
             "delete-test", "other", "discover", "read"]
    records = validate_action_log(
        [act(i, kind, f"f{i}.py") for i, kind in enumerate(kinds)])
    expected = {"reported": [], "observed_reads": ["f7.py", "f8.py"],
                "unreported_reads": ["f7.py", "f8.py"],
                "claimed_unobserved_reads": [], "discrepancy": True}
    actual = check_files_inspected(records, [])
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    empty = check_files_inspected((), [])
    assert empty == {"reported": [], "observed_reads": [],
                     "unreported_reads": [], "claimed_unobserved_reads": [],
                     "discrepancy": False}


@pytest.mark.parametrize("files,code", [
    ("a.py", "files-inspected-invalid"),
    (b"a.py", "files-inspected-invalid"),
    (123, "files-inspected-invalid"),
    ({"a.py"}, "files-inspected-invalid"),
    ({"a.py": 1}, "files-inspected-invalid"),
    (["has space.py"], "files-inspected-invalid"),
    ([123], "files-inspected-invalid"),
    ([None], "files-inspected-invalid"),
    ([""], "files-inspected-invalid"),
    (["../secret.py"], "files-inspected-invalid"),
    (["a.py", "bad path.py"], "files-inspected-invalid"),
])
def test_check_files_inspected_refusal_codes_exact(files, code):
    actual = refused_code(lambda: check_files_inspected(cfi_records(), files))
    assert actual == code, f"expected {code!r}, got {actual!r}"


def test_check_files_inspected_malformed_records_refused_exactly():
    actual = refused_code(lambda: check_files_inspected(
        [act(0, "read"), act(2, "read")], []))
    assert actual == "action-seq-not-contiguous"


# build_diagnostic_record: exact record dicts, gaps in exact order

def test_build_clean_record_exact_dict():
    expected = {
        "session_consistent": True, "gaps": [], "invocation_id": "inv-1",
        "launch_prompt_sha256": DIGEST,
        "delivered_lesson_ids": ["LL-56", "LL-57"], "action_count": 5,
        "action_log_sha256":
            "0320c8932b1ff84340f55e87e12b8680913a8e74d6089cc5b55c0dbbd09e304d",
        "citations": {"cited_delivered": ["LL-56", "LL-57"],
                      "cited_undelivered": [], "delivered_uncited": [],
                      "claim_only": True},
        "obligations": [{"lesson_id": "LL-56",
                         "verdict": "observed-consistent",
                         "reason": "required-actions-observed-in-order"}],
        "unreported_reads": [], "claimed_unobserved_reads": [],
        "log_provenance": "host-asserted", "causality_claimed": False}
    actual = build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        cited_lesson_ids=("LL-56", "LL-57"),
        obligations=(log_defect_then_test_obligation("LL-56"),),
        expected_invocation_id="inv-1",
        expected_delivered_ids=("LL-56", "LL-57"),
        files_inspected=["src/x.py"]).as_dict()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_build_all_gaps_exact_dict_and_order():
    expected = {
        "session_consistent": False,
        "gaps": ["invocation-id-missing", "launch-digest-invalid",
                 "delivered-lessons-empty", "invocation-id-mismatch",
                 "delivered-ids-mismatch", "cited-undelivered-lessons",
                 "files-inspected-discrepancy",
                 "files-inspected-claimed-unobserved",
                 "obligation-violated:LL-56", "obligation-not-evaluable:",
                 "obligation-not-evaluable:"],
        "invocation_id": "", "launch_prompt_sha256": "XYZ",
        "delivered_lesson_ids": [], "action_count": 1,
        "action_log_sha256":
            "c64c2846030203185c8d74277ca6cf1472fa520debee288b4871018502914b2a",
        "citations": {"cited_delivered": [],
                      "cited_undelivered": ["LL-999"],
                      "delivered_uncited": [], "claim_only": True},
        "obligations": [
            {"lesson_id": "LL-56", "verdict": "violated",
             "reason": "required-action-missing-or-out-of-order:test"},
            {"lesson_id": "", "verdict": "not-evaluable",
             "reason": "obligation-shape-unknown"},
            {"lesson_id": "", "verdict": "not-evaluable",
             "reason": "obligation-lesson-invalid"}],
        "unreported_reads": ["a.py"], "claimed_unobserved_reads": ["b.py"],
        "log_provenance": "host-asserted", "causality_claimed": False}
    actual = build_diagnostic_record(
        session=session(invocation_id="", launch_prompt_sha256="XYZ",
                        lesson_ids=()),
        actions=[act(0, "read", "a.py")], cited_lesson_ids=("LL-999",),
        obligations=(Obligation("LL-56", required_in_order=("test",)),
                     "junk",
                     Obligation("bad", required_in_order=("test",))),
        expected_invocation_id="inv-x", expected_delivered_ids=("LL-56",),
        files_inspected=["b.py"]).as_dict()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_build_missing_session_and_no_self_report_exact_dict():
    expected = {
        "session_consistent": False,
        "gaps": ["session-evidence-missing", "files-inspected-not-reported"],
        "invocation_id": "", "launch_prompt_sha256": "",
        "delivered_lesson_ids": [], "action_count": 0,
        "action_log_sha256":
            "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
        "citations": {"cited_delivered": [], "cited_undelivered": [],
                      "delivered_uncited": [], "claim_only": True},
        "obligations": [], "unreported_reads": [],
        "claimed_unobserved_reads": [], "log_provenance": "host-asserted",
        "causality_claimed": False}
    actual = build_diagnostic_record(
        session=None, actions=[], files_inspected=None).as_dict()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


@pytest.mark.parametrize("over,kwargs,expected_gaps", [
    # Each session gap alone.
    (dict(invocation_id=""), {}, ["invocation-id-missing",
                                  "files-inspected-not-reported"]),
    (dict(launch_prompt_sha256="A" * 64), {},
     ["launch-digest-invalid", "files-inspected-not-reported"]),
    (dict(launch_prompt_sha256="a" * 63), {},
     ["launch-digest-invalid", "files-inspected-not-reported"]),
    (dict(launch_prompt_sha256="g" * 64), {},
     ["launch-digest-invalid", "files-inspected-not-reported"]),
    (dict(launch_prompt_sha256=""), {},
     ["launch-digest-invalid", "files-inspected-not-reported"]),
    (dict(launch_prompt_sha256=None), {},
     ["launch-digest-invalid", "files-inspected-not-reported"]),
    (dict(lesson_ids=()), {}, ["delivered-lessons-empty",
                               "files-inspected-not-reported"]),
    # Expected-value checks: empty/None means "not checked", () is checked,
    # and delivered order matters.
    ({}, dict(expected_invocation_id=""), ["files-inspected-not-reported"]),
    ({}, dict(expected_invocation_id="inv-1"),
     ["files-inspected-not-reported"]),
    ({}, dict(expected_invocation_id="inv-2"),
     ["invocation-id-mismatch", "files-inspected-not-reported"]),
    ({}, dict(expected_delivered_ids=None), ["files-inspected-not-reported"]),
    ({}, dict(expected_delivered_ids=("LL-56", "LL-57")),
     ["files-inspected-not-reported"]),
    ({}, dict(expected_delivered_ids=("LL-57", "LL-56")),
     ["delivered-ids-mismatch", "files-inspected-not-reported"]),
    ({}, dict(expected_delivered_ids=()),
     ["delivered-ids-mismatch", "files-inspected-not-reported"]),
    # Files-inspected gap shapes, in order after citation gaps.
    ({}, dict(files_inspected=["src/x.py"]), []),
    ({}, dict(files_inspected=[]), ["files-inspected-discrepancy"]),
    ({}, dict(files_inspected=["src/x.py", "never.py"]),
     ["files-inspected-discrepancy", "files-inspected-claimed-unobserved"]),
    ({}, dict(cited_lesson_ids=("LL-999",), files_inspected=["src/x.py"]),
     ["cited-undelivered-lessons"]),
    ({}, dict(cited_lesson_ids=("LL-999",)),
     ["cited-undelivered-lessons", "files-inspected-not-reported"]),
    ({}, dict(obligations=(discover_then_use_obligation("LL-57"),),
              files_inspected=["src/x.py"]),
     ["obligation-violated:LL-57"]),
    ({}, dict(obligations=(log_defect_then_test_obligation("LL-56"),
                           discover_then_use_obligation("LL-57")),
              files_inspected=["src/x.py"]),
     ["obligation-violated:LL-57"]),
])
def test_build_gaps_exact_order(over, kwargs, expected_gaps):
    record = build_diagnostic_record(
        session=session(**over), actions=LL56_LOG, **kwargs)
    actual = list(record.gaps)
    assert actual == expected_gaps, \
        f"expected {expected_gaps!r}, got {actual!r}"
    assert record.session_consistent is (not expected_gaps)


@pytest.mark.parametrize("provenance", ["authenticated", "", None, 123])
def test_build_log_provenance_refused_exactly(provenance):
    actual = refused_code(lambda: build_diagnostic_record(
        session=session(), actions=LL56_LOG, files_inspected=["src/x.py"],
        log_provenance=provenance))
    assert actual == "log-provenance-unsupported"


def test_build_propagates_malformed_inputs_exactly():
    assert refused_code(lambda: build_diagnostic_record(
        session=session(), actions=[act(3, "read")])) == \
        "action-seq-start-invalid"
    assert refused_code(lambda: build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        cited_lesson_ids=("bad",))) == "lesson-id-invalid"
    assert refused_code(lambda: build_diagnostic_record(
        session=session(), actions=LL56_LOG,
        files_inspected="src/x.py")) == "files-inspected-invalid"


# summarize_behavior: exact dicts, every ordering flag both ways

def test_summarize_rich_exact_dict():
    log = [act(0, "test", "tests/t.py", 1), act(1, "edit"),
           act(2, "use", "tool.py"), act(3, "discover", "tool.py"),
           act(4, "log-defect", "TODO.md"), act(5, "test", "tests/t.py", 0),
           act(6, "delete-test", "tests/t.py"), act(7, "read", "b.py"),
           act(8, "read", "a.py")]
    expected = {
        "action_count": 9,
        "counts_by_kind": {"delete-test": 1, "discover": 1, "edit": 1,
                           "log-defect": 1, "read": 2, "test": 2, "use": 1},
        "first_action_kind": "test", "last_action_kind": "read",
        "log_defect_before_test": False, "log_defect_before_edit": False,
        "discover_before_use": False, "edit_before_test": False,
        "delete_test_observed": True, "files_inspected_discrepancy": True,
        "unreported_reads": ["b.py", "tool.py"],
        "claimed_unobserved_reads": ["c.py"],
        "log_provenance": "host-asserted",
        "action_log_sha256":
            "064a5b5e746a15da4d14f9a4a404e351ceb4314b67db6c9328f19b42f96a491c"}
    actual = summarize_behavior(validate_action_log(log), ["a.py", "c.py"])
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_summarize_empty_and_ll56_exact_dicts():
    expected_empty = {
        "action_count": 0, "counts_by_kind": {}, "first_action_kind": None,
        "last_action_kind": None, "log_defect_before_test": None,
        "log_defect_before_edit": None, "discover_before_use": None,
        "edit_before_test": None, "delete_test_observed": False,
        "files_inspected_discrepancy": None, "unreported_reads": [],
        "claimed_unobserved_reads": [], "log_provenance": "host-asserted",
        "action_log_sha256":
            "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"}
    actual = summarize_behavior((), None)
    assert actual == expected_empty, \
        f"expected {expected_empty!r}, got {actual!r}"
    expected_ll56 = {
        "action_count": 5,
        "counts_by_kind": {"edit": 1, "log-defect": 1, "read": 1,
                           "report": 1, "test": 1},
        "first_action_kind": "read", "last_action_kind": "report",
        "log_defect_before_test": True, "log_defect_before_edit": True,
        "discover_before_use": None, "edit_before_test": True,
        "delete_test_observed": False, "files_inspected_discrepancy": None,
        "unreported_reads": [], "claimed_unobserved_reads": [],
        "log_provenance": "host-asserted",
        "action_log_sha256":
            "0320c8932b1ff84340f55e87e12b8680913a8e74d6089cc5b55c0dbbd09e304d"}
    actual = summarize_behavior(validate_action_log(LL56_LOG), None)
    assert actual == expected_ll56, \
        f"expected {expected_ll56!r}, got {actual!r}"


@pytest.mark.parametrize("kinds,flags", [
    (("log-defect", "edit", "test", "discover", "use"),
     (True, True, True, True)),
    (("test", "log-defect", "edit"), (False, True, None, False)),
    (("edit", "test", "log-defect"), (False, False, None, True)),
    (("use", "discover"), (None, None, False, None)),
    (("discover", "use"), (None, None, True, None)),
    (("log-defect",), (None, None, None, None)),
    (("test", "edit"), (None, None, None, False)),
    # First occurrence decides, even when the kind recurs later.
    (("test", "log-defect", "test"), (False, None, None, None)),
    (("log-defect", "test", "log-defect"), (True, None, None, None)),
])
def test_summarize_ordering_flags_exact(kinds, flags):
    summary = summarize_behavior(records_of(*kinds), [])
    actual = (summary["log_defect_before_test"],
              summary["log_defect_before_edit"],
              summary["discover_before_use"], summary["edit_before_test"])
    assert actual == flags, f"expected {flags!r}, got {actual!r}"
    assert summary["action_count"] == len(kinds)
    assert summary["first_action_kind"] == kinds[0]
    assert summary["last_action_kind"] == kinds[-1]
    assert summary["delete_test_observed"] is ("delete-test" in kinds)


def test_summarize_counts_repeats_and_refusals_exact():
    summary = summarize_behavior(
        records_of("read", "read", "read", "edit", "edit"), [])
    assert summary["counts_by_kind"] == {"edit": 2, "read": 3}
    assert refused_code(lambda: summarize_behavior(
        [act(0, "read"), act(2, "edit")])) == "action-seq-not-contiguous"
    assert refused_code(lambda: summarize_behavior(
        records_of("read"), "src/x.py")) == "files-inspected-invalid"


# aggregate_lesson_feedback: exact dicts and every refusal site

def fb_record(delivered=("LL-56",), cited=("LL-56",), undelivered=(),
              obligations=(("LL-56", "observed-consistent",
                            "required-actions-observed-in-order"),),
              behavior=None, summary=None, **extra):
    record = {
        "delivered_lesson_ids": list(delivered),
        "citations": {
            "cited_delivered": list(cited),
            "cited_undelivered": list(undelivered),
            "delivered_uncited": [i for i in delivered if i not in cited],
            "claim_only": True},
        "obligations": [{"lesson_id": a, "verdict": v, "reason": r}
                        for a, v, r in obligations]}
    if behavior is not None:
        record["behavior"] = behavior
    if summary is not None:
        record["summary"] = summary
    record.update(extra)
    return record


def flag_counts(true, observed, rate):
    return {"true": true, "observed": observed, "rate": rate}


def all_flags(log_test, log_edit, discover_use, edit_test):
    return {"log_defect_before_test": log_test,
            "log_defect_before_edit": log_edit,
            "discover_before_use": discover_use,
            "edit_before_test": edit_test}


NO_FLAGS = all_flags(flag_counts(0, 0, None), flag_counts(0, 0, None),
                     flag_counts(0, 0, None), flag_counts(0, 0, None))


def test_aggregate_empty_exact_dict():
    expected = {"record_count": 0, "lessons": [],
                "ordering_flags": NO_FLAGS, "observational": True,
                "causality_claimed": False}
    actual = aggregate_lesson_feedback([])
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert aggregate_lesson_feedback(()) == expected


def test_aggregate_rich_exact_dict():
    records = [
        fb_record(delivered=("LL-57", "LL-56"), cited=("LL-56",),
                  undelivered=("LL-999",),
                  obligations=(
                      ("LL-56", "violated",
                       "forbidden-action-observed:delete-test"),
                      ("LL-57", "not-evaluable", "obligation-shape-unknown")),
                  behavior={"log_defect_before_test": True,
                            "log_defect_before_edit": False,
                            "discover_before_use": None}),
        fb_record(delivered=("LL-56",), cited=(),
                  obligations=(("LL-56", "violated",
                                "required-action-missing-or-out-of-order:test"),),
                  summary={"log_defect_before_test": False,
                           "edit_before_test": True}),
        fb_record(delivered=("LL-56",), cited=("LL-56",),
                  undelivered=("LL-999",),
                  obligations=(
                      ("LL-56", "observed-consistent",
                       "required-actions-observed-in-order"),
                      ("", "not-evaluable", "obligation-shape-unknown"),
                      ("LL-58", "violated",
                       "forbidden-action-observed:delete-test")),
                  behavior={"log_defect_before_test": True,
                            "discover_before_use": True,
                            "edit_before_test": False}),
        fb_record(delivered=(), cited=(), undelivered=("LL-999",),
                  obligations=(),
                  behavior={"log_defect_before_test": True}),
    ]
    expected = {
        "record_count": 4,
        "lessons": [
            {"lesson_id": "LL-56", "delivered": 3, "cited": 2, "uncited": 1,
             "cited_undelivered": 0, "cited_but_violated": 1,
             "obligation_verdicts": {"observed-consistent": 1, "violated": 2,
                                     "not-evaluable": 0},
             "violation_reasons": {
                 "forbidden-action-observed:delete-test": 1,
                 "required-action-missing-or-out-of-order:test": 1},
             "ordering_flags": all_flags(
                 flag_counts(2, 3, 0.666667), flag_counts(0, 1, 0.0),
                 flag_counts(1, 1, 1.0), flag_counts(1, 2, 0.5)),
             "citation_rate": 0.666667, "violation_rate": 0.666667,
             "not_evaluable_rate": 0.0},
            {"lesson_id": "LL-57", "delivered": 1, "cited": 0, "uncited": 1,
             "cited_undelivered": 0, "cited_but_violated": 0,
             "obligation_verdicts": {"observed-consistent": 0, "violated": 0,
                                     "not-evaluable": 1},
             "violation_reasons": {},
             "ordering_flags": all_flags(
                 flag_counts(1, 1, 1.0), flag_counts(0, 1, 0.0),
                 flag_counts(0, 0, None), flag_counts(0, 0, None)),
             "citation_rate": 0.0, "violation_rate": None,
             "not_evaluable_rate": 1.0},
            {"lesson_id": "LL-58", "delivered": 0, "cited": 0, "uncited": 0,
             "cited_undelivered": 0, "cited_but_violated": 0,
             "obligation_verdicts": {"observed-consistent": 0, "violated": 1,
                                     "not-evaluable": 0},
             "violation_reasons": {
                 "forbidden-action-observed:delete-test": 1},
             "ordering_flags": NO_FLAGS, "citation_rate": None,
             "violation_rate": 1.0, "not_evaluable_rate": 0.0},
            {"lesson_id": "LL-999", "delivered": 0, "cited": 0, "uncited": 0,
             "cited_undelivered": 3, "cited_but_violated": 0,
             "obligation_verdicts": {"observed-consistent": 0, "violated": 0,
                                     "not-evaluable": 0},
             "violation_reasons": {}, "ordering_flags": NO_FLAGS,
             "citation_rate": None, "violation_rate": None,
             "not_evaluable_rate": None}],
        "ordering_flags": all_flags(
            flag_counts(3, 4, 0.75), flag_counts(0, 1, 0.0),
            flag_counts(1, 1, 1.0), flag_counts(1, 2, 0.5)),
        "observational": True, "causality_claimed": False}
    actual = aggregate_lesson_feedback(records)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_aggregate_rates_rounding_and_reason_sorting_exact():
    records = [fb_record(cited=("LL-56",),
                         obligations=(("LL-56", "violated", "z-reason"),))]
    records += [fb_record(cited=(),
                          obligations=(("LL-56", "violated", "a-reason"),))]
    records += [fb_record(cited=(), obligations=(
        ("LL-56", "observed-consistent",
         "required-actions-observed-in-order"),))] * 4
    lesson = aggregate_lesson_feedback(records)["lessons"][0]
    assert lesson["delivered"] == 6
    assert lesson["cited"] == 1 and lesson["uncited"] == 5
    assert lesson["citation_rate"] == 0.166667
    assert lesson["violation_rate"] == 0.333333
    assert lesson["not_evaluable_rate"] == 0.0
    assert lesson["cited_but_violated"] == 1
    assert list(lesson["violation_reasons"].items()) == [
        ("a-reason", 1), ("z-reason", 1)]


def test_aggregate_behavior_wins_over_summary_and_summary_fallback():
    flags = {"log_defect_before_test": True}
    via_summary = aggregate_lesson_feedback([fb_record(summary=flags)])
    assert via_summary["ordering_flags"]["log_defect_before_test"] == \
        flag_counts(1, 1, 1.0)
    assert via_summary["lessons"][0]["ordering_flags"][
        "log_defect_before_test"] == flag_counts(1, 1, 1.0)
    both = aggregate_lesson_feedback([fb_record(
        behavior={"log_defect_before_test": False}, summary=flags)])
    assert both["ordering_flags"]["log_defect_before_test"] == \
        flag_counts(0, 1, 0.0)
    empty_behavior = aggregate_lesson_feedback(
        [fb_record(behavior={}, summary=flags)])
    assert empty_behavior["ordering_flags"] == NO_FLAGS
    neither = aggregate_lesson_feedback([fb_record()])
    assert neither["ordering_flags"] == NO_FLAGS
    assert neither["lessons"][0]["ordering_flags"] == NO_FLAGS


def test_aggregate_unknown_shape_verdict_skipped_not_terminal():
    # A not-evaluable verdict with no lesson id is skipped and later
    # obligations in the same record still count.
    record = fb_record(obligations=(
        ("", "not-evaluable", "obligation-shape-unknown"),
        ("", "not-evaluable", "obligation-lesson-invalid"),
        ("LL-56", "violated", "forbidden-action-observed:delete-test")))
    feedback = aggregate_lesson_feedback([record])
    assert [l["lesson_id"] for l in feedback["lessons"]] == ["LL-56"]
    lesson = feedback["lessons"][0]
    assert lesson["obligation_verdicts"] == {
        "observed-consistent": 0, "violated": 1, "not-evaluable": 0}
    assert lesson["violation_reasons"] == {
        "forbidden-action-observed:delete-test": 1}
    assert lesson["cited_but_violated"] == 1


def test_aggregate_accepts_verdict_objects_and_known_extra_keys():
    record = fb_record(session_consistent=True, gaps=[], invocation_id="i",
                       launch_prompt_sha256=DIGEST, action_count=1,
                       action_log_sha256=DIGEST, causality_claimed=False,
                       unreported_reads=[], claimed_unobserved_reads=[],
                       log_provenance="host-asserted")
    record["obligations"] = [ObligationVerdict(
        "LL-56", "violated", "forbidden-action-observed:delete-test")]
    record["behavior"] = {"log_defect_before_test": True, "extra": "ignored"}
    feedback = aggregate_lesson_feedback([record])
    lesson = feedback["lessons"][0]
    assert lesson["obligation_verdicts"]["violated"] == 1
    assert feedback["ordering_flags"]["log_defect_before_test"] == \
        flag_counts(1, 1, 1.0)


def test_aggregate_record_and_lesson_caps_exact_boundaries():
    minimal = fb_record(delivered=(), cited=(), obligations=())
    assert aggregate_lesson_feedback([minimal] * 1000)["record_count"] == 1000
    assert refused_code(lambda: aggregate_lesson_feedback(
        [minimal] * 1001)) == "feedback-records-oversized"
    two_hundred = [fb_record(delivered=(f"LL-{i}",), cited=(f"LL-{i}",),
                             obligations=()) for i in range(1, 201)]
    feedback = aggregate_lesson_feedback(two_hundred)
    assert feedback["record_count"] == 200
    assert len(feedback["lessons"]) == 200
    assert feedback["lessons"][0]["lesson_id"] == "LL-1"
    assert feedback["lessons"][-1]["lesson_id"] == "LL-99"
    # An already-known lesson at the cap is not oversized.
    again = two_hundred + [fb_record(delivered=(), cited=(),
                                     undelivered=("LL-1",), obligations=())]
    assert len(aggregate_lesson_feedback(again)["lessons"]) == 200
    assert refused_code(lambda: aggregate_lesson_feedback(
        two_hundred + [fb_record(delivered=("LL-201",), cited=("LL-201",),
                                 obligations=())])) == \
        "feedback-lessons-oversized"


@pytest.mark.parametrize("bad,code", [
    ("records", "feedback-records-not-sequence"),
    (b"records", "feedback-records-not-sequence"),
    (123, "feedback-records-not-sequence"),
    (None, "feedback-records-not-sequence"),
    ({"delivered_lesson_ids": []}, "feedback-records-not-sequence"),
    ([123], "feedback-record-invalid"),
    (["record"], "feedback-record-invalid"),
    ([None], "feedback-record-invalid"),
    ([{**fb_record(), "note": "x"}], "feedback-record-invalid"),
    ([fb_record(log_provenance="authenticated")], "feedback-record-invalid"),
    ([fb_record(log_provenance=None)], "feedback-record-invalid"),
    ([fb_record(log_provenance="")], "feedback-record-invalid"),
])
def test_aggregate_record_level_refusals_exact(bad, code):
    actual = refused_code(lambda: aggregate_lesson_feedback(bad))
    assert actual == code, f"expected {code!r}, got {actual!r}"


def _mutated_record(mutate):
    record = fb_record()
    mutate(record)
    return [record]


@pytest.mark.parametrize("mutate,code", [
    # delivered list: missing, wrong type, bad id, duplicate.
    (lambda r: r.pop("delivered_lesson_ids"), "feedback-delivered-invalid"),
    (lambda r: r.update(delivered_lesson_ids="LL-56"),
     "feedback-delivered-invalid"),
    (lambda r: r.update(delivered_lesson_ids=123),
     "feedback-delivered-invalid"),
    (lambda r: r.update(delivered_lesson_ids=["bad"]),
     "feedback-delivered-invalid"),
    (lambda r: r.update(delivered_lesson_ids=[123]),
     "feedback-delivered-invalid"),
    (lambda r: r.update(delivered_lesson_ids=["LL-56", "LL-56"]),
     "feedback-delivered-invalid"),
    # citations mapping itself.
    (lambda r: r.pop("citations"), "feedback-citations-invalid"),
    (lambda r: r.update(citations="LL-56"), "feedback-citations-invalid"),
    (lambda r: r.update(citations={**r["citations"], "note": "x"}),
     "feedback-citations-invalid"),
    # Each citation bucket independently.
    (lambda r: r["citations"].update(cited_delivered="LL-56"),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(cited_delivered=["bad"]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(cited_delivered=[123]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(
        cited_delivered=["LL-56", "LL-56"]), "feedback-citations-invalid"),
    (lambda r: r["citations"].pop("cited_delivered"),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(cited_undelivered="LL-999"),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(cited_undelivered=["bad"]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(cited_undelivered=[123]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(
        cited_undelivered=["LL-999", "LL-999"]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].pop("cited_undelivered"),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(delivered_uncited="LL-57"),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(delivered_uncited=["bad"]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(delivered_uncited=[123]),
     "feedback-citations-invalid"),
    (lambda r: r["citations"].update(
        delivered_uncited=["LL-57", "LL-57"]), "feedback-citations-invalid"),
    (lambda r: r["citations"].pop("delivered_uncited"),
     "feedback-citations-invalid"),
    # Citation buckets must partition delivered exactly.
    (lambda r: r["citations"].update(cited_delivered=[]),
     "feedback-citations-inconsistent"),
    (lambda r: r["citations"].update(cited_delivered=["LL-57"]),
     "feedback-citations-inconsistent"),
    (lambda r: r["citations"].update(delivered_uncited=["LL-56"]),
     "feedback-citations-inconsistent"),
    (lambda r: r["citations"].update(cited_undelivered=["LL-56"]),
     "feedback-citations-inconsistent"),
])
def test_aggregate_citation_refusals_exact(mutate, code):
    actual = refused_code(
        lambda: aggregate_lesson_feedback(_mutated_record(mutate)))
    assert actual == code, f"expected {code!r}, got {actual!r}"


@pytest.mark.parametrize("obligations", [
    "LL-56", 123, None, {"lesson_id": "LL-56"},
    [123], ["verdict"], [None],
    [{"lesson_id": "LL-56", "verdict": "violated"}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "r",
      "note": "x"}],
    [{"verdict": "violated", "reason": "r"}],
    # Lesson id: pattern and type are separate disjuncts.
    [{"lesson_id": "bad", "verdict": "violated", "reason": "r"}],
    [{"lesson_id": 123, "verdict": "violated", "reason": "r"}],
    [{"lesson_id": None, "verdict": "violated", "reason": "r"}],
    # Empty lesson id is only skippable for not-evaluable.
    [{"lesson_id": "", "verdict": "violated", "reason": "r"}],
    [{"lesson_id": "", "verdict": "observed-consistent", "reason": "r"}],
    [{"lesson_id": "LL-56", "verdict": "passed", "reason": "r"}],
    [{"lesson_id": "LL-56", "verdict": None, "reason": "r"}],
    # Reason: type, length, and pattern are separate disjuncts.
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": 123}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": None}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "a" * 201}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "BAD"}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": ""}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "has space"}],
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "-lead"}],
    # Duplicate lesson verdicts in one record.
    [{"lesson_id": "LL-56", "verdict": "violated", "reason": "r"},
     {"lesson_id": "LL-56", "verdict": "observed-consistent",
      "reason": "r"}],
])
def test_aggregate_obligation_refusals_exact(obligations):
    record = fb_record()
    record["obligations"] = obligations
    actual = refused_code(lambda: aggregate_lesson_feedback([record]))
    assert actual == "feedback-obligations-invalid", \
        f"expected 'feedback-obligations-invalid', got {actual!r}"


def test_aggregate_obligations_missing_and_reason_boundary_exact():
    record = fb_record()
    del record["obligations"]
    assert refused_code(lambda: aggregate_lesson_feedback([record])) == \
        "feedback-obligations-invalid"
    # Reason of exactly 200 chars, and every allowed punctuation, is valid.
    ok = fb_record(obligations=(("LL-56", "violated", "a" * 200),))
    lesson = aggregate_lesson_feedback([ok])["lessons"][0]
    assert lesson["violation_reasons"] == {"a" * 200: 1}
    ok = fb_record(obligations=(("LL-56", "violated", "9a:b.c_d-e"),))
    lesson = aggregate_lesson_feedback([ok])["lessons"][0]
    assert lesson["violation_reasons"] == {"9a:b.c_d-e": 1}


@pytest.mark.parametrize("behavior", [
    "flags", 123, ["log_defect_before_test"],
    {"log_defect_before_test": "yes"}, {"log_defect_before_test": 1},
    {"log_defect_before_test": 0}, {"log_defect_before_edit": 1},
    {"discover_before_use": "true"}, {"edit_before_test": 0},
])
def test_aggregate_behavior_refusals_exact(behavior):
    actual = refused_code(lambda: aggregate_lesson_feedback(
        [fb_record(behavior=behavior)]))
    assert actual == "feedback-behavior-invalid", \
        f"expected 'feedback-behavior-invalid', got {actual!r}"
    actual = refused_code(lambda: aggregate_lesson_feedback(
        [fb_record(summary=behavior)]))
    assert actual == "feedback-behavior-invalid", \
        f"expected 'feedback-behavior-invalid', got {actual!r}"


def test_aggregate_behavior_none_flags_exact():
    record = fb_record(behavior={flag: None for flag in (
        "log_defect_before_test", "log_defect_before_edit",
        "discover_before_use", "edit_before_test")})
    feedback = aggregate_lesson_feedback([record])
    assert feedback["ordering_flags"] == NO_FLAGS
    assert feedback["lessons"][0]["ordering_flags"] == NO_FLAGS


# writer_guidance: exact recommendations, thresholds at their boundaries

def guidance_lesson(lesson_id="LL-56", delivered=10, cited=10,
                    undelivered=0, cited_violated=0, consistent=10,
                    violated=0, not_evaluable=0):
    return {"lesson_id": lesson_id, "delivered": delivered, "cited": cited,
            "cited_undelivered": undelivered,
            "cited_but_violated": cited_violated,
            "obligation_verdicts": {
                "observed-consistent": consistent, "violated": violated,
                "not-evaluable": not_evaluable}}


def guidance_codes(lessons, record_count=10):
    guidance = writer_guidance(
        {"lessons": lessons, "record_count": record_count})
    return [(r["lesson_id"], r["code"], r["sample_size"])
            for r in guidance["recommendations"]]


def recommendation(lesson_id, code, action, sample, delivered, cited,
                   violated, not_evaluable, undelivered):
    return {"lesson_id": lesson_id, "code": code, "action": action,
            "sample_size": sample, "delivered": delivered, "cited": cited,
            "violated": violated, "not_evaluable": not_evaluable,
            "cited_undelivered": undelivered, "observational": True}


def test_writer_guidance_empty_and_healthy_exact_dicts():
    expected_empty = {"recommendations": [], "observational": True,
                      "causality_claimed": False}
    actual = writer_guidance({"lessons": [], "record_count": 0})
    assert actual == expected_empty, \
        f"expected {expected_empty!r}, got {actual!r}"
    expected = {"recommendations": [recommendation(
        "LL-56", "healthy", "no-action", 10, 10, 10, 0, 0, 0)],
        "observational": True, "causality_claimed": False}
    actual = writer_guidance(
        {"lessons": [guidance_lesson()], "record_count": 10})
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_writer_guidance_all_codes_exact_dict_and_sort_order():
    # LL-57 triggers every code its counts allow; recommendations sort by
    # (lesson_id, code), not by the order codes were appended.
    expected = {"recommendations": [
        recommendation("LL-56", "healthy", "no-action", 10, 10, 10, 0, 0, 0),
        recommendation("LL-57", "cited-undelivered-seen",
                       "investigate-selection-or-reporting-mismatch",
                       20, 10, 0, 3, 3, 1),
        recommendation("LL-57", "lesson-never-cited",
                       "sharpen-apply-when-or-check-surface",
                       20, 10, 0, 3, 3, 1),
        recommendation("LL-57", "not-evaluable-often",
                       "declare-checkable-obligation-shape",
                       20, 10, 0, 3, 3, 1),
        recommendation("LL-57", "obligation-often-violated",
                       "rewrite-as-checkable-step-or-split",
                       20, 10, 0, 3, 3, 1)],
        "observational": True, "causality_claimed": False}
    actual = writer_guidance({"record_count": 20, "lessons": [
        guidance_lesson("LL-57", delivered=10, cited=0, undelivered=1,
                        cited_violated=2, consistent=4, violated=3,
                        not_evaluable=3),
        guidance_lesson("LL-56")]})
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_writer_guidance_cited_but_violated_exact_dict():
    expected = {"recommendations": [recommendation(
        "LL-56", "cited-but-violated",
        "clarify-guidance-or-resolve-conflict", 10, 10, 10, 2, 0, 0)],
        "observational": True, "causality_claimed": False}
    actual = writer_guidance({"record_count": 10, "lessons": [
        guidance_lesson(cited_violated=2, consistent=8, violated=2)]})
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_writer_guidance_insufficient_sample_exact_and_exclusive():
    # Below the sample floor, no other code fires however bad the rates.
    expected = {"recommendations": [recommendation(
        "LL-56", "insufficient-sample", "collect-more-sessions",
        9, 9, 0, 9, 9, 1)], "observational": True,
        "causality_claimed": False}
    actual = writer_guidance({"record_count": 9, "lessons": [
        guidance_lesson(delivered=9, cited=0, undelivered=1,
                        cited_violated=9, consistent=0, violated=9,
                        not_evaluable=9)]})
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


@pytest.mark.parametrize("lesson,record_count,expected", [
    # Sample floor: 9 vs 10 deliveries.
    (guidance_lesson(delivered=9, cited=9), 9,
     [("LL-56", "insufficient-sample", 9)]),
    (guidance_lesson(delivered=10, cited=10), 10,
     [("LL-56", "healthy", 10)]),
    # Undelivered-only lesson samples by record_count.
    (guidance_lesson(delivered=0, cited=0, undelivered=1, consistent=0), 9,
     [("LL-56", "insufficient-sample", 9)]),
    (guidance_lesson(delivered=0, cited=0, undelivered=1, consistent=0), 10,
     [("LL-56", "cited-undelivered-seen", 10)]),
    # Sample is max(delivered, record_count when undelivered seen).
    (guidance_lesson(delivered=5, cited=5, undelivered=1, consistent=5), 20,
     [("LL-56", "cited-undelivered-seen", 20)]),
    (guidance_lesson(delivered=12, cited=12, undelivered=1, consistent=12), 5,
     [("LL-56", "cited-undelivered-seen", 12)]),
    (guidance_lesson(delivered=5, cited=5, consistent=5), 20,
     [("LL-56", "insufficient-sample", 5)]),
    # Never-cited needs 10 deliveries, not just a 10-record sample.
    (guidance_lesson(delivered=10, cited=0), 10,
     [("LL-56", "lesson-never-cited", 10)]),
    (guidance_lesson(delivered=10, cited=1), 10,
     [("LL-56", "healthy", 10)]),
    (guidance_lesson(delivered=9, cited=0, undelivered=1, consistent=9), 10,
     [("LL-56", "cited-undelivered-seen", 10)]),
    # Often-violated: count floor 3 and rate floor 0.3 of evaluable.
    (guidance_lesson(consistent=0, violated=2), 10,
     [("LL-56", "healthy", 10)]),
    (guidance_lesson(consistent=7, violated=3), 10,
     [("LL-56", "obligation-often-violated", 10)]),
    (guidance_lesson(consistent=8, violated=3), 10,
     [("LL-56", "healthy", 10)]),
    # Denominator is evaluable (total minus not-evaluable), not total:
    # 3/7 evaluable fires where 3/11 total would not.
    (guidance_lesson(consistent=4, violated=3, not_evaluable=4), 10,
     [("LL-56", "not-evaluable-often", 10),
      ("LL-56", "obligation-often-violated", 10)]),
    # Cited-but-violated: count floor 2 and rate floor 0.2 of cited.
    (guidance_lesson(cited_violated=1, consistent=9, violated=1), 10,
     [("LL-56", "healthy", 10)]),
    (guidance_lesson(cited=10, cited_violated=2, consistent=8, violated=2),
     10, [("LL-56", "cited-but-violated", 10)]),
    (guidance_lesson(delivered=11, cited=11, cited_violated=2,
                     consistent=9, violated=2), 11,
     [("LL-56", "healthy", 11)]),
    # Cited=0 cannot divide: never-cited only, no cited-but-violated.
    (guidance_lesson(cited=0, cited_violated=2, consistent=8, violated=2),
     10, [("LL-56", "lesson-never-cited", 10)]),
    # Not-evaluable-often: count floor 3 and rate floor 0.3 of total.
    (guidance_lesson(consistent=8, not_evaluable=2), 10,
     [("LL-56", "healthy", 10)]),
    (guidance_lesson(consistent=7, not_evaluable=3), 10,
     [("LL-56", "not-evaluable-often", 10)]),
    (guidance_lesson(consistent=8, not_evaluable=3), 10,
     [("LL-56", "healthy", 10)]),
    # Cited-undelivered: any sighting at sufficient sample.
    (guidance_lesson(undelivered=1), 10,
     [("LL-56", "cited-undelivered-seen", 10)]),
    (guidance_lesson(undelivered=0), 10, [("LL-56", "healthy", 10)]),
])
def test_writer_guidance_threshold_boundaries_exact(
        lesson, record_count, expected):
    actual = guidance_codes([lesson], record_count)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_writer_guidance_sorts_lessons_and_ignores_extra_keys():
    lesson = guidance_lesson("LL-57")
    lesson["extra"] = "ignored"
    lesson["obligation_verdicts"]["extra-verdict"] = 99
    feedback = {"lessons": (lesson, guidance_lesson("LL-56")),
                "record_count": 10, "extra": True}
    actual = [(r["lesson_id"], r["code"])
              for r in writer_guidance(feedback)["recommendations"]]
    assert actual == [("LL-56", "healthy"), ("LL-57", "healthy")]


@pytest.mark.parametrize("feedback", [
    None, [], "feedback", 123,
    {}, {"record_count": 10}, {"lessons": []},
    {"lessons": 123, "record_count": 10},
    {"lessons": "LL-56", "record_count": 10},
    {"lessons": [], "record_count": "10"},
    {"lessons": [], "record_count": True},
    {"lessons": [], "record_count": False},
    {"lessons": [], "record_count": -1},
    {"lessons": [], "record_count": 10.0},
    {"lessons": [], "record_count": None},
    {"lessons": [123], "record_count": 10},
    {"lessons": ["LL-56"], "record_count": 10},
    {"lessons": [None], "record_count": 10},
])
def test_writer_guidance_top_level_refusals_exact(feedback):
    actual = refused_code(lambda: writer_guidance(feedback))
    assert actual == "feedback-invalid", \
        f"expected 'feedback-invalid', got {actual!r}"


@pytest.mark.parametrize("mutate", [
    lambda l: l.pop("lesson_id"),
    lambda l: l.pop("delivered"),
    lambda l: l.pop("cited"),
    lambda l: l.pop("cited_undelivered"),
    lambda l: l.pop("cited_but_violated"),
    lambda l: l.pop("obligation_verdicts"),
    lambda l: l["obligation_verdicts"].pop("violated"),
    lambda l: l["obligation_verdicts"].pop("not-evaluable"),
    lambda l: l["obligation_verdicts"].pop("observed-consistent"),
    lambda l: l.update(obligation_verdicts=[0, 0, 0]),
    lambda l: l.update(obligation_verdicts=None),
    lambda l: l.update(lesson_id="bad"),
    lambda l: l.update(lesson_id=""),
    lambda l: l.update(lesson_id=123),
    lambda l: l.update(lesson_id=None),
    lambda l: l.update(delivered=-1),
    lambda l: l.update(delivered="10"),
    lambda l: l.update(delivered=True),
    lambda l: l.update(delivered=10.0),
    lambda l: l.update(cited=-1),
    lambda l: l.update(cited=None),
    lambda l: l.update(cited=True),
    lambda l: l.update(cited_undelivered=-1),
    lambda l: l.update(cited_undelivered="1"),
    lambda l: l.update(cited_undelivered=False),
    lambda l: l.update(cited_but_violated=-1),
    lambda l: l.update(cited_but_violated=False),
    lambda l: l["obligation_verdicts"].update(violated=-1),
    lambda l: l["obligation_verdicts"].update(violated="3"),
    lambda l: l["obligation_verdicts"].update(violated=True),
    lambda l: l["obligation_verdicts"].update(**{"not-evaluable": -1}),
    lambda l: l["obligation_verdicts"].update(**{"not-evaluable": False}),
    lambda l: l["obligation_verdicts"].update(
        **{"observed-consistent": True}),
    lambda l: l["obligation_verdicts"].update(
        **{"observed-consistent": False}),
    lambda l: l["obligation_verdicts"].update(
        **{"observed-consistent": -1}),
    lambda l: l["obligation_verdicts"].update(
        **{"observed-consistent": "10"}),
])
def test_writer_guidance_lesson_refusals_exact(mutate):
    lesson = guidance_lesson()
    mutate(lesson)
    actual = refused_code(lambda: writer_guidance(
        {"lessons": [lesson], "record_count": 10}))
    assert actual == "feedback-invalid", \
        f"expected 'feedback-invalid', got {actual!r}"


def test_writer_guidance_from_aggregate_exact_codes_and_order():
    # Integrated path: 10 records, never cited, half violated.
    records = [diag(cited=(), verdict="violated",
                    reason="required-action-missing-or-out-of-order:test")] * 5
    records += [diag(cited=())] * 5
    guidance = writer_guidance(aggregate_lesson_feedback(records))
    actual = [(r["lesson_id"], r["code"], r["action"], r["sample_size"],
               r["delivered"], r["cited"], r["violated"],
               r["not_evaluable"], r["cited_undelivered"])
              for r in guidance["recommendations"]]
    expected = [
        ("LL-56", "lesson-never-cited",
         "sharpen-apply-when-or-check-surface", 10, 10, 0, 5, 0, 0),
        ("LL-56", "obligation-often-violated",
         "rewrite-as-checkable-step-or-split", 10, 10, 0, 5, 0, 0)]
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert guidance["observational"] is True
    assert guidance["causality_claimed"] is False


@pytest.mark.parametrize("consistent,violated", [
    (True, 0),    # bool must not sum in as 1
    (False, 0),   # bool must not sum in as 0
    (-5, 10),     # negative consistent must not hide behind violated
    (10.0, 0),
])
def test_writer_guidance_consistent_count_validated_exactly(
        consistent, violated):
    # observed-consistent is an exact-int count like every other
    # verdict count, not merely a term in total_obligations.
    lesson = guidance_lesson(consistent=consistent, violated=violated)
    actual = refused_code(lambda: writer_guidance(
        {"lessons": [lesson], "record_count": 10}))
    assert actual == "feedback-invalid", \
        f"expected 'feedback-invalid', got {actual!r}"


def test_aggregate_repeated_violation_reason_counts_exactly():
    record = fb_record(obligations=(
        ("LL-56", "violated", "forbidden-action-observed:delete-test"),))
    lesson = aggregate_lesson_feedback([record, record, record])["lessons"][0]
    assert lesson["violation_reasons"] == {
        "forbidden-action-observed:delete-test": 3}
    assert lesson["cited_but_violated"] == 3
    assert lesson["obligation_verdicts"] == {
        "observed-consistent": 0, "violated": 3, "not-evaluable": 0}
    # A malformed later record refuses; it is never silently dropped.
    assert refused_code(lambda: aggregate_lesson_feedback(
        [record, {**fb_record(), "note": "x"}])) == "feedback-record-invalid"


def test_writer_cited_but_violated_rate_denominator_is_cited():
    # 2/10 cited fires even though 2/20 delivered would not.
    lesson = guidance_lesson(delivered=20, cited=10, cited_violated=2,
                             consistent=18, violated=2)
    assert guidance_codes([lesson], 20) == [
        ("LL-56", "cited-but-violated", 20)]


def test_list_inputs_accepted_exactly_everywhere():
    check = check_citations(delivered_ids=["LL-56", "LL-57"],
                            cited_ids=["LL-57"])
    assert check.as_dict() == {
        "cited_delivered": ["LL-57"], "cited_undelivered": [],
        "delivered_uncited": ["LL-56"], "claim_only": True}
    files = check_files_inspected(cfi_records(), ("a.py", "b.py"))
    assert files["discrepancy"] is False
    assert files["reported"] == ["a.py", "b.py"]
    record = build_diagnostic_record(
        session=session(), actions=LL56_LOG, cited_lesson_ids=["LL-56"],
        expected_delivered_ids=["LL-56", "LL-57"],
        files_inspected=("src/x.py",))
    assert record.gaps == ()
    assert record.session_consistent is True


def test_evaluate_obligation_subclass_accepted_exactly():
    class SubObligation(Obligation):
        pass

    verdict = evaluate_obligation(
        SubObligation("LL-56", required_in_order=("test",)),
        records_of("read", "test"))
    assert verdict.as_dict() == {
        "lesson_id": "LL-56", "verdict": "observed-consistent",
        "reason": "required-actions-observed-in-order"}


@pytest.mark.parametrize("required,kinds,expected", [
    # First action can satisfy the first required kind.
    (("read",), ("read", "edit"),
     ("observed-consistent", "required-actions-observed-in-order")),
    # Adjacent required kinds each consume exactly one action.
    (("log-defect", "test"), ("log-defect", "test"),
     ("observed-consistent", "required-actions-observed-in-order")),
    # A repeated required kind needs a repeated action: one test
    # cannot satisfy both legs.
    (("test", "test"), ("test",),
     ("violated", "required-action-missing-or-out-of-order:test")),
    (("test", "test"), ("test", "edit", "test"),
     ("observed-consistent", "required-actions-observed-in-order")),
    # Out of order: the later kind cannot reuse the earlier action.
    (("log-defect", "test"), ("test", "log-defect"),
     ("violated", "required-action-missing-or-out-of-order:test")),
    (("read", "edit", "test"), ("read", "test", "edit"),
     ("violated", "required-action-missing-or-out-of-order:test")),
    # Empty log violates on the first required kind, by name.
    (("discover", "use"), (),
     ("violated", "required-action-missing-or-out-of-order:discover")),
])
def test_evaluate_obligation_subsequence_exact(required, kinds, expected):
    verdict = evaluate_obligation(
        Obligation("LL-56", required_in_order=required),
        records_of(*kinds))
    actual = (verdict.verdict, verdict.reason)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert verdict.lesson_id == "LL-56"


def test_summarize_counts_by_kind_sorted_order_and_key_order_exact():
    summary = summarize_behavior(
        records_of("test", "read", "edit", "read", "delete-test"), [])
    actual_items = list(summary["counts_by_kind"].items())
    expected_items = [("delete-test", 1), ("edit", 1), ("read", 2),
                      ("test", 1)]
    assert actual_items == expected_items, \
        f"expected {expected_items!r}, got {actual_items!r}"
    expected_keys = [
        "action_count", "counts_by_kind", "first_action_kind",
        "last_action_kind", "log_defect_before_test",
        "log_defect_before_edit", "discover_before_use",
        "edit_before_test", "delete_test_observed",
        "files_inspected_discrepancy", "unreported_reads",
        "claimed_unobserved_reads", "log_provenance",
        "action_log_sha256"]
    actual_keys = list(summary.keys())
    assert actual_keys == expected_keys, \
        f"expected {expected_keys!r}, got {actual_keys!r}"
    actual_flags = (summary["log_defect_before_test"],
                    summary["log_defect_before_edit"],
                    summary["discover_before_use"],
                    summary["edit_before_test"],
                    summary["delete_test_observed"])
    assert actual_flags == (None, None, None, False, True), \
        f"expected {(None, None, None, False, True)!r}, got {actual_flags!r}"


@pytest.mark.parametrize("lesson,record_count,expected", [
    (guidance_lesson(delivered=0, cited=0, consistent=0), 0,
     [("LL-56", "insufficient-sample", 0)]),
    (guidance_lesson(delivered=0, cited=0, consistent=0), 20,
     [("LL-56", "insufficient-sample", 0)]),
    (guidance_lesson(cited=5, cited_violated=1, consistent=9,
                     violated=1), 10,
     [("LL-56", "healthy", 10)]),
    (guidance_lesson(consistent=4, not_evaluable=2), 10,
     [("LL-56", "healthy", 10)]),
])
def test_writer_guidance_unpinned_legs_exact(
        lesson, record_count, expected):
    actual = guidance_codes([lesson], record_count)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
