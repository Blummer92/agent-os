"""Applied evidence: proven only when every link holds and agrees."""
from __future__ import annotations

import json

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
