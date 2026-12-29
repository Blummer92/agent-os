"""Adversarial synthetic regressions for the PR #4467 hardening findings.

Fake transports/readers/providers and temporary files only: no private
lesson data, credentials, provider, worker, or network is reachable.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from dataclasses import replace
from types import MappingProxyType, SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_coder_delivery as delivery
from agent_os_execution_service import ckr6_private_github_handoff as handoff
from agent_os_execution_service.ckr6_model_gateway.provider import (
    HttpProviderBackend, ProviderDelivery,
)
from test_ckr6_private_cli_mutation_regressions import canonical_comment, cli_args, configure_host
from test_ckr6_private_coder_delivery import (
    COMMIT_SHA, REPOSITORY_ID, attestation_for, guidance, synthetic_attestation,
)

REPO = "Blummer92/private-lessons"
HEAD = "a" * 40


# --- credential shape -------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "", None, 7, b"token", "has space", "tab\ttoken", "ctl\x01token",
    "del\x7ftoken", "new\nline", "carriage\rreturn", "nul\x00token",
    "padded ", " padded", "non-ascii-é", "x" * 513,
])
def test_credential_shape_rejects_controls_padding_and_oversize(bad):
    assert handoff.valid_credential(bad) is False


@pytest.mark.parametrize("good", ["a", "private-token", "ghp_ABC-123.xyz", "x" * 512])
def test_credential_shape_accepts_bounded_visible_ascii(good):
    assert handoff.valid_credential(good) is True


# --- strict JSON ------------------------------------------------------------

@pytest.mark.parametrize("raw", [
    b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b'{"a":-Infinity}',
    b'{"a":' + b"9" * 65 + b"}", b'{"a":1e999}', b'{"a":' + b"1" * 65 + b".0}",
    b"[" * 65 + b"0" + b"]" * 65, b'{"a":"\\ud800"}', b"\xff{}", b"",
    b"{}", b'{"a":1} trailing', b'{"a":01}',
])
def test_strict_json_rejects_ambiguous_or_unbounded(raw):
    limit = 2 if raw == b"{}" else 4096
    if raw == b"{}":
        assert handoff.strict_json_loads(raw, max_bytes=2) == {}
        with pytest.raises(ValueError, match="^strict-json-invalid$"):
            handoff.strict_json_loads(raw, max_bytes=1)
        return
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(raw, max_bytes=limit)


def test_strict_json_accepts_bounded_depth_and_exact_types():
    raw = b'{"a":[1,2.5,true,null,"x{y[z]"],"b":{"c":"d"}}'
    assert handoff.strict_json_loads(raw, max_bytes=len(raw)) == {
        "a": [1, 2.5, True, None, "x{y[z]"], "b": {"c": "d"}}
    deep = b"[" * 64 + b"0" + b"]" * 64
    value = handoff.strict_json_loads(deep, max_bytes=4096)
    for _ in range(64):
        value = value[0]
    assert value == 0
    assert handoff.strict_json_loads('{"a":1}', max_bytes=16) == {"a": 1}
    with pytest.raises(ValueError):
        handoff.strict_json_loads(123, max_bytes=16)


# --- bounded regular files --------------------------------------------------

def test_bounded_file_rejects_symlink_dangling_fifo_and_oversize(
        tmp_path, monkeypatch):
    target = tmp_path / "task.txt"
    target.write_text("synthetic")
    alias = tmp_path / "alias.txt"
    alias.symlink_to(target)
    dangling = tmp_path / "dangling.txt"
    dangling.symlink_to(tmp_path / "absent.txt")
    for path, code in ((alias, "bounded-file-symlink"),
                       (dangling, "bounded-file-symlink"),
                       (tmp_path / "absent.txt", "bounded-file-unavailable")):
        with pytest.raises(ValueError, match="^" + code + "$"):
            handoff.read_bounded_regular_file(str(path), max_bytes=64)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    real_open = os.open

    def guarded_open(path, flags, *args, **kwargs):
        if path == "fifo" and not flags & os.O_NONBLOCK:
            # Fail fast: delegating would block forever on the FIFO.
            raise AssertionError(
                f"FIFO opened without O_NONBLOCK: flags={flags:#o}")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(handoff.os, "open", guarded_open)
    with pytest.raises(ValueError, match="^bounded-file-not-regular$"):
        handoff.read_bounded_regular_file(str(fifo), max_bytes=64)
    monkeypatch.undo()
    with pytest.raises(ValueError, match="^bounded-file-size-invalid$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=4)
    assert handoff.read_bounded_regular_file(str(target), max_bytes=9) == b"synthetic"
    hard = tmp_path / "hard.txt"
    os.link(target, hard)
    with pytest.raises(ValueError, match="^bounded-file-not-regular$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=64)
    for bad in ("", None, 7):
        with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
            handoff.read_bounded_regular_file(bad, max_bytes=64)


def test_bounded_file_rejects_parent_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "task.txt").write_text("synthetic")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="^bounded-file-symlink$"):
        handoff.read_bounded_regular_file(str(alias / "task.txt"), max_bytes=64)


# --- attestation pin --------------------------------------------------------

def _env(**changes):
    env = {
        "AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": str(REPOSITORY_ID),
        "AGENT_OS_CKR6_PRIVATE_OWNER_ID": "32861845",
        "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA": COMMIT_SHA,
        "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": "d" * 40,
    }
    env.update(changes)
    return env


def test_attestation_from_env_exact_and_fail_closed():
    pin = handoff.private_attestation_from_env(
        _env(), repository=REPO, thread=4375, request_id=777)
    assert pin == synthetic_attestation()
    for changes in (
        {"AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": "0424242"},
        {"AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": " 424242"},
        {"AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": "+424242"},
        {"AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": "9" * 20},
        {"AGENT_OS_CKR6_PRIVATE_OWNER_ID": "1"},
        {"AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA": "C" * 40},
        {"AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": "d" * 39},
        {"AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": ""},
    ):
        assert handoff.private_attestation_from_env(
            _env(**changes), repository=REPO, thread=4375,
            request_id=777) is None
    assert handoff.private_attestation_from_env(
        {}, repository=REPO, thread=4375, request_id=777) is None
    assert handoff.private_attestation_from_env(
        _env(), repository="Blummer92/agent-os", thread=4375,
        request_id=777) is None


def test_attestation_matches_rejects_substitution():
    pin = synthetic_attestation()
    args = dict(repository=REPO, thread=4375, request_id=777)
    assert handoff.attestation_matches(pin, **args) is True
    # Shape-valid pins with substituted numeric IDs still "match" here;
    # the live repository identity check is what refuses them (covered
    # by test_private_read_rejects_repo_identity_substitution).
    assert handoff.attestation_matches(replace(pin, repository_id=1), **args) is True
    for changed in (
        replace(pin, owner_id=1),
        replace(pin, path="ckr6/v1/issues/1/requests/777.json"),
        replace(pin, commit_sha="C" * 40),
        replace(pin, blob_sha="d" * 39),
        replace(pin, repository="Blummer92/other-private"),
        None, "pin",
    ):
        assert handoff.attestation_matches(changed, **args) is False
    assert handoff.attestation_matches(pin, **{**args, "thread": 4376}) is False
    assert handoff.attestation_matches(pin, **{**args, "request_id": 778}) is False
    assert handoff.attestation_matches(
        pin, **{**args, "repository": "Blummer92/other-private"}) is False


# --- private record provenance ----------------------------------------------

class _PrivateAPI:
    def __init__(self, record, *, repo_changes=None, file_changes=None):
        self.record = record
        self.repo_changes = repo_changes or {}
        self.file_changes = file_changes or {}
        self.calls = []

    def request(self, method, url, *, headers):
        self.calls.append(url)
        if url.endswith("/repos/" + REPO):
            info = {"id": REPOSITORY_ID, "private": True, "archived": False,
                    "full_name": REPO,
                    "owner": {"login": "Blummer92", "id": 32861845}}
            info.update(self.repo_changes)
            return SimpleNamespace(status=200, body=json.dumps(info).encode())
        raw = json.dumps(self.record).encode()
        blob = b"blob " + str(len(raw)).encode() + b"\0" + raw
        payload = {"type": "file",
                   "path": "ckr6/v1/issues/4375/requests/777.json",
                   "encoding": "base64",
                   "content": base64.b64encode(raw).decode(),
                   "size": len(raw),
                   "sha": hashlib.sha1(blob).hexdigest()}
        payload.update(self.file_changes)
        return SimpleNamespace(status=200, body=json.dumps(payload).encode())


def _read(api, pin):
    return delivery.read_private_guidance_record(
        repository=REPO, token="private-token", thread=4375,
        request_id=777, http=api, attestation=pin)


def test_private_read_requires_pin_before_any_http():
    api = _PrivateAPI({"schema": "synthetic"})
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-attestation-unconfigured$"):
        _read(api, None)
    assert api.calls == []


@pytest.mark.parametrize("changes", [
    {"id": 999}, {"id": str(REPOSITORY_ID)}, {"archived": True},
    {"archived": None}, {"full_name": "blummer92/private-lessons"},
    {"owner": {"login": "Blummer92", "id": 1}},
    {"owner": {"login": "blummer92", "id": 32861845}},
    {"private": False},
])
def test_private_read_rejects_repo_identity_substitution(changes):
    record = {"schema": "synthetic"}
    api = _PrivateAPI(record, repo_changes=changes)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-destination-not-private$"):
        _read(api, attestation_for(json.dumps(record).encode()))
    assert len(api.calls) == 1


def test_private_read_pinned_ref_and_swapped_record_refused():
    record = {"schema": "synthetic"}
    raw = json.dumps(record).encode()
    api = _PrivateAPI(record)
    assert _read(api, attestation_for(raw)) == record
    assert api.calls[1].endswith(
        "/contents/ckr6/v1/issues/4375/requests/777.json?ref=" + COMMIT_SHA)
    # Same path, different bytes after producer verification: blob pin bites.
    swapped = _PrivateAPI({"schema": "swapped"})
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-blob-mismatch$"):
        _read(swapped, attestation_for(raw))
    for changes in ({"size": len(raw) + 1}, {"size": str(len(raw))},
                    {"content": base64.b64encode(raw).decode() + " "},
                    {"content": base64.b64encode(raw).decode().replace("=", "")}):
        api = _PrivateAPI(record, file_changes=changes)
        with pytest.raises(delivery.PrivateCoderDeliveryRefused):
            _read(api, attestation_for(raw))


# --- canonical request authorization ----------------------------------------

def _resolve(monkeypatch, *, body, kind="pr", head=HEAD, select_result=None):
    record = canonical_comment(body, thread=4375) if not body.startswith("/agent-os") else {
        "id": 777, "body": body,
        "user": {"login": "Blummer92", "id": 32861845},
        "created_at": "2026-12-22T12:00:00Z",
        "updated_at": "2026-12-22T12:00:00Z",
        "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4375",
    }
    transport = SimpleNamespace(get_issue_comment=lambda repo, rid: record)
    monkeypatch.setattr(
        delivery, "select_ckr6_result_comment",
        (lambda *a, **kw: select_result) if select_result is not None
        else (lambda *a, **kw: pytest.fail("selection reached")))
    return delivery.resolve_verified_private_guidance(
        public_transport=transport,
        public_reader=SimpleNamespace(read_issue_comments=lambda repo, thread: []),
        private_http=object(), private_repository=REPO,
        private_token="private-token", thread=4375, request_id=777,
        kind=kind, expected_head=head, attestation=synthetic_attestation())


@pytest.mark.parametrize("reference", [
    "Quoted stale approval: PR #4375 " + HEAD,
    "PR #4375 and PR #4376 " + HEAD,
    "PR #4376 " + HEAD,
    "PR #4375 " + "f" * 40,
    "PR #4375 " + HEAD + " " + "f" * 40,
    "PR #4375 " + HEAD.upper(),
    "PR #4375",
    HEAD,
])
def test_quoted_or_ambiguous_pr_reference_never_authorizes(monkeypatch, reference):
    # "Quoted stale..." still names exactly one PR/head in task_reference;
    # the canonical gate contract accepts that form, so only the truly
    # ambiguous/mismatched references must refuse here.
    if reference.startswith("Quoted"):
        with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                           match="^public-selection-not-sufficient$"):
            _resolve(monkeypatch, body=reference,
                     select_result={"status": "insufficient"})
        return
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^pr-request-not-exact-head$"):
        _resolve(monkeypatch, body=reference)


@pytest.mark.parametrize("body", [
    "/agent-os ckr6 not-json",
    '/agent-os ckr6 {"issue_number":4376,"operation":"issue-start",'
    '"repository":"Blummer92/agent-os","task_reference":"PR #4375 ' + HEAD + '"}',
    '/agent-os ckr6 {"issue_number":4375,"operation":"unknown-op",'
    '"repository":"Blummer92/agent-os","task_reference":"PR #4375 ' + HEAD + '"}',
])
def test_noncanonical_request_envelope_refused(monkeypatch, body):
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^public-request-not-owner-verified$"):
        _resolve(monkeypatch, body=body)


def test_issue_kind_with_head_and_pr_without_head_refused(monkeypatch):
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^public-target-invalid$"):
        _resolve(monkeypatch, body="synthetic", kind="issue", head=HEAD)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^pr-head-required$"):
        _resolve(monkeypatch, body="synthetic", kind="pr", head=None)
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^pr-head-required$"):
        _resolve(monkeypatch, body="synthetic", kind="pr", head=HEAD.upper())


# --- provider evidence -------------------------------------------------------

def test_provider_delivery_invariants_at_construction():
    good = ProviderDelivery("prompt", "a" * 64, "provider_1234")
    assert good.provider_request_id == "provider_1234"
    assert ProviderDelivery("prompt", "a" * 64, None).provider_request_id is None
    for args in ((None, "a" * 64, "provider_1234"),
                 ("prompt", "A" * 64, "provider_1234"),
                 ("prompt", "a" * 63, "provider_1234"),
                 ("prompt", "a" * 64, "bad id!"),
                 ("prompt", "a" * 64, 7)):
        with pytest.raises(ValueError, match="^provider-delivery-invalid$"):
            ProviderDelivery(*args)


def test_backend_credential_and_model_shape():
    for credential in ("bad\ttoken", "has space", "x" * 513, ""):
        with pytest.raises(ValueError):
            HttpProviderBackend("api.anthropic.com", 443, credential,
                                wire="anthropic-messages", model="synthetic-model")
    with pytest.raises(ValueError):
        HttpProviderBackend("api.anthropic.com", 443, "provider-token",
                            wire="anthropic-messages", model="bad model")
    backend = HttpProviderBackend("api.anthropic.com", 443, "provider-token",
                                  wire="anthropic-messages", model="synthetic-model")
    assert "provider-token" not in repr(backend)


@pytest.mark.parametrize("mutation", [
    "bad-digest", "bad-request-id", "wrong-model", "backend-raises",
    "duplicate-guidance", "oversize-output",
])
def test_deliver_refuses_unproven_or_uncertain_provider_evidence(mutation):
    calls = []

    class Backend:
        _model = "other-model" if mutation == "wrong-model" else "synthetic-model"

        def complete_with_receipt(self, prompt):
            calls.append(prompt)
            if mutation == "backend-raises":
                raise RuntimeError("secret provider detail")
            from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
            receipt = ProviderDelivery(
                prompt,
                "b" * 64 if mutation == "bad-digest" else sha256_text(prompt),
                "provider_1234")
            if mutation == "bad-request-id":
                object.__setattr__(receipt, "provider_request_id", "bad id!")
            if mutation == "bad-digest":
                object.__setattr__(receipt, "request_body_sha256", "not-hex")
            output = "x" * (1024 * 1024 + 1) if mutation == "oversize-output" else "patch"
            return output, receipt

    items = guidance() * 2 if mutation == "duplicate-guidance" else guidance()
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        delivery.deliver_verified_guidance(
            guidance=items, host_instructions="Host.", coding_task="Task.",
            backend=Backend(), expected_model="synthetic-model")
    assert "secret" not in str(exc.value)
    assert calls == [] if mutation in ("wrong-model", "duplicate-guidance") else len(calls) == 1


# --- CLI crash-safe reservation ----------------------------------------------

def _cli(tmp_path, capsys, monkeypatch, *, deliver):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    monkeypatch.setattr(delivery, "deliver_verified_guidance", deliver)
    code = delivery.main(cli_args(
        tmp_path, "--kind", "issue", "--live", "--confirm-thread", "4375"))
    return code, json.loads(capsys.readouterr().out)


def test_cli_provider_failure_preserves_uncertain_receipt_no_retry(
        tmp_path, capsys, monkeypatch):
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise delivery.PrivateCoderDeliveryRefused("provider-dispatch-uncertain")

    code, result = _cli(tmp_path, capsys, monkeypatch, deliver=fail)
    assert code == 2
    assert result == {"status": "blocked", "reason": "provider-dispatch-uncertain"}
    receipt = json.loads((tmp_path / "receipt.json").read_text())
    assert receipt == {"status": "dispatch-uncertain", "thread": 4375,
                       "request_id": 777, "reason": "provider-dispatch-uncertain"}
    assert (tmp_path / "output.txt").read_text() == ""
    assert (tmp_path / "receipt.json").stat().st_mode & 0o777 == 0o600
    # Second launch refuses before provider: reserved paths fence retries.
    code, result = _cli(tmp_path, capsys, monkeypatch, deliver=fail)
    assert code == 2 and result["reason"] == "output-path-unavailable"
    assert len(calls) == 1


def test_cli_reserves_output_and_temp_before_provider(tmp_path, capsys, monkeypatch):
    observed = {}

    def deliver(**kwargs):
        observed["receipt"] = json.loads((tmp_path / "receipt.json").read_text())
        observed["output_mode"] = (tmp_path / "output.txt").stat().st_mode & 0o777
        observed["temp_exists"] = (tmp_path / "receipt.json.complete").exists()
        observed["expected_model"] = kwargs["expected_model"]
        return "patch", {"classification": "request-bytes-sent-and-http-acknowledged",
                         "provider_request_id": "provider_1234",
                         "context_sha256": "c" * 64}

    code, result = _cli(tmp_path, capsys, monkeypatch, deliver=deliver)
    assert code == 0
    assert observed == {
        "receipt": {"status": "dispatch-uncertain", "thread": 4375,
                    "request_id": 777},
        "output_mode": 0o600, "temp_exists": True,
        "expected_model": "synthetic-model",
    }
    assert result["status"] == "request-bytes-sent-and-http-acknowledged"
    assert not (tmp_path / "receipt.json.complete").exists()
    assert json.loads((tmp_path / "receipt.json").read_text()) == result


@pytest.mark.parametrize("alias", ["same", "dangling", "task-alias", "parent-symlink"])
def test_cli_destination_aliases_refused_before_provider(
        tmp_path, capsys, monkeypatch, alias):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    monkeypatch.setattr(
        delivery, "deliver_verified_guidance",
        lambda **kw: pytest.fail("alias reached provider"))
    args = cli_args(tmp_path, "--kind", "issue", "--live",
                    "--confirm-thread", "4375")
    if alias == "same":
        args[args.index("--output") + 1] = str(tmp_path / "receipt.json")
    elif alias == "dangling":
        (tmp_path / "output.txt").symlink_to(tmp_path / "absent.txt")
    elif alias == "task-alias":
        args[args.index("--output") + 1] = str(tmp_path / "task.txt")
    else:
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real, target_is_directory=True)
        args[args.index("--output") + 1] = str(link / "output.txt")
        args[args.index("--receipt") + 1] = str(real / "receipt.json")
    assert delivery.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "output-path-unavailable"


def test_cli_issue_kind_with_head_and_symlink_task_refused(
        tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    monkeypatch.setattr(
        delivery, "deliver_verified_guidance",
        lambda **kw: pytest.fail("invalid CLI reached provider"))
    assert delivery.main(cli_args(
        tmp_path, "--kind", "issue", "--head", HEAD,
        "--live", "--confirm-thread", "4375")) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "public-target-invalid"
    alias = tmp_path / "task-alias.txt"
    alias.symlink_to(tmp_path / "task.txt")
    args = cli_args(tmp_path, "--kind", "issue", "--live",
                    "--confirm-thread", "4375")
    args[args.index("--task-file") + 1] = str(alias)
    assert delivery.main(args) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "coding-task-invalid"
    assert not (tmp_path / "receipt.json").exists()


def test_cli_unconfigured_attestation_fails_closed(tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA")
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    monkeypatch.setattr(
        delivery, "deliver_verified_guidance",
        lambda **kw: pytest.fail("unpinned record reached provider"))
    assert delivery.main(cli_args(
        tmp_path, "--kind", "issue", "--live",
        "--confirm-thread", "4375")) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == (
        "private-record-attestation-unconfigured")
    assert not (tmp_path / "receipt.json").exists()


def test_safe_reason_allowlist_never_echoes_arbitrary_refusal():
    with pytest.raises(delivery.PrivateCoderDeliveryRefused) as exc:
        delivery._refuse("secret-lesson-text")
    assert str(exc.value) == "private-coder-delivery-unavailable"
    assert stat.S_ISREG(os.stat(__file__).st_mode)


def test_deliver_exact_refusal_reasons_and_boundary_output(monkeypatch):
    from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text

    class Backend:
        _model = "synthetic-model"

        def __init__(self, mode="ok"):
            self.mode = mode
            self.calls = []

        def complete_with_receipt(self, prompt):
            self.calls.append(prompt)
            if self.mode == "raise":
                raise RuntimeError("secret")
            received = prompt + "x" if self.mode == "wrong-prompt" else prompt
            output = "x" * (1024 * 1024) if self.mode == "exact-limit" else "patch"
            receipt = ProviderDelivery(received, sha256_text(prompt),
                                       "provider_1234")
            if self.mode == "str-subclass":
                object.__setattr__(
                    receipt, "received_prompt",
                    type("S", (str,), {})(prompt))
            return output, receipt

    def deliver(backend, items=None, **kw):
        return delivery.deliver_verified_guidance(
            guidance=guidance() if items is None else items,
            host_instructions="Host.", coding_task="Task.",
            backend=backend, **kw)

    # Wrong container type with a valid item, bad digest with callable
    # backend, and a backend lacking the receipt method all refuse exactly.
    for items, backend in ((set(guidance()), Backend()),
                           ([replace(guidance()[0], digest="not-hex")], Backend()),
                           (guidance(), object())):
        with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                           match="^verified-guidance-required$"):
            deliver(backend, items)
    # Backend without _model and wrong model: exact reason, no AttributeError.
    bare = Backend()
    bare.__class__ = type("Bare", (), {
        "complete_with_receipt": Backend.complete_with_receipt,
        "calls": []})
    for backend in (bare, Backend()):
        with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                           match="^provider-delivery-not-proven$"):
            deliver(backend, expected_model="other-model")
    for mode, reason in (("raise", "provider-dispatch-uncertain"),
                         ("wrong-prompt", "provider-delivery-not-proven"),
                         ("str-subclass", "provider-delivery-not-proven")):
        backend = Backend(mode)
        with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                           match="^" + reason + "$"):
            deliver(backend)
        assert len(backend.calls) == 1
    # Guidance-delivery verification failure is honoured with exact reason.
    seen = []
    monkeypatch.setattr(
        delivery, "verify_guidance_delivery",
        lambda claim, received, items: seen.append((claim, received, items))
        or "digest-mismatch")
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^provider-delivery-not-proven$"):
        deliver(Backend())
    assert len(seen) == 1
    assert seen[0][1][0].endswith("Task.") or "Task." in seen[0][1][0]
    assert seen[0][2] == guidance()
    monkeypatch.undo()
    # Output exactly at the 1 MiB limit is allowed.
    output, evidence = deliver(Backend("exact-limit"))
    assert len(output) == 1024 * 1024
    assert evidence["classification"] == (
        "request-bytes-sent-and-http-acknowledged")


def test_attestation_numeric_identity_accepts_maximum_19_digit_pin_shape():
    # A 19-digit repository ID is valid when its live identity is pinned.
    env = _env(AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID="9" * 19)
    pin = handoff.private_attestation_from_env(
        env, repository=REPO, thread=4375, request_id=777)
    assert pin is not None
    assert pin.repository_id == int("9" * 19)


@pytest.mark.parametrize("code", [
    "private-record-provenance-mismatch",
    "private-record-content-invalid",
])
def test_private_record_refusal_codes_are_exact_for_real_failures(monkeypatch, code):
    from test_ckr6_private_positive_survivor_regressions import read_record
    if code == "private-record-provenance-mismatch":
        with pytest.raises(delivery.PrivateCoderDeliveryRefused) as caught:
            delivery.read_private_guidance_record(
                repository=REPO, token="private-read", thread=4375,
                request_id=777, http=object(),
                attestation=synthetic_attestation(thread=4375, request_id=778))
    else:
        calls, run = read_record(monkeypatch, b"{}",
                                 content=base64.b64encode(b"{}").decode())
        # Exact metadata size mismatch after a successful base64 decode.
        original = delivery._json_response
        def altered(http, *, path, token):
            result = original(http, path=path, token=token)
            if "/contents/" in path:
                return {**result, "size": 3}
            return result
        monkeypatch.setattr(delivery, "_json_response", altered)
        with pytest.raises(delivery.PrivateCoderDeliveryRefused) as caught:
            run()
        assert len(calls) == 2
    assert str(caught.value) == code


def test_attestation_env_missing_values_and_19_digit_limit():
    for field in (
        "AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID",
        "AGENT_OS_CKR6_PRIVATE_OWNER_ID",
        "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA",
        "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA",
    ):
        env = _env()
        del env[field]
        assert handoff.private_attestation_from_env(
            env, repository=REPO, thread=4375, request_id=777) is None
    for field in ("AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID",
                  "AGENT_OS_CKR6_PRIVATE_OWNER_ID"):
        env = _env(**{field: "9" * 20})
        assert handoff.private_attestation_from_env(
            env, repository=REPO, thread=4375, request_id=777) is None


@pytest.mark.parametrize("mutation", ["prompt-mismatch", "digest-subclass"])
def test_provider_receipt_rejects_independent_field_mutations(mutation):
    from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text

    class Backend:
        def complete_with_receipt(self, prompt):
            receipt = ProviderDelivery(prompt, sha256_text(prompt), "provider_1234")
            if mutation == "prompt-mismatch":
                object.__setattr__(receipt, "received_prompt", prompt + "!")
            else:
                subclass = type("DigestSubclass", (str,), {})
                object.__setattr__(
                    receipt, "request_body_sha256", subclass(sha256_text(prompt)))
            return "synthetic patch", receipt

    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^provider-delivery-not-proven$"):
        delivery.deliver_verified_guidance(
            guidance=guidance(), host_instructions="Host.",
            coding_task="Task.", backend=Backend())


def test_base64_noncanonical_exact_reason_both_branches():
    record = {"schema": "synthetic"}
    raw = json.dumps(record).encode()
    encoded = base64.b64encode(raw).decode()
    for content in (encoded + " ", encoded[:-2], encoded.replace("=", "A")):
        api = _PrivateAPI(record, file_changes={"content": content})
        with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                           match="^private-record-content-invalid$"):
            _read(api, attestation_for(raw))


# --- direct wire/parser and owner-installation regression boundaries ---------
# These tests intentionally call the real implementation (no provider or
# network). Previously HttpProviderBackend._json had no executed mutation tests.

@pytest.mark.parametrize(("body", "expected"), [
    (b'{"text":"response","items":[1,2.5,true,null]}',
     {"text": "response", "items": [1, 2.5, True, None]}),
    (json.dumps({"text": 'quoted "{[ ]}" and backslash \\ and unicode \u2603'},
                ensure_ascii=False).encode("utf-8"),
     {"text": 'quoted "{[ ]}" and backslash \\ and unicode \u2603'}),
    (b"[" * 64 + b"0" + b"]" * 64,
     None),
    (b'{"one":{"two":[{"three":3}]}}',
     {"one": {"two": [{"three": 3}]}}),
    (b'{"finite":[1e308,1e-999,-2.5]}',
     {"finite": [1e308, 0.0, -2.5]}),
])
def test_http_provider_json_accepts_exact_valid_payload(body, expected):
    value = HttpProviderBackend._json(body)
    if expected is None:
        for _ in range(64):
            assert type(value) is list and len(value) == 1
            value = value[0]
        assert value == 0
    else:
        assert value == expected


@pytest.mark.parametrize("body", [
    b'{"text":"a","text":"b"}',
    b'{"nested":{"x":1,"x":2}}',
    b'{"text":NaN}',
    b'{"text":Infinity}',
    b'{"text":-Infinity}',
    b'{"text":1e999}',
    b'{"text":-1e999}',
    b'{"text":[1,{"nested":1e999}]}',
    b"[" * 65 + b"0" + b"]" * 65,
    b"{" * 65 + b'"x":0' + b"}" * 65,
    b'{"unterminated":',
    b'{"x":1} trailing',
    b"\xff",
    b"",
    b'}{"x":0',
])
def test_http_provider_json_refuses_ambiguous_or_invalid_payload(body):
    from agent_os_execution_service.ckr6_model_gateway.provider import ProviderError
    with pytest.raises(ProviderError, match="^provider-response-invalid$") as caught:
        HttpProviderBackend._json(body)
    assert caught.value.reason == "provider-response-invalid"


@pytest.mark.parametrize("fault", [
    "wrong_file_owner", "wrong_dir_owner", "file_symlink",
    "file_hardlink", "file_world_read", "file_group_write",
    "file_not_regular", "parent_world_writable", "parent_not_directory",
    "parent_group_writable",
])
def test_owner_module_real_permission_predicates_are_independent(monkeypatch, fault):
    from pathlib import Path
    from agent_os_execution_service import ckr6_actions_protected_host as host

    source = Path("/opt/synthetic-ckr6/host_bindings.py")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)

    def lstat(path):
        is_file = path == source
        mode = ((stat.S_IFREG | 0o600) if is_file
                else (stat.S_IFDIR | 0o755))
        uid, links = 1000, 1
        if is_file:
            if fault == "wrong_file_owner":
                uid = 2000
            elif fault == "file_symlink":
                mode = stat.S_IFLNK | 0o600
            elif fault == "file_hardlink":
                links = 2
            elif fault == "file_world_read":
                mode = stat.S_IFREG | 0o604
            elif fault == "file_group_write":
                mode = stat.S_IFREG | 0o620
            elif fault == "file_not_regular":
                mode = stat.S_IFDIR | 0o600
        elif path == source.parent:
            if fault == "wrong_dir_owner":
                uid = 2000
            elif fault == "parent_world_writable":
                mode = stat.S_IFDIR | 0o757
            elif fault == "parent_group_writable":
                mode = stat.S_IFDIR | 0o775
            elif fault == "parent_not_directory":
                mode = stat.S_IFREG | 0o755
        return SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=links)

    monkeypatch.setattr(host.os, "lstat", lstat)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed(source)


def test_owner_module_accepts_fixed_secure_regular_file_and_private_ancestors(
        monkeypatch):
    from pathlib import Path
    from agent_os_execution_service import ckr6_actions_protected_host as host

    source = Path("/opt/synthetic-ckr6/host_bindings.py")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)

    def lstat(path):
        return SimpleNamespace(
            st_mode=(stat.S_IFREG | 0o600) if path == source
                    else (stat.S_IFDIR | 0o700),
            st_uid=1000, st_nlink=1)

    monkeypatch.setattr(host.os, "lstat", lstat)
    assert host.require_owner_installed(source) is None


# These assertions exercise the same parser that guards private GitHub handoff.
# Keep valid and invalid wire values independent: a mutant must not pass just
# because every invocation is expected to raise.
@pytest.mark.parametrize(("wire", "expected"), [
    (b'{"n":0,"flag":false,"none":null}', {"n": 0, "flag": False, "none": None}),
    (b'{"n":-12345678901234567890}', {"n": -12345678901234567890}),
    (b'{"f":1e308,"tiny":1e-999,"negative":-0.5}',
     {"f": 1e308, "tiny": 0.0, "negative": -0.5}),
    (b'{"escaped":"quote\\\" and brace } bracket ]","child":[{"x":2}]}',
     {"escaped": 'quote" and brace } bracket ]', "child": [{"x": 2}]}),
    (b'{"unicode":"\\u2603"}', {"unicode": "\u2603"}),
    (b'{"n":' + b"9" * 64 + b"}", {"n": int("9" * 64)}),
])
def test_strict_json_wire_boundaries_preserve_values(wire, expected):
    actual = handoff.strict_json_loads(wire, max_bytes=len(wire))
    assert actual == expected
    assert type(actual) is type(expected)


@pytest.mark.parametrize("wire", [
    b'{"outer":[{"x":1,"x":2}]}',
    b'{"outer":{"x":1,"x":2}}',
    b'{"array":[0,NaN]}',
    b'{"array":[Infinity]}',
    b'{"array":[-Infinity]}',
    b'{"nested":{"f":1e309}}',
    b'{"nested":{"f":-1e309}}',
    b'{"n":' + b"9" * 65 + b"}",
    b'{"f":' + b"9" * 65 + b".0}",
    b'{"\\ud800":1}',
    b'{"array":["\\udfff"]}',
    b'{"end":0}\x00',
    b'{"broken":0',
])
def test_strict_json_wire_boundaries_cover_nested_ambiguity(wire):
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(wire, max_bytes=4096)


def test_strict_json_wire_size_is_closed_interval_and_types_are_exact():
    wire = b'{"a":[{"b":true}]}'
    assert handoff.strict_json_loads(wire, max_bytes=len(wire)) == {
        "a": [{"b": True}]}
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(wire, max_bytes=len(wire) - 1)
    for invalid in (bytearray(wire), memoryview(wire), None, 3):
        with pytest.raises(ValueError, match="^strict-json-invalid$"):
            handoff.strict_json_loads(invalid, max_bytes=len(wire))
    bytes_subclass = type("SubBytes", (bytes,), {})
    str_subclass = type("SubStr", (str,), {})
    for invalid in (bytes_subclass(wire), str_subclass(wire.decode("utf-8"))):
        with pytest.raises(ValueError, match="^strict-json-invalid$"):
            handoff.strict_json_loads(invalid, max_bytes=len(wire))


def test_credential_predicate_matches_visible_ascii_exhaustively():
    for value in range(128):
        token = chr(value)
        assert handoff.valid_credential(token) is (33 <= value <= 126)
    assert handoff.valid_credential("!" * 512) is True
    assert handoff.valid_credential("!" * 513) is False
    credential_subclass = type("CredentialSubclass", (str,), {})
    assert handoff.valid_credential(credential_subclass("safe")) is False


# Independent deterministic JSON corpus: the producer handoff and the
# provider response parser must agree on fully-formed, finite wire data.
# Keep every case synthetic; no provider, credential or network is touched.
def test_private_and_provider_json_accept_diverse_finite_wire_corpus():
    import random
    rng = random.Random(4467)
    tokens = ("", "a", "\"", "\\", "[]", "{}", "é", "☃", "a\nb", "\t", "😀")
    scalar_values = [None, True, False, 0, -1, 1, 1.25, -0.0,
                     1e308, 1e-300, "{}", "[[]]", "a\\\"b", "é☃"]
    def value(depth):
        if depth >= 4:
            return rng.choice(scalar_values + list(tokens))
        tag = rng.randrange(5)
        if tag == 0:
            return rng.choice(scalar_values)
        if tag == 1:
            return [value(depth + 1) for _ in range(rng.randrange(5))]
        if tag == 2:
            return {f"k{i} {rng.choice(tokens)}": value(depth + 1)
                    for i in range(rng.randrange(5))}
        if tag == 3:
            return "".join(rng.choice(tokens) for _ in range(rng.randrange(8)))
        return rng.randint(-10**12, 10**12)
    for _ in range(200):
        original = value(0)
        raw = json.dumps(original, ensure_ascii=False, allow_nan=False).encode("utf-8")
        expected = json.loads(raw)
        assert handoff.strict_json_loads(raw, max_bytes=len(raw)) == expected
        assert HttpProviderBackend._json(raw) == expected


@pytest.mark.parametrize("raw", [
    b'{"x":1,"x":2}',
    b'{"x":{"y":1,"y":2}}',
    b'{"x":[{"z":1,"z":2}]}',
    b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}',
    b'{"x":1e999}', b'{"x":-1e999}',
    b'{"x":"\\ud800"}', b'{"\\udfff":1}',
    b'{"x":0} trailing',
    b'\x00{"x":1}', b'{"x":1}\x00',
    b'{"x":0}{"y":1}',
    b'{"x":]',
    b'{"x":[1,2}',
    b'{["x"]:1}',
    b'{"x":1,}',
    b'{"x":01}',
    b'\xff',
])
def test_private_and_provider_json_refuse_ambiguous_wires(raw):
    from agent_os_execution_service.ckr6_model_gateway.provider import ProviderError
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(raw, max_bytes=max(len(raw), 1))
    with pytest.raises(ProviderError, match="^provider-response-invalid$"):
        HttpProviderBackend._json(raw)


def test_strict_json_exercises_escaped_delimiters_and_deep_nested_keys():
    # Brackets inside a JSON string never increment the structural depth.
    content = ("[{" * 31) + "end" + ("}]" * 31)
    wire = json.dumps({"text": content, "payload": [{"key": "\\\"[{]}"}]},
                      ensure_ascii=False).encode("utf-8")
    expected = json.loads(wire)
    assert handoff.strict_json_loads(wire, max_bytes=len(wire)) == expected
    assert HttpProviderBackend._json(wire) == expected
    for depth in (1, 2, 16, 32, 63, 64):
        raw = b"[" * depth + b"0" + b"]" * depth
        expected = 0
        for _ in range(depth):
            expected = [expected]
        assert handoff.strict_json_loads(raw, max_bytes=len(raw)) == expected
        assert HttpProviderBackend._json(raw) == expected
    for depth in (65, 66):
        raw = b"[" * depth + b"0" + b"]" * depth
        with pytest.raises(ValueError, match="^strict-json-invalid$"):
            handoff.strict_json_loads(raw, max_bytes=len(raw))
        from agent_os_execution_service.ckr6_model_gateway.provider import ProviderError
        with pytest.raises(ProviderError, match="^provider-response-invalid$"):
            HttpProviderBackend._json(raw)


def test_strict_json_inner_refusals_share_one_public_error_contract():
    """Parser internals must not create separate externally observable reasons."""
    for raw in (
        b'{"a":1,"a":2}', b'{"n":NaN}', b'{"n":Infinity}',
        b'{"n":-Infinity}', b'{"n":1e999}',
        b'{"n":' + b"9" * 65 + b"}",
        b'{"n":' + b"9" * 65 + b".0}",
        b'{"nested":{"a":1,"a":2}}',
    ):
        with pytest.raises(ValueError) as exc:
            handoff.strict_json_loads(raw, max_bytes=len(raw))
        assert exc.value.args == ("strict-json-invalid",)


@pytest.mark.parametrize("container", ["array", "object", "alternating"])
def test_strict_json_parsed_container_depth_is_exact(container):
    """The ledger's canonical parser invariant applies to actual JSON nesting."""
    for depth in (1, 32, 63, 64, 65):
        raw = b"0"
        for i in range(depth):
            kind = container if container != "alternating" else (
                "array" if i % 2 else "object")
            raw = b"[" + raw + b"]" if kind == "array" else (
                b'{"key":' + raw + b"}")
        if depth <= 64:
            parsed = handoff.strict_json_loads(raw, max_bytes=len(raw))
            for i in range(depth - 1, -1, -1):
                kind = container if container != "alternating" else (
                    "array" if i % 2 else "object")
                parsed = parsed[0] if kind == "array" else parsed["key"]
            assert parsed == 0
        else:
            with pytest.raises(ValueError, match="^strict-json-invalid$"):
                handoff.strict_json_loads(raw, max_bytes=len(raw))


