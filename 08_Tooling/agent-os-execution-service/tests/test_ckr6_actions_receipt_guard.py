"""Exit-zero cannot rescue a CKR6 refusal or a mismatched receipt."""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service.ckr6_actions_receipt_guard import (
    main, receipt_is_admitted,
)
from test_ckr6_actions_prewrite import event, HEAD, ISSUE, PR


def admitting_receipt():
    return {
        "admitted": True,
        "reason": "prewrite-ckr6-admitted",
        "write_authorized": False,
        "worker_executed": False,
        "merge_authorized": False,
        "pr_number": PR,
        "head_sha": HEAD,
        "linked_issue_number": ISSUE,
        "selector_comment_id": 701,
        "request_comment_id": 700,
        "task_digest": event()["comment"]["body"].split(" task=")[1],
        "producer_result_comment_id": 900,
    }


def test_exact_admission_is_a_prerequisite_not_write_authority():
    assert receipt_is_admitted(admitting_receipt(), event()) is True


@pytest.mark.parametrize("change", [
    lambda r: r.update(admitted=False),
    lambda r: r.update(admitted=1),
    lambda r: r.update(reason="ckr6-boundary-blocked"),
    lambda r: r.update(write_authorized=True),
    lambda r: r.update(worker_executed=True),
    lambda r: r.update(merge_authorized=True),
    lambda r: r.update(pr_number=PR + 1),
    lambda r: r.update(head_sha="f" * 40),
    lambda r: r.update(linked_issue_number=ISSUE + 1),
    lambda r: r.update(selector_comment_id=702),
    lambda r: r.update(request_comment_id=None),
    lambda r: r.update(extra="untrusted"),
    lambda r: r.pop("reason"),
])
def test_main_forces_success_mutants_never_pass_receipt_guard(change):
    receipt = admitting_receipt()
    change(receipt)
    assert receipt_is_admitted(receipt, event()) is False


def test_cli_refusal_receipt_is_rejected_even_when_producer_exited_zero(tmp_path):
    incoming = tmp_path / "event.json"
    outgoing = tmp_path / "receipt.json"
    incoming.write_text(json.dumps(event()), encoding="utf-8")
    outgoing.write_text(json.dumps({
        **admitting_receipt(), "admitted": False, "reason": "ckr6-boundary-blocked"
    }), encoding="utf-8")
    assert main(["--event", str(incoming), "--receipt", str(outgoing)]) == 1
    outgoing.write_text(json.dumps(admitting_receipt()), encoding="utf-8")
    assert main(["--event", str(incoming), "--receipt", str(outgoing)]) == 0


def test_receipt_cli_missing_or_malformed_file_refuses(tmp_path):
    incoming = tmp_path / "event.json"
    outgoing = tmp_path / "receipt.json"
    incoming.write_text(json.dumps(event()), encoding="utf-8")
    assert main(["--event", str(incoming), "--receipt", str(outgoing)]) == 1
    outgoing.write_text("not JSON", encoding="utf-8")
    assert main(["--event", str(incoming), "--receipt", str(outgoing)]) == 1



def test_worker_composition_rejects_missing_protected_claim():
    from agent_os_execution_service.ckr6_actions_receipt_guard import require_claim_bound_worker
    with pytest.raises(ValueError, match="claim-unbound"):
        require_claim_bound_worker(
            admitting_receipt(), event(),
            scheduler_claim=None, worker_request=None,
            provider_invoke=lambda _: None, verify_result=lambda *_: True,
        )


def test_worker_composition_rejects_unverified_prewrite_before_provider():
    from agent_os_execution_service.ckr6_actions_receipt_guard import require_claim_bound_worker
    with pytest.raises(ValueError, match="prewrite-refused"):
        require_claim_bound_worker(
            {**admitting_receipt(), "admitted": False}, event(),
            scheduler_claim=None, worker_request=None,
            provider_invoke=lambda _: None, verify_result=lambda *_: True,
        )
