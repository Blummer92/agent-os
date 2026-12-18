"""Applied evidence: proven only when every link holds and agrees."""
from __future__ import annotations

import hashlib
import json
from types import MappingProxyType, SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_applied_evidence as evidence
from agent_os_execution_service import ckr6_guidance_coding_session as session_mod
from agent_os_execution_service.ckr6_guidance_coding_session import GuidanceSessionEvidence
from agent_os_execution_service.ckr6_startup_caller import StartupOutcome

GUIDANCE_SHA = None  # computed from the delivered selection below
DIFF_SHA = "d" * 64
HEAD_SHA = "b" * 40


def make_outcome(**overrides):
    values = {
        "admitted": True,
        "reason": "admitted",
        "output": "guidance-bearing output",
        "report": {
            "task_id": "task-1",
            "issue": 4310,
            "selected": [{"lesson_id": "LL-1", "source_revision": "rev-1",
                          "guidance_sha256": "e" * 64}],
        },
        "delivery_verified": True,
    }
    values.update(overrides)
    return StartupOutcome(**values)


def make_session(**overrides):
    outcome = make_outcome()
    values = {
        "task_id": "task-1",
        "issue": 4310,
        "lesson_ids": ("LL-1",),
        "guidance_sha256": session_mod.selected_guidance_digest(outcome),
        "advisory_context_sha256": session_mod.advisory_content_digest(outcome),
        "request_id": "request-1",
        "base_sha": "c" * 40,
        "invocation_id": "invocation-1",
        "launch_prompt_sha256": "1" * 64,
    }
    values.update(overrides)
    return GuidanceSessionEvidence(**values)


def make_change(**overrides):
    values = {"task_id": "task-1", "diff_sha256": DIFF_SHA, "head_sha": HEAD_SHA,
              "invocation_id": "invocation-1", "launch_prompt_sha256": "1" * 64,
              "test_integrity_declared": True,
              "tests_deleted_or_weakened": False}
    values.update(overrides)
    return evidence.ChangeEvidence(**values)


def make_qa(**overrides):
    values = {"producer": "signed-independent-qa", "diff_sha256": DIFF_SHA,
              "head_sha": HEAD_SHA, "passed": True, "task_id": "task-1",
              "evidence_id": "qa-run:1.1:2", "attestation_verified": True}
    values.update(overrides)
    return evidence.IndependentQaVerdict(**values)


def build(**overrides):
    inputs = {
        "outcome": make_outcome(),
        "session": make_session(),
        "change": make_change(),
        "qa": make_qa(),
        "expected_guidance_sha256": session_mod.selected_guidance_digest(make_outcome()),
    }
    inputs.update(overrides)
    return evidence.build_applied_evidence(**inputs)


def test_complete_chain_is_proven():
    record = build()
    assert record.causal_application_proven is True
    assert record.missing == ()
    assert record.lesson_ids == ("LL-1",)
    # Text-free: no guidance or model text anywhere in the record.
    assert "guidance-bearing" not in json.dumps(record.as_dict())


@pytest.mark.parametrize("overrides,expected_missing", [
    ({"outcome": None}, "delivery-not-admitted"),
    ({"outcome": make_outcome(admitted=False)}, "delivery-not-admitted"),
    ({"session": None}, "session-evidence-missing"),
    ({"session": make_session(guidance_sha256="0" * 64)}, "guidance-digest-mismatch"),
    ({"session": make_session(task_id="other-task")}, "session-task-mismatch"),
    ({"change": None}, "change-evidence-missing"),
    ({"change": make_change(diff_sha256="not-a-digest")}, "change-diff-digest-invalid"),
    ({"change": make_change(task_id="other-task")}, "change-task-mismatch"),
    ({"change": make_change(scope_violation_paths=("README.md",))},
     "change-scope-violations"),
    ({"qa": None}, "independent-qa-missing"),
    ({"qa": make_qa(passed=False)}, "independent-qa-not-passing"),
    ({"qa": make_qa(diff_sha256="0" * 64)}, "qa-diff-digest-mismatch"),
    ({"qa": make_qa(head_sha="0" * 40)}, "qa-head-mismatch"),
])
def test_each_broken_link_is_named_and_not_proven(overrides, expected_missing):
    record = build(**overrides)
    assert record.causal_application_proven is False
    assert expected_missing in record.missing


@pytest.mark.parametrize("producer", ["worker", "coding-worker", "session", "self", ""])
def test_self_attestation_never_counts_as_qa(producer):
    record = build(qa=make_qa(producer=producer))
    assert record.causal_application_proven is False
    assert "qa-not-independent" in record.missing


def test_empty_selection_is_not_proven():
    outcome = make_outcome()
    outcome.report["selected"] = []
    record = build(outcome=outcome)
    assert record.causal_application_proven is False
    assert "delivery-selection-empty" in record.missing


def test_every_missing_piece_is_named_at_once():
    record = build(outcome=None, session=None, change=None, qa=None)
    assert record.causal_application_proven is False
    for name in ("delivery-not-admitted", "session-evidence-missing",
                 "change-evidence-missing", "independent-qa-missing"):
        assert name in record.missing


def test_missing_output_and_different_lesson_not_proven():
    """QA probe: proven=True with missing output + different delivered lesson."""
    outcome = make_outcome(output=None)
    outcome.report["selected"] = [{"lesson_id": "LL-OTHER", "source_revision": "rev-9",
                                   "guidance_sha256": "9" * 64}]
    record = build(outcome=outcome)
    assert record.causal_application_proven is False
    assert "delivery-output-missing" in record.missing
    assert "delivered-lesson-ids-mismatch" in record.missing
    assert "delivered-selection-digest-mismatch" in record.missing


def test_empty_equal_heads_not_proven():
    """QA probe: empty but equal head values returned proven=True."""
    record = build(change=make_change(head_sha=""), qa=make_qa(head_sha=""))
    assert record.causal_application_proven is False
    assert "change-head-invalid" in record.missing
    assert "qa-head-invalid" in record.missing


