"""Focused canonical reconstruction tests for Issue #1935."""
from __future__ import annotations

import json

import pytest

from scripts.agent_os_remote_validation.evidence_bundle import (
    reconstruct_validation_evidence_bundle,
    serialize_validation_evidence_bundle,
)
from tests.agent_os_remote_validation.test_evidence_bundle import _build


def test_canonical_bundle_reconstructs_exactly() -> None:
    bundle = _build()
    payload = serialize_validation_evidence_bundle(bundle)
    rebuilt = reconstruct_validation_evidence_bundle(payload)
    assert rebuilt == bundle
    assert serialize_validation_evidence_bundle(rebuilt) == payload


def test_bundle_reconstruction_rejects_unknown_fields_and_authority() -> None:
    payload = serialize_validation_evidence_bundle(_build())

    unknown = json.loads(json.dumps(payload))
    unknown["surprise"] = "nope"
    with pytest.raises(ValueError, match="fields drifted"):
        reconstruct_validation_evidence_bundle(unknown)

    authority = json.loads(json.dumps(payload))
    authority["execution_authorized"] = True
    with pytest.raises(ValueError, match="must remain false"):
        reconstruct_validation_evidence_bundle(authority)


def test_bundle_reconstruction_rejects_nested_identity_tamper() -> None:
    payload = serialize_validation_evidence_bundle(_build())

    result_tamper = json.loads(json.dumps(payload))
    result_tamper["command_results"][0]["result_id"] = "command-result:" + "0" * 64
    with pytest.raises(ValueError, match="command_result identity mismatch"):
        reconstruct_validation_evidence_bundle(result_tamper)

    bundle_tamper = json.loads(json.dumps(payload))
    bundle_tamper["bundle_id"] = "validation-evidence-bundle:" + "0" * 64
    with pytest.raises(ValueError, match="bundle ID mismatch"):
        reconstruct_validation_evidence_bundle(bundle_tamper)


def test_bundle_reconstruction_rejects_noncanonical_nested_plan() -> None:
    payload = serialize_validation_evidence_bundle(_build())
    malformed = json.loads(json.dumps(payload))
    malformed["validation_plan"]["commands"].append("python -m pytest unexpected")
    with pytest.raises(ValueError):
        reconstruct_validation_evidence_bundle(malformed)


def _rehash(payload: dict) -> None:
    from scripts.agent_os_execution_checkpoint.identity import domain_digest

    for row in payload["command_results"]:
        row["result_id"] = domain_digest(
            "agent-os-command-result", {k: v for k, v in row.items() if k != "result_id"}
        ).replace("agent-os-command-result:", "command-result:", 1)
    payload["bundle_id"] = domain_digest(
        "agent-os-validation-evidence-bundle",
        {k: v for k, v in payload.items() if k != "bundle_id"},
    ).replace("agent-os-validation-evidence-bundle:", "validation-evidence-bundle:", 1)


@pytest.mark.parametrize("rehash", [False, True], ids=["old-ids", "recomputed-ids"])
@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("pull_request", 563, "plan.pull-request-mismatch"),
        ("command_set_digest", "f" * 64, "plan.command-digest-mismatch"),
        ("reason_codes", ["z", "a"], "bundle.reason-codes-noncanonical"),
        ("reason_codes", ["a", "a"], "bundle.reason-codes-noncanonical"),
        ("details", ["z", "a"], "bundle.details-noncanonical"),
        ("command_results", [], "results.missing"),
        ("started_at", "2026-7-24T14:00:00Z", "bundle.timestamp"),
        ("started_at", "2026-07-24T14:00:00+00:00", "bundle.timestamp"),
        ("started_at", "2026-07-24T14:00:00.000Z", "bundle.timestamp"),
        ("runner_id", "bad+runner", "bundle.runner-id"),
        ("invocation_id", "bad invocation", "bundle.invocation-id"),
    ],
)
def test_bundle_revalidates_semantics_with_or_without_rehash(
    key: str, value: object, reason: str, rehash: bool
) -> None:
    payload = serialize_validation_evidence_bundle(_build())
    payload[key] = value
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match=reason):
        reconstruct_validation_evidence_bundle(payload)


@pytest.mark.parametrize("rehash", [False, True], ids=["old-ids", "recomputed-ids"])
def test_failed_result_cannot_be_relabelled_passed(rehash: bool) -> None:
    from tests.agent_os_remote_validation.test_evidence_bundle import _plan, _result

    plan = _plan()
    original = _build(plan=plan, results=(_result(plan, status="failed", exit_code=1),))
    payload = serialize_validation_evidence_bundle(original)
    assert reconstruct_validation_evidence_bundle(payload).reason_codes == ("results.failed",)
    payload["status"] = "passed"
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match="results.failed"):
        reconstruct_validation_evidence_bundle(payload)


