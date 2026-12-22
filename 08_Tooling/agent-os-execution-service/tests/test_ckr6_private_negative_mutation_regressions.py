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
        "Blummer92/private-lessons", lambda: "read-token", object())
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


@pytest.mark.parametrize("flaw", ["bad-class", "bad-token", "bad-launcher", "bad-event"])
def test_invalid_private_binding_is_rejected_before_owner_request(monkeypatch, flaw):
    public, binding, proof = _owner_config(monkeypatch)
    if flaw == "bad-class":
        binding = object()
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
    proof = {"event": event(), "receipt": object(),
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
    for name in (
        "scheduler_claim", "worker_request", "repository",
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
                                            lambda: "read-token", object())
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
                                            lambda: "read-token", object())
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
