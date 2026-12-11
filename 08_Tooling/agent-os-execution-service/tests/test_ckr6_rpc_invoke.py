"""Worker ``invoke`` frames: one prompt -> one fresh full CKR6 admission (offline fakes)."""
from __future__ import annotations

import json
import socket
import threading

import pytest

from ckr_v2_fixtures import GUIDANCE, HOST, guidance_gateway, issue_start, lesson, selected_reader
from agent_os_execution_service.ckr6_model_gateway.rpc import GatewayRpcServer, MAX_FRAME_BYTES
from agent_os_execution_service.ckr6_model_gateway.worker_client import GatewayClient

GOOD = lesson()


def connect(gateway, *, max_invokes=32, binding=None):
    server_sock, worker_sock = socket.socketpair()
    server = GatewayRpcServer(gateway, binding or issue_start(prompt=""), max_invokes=max_invokes)
    thread = threading.Thread(target=server.serve, args=(server_sock,), daemon=True)
    thread.start()
    client = GatewayClient(worker_sock.detach())
    return server, client, thread


def gateway_with_guidance():
    return guidance_gateway([GOOD], fetch=selected_reader([GOOD]))


def test_invoke_is_admitted_and_the_provider_receives_only_the_composed_prompt():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    out = client.invoke("normal", "Write the patch now.", "k1")
    assert out == {"admitted": True, "reason": "admitted", "output": "model-output-1", "replayed": False}
    assert len(provider.prompts) == 1
    sent = provider.prompts[0]
    assert sent.startswith("HOST INSTRUCTIONS (authoritative):\n" + HOST)
    assert GUIDANCE in sent and sent.endswith("TASK:\nWrite the patch now.")
    assert github.posts == 1
    assert gateway.stats.receipts_issued == gateway.stats.receipts_consumed == gateway.stats.backend_calls == 1


@pytest.mark.parametrize("frame", [
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "extra": 1},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "repository": "evil/repo"},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "invocation_id": "forged"},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "issue_number": 1},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "attempt_id": "a"},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "admitted": True},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "receipt": "r"},
    {"method": "invoke", "kind": "normal", "prompt": "p", "key": "k", "known_knowledge_refs": ["LL-9"]},
])
def test_worker_cannot_supply_identity_or_decision_fields(frame):
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    assert client.raw(frame) == {"admitted": False, "reason": "bad-frame"}
    assert github.posts == 0 and provider.prompts == [] and gateway.stats.backend_calls == 0


@pytest.mark.parametrize("kind,prompt,key", [
    ("stream", "p", "k"), ("bogus", "p", "k"), (None, "p", "k"), ("normal", 7, "k"),
    ("normal", "p", ""), ("normal", "p", "   "), ("normal", "p", "x" * 129), ("normal", "p", 5),
])
def test_invoke_frame_values_are_validated(kind, prompt, key):
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    out = client.raw({"method": "invoke", "kind": kind, "prompt": prompt, "key": key})
    assert out == {"admitted": False, "reason": "bad-frame"}
    assert github.posts == 0 and gateway.stats.backend_calls == 0


def test_a_128_char_key_is_accepted():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    assert client.invoke("normal", "p", "k" * 128)["admitted"] is True


def test_every_kind_gets_its_own_fresh_admission_and_receipt():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    kinds = ["normal", "retry", "resume", "tool-continuation", "subagent"]
    for n, kind in enumerate(kinds, start=1):
        out = client.invoke(kind, f"prompt for {kind}", f"key-{kind}")
        assert out["admitted"] is True and out["replayed"] is False, (kind, out)
        assert github.posts == n  # a NEW CKR6 request per frame: no admission shared across kinds
        assert gateway.stats.receipts_issued == gateway.stats.receipts_consumed == gateway.stats.backend_calls == n
    assert len(provider.prompts) == len(kinds)


def test_same_key_replays_without_a_new_post_or_backend_call():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    first = client.invoke("normal", "p", "same")
    again = client.invoke("normal", "p", "same")
    assert first["admitted"] is True and first["replayed"] is False
    assert again == {**first, "replayed": True}
    assert github.posts == 1 and gateway.stats.backend_calls == 1


def test_changed_prompt_under_the_same_key_is_refused():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    assert client.invoke("normal", "p", "same")["admitted"] is True
    out = client.invoke("normal", "a different prompt", "same")
    assert out["admitted"] is False and out["reason"] == "invocation-id-reuse-mismatch"
    assert github.posts == 1 and gateway.stats.backend_calls == 1