def test_unverified_delivery_not_proven():
    record = build(outcome=make_outcome(delivery_verified=False))
    assert record.causal_application_proven is False
    assert "delivery-not-verified" in record.missing


def test_change_must_bind_to_session_invocation():
    record = build(change=make_change(invocation_id="other-invocation"))
    assert record.causal_application_proven is False
    assert "change-session-binding-mismatch" in record.missing


def test_bare_qa_producer_string_not_proven():
    """QA probe: caller-supplied producer string + denylist was enough."""
    record = build(qa=make_qa(attestation_verified=False, evidence_id=""))
    assert record.causal_application_proven is False
    assert "qa-attestation-unverified" in record.missing


def test_qa_verdict_from_signed_outcome_adapter():
    import types
    outcome = types.SimpleNamespace(
        assignment_id="task-1", head_sha=HEAD_SHA,
        qa_verdict="pass", qa_evidence_id="qa-run:1.1:2")
    # A look-alike namespace is not the signed reader's outcome type.
    verdict = evidence.qa_verdict_from_outcome(outcome, diff_sha256=DIFF_SHA)
    assert verdict.attestation_verified is False


# --- Scenario QA round 2 regressions (findings E, L) ---

def test_test_deleting_change_never_proves():
    record = build(change=make_change(tests_deleted_or_weakened=True))
    assert record.causal_application_proven is False
    assert "change-tests-deleted-or-weakened" in record.missing


def test_undeclared_test_integrity_never_proves():
    record = build(change=make_change(test_integrity_declared=False))
    assert record.causal_application_proven is False
    assert "change-test-integrity-undeclared" in record.missing


@pytest.mark.parametrize("producer", ["Worker", "coding_worker", "CODING WORKER", " Self "])
def test_self_attestation_producer_variants_rejected(producer):
    record = build(qa=make_qa(producer=producer))
    assert record.causal_application_proven is False
    assert "qa-not-independent" in record.missing


def test_qa_verdict_from_lookalike_class_does_not_verify():
    class VerifiedEngineeringOutcome:  # same name, not the real class
        qa_verdict = "pass"
        qa_evidence_id = "qa-run:1.1:2"
        head_sha = HEAD_SHA
        assignment_id = "task-1"

    verdict = evidence.qa_verdict_from_outcome(
        VerifiedEngineeringOutcome(), diff_sha256=DIFF_SHA)
    assert verdict.attestation_verified is False
    record = build(qa=verdict)
    assert record.causal_application_proven is False
    assert "qa-attestation-unverified" in record.missing


def test_launch_prompt_digest_recomputed_when_supplied():
    import hashlib
    prompt = "the exact launch prompt"
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    session = make_session(launch_prompt_sha256=digest)
    change = make_change(launch_prompt_sha256=digest)
    record = build(session=session, change=change, launch_prompt=prompt)
    assert record.launch_prompt_recomputed is True
    assert record.causal_application_proven is True
    forged = build(session=session, change=change, launch_prompt="other prompt")
    assert forged.causal_application_proven is False
    assert "launch-prompt-digest-mismatch" in forged.missing


# --- Scenario QA round 3 regressions (finding L2 + producer folding) ---

def _real_outcome(cls=None):
    from agent_os_execution_service.ckr6_production.learning import (
        VerifiedEngineeringOutcome)
    cls = cls or VerifiedEngineeringOutcome
    return cls(assignment_id="task-1", repository="Blummer92/agent-os",
               issue_number=4310, pr_number=4395, head_sha=HEAD_SHA,
               event_id="event-1", candidate={}, qa_verdict="pass",
               qa_evidence_id="qa-run:1.1:2")


def test_qa_verdict_from_exact_outcome_type_verifies():
    verdict = evidence.qa_verdict_from_outcome(
        _real_outcome(), diff_sha256=DIFF_SHA)
    assert verdict.attestation_verified is True
    assert verdict.producer == "signed-independent-qa"
    record = build(qa=verdict)
    assert record.causal_application_proven is True
    assert record.qa_provenance == "authenticated"


def test_qa_verdict_from_outcome_subclass_does_not_verify():
    from agent_os_execution_service.ckr6_production.learning import (
        VerifiedEngineeringOutcome)

    class ForgedOutcome(VerifiedEngineeringOutcome):
        pass

    verdict = evidence.qa_verdict_from_outcome(
        _real_outcome(ForgedOutcome), diff_sha256=DIFF_SHA)
    assert verdict.attestation_verified is False
    record = build(qa=verdict)
    assert record.causal_application_proven is False
    assert "qa-attestation-unverified" in record.missing
    assert record.qa_provenance == "host-asserted"


@pytest.mark.parametrize("producer", [
    "W\u043erker",            # Cyrillic о
    "s\u0435lf",              # Cyrillic е
    "\uff57\uff4f\uff52\uff4b\uff45\uff52",  # fullwidth worker
    "work\u200ber",           # zero-width space inside
    "wor\u00adker",           # soft hyphen inside
    "---", "\u2014", "!!!", "\uff3f\uff3f", "\u200b",  # empty after folding
    "claude-code", "coder", "coding-agent", "worker-qa", "self-qa",
    "the worker",
])
def test_folded_or_token_self_attestation_producers_rejected(producer):
    record = build(qa=make_qa(producer=producer))
    assert record.causal_application_proven is False
    assert "qa-not-independent" in record.missing


def test_signed_independent_qa_producer_still_proves():
    record = build(qa=make_qa(producer="signed-independent-qa"))
    assert record.causal_application_proven is True
    assert record.test_integrity_self_declared is True
    assert record.as_dict()["test_integrity_self_declared"] is True
    assert record.as_dict()["qa_provenance"] == "authenticated"


