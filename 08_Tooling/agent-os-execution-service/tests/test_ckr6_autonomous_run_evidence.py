"""Independent provider-run and attached signed artifact correlation.

These are local contract tests, not hosted GitHub Actions verification.
"""
import json

import pytest

from agent_os_execution_service.ckr6_production import autonomous_run_evidence as evidence
from agent_os_execution_service.ckr6_production import autonomous_producer as producer

from test_ckr6_autonomous_cycle import (
    env, make_receipt, RUN, REPO, RECEIPT_KEY, A, B,
)


def artifact(receipt):
    return producer._canonical({"payload": dict(receipt.payload), "mac": receipt.mac})


def provider_run():
    return {
        "id": int(RUN), "repository": {"full_name": REPO},
        "path": evidence._SOURCE, "head_branch": "main",
        "status": "completed", "conclusion": "success",
        "event": "workflow_dispatch", "head_sha": "f" * 40,
    }


def verify(receipt, *, run=None, blob=None, id_=RUN):
    return evidence.verify_producer_run_artifact(
        run_id=id_, receipt_key=RECEIPT_KEY,
        fetch_provider_run=lambda _: run if run is not None else provider_run(),
        require_main_revision=lambda _: None,
        fetch_run_artifact=lambda _: blob if blob is not None else artifact(receipt),
    )


def test_valid_run_authenticates_exact_artifact_and_candidate_head(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    result = verify(receipt)
    assert result["id"] == RUN and result["candidate_sha"] == A
    assert result["workflow_path"] == evidence._SOURCE


def test_wrong_workflow_is_never_trusted(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceBlocked, match="provider-untrusted"):
        verify(r, run={**provider_run(), "path": ".github/workflows/unrelated.yml"})


def test_wrong_default_branch_source_is_never_trusted(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceBlocked, match="provider-untrusted"):
        verify(r, run={**provider_run(), "head_branch": "feature"})


def test_run_id_mismatch_blocks_even_with_valid_signature(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    other = str(int(RUN) + 1)
    with pytest.raises(evidence.RunEvidenceBlocked, match="artifact-run-mismatch"):
        verify(r, id_=other, run={**provider_run(), "id": int(other)})


def test_tampered_signed_artifact_is_rejected(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    p = dict(r.payload)
    p["head_sha"] = B
    modified = producer._canonical({"payload": p, "mac": r.mac})
    with pytest.raises(evidence.RunEvidenceBlocked, match="artifact-untrusted"):
        verify(r, blob=modified)


def test_duplicate_artifact_keys_are_not_accepted(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    blob = artifact(r)
    broken = blob[:-1] + b',"mac":"duplicate"}'
    with pytest.raises(evidence.RunEvidenceBlocked, match="artifact-invalid"):
        verify(r, blob=broken)


def test_missing_run_or_artifact_fails_closed(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceBlocked, match="provider-untrusted"):
        verify(r, run={"id": int(RUN)})
    with pytest.raises(evidence.RunEvidenceBlocked, match="artifact-invalid"):
        verify(r, blob=b"untrusted")


@pytest.mark.parametrize("event", ["pull_request_target", "repository_dispatch", "push"])
def test_only_host_dispatched_runs_are_producer_evidence(env, event):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceBlocked, match="provider-untrusted"):
        verify(r, run={**provider_run(), "event": event})


def test_in_progress_or_unreadable_run_is_retryable_not_rejected(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceUnavailable, match="in-progress"):
        verify(r, run={**provider_run(), "status": "in_progress", "conclusion": None})

    def down(_):
        raise RuntimeError("provider 502")
    with pytest.raises(evidence.RunEvidenceUnavailable, match="provider-unavailable"):
        evidence.verify_producer_run_artifact(
            run_id=RUN, receipt_key=RECEIPT_KEY, fetch_provider_run=down,
            fetch_run_artifact=lambda _: b"", require_main_revision=lambda _: None)


def test_completed_failed_run_requests_reproduction(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.ProducerRunFailed):
        verify(r, run={**provider_run(), "conclusion": "failure"})


def test_bad_run_id_fails_before_network(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    with pytest.raises(evidence.RunEvidenceBlocked, match="id-invalid"):
        verify(r, id_="owner-claim")