def test_strict_json_escaped_brackets_do_not_count_as_depth():
    raw = json.dumps({"content": ('"\\\\[{]}' * 200), "items": [1]}).encode("utf-8")
    assert handoff.strict_json_loads(raw, max_bytes=len(raw)) == json.loads(raw)


def test_mutation_bounded_file_open_flags_and_read_limit(tmp_path, monkeypatch):
    """A real bounded read must preserve all POSIX flags and the byte ceiling."""
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    original_open = os.open
    original_fdopen = os.fdopen
    observed = []
    class Spy:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def read(self, amount=-1):
            observed.append(("read", amount))
            return self.stream.read(amount)
        def fileno(self):
            return self.stream.fileno()
    def spy_open(path, flags, *args, **kwargs):
        # F10: ancestors are opened component-wise (O_DIRECTORY|O_NOFOLLOW,
        # dir_fd-pinned); the final component is opened by basename
        # relative to the pinned parent, never by full path.
        observed.append(("open", str(path), flags, kwargs.get("dir_fd")))
        return original_open(path, flags, *args, **kwargs)
    def spy_fdopen(fd, *args, **kwargs):
        return Spy(original_fdopen(fd, *args, **kwargs))
    monkeypatch.setattr(handoff.os, "open", spy_open)
    monkeypatch.setattr(handoff.os, "fdopen", spy_fdopen)
    assert handoff.read_bounded_regular_file(str(target), max_bytes=9) == b"synthetic"
    opens = [(entry[1], entry[2], entry[3]) for entry in observed
             if entry[0] == "open"]
    reads = [entry[1] for entry in observed if entry[0] == "read"]
    assert opens[0][0] == "/"
    final_path, final_flags, final_dir_fd = opens[-1]
    assert final_path == "task.txt" and final_dir_fd is not None
    assert str(target) not in [path for path, _flags, _fd in opens]
    for _path, flags, _fd in opens[:-1]:
        assert flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW
    assert final_flags & os.O_ACCMODE == os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"):
        if hasattr(os, name):
            assert final_flags & getattr(os, name)
    assert reads == [10]