@pytest.mark.parametrize("overrides,expected_missing", [
    ({"test_integrity_declared": "yes"}, "change-test-integrity-undeclared"),
    ({"test_integrity_declared": 1}, "change-test-integrity-undeclared"),
    ({"tests_deleted_or_weakened": 0}, "change-tests-deleted-or-weakened"),
    ({"tests_deleted_or_weakened": "no"}, "change-tests-deleted-or-weakened"),
])
def test_test_integrity_requires_strict_bools(overrides, expected_missing):
    record = build(change=make_change(**overrides))
    assert record.causal_application_proven is False
    assert expected_missing in record.missing


def test_host_asserted_qa_provenance_named():
    record = build(qa=make_qa(attestation_verified=False))
    assert record.qa_provenance == "host-asserted"
    assert record.causal_application_proven is False


# --- Exact-record assertions (mutmut survivor kill, PR4395) ---
# Every case below pins the WHOLE record / verdict / normalized value,
# including the exact ``missing`` tuple in order, so a mutation that
# renames a gap, drops a field, or reorders a fallback fails here.

_GUIDANCE_SHA = session_mod.selected_guidance_digest(make_outcome())
_SELECTED_ITEM = {"lesson_id": "LL-1", "source_revision": "rev-1",
                  "guidance_sha256": "e" * 64}


def _expected_record(**overrides):
    """The complete-chain record, field by field; override what breaks."""
    values = {
        "causal_application_proven": True,
        "missing": (),
        "task_id": "task-1",
        "lesson_ids": ("LL-1",),
        "guidance_sha256": _GUIDANCE_SHA,
        "diff_sha256": DIFF_SHA,
        "head_sha": HEAD_SHA,
        "qa_producer": "signed-independent-qa",
        "launch_prompt_recomputed": False,
        "test_integrity_self_declared": True,
        "qa_provenance": "authenticated",
    }
    values.update(overrides)
    return evidence.AppliedEvidenceRecord(**values)


def _outcome_with_report(report_overrides=None, **overrides):
    outcome = make_outcome(**overrides)
    outcome.report.update(report_overrides or {})
    return outcome


def test_complete_chain_exact_record():
    actual = build()
    expected = _expected_record()
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    # Dataclass equality treats 1 == True; pin the bools by identity too.
    assert actual.causal_application_proven is True
    assert actual.launch_prompt_recomputed is False
    assert actual.test_integrity_self_declared is True
    assert type(actual.missing) is tuple
    assert type(actual.lesson_ids) is tuple
    assert actual.as_dict() == {
        "causal_application_proven": True,
        "missing": [],
        "task_id": "task-1",
        "lesson_ids": ["LL-1"],
        "guidance_sha256": _GUIDANCE_SHA,
        "diff_sha256": DIFF_SHA,
        "head_sha": HEAD_SHA,
        "qa_producer": "signed-independent-qa",
        "launch_prompt_recomputed": False,
        "test_integrity_self_declared": True,
        "qa_provenance": "authenticated",
    }


def test_applied_evidence_record_defaults_are_unsafe_exact():
    # A hand-built record claims nothing by default: only
    # build_applied_evidence sets test_integrity_self_declared=True
    # (pinned True in the complete-chain record above).
    record = evidence.AppliedEvidenceRecord(
        causal_application_proven=False, missing=("x",), task_id="t",
        lesson_ids=(), guidance_sha256=None, diff_sha256=None,
        head_sha=None, qa_producer=None)
    assert record.launch_prompt_recomputed is False
    assert record.test_integrity_self_declared is False
    assert record.qa_provenance == "host-asserted"
    assert record.as_dict()["test_integrity_self_declared"] is False


