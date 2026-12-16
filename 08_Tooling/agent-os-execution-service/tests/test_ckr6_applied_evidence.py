"""Applied evidence: proven only when every link holds and agrees."""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service import ckr6_applied_evidence as evidence
from agent_os_execution_service.ckr6_guidance_coding_session import GuidanceSessionEvidence
from agent_os_execution_service.ckr6_startup_caller import StartupOutcome

GUIDANCE_SHA = "a" * 64
DIFF_SHA = "d" * 64
HEAD_SHA = "b" * 40


def make_outcome(**overrides):
    values = {
        "admitted": True,
        "reason": "admitted",
        "output": "guidance-bearing output",
        "report": {
            "task_id": "task-1",
            "selected": [{"lesson_id": "LL-1", "source_revision": "rev-1",
                          "guidance_sha256": "e" * 64}],
        },
    }
    values.update(overrides)
    return StartupOutcome(**values)


def make_session(**overrides):
    values = {
        "task_id": "task-1",
        "issue": 4310,
        "lesson_ids": ("LL-1",),
        "guidance_sha256": GUIDANCE_SHA,
        "advisory_context_sha256": "f" * 64,
        "request_id": "request-1",
        "base_sha": "c" * 40,
    }
    values.update(overrides)
    return GuidanceSessionEvidence(**values)


def make_change(**overrides):
    values = {"task_id": "task-1", "diff_sha256": DIFF_SHA, "head_sha": HEAD_SHA}
    values.update(overrides)
    return evidence.ChangeEvidence(**values)


def make_qa(**overrides):
    values = {"producer": "independent-qa", "diff_sha256": DIFF_SHA,
              "head_sha": HEAD_SHA, "passed": True}
    values.update(overrides)
    return evidence.IndependentQaVerdict(**values)


def build(**overrides):
    inputs = {
        "outcome": make_outcome(),
        "session": make_session(),
        "change": make_change(),
        "qa": make_qa(),
        "expected_guidance_sha256": GUIDANCE_SHA,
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
