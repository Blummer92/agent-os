"""Regression tests for mutation lane C+D+E survivors (family E: adversarial
edge cases), PR #4260, worktree mut-b head a127075e.

Each test FAILS on its named mutant (MCDE-xxx) and PASSES on the unmodified
head. See test_mut_cde_transport.py for how to run them.
"""
from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

WT = Path(__file__).resolve().parents[2]
if str(WT) not in sys.path:
    sys.path.insert(0, str(WT))
if str(WT / "08_Tooling/workflow-scheduler/src") not in sys.path:
    sys.path.insert(0, str(WT / "08_Tooling/workflow-scheduler/src"))

import tests.agent_os_issue_acceptance.test_approved_execution_projection as pt  # noqa: E402
import tests.agent_os_issue_acceptance.test_shared_binding_validation as shared  # noqa: E402
from scripts.agent_os_issue_acceptance.approval_records import (  # noqa: E402
    ApprovalKind,
    _approval_id,
    _approval_revision,
    _binding_payload,
    _binding_reasons,
    _digest,
    _status_for_reasons,
    reconstruct_approval_applicability_result,
    reconstruct_approval_binding,
    reconstruct_approval_record,
    serialize_approval_applicability_result,
    serialize_approval_record,
)
from scripts.agent_os_issue_acceptance.approved_execution_projection import (  # noqa: E402
    ApprovedExecutionProjectionResult,
)


def _binding(**over):
    return shared._build("binding", **over)


def _projection(**over):
    return shared._build("projection", **over)


def _binding_dict(**over):
    from scripts.agent_os_issue_acceptance.approval_records import serialize_approval_binding
    return json.loads(serialize_approval_binding(_binding(**over)))


def test_mcde072_projection_revision_number_1_rejected():
    with pytest.raises(ValueError, match="requires a decision revision"):
        _projection(approval_revision_number=1)


def test_mcde074_non_approved_projection_state_rejected():
    with pytest.raises(ValueError, match="requires approved approval state"):
        _projection(approval_state="pending")


def test_mcde075_unsupported_approval_kind_rejected():
    with pytest.raises(ValueError, match="approval_kind is unsupported"):
        _projection(approval_kind="nonsense")


def test_mcde076_unsupported_repository_evidence_type_rejected():
    with pytest.raises(ValueError, match="repository_evidence_type is unsupported"):
        _projection(repository_evidence_type="nonsense")


def test_mcde077_uppercase_hex_proposal_id_rejected():
    with pytest.raises(ValueError, match="proposal_id is malformed"):
        _binding(proposal_id="draft-task-proposal:" + "A" * 64)


def test_mcde078_proposal_id_with_trailing_newline_rejected():
    with pytest.raises(ValueError, match="proposal_id is malformed"):
        _projection(proposal_id="draft-task-proposal:" + "3" * 64 + "\n")


def test_mcde087_approval_applicable_must_be_a_bool():
    _, applicability = pt._approved()[0], pt._approved()[1]
    d = json.loads(serialize_approval_applicability_result(applicability))
    d["approval_applicable"] = 1
    d["status"] = "applicable"
    with pytest.raises(ValueError, match="must be a boolean"):
        reconstruct_approval_applicability_result(d)


def test_mcde088_digest_escapes_non_ascii():
    golden = hashlib.sha256('{"repository":"caf\\u00e9/x"}'.encode("utf-8")).hexdigest()
    assert _digest({"repository": "café/x"}) == golden


def test_mcde089_approval_id_binds_expires_at():
    binding = _binding()
    id1 = _approval_id(ApprovalKind.IMPLEMENTATION, binding, "2026-07-20T13:00:00Z", None)
    id2 = _approval_id(ApprovalKind.IMPLEMENTATION, binding, "2026-07-21T13:00:00Z", None)
    assert id1 != id2


def test_mcde090_approval_revision_binds_decision_id():
    approved, _, _, _, _ = pt._approved()
    other = replace(approved, decision_id="decision-other-407", approval_revision="")
    assert approved.approval_revision != other.approval_revision


def test_mcde091_binding_payload_casefolds_repository():
    # Also killed by the workstream-C adversarial oracle
    # (test_binding_payload_casefolds_repository); the repo suite does not
    # cover this.
    binding = _binding()
    mixed = replace(binding, repository="Blummer92/Agent-OS")
    assert _binding_payload(mixed) == _binding_payload(binding)


def test_mcde093_malformed_binding_proposal_id_rejected():
    with pytest.raises(ValueError, match="proposal_id is malformed"):
        _binding(proposal_id="garbage")


def test_mcde094_malformed_issueplan_id_rejected():
    with pytest.raises(ValueError, match="issueplan_current_state_evidence_id is malformed"):
        _binding(issueplan_current_state_evidence_id="garbage")


def test_mcde095_empty_repository_evidence_type_rejected():
    with pytest.raises(ValueError, match="must be a non-empty string"):
        _binding(repository_evidence_type="")


def test_mcde097_handoff_digest_maps_to_handoff_changed():
    assert _binding_reasons(("handoff_digest",)) == ("handoff.changed",)


def test_mcde098_version_unsupported_maps_to_invalid():
    assert _status_for_reasons(("version.unsupported",)) == "invalid"


def test_mcde100_complete_result_requires_a_projection():
    with pytest.raises(ValueError, match="complete result requires one projection"):
        ApprovedExecutionProjectionResult("complete", None, (), ())


def test_mcde101_non_complete_result_requires_reason_codes():
    with pytest.raises(ValueError, match="non-complete result requires reason codes"):
        ApprovedExecutionProjectionResult("blocked", None, (), ())


def test_mcde108_record_binding_must_be_an_object():
    approved, _, _, _, _ = pt._approved()
    d = json.loads(serialize_approval_record(approved))
    d["binding"] = ["not", "an", "object"]
    with pytest.raises(ValueError, match="binding must be an object"):
        reconstruct_approval_record(d)


def test_mcde110_empty_cohort_reason_code_rejected():
    d = _binding_dict()
    d["cohort_summaries"] = [{"node_ids": ["issue-563"],
                              "classification": "parallel-candidate",
                              "reason_codes": [""]}]
    with pytest.raises(ValueError, match="must contain non-empty strings"):
        reconstruct_approval_binding(d)