def test_changed_kind_under_the_same_key_is_refused():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    assert client.invoke("normal", "p", "same")["admitted"] is True
    assert client.invoke("retry", "p", "same")["reason"] == "invocation-id-reuse-mismatch"
    assert gateway.stats.backend_calls == 1


def test_invoke_limit_is_enforced_before_any_admission():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway, max_invokes=2)
    assert client.invoke("normal", "a", "1")["admitted"] is True
    assert client.invoke("normal", "b", "2")["admitted"] is True
    assert client.invoke("normal", "c", "3") == {"admitted": False, "reason": "invoke-limit-reached"}
    assert github.posts == 2 and gateway.stats.backend_calls == 2


def test_invalid_max_invokes_is_refused_at_construction():
    gateway, _, _ = gateway_with_guidance()
    for bad in (-1, True, 1.5, "3"):
        with pytest.raises(ValueError):
            GatewayRpcServer(gateway, issue_start(prompt=""), max_invokes=bad)


def test_denied_invoke_never_reaches_the_backend():
    gateway, provider, github = guidance_gateway([GOOD], fetch=selected_reader([]))  # lesson unreadable
    _, client, _ = connect(gateway)
    out = client.invoke("normal", "p", "k")
    assert out["admitted"] is False and out["reason"].startswith("guidance-")
    assert provider.prompts == [] and gateway.stats.backend_calls == 0
    assert gateway.stats.receipts_issued == 0


def test_the_identity_comes_only_from_the_supervisor_binding():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    assert client.invoke("normal", "p", "k")["admitted"] is True
    body = github.comments[0]["body"]
    assert '"issue_number":4026' in body and '"repository":"Blummer92/agent-os"' in body


def test_two_connections_with_the_same_key_are_independent_admissions():
    gateway, provider, github = gateway_with_guidance()
    _, a, _ = connect(gateway)
    _, b, _ = connect(gateway)
    assert a.invoke("normal", "p", "k")["replayed"] is False
    assert b.invoke("normal", "p", "k")["replayed"] is False
    assert github.posts == 2


def test_eight_concurrent_invokes_with_one_invocation_id_post_and_call_once():
    gateway, provider, github = gateway_with_guidance()
    barrier = threading.Barrier(8)
    outcomes = []
    lock = threading.Lock()

    def run():
        barrier.wait()
        out = gateway.invoke(issue_start())
        with lock:
            outcomes.append(out)

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(outcomes) == 8
    fresh = [o for o in outcomes if o.admitted and not o.replayed]
    assert len(fresh) == 1
    for other in outcomes:
        if other is fresh[0]:
            continue
        assert other.replayed or other.reason == "invocation-in-flight"
    assert github.posts == 1 and gateway.stats.backend_calls == 1 and len(provider.prompts) == 1
    assert gateway.stats.receipts_issued == gateway.stats.receipts_consumed == 1


def test_invoke_handler_ignores_frame_identity_even_if_the_frame_filter_were_bypassed():
    """Defence in depth: the handler builds identity from the binding alone."""
    seen = []

    class Recorder:
        def invoke(self, request, cancel=None):
            seen.append(request)
            from agent_os_execution_service.ckr6_model_gateway.contract import InvocationOutcome
            return InvocationOutcome(admitted=False, reason="recorded", output=None, trace=())

    binding = issue_start(prompt="")
    server = GatewayRpcServer(Recorder(), binding)
    sent = []
    server._invoke({"method": "invoke", "kind": "retry", "prompt": "p", "key": "k", "issue_number": 1,
                    "repository": "evil/repo", "invocation_id": "forged", "known_knowledge_refs": ["LL-9"]},
                   sent.append, "conn")
    (request,) = seen
    assert request == binding.with_(invocation_id=f"{binding.invocation_id}:conn:invoke:k", kind="retry", prompt="p")
    assert sent == [{"admitted": False, "reason": "recorded", "output": None, "replayed": False}]


def test_oversized_complete_rpc_frame_is_refused_without_desynchronization():
    gateway, provider, github = gateway_with_guidance()
    _, client, _ = connect(gateway)
    frame = {"method": "invoke", "kind": "normal", "prompt": "", "key": "oversized"}
    frame["prompt"] = "x" * (MAX_FRAME_BYTES + 1 - len(json.dumps(frame).encode() + b"\n"))
    assert len(json.dumps(frame).encode() + b"\n") == MAX_FRAME_BYTES + 1
    assert client.raw(frame) == {"admitted": False, "reason": "bad-frame"}
    assert github.posts == 0 and provider.prompts == []
    assert client.invoke("normal", "safe", "next")["admitted"] is True
    assert github.posts == 1
