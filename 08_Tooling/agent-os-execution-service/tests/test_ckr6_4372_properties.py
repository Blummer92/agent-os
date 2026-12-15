"""PR #4372 bounded property tests for evidence classification.

All inputs are synthetic and offline. A property pass is not evidence that a
real provider received a CKR6 lesson or that a coding agent applied it.
"""
from __future__ import annotations

import copy

import pytest

# Hypothesis is an optional, qualification-only test dependency in this repo.
# The canonical aggregate does not install it. The exact-head hosted property
# job does install it and executes all tests in this file.
pytest.importorskip(
    "hypothesis",
    reason="Hypothesis is qualification-only and is exercised by CKR6's hosted property QA job",
)

from hypothesis import given, settings, strategies as st

from agent_os_execution_service.ckr6_application_observation import _receipt_bodies
from agent_os_execution_service.ckr6_application_review import (
    gateway_delivery_inputs, gateway_delivery_state,
)
from test_ckr6_application_observation import receipt
from test_ckr6_gateway_delivery_state import received, trace_of


@pytest.fixture(scope="module")
def valid_delivery_trace():
    # Real ModelGateway with a local receipt provider, never a live endpoint.
    trace = trace_of(received())
    assert gateway_delivery_inputs(trace)
    return trace


@settings(max_examples=48, deadline=None)
@given(conflicts=st.lists(st.sampled_from([
    "provider-guidance-unverified", "model-call-failed", "boundary-stopped",
]), min_size=1, max_size=6))
def test_no_valid_provider_receipt_if_a_contradictory_event_appears(valid_delivery_trace, conflicts):
    trace = copy.deepcopy(valid_delivery_trace)
    trace.extend({"event": kind, "reason": "provider-call-failed"} for kind in conflicts)
    assert gateway_delivery_inputs(trace) == {}
    assert gateway_delivery_state(trace) == {"state": "invalid-trace"}


@settings(max_examples=48, deadline=None)
@given(events=st.lists(st.sampled_from([
    "model-call-started", "model-call-completed", "receipt-consumed",
    "provider-guidance-unverified", "provider-guidance-received",
    "model-call-failed", "audit-observed",
]), max_size=8))
def test_missing_composition_can_never_prove_receipt(valid_delivery_trace, events):
    trace = [copy.deepcopy(e) for e in valid_delivery_trace
             if e["event"] != "advisory-guidance-composed"]
    trace += [{"event": event} for event in events]
    assert gateway_delivery_inputs(trace) == {}
    assert gateway_delivery_state(trace)["state"] != "provider-received"


@settings(max_examples=48, deadline=None)
@given(order=st.booleans(), first_duplicates=st.integers(min_value=1, max_value=5),
       second_duplicates=st.integers(min_value=1, max_value=5))
def test_conflicting_owner_receipts_remain_unbindable_regardless_of_order(
        order, first_duplicates, second_duplicates):
    left = receipt(5000)
    right = receipt(5001, disposition="applied", reason_code="guided-decision")
    comments = [left] * first_duplicates + [right] * second_duplicates
    if order:
        comments.reverse()
    # Identical copies collapse. Distinct trusted claims never get picked.
    assert _receipt_bodies(comments) == {"LL-87": None}


@settings(max_examples=64, deadline=None)
@given(irrelevant=st.lists(st.one_of(st.none(), st.booleans(),
                                    st.integers(), st.text(max_size=80)),
                                 max_size=12))
def test_untrusted_garbage_never_becomes_a_trusted_owner_receipt(irrelevant):
    comments = [
        {"id": i + 1, "body": body,
         "user": {"login": "untrusted-contributor", "id": 123, "type": "User"},
         "created_at": "2026-11-11T10:05:00Z",
         "updated_at": "2026-11-11T10:05:00Z"}
        for i, body in enumerate(irrelevant)
    ]
    assert _receipt_bodies(comments) == {}