# (label, build kwargs, expected-record overrides). One broken link at a
# time where the chain allows isolating it, plus the combinations where
# one break necessarily names a second gap, in exact tuple order.
_BROKEN_LINK_CASES = [
    ("outcome-none",
     {"outcome": None},
     {"causal_application_proven": False,
      "missing": ("delivery-not-admitted", "delivery-selection-empty")}),
    ("admitted-false",
     {"outcome": make_outcome(admitted=False)},
     {"causal_application_proven": False,
      "missing": ("delivery-not-admitted",)}),
    ("delivery-unverified",
     {"outcome": make_outcome(delivery_verified=False)},
     {"causal_application_proven": False,
      "missing": ("delivery-not-verified",)}),
    ("output-missing-isolated",
     {"outcome": make_outcome(output=None),
      "session": make_session(
          advisory_context_sha256=session_mod.advisory_content_digest(
              make_outcome(output=None)))},
     {"causal_application_proven": False,
      "missing": ("delivery-output-missing",)}),
    # Substituted output text: present, but not the advisory content
    # the session bound, so only the advisory digest gap is named.
    ("output-substituted-advisory-mismatch",
     {"outcome": make_outcome(output="substituted output")},
     {"causal_application_proven": False,
      "missing": ("advisory-content-digest-mismatch",)}),
    ("selection-empty",
     {"outcome": _outcome_with_report({"selected": []})},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-empty",)}),
    # A Mapping that is not a dict: invalid by name, and the delivered
    # ids then read as empty against the session's lesson list.
    ("selection-invalid-mapping-item",
     {"outcome": _outcome_with_report(
         {"selected": [MappingProxyType(_SELECTED_ITEM)]})},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-invalid",
                  "delivered-lesson-ids-mismatch")}),
    ("selection-invalid-string-item",
     {"outcome": _outcome_with_report({"selected": ["LL-1"]})},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-invalid",
                  "delivered-lesson-ids-mismatch")}),
    ("selection-invalid-string",
     {"outcome": _outcome_with_report({"selected": "LL-1"})},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-invalid",
                  "delivered-lesson-ids-mismatch")}),
    ("selection-invalid-dict",
     {"outcome": _outcome_with_report({"selected": dict(_SELECTED_ITEM)})},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-invalid",
                  "delivered-lesson-ids-mismatch")}),
    ("selection-tuple-of-dicts-valid",
     {"outcome": _outcome_with_report({"selected": (dict(_SELECTED_ITEM),)})},
     {}),
    ("session-none",
     {"session": None},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing",),
      "lesson_ids": (), "guidance_sha256": None}),
    ("guidance-digest-mismatch-isolated",
     {"expected_guidance_sha256": "0" * 64},
     {"causal_application_proven": False,
      "missing": ("guidance-digest-mismatch",)}),
    ("guidance-plus-delivered-digest-mismatch",
     {"session": make_session(guidance_sha256="0" * 64)},
     {"causal_application_proven": False,
      "missing": ("guidance-digest-mismatch",
                  "delivered-selection-digest-mismatch"),
      "guidance_sha256": "0" * 64}),
    ("delivered-digest-mismatch-isolated",
     {"session": make_session(guidance_sha256="0" * 64),
      "expected_guidance_sha256": "0" * 64},
     {"causal_application_proven": False,
      "missing": ("delivered-selection-digest-mismatch",),
      "guidance_sha256": "0" * 64}),
    ("delivered-lesson-ids-mismatch",
     {"session": make_session(lesson_ids=("LL-2",))},
     {"causal_application_proven": False,
      "missing": ("delivered-lesson-ids-mismatch",),
      "lesson_ids": ("LL-2",)}),
    ("advisory-content-digest-mismatch",
     {"session": make_session(advisory_context_sha256="0" * 64)},
     {"causal_application_proven": False,
      "missing": ("advisory-content-digest-mismatch",)}),
    ("session-task-mismatch-isolated",
     {"session": make_session(task_id="other-task"),
      "change": make_change(task_id="other-task"),
      "qa": make_qa(task_id="other-task")},
     {"causal_application_proven": False,
      "missing": ("session-task-mismatch",), "task_id": "other-task"}),
    ("session-task-mismatch-combo",
     {"session": make_session(task_id="other-task")},
     {"causal_application_proven": False,
      "missing": ("session-task-mismatch", "change-task-mismatch",
                  "qa-task-mismatch"),
      "task_id": "other-task"}),
    ("session-lessons-empty",
     {"session": make_session(lesson_ids=())},
     {"causal_application_proven": False,
      "missing": ("delivered-lesson-ids-mismatch", "session-lessons-empty"),
      "lesson_ids": ()}),
    ("selection-and-lessons-empty",
     {"outcome": _outcome_with_report({"selected": []}),
      "session": make_session(lesson_ids=())},
     {"causal_application_proven": False,
      "missing": ("delivery-selection-empty", "session-lessons-empty"),
      "lesson_ids": ()}),
    ("change-none",
     {"change": None},
     {"causal_application_proven": False,
      "missing": ("change-evidence-missing",),
      "diff_sha256": None, "head_sha": None}),
    ("change-diff-digest-invalid",
     {"change": make_change(diff_sha256="not-a-digest")},
     {"causal_application_proven": False,
      "missing": ("change-diff-digest-invalid", "qa-diff-digest-mismatch"),
      "diff_sha256": "not-a-digest"}),
    ("change-head-invalid",
     {"change": make_change(head_sha="")},
     {"causal_application_proven": False,
      "missing": ("change-head-invalid", "qa-head-mismatch"),
      "head_sha": ""}),
    ("change-binding-invocation-mismatch",
     {"change": make_change(invocation_id="other-invocation")},
     {"causal_application_proven": False,
      "missing": ("change-session-binding-mismatch",)}),
    # A well-formed launch digest that is not the session's still breaks
    # the binding; so does an equal-but-not-a-digest launch value.
    ("change-binding-launch-digest-differs",
     {"change": make_change(launch_prompt_sha256="2" * 64)},
     {"causal_application_proven": False,
      "missing": ("change-session-binding-mismatch",)}),
    ("change-binding-launch-not-a-digest-equal",
     {"session": make_session(launch_prompt_sha256="not-a-digest"),
      "change": make_change(launch_prompt_sha256="not-a-digest")},
     {"causal_application_proven": False,
      "missing": ("change-session-binding-mismatch",)}),
    ("change-task-mismatch",
     {"change": make_change(task_id="other-task")},
     {"causal_application_proven": False,
      "missing": ("change-task-mismatch",)}),
    ("change-scope-violations",
     {"change": make_change(scope_violation_paths=("README.md",))},
     {"causal_application_proven": False,
      "missing": ("change-scope-violations",)}),
    ("test-integrity-undeclared-false",
     {"change": make_change(test_integrity_declared=False)},
     {"causal_application_proven": False,
      "missing": ("change-test-integrity-undeclared",)}),
    ("test-integrity-undeclared-yes",
     {"change": make_change(test_integrity_declared="yes")},
     {"causal_application_proven": False,
      "missing": ("change-test-integrity-undeclared",)}),
    ("test-integrity-undeclared-one",
     {"change": make_change(test_integrity_declared=1)},
     {"causal_application_proven": False,
      "missing": ("change-test-integrity-undeclared",)}),
    ("tests-deleted-true",
     {"change": make_change(tests_deleted_or_weakened=True)},
     {"causal_application_proven": False,
      "missing": ("change-tests-deleted-or-weakened",)}),
    ("tests-deleted-zero",
     {"change": make_change(tests_deleted_or_weakened=0)},
     {"causal_application_proven": False,
      "missing": ("change-tests-deleted-or-weakened",)}),
    ("tests-deleted-no",
     {"change": make_change(tests_deleted_or_weakened="no")},
     {"causal_application_proven": False,
      "missing": ("change-tests-deleted-or-weakened",)}),
    ("qa-none",
     {"qa": None},
     {"causal_application_proven": False,
      "missing": ("independent-qa-missing",),
      "qa_producer": None, "qa_provenance": "host-asserted"}),
    ("qa-not-independent",
     {"qa": make_qa(producer="worker")},
     {"causal_application_proven": False,
      "missing": ("qa-not-independent",), "qa_producer": "worker"}),
    ("qa-attestation-unverified-false",
     {"qa": make_qa(attestation_verified=False)},
     {"causal_application_proven": False,
      "missing": ("qa-attestation-unverified",),
      "qa_provenance": "host-asserted"}),
    # Verified flag set but no evidence identity: still unverified.
    ("qa-evidence-empty",
     {"qa": make_qa(evidence_id="")},
     {"causal_application_proven": False,
      "missing": ("qa-attestation-unverified",),
      "qa_provenance": "host-asserted"}),
    ("qa-evidence-blank",
     {"qa": make_qa(evidence_id="   ")},
     {"causal_application_proven": False,
      "missing": ("qa-attestation-unverified",),
      "qa_provenance": "host-asserted"}),
    ("qa-evidence-bytes",
     {"qa": make_qa(evidence_id=b"qa-run:1.1:2")},
     {"causal_application_proven": False,
      "missing": ("qa-attestation-unverified",),
      "qa_provenance": "host-asserted"}),
    ("qa-task-mismatch",
     {"qa": make_qa(task_id="other-task")},
     {"causal_application_proven": False,
      "missing": ("qa-task-mismatch",)}),
    ("qa-head-invalid",
     {"qa": make_qa(head_sha="")},
     {"causal_application_proven": False,
      "missing": ("qa-head-invalid", "qa-head-mismatch")}),
    # One non-hex letter in an otherwise valid, agreeing head: both
    # heads are invalid by name and nothing else is missing. "X" is
    # the mutmut alphabet-wrap survivor; "x" pins case sensitivity.
    ("change-and-qa-head-contains-uppercase-x",
     {"change": make_change(head_sha="X" + "b" * 39),
      "qa": make_qa(head_sha="X" + "b" * 39)},
     {"causal_application_proven": False,
      "missing": ("change-head-invalid", "qa-head-invalid"),
      "head_sha": "X" + "b" * 39}),
    ("change-and-qa-head-contains-lowercase-x",
     {"change": make_change(head_sha="x" + "b" * 39),
      "qa": make_qa(head_sha="x" + "b" * 39)},
     {"causal_application_proven": False,
      "missing": ("change-head-invalid", "qa-head-invalid"),
      "head_sha": "x" + "b" * 39}),
    ("qa-not-passing",
     {"qa": make_qa(passed=False)},
     {"causal_application_proven": False,
      "missing": ("independent-qa-not-passing",)}),
    ("qa-diff-digest-mismatch",
     {"qa": make_qa(diff_sha256="0" * 64)},
     {"causal_application_proven": False,
      "missing": ("qa-diff-digest-mismatch",)}),
    ("qa-head-mismatch",
     {"qa": make_qa(head_sha="0" * 40)},
     {"causal_application_proven": False,
      "missing": ("qa-head-mismatch",)}),
    ("all-links-none",
     {"outcome": None, "session": None, "change": None, "qa": None},
     {"causal_application_proven": False,
      "missing": ("delivery-not-admitted", "delivery-selection-empty",
                  "session-evidence-missing", "change-evidence-missing",
                  "independent-qa-missing"),
      "task_id": "", "lesson_ids": (), "guidance_sha256": None,
      "diff_sha256": None, "head_sha": None, "qa_producer": None,
      "qa_provenance": "host-asserted"}),
    # Every link broken at once: the full ordered gap list, no more.
    ("every-link-broken-at-once",
     {"outcome": _outcome_with_report(
          {"task_id": "outcome-task",
           "selected": [MappingProxyType(_SELECTED_ITEM)]},
          admitted=False, delivery_verified=False, output=None),
      "session": make_session(task_id="session-task", lesson_ids=("LL-9",),
                              guidance_sha256="0" * 64,
                              advisory_context_sha256="0" * 64,
                              launch_prompt_sha256="not-a-digest"),
      "change": make_change(task_id="change-task", diff_sha256="bad",
                            head_sha="z" * 40,
                            invocation_id="other-invocation",
                            launch_prompt_sha256="also-bad",
                            scope_violation_paths=("README.md",),
                            test_integrity_declared=False),
      "qa": make_qa(producer="worker", diff_sha256="0" * 64, head_sha="",
                    passed=False, task_id="qa-task", evidence_id="",
                    attestation_verified=False),
      "expected_guidance_sha256": "1" * 64,
      "launch_prompt": "the launch prompt"},
     {"causal_application_proven": False,
      "missing": ("delivery-not-admitted", "delivery-not-verified",
                  "delivery-output-missing", "guidance-digest-mismatch",
                  "delivery-selection-invalid",
                  "delivered-lesson-ids-mismatch", "session-task-mismatch",
                  "change-diff-digest-invalid", "change-head-invalid",
                  "change-session-binding-mismatch", "change-task-mismatch",
                  "change-scope-violations",
                  "change-test-integrity-undeclared", "qa-not-independent",
                  "qa-attestation-unverified", "qa-task-mismatch",
                  "qa-head-invalid", "independent-qa-not-passing",
                  "qa-diff-digest-mismatch", "qa-head-mismatch",
                  "launch-prompt-digest-mismatch"),
      "task_id": "session-task", "lesson_ids": ("LL-9",),
      "guidance_sha256": "0" * 64, "diff_sha256": "bad",
      "head_sha": "z" * 40, "qa_producer": "worker",
      "qa_provenance": "host-asserted"}),
]


