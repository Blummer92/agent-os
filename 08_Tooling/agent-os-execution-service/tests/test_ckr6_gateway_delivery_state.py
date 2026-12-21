"""A failed provider call is not "not checked" (#4310).

The application review keeps its three-value ``delivery`` field and reads only
``provider-received`` from the gateway trace, so a failed call, a call whose
delivery could not be verified and a gateway that composed no guidance all read
as ``not-observed`` there. The gateway's own evidence already tells them apart;
``gateway_delivery_state`` reads it without changing the review contract.
All traces below come from the real ModelGateway with local stand-in backends.
"""
from __future__ import annotations

import copy

import pytest

from agent_os_execution_service.ckr6_application_review import (
    gateway_delivery_inputs, gateway_delivery_state,
)
from agent_os_execution_service.ckr6_model_gateway import ModelGateway
from agent_os_execution_service.ckr6_model_gateway.provider import ProviderDelivery
from agent_os_execution_service.ckr6_production.observability import sanitize_event

from ckr_v2_fixtures import CFG, env, issue_start, lesson
from test_ckr6_provider_delivery_receipt import REQUEST_ID, ReceiptProvider, gateway


class FailingProvider(ReceiptProvider):
    def complete_with_receipt(self, prompt):
        self.prompts.append(prompt)
        raise RuntimeError("provider down")


def received():
    return gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, REQUEST_ID))).invoke(issue_start())


def trace_of(outcome):
    return list(outcome.trace)


def audit_copy(trace):
    return [clean for clean in (sanitize_event(e) for e in trace) if clean is not None]


def test_each_delivery_outcome_has_its_own_state_in_the_real_gateway_trace():
    ok = received()
    unverified = gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, None))).invoke(issue_start())
    failed = gateway(FailingProvider(lambda p: None)).invoke(issue_start())
    clock, github = env([lesson()])
    unguided = ModelGateway(github, ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, REQUEST_ID)),
                            config=CFG, clock=clock, sleep=clock.sleep, mode_gate=lambda: True).invoke(issue_start())
    states = {
        "ok": gateway_delivery_state(ok.trace),
        "unverified": gateway_delivery_state(unverified.trace),
        "failed": gateway_delivery_state(failed.trace),
        "unguided": gateway_delivery_state(unguided.trace),
    }
    assert states == {
        "ok": {"state": "provider-received"},
        "unverified": {"state": "attempted-unverified", "reason": "provider-request-id-missing"},
        "failed": {"state": "provider-call-failed"},
        "unguided": {"state": "not-checked"},
    }
    assert failed.admitted and failed.reason.startswith("admitted-model-failed")
    # The review contract is untouched: only the received pass yields review inputs.
    assert gateway_delivery_inputs(ok.trace) != {}
    for outcome in (unverified, failed, unguided):
        assert gateway_delivery_inputs(outcome.trace) == {}
    # The durable audit copy (sanitized) reads the same.
    for key, outcome in (("ok", ok), ("unverified", unverified), ("failed", failed), ("unguided", unguided)):
        assert gateway_delivery_state(audit_copy(trace_of(outcome))) == states[key]


@pytest.mark.parametrize("deliver,reason", [
    (lambda p: ProviderDelivery(p.replace("Ignore", "x") + " ", "a" * 64, REQUEST_ID), "context-not-delivered"),
    (lambda p: None, "provider-receipt-unsupported"),
    (lambda p: ProviderDelivery(p, "a" * 64, None), "provider-request-id-missing"),
])
def test_unverified_delivery_reports_its_reason_not_a_failure(deliver, reason):
    outcome = gateway(ReceiptProvider(deliver)).invoke(issue_start())
    assert gateway_delivery_state(outcome.trace) == {"state": "attempted-unverified", "reason": reason}


def test_composed_guidance_that_was_never_dispatched_is_not_a_failure_or_a_check():
    trace = trace_of(received())
    cut = [e for e in trace if e["event"] in ("advisory-guidance-composed", "receipt-issued")]
    assert [e["event"] for e in cut][0] == "advisory-guidance-composed"
    assert gateway_delivery_state(cut) == {"state": "not-dispatched"}


def mutated(trace, change):
    t = copy.deepcopy(trace)
    change(t)
    return t


def swap(t, a, b):
    ia = next(i for i, e in enumerate(t) if e["event"] == a)
    ib = next(i for i, e in enumerate(t) if e["event"] == b)
    t[ia], t[ib] = t[ib], t[ia]


def drop(t, name):
    t[:] = [e for e in t if e["event"] != name]


@pytest.mark.parametrize("kind", [
    "received-twice", "completed-after-delivery", "consumption-missing", "claim-twice",
    "received-without-claim", "started-twice",
])
def test_forged_or_reordered_receiving_boundary_trace_proves_nothing(kind):
    trace = trace_of(received())
    change = {
        "received-twice": lambda t: t.append(copy.deepcopy(t[-1]) if t[-1]["event"] == "provider-guidance-received"
                                             else next(e for e in t if e["event"] == "provider-guidance-received")),
        "completed-after-delivery": lambda t: swap(t, "model-call-completed", "provider-guidance-received"),
        "consumption-missing": lambda t: drop(t, "receipt-consumed"),
        "claim-twice": lambda t: t.insert(0, copy.deepcopy(next(e for e in t if e["event"] == "advisory-guidance-composed"))),
        "received-without-claim": lambda t: drop(t, "advisory-guidance-composed"),
        "started-twice": lambda t: t.append({"event": "model-call-started"}),
    }[kind]
    assert gateway_delivery_state(mutated(trace, change)) == {"state": "invalid-trace"}