def test_mutation_bounded_file_accepts_path_object_without_string_conversion(tmp_path):
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    assert handoff.read_bounded_regular_file(target, max_bytes=9) == b"synthetic"
    assert handoff.read_bounded_regular_file(str(target), max_bytes=9) == b"synthetic"


def test_owner_installed_root_owner_missing_and_wrong_path(monkeypatch):
    from pathlib import Path
    from agent_os_execution_service import ckr6_actions_protected_host as host

    source = Path("/opt/synthetic-ckr6/host_bindings.py")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    # F2: root-owned 0600 cannot be opened by euid 1000 and must be refused;
    # root-owned 0644 (readable, not writable by group/other) is accepted.
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=(stat.S_IFREG | 0o600) if path == source
        else (stat.S_IFDIR | 0o755), st_uid=0, st_nlink=1))
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed(source)
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=(stat.S_IFREG | 0o644) if path == source
        else (stat.S_IFDIR | 0o755), st_uid=0, st_nlink=1))
    assert host.require_owner_installed(source) is None
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed(Path("/opt/synthetic-ckr6/other.py"))
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed("relative.py")

    def missing(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(host.os, "lstat", missing)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-missing$"):
        host.require_owner_installed(source)


def test_mcp_tool_exact_attestation_block_and_forwarding(monkeypatch):
    from agent_os_execution_service import ckr6_agent_guidance_mcp as mcp

    for name, value in {
        "AGENT_OS_CKR6_PRIVATE_REPOSITORY": REPO,
        "AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN": "private-token",
        "GITHUB_TOKEN": "public-token",
        **_env(),
    }.items():
        monkeypatch.setenv(name, value)
    for thread, request_id in (("4375", 777), (4375, "777"), (True, 777)):
        blocked = mcp.retrieve_agent_os_verified_guidance_tool(
            "Blummer92/agent-os", thread, request_id, "pr", HEAD)
        assert blocked["reason_code"] == "private-record-attestation-unconfigured"
        assert blocked["status"] == "blocked"
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA")
    blocked = mcp.retrieve_agent_os_verified_guidance_tool(
        "Blummer92/agent-os", 4375, 777, "pr", HEAD)
    assert blocked["reason_code"] == "private-record-attestation-unconfigured"
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA", "d" * 40)
    seen = {}

    def fake_read(**kwargs):
        seen.update(kwargs)
        return {"status": "verified-guidance-returned"}

    monkeypatch.setattr(mcp, "read_verified_guidance_for_agent", fake_read)
    result = mcp.retrieve_agent_os_verified_guidance_tool(
        "Blummer92/agent-os", 4375, 777, "pr", HEAD)
    assert result == {"status": "verified-guidance-returned"}
    assert seen["private_repository"] == REPO
    assert seen["private_token"] == "private-token"
    assert seen["attestation"] == synthetic_attestation()
    assert seen["thread"] == 4375 and seen["request_id"] == 777


def test_ab_main_exact_blocked_and_sorted_success_output(monkeypatch, capsys):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab

    monkeypatch.setattr(ab, "_read_json_file", lambda _path: {})
    monkeypatch.setattr(
        ab, "compare_observations",
        lambda *_a: (_ for _ in ()).throw(ValueError("secret-reason")))
    assert ab.main(["compare", "--control", "c", "--lesson", "l"]) == 1
    assert capsys.readouterr().out == (
        '{"reason": "experiment-comparison-invalid", "status": "blocked"}\n')
    monkeypatch.setattr(ab, "compare_observations",
                        lambda *_a: {"b": 1, "a": 2})
    assert ab.main(["compare", "--control", "c", "--lesson", "l"]) == 0
    assert capsys.readouterr().out == '{"a": 2, "b": 1}\n'
    monkeypatch.setattr(ab, "compare_observations",
                        lambda *_a: {"value": float("nan")})
    with pytest.raises(ValueError, match="Out of range float values"):
        ab.main(["compare", "--control", "c", "--lesson", "l"])


def test_strict_json_exact_boundaries_and_surrogate_key():
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads("\ud800", max_bytes=16)
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(b'{"\\ud800":1}', max_bytes=64)
    assert handoff.strict_json_loads(
        b'{"n":' + b"9" * 64 + b"}", max_bytes=128) == {"n": int("9" * 64)}
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(b'{"n":' + b"9" * 65 + b"}", max_bytes=128)
    float64 = b'{"f":1.' + b"0" * 62 + b"}"
    assert handoff.strict_json_loads(float64, max_bytes=128) == {"f": 1.0}
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(b'{"f":1.' + b"0" * 63 + b"}", max_bytes=128)
    with pytest.raises(ValueError, match="^strict-json-invalid$"):
        handoff.strict_json_loads(b"", max_bytes=16)


def test_bounded_file_empty_open_failure_and_growth_race(tmp_path, monkeypatch):
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="^bounded-file-size-invalid$"):
        handoff.read_bounded_regular_file(str(empty), max_bytes=16)
    target = tmp_path / "task.txt"
    target.write_bytes(b"x" * 32)

    def fail_open(*_a, **_kw):
        raise PermissionError("denied")

    monkeypatch.setattr(handoff.os, "open", fail_open)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=16)
    monkeypatch.undo()
    real_fstat = os.fstat
    monkeypatch.setattr(
        handoff.os, "fstat",
        lambda fd: SimpleNamespace(
            st_mode=real_fstat(fd).st_mode, st_nlink=1, st_size=1))
    with pytest.raises(ValueError, match="^bounded-file-size-invalid$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=16)


def test_attestation_matches_invalid_identity_returns_false():
    pin = synthetic_attestation()
    for thread, request_id in ((0, 777), (4375, 0), ("4375", 777), (4375, True)):
        assert handoff.attestation_matches(
            pin, repository=REPO, thread=thread,
            request_id=request_id) is False


def test_publish_receipt_path_mismatch_refused_exactly():
    record = {"schema": handoff.SCHEMA, "issue_number": 4375,
              "request_comment_id": 777}
    raw = handoff._canonical(record)
    blob = hashlib.sha1(
        b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

    def api(method, path, token, payload=None):
        if method == "GET":
            return 200, {"id": REPOSITORY_ID, "private": True,
                         "archived": False, "full_name": REPO,
                         "default_branch": "main",
                         "owner": {"login": "Blummer92", "id": 32861845}}
        return 201, {"content": {"path": "ckr6/v1/issues/1/requests/777.json",
                                 "sha": blob},
                     "commit": {"sha": COMMIT_SHA}}

    with pytest.raises(handoff.PrivateHandoffRefused,
                       match="^handoff-private-create-unverified$"):
        handoff.publish_private_record(REPO, "private-token", record, api=api)


def test_handoff_main_unsafe_reason_and_oversize_input(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", REPO)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-token")
    event = tmp_path / "event.json"
    result = tmp_path / "result.json"
    event.write_text("{}")
    result.write_text('{"status":"insufficient"}')
    monkeypatch.setattr(
        "sys.argv", ["handoff", "--event", str(event),
                     "--result", str(result)])
    assert handoff.main() == 0
    assert capsys.readouterr().out == (
        "ckr6-private-handoff: no-selected-guidance\n")
    event.write_bytes(b'{"pad":"' + b"x" * (1024 * 1024) + b'"}')
    assert handoff.main() == 1
    assert capsys.readouterr().out == "ckr6-private-handoff: handoff-unavailable\n"
    monkeypatch.setattr(
        handoff, "read_bounded_regular_file",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            ValueError("handoff-not-enabled")))
    assert handoff.main() == 1
    assert capsys.readouterr().out == "ckr6-private-handoff: handoff-unavailable\n"


def test_bounded_file_without_optional_nonblock_flag(tmp_path, monkeypatch):
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    monkeypatch.delattr(handoff.os, "O_NONBLOCK", raising=False)
    assert handoff.read_bounded_regular_file(
        str(target), max_bytes=16) == b"synthetic"


# --- repair round: replay survivors + adversarial-review defects ------------

@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_ab_main_rejects_nonfinite_output_values(monkeypatch, capsys, value):
    from agent_os_execution_service import ckr6_private_ab_experiment as ab

    monkeypatch.setattr(ab, "_read_json_file", lambda _path: {})
    monkeypatch.setattr(
        ab, "compare_observations", lambda *_a: {"value": value})
    with pytest.raises(ValueError, match="Out of range float values"):
        ab.main(["compare", "--control", "c", "--lesson", "l"])
    assert capsys.readouterr().out == ""


def test_coder_delivery_main_refuses_source_repository_as_private(
        tmp_path, capsys, monkeypatch):
    configure_host(monkeypatch)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/agent-os")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("provider/network reached for source repository")

    monkeypatch.setattr(delivery, "resolve_verified_private_guidance", forbidden)
    monkeypatch.setattr(delivery, "deliver_verified_guidance", forbidden)
    (tmp_path / "task.txt").write_text("Do the bounded coding task.")
    assert delivery.main(cli_args(
        tmp_path, "--kind", "issue", "--live",
        "--confirm-thread", "4375")) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "blocked", "reason": "host-credentials-unconfigured"}
    assert not (tmp_path / "receipt.json").exists()
    assert not (tmp_path / "output.txt").exists()


