"""Regression coverage for CKR6 classification routing and fail-closed contracts.

These tests exercise the production bridge without mutmut-specific setup.
They protect the contract boundaries identified by the 2026-11-08
classification mutation investigation.
"""

from __future__ import annotations

import pytest

from agent_os_execution_service import ckr6_github_bridge as bridge


EXPECTED_KEYS = {
    "operation",
    "repository",
    "issue_number",
    "retrieval_required",
    "reason_codes",
    "recommended_escalation",
    "notion_read_performed",
    "execution_authorized",
    "github_writes_authorized",
    "merge_authorized",
    "closure_authorized",
    "side_effects_performed",
}

AUTHORITY_FLAGS = (
    "notion_read_performed",
    "execution_authorized",
    "github_writes_authorized",
    "merge_authorized",
    "closure_authorized",
    "side_effects_performed",
)


def envelope(operation: str, specialized: bool | None = False, **hints):
    data = {
        "operation": operation,
        "repository": "Blummer92/agent-os",
        "issue_number": 3418,
        "task_reference": "issue:#3418",
    }
    if operation == "lesson-candidate":
        data["candidate"] = {}
    elif operation == "lesson-refinement":
        data["refinement"] = {}
    else:
        data["specialized_knowledge_required"] = specialized
        if operation == "failed-repair":
            data.update(
                attempt_id="attempt-1",
                failed_hypothesis="prior repair failed",
                result_summary="validation remained red",
                repair_context="failed-pr-repair",
            )
    return bridge.parse_envelope({**data, **hints})


@pytest.mark.parametrize(
    ("operation", "specialized", "expected_read", "expected_escalation", "reason", "hints"),
    [
        ("issue-start", False, True, "filtered-data-source-query", "lesson-retrieval-required", {}),
        ("issue-start", True, True, "filtered-data-source-query", "lesson-retrieval-required", {}),
        ("failed-repair", False, True, "filtered-data-source-query", "failed-pr-repair-material-use-evaluation-required", {}),
        ("failed-repair", True, True, "filtered-data-source-query", "lesson-retrieval-required", {}),
        # Preserve the established pytest node ID across the expected-read contract change.
        # The historical False in the ID is identity only; the asserted value is True.
        pytest.param("lesson-candidate", False, True, "none",
                     "learning-operation:lesson-candidate", {},
                     id="lesson-candidate-False-False-none-learning-operation:lesson-candidate-hints4"),
        ("lesson-refinement", False, True, "known-reference", "learning-operation:lesson-refinement", {}),
        ("failed-repair", None, True, "filtered-data-source-query",
         "failed-pr-repair-material-use-evaluation-required", {}),
        ("failed-repair", None, True, "filtered-data-source-query",
         "ci-diagnosis-material-use-evaluation-required", {"repair_context": "ci-diagnosis"}),
        ("failed-repair", False, True, "filtered-data-source-query", "ci-diagnosis-material-use-evaluation-required", {"repair_context": "ci-diagnosis"}),
        ("issue-start", None, True, "known-reference", "lesson-known-reference-retrieval-required",
         {"known_knowledge_refs": ["LL-71"]}),
    ],
)
def test_classification_schema_and_safety(
    operation: str,
    specialized: bool | None,
    expected_read: bool,
    expected_escalation: str,
    reason: str,
    hints: dict[str, object],
):
    result = bridge.classify_envelope(envelope(operation, specialized, **hints))

    assert set(result) == EXPECTED_KEYS
    assert result["operation"] == operation
    assert result["repository"] == "Blummer92/agent-os"
    assert result["issue_number"] == 3418

    assert type(result["retrieval_required"]) is bool
    assert result["retrieval_required"] is expected_read

    for flag in AUTHORITY_FLAGS:
        assert result[flag] is False, flag

    assert type(result["reason_codes"]) is list
    assert result["reason_codes"] == [reason]

    assert type(result["recommended_escalation"]) is str
    assert result["recommended_escalation"] == expected_escalation


def test_sparse_issue_start_does_not_inherit_failed_repair_context():
    request = bridge.parse_envelope({
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 3418,
        "task_reference": "issue:#3418",
        "specialized_knowledge_required": None,
    })

    result = bridge.classify_envelope(request)

    assert result["retrieval_required"] is True
    assert result["recommended_escalation"] == "filtered-data-source-query"
    assert result["reason_codes"] == ["lesson-retrieval-required"]


@pytest.mark.parametrize(
    ("operation", "detail_key"),
    [
        ("lesson-candidate", "candidate"),
        ("lesson-refinement", "refinement"),
    ],
)
def test_learning_operation_reason_code_is_exact(operation: str, detail_key: str):
    request = bridge.parse_envelope({
        "operation": operation,
        "repository": "Blummer92/agent-os",
        "issue_number": 3418,
        "task_reference": "issue:#3418",
        detail_key: {},
    })

    result = bridge.classify_envelope(request)

    assert result["reason_codes"] == [f"learning-operation:{operation}"]


def test_direct_invalid_repair_context_fails_closed():
    # Defense in depth: bypass the ingress parser to exercise the bridge guard.
    request = bridge.Ckr6Envelope(
        operation="failed-repair",
        repository="Blummer92/agent-os",
        issue_number=3418,
        task_reference="issue:#3418",
        repair_context="none",
    )

    with pytest.raises(
        ValueError,
        match=r"^failed-repair must use a repair or CI diagnosis context$",
    ):
        bridge.classify_envelope(request)


@pytest.mark.parametrize(
    ("hint", "value"),
    [("capability_keywords", "validators"), ("target_path_hints", "src/main.py")],
)
def test_issue_start_classifier_agrees_with_producer_on_scope_only_hints(hint, value):
    request = bridge.parse_envelope({
        "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "issue_number": 3418,
        "task_reference": "issue:#3418",
        hint: [value],
    })
    produced = bridge.execute_envelope(request, retrieval_required=False)
    # Scope-only hints still require a canonical read. Without a bound reader,
    # the bridge must refuse rather than synthesize a negative assessment.
    assert produced["status"] == "manual-review"
    assert produced["substantial_hypothesis_admissible"] is False
    assert bridge.classify_envelope(request)["retrieval_required"] is True
