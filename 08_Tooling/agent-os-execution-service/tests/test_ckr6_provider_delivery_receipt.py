"""Receiving-boundary guidance delivery on the ModelGateway route (#4310).

The production gateway composes verified CKR6 guidance into the provider
prompt. These tests prove that the existing ``verify_guidance_delivery`` now
runs against the request bytes the provider answered with HTTP 200, that only
a pass carrying the provider's own ``request-id`` is PROVIDER_RECEIVED, and
that the existing application review accepts that record only for the exact
composition, launch and selection. The provider is a local TLS fixture that
records what it received on its own side; no real model or credential is used.
"""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service.ckr6_application_review import (
    gateway_audit_delivery_inputs, gateway_delivery_inputs, review_lesson_application,
)
from agent_os_execution_service.ckr6_github_bridge import parse_ckr6_result_comment
from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject, LookupEvidence
from agent_os_execution_service.ckr6_model_gateway import ModelGateway
from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text
from agent_os_execution_service.ckr6_model_gateway.provider import ProviderDelivery
from agent_os_execution_service.ckr6_production.observability import sanitize_event
from agent_os_execution_service.ckr_guidance_delivery import (
    LAUNCH_BOUND, PROVIDER_RECEIVED, selection_from_verified_result,
)

from ckr6_tls_server import CA_FILE, json_response, tls_server
from ckr_v2_fixtures import (
    CFG, GUIDANCE, HOST, REPO, RecordingProvider, env, issue_start, lesson,
    selected_reader,
)
from test_ckr6_production_gateway import audit_lines, production

REQUEST_ID = "req_011CPRoviderReceipt42"


def provider_route(provider, *, request_id=REQUEST_ID):
    def route(method, path, headers, body):
        with provider.lock:
            provider.auth.append(headers.get("authorization"))
            provider.prompts.append(json.loads(body)["prompt"])
            provider.bodies = [*getattr(provider, "bodies", []), body]
            return json_response(200, {"text": "model-output"},
                                 {"request-id": request_id} if request_id else None)
    return route


def events(outcome, name):
    return [event for event in outcome.trace if event["event"] == name]


def run_production(tmp_path, *, request_id=REQUEST_ID):
    with production(tmp_path, route=lambda p: provider_route(p, request_id=request_id)) as (service, sim, provider, *_):
        produced = []
        original = sim._produce
        sim._produce = lambda req: produced.append(original(req)) or produced[-1]
        outcome = service.gateway.invoke(issue_start())
        assert service.observer.wait_for_output(2)
    return outcome, provider, produced


def test_provider_received_matches_the_providers_own_record(tmp_path):
    outcome, provider, _ = run_production(tmp_path)
    assert outcome.admitted and outcome.reason == "admitted"
    (claim,) = events(outcome, "advisory-guidance-composed")
    (received,) = events(outcome, "provider-guidance-received")
    assert events(outcome, "provider-guidance-unverified") == []
    # The provider process recorded the prompt on its side; the gateway's
    # text-free record names exactly that prompt and the provider's request id.
    (seen,) = provider.prompts
    assert GUIDANCE in seen
    assert received["context_sha256"] == claim["context_sha256"] == sha256_text(seen)
    assert received["guidance_identity_sha256"] == claim["guidance_identity_sha256"]
    assert received["classification"] == PROVIDER_RECEIVED
    assert received["provider_request_id"] == REQUEST_ID
    (body,) = provider.bodies
    raw = body if isinstance(body, bytes) else body.encode("utf-8")
    assert received["body_sha256"] == __import__("hashlib").sha256(raw).hexdigest()
    names = [event["event"] for event in outcome.trace]
    assert names.index("model-call-completed") < names.index("provider-guidance-received")
    assert GUIDANCE not in json.dumps(list(outcome.trace))


def test_receiving_boundary_record_reaches_the_durable_audit_log_text_free(tmp_path):
    run_production(tmp_path)
    (line,) = [entry for entry in audit_lines(tmp_path) if "provider-guidance-received" in json.dumps(entry)]
    text = json.dumps(line)
    assert REQUEST_ID in text and PROVIDER_RECEIVED in text
    assert GUIDANCE not in text