def test_bounded_file_fdopen_failure_closes_fd_and_exact_code(
        tmp_path, monkeypatch):
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    captured = []
    closed = []
    real_close = os.close

    def failing_fdopen(fd, *_args, **_kwargs):
        captured.append(fd)
        raise OSError("synthetic fdopen failure")

    def recording_close(fd):
        closed.append(fd)
        return real_close(fd)

    monkeypatch.setattr(handoff.os, "fdopen", failing_fdopen)
    monkeypatch.setattr(handoff.os, "close", recording_close)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=16)
    assert len(captured) == 1
    # F10 pinned walk opens/closes ancestor fds too; every fd opened on
    # this path (including the fdopen-failed one) must end closed.
    assert captured[0] in closed
    for descriptor in set(closed):
        with pytest.raises(OSError):
            os.fstat(descriptor)


def test_bounded_file_fstat_failure_exact_code_and_fd_closed(
        tmp_path, monkeypatch):
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    captured = []

    def failing_fstat(fd):
        captured.append(fd)
        raise OSError("synthetic fstat failure")

    monkeypatch.setattr(handoff.os, "fstat", failing_fstat)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=16)
    assert len(captured) == 1
    monkeypatch.undo()
    with pytest.raises(OSError):
        os.fstat(captured[0])