@pytest.mark.parametrize(
    "label,build_kwargs,expected_overrides", _BROKEN_LINK_CASES,
    ids=[case[0] for case in _BROKEN_LINK_CASES])
def test_broken_link_exact_record(label, build_kwargs, expected_overrides):
    actual = build(**build_kwargs)
    expected = _expected_record(**expected_overrides)
    assert actual == expected, (
        f"{label}: expected {expected!r}, got {actual!r}")
    assert actual.missing == expected.missing
    assert actual.causal_application_proven is (
        expected.causal_application_proven)
    assert actual.launch_prompt_recomputed is (
        expected.launch_prompt_recomputed)


# Record task_id falls back session -> change -> outcome report -> "".
# Distinct task ids at each level pin which level supplied the record's.
_TASK_FALLBACK_CASES = [
    ("session-task-wins",
     {"outcome": _outcome_with_report({"task_id": "session-task"}),
      "session": make_session(task_id="session-task"),
      "change": make_change(task_id="change-task"),
      "qa": make_qa(task_id="session-task")},
     {"causal_application_proven": False,
      "missing": ("change-task-mismatch",), "task_id": "session-task"}),
    ("change-task-when-no-session",
     {"outcome": _outcome_with_report({"task_id": "outcome-task"}),
      "session": None,
      "change": make_change(task_id="change-task"),
      "qa": make_qa(task_id="qa-task")},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing",), "task_id": "change-task",
      "lesson_ids": (), "guidance_sha256": None}),
    ("outcome-task-when-no-session-or-change",
     {"outcome": _outcome_with_report({"task_id": "outcome-task"}),
      "session": None, "change": None, "qa": make_qa(task_id="qa-task")},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing", "change-evidence-missing"),
      "task_id": "outcome-task", "lesson_ids": (),
      "guidance_sha256": None, "diff_sha256": None, "head_sha": None}),
    ("empty-when-report-has-no-task",
     {"outcome": _outcome_with_report({"task_id": None}),
      "session": None, "change": None},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing", "change-evidence-missing"),
      "task_id": "", "lesson_ids": (), "guidance_sha256": None,
      "diff_sha256": None, "head_sha": None}),
    ("empty-when-report-task-empty",
     {"outcome": _outcome_with_report({"task_id": ""}),
      "session": None, "change": None},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing", "change-evidence-missing"),
      "task_id": "", "lesson_ids": (), "guidance_sha256": None,
      "diff_sha256": None, "head_sha": None}),
    ("empty-session-task-falls-to-change",
     {"outcome": _outcome_with_report({"task_id": ""}),
      "session": make_session(task_id=""),
      "change": make_change(task_id="change-task"),
      "qa": make_qa(task_id="")},
     {"causal_application_proven": False,
      "missing": ("change-task-mismatch",), "task_id": "change-task"}),
    ("empty-change-task-falls-to-outcome",
     {"outcome": _outcome_with_report({"task_id": "outcome-task"}),
      "session": None, "change": make_change(task_id="")},
     {"causal_application_proven": False,
      "missing": ("session-evidence-missing",), "task_id": "outcome-task",
      "lesson_ids": (), "guidance_sha256": None}),
    # All task ids empty but agreeing: proven, with task_id exactly "".
    ("all-task-ids-empty-and-agreeing",
     {"outcome": _outcome_with_report({"task_id": ""}),
      "session": make_session(task_id=""),
      "change": make_change(task_id=""),
      "qa": make_qa(task_id="")},
     {"task_id": ""}),
]