@pytest.mark.parametrize("rehash", [False, True], ids=["old-ids", "recomputed-ids"])
@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("invocation_id", "other-invocation", "invocation-id-mismatch"),
        ("runner_id", "other-runner", "runner-id-mismatch"),
        ("source_head_sha", "d" * 40, "source-head-sha-mismatch"),
        ("tested_sha", "d" * 40, "tested-sha-mismatch"),
        ("plan_id", "validation-plan:" + "d" * 64, "plan-id-mismatch"),
        ("diagnostic_summary", "token=synthetic-control", "diagnostic-invalid"),
        ("diagnostic_summary", "control\x00character", "diagnostic-invalid"),
        ("exit_code", False, "exit-code-invalid"),
    ],
)
def test_recomputed_result_still_matches_bundle(
    key: str, value: object, reason: str, rehash: bool
) -> None:
    payload = serialize_validation_evidence_bundle(_build())
    payload["command_results"][0][key] = value
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match=reason):
        reconstruct_validation_evidence_bundle(payload)


@pytest.mark.parametrize("rehash", [False, True], ids=["old-id", "recomputed-id"])
@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("projection_id", "projection:" + "f" * 64, "projection.projection-id-mismatch"),
        ("proposal_id", "proposal:" + "f" * 64, "projection.proposal-id-mismatch"),
        ("approval_id", "approval:" + "f" * 64, "projection.approval-id-mismatch"),
        ("implementation_contract_fingerprint", "f" * 64, "projection.implementation-contract-mismatch"),
    ],
)
@pytest.mark.parametrize("pre_pr", [False, True], ids=["pr-bound", "pr-less"])
def test_bundle_cannot_replace_independently_supplied_projection(
    key: str, value: object, reason: str, rehash: bool, pre_pr: bool
) -> None:
    from tests.agent_os_remote_validation.test_evidence_bundle import _projection
    from tests.agent_os_remote_validation.test_pre_pr_evidence_bundle import _bundle, _plan

    projection = _projection()
    bundle = _bundle(_plan()) if pre_pr else _build()
    payload = serialize_validation_evidence_bundle(bundle)
    assert reconstruct_validation_evidence_bundle(payload, expected_projection=projection) == bundle
    payload[key] = value
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match=reason):
        reconstruct_validation_evidence_bundle(payload, expected_projection=projection)


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("command_results", [], "results.missing"),
        ("reason_codes", ["z", "a"], "bundle.reason-codes-noncanonical"),
        ("execution_authorized", True, "execution_authorized must remain false"),
        ("plan_id", "pre-pr-validation-plan:" + "f" * 64, "plan.plan-id-mismatch"),
    ],
)
@pytest.mark.parametrize("rehash", [False, True])
def test_pre_pr_bundle_refuses_payload_drift(key, value, reason, rehash) -> None:
    from tests.agent_os_remote_validation.test_pre_pr_evidence_bundle import _bundle, _plan

    payload = serialize_validation_evidence_bundle(_bundle(_plan()))
    payload[key] = value
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match=reason):
        reconstruct_validation_evidence_bundle(payload)


@pytest.mark.parametrize("flag", ["authoritative", "execution_authorized"])
def test_bundle_serialization_does_not_erase_authority_flag(flag: str) -> None:
    bundle = _build()
    object.__setattr__(bundle, flag, True)
    with pytest.raises(ValueError, match=f"{flag} must remain false"):
        serialize_validation_evidence_bundle(bundle)


def test_valid_bundle_for_other_pr_cannot_replace_independent_plan() -> None:
    from dataclasses import replace

    from tests.agent_os_remote_validation.test_evidence_bundle import _plan, _projection

    first = _build()
    other_pr = _build(plan=replace(_plan(), pull_request=563), expected_pull_request=563)
    assert first.reason_codes == other_pr.reason_codes == ()
    assert first.plan_id != other_pr.plan_id
    assert first.bundle_id != other_pr.bundle_id
    payload = serialize_validation_evidence_bundle(other_pr)
    assert reconstruct_validation_evidence_bundle(payload) == other_pr
    with pytest.raises(ValueError, match="plan.expected-id-mismatch"):
        reconstruct_validation_evidence_bundle(
            payload, expected_projection=_projection(), expected_plan_id=first.plan_id
        )


@pytest.mark.parametrize(
    ("rehash", "reason"),
    [(False, "command_result identity mismatch"), (True, "bundle.expected-id-mismatch")],
    ids=["old-ids", "recomputed-ids"],
)
def test_truncation_change_cannot_replace_captured_bundle(rehash: bool, reason: str) -> None:
    from dataclasses import replace

    from tests.agent_os_remote_validation.test_evidence_bundle import _plan, _result

    plan = _plan()
    result = replace(
        _result(plan, diagnostic_summary="bounded tail"), diagnostic_truncated=True
    )
    bundle = _build(plan=plan, results=(result,))
    payload = serialize_validation_evidence_bundle(bundle)
    assert reconstruct_validation_evidence_bundle(
        payload, expected_bundle_id=bundle.bundle_id
    ) == bundle
    payload["command_results"][0]["diagnostic_truncated"] = False
    if rehash:
        _rehash(payload)
    with pytest.raises(ValueError, match=reason):
        reconstruct_validation_evidence_bundle(payload, expected_bundle_id=bundle.bundle_id)