def test_bounded_file_read_failure_exact_code_and_fd_closed(
        tmp_path, monkeypatch):
    target = tmp_path / "task.txt"
    target.write_bytes(b"synthetic")
    real_fdopen = os.fdopen
    captured = []

    class FailingStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def read(self, _amount=-1):
            raise OSError("synthetic read failure")

    def spy_fdopen(fd, *args, **kwargs):
        captured.append(fd)
        return FailingStream(real_fdopen(fd, *args, **kwargs))

    monkeypatch.setattr(handoff.os, "fdopen", spy_fdopen)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff.read_bounded_regular_file(str(target), max_bytes=16)
    assert len(captured) == 1
    with pytest.raises(OSError):
        os.fstat(captured[0])


def test_handoff_main_result_file_size_boundary_exact(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", REPO)
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-token")
    event = tmp_path / "event.json"
    result = tmp_path / "result.json"
    event.write_text("{}")
    monkeypatch.setattr(
        "sys.argv", ["handoff", "--event", str(event),
                     "--result", str(result)])
    prefix = b'{"status":"insufficient","pad":"'
    suffix = b'"}'
    for total, expected_code, expected_out in (
            (1024 * 1024, 0, "ckr6-private-handoff: no-selected-guidance\n"),
            (1024 * 1024 + 512, 1, "ckr6-private-handoff: handoff-unavailable\n")):
        result.write_bytes(
            prefix + b"x" * (total - len(prefix) - len(suffix)) + suffix)
        assert result.stat().st_size == total
        assert handoff.main() == expected_code
        assert capsys.readouterr().out == expected_out


def test_guarded_host_copies_exact_dict_claim_and_passes_non_dict_through(
        monkeypatch):
    from agent_os_execution_service import ckr6_actions_protected_host as host

    receipt = {"admitted": True}
    event = {"synthetic": True}
    monkeypatch.setattr(host, "receipt_is_admitted", lambda *_a: True)
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: receipt)
    captured = []

    def dispatch(_receipt, _event, **kwargs):
        captured.append(kwargs["scheduler_claim"])
        return SimpleNamespace(status="pass")

    monkeypatch.setattr(host, "run_admitted_coding_stage", dispatch)

    def run(claim):
        bindings = host.ExecutionBindings(
            repository=object(), scheduler_claim=claim,
            worker_request=object(), provider_invoke=lambda *_: True,
            verify_result=lambda *_: True)
        protected = SimpleNamespace(
            load_admitted_execution=lambda _receipt: bindings)
        output = host.run_guarded_host(
            event, receipt, transport=object(), reader=object(),
            host=protected)
        assert output.status == "pass"
        return captured[-1]

    claim = {"workflow_id": "wf-1"}
    copied = run(claim)
    assert copied == claim
    assert copied is not claim
    assert type(copied) is dict

    class ClaimDict(dict):
        pass

    # Non-exact-dict claims must reach the downstream exact-type gate
    # unchanged, never laundered into a dict (or crashing dict()).
    for claim in ([("workflow_id", "wf-1")],
                  ClaimDict(workflow_id="wf-1"),
                  MappingProxyType({"workflow_id": "wf-1"}),
                  "ab", 7, None):
        assert run(claim) is claim


