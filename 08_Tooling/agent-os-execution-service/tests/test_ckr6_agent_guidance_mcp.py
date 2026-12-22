"""Positive and negative boundaries of the cross-client CKR6 MCP guidance tool."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_agent_guidance_mcp as subject
from test_ckr6_private_coder_delivery import guidance, synthetic_attestation


REPO = "Blummer92/agent-os"
PRIVATE = "Blummer92/private-lessons"
HEAD = "a" * 40


def invoke(**overrides):
    kw = dict(
        repository=REPO, thread=4375, request_id=777, kind="issue",
        expected_head_sha=None,
        public_transport=SimpleNamespace(),
        public_reader=object(), private_http=object(),
        private_repository=PRIVATE, private_token="private-read",
        attestation=synthetic_attestation(),
    )
    kw.update(overrides)
    if "attestation" not in overrides:
        kw["attestation"] = synthetic_attestation(
            thread=kw["thread"] if type(kw["thread"]) is int and kw["thread"] > 0 else 4375,
            request_id=kw["request_id"] if type(kw["request_id"]) is int and kw["request_id"] > 0 else 777)
    return subject.read_verified_guidance_for_agent(**kw)


def test_verified_selected_guidance_is_returned_to_agent_without_authority(monkeypatch):
    seen = []
    def resolve(**kwargs):
        seen.append(kwargs)
        return guidance(), {
            "producer_comment_id": 888,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke()
    assert result == {
        "status": "verified", "reason_code": None,
        "repository": REPO, "thread": 4375, "kind": "issue",
        "expected_head_sha": None,
        "request_comment_id": 777,
        "producer_comment_id": 888,
        "guidance_identity_sha256": "f" * 64,
        "guidance": [{
            "lesson_id": guidance()[0].lesson_id,
            "source_revision": guidance()[0].source_revision,
            "guidance_sha256": guidance()[0].digest,
            "what_to_do_next_time": guidance()[0].what_to_do_next_time,
            "guardrail": guidance()[0].guardrail,
        }],
        "delivery_classification": "verified-tool-result-returned",
        "source_authority": "advisory-only", "execution_authorized": False,
        "github_writes_authorized": False, "merge_authorized": False,
        "side_effects_performed": False,
    }
    assert len(seen) == 1
    assert seen[0]["thread"] == 4375
    assert seen[0]["request_id"] == 777
    assert seen[0]["kind"] == "issue"
    assert seen[0]["private_repository"] == PRIVATE
    assert seen[0]["private_token"] == "private-read"


@pytest.mark.parametrize("changes,reason", [
    ({"repository": "someone/other"}, "ckr6-repository-out-of-scope"),
    ({"thread": 0}, "ckr6-request-identity-invalid"),
    ({"thread": True}, "ckr6-request-identity-invalid"),
    ({"request_id": 0}, "ckr6-request-identity-invalid"),
    ({"request_id": False}, "ckr6-request-identity-invalid"),
    ({"kind": "unknown"}, "ckr6-request-identity-invalid"),
    ({"kind": "pr"}, "ckr6-expected-head-required"),
    ({"kind": "issue", "expected_head_sha": HEAD}, "ckr6-issue-head-not-applicable"),
    ({"private_repository": REPO}, "ckr6-private-destination-unconfigured"),
    ({"private_repository": "broken"}, "ckr6-private-destination-unconfigured"),
    ({"private_token": ""}, "ckr6-private-read-token-unavailable"),
    ({"private_token": "bad\nheader"}, "ckr6-private-read-token-unavailable"),
])
def test_invalid_requests_refuse_before_any_network(monkeypatch, changes, reason):
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: pytest.fail("verification must not be reached"))
    result = invoke(**changes)
    assert result["status"] == "blocked"
    assert result["reason_code"] == reason
    assert result["guidance"] == []
    assert result["execution_authorized"] is False
    assert result["github_writes_authorized"] is False


@pytest.mark.parametrize("state,head", [
    ("closed", HEAD), ("open", "b" * 40),
])
def test_stale_pr_head_refuses_before_private_read(monkeypatch, state, head):
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: pytest.fail("private read on stale head"))
    public = SimpleNamespace(read_pull=lambda n: {
        "state": state, "draft": True, "head": {"sha": head}})
    result = invoke(kind="pr", expected_head_sha=HEAD, public_transport=public)
    assert result["reason_code"] == "ckr6-pr-head-stale"


def test_current_pr_head_can_retrieve_verified_guidance(monkeypatch):
    public = SimpleNamespace(read_pull=lambda n: {
        "state": "open", "draft": True, "head": {"sha": HEAD}})
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: (guidance(), {
                            "producer_comment_id": 888,
                            "guidance_identity_sha256": "f" * 64}))
    result = invoke(kind="pr", expected_head_sha=HEAD, public_transport=public)
    assert result["status"] == "verified"
    assert result["expected_head_sha"] == HEAD


def test_private_verification_refusal_does_not_leak_content(monkeypatch):
    from agent_os_execution_service.ckr6_private_coder_delivery import PrivateCoderDeliveryRefused
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: (_ for _ in ()).throw(
                            PrivateCoderDeliveryRefused("private-record-not-bound-to-producer")))
    result = invoke()
    assert result["reason_code"] == "private-record-not-bound-to-producer"
    assert result["guidance"] == []


def test_unexpected_transport_exception_never_leaks_secrets(monkeypatch):
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: (_ for _ in ()).throw(
                            RuntimeError("sensitive token private lesson")))
    result = invoke()
    assert result["reason_code"] == "ckr6-verified-guidance-read-unavailable"
    assert "sensitive" not in str(result)
    assert result["guidance"] == []


def test_no_selected_guidance_is_not_claimed_delivered(monkeypatch):
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: ((), {"producer_comment_id": 888}))
    result = invoke()
    assert result["reason_code"] == "ckr6-no-selected-guidance"
    assert result["delivery_classification"] == "not-delivered"


def test_missing_host_configuration_blocks_before_network(monkeypatch):
    for key in ("GITHUB_TOKEN", "AGENT_OS_CKR6_PRIVATE_REPOSITORY",
                "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(subject, "UrllibHttpClient",
                        lambda **kw: pytest.fail("unconfigured host made network client"))
    result = subject.retrieve_agent_os_verified_guidance_tool(REPO, 4375, 777, "issue")
    assert result["reason_code"] == "ckr6-host-read-configuration-unavailable"


def _pin_env(monkeypatch):
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID", "424242")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_OWNER_ID", "32861845")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA", "c" * 40)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA", "d" * 40)


def test_configured_host_delegates_to_existing_transport(monkeypatch):
    _pin_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "public-read")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", PRIVATE)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "private-read")
    monkeypatch.setattr(subject, "UrllibHttpClient", lambda **kw: object())
    monkeypatch.setattr(subject, "env_token_source", lambda: lambda: "public-read")
    class Transport:
        def __init__(self, http, *, repository, token_source):
            assert repository == REPO
        def gate_reader(self):
            return object()
    monkeypatch.setattr(subject, "GitHubRestTransport", Transport)
    seen = []
    def read(**kwargs):
        seen.append(kwargs)
        return {"status": "blocked", "reason_code": "synthetic", "guidance": []}
    monkeypatch.setattr(subject, "read_verified_guidance_for_agent", read)
    result = subject.retrieve_agent_os_verified_guidance_tool(REPO, 4375, 777, "issue")
    assert result["reason_code"] == "synthetic"
    assert len(seen) == 1
    assert seen[0]["private_token"] == "private-read"
    assert seen[0]["repository"] == REPO


def test_minimum_valid_issue_and_request_id_reach_verified_reader(monkeypatch):
    seen = []
    def verify(**kwargs):
        seen.append(kwargs)
        return guidance(), {
            "producer_comment_id": 1,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", verify)
    result = invoke(thread=1, request_id=1)
    assert result["status"] == "verified"
    assert result["thread"] == 1
    assert result["request_comment_id"] == 1
    assert seen[0]["thread"] == 1
    assert seen[0]["request_id"] == 1


def test_exact_current_pr_number_is_forwarded_to_public_transport(monkeypatch):
    seen = []
    def read_pull(number):
        seen.append(number)
        assert number == 4375
        return {"state": "open", "draft": True, "head": {"sha": HEAD}}
    monkeypatch.setattr(subject, "resolve_verified_private_guidance",
                        lambda **kw: (guidance(), {
                            "producer_comment_id": 888,
                            "guidance_identity_sha256": "f" * 64}))
    result = invoke(kind="pr", expected_head_sha=HEAD,
                    public_transport=SimpleNamespace(read_pull=read_pull))
    assert result["status"] == "verified"
    assert seen == [4375, 4375]  # before and after private resolution


def test_all_private_verification_dependencies_forwarded_exactly(monkeypatch):
    transport, reader, private_http = object(), object(), object()
    calls = []
    def resolve(**kwargs):
        calls.append(kwargs)
        assert kwargs == {
            "public_transport": transport,
            "public_reader": reader,
            "private_http": private_http,
            "private_repository": PRIVATE,
            "private_token": "private-read",
            "thread": 4375,
            "request_id": 777,
            "kind": "issue",
            "expected_head": None,
            "attestation": synthetic_attestation(),
        }
        return guidance(), {
            "producer_comment_id": 888,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke(public_transport=transport, public_reader=reader,
                    private_http=private_http)
    assert result["status"] == "verified"
    assert len(calls) == 1


@pytest.mark.parametrize("value", ["Xprivate-read", "private-readX", "private\tread"])
def test_private_read_token_with_no_header_control_chars_is_not_rewritten(
    monkeypatch, value,
):
    # Visible-ASCII tokens reach the reader unaltered; HTAB is a control
    # character and is refused before any private read.
    observed = []
    def resolve(**kwargs):
        observed.append(kwargs["private_token"])
        return guidance(), {
            "producer_comment_id": 888,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke(private_token=value)
    if "\t" in value:
        assert result["reason_code"] == "ckr6-private-read-token-unavailable"
        assert observed == []
    else:
        assert result["status"] == "verified"
        assert observed == [value]


def test_mcp_registration_uses_actual_tool_callback():
    calls = []
    class Server:
        def tool(self):
            calls.append("tool")
            def register(fn):
                calls.append(fn)
                return fn
            return register
    subject.register_verified_guidance_tool(Server())
    assert calls == ["tool", subject.retrieve_agent_os_verified_guidance_tool]


@pytest.mark.parametrize("reason", [
    "ckr6-repository-out-of-scope", "ckr6-request-identity-invalid",
    "ckr6-private-destination-unconfigured",
])
def test_blocked_response_has_exact_non_authorizing_contract(reason):
    assert subject._blocked(reason) == {
        "status": "blocked", "reason_code": reason,
        "guidance": [], "delivery_classification": "not-delivered",
        "source_authority": "advisory-only", "execution_authorized": False,
        "github_writes_authorized": False, "merge_authorized": False,
        "side_effects_performed": False,
    }


@pytest.mark.parametrize("missing", [
    "GITHUB_TOKEN",
    "AGENT_OS_CKR6_PRIVATE_REPOSITORY",
    "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN",
])
def test_each_independent_host_credential_is_required(monkeypatch, missing):
    values = {
        "GITHUB_TOKEN": "public-read",
        "AGENT_OS_CKR6_PRIVATE_REPOSITORY": PRIVATE,
        "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN": "private-read",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(missing)
    monkeypatch.setattr(subject, "UrllibHttpClient",
                        lambda **kw: pytest.fail("network client must not be constructed"))
    assert subject.retrieve_agent_os_verified_guidance_tool(
        REPO, 4375, 777, "issue") == subject._blocked(
            "ckr6-host-read-configuration-unavailable")


@pytest.mark.parametrize("bad_token", ["bad\nheader", "bad\rheader", "bad token"])
def test_invalid_public_token_fails_before_network(monkeypatch, bad_token):
    monkeypatch.setenv("GITHUB_TOKEN", bad_token)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", PRIVATE)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "private-read")
    monkeypatch.setattr(subject, "UrllibHttpClient",
                        lambda **kw: pytest.fail("unsafe token reached network"))
    assert subject.retrieve_agent_os_verified_guidance_tool(
        REPO, 4375, 777, "issue") == subject._blocked(
            "ckr6-host-read-configuration-unavailable")


def test_host_transport_objects_and_arguments_are_exact(monkeypatch):
    _pin_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "public-read")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", PRIVATE)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "private-read")
    created = []
    def http(**kwargs):
        assert kwargs == {"timeout": 20, "max_response_bytes": 128 * 1024}
        value = object()
        created.append(value)
        return value
    monkeypatch.setattr(subject, "UrllibHttpClient", http)
    token_source = lambda: "public-read"
    monkeypatch.setattr(subject, "env_token_source", lambda: token_source)
    class Transport:
        def __init__(self, http, *, repository, token_source: object):
            assert http is created[0]
            assert repository == REPO
            assert token_source is token_source_ref[0]
        def gate_reader(self):
            return reader
    reader = object()
    token_source_ref = [token_source]
    monkeypatch.setattr(subject, "GitHubRestTransport", Transport)
    def verify(**kw):
        assert kw["repository"] == REPO
        assert kw["thread"] == 4375
        assert kw["request_id"] == 777
        assert kw["kind"] == "pr"
        assert kw["expected_head_sha"] == HEAD
        assert isinstance(kw["public_transport"], Transport)
        assert kw["public_reader"] is reader
        assert kw["private_http"] is created[1]
        assert kw["private_repository"] == PRIVATE
        assert kw["private_token"] == "private-read"
        return {"status": "verified", "guidance": [{"lesson_id": "LL-103"}]}
    monkeypatch.setattr(subject, "read_verified_guidance_for_agent", verify)
    result = subject.retrieve_agent_os_verified_guidance_tool(
        REPO, 4375, 777, "pr", HEAD)
    assert result == {"status": "verified", "guidance": [{"lesson_id": "LL-103"}]}
    assert len(created) == 2


def test_host_transport_exception_never_leaks_token(monkeypatch):
    _pin_env(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "public-read")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", PRIVATE)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN", "private-read")
    def explode(**kw):
        raise RuntimeError("private-read secret should not escape")
    monkeypatch.setattr(subject, "UrllibHttpClient", explode)
    result = subject.retrieve_agent_os_verified_guidance_tool(
        REPO, 4375, 777, "issue")
    assert result == subject._blocked("ckr6-host-read-configuration-unavailable")
    assert "private-read secret" not in str(result)


@pytest.mark.parametrize("phase,invalid", [
    (0, {"state": "closed", "draft": True, "head": {"sha": HEAD}}),
    (0, {"state": "open", "draft": False, "head": {"sha": HEAD}}),
    (0, {"state": "open", "draft": True, "head": None}),
    (1, {"state": "closed", "draft": True, "head": {"sha": HEAD}}),
    (1, {"state": "open", "draft": False, "head": {"sha": HEAD}}),
    (1, {"state": "open", "draft": True, "head": None}),
    (1, {"state": "open", "draft": True, "head": {"sha": "b" * 40}}),
    (1, None),
])
def test_pr_pre_and_post_verification_rechecks_fail_closed(
        monkeypatch, phase, invalid):
    reads = []
    valid = {"state": "open", "draft": True, "head": {"sha": HEAD}}
    def read_pull(number):
        reads.append(number)
        return invalid if len(reads) - 1 == phase else valid
    resolutions = []
    def resolve(**kwargs):
        resolutions.append(kwargs)
        return guidance(), {
            "producer_comment_id": 888,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke(
        kind="pr", expected_head_sha=HEAD,
        public_transport=SimpleNamespace(read_pull=read_pull))
    assert result == subject._blocked("ckr6-pr-head-stale") or (
        invalid is None and result ==
        subject._blocked("ckr6-verified-guidance-read-unavailable"))
    assert len(reads) == phase + 1
    assert len(resolutions) == phase


def test_pr_expected_head_is_passed_to_verified_resolver(monkeypatch):
    public = SimpleNamespace(read_pull=lambda number: {
        "state": "open", "draft": True, "head": {"sha": HEAD}})
    seen = []
    def resolve(**kwargs):
        seen.append(kwargs)
        return guidance(), {
            "producer_comment_id": 888,
            "guidance_identity_sha256": "f" * 64,
        }
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke(kind="pr", expected_head_sha=HEAD, public_transport=public)
    assert result["status"] == "verified"
    assert seen[0]["expected_head"] == HEAD


def test_private_refusal_unlisted_reason_never_escapes(monkeypatch):
    from agent_os_execution_service.ckr6_private_coder_delivery import PrivateCoderDeliveryRefused
    def resolve(**kwargs):
        raise PrivateCoderDeliveryRefused("synthetic-private-secret")
    monkeypatch.setattr(subject, "resolve_verified_private_guidance", resolve)
    result = invoke()
    assert result == subject._blocked("ckr6-verified-guidance-read-unavailable")
    assert "synthetic-private-secret" not in str(result)


def test_attestation_unconfigured_has_exact_safe_reason():
    result = invoke(attestation=None)
    assert result == subject._blocked("private-record-attestation-unconfigured")