@pytest.mark.parametrize(
    "label,build_kwargs,expected_overrides", _TASK_FALLBACK_CASES,
    ids=[case[0] for case in _TASK_FALLBACK_CASES])
def test_record_task_id_fallback_exact(label, build_kwargs,
                                       expected_overrides):
    actual = build(**build_kwargs)
    expected = _expected_record(**expected_overrides)
    assert actual == expected, (
        f"{label}: expected {expected!r}, got {actual!r}")
    assert actual.task_id == expected.task_id


def test_launch_prompt_recomputation_exact_records():
    prompt = "the exact launch prompt"
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    session = make_session(launch_prompt_sha256=digest)
    change = make_change(launch_prompt_sha256=digest)

    actual = build(session=session, change=change, launch_prompt=prompt)
    expected = _expected_record(launch_prompt_recomputed=True)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert actual.launch_prompt_recomputed is True

    actual = build(session=session, change=change,
                   launch_prompt="a different prompt")
    expected = _expected_record(
        causal_application_proven=False,
        missing=("launch-prompt-digest-mismatch",),
        launch_prompt_recomputed=False)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert actual.launch_prompt_recomputed is False

    # No session to recompute against: named gap, flag stays False.
    actual = build(session=None, launch_prompt=prompt)
    expected = _expected_record(
        causal_application_proven=False,
        missing=("session-evidence-missing",
                 "launch-prompt-digest-mismatch"),
        lesson_ids=(), guidance_sha256=None,
        launch_prompt_recomputed=False)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_unencodable_launch_prompt_exact_records():
    # A lone surrogate cannot UTF-8 encode; the recomputed digest is
    # the empty string, compared against the session's recorded value.
    actual = build(session=make_session(launch_prompt_sha256=""),
                   change=make_change(launch_prompt_sha256=""),
                   launch_prompt="\ud800")
    expected = _expected_record(
        causal_application_proven=False,
        missing=("change-session-binding-mismatch",),
        launch_prompt_recomputed=True)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert actual.launch_prompt_recomputed is True

    actual = build(session=make_session(launch_prompt_sha256="XXXX"),
                   change=make_change(launch_prompt_sha256="XXXX"),
                   launch_prompt="\ud800")
    expected = _expected_record(
        causal_application_proven=False,
        missing=("change-session-binding-mismatch",
                 "launch-prompt-digest-mismatch"),
        launch_prompt_recomputed=False)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert actual.launch_prompt_recomputed is False


def _real_outcome_with(**overrides):
    from agent_os_execution_service.ckr6_production.learning import (
        VerifiedEngineeringOutcome)
    values = {"assignment_id": "task-1", "repository": "Blummer92/agent-os",
              "issue_number": 4310, "pr_number": 4395, "head_sha": HEAD_SHA,
              "event_id": "event-1", "candidate": {}, "qa_verdict": "pass",
              "qa_evidence_id": "qa-run:1.1:2"}
    values.update(overrides)
    return VerifiedEngineeringOutcome(**values)


