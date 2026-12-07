"""Diagnostics never gate CKR6 decisions or wait for output sinks."""
import threading
from datetime import datetime, timedelta, timezone

import pytest

from agent_os_execution_service.ckr6_model_gateway import gateway
from agent_os_execution_service.ckr6_model_gateway.contract import (
    AdmissionProof, GatewayConfig, InvocationRequest, StopBoundary,
)
from agent_os_execution_service.ckr6_production.observability import AlertEvaluator, Ckr6Observer, Metrics

REPO = "Blummer92/agent-os"
NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


def request():
    return InvocationRequest("inv-a", "issue-start", REPO, 4197, "Check diagnostics", prompt="test prompt")


def gateway_for(observer, *, enforcing=True):
    class Backend:
        def complete(self, _prompt):
            return "done"

    return gateway.ModelGateway(None, Backend(), config=GatewayConfig((REPO,), "Blummer92"),
                                clock=lambda: NOW, sleep=lambda _: None,
                                observer=observer, mode_gate=lambda: enforcing)


def test_admitted_invocation_observes_monotonic_latency(monkeypatch):
    seen = []
    gw = gateway_for(lambda **kw: seen.append(kw))
    proof = AdmissionProof("id", "issue-start", REPO, 4197, None, 11, NOW.isoformat(),
                           "sufficient", "d" * 64, (), True, NOW.isoformat(),
                           (NOW + timedelta(minutes=1)).isoformat())
    monkeypatch.setattr(gw._admitter, "admit", lambda *args: (proof, {}))
    original = gw._trace

    def trace(*args):
        made = original(*args)
        made.started_ns = 1_000_000_000
        return made

    monkeypatch.setattr(gw, "_trace", trace)
    # raising=False lets the assertion, not missing instrumentation, detect the original behavior.
    monkeypatch.setattr(gateway, "monotonic_ns", lambda: 1_075_000_000, raising=False)
    out = gw.invoke(request())
    assert out.admitted and out.output == "done" and gw.stats.backend_calls == 1
    (record,) = seen
    assert record.get("latency_ms") == 75
    assert record["invocation_id"] == "inv-a"


@pytest.mark.parametrize("stream", [False, True])
def test_disabled_request_denies_once_and_keeps_correlation(stream):
    seen = []
    gw = gateway_for(lambda **kw: seen.append(kw), enforcing=False)
    if stream:
        with pytest.raises(StopBoundary, match="^ckr6-not-enforcing$"):
            next(gw.invoke_stream(request()))
    else:
        assert gw.invoke(request()).reason == "ckr6-not-enforcing"
    assert len(seen) == gw.stats.denied == 1
    assert seen[0]["invocation_id"] == "inv-a" and gw.stats.backend_calls == 0


def test_unsupported_guidance_stream_observes_terminal_denial(monkeypatch):
    seen = []
    gw = gateway_for(lambda **kw: seen.append(kw))
    monkeypatch.setattr(gw, "_guidance_read_rows", object())
    with pytest.raises(StopBoundary, match="^guidance-stream-not-enabled$"):
        next(gw.invoke_stream(request()))
    assert len(seen) == gw.stats.denied == 1
    assert seen[0]["reason"] == "guidance-stream-not-enabled" and gw.stats.backend_calls == 0


@pytest.mark.parametrize("operation", ["duplicate", "unknown-child"])
def test_denial_observer_does_not_inherit_gateway_lock(operation):
    acquire_results = []

    def probe():
        acquired = gw._lock.acquire(blocking=False)
        acquire_results.append(acquired)
        if acquired:
            gw._lock.release()

    def observe(**_):
        thread = threading.Thread(target=probe)
        thread.start()
        thread.join(2)

    gw = gateway_for(observe)
    if operation == "duplicate":
        assert gw._begin("inv-a", "same") is None
        assert gw._begin("inv-a", "same").reason == "invocation-in-flight"
    else:
        assert gw.session_child("missing").reason == "unknown-session"
    assert acquire_results == [True]


def test_blocked_sink_never_delays_outcome_and_backlog_stays_bounded():
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    logs = []
    drained = threading.Event()

    def sink(line):
        entered.set()
        assert release.wait(5)
        logs.append(line)
        if len(logs) == 65:
            drained.set()

    metrics = Metrics()
    observer = Ckr6Observer(metrics=metrics, audit=None, alerts=AlertEvaluator(), log=sink)
    gw = gateway_for(lambda **data: observer.gateway_outcome(entry="test", **data), enforcing=False)

    def deny():
        gw.invoke(request())
        returned.set()

    thread = threading.Thread(target=deny)
    thread.start()
    try:
        assert entered.wait(2)
        assert returned.wait(0.5), "gateway waited on the output sink"
        for _ in range(67):
            assert gw.invoke(request()).reason == "ckr6-not-enforcing"
        assert metrics.get("ckr6_gateway_denied_total", "ckr6-not-enforcing") == 68
        assert metrics.get("ckr6_observer_dropped_total") == 3
    finally:
        release.set()
        thread.join(3)
    assert drained.wait(3)
    assert len(logs) == 65
    assert all("inv-a" not in line and "test prompt" not in line for line in logs)