def test_owner_installed_rejects_eq_spoofing_pathlike(monkeypatch):
    from pathlib import Path
    from agent_os_execution_service import ckr6_actions_protected_host as host

    source = Path("/opt/synthetic-ckr6/host_bindings.py")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=(stat.S_IFREG | 0o600) if path == source
        else (stat.S_IFDIR | 0o755), st_uid=1000, st_nlink=1))
    assert host.require_owner_installed(source) is None

    class Spoof:
        parents = []

        def __eq__(self, _other):
            return True

        def __ne__(self, _other):
            return False

        def __fspath__(self):
            return str(source)

        __hash__ = object.__hash__

    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed(Spoof())


# --- oracle gap 3: real resolver composition, fake only at transport ---

def _composition_fixture(*, record_text=None, proof_changes=None):
    """Owner request + trusted result comment + producer run/artifacts +
    private record, wired so every real validator runs: envelope parse,
    result selection, producer proof, private read, record binding."""
    from agent_os_execution_service.ckr6_github_bridge import (
        serialize_ckr6_result_comment,
    )
    from test_ckr6_result_consumption import _result
    lesson = guidance()[0]
    body = "/agent-os ckr6 " + json.dumps({
        "issue_number": 4375, "operation": "issue-start",
        "repository": "Blummer92/agent-os",
        "task_reference": "Issue #4375 synthetic bounded task",
    }, sort_keys=True, separators=(",", ":"))
    request = {
        "id": 777, "body": body,
        "user": {"login": "Blummer92", "id": 32861845},
        "created_at": "2026-12-22T12:00:00Z",
        "updated_at": "2026-12-22T12:00:00Z",
        "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4375",
    }
    result = _result(
        issue_number=4375,
        selected_lesson_ids=[lesson.lesson_id],
        selected_lessons=[{
            "lesson_id": lesson.lesson_id,
            "source_revision": lesson.source_revision,
            "guidance_sha256": lesson.digest,
            "selection_reason_codes": ["relevant"],
        }],
    )
    result_record = {
        "id": 900,
        "body": serialize_ckr6_result_comment(result, request_comment_id=777),
        "user": {"login": "github-actions[bot]", "id": 41898282,
                 "type": "Bot"},
        "created_at": "2026-12-22T12:01:00Z",
        "updated_at": "2026-12-22T12:01:00Z",
        "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4375",
        "html_url": "https://github.com/Blummer92/agent-os/issues/4375#issuecomment-900",
    }
    result_bytes = json.dumps(
        result, sort_keys=True, separators=(",", ":")).encode()
    proof = {
        "schema": "agent-os-ckr6-producer-v2",
        "repository": "Blummer92/agent-os",
        "workflow": ".github/workflows/agent-os-ckr6.yml",
        "run_id": 400, "run_attempt": 1,
        "request_comment_id": 777,
        "request_created_at": "2026-12-22T12:00:00Z",
        "request_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "thread_number": 4375,
        "result_sha256": hashlib.sha256(result_bytes).hexdigest(),
        "posted_comment_id": 900,
    }
    proof.update(proof_changes or {})

    class Transport:
        def get_issue_comment(self, repository, request_id):
            assert (repository, request_id) == ("Blummer92/agent-os", 777)
            return request

        def list_workflow_runs(self, workflow, params):
            assert workflow == "agent-os-ckr6.yml"
            assert params["per_page"] == "100"
            return {"total_count": 1, "workflow_runs": [{
                "id": 400, "run_attempt": 1,
                "repository": {"full_name": "Blummer92/agent-os"},
                "actor": {"id": 32861845},
                "path": ".github/workflows/agent-os-ckr6.yml",
                "event": "issue_comment", "head_branch": "main",
                "status": "completed", "conclusion": "success",
                "created_at": "2026-12-22T12:00:30Z",
            }]}

        def list_run_jobs(self, run_id, *, attempt):
            assert (run_id, attempt) == ("400", 1)
            return [{"name": "Execute finite CKR6 request", "status": "completed",
                     "run_attempt": 1, "conclusion": "success"}]

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            if member == "producer-attestation.json":
                return json.dumps(proof).encode()
            return result_bytes

    reader = SimpleNamespace(
        read_issue_comments=lambda repository, thread: [result_record])
    record = {
        "schema": handoff.SCHEMA,
        "source_repository": "Blummer92/agent-os",
        "issue_number": 4375,
        "request_comment_id": 777,
        "request_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "result_sha256": handoff._digest(result),
        "operation": "issue-start",
        "lessons": [{
            "lesson_id": lesson.lesson_id,
            "source_revision": lesson.source_revision,
            "guidance_sha256": lesson.digest,
            "what_to_do_next_time": record_text or lesson.what_to_do_next_time,
            "guardrail": lesson.guardrail,
        }],
    }
    return Transport(), reader, record