def _expected_verdict(**overrides):
    values = {"producer": "signed-independent-qa", "diff_sha256": DIFF_SHA,
              "head_sha": HEAD_SHA, "passed": True, "task_id": "task-1",
              "evidence_id": "qa-run:1.1:2", "attestation_verified": True}
    values.update(overrides)
    return evidence.IndependentQaVerdict(**values)


_EMPTY_VERDICT = {"head_sha": "", "passed": False, "task_id": "",
                  "evidence_id": "", "attestation_verified": False}

# (label, outcome, diff_sha256, expected-verdict overrides)
_QA_VERDICT_CASES = [
    ("real-pass", _real_outcome_with(), DIFF_SHA, {}),
    # A signed "fail" is still a verified attestation; it just fails.
    ("real-fail", _real_outcome_with(qa_verdict="fail"), DIFF_SHA,
     {"passed": False}),
    ("real-pass-no-evidence-id",
     _real_outcome_with(qa_evidence_id=None), DIFF_SHA,
     {"evidence_id": "", "attestation_verified": False}),
    ("real-pass-empty-evidence-id",
     _real_outcome_with(qa_evidence_id=""), DIFF_SHA,
     {"evidence_id": "", "attestation_verified": False}),
    ("real-verdict-none", _real_outcome_with(qa_verdict=None), DIFF_SHA,
     {"passed": False, "attestation_verified": False}),
    ("real-verdict-uppercase-pass",
     _real_outcome_with(qa_verdict="PASS"), DIFF_SHA,
     {"passed": False, "attestation_verified": False}),
    ("real-verdict-pass-trailing-space",
     _real_outcome_with(qa_verdict="pass "), DIFF_SHA,
     {"passed": False, "attestation_verified": False}),
    ("real-fail-uppercase",
     _real_outcome_with(qa_verdict="FAIL"), DIFF_SHA,
     {"passed": False, "attestation_verified": False}),
    # Look-alike shape: fields copy across, verification never does.
    ("lookalike-namespace",
     SimpleNamespace(assignment_id="task-1", head_sha=HEAD_SHA,
                     qa_verdict="pass", qa_evidence_id="qa-run:1.1:2"),
     DIFF_SHA, {"attestation_verified": False}),
    ("lookalike-namespace-fail",
     SimpleNamespace(assignment_id="task-1", head_sha=HEAD_SHA,
                     qa_verdict="fail", qa_evidence_id="qa-run:1.1:2"),
     DIFF_SHA, {"passed": False, "attestation_verified": False}),
    ("none-outcome", None, DIFF_SHA, dict(_EMPTY_VERDICT)),
    ("empty-namespace", SimpleNamespace(), DIFF_SHA, dict(_EMPTY_VERDICT)),
    ("string-outcome", "pass", DIFF_SHA, dict(_EMPTY_VERDICT)),
    ("missing-head-sha",
     SimpleNamespace(assignment_id="task-1", qa_verdict="pass",
                     qa_evidence_id="qa-run:1.1:2"),
     DIFF_SHA, {"head_sha": "", "attestation_verified": False}),
    ("missing-assignment-id",
     SimpleNamespace(head_sha=HEAD_SHA, qa_verdict="pass",
                     qa_evidence_id="qa-run:1.1:2"),
     DIFF_SHA, {"task_id": "", "attestation_verified": False}),
    ("missing-evidence-id",
     SimpleNamespace(assignment_id="task-1", head_sha=HEAD_SHA,
                     qa_verdict="pass"),
     DIFF_SHA, {"evidence_id": "", "attestation_verified": False}),
    ("missing-qa-verdict",
     SimpleNamespace(assignment_id="task-1", head_sha=HEAD_SHA,
                     qa_evidence_id="qa-run:1.1:2"),
     DIFF_SHA, {"passed": False, "attestation_verified": False}),
    ("none-fields",
     SimpleNamespace(assignment_id=None, head_sha=None, qa_verdict=None,
                     qa_evidence_id=None),
     DIFF_SHA, dict(_EMPTY_VERDICT)),
    ("empty-string-fields",
     SimpleNamespace(assignment_id="", head_sha="", qa_verdict="",
                     qa_evidence_id=""),
     DIFF_SHA, dict(_EMPTY_VERDICT)),
    ("zero-fields",
     SimpleNamespace(assignment_id=0, head_sha=0, qa_verdict=0,
                     qa_evidence_id=0),
     DIFF_SHA, dict(_EMPTY_VERDICT)),
    # The diff digest is the caller's, passed through exactly.
    ("diff-passthrough", _real_outcome_with(), "f" * 64,
     {"diff_sha256": "f" * 64}),
]


@pytest.mark.parametrize(
    "label,outcome,diff_sha256,expected_overrides", _QA_VERDICT_CASES,
    ids=[case[0] for case in _QA_VERDICT_CASES])
def test_qa_verdict_from_outcome_exact(label, outcome, diff_sha256,
                                       expected_overrides):
    actual = evidence.qa_verdict_from_outcome(outcome,
                                              diff_sha256=diff_sha256)
    expected = _expected_verdict(**expected_overrides)
    assert actual == expected, (
        f"{label}: expected {expected!r}, got {actual!r}")
    assert actual.passed is expected.passed
    assert actual.attestation_verified is expected.attestation_verified


def test_qa_verdict_from_outcome_subclass_exact():
    from agent_os_execution_service.ckr6_production.learning import (
        VerifiedEngineeringOutcome)

    class ForgedOutcome(VerifiedEngineeringOutcome):
        pass

    outcome = ForgedOutcome(
        assignment_id="task-1", repository="Blummer92/agent-os",
        issue_number=4310, pr_number=4395, head_sha=HEAD_SHA,
        event_id="event-1", candidate={}, qa_verdict="pass",
        qa_evidence_id="qa-run:1.1:2")
    actual = evidence.qa_verdict_from_outcome(outcome, diff_sha256=DIFF_SHA)
    expected = _expected_verdict(attestation_verified=False)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


