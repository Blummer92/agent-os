"""Additional adversarial regressions for PR4467's protected Coder seam.

These are behavioral contract tests: no real provider, private token, or worker
is invoked, and no admission/Scheduler check is mocked as a production success.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_actions_protected_host as host
from agent_os_execution_service import ckr6_actions_prewrite as prewrite
from agent_os_execution_service import ckr6_private_coder_delivery as private
from agent_os_execution_service.ckr_guidance_delivery import advisory_context
from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
from test_ckr6_private_guided_worker_binding import carriage, guidance
from test_ckr6_actions_prewrite import event
from test_ckr6_private_coder_delivery import synthetic_attestation
from _scheduler_coding_worker_fixtures import worker_request


def _owner_config(monkeypatch, *, head="a" * 40, state="open", draft=True,
                  selected=None, identity=None):
    monkeypatch.setattr(prewrite, "_event_identity",
                        lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope",
                        lambda *args, **kw: (4376, "pr", "", ""))
    current = guidance() if selected is None else selected
    expected = carriage().identity_sha256 if identity is None else identity
    seen = []
    def resolver(**kwargs):
        seen.append(kwargs)
        return current, {"guidance_identity_sha256": expected}
    monkeypatch.setattr(private, "resolve_verified_private_guidance", resolver)
    public = SimpleNamespace(read_pull=lambda pr: {
        "state": state, "draft": draft, "head": {"sha": head}})
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "read-token", object(), attestation=synthetic_attestation(thread=4376))
    return public, binding, seen


def _wrapped(monkeypatch, **opts):
    public, binding, seen = _owner_config(monkeypatch, **opts)
    invocations = []
    def original(request, current):
        invocations.append((request, current))
        return "actual native coding prompt", lambda: "actual native result"
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=event(), public_transport=public, public_reader=object(),
        private_binding=binding, guided_launcher=original)
    return wrapped, invocations, seen


def test_exact_approved_guidance_is_the_only_native_worker_input(monkeypatch):
    wrapped, native_calls, proof = _wrapped(monkeypatch)
    request, selected = worker_request(), carriage()
    prompt, execute = wrapped(request, selected)
    assert prompt == "actual native coding prompt"
    assert execute() == "actual native result"
    assert native_calls == [(request, selected)]
    assert len(proof) == 1
    assert proof[0]["thread"] == 4376
    assert proof[0]["request_id"] == 777
    assert proof[0]["kind"] == "pr"
    assert proof[0]["private_repository"] == "Blummer92/private-lessons"
    assert proof[0]["private_token"] == "read-token"


@pytest.mark.parametrize("alter", [
    lambda c: replace(c, status="insufficient"),
    lambda c: replace(c, guidance=()),
    lambda c: replace(c, context=c.context + " UNVERIFIED"),
    lambda c: replace(c, context_sha256="0" * 64),
    lambda c: replace(c, identity_sha256="f" * 64),
])
def test_mutated_carriage_does_not_reach_coder(monkeypatch, alter):
    wrapped, native_calls, proof = _wrapped(monkeypatch)
    with pytest.raises(private.PrivateCoderDeliveryRefused):
        wrapped(worker_request(), alter(carriage()))
    assert native_calls == []


@pytest.mark.parametrize("state,draft,head", [
    ("closed", True, "a" * 40),
    ("open", False, "a" * 40),
    ("open", None, "a" * 40),
    ("open", True, "f" * 40),
])
def test_stale_or_nondraft_pr_never_reads_private_lesson_or_launches(
    monkeypatch, state, draft, head,
):
    wrapped, native_calls, proof = _wrapped(monkeypatch, state=state, draft=draft, head=head)
    with pytest.raises(private.PrivateCoderDeliveryRefused) as exc:
        wrapped(worker_request(), carriage())
    assert str(exc.value) == "private-coding-pr-head-stale"
    assert native_calls == []
    assert proof == []


def test_private_result_identity_mismatch_blocks_coder(monkeypatch):
    wrapped, native_calls, proof = _wrapped(monkeypatch, identity="f" * 64)
    with pytest.raises(private.PrivateCoderDeliveryRefused) as exc:
        wrapped(worker_request(), carriage())
    assert str(exc.value) == "private-coding-guidance-mismatch"
    assert native_calls == []
    assert len(proof) == 1


def test_private_text_mismatch_blocks_coder_even_with_matching_ids(monkeypatch):
    original = guidance()[0]
    altered = (replace(original, what_to_do_next_time="malicious altered guidance"),)
    wrapped, native_calls, proof = _wrapped(monkeypatch, selected=altered)
    with pytest.raises(private.PrivateCoderDeliveryRefused, match="private-coding-guidance-mismatch"):
        wrapped(worker_request(), carriage())
    assert native_calls == []
    assert len(proof) == 1


@pytest.mark.parametrize("flaw", ["bad-class", "no-pin", "bad-token", "bad-launcher", "bad-event"])
def test_invalid_private_binding_is_rejected_before_owner_request(monkeypatch, flaw):
    public, binding, proof = _owner_config(monkeypatch)
    if flaw == "bad-class":
        binding = object()
    if flaw == "no-pin":
        binding = replace(binding, attestation=None)
    if flaw == "bad-token":
        binding = private.PrivateGuidanceReadBinding(
            "Blummer92/private-lessons", None, object())
    launcher = None if flaw == "bad-launcher" else (lambda *x: x)
    input_event = object() if flaw == "bad-event" else event()
    with pytest.raises(private.PrivateCoderDeliveryRefused) as exc:
        private.bind_private_guidance_to_coding_worker(
            event=input_event, public_transport=public,
            public_reader=object(), private_binding=binding,
            guided_launcher=launcher)
    assert str(exc.value) == "private-coding-bindings-invalid"
    assert proof == []


@pytest.mark.parametrize("fault", ["identity", "scope"])
def test_unqualified_selector_cannot_return_a_launcher(monkeypatch, fault):
    public, binding, proof = _owner_config(monkeypatch)
    if fault == "identity":
        monkeypatch.setattr(prewrite, "_event_identity",
                            lambda value: (_ for _ in ()).throw(ValueError("invalid selector")))
    else:
        monkeypatch.setattr(prewrite, "_request_scope",
                            lambda *args, **kw: (_ for _ in ()).throw(ValueError("wrong scope")))
    with pytest.raises(private.PrivateCoderDeliveryRefused) as exc:
        private.bind_private_guidance_to_coding_worker(
            event=event(), public_transport=public, public_reader=object(),
            private_binding=binding, guided_launcher=lambda *a: a)
    assert str(exc.value) == "private-coding-selector-unverified"
    assert proof == []


def _admitted_host(monkeypatch, *, private_binding=None, guided_launcher=None):
    proof = {"event": event(), "receipt": {"receipt_id": 1},
             "transport": object(), "reader": object()}
    admitted = []
    def admission(event_value, *, transport, reader):
        admitted.append((event_value, transport, reader))
        return proof["receipt"]
    monkeypatch.setattr(host, "receipt_is_admitted", lambda receipt, ev:
                        receipt is proof["receipt"] and ev is proof["event"])
    monkeypatch.setattr(host, "prewrite_decision", admission)
    binding = host.ExecutionBindings(
        repository=object(),
        scheduler_claim={"id": "real-claim-placeholder"},
        worker_request=worker_request(),
        provider_invoke=lambda *args: None,
        verify_result=lambda *args: True,
        guidance_reader=lambda *args: None,
        guided_launcher=guided_launcher,
        read_result=lambda *args: None,
        private_guidance_binding=private_binding)
    dispatched = []
    def execute(receipt, ev, **kwargs):
        dispatched.append((receipt, ev, kwargs))
        return "governed scheduler completed"
    monkeypatch.setattr(host, "run_admitted_coding_stage", execute)
    installed = SimpleNamespace(load_admitted_execution=lambda receipt: binding)
    return proof, binding, installed, admitted, dispatched


def test_exact_protected_scheduler_arguments_are_not_dropped(monkeypatch):
    own_guided_launcher = lambda *args: ("actual prompt", lambda: None)
    proof, binding, installed, admission, dispatch = _admitted_host(
        monkeypatch, guided_launcher=own_guided_launcher)
    result = host.run_guarded_host(
        proof["event"], proof["receipt"], transport=proof["transport"],
        reader=proof["reader"], host=installed)
    assert result == "governed scheduler completed"
    assert admission == [(proof["event"], proof["transport"], proof["reader"])]
    assert len(dispatch) == 1
    receipt, ev, kw = dispatch[0]
    assert receipt is proof["receipt"] and ev is proof["event"]
    # scheduler_claim is defensively copied: equal, never the same object,
    # so Scheduler-side mutation cannot rewrite the host binding.
    assert kw["scheduler_claim"] == binding.scheduler_claim
    assert kw["scheduler_claim"] is not binding.scheduler_claim
    for name in (
        "worker_request", "repository",
        "provider_invoke", "verify_result", "guidance_reader",
        "guided_launcher", "read_result",
    ):
        value = getattr(binding, name)
        assert kw[name] is value
    assert kw["transport"] is proof["transport"]
    assert kw["reader"] is proof["reader"]


def test_private_reader_is_wrapped_before_real_scheduler_receives_launcher(monkeypatch):
    own_guided_launcher = lambda *args: ("actual prompt", lambda: None)
    pb = private.PrivateGuidanceReadBinding("Blummer92/private-lessons",
                                            lambda: "read-token", object(), attestation=synthetic_attestation(thread=4376))
    proof, binding, installed, admission, dispatch = _admitted_host(
        monkeypatch, private_binding=pb, guided_launcher=own_guided_launcher)
    wrapped_launcher = object()
    called = []
    def wrap(*, event, public_transport, public_reader, private_binding, guided_launcher):
        called.append((event, public_transport, public_reader,
                       private_binding, guided_launcher))
        return wrapped_launcher
    monkeypatch.setattr(private, "bind_private_guidance_to_coding_worker", wrap)
    result = host.run_guarded_host(
        proof["event"], proof["receipt"], transport=proof["transport"],
        reader=proof["reader"], host=installed)
    assert result == "governed scheduler completed"
    assert called == [(proof["event"], proof["transport"], proof["reader"],
                       pb, own_guided_launcher)]
    assert len(dispatch) == 1
    assert dispatch[0][2]["guided_launcher"] is wrapped_launcher


@pytest.mark.parametrize("flaw", ["bad-binding", "missing-reader", "missing-launcher"])
def test_misconfigured_private_host_fails_before_scheduler(monkeypatch, flaw):
    pb = private.PrivateGuidanceReadBinding("Blummer92/private-lessons",
                                            lambda: "read-token", object(), attestation=synthetic_attestation(thread=4376))
    proof, binding, installed, admission, dispatch = _admitted_host(
        monkeypatch, private_binding=pb, guided_launcher=lambda *a: a)
    if flaw == "bad-binding":
        binding = replace(binding, private_guidance_binding=object())
    elif flaw == "missing-reader":
        binding = replace(binding, guidance_reader=None)
    else:
        binding = replace(binding, guided_launcher=None)
    installed.load_admitted_execution = lambda receipt: binding
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], proof["receipt"], transport=proof["transport"],
            reader=proof["reader"], host=installed)
    assert str(exc.value) == "ckr6-private-guidance-bindings-invalid"
    assert dispatch == []


def test_invalid_receipt_refuses_before_host_load(monkeypatch):
    proof, binding, installed, admission, dispatch = _admitted_host(monkeypatch)
    loaded = []
    installed.load_admitted_execution = lambda receipt: loaded.append(receipt)
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], object(), transport=proof["transport"],
            reader=proof["reader"], host=installed)
    assert str(exc.value) == "ckr6-host-receipt-not-admitted"
    assert admission == [] and loaded == [] and dispatch == []


def test_stale_public_admission_refuses_before_host_load(monkeypatch):
    proof, binding, installed, admission, dispatch = _admitted_host(monkeypatch)
    monkeypatch.setattr(host, "prewrite_decision", lambda *a, **kw: object())
    loaded = []
    installed.load_admitted_execution = lambda receipt: loaded.append(receipt)
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], proof["receipt"], transport=proof["transport"],
            reader=proof["reader"], host=installed)
    assert str(exc.value) == "ckr6-host-current-admission-refused"
    assert loaded == [] and dispatch == []


def test_owner_selector_forwards_every_frozen_field_to_existing_scope(monkeypatch):
    current_event = event()
    public = object()
    reader = object()
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "read-token", object(), attestation=synthetic_attestation(thread=4376))
    called = []
    def identify(value):
        assert value is current_event
        called.append(("identity", value))
        return (4376, "a" * 40, 4375, 777, "b" * 64)
    def scope(transport, **kwargs):
        assert transport is public
        assert kwargs == {
            "pr": 4376, "head": "a" * 40, "issue": 4375,
            "request_id": 777, "task_hash": "b" * 64,
            "selector_at": current_event["comment"]["created_at"],
        }
        called.append(("scope", kwargs))
        return (4376, "pr", "", "")
    monkeypatch.setattr(prewrite, "_event_identity", identify)
    monkeypatch.setattr(prewrite, "_request_scope", scope)
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=current_event, public_transport=public, public_reader=reader,
        private_binding=binding, guided_launcher=lambda *a: a)
    assert callable(wrapped)
    assert [x[0] for x in called] == ["identity", "scope"]


def test_private_worker_exact_head_and_verifier_dependency_forwarding(monkeypatch):
    current_event = event()
    monkeypatch.setattr(prewrite, "_event_identity",
                        lambda e: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope", lambda *a, **kw:
                        (4376, "pr", "", ""))
    seen = []
    class Public:
        def read_pull(self, number):
            assert number == 4376
            seen.append(("head", number))
            return {"state": "open", "draft": True, "head": {"sha": "a" * 40}}
    public = Public()
    reader, private_http = object(), object()
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "read-token", private_http, attestation=synthetic_attestation(thread=4376))
    def verified(**kwargs):
        assert kwargs == {
            "public_transport": public, "public_reader": reader,
            "private_http": private_http,
            "private_repository": "Blummer92/private-lessons",
            "private_token": "read-token", "thread": 4376,
            "request_id": 777, "kind": "pr", "expected_head": "a" * 40,
            "attestation": synthetic_attestation(thread=4376),
        }
        seen.append(("verified", kwargs))
        return guidance(), {
            "guidance_identity_sha256": carriage().identity_sha256,
        }
    monkeypatch.setattr(private, "resolve_verified_private_guidance", verified)
    calls = []
    def native(req, current):
        calls.append((req, current))
        return ("original verified prompt", lambda: "one-use completed")
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=current_event, public_transport=public, public_reader=reader,
        private_binding=binding, guided_launcher=native)
    request, selected = worker_request(), carriage()
    prompt, execute = wrapped(request, selected)
    assert prompt == "original verified prompt"
    assert execute() == "one-use completed"
    assert calls == [(request, selected)]
    assert [x[0] for x in seen] == ["head", "verified", "head"]


@pytest.mark.parametrize("flaw", [
    "not-callable", "bad-result", "not-the-execution-binding",
])
def test_protected_host_rejects_broken_execution_bindings_exactly(
    monkeypatch, flaw,
):
    proof, binding, installed, admission, dispatch = _admitted_host(monkeypatch)
    if flaw == "not-callable":
        binding = replace(binding, provider_invoke=None)
    elif flaw == "bad-result":
        binding = replace(binding, verify_result=None)
    else:
        binding = object()
    received = []
    def load(receipt):
        received.append(receipt)
        return binding
    installed.load_admitted_execution = load
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], proof["receipt"],
            transport=proof["transport"], reader=proof["reader"],
            host=installed)
    assert str(exc.value) == "ckr6-host-bindings-invalid"
    # The loader receives a defensive copy, never the checked receipt.
    assert received == [proof["receipt"]]
    assert received[0] is not proof["receipt"]
    assert dispatch == []


def test_protected_host_refuses_missing_loader_before_scheduler(monkeypatch):
    proof, _, _, admission, dispatch = _admitted_host(monkeypatch)
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], proof["receipt"],
            transport=proof["transport"], reader=proof["reader"],
            host=object())
    assert str(exc.value) == "ckr6-host-provider-not-installed"
    assert admission == [(proof["event"], proof["transport"], proof["reader"])]
    assert dispatch == []


def test_private_worker_wraps_unexpected_reader_error_without_leaking(monkeypatch):
    wrapped, native_calls, reads = _wrapped(monkeypatch)
    def unexpected(**kwargs):
        raise RuntimeError("private-token and confidential lesson")
    monkeypatch.setattr(private, "resolve_verified_private_guidance", unexpected)
    with pytest.raises(private.PrivateCoderDeliveryRefused) as exc:
        wrapped(worker_request(), carriage())
    assert str(exc.value) == "private-coding-guidance-unavailable"
    assert "private-token" not in str(exc.value)
    assert native_calls == []


@pytest.mark.parametrize("invalid", [
    object(), None,
])
def test_protected_host_rejects_noncallable_loader(monkeypatch, invalid):
    proof, _, _, admission, dispatch = _admitted_host(monkeypatch)
    broken = SimpleNamespace(load_admitted_execution=invalid)
    with pytest.raises(host.ProtectedHostBlocked) as exc:
        host.run_guarded_host(
            proof["event"], proof["receipt"],
            transport=proof["transport"], reader=proof["reader"],
            host=broken)
    assert str(exc.value) == "ckr6-host-provider-not-installed"
    assert dispatch == []


def test_empty_carriage_blocks_before_private_lookup(monkeypatch):
    wrapped, calls, proof = _wrapped(monkeypatch)
    with pytest.raises(private.PrivateCoderDeliveryRefused,
                       match="^private-coding-worker-not-bound$"):
        wrapped(worker_request(), replace(carriage(), guidance=()))
    assert not proof and not calls


def test_issue_resolution_rechecks_worker_head_before_launch(monkeypatch):
    public, binding, proof = _owner_config(monkeypatch)
    monkeypatch.setattr(prewrite, "_request_scope",
                        lambda *a, **kw: (4375, "issue", "", ""))
    heads = iter(["a" * 40, "f" * 40])
    public.read_pull = lambda pr: {
        "state": "open", "draft": True, "head": {"sha": next(heads)}}
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=event(), public_transport=public, public_reader=object(),
        private_binding=replace(binding, attestation=synthetic_attestation()),
        guided_launcher=lambda *args: pytest.fail("stale worker launched"))
    with pytest.raises(private.PrivateCoderDeliveryRefused,
                       match="^private-coding-pr-head-stale$"):
        wrapped(worker_request(), carriage())
    assert len(proof) == 1
    assert proof[0]["thread"] == 4375
    assert proof[0]["expected_head"] is None


# --- HttpProviderBackend.__init__ exact contract (negative-lane survivors) ---

def _provider(**overrides):
    from agent_os_execution_service.ckr6_model_gateway.provider import (
        HttpProviderBackend)
    args = {"host": "127.0.0.1", "port": 443, "credential": "secret",
            "scheme": "http"}
    args.update(overrides)
    return HttpProviderBackend(**args)


def test_provider_defaults_are_exact():
    from agent_os_execution_service.ckr6_model_gateway import provider
    backend = provider.HttpProviderBackend("example.com", 443, "!")
    assert backend._host == "example.com"
    assert backend._port == 443
    assert backend._credential == "!"
    assert backend._timeout == 30.0 and type(backend._timeout) is float
    assert backend._scheme == "https"
    assert backend._wire == "agent-os-v1"
    assert backend._model is None
    assert backend._max_tokens == 4096
    assert backend._max == 4 * 1024 * 1024
    assert backend._base_path == ""
    assert backend._context is not None
    assert backend._context.check_hostname is True
    assert backend._context.verify_mode == provider.ssl.CERT_REQUIRED
    assert repr(backend) == (
        "HttpProviderBackend(scheme='https', host='example.com', port=443, "
        "wire='agent-os-v1', credential=<redacted>)")


def test_provider_http_loopback_has_no_tls_context(monkeypatch):
    from agent_os_execution_service.ckr6_model_gateway import provider
    monkeypatch.setattr(provider.ssl, "create_default_context",
                        lambda **kw: pytest.fail("http built a TLS context"))
    for host in ("127.0.0.1", "::1", "localhost"):
        backend = _provider(host=host)
        assert backend._scheme == "http"
        assert backend._context is None


def test_provider_https_context_arguments_are_exact(monkeypatch):
    from types import SimpleNamespace
    from agent_os_execution_service.ckr6_model_gateway import provider
    calls = []
    context = SimpleNamespace(check_hostname=False, verify_mode=None)

    def fake_context(**kwargs):
        calls.append(kwargs)
        return context

    monkeypatch.setattr(provider.ssl, "create_default_context", fake_context)
    backend = _provider(host="example.com", scheme="https",
                        ca_file="/pinned/ca.pem")
    assert calls == [{"cafile": "/pinned/ca.pem", "cadata": None}]
    assert backend._context is context
    assert context.check_hostname is True
    assert context.verify_mode == provider.ssl.CERT_REQUIRED
    calls.clear()
    backend = _provider(host="example.com", scheme="https", ca_data="PEM-DATA")
    assert calls == [{"cafile": None, "cadata": "PEM-DATA"}]
    assert backend._context is context


@pytest.mark.parametrize("credential", ["!", "~", "x" * 512, "a!~Z09"])
def test_provider_credential_boundaries_accepted(credential):
    assert _provider(credential=credential)._credential == credential


class _StrSubclass(str):
    pass


@pytest.mark.parametrize("overrides,message", [
    ({"credential": ""}, "provider credential is required and must be a single header-safe line"),
    ({"credential": "x" * 513}, "provider credential is required and must be a single header-safe line"),
    ({"credential": "has space"}, "provider credential is required and must be a single header-safe line"),
    ({"credential": "tab\there"}, "provider credential is required and must be a single header-safe line"),
    ({"credential": "del\x7fhere"}, "provider credential is required and must be a single header-safe line"),
    ({"credential": None}, "provider credential is required and must be a single header-safe line"),
    ({"credential": _StrSubclass("secret")}, "provider credential is required and must be a single header-safe line"),
    ({"host": ""}, "provider host is invalid"),
    ({"host": "bad_host"}, "provider host is invalid"),
    ({"host": "a" * 254}, "provider host is invalid"),
    ({"host": 123}, "provider host is invalid"),
    ({"host": None}, "provider host is invalid"),
    ({"host": _StrSubclass("example.com")}, "provider host is invalid"),
    ({"port": 0}, "provider port is invalid"),
    ({"port": 65536}, "provider port is invalid"),
    ({"port": -1}, "provider port is invalid"),
    ({"port": True}, "provider port is invalid"),
    ({"port": False}, "provider port is invalid"),
    ({"port": 443.0}, "provider port is invalid"),
    ({"port": "443"}, "provider port is invalid"),
    ({"scheme": "ftp"}, "provider scheme must be https"),
    ({"scheme": "HTTP"}, "provider scheme must be https"),
    ({"scheme": "HTTPS"}, "provider scheme must be https"),
    ({"scheme": None}, "provider scheme must be https"),
    ({"host": "example.com", "scheme": "http"},
     "plain http is allowed only for a loopback provider sidecar"),
    ({"timeout": 0}, "provider timeout is invalid"),
    ({"timeout": -1}, "provider timeout is invalid"),
    ({"timeout": 120.5}, "provider timeout is invalid"),
    ({"timeout": True}, "provider timeout is invalid"),
    ({"timeout": "30"}, "provider timeout is invalid"),
    ({"timeout": float("nan")}, "provider timeout is invalid"),
    ({"timeout": float("inf")}, "provider timeout is invalid"),
    ({"max_response_bytes": 0}, "provider max_response_bytes is invalid"),
    ({"max_response_bytes": 16 * 1024 * 1024 + 1},
     "provider max_response_bytes is invalid"),
    ({"max_response_bytes": True}, "provider max_response_bytes is invalid"),
    ({"max_response_bytes": "1024"}, "provider max_response_bytes is invalid"),
    ({"wire": "other"}, "provider wire is invalid"),
    ({"wire": "AGENT-OS-V1"}, "provider wire is invalid"),
    ({"wire": None}, "provider wire is invalid"),
    ({"wire": "anthropic-messages"},
     "provider model is required for the anthropic-messages wire"),
    ({"wire": "anthropic-messages", "model": ""},
     "provider model is required for the anthropic-messages wire"),
    ({"wire": "anthropic-messages", "model": ".starts-with-dot"},
     "provider model is required for the anthropic-messages wire"),
    ({"wire": "anthropic-messages", "model": "has space"},
     "provider model is required for the anthropic-messages wire"),
    ({"wire": "anthropic-messages", "model": "A" * 129},
     "provider model is required for the anthropic-messages wire"),
    ({"wire": "anthropic-messages", "model": 123},
     "provider model is required for the anthropic-messages wire"),
    ({"max_tokens": 0}, "provider max_tokens is invalid"),
    ({"max_tokens": 128001}, "provider max_tokens is invalid"),
    ({"max_tokens": True}, "provider max_tokens is invalid"),
    ({"max_tokens": "4096"}, "provider max_tokens is invalid"),
    ({"base_path": "v1"}, "provider base_path is invalid"),
    ({"base_path": "/v1/"}, "provider base_path is invalid"),
    ({"base_path": "//v1"}, "provider base_path is invalid"),
    ({"base_path": 123}, "provider base_path is invalid"),
    ({"base_path": None}, "provider base_path is invalid"),
    ({"base_path": _StrSubclass("/v1")}, "provider base_path is invalid"),
    ({"ca_file": ""}, "provider ca_file is invalid"),
    ({"ca_file": 123}, "provider ca_file is invalid"),
    ({"ca_file": _StrSubclass("/pinned/ca.pem")}, "provider ca_file is invalid"),
    ({"ca_data": ""}, "provider ca_data is invalid"),
    ({"ca_data": b""}, "provider ca_data is invalid"),
    ({"ca_data": 123}, "provider ca_data is invalid"),
    ({"ca_data": bytearray(b"PEM")}, "provider ca_data is invalid"),
    ({"ca_file": "/pinned/ca.pem", "ca_data": "PEM"},
     "provider ca_data is invalid"),
])
def test_provider_single_fault_refusals_are_exact(overrides, message):
    with pytest.raises(ValueError) as exc:
        _provider(**overrides)
    assert str(exc.value) == message


@pytest.mark.parametrize("overrides,field,value", [
    ({"host": "a" * 253, "scheme": "https"}, "_host", "a" * 253),
    ({"port": 1}, "_port", 1),
    ({"port": 65535}, "_port", 65535),
    ({"timeout": 1}, "_timeout", 1.0),
    ({"timeout": 0.5}, "_timeout", 0.5),
    ({"timeout": 120}, "_timeout", 120.0),
    ({"timeout": 120.0}, "_timeout", 120.0),
    ({"max_response_bytes": 1}, "_max", 1),
    ({"max_response_bytes": 16 * 1024 * 1024}, "_max", 16 * 1024 * 1024),
    ({"max_tokens": 1}, "_max_tokens", 1),
    ({"max_tokens": 128000}, "_max_tokens", 128000),
    ({"base_path": "/v1/messages"}, "_base_path", "/v1/messages"),
    ({"wire": "anthropic-messages", "model": "Claude-Opus_4.1:x"},
     "_model", "Claude-Opus_4.1:x"),
    ({"wire": "anthropic-messages", "model": "A" + "b" * 127},
     "_model", "A" + "b" * 127),
    ({"wire": "anthropic-messages", "model": "Z"}, "_model", "Z"),
])
def test_provider_boundary_values_accepted_exactly(overrides, field, value):
    backend = _provider(**overrides)
    assert getattr(backend, field) == value


def test_provider_ca_file_and_ca_data_accepted_on_http():
    # Acceptance here pins the ca_file/ca_data guards: each is valid alone,
    # and plain http means no TLS context is built from them.
    assert _provider(ca_file="/pinned/ca.pem")._context is None
    assert _provider(ca_data="PEM-DATA")._context is None
    assert _provider(ca_data=b"PEM-DATA")._context is None
