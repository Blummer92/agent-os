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
    lambda r: r.update(task_digest="f" * 64),
    lambda r: r.update(request_comment_id=702),
    lambda r: r.update(request_comment_id=True),
    lambda r: r.update(producer_result_comment_id=0),
    lambda r: r.update(producer_result_comment_id=-1),
    lambda r: r.update(producer_result_comment_id=True),
    lambda r: r.update(producer_result_comment_id="900"),
    lambda r: r.update(selector_comment_id=True),
    lambda r: r.update(head_sha=HEAD.upper()),
    lambda r: r.update(linked_issue_number=PR),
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


def test_repair_worker_refuses_issue_start_only_receipt_even_if_all_other_bindings_match():
    from agent_os_execution_service.ckr6_actions_receipt_guard import require_claim_bound_worker
    from agent_os_execution_service.coding_worker_contract import (
        CodingWorkerRequest, CodingWorkerOperation, CODING_WORKER_SCHEMA_VERSION,
    )

    repair = CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id="repair-attempt-1",
        repository="Blummer92/agent-os",
        issue_or_handoff_identity="2425",
        base_sha=HEAD,
        workspace_identity="isolated-checkout",
        operation=CodingWorkerOperation.REPAIR,
        implementation_packet_source_identity="packet-1",
        executor_handoff_id="handoff-1",
        allowed_paths=("scratch",),
        forbidden_paths=(".github",),
    )
    claim = {
        "workflow_id": "wf-1",
        "task_id": repair.task_id,
        "assignment_id": repair.task_id,
        "owner": "Blummer92",
        "request_id": repair.request_id,
        "repository": repair.repository,
        "pr_number": PR,
        "head_sha": HEAD,
        "issue_number": ISSUE,
    }
    invoked = []
    with pytest.raises(ValueError, match="ckr6-failed-repair-reentry-unconnected"):
        require_claim_bound_worker(
            admitting_receipt(), event(),
            scheduler_claim=claim,
            worker_request=repair,
            provider_invoke=lambda _: invoked.append("invoked"),
            verify_result=lambda *_: True,
        )
    assert invoked == []

@pytest.mark.parametrize("move_claim_with_checkout", [False, True])
def test_worker_checkout_head_is_not_pr_base_branch_commit(move_claim_with_checkout):
    from agent_os_execution_service.ckr6_actions_receipt_guard import require_claim_bound_worker
    from _scheduler_coding_worker_fixtures import worker_request
    from dataclasses import replace

    checkout = worker_request()
    claim = {
        "workflow_id": "wf", "task_id": checkout.task_id, "owner": "owner",
        "request_id": checkout.request_id, "repository": checkout.repository,
        "pr_number": PR, "head_sha": HEAD, "issue_number": ISSUE,
        "assignment_id": checkout.task_id,
    }
    # The PR base branch may be an entirely different commit. That identity
    # never authorizes worker execution; the exact checkout/PR head does.
    pr_base_commit_sha = "b" * 40
    assert pr_base_commit_sha != HEAD
    adapter = require_claim_bound_worker(
        admitting_receipt(), event(), scheduler_claim=claim,
        worker_request=checkout, provider_invoke=lambda *_: None,
        verify_result=lambda *_: True,
    )
    assert adapter is not None
    bad_checkout = replace(checkout, base_sha=pr_base_commit_sha, request_id="")
    bad_claim = dict(claim, request_id=bad_checkout.request_id)
    if move_claim_with_checkout:
        bad_claim["head_sha"] = pr_base_commit_sha
    with pytest.raises(ValueError, match="claim-mismatch"):
        require_claim_bound_worker(
            admitting_receipt(), event(), scheduler_claim=bad_claim,
            worker_request=bad_checkout, provider_invoke=lambda *_: None,
            verify_result=lambda *_: True,
        )


