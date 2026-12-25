"""SC-11: Ready host gates exposed as MCP tools in the publication profile.

H-1 strengthening: verify recomputes the expected receipt from the
caller-supplied fresh snapshot (closure-style), so a self-minted,
self-consistent receipt is refused.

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


def _snapshot_dict(**overrides: object) -> dict[str, object]:
    snap: dict[str, object] = {
        "repository": REPO, "pr_number": PR, "state": "open", "draft": True,
        "merged": False, "head_sha": HEAD, "title": "#3446: ready",
        "body": BODY, "requested_changes": False, "blocking_unresolved": 0,
        "focused_status": "success", "aggregate_status": "skipped",
        "validation_head_sha": HEAD,
    }
    snap.update(overrides)
    return snap


def _verify(receipt: object, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "repository": REPO,
        "pr_number": PR,
        "receipt": receipt,
        "expected_trigger_id": TRIGGER_ID,
        "current_head_sha": HEAD,
        "current_body": BODY,
        "fresh_snapshot": _snapshot_dict(),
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
        assert "receipt-malformed" in result["reason_codes"]
    assert _verify(_receipt(), current_body=123)["reason_codes"] == ["receipt-malformed"]


def _remint(receipt: dict[str, object], **changes: object) -> dict[str, object]:
    minted = dict(receipt, **changes)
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
    return minted


def test_verify_tool_recompute_refuses_self_minted_receipt() -> None:
    # SC-11 H-1 regression (was: documented limitation, minted receipt
    # verified). Closure-style recompute from fresh evidence now refuses
    # every self-consistent receipt the canonical evaluator would not
    # emit from that evidence.
    receipt = _receipt()
    assert _verify(receipt)["verified"] is True
    for changes in (
        {"focused_status": "failure", "aggregate_status": "failure",
         "reason_codes": ["self-minted"]},
        {"aggregate_status": "success", "provisional_ready": False,
         "rollback_to_draft_required": False,
         "reason_codes": ["draft-final-candidate-ready-converged"],
         "next_action": "perform-ready-for-review-at-exact-head"},
        {"next_action": "perform-ready-for-review-at-exact-head"},
    ):
        result = _verify(_remint(receipt, **changes))
        assert result["verified"] is False, changes
        assert result["may_mark_ready"] is False, changes
        assert "receipt-recompute-mismatch" in result["reason_codes"], changes
        assert "receipt-forged" not in result["reason_codes"], changes
        assert result["host_dispatch_contract"] is None, changes
        _assert_non_authorizing(result)


def test_verify_tool_recompute_refuses_drifted_evidence_and_bad_snapshot() -> None:
    receipt = _receipt()
    for snap in (
        _snapshot_dict(requested_changes=True),
        _snapshot_dict(blocking_unresolved=2),
        _snapshot_dict(draft=False),
        _snapshot_dict(title="Closes #2880"),
        _snapshot_dict(focused_status="failure"),
        _snapshot_dict(aggregate_status="success"),  # progression = drift
    ):
        result = _verify(receipt, fresh_snapshot=snap)
        assert result["verified"] is False, snap
        assert "receipt-recompute-mismatch" in result["reason_codes"], snap
    blocked = _verify(receipt, fresh_snapshot=_snapshot_dict(requested_changes=True))
    assert "receipt-evidence-not-admitting" in blocked["reason_codes"]
    for snap in (
        None, {}, _snapshot_dict(extra="x"),
        {k: v for k, v in _snapshot_dict().items() if k != "title"},
        _snapshot_dict(draft=1), _snapshot_dict(blocking_unresolved=True),
        _snapshot_dict(pr_number=PR + 1), _snapshot_dict(head_sha="b" * 40),
    ):
        result = _verify(receipt, fresh_snapshot=snap)
        assert result["verified"] is False, snap
        assert result["reason_codes"] == ["receipt-evidence-invalid"], snap


def test_verify_tool_refuses_empty_trigger_id() -> None:
    # Review F-1: an empty expected_trigger_id is a binding the producer
    # never emits; a minted receipt carrying it must not verify.
    minted = _remint(_receipt(), logical_trigger_id="")
    result = _verify(minted, expected_trigger_id="")
    assert result["verified"] is False
    assert result["reason_codes"] == ["receipt-evidence-invalid"]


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
    assert result["repository"] == REPO and result["pr_number"] == PR
    assert result["expected_head_sha"] == result["observed_head_sha"] == HEAD
    assert result["validation_head_sha"] == HEAD and result["aggregate_status"] == "success"
    assert result["ready_for_review_authorized"] is False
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


def test_snapshot_field_types_and_numeric_boundaries():
    import pytest

    snapshot = _snapshot_dict(pr_number=1, blocking_unresolved=0)
    parsed = mcp_server._ready_snapshot(snapshot)
    assert {key: getattr(parsed, key) for key in snapshot} == snapshot
    for field, value in snapshot.items():
        if type(value) is str:
            invalid, kind = 0, "string"
        elif type(value) is bool:
            invalid, kind = int(value), "bool"
        else:
            continue
        with pytest.raises(ValueError) as caught:
            mcp_server._ready_snapshot({**snapshot, field: invalid})
        assert str(caught.value) == f"fresh_snapshot.{field} must be a built-in {kind}"
    for field, invalid, kind in [
        ("pr_number", 0, "positive"), ("pr_number", True, "positive"),
        ("blocking_unresolved", -1, "non-negative"), ("blocking_unresolved", False, "non-negative"),
    ]:
        with pytest.raises(ValueError) as caught:
            mcp_server._ready_snapshot({**snapshot, field: invalid})
        assert str(caught.value) == f"fresh_snapshot.{field} must be a {kind} built-in integer"
    for bad in (None, {}, {**snapshot, "extra": 1}):
        with pytest.raises(ValueError) as caught:
            mcp_server._ready_snapshot(bad)
        assert str(caught.value) == "fresh_snapshot must carry exactly the Ready evidence fields"


def test_verify_preserves_target_and_fail_closed_wire_contract(monkeypatch):
    from unittest.mock import Mock

    guard = Mock()
    monkeypatch.setattr(mcp_server, "_github_target_entry_guard", guard)
    verify = Mock(side_effect=RecursionError())
    monkeypatch.setattr(mcp_server, "verify_ready_admission_receipt", verify)
    receipt = {"receipt_id": 1}
    response = _verify(receipt, consumed_receipt_ids=["previous"])
    guard.assert_called_once_with(repository=REPO, pr_number=PR, operation="review-pull-request")
    verify.assert_called_once_with(
        receipt, repository=REPO, pr_number=PR, expected_trigger_id=TRIGGER_ID,
        current_head_sha=HEAD, current_body=BODY,
        fresh_snapshot=mcp_server._ready_snapshot(_snapshot_dict()),
        consumed_receipt_ids=frozenset({"previous"}),
    )
    assert response["repository"] == REPO and response["pr_number"] == PR
    assert response["reason_codes"] == ["receipt-malformed"]
    assert response["receipt_id"] is None
    assert response["host_dispatch_contract"] is None
    assert response["next_action"] == "do-not-mark-ready-reevaluate"
    for key in ("admitted", "verified", "may_mark_ready", "ready_performed",
                "ready_for_review_authorized", "github_writes_authorized"):
        assert response[key] is False
    _assert_non_authorizing(response)


def test_reconciliation_keeps_all_bindings_when_evaluator_refuses(monkeypatch):
    from unittest.mock import Mock

    guard = Mock()
    evaluate = Mock(side_effect=ValueError("invalid"))
    monkeypatch.setattr(mcp_server, "_github_target_entry_guard", guard)
    monkeypatch.setattr(mcp_server, "evaluate_provisional_ready_reconciliation", evaluate)
    bindings = dict(repository=REPO, pr_number=PR, expected_head_sha=HEAD,
                    observed_head_sha="b" * 40, validation_head_sha="c" * 40,
                    aggregate_status="failure")
    result = _reconcile(**bindings)
    guard.assert_called_once_with(repository=REPO, pr_number=PR, operation="review-pull-request")
    evaluate.assert_called_once_with(**bindings, pr_lifecycle_state="ready")
    for key, value in bindings.items():
        assert result[key] == value
    assert result["ready_converged"] is False
    assert result["rollback_to_draft_required"] is True
    assert result["reason_codes"] == ["reconciliation-evidence-invalid"]
    assert result["next_action"] == "convert-pull-request-back-to-draft"
    assert result["ready_for_review_authorized"] is False
    _assert_non_authorizing(result)