def _resolve_composed(transport, reader, record):
    from datetime import datetime, timezone
    raw = json.dumps(record).encode()  # exact bytes _PrivateAPI serves
    return delivery.resolve_verified_private_guidance(
        public_transport=transport, public_reader=reader,
        private_http=_PrivateAPI(record), private_repository=REPO,
        private_token="private-token", thread=4375, request_id=777,
        kind="issue", expected_head=None,
        now=datetime(2026, 12, 22, 12, 2, tzinfo=timezone.utc),
        attestation=attestation_for(raw))


def test_resolver_composition_real_validators_end_to_end():
    transport, reader, record = _composition_fixture()
    lessons, evidence = _resolve_composed(transport, reader, record)
    assert lessons == guidance()
    assert evidence["producer_comment_id"] == 900
    assert evidence["lesson_ids"] == ["LL-103"]


def test_resolver_composition_tampered_private_text_refused():
    transport, reader, record = _composition_fixture(
        record_text="Tampered guidance that does not match the digest.")
    with pytest.raises(delivery.PrivateCoderDeliveryRefused,
                       match="^private-record-not-bound-to-producer$"):
        _resolve_composed(transport, reader, record)


def test_resolver_composition_forged_producer_proof_refused():
    from agent_os_execution_service.ckr6_producer_verification import (
        ProducerUnproven,
    )
    transport, reader, record = _composition_fixture(
        proof_changes={"posted_comment_id": 901})
    with pytest.raises(ProducerUnproven):
        _resolve_composed(transport, reader, record)