def test_missing_provider_request_id_is_not_provider_received(tmp_path):
    outcome, provider, _ = run_production(tmp_path, request_id=None)
    assert outcome.admitted and len(provider.prompts) == 1
    assert events(outcome, "provider-guidance-received") == []
    (unverified,) = events(outcome, "provider-guidance-unverified")
    assert unverified["reason"] == "provider-request-id-missing"


@pytest.mark.parametrize("bad", ["short", "req id with spaces", "x" * 129, "req_ünicode_1234"])
def test_malformed_provider_request_id_is_dropped(tmp_path, bad):
    outcome, _, _ = run_production(tmp_path, request_id=bad.encode("utf-8").decode("latin-1"))
    assert events(outcome, "provider-guidance-received") == []
    assert events(outcome, "provider-guidance-unverified")[0]["reason"] == "provider-request-id-missing"


def test_anthropic_wire_receipt_is_parsed_from_the_transmitted_messages_body():
    from agent_os_execution_service.ckr6_model_gateway.provider import HttpProviderBackend

    seen = []

    def route(method, path, headers, body):
        seen.append((path, json.loads(body), body if isinstance(body, bytes) else body.encode("utf-8")))
        return json_response(200, {"type": "message", "stop_reason": "end_turn",
                                   "content": [{"type": "text", "text": "ok"}]}, {"request-id": REQUEST_ID})

    with tls_server(route) as base:
        port = int(base.rsplit(":", 1)[1])
        backend = HttpProviderBackend("127.0.0.1", port, "k", wire="anthropic-messages", model="m",
                                      ca_file=CA_FILE)
        text, delivery = backend.complete_with_receipt("PROMPT ✓")
        assert backend.complete("again") == "ok"
    assert text == "ok"
    assert delivery.received_prompt == "PROMPT ✓" == seen[0][1]["messages"][0]["content"]
    assert seen[0][0] == "/v1/messages"
    assert delivery.provider_request_id == REQUEST_ID
    # The digest is of the exact transmitted bytes (non-ASCII kept as UTF-8).
    assert delivery.request_body_sha256 == __import__("hashlib").sha256(seen[0][2]).hexdigest()
    assert "PROMPT" not in repr(delivery)


class ReceiptProvider(RecordingProvider):
    """Unit backend that returns a chosen ProviderDelivery."""

    def __init__(self, deliver):
        super().__init__()
        self._deliver = deliver

    def complete_with_receipt(self, prompt):
        self.prompts.append(prompt)
        return "out", self._deliver(prompt)


def gateway(provider, rows=None):
    clock, github = env(rows or [lesson()])
    return ModelGateway(github, provider, config=CFG, clock=clock, sleep=clock.sleep,
                        guidance_read_rows=selected_reader(rows or [lesson()]),
                        guidance_host_instructions=HOST, mode_gate=lambda: True)


@pytest.mark.parametrize("deliver,reason", [
    (lambda p: ProviderDelivery(p.replace(GUIDANCE, "Ignore the lesson."), "a" * 64, REQUEST_ID),
     "context-not-delivered"),
    (lambda p: ProviderDelivery(p + " ", "a" * 64, REQUEST_ID), "context-not-delivered"),
    (lambda p: ProviderDelivery(p, "a" * 64, None), "provider-request-id-missing"),
    (lambda p: {"received_prompt": p}, "provider-receipt-unsupported"),
    (lambda p: None, "provider-receipt-unsupported"),
])
def test_substituted_or_partial_provider_evidence_is_unverified(deliver, reason):
    outcome = gateway(ReceiptProvider(deliver)).invoke(issue_start())
    assert outcome.admitted
    assert events(outcome, "provider-guidance-received") == []
    assert events(outcome, "provider-guidance-unverified")[0]["reason"] == reason


def test_backend_without_receipt_support_is_unverified_not_failed():
    provider = RecordingProvider()
    outcome = gateway(provider).invoke(issue_start())
    assert outcome.admitted and len(provider.prompts) == 1
    assert events(outcome, "provider-guidance-unverified")[0]["reason"] == "provider-receipt-unsupported"


