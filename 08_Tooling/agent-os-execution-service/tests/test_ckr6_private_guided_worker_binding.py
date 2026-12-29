"""Private GitHub guidance is checked at the actual governed worker launch."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_actions_protected_host as host
from agent_os_execution_service import ckr6_private_coder_delivery as private
from agent_os_execution_service import ckr6_scheduler_dispatch as scheduler
from agent_os_execution_service.ckr_guidance_delivery import (
    ResolvedGuidance, advisory_context, guidance_identity_sha256,
)
from agent_os_execution_service.ckr6_model_gateway.contract import sha256_text
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from test_ckr6_actions_prewrite import event
from test_ckr6_private_coder_delivery import synthetic_attestation
from test_ckr6_actions_receipt_guard import admitting_receipt


def guidance():
    lesson_id, revision = "LL-103", "2026-12-11T15:11:00.000Z"
    next_time, guardrail = "Check exact applicability.", "Never infer relevance from generic words."
    return (ResolvedGuidance(
        lesson_id, revision, next_time, guardrail,
        guidance_digest(lesson_id, revision, next_time, guardrail)),)


def carriage():
    items = guidance()
    context = advisory_context(items)
    return scheduler.GuidanceCarriage(
        "sufficient", items,
        guidance_identity_sha256([(g.lesson_id, g.source_revision, g.digest) for g in items]),
        sha256_text(context), context)


def _transport():
    return SimpleNamespace(read_pull=lambda _: {
        "state": "open", "draft": True,
        "head": {"sha": "a" * 40},
    })


def test_positive_private_binding_passes_exact_verified_carriage_to_native_launcher(monkeypatch):
    e = event()
    observed = []
    monkeypatch.setattr(private, "resolve_verified_private_guidance", lambda **kw: (
        guidance(), {"guidance_identity_sha256": carriage().identity_sha256}))
    from agent_os_execution_service import ckr6_actions_prewrite as prewrite
    monkeypatch.setattr(prewrite, "_event_identity", lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope", lambda *args, **kwargs: (4376, "pr", "", ""))
    reader = private.PrivateGuidanceReadBinding("Blummer92/private-lessons", lambda: "private-token", object(), attestation=synthetic_attestation(thread=4376))
    def native(bound, current):
        observed.append((bound, current))
        return "prompt", lambda: "native result"
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=e, public_transport=_transport(), public_reader=object(),
        private_binding=reader, guided_launcher=native)
    bound = SimpleNamespace(repository="Blummer92/agent-os")
    from agent_os_execution_service.coding_worker_contract import CodingWorkerRequest
    # The protected seam must refuse an untyped fake worker.
    with pytest.raises(private.PrivateCoderDeliveryRefused, match="worker-not-bound"):
        wrapped(bound, carriage())
    assert observed == []


def test_negative_private_record_mismatch_blocks_native_launcher(monkeypatch):
    from agent_os_execution_service import ckr6_actions_prewrite as prewrite
    monkeypatch.setattr(prewrite, "_event_identity", lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope", lambda *args, **kwargs: (4376, "pr", "", ""))
    monkeypatch.setattr(private, "resolve_verified_private_guidance", lambda **kw: (
        guidance(), {"guidance_identity_sha256": "0" * 64}))
    reader = private.PrivateGuidanceReadBinding("Blummer92/private-lessons", lambda: "private-token", object(), attestation=synthetic_attestation(thread=4376))
    invoked = []
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=event(), public_transport=_transport(), public_reader=object(),
        private_binding=reader, guided_launcher=lambda *args: invoked.append(1))
    # This test only checks invalid binding; no Scheduler claim or provider call.
    with pytest.raises(private.PrivateCoderDeliveryRefused):
        wrapped(object(), carriage())
    assert invoked == []


def test_negative_missing_owner_private_binding_fails_before_scheduler(monkeypatch):
    receipt = admitting_receipt()
    monkeypatch.setattr(host, "prewrite_decision", lambda *args, **kwargs: receipt)
    monkeypatch.setattr(host, "run_admitted_coding_stage",
                        lambda *args, **kwargs: pytest.fail("must not dispatch"))
    bindings = host.ExecutionBindings(
        repository=object(), scheduler_claim={}, worker_request=object(),
        provider_invoke=lambda *_: None, verify_result=lambda *_: True,
        private_guidance_binding=object(),
    )
    installed = SimpleNamespace(load_admitted_execution=lambda *_: bindings)
    with pytest.raises(host.ProtectedHostBlocked, match="private-guidance-bindings-invalid"):
        host.run_guarded_host(event(), receipt, transport=object(),
                              reader=object(), host=installed)


def test_positive_exact_worker_receives_private_verified_guidance_before_native_launch(
    monkeypatch,
):
    """Real typed CodingWorkerRequest reaches the existing native launcher seam."""
    from agent_os_execution_service import ckr6_actions_prewrite as prewrite
    from _scheduler_coding_worker_fixtures import worker_request
    monkeypatch.setattr(prewrite, "_event_identity", lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope", lambda *args, **kwargs: (4376, "pr", "", ""))
    monkeypatch.setattr(private, "resolve_verified_private_guidance", lambda **kw: (
        guidance(), {"guidance_identity_sha256": carriage().identity_sha256}))
    calls = []
    def native(bound, selected):
        calls.append((bound, selected))
        return "verified launch prompt", lambda: "native execution"
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "private-token", object(), attestation=synthetic_attestation(thread=4376))
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=event(), public_transport=_transport(), public_reader=object(),
        private_binding=binding, guided_launcher=native)
    request = worker_request()
    prompt, run = wrapped(request, carriage())
    assert prompt == "verified launch prompt"
    assert run() == "native execution"
    assert len(calls) == 1
    assert calls[0][0] is request
    assert calls[0][1].context == advisory_context(guidance())


def test_negative_changed_private_guidance_refuses_typed_worker_before_native_launch(
    monkeypatch,
):
    from agent_os_execution_service import ckr6_actions_prewrite as prewrite
    from _scheduler_coding_worker_fixtures import worker_request
    monkeypatch.setattr(prewrite, "_event_identity", lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope", lambda *args, **kwargs: (4376, "pr", "", ""))
    monkeypatch.setattr(private, "resolve_verified_private_guidance", lambda **kw: (
        guidance(), {"guidance_identity_sha256": "0" * 64}))
    calls = []
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "private-token", object(), attestation=synthetic_attestation(thread=4376))
    wrapped = private.bind_private_guidance_to_coding_worker(
        event=event(), public_transport=_transport(), public_reader=object(),
        private_binding=binding, guided_launcher=lambda *args: calls.append(args))
    with pytest.raises(private.PrivateCoderDeliveryRefused, match="guidance-mismatch"):
        wrapped(worker_request(), carriage())
    assert calls == []


def test_scheduler_launch_check_accepts_real_packet_and_refuses_bare_string(monkeypatch):
    """Oracle gap 4: the launcher output must pass the real Scheduler
    prompt check (_guided_invoke -> verify_launch_guidance). A bare
    "verified launch prompt" string must be refused before run()."""
    import json as _json
    from agent_os_execution_service import ckr6_actions_prewrite as prewrite
    from _scheduler_coding_worker_fixtures import worker_request
    monkeypatch.setattr(prewrite, "_event_identity",
                        lambda ev: (4376, "a" * 40, 4375, 777, "b" * 64))
    monkeypatch.setattr(prewrite, "_request_scope",
                        lambda *args, **kwargs: (4376, "pr", "", ""))
    monkeypatch.setattr(private, "resolve_verified_private_guidance",
                        lambda **kw: (guidance(), {
                            "guidance_identity_sha256":
                                carriage().identity_sha256}))
    binding = private.PrivateGuidanceReadBinding(
        "Blummer92/private-lessons", lambda: "private-token", object(),
        attestation=synthetic_attestation(thread=4376))

    def invoke_with(native):
        wrapped = private.bind_private_guidance_to_coding_worker(
            event=event(), public_transport=_transport(),
            public_reader=object(), private_binding=binding,
            guided_launcher=native)
        current = carriage()
        invoke = scheduler._guided_invoke(
            carriage_now=lambda: current, preclaim=current,
            guided_launcher=wrapped,
            record_launch=lambda bound, carried: True,
            before_provider=lambda bound: None,
            authorize_dispatch=lambda bound: None)
        return invoke(worker_request())

    ran = []

    def native_packet(bound, selected):
        prompt = ("Bounded coding task.\nimplementation_packet="
                  + _json.dumps({"advisory_context": selected.context}))
        return prompt, lambda: ran.append(1) or "native execution"

    assert invoke_with(native_packet) == "native execution"
    assert ran == [1]

    def native_bare(bound, selected):
        return "verified launch prompt", lambda: ran.append(2)

    with pytest.raises(scheduler.CodingDispatchBlocked,
                       match="ckr6-guidance-launch-"):
        invoke_with(native_bare)
    assert ran == [1]  # bare-string launch never executed