# --- oracle gap 7: real provider backend, fake only the connection ---

def test_real_provider_backend_byte_reconstruction_through_delivery():
    from agent_os_execution_service.ckr_guidance_delivery import compose_context
    captured = {}

    class Response:
        status = 200

        def getheader(self, name):
            return "provider_request_1234" if name == "request-id" else None

        def read(self, amount):
            return json.dumps({
                "type": "message", "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "proposed patch"}],
            }).encode()[:amount]

        def close(self):
            pass

    class Connection:
        def request(self, method, path, body=None, headers=None):
            captured.update(method=method, path=path, body=body,
                            headers=headers)

        def getresponse(self):
            return Response()

        def close(self):
            pass

    backend = HttpProviderBackend(
        "api.anthropic.com", 443, "provider-token", scheme="https",
        wire="anthropic-messages", model="synthetic-model")
    backend._connection = lambda: Connection()
    output, evidence = delivery.deliver_verified_guidance(
        guidance=guidance(), host_instructions="Follow the bounded task.",
        coding_task="Write a minimal patch.", backend=backend,
        expected_model="synthetic-model")
    assert output == "proposed patch"
    assert captured["method"] == "POST"
    assert captured["path"] == "/v1/messages"
    sent = json.loads(captured["body"])
    expected_prompt = compose_context(
        "Follow the bounded task.", "Write a minimal patch.", guidance())
    assert sent["messages"] == [{"role": "user", "content": expected_prompt}]
    assert evidence["request_body_sha256"] == \
        hashlib.sha256(captured["body"]).hexdigest()
    assert evidence["provider_request_id"] == "provider_request_1234"
    assert evidence["provider_consumption_verified"] is False