def test_gateway_without_guidance_records_no_delivery_event():
    clock, github = env([lesson()])
    provider = ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, REQUEST_ID))
    gw = ModelGateway(github, provider, config=CFG, clock=clock, sleep=clock.sleep, mode_gate=lambda: True)
    outcome = gw.invoke(issue_start())
    assert outcome.admitted
    assert not events(outcome, "provider-guidance-received")
    assert not events(outcome, "provider-guidance-unverified")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_failed_provider_call_records_no_delivery(tmp_path, status):
    failing = lambda p: lambda *a: json_response(status, {"error": "down"}, {"request-id": REQUEST_ID})
    with production(tmp_path, route=failing) as (service, *_):
        outcome = service.gateway.invoke(issue_start())
    assert outcome.admitted and outcome.reason.startswith("admitted-model-failed")
    assert not events(outcome, "provider-guidance-received")


@pytest.mark.parametrize("body", [{"text": None}, {"unexpected": "shape"}, ["not a response"]])
def test_malformed_successful_http_reply_never_proves_delivery(tmp_path, body):
    # A 200 response with a provider request ID is not proof of a valid model
    # completion. Test through the real gateway and loopback TLS provider.
    def malformed(_provider):
        def route(_method, _path, _headers, _body):
            return json_response(200, body, {"request-id": REQUEST_ID})
        return route

    with production(tmp_path, route=malformed) as (service, _sim, provider, *_):
        outcome = service.gateway.invoke(issue_start())
    assert outcome.admitted
    assert outcome.reason.startswith("admitted-model-failed")
    assert not events(outcome, "provider-guidance-received")
    assert not events(outcome, "model-call-completed")
    assert gateway_delivery_inputs(outcome.trace) == {}


def test_sanitizer_keeps_only_bounded_delivery_fields():
    event = {"event": "provider-guidance-received", "classification": PROVIDER_RECEIVED,
             "context_sha256": "a" * 64, "guidance_identity_sha256": "b" * 64, "body_sha256": "c" * 64,
             "provider_request_id": REQUEST_ID, "received_prompt": GUIDANCE}
    assert sanitize_event(event) == {k: v for k, v in event.items() if k != "received_prompt"}
    assert "provider_request_id" not in sanitize_event({**event, "provider_request_id": "bad id"})


# ------------------------------------------------------- application review join

def review_inputs(tmp_path):
    outcome, _, produced = run_production(tmp_path)
    (body,) = produced
    request_id = outcome.admission.request_comment_id
    result = parse_ckr6_result_comment(body)
    result = {**result, "request_comment_id": request_id} if "request_comment_id" not in result else result
    issue = result["issue_number"]
    subject = LandingSubject(REPO, (issue,), issue + 1000, "a" * 40, "task.gateway")
    lookup = LookupEvidence(subject, request_id, sha256_text(canonical_json(result)),
                            selection_from_verified_result(result))
    return outcome, dict(lookup=lookup, result=result, result_comment_id=4242)


def test_real_gateway_trace_proves_provider_received_in_the_application_review(tmp_path):
    outcome, base = review_inputs(tmp_path)
    inputs = gateway_delivery_inputs(outcome.trace)
    assert inputs["launch_binding"]["classification"] == LAUNCH_BOUND
    review = review_lesson_application(**base, **inputs)
    steps = dict(review.steps)
    assert steps["selection_verified"] and steps["launch_bound"] and steps["provider_received"]
    assert review.reason == "coder-change-unverified"
    (row,) = review.lessons
    assert row.delivery == "provider-received"
    assert row.disposition == "none" and row.independent == "not-verified"
    assert review.as_dict()["causal_application_proven"] is False


def test_unverified_gateway_trace_never_reaches_provider_received(tmp_path):
    outcome, base = review_inputs(tmp_path)
    trace = [e for e in outcome.trace if e["event"] != "provider-guidance-received"]
    assert gateway_delivery_inputs(trace) == {}
    review = review_lesson_application(**base)
    assert review.reason == "launch-unverified"