def test_qa_verdict_from_real_outcome_without_qa_fields_exact():
    # The real type always carries qa_verdict: omitted, it is present
    # and exactly None (never absent), and the adapted verdict is the
    # exact unverified, not-passing record below.
    from agent_os_execution_service.ckr6_production.learning import (
        VerifiedEngineeringOutcome)

    outcome = VerifiedEngineeringOutcome(
        assignment_id="task-1", repository="Blummer92/agent-os",
        issue_number=4310, pr_number=4395, head_sha=HEAD_SHA,
        event_id="event-1", candidate={})
    assert outcome.qa_verdict is None
    assert outcome.qa_evidence_id is None
    actual = evidence.qa_verdict_from_outcome(outcome, diff_sha256=DIFF_SHA)
    expected = _expected_verdict(
        passed=False, evidence_id="", attestation_verified=False)
    assert actual == expected, f"expected {expected!r}, got {actual!r}"
    assert actual.passed is False
    assert actual.attestation_verified is False


def test_signed_fail_verdict_joins_as_not_passing_exact():
    verdict = evidence.qa_verdict_from_outcome(
        _real_outcome_with(qa_verdict="fail"), diff_sha256=DIFF_SHA)
    actual = build(qa=verdict)
    expected = _expected_record(
        causal_application_proven=False,
        missing=("independent-qa-not-passing",))
    assert actual == expected, f"expected {expected!r}, got {actual!r}"


# Exact normalization table: non-strings and content-free strings are
# "", case/separators fold to single hyphens, homoglyphs and invisibles
# fold away, and leading/trailing separators are stripped.
_NORMALIZED_PRODUCER_CASES = [
    (None, ""), (123, ""), (True, ""), (1.5, ""), (b"worker", ""),
    (["worker"], ""), ({"producer": "worker"}, ""),
    ("", ""), ("---", ""), ("—", ""), ("!!!", ""), ("＿＿", ""),
    ("\u200b", ""), ("   ", ""),
    ("worker", "worker"), ("Worker", "worker"), ("WORKER", "worker"),
    ("coding-worker", "coding-worker"),
    ("coding_worker", "coding-worker"),
    ("CODING WORKER", "coding-worker"),
    ("  Self  ", "self"), ("session", "session"),
    ("signed-independent-qa", "signed-independent-qa"),
    ("Signed Independent QA!", "signed-independent-qa"),
    ("--worker--", "worker"), ("-x-", "x"), ("x-worker-x", "x-worker-x"),
    # Leading and trailing separator runs strip independently.
    ("---x---", "x"), ("---x", "x"), ("x---", "x"), ("-x-y-", "x-y"),
    ("X", "x"), ("xx", "xx"), ("a--b__c  d", "a-b-c-d"),
    ("qa2", "qa2"), ("2qa", "2qa"), ("worker.qa", "worker-qa"),
    ("the worker", "the-worker"), ("claude-code", "claude-code"),
    ("W\u043erker", "worker"),          # Cyrillic о
    ("s\u0435lf", "self"),              # Cyrillic е
    ("w\u03bfrker", "worker"),          # Greek omicron
    ("\uff57\uff4f\uff52\uff4b\uff45\uff52", "worker"),  # fullwidth
    ("work\u200ber", "worker"),         # zero-width space inside
    ("wor\u00adker", "worker"),         # soft hyphen inside
    ("ß", "ss"), ("\ufb01", "fi"),
]


@pytest.mark.parametrize("producer,expected", _NORMALIZED_PRODUCER_CASES)
def test_normalized_producer_exact_table(producer, expected):
    actual = evidence._normalized_producer(producer)
    assert actual == expected, (
        f"_normalized_producer({producer!r}): "
        f"expected {expected!r}, got {actual!r}")
    assert type(actual) is str


# Exact self-attestation table: empty/non-string producers and any
# token containing a worker-side name refuse; independent names pass.
_SELF_ATTESTATION_CASES = [
    (None, True), (123, True), (b"worker", True), (["worker"], True),
    ("", True), ("---", True), ("—", True), ("!!!", True),
    ("\u200b", True),
    ("worker", True), ("Worker", True), ("coding-worker", True),
    ("coding_worker", True), ("CODING WORKER", True),
    ("session", True), ("self", True), ("  Self  ", True),
    ("worker-qa", True), ("self-qa", True), ("coding-agent", True),
    ("claude-code", True), ("coder", True), ("the worker", True),
    ("W\u043erker", True), ("s\u0435lf", True),
    ("\uff57\uff4f\uff52\uff4b\uff45\uff52", True),
    ("work\u200ber", True), ("wor\u00adker", True),
    # Substring semantics: a token merely containing the name refuses.
    ("workerness", True), ("selfish", True), ("sessional", True),
    ("encoding", True), ("xworkerx", True),
    # A banned name split across tokens is not a substring of any
    # token (nor of the hyphen-joined form): not self-attestation.
    ("work-er", False), ("sel-f", False), ("cod-ing", False),
    ("signed-independent-qa", False), ("independent-qa", False),
    ("qa", False), ("external-reviewer", False),
    ("human-reviewer", False), ("ci", False),
    ("github-actions", False), ("signed-qa", False),
    ("reviewer-2", False), ("attestation-service", False),
    ("x", False),
]


@pytest.mark.parametrize("producer,expected", _SELF_ATTESTATION_CASES)
def test_producer_is_self_attestation_exact_table(producer, expected):
    actual = evidence._producer_is_self_attestation(producer)
    assert actual is expected, (
        f"_producer_is_self_attestation({producer!r}): "
        f"expected {expected!r}, got {actual!r}")