def test_a_failure_cannot_be_combined_with_a_delivery_record_or_another_reason():
    failed = trace_of(gateway(FailingProvider(lambda p: None)).invoke(issue_start()))
    assert gateway_delivery_state(failed) == {"state": "provider-call-failed"}
    delivery = next(e for e in trace_of(received()) if e["event"] == "provider-guidance-received")
    assert gateway_delivery_state(failed + [delivery]) == {"state": "invalid-trace"}
    other = mutated(failed, lambda t: next(e for e in t if e["event"] == "model-call-failed").update(reason="other"))
    assert gateway_delivery_state(other) == {"state": "invalid-trace"}
    completed = failed + [{"event": "model-call-completed"}]
    assert gateway_delivery_state(completed) == {"state": "invalid-trace"}


def test_an_unsafe_unverified_reason_is_redacted_never_echoed():
    trace = trace_of(gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, None))).invoke(issue_start()))
    unsafe = mutated(trace, lambda t: next(e for e in t if e["event"] == "provider-guidance-unverified").update(
        reason="Bad Reason: private lesson text"))
    assert gateway_delivery_state(unsafe) == {"state": "attempted-unverified", "reason": "redacted"}


@pytest.mark.parametrize("value", [None, "provider-received", {"event": "provider-guidance-received"},
                                   [{"event": "x"}, "y"], 7, ({"event": "advisory-guidance-composed"}, None)])
def test_non_trace_input_is_invalid_never_a_state(value):
    assert gateway_delivery_state(value) == {"state": "invalid-trace"}


def test_trace_without_guidance_events_is_not_checked_even_with_a_failed_call():
    assert gateway_delivery_state([]) == {"state": "not-checked"}
    # An explicit receiving-boundary event without composition is not an
    # unguided model call; it is contradictory evidence and must fail closed.
    assert gateway_delivery_state([
        {"event": "provider-guidance-unverified", "reason": "provider-request-id-missing"},
    ]) == {"state": "invalid-trace"}
    assert gateway_delivery_state([{"event": "model-call-started"}, {"event": "model-call-failed",
                                                                     "exception_type": "RuntimeError"}]) == {
        "state": "not-checked"}


def end_event(which):
    return "provider-guidance-unverified" if which == "unverified" else "model-call-failed"


def real_trace(which):
    if which == "unverified":
        return trace_of(gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, None))).invoke(issue_start()))
    return trace_of(gateway(FailingProvider(lambda p: None)).invoke(issue_start()))


@pytest.mark.parametrize("which", ["unverified", "failed"])
@pytest.mark.parametrize("kind", [
    "consumption-missing", "consumed-twice", "consumed-again-at-end", "end-before-start",
    "call-completed-before-consumption", "extra-delivery-phase", "claim-twice",
])
def test_failed_and_unverified_states_need_the_complete_ordered_trace(which, kind):
    trace = real_trace(which)
    assert gateway_delivery_state(trace)["state"] == ("attempted-unverified" if which == "unverified"
                                                      else "provider-call-failed")
    change = {
        "consumption-missing": lambda t: drop(t, "receipt-consumed"),
        "consumed-twice": lambda t: t.insert(0, copy.deepcopy(next(e for e in t if e["event"] == "receipt-consumed"))),
        "consumed-again-at-end": lambda t: t.append(copy.deepcopy(next(e for e in t if e["event"] == "receipt-consumed"))),
        "end-before-start": lambda t: swap(t, "model-call-started", end_event(which)),
        "call-completed-before-consumption": lambda t: swap(t, "receipt-consumed", "model-call-started"),
        "extra-delivery-phase": lambda t: t.append(
            {"event": "model-call-failed", "reason": "provider-call-failed"} if which == "unverified"
            else {"event": "provider-guidance-unverified", "reason": "x-y"}),
        "claim-twice": lambda t: t.insert(0, copy.deepcopy(next(e for e in t if e["event"] == "advisory-guidance-composed"))),
    }[kind]
    assert gateway_delivery_state(mutated(trace, change)) == {"state": "invalid-trace"}


def test_two_composition_claims_alone_are_invalid_not_a_dispatch_gap():
    claim = next(e for e in trace_of(received()) if e["event"] == "advisory-guidance-composed")
    assert gateway_delivery_state([claim]) == {"state": "not-dispatched"}
    assert gateway_delivery_state([claim, copy.deepcopy(claim)]) == {"state": "invalid-trace"}


@pytest.mark.parametrize("reason,expected", [
    ("a", "a"), ("a" * 64, "a" * 64), ("a" * 65, "redacted"), ("Provider-missing", "redacted"),
    ("1abc", "redacted"), ("", "redacted"), ("with space", "redacted"), (None, "redacted"), (7, "redacted"),
])
def test_unverified_reason_is_a_short_lowercase_code_or_redacted(reason, expected):
    trace = real_trace("unverified")
    changed = mutated(trace, lambda t: next(e for e in t if e["event"] == "provider-guidance-unverified").update(
        reason=reason))
    assert gateway_delivery_state(changed) == {"state": "attempted-unverified", "reason": expected}


def test_a_string_subclass_cannot_smuggle_a_reason():
    class Reason(str):
        pass
    trace = real_trace("unverified")
    changed = mutated(trace, lambda t: next(e for e in t if e["event"] == "provider-guidance-unverified").update(
        reason=Reason("provider-request-id-missing")))
    # deepcopy keeps the subclass; only an exact str is echoed
    assert gateway_delivery_state(changed)["reason"] == "redacted"