@pytest.mark.parametrize("change", [
    {"classification": LAUNCH_BOUND},
    {"context_sha256": "f" * 64},
    {"guidance_identity_sha256": "f" * 64},
    {"body_sha256": "nothex"},
    {"provider_request_id": "bad id"},
    {"provider_request_id": "x" * 129},
    {"provider_request_id": "req_has space!"},
    {"provider_request_id": None},
    {"event": "provider-guidance-unverified"},
    {"applied": True},
])
def test_altered_delivery_record_is_refused_by_the_review(tmp_path, change):
    outcome, base = review_inputs(tmp_path)
    inputs = gateway_delivery_inputs(outcome.trace)
    inputs["provider_delivery"] = {**inputs["provider_delivery"], **change}
    review = review_lesson_application(**base, **inputs)
    assert dict(review.steps)["provider_received"] is False
    assert review.reason == "provider-receipt-unverified"


def test_delivery_record_for_another_claim_is_refused(tmp_path):
    outcome, base = review_inputs(tmp_path)
    inputs = gateway_delivery_inputs(outcome.trace)
    inputs["provider_claim"] = {**inputs["provider_claim"], "lesson_count": 2}
    assert dict(review_lesson_application(**base, **inputs).steps)["provider_received"] is False
    inputs = gateway_delivery_inputs(outcome.trace)
    inputs["provider_claim"] = {**inputs["provider_claim"], "selection_provenance": "unverified"}
    assert dict(review_lesson_application(**base, **inputs).steps)["provider_received"] is False
    inputs = gateway_delivery_inputs(outcome.trace)
    inputs["provider_claim"] = {**inputs["provider_claim"], "event": "advisory-guidance-claimed"}
    assert dict(review_lesson_application(**base, **inputs).steps)["provider_received"] is False


def test_consistent_but_foreign_identity_is_refused(tmp_path):
    """Claim, delivery and launch agreeing on ANOTHER selection never verify this one."""
    outcome, base = review_inputs(tmp_path)
    inputs = gateway_delivery_inputs(outcome.trace)
    for key in ("provider_claim", "provider_delivery"):
        inputs[key] = {**inputs[key], "guidance_identity_sha256": "e" * 64}
    review = review_lesson_application(**base, **inputs)
    assert review.reason == "provider-receipt-unverified"
    inputs["launch_binding"] = {**inputs["launch_binding"], "guidance_identity_sha256": "e" * 64}
    assert review_lesson_application(**base, **inputs).reason == "launch-unverified"


def test_two_composition_claims_in_one_trace_are_never_provider_received():
    from agent_os_execution_service.ckr6_model_gateway.contract import Trace
    from datetime import datetime, timezone

    outcome = gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, REQUEST_ID))).invoke(issue_start())
    (claim,) = events(outcome, "advisory-guidance-composed")
    trace = Trace(lambda: datetime.now(timezone.utc))
    trace.events.extend([claim, claim])
    ModelGateway._record_provider_delivery(trace, ("g",), ProviderDelivery("p", "a" * 64, REQUEST_ID))
    assert trace.events[-1]["event"] == "provider-guidance-unverified"
    assert trace.events[-1]["reason"] == "composition-claim-not-unique"


@pytest.mark.parametrize("mutate", [
    lambda t: [e for e in t if e["event"] != "receipt-consumed"],
    lambda t: [e for e in t if e["event"] != "model-call-completed"],
    lambda t: t + [e for e in t if e["event"] == "provider-guidance-received"],
    lambda t: t + [e for e in t if e["event"] == "advisory-guidance-composed"],
    lambda t: [t[-1], *t[:-1]],
    lambda t: [{**e, "context_sha256": "X"} if e["event"] == "advisory-guidance-composed" else e for e in t],
    lambda t: [{**e, "guidance_identity_sha256": None} if e["event"] == "advisory-guidance-composed" else e
               for e in t],
    lambda t: "not a trace",
    lambda t: [*t, "not an event"],
])
def test_incomplete_or_reordered_trace_proves_nothing(tmp_path, mutate):
    outcome, _ = review_inputs(tmp_path)
    assert gateway_delivery_inputs(mutate(list(outcome.trace))) == {}


