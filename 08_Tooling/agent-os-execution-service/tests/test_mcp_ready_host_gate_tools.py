"""SC-11: Ready host gates exposed as MCP tools in the publication profile.

`verify_ready_admission_receipt` and
`evaluate_provisional_ready_reconciliation` were designed host-side gates
with no callable MCP surface (unlike the closure analogue), so a host had
to execute repo Python itself before/after Mark Ready. These tests prove
the thin tools delegate to the canonical gates, fail closed, grant no
authority, and join the owner-approved chatgpt-governance profile (5 -> 7).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace

from agent_os_execution_service import mcp_server
from agent_os_execution_service.mcp_server import (
    _CHATGPT_PUBLICATION_TOOLS,
    evaluate_agent_os_provisional_ready_reconciliation_tool,
    verify_agent_os_ready_admission_receipt_tool,
)
from scripts.agent_os_issue_labels import ready_admission_actions as ra

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
BODY = "Refs #3446.\n"
PR = 3481
TRIGGER_ID = "issue-comment-trigger:" + "1" * 64


def _receipt(**snapshot_overrides: object) -> dict[str, object]:
    transport = {
        "status": "accepted",
        "reason": ra.READY_ADMISSION_REASON,
        "repository": REPO,
        "issue_number": 3446,
        "comment_id": 9001,
        "logical_trigger_id_or_none": TRIGGER_ID,
        "ready_admission_pr_number_or_none": PR,
        "ready_admission_head_sha_or_none": HEAD,
        "ready_admission_body_sha256_or_none": ra.body_revision(BODY),
    }
    snap = ra.PullRequestReadySnapshot(
        repository=REPO, pr_number=PR, state="open", draft=True, merged=False,
        head_sha=HEAD, title="#3446: ready", body=BODY,
        requested_changes=False, blocking_unresolved=0,
        focused_status="success", aggregate_status="skipped",
        validation_head_sha=HEAD,
    )
    snap = replace(snap, **snapshot_overrides)

    class Provider:
        def read_pull_request(self, repository: str, pr_number: int) -> object:
            return snap

    return ra.evaluate_ready_admission(transport, repository=REPO, provider=Provider())


def _verify(receipt: object, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "repository": REPO,
        "pr_number": PR,
        "receipt": receipt,
        "expected_trigger_id": TRIGGER_ID,
        "current_head_sha": HEAD,
        "current_body": BODY,
    }
    kwargs.update(overrides)
    return verify_agent_os_ready_admission_receipt_tool(**kwargs)


def _assert_non_authorizing(result: dict[str, object]) -> None:
    for flag in (
        "merge_authorized",
        "issue_closure_authorized",
        "workflow_authorized",
        "protected_setting_authorized",
        "production_authorized",
        "external_system_write_authorized",
        "side_effects_performed",
    ):
        assert result[flag] is False, flag


def test_verify_tool_accepts_fresh_matching_admitting_receipt() -> None:
    receipt = _receipt()
    result = _verify(receipt)
    assert result["verified"] is True
    assert result["may_mark_ready"] is True
    assert result["reason_codes"] == []
    assert result["receipt_id"] == receipt["receipt_id"]
    assert result["next_action"] == "host-mark-ready-then-canonical-readback"
    assert result["host_dispatch_contract"] == {
        "host_operation": "mark_pull_request_ready_for_review",
        "readback": {"draft": False},
    }
    assert result["ready_for_review_authorized"] is False
    _assert_non_authorizing(result)
    json.dumps(result)


def test_verify_tool_refuses_missing_forged_stale_duplicate_and_authority_receipts() -> None:
    receipt = _receipt()
    assert _verify(None)["reason_codes"] == ["receipt-missing"]
    forged = dict(receipt, reason_codes=["x"])
    assert "receipt-forged" in _verify(forged)["reason_codes"]
    authority = dict(receipt, merge_authorized=True)
    assert "receipt-malformed" in _verify(authority)["reason_codes"]
    assert "receipt-stale-head" in _verify(receipt, current_head_sha="b" * 40)["reason_codes"]
    assert "receipt-stale-body" in _verify(receipt, current_body=BODY + "edit")["reason_codes"]
    duplicate = _verify(receipt, consumed_receipt_ids=[receipt["receipt_id"]])
    assert "receipt-duplicate" in duplicate["reason_codes"]
    assert "receipt-trigger-mismatch" in _verify(receipt, expected_trigger_id="other")["reason_codes"]
    for result in (_verify(None), _verify(forged), duplicate):
        assert result["verified"] is False
        assert result["may_mark_ready"] is False
        assert result["host_dispatch_contract"] is None
        assert result["next_action"] == "do-not-mark-ready-reevaluate"
        _assert_non_authorizing(result)


def test_verify_tool_refuses_non_admitting_and_invalid_consumed_ids() -> None:
    receipt = _receipt()
    non_admitting = dict(receipt, transition_admissible=False)
    core = {
        k: v for k, v in non_admitting.items()
        if k not in {
            "receipt_id", "ready_for_review_authorized", "merge_authorized",
            "issue_closure_authorized", "workflow_authorized",
            "protected_setting_authorized", "production_authorized",
            "external_system_write_authorized", "side_effects_performed",
        }
    }
    non_admitting["receipt_id"] = "ready-admission-receipt:" + hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert _verify(non_admitting)["reason_codes"] == ["receipt-not-admitting"]
    invalid = _verify(receipt, consumed_receipt_ids=[123])
    assert invalid["verified"] is False
    assert invalid["reason_codes"] == ["consumed-receipt-ids-invalid"]


def test_verify_tool_malformed_receipt_shapes_refuse_not_crash() -> None:
    circular: dict[str, object] = {"schema_version": 1}
    circular["self"] = circular
    for receipt in (circular, {"x": {1, 2}}, {1: "a", "b": 2}):
        result = _verify(receipt)
        assert result["verified"] is False
        assert result["reason_codes"] == ["receipt-malformed"]
    assert _verify(_receipt(), current_body=123)["reason_codes"] == ["receipt-malformed"]


def test_verify_tool_receipt_id_is_unkeyed_provenance_is_external() -> None:
    # Documented limitation (SC-11 review H-1): the receipt id is an
    # unkeyed hash, so a self-minted, self-consistent receipt verifies.
    # Provenance comes from the host retrieving the receipt from the
    # Actions artifact/log surface (#3446), never from this tool; the
    # tool docstring and facade doc state this explicitly. Strengthening
    # to closure-style recompute-from-evidence is a separate owner call.
    receipt = _receipt()
    minted = dict(
        receipt,
        focused_status="failure",
        aggregate_status="failure",
        reason_codes=["self-minted"],
    )
    core = {
        k: v for k, v in minted.items()
        if k not in {
            "receipt_id", "ready_for_review_authorized", "merge_authorized",
            "issue_closure_authorized", "workflow_authorized",
            "protected_setting_authorized", "production_authorized",
            "external_system_write_authorized", "side_effects_performed",
        }
    }
    minted["receipt_id"] = "ready-admission-receipt:" + hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert _verify(minted)["verified"] is True


def _reconcile(**overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "repository": REPO,
        "pr_number": PR,
        "pr_lifecycle_state": "ready",
        "expected_head_sha": HEAD,
        "observed_head_sha": HEAD,
        "validation_head_sha": HEAD,
        "aggregate_status": "success",
    }
    kwargs.update(overrides)
    return evaluate_agent_os_provisional_ready_reconciliation_tool(**kwargs)


def test_reconciliation_tool_converges_on_exact_head_aggregate_success() -> None:
    result = _reconcile()
    assert result["ready_converged"] is True
    assert result["rollback_to_draft_required"] is False
    assert result["reason_codes"] == ["provisional-ready-aggregate-converged"]
    assert result["next_action"] == "retain-ready-and-reacquire-later-gates"
    _assert_non_authorizing(result)
    json.dumps(result)


def test_reconciliation_tool_rolls_back_on_failure_pending_and_drift() -> None:
    failed = _reconcile(aggregate_status="failure")
    assert failed["ready_converged"] is False
    assert failed["rollback_to_draft_required"] is True
    assert failed["next_action"] == "convert-pull-request-back-to-draft"
    pending = _reconcile(aggregate_status="pending")
    assert pending["rollback_to_draft_required"] is True
    assert "provisional-ready-aggregate-pending" in pending["reason_codes"]
    drift = _reconcile(observed_head_sha="b" * 40, validation_head_sha="b" * 40)
    assert drift["rollback_to_draft_required"] is True
    assert "exact-head-drift" in drift["reason_codes"]
    not_ready = _reconcile(pr_lifecycle_state="draft")
    assert not_ready["rollback_to_draft_required"] is True
    assert "pr-not-ready" in not_ready["reason_codes"]
    for result in (failed, pending, drift, not_ready):
        _assert_non_authorizing(result)


def test_both_tools_registered_and_in_publication_profile() -> None:
    registered = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
    assert "verify_agent_os_ready_admission_receipt_tool" in registered
    assert "evaluate_agent_os_provisional_ready_reconciliation_tool" in registered
    assert "verify_agent_os_ready_admission_receipt_tool" in _CHATGPT_PUBLICATION_TOOLS
    assert (
        "evaluate_agent_os_provisional_ready_reconciliation_tool"
        in _CHATGPT_PUBLICATION_TOOLS
    )
    assert len(_CHATGPT_PUBLICATION_TOOLS) == 7
    assert _CHATGPT_PUBLICATION_TOOLS <= registered
