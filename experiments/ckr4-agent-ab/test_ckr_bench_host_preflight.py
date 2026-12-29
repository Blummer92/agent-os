"""Synthetic host-readiness tests: no credentials or live model requests."""
from __future__ import annotations

import json
import os

import pytest

import ckr_bench_host_preflight as host
from test_ckr_bench_qwen_receiver import (
    DIGEST, HOST, PLACEBO, SOURCE, TASK, spec, verified,
)


def settings(configuration):
    from ckr_bench_qwen_receiver import _hash
    return {
        "AGENT_OS_CKR6_PRIVATE_REPOSITORY": "Blummer92/agent-os-ckr6-lessons",
        "GITHUB_TOKEN": "public-proof",
        "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN": "private-reader",
        "AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY": "a" * 64,
        "AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED": "enabled",
        "AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256": _hash(
            json.dumps(configuration, sort_keys=True, separators=(",", ":"),
                       allow_nan=False)),
    }


def test_missing_config_does_not_inspect_local_private_model():
    calls = []
    result = host.readiness(spec(), SOURCE, env={},
                            model_digest_reader=lambda: calls.append("model") or DIGEST,
                            guidance_reader=lambda *a: calls.append("guidance"))
    assert result["status"] == "BLOCKED_NO_DISPATCH"
    assert result["model_requests"] == 0
    assert "private-repo-read-credential-unavailable" in result["reasons"]
    assert calls == []


def test_public_github_actions_never_becomes_a_trusted_host():
    e = settings(spec())
    e["GITHUB_ACTIONS"] = "true"
    result = host.readiness(spec(), SOURCE, env=e)
    assert result["status"] == "BLOCKED_NO_DISPATCH"
    assert "public-actions-host-not-allowed" in result["reasons"]


def test_model_digest_must_match_before_private_guidance_lookup(tmp_path):
    configuration = spec()
    e = settings(configuration)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        result = host.readiness(configuration, SOURCE, env=e,
                                model_digest_reader=lambda: "f" * 64,
                                fence_opener=lambda env: os.dup(fd),
                                guidance_reader=lambda *a: pytest.fail(
                                    "untrusted model must never read guidance"))
        assert "installed-qwen-model-digest-mismatch" in result["reasons"]
        assert result["status"] == "BLOCKED_NO_DISPATCH"
    finally:
        os.close(fd)


def test_full_synthetic_read_only_host_preflight_still_has_zero_dispatch(
    tmp_path, monkeypatch,
):
    configuration = spec()
    e = settings(configuration)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(host, "private_attestation_from_host_config",
                        lambda *a, **kw: object())
    try:
        result = host.readiness(configuration, SOURCE, env=e,
                                model_digest_reader=lambda: DIGEST,
                                fence_opener=lambda env: os.dup(fd),
                                guidance_reader=lambda *args: verified())
    finally:
        os.close(fd)
    assert result["status"] == "READY_FOR_SEPARATE_OWNER_DISPATCH"
    assert result["reasons"] == []
    assert result["model_requests"] == 0
    assert result["dispatch_fence_claimed"] is False
    assert result["private_guidance_text_returned"] is False
    assert result["independent_qa_performed"] is False


def test_owner_activation_and_manifest_are_separate_boundaries():
    configuration = spec()
    e = settings(configuration)
    del e["AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED"]
    e["AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256"] = "b" * 64
    result = host.readiness(configuration, SOURCE, env=e)
    assert "owner-trial-activation-not-enabled" in result["reasons"]
    assert "owner-trial-manifest-not-pinned" in result["reasons"]


def test_untrusted_local_source_never_used_for_qualified_preflight():
    configuration = spec()
    result = host.readiness(configuration, "flag = True\n",
                            env=settings(configuration))
    assert "frozen-source-or-trial-identity-invalid" in result["reasons"]


def test_absent_installed_signed_receipt_fails_closed(tmp_path, monkeypatch):
    configuration = spec()
    e = settings(configuration)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(host, "private_attestation_from_host_config",
                        lambda *a, **kw: None)
    try:
        result = host.readiness(configuration, SOURCE, env=e,
                                model_digest_reader=lambda: DIGEST,
                                fence_opener=lambda env: os.dup(fd),
                                guidance_reader=lambda *args: pytest.fail(
                                    "no private read on absent pin"))
    finally:
        os.close(fd)
    assert result["status"] == "BLOCKED_NO_DISPATCH"
    assert result["reasons"] == ["owner-installed-record-attestation-missing"]