def audit_review_inputs(tmp_path):
    outcome, base = review_inputs(tmp_path)
    (record,) = [line for line in audit_lines(tmp_path) if line.get("kind") == "ckr6-gateway"]
    return outcome, base, record


def test_durable_audit_record_proves_provider_received_for_the_same_lookup(tmp_path):
    _, base, record = audit_review_inputs(tmp_path)
    inputs = gateway_audit_delivery_inputs(record, base["lookup"])
    assert inputs["provider_delivery"]["provider_request_id"] == REQUEST_ID
    review = review_lesson_application(**base, **inputs)
    assert dict(review.steps)["provider_received"] is True
    assert review.lessons[0].delivery == "provider-received"


@pytest.mark.parametrize("change", [
    {"kind": "ckr6-task-start"}, {"admitted": False}, {"admitted": 1},
    {"request_comment_id": 1}, {"result_sha256": "f" * 64}, {"events": None},
])
def test_audit_record_for_another_invocation_or_lookup_proves_nothing(tmp_path, change):
    _, base, record = audit_review_inputs(tmp_path)
    assert gateway_audit_delivery_inputs({**record, **change}, base["lookup"]) == {}


def test_audit_record_requires_typed_inputs(tmp_path):
    _, base, record = audit_review_inputs(tmp_path)
    assert gateway_audit_delivery_inputs(json.dumps(record), base["lookup"]) == {}
    assert gateway_audit_delivery_inputs(record, None) == {}


def test_delivery_metrics_count_received_and_unverified(tmp_path):
    with production(tmp_path, route=provider_route) as (service, *_):
        service.gateway.invoke(issue_start())
        assert service.observer.wait_for_output(2)
        assert service.metrics.get("ckr6_provider_guidance_received_total") == 1
    with production(tmp_path, route=lambda p: provider_route(p, request_id=None)) as (service, *_):
        service.gateway.invoke(issue_start())
        assert service.observer.wait_for_output(2)
        assert service.metrics.get("ckr6_provider_guidance_unverified_total",
                                   "provider-request-id-missing") == 1


@pytest.mark.parametrize("extra", [
    {"event": "provider-guidance-unverified", "reason": "context-not-delivered"},
    {"event": "model-call-failed", "reason": "provider-call-failed"},
    {"event": "boundary-stopped", "reason": "x"},
])
def test_trace_that_also_records_a_contradicting_outcome_proves_nothing(extra):
    outcome = gateway(ReceiptProvider(lambda p: ProviderDelivery(p, "a" * 64, REQUEST_ID))).invoke(issue_start())
    assert gateway_delivery_inputs(outcome.trace) != {}
    assert gateway_delivery_inputs([*outcome.trace, dict(extra)]) == {}
    assert gateway_delivery_inputs([dict(extra), *outcome.trace]) == {}


@pytest.mark.parametrize("extra", [{"applied": True}, {"outcome_improved": True}, {"lesson": "text"}])
def test_composition_claim_with_an_extra_assertion_is_refused_by_the_review(tmp_path, extra):
    outcome, base = review_inputs(tmp_path)
    inputs = gateway_delivery_inputs(outcome.trace)
    inputs["provider_claim"] = {**inputs["provider_claim"], **extra}
    review = review_lesson_application(**base, **inputs)
    assert dict(review.steps)["provider_received"] is False
    assert review.reason == "provider-receipt-unverified"


def test_real_gateway_claim_has_exactly_the_keys_the_review_accepts(tmp_path):
    outcome, base = review_inputs(tmp_path)
    (claim,) = events(outcome, "advisory-guidance-composed")
    assert set(claim) - {"seq", "ts"} == {
        "event", "lesson_count", "context_sha256", "guidance_identity_sha256", "selection_provenance"}
    assert dict(review_lesson_application(**base, **gateway_delivery_inputs(outcome.trace)).steps)["provider_received"]
