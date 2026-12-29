"""Production provider backend over REAL loopback TLS (test-only certificate; no remote calls)."""
from __future__ import annotations

import json
import threading
import time
from urllib.parse import urlsplit

import pytest

from ckr6_tls_server import CA_FILE, json_response, tls_server
from ckr_v2_fixtures import guidance_gateway, issue_start, lesson, selected_reader
from agent_os_execution_service.ckr6_model_gateway.provider import (
    ANTHROPIC_VERSION, HttpProviderBackend, ProviderError,
)

CREDENTIAL = "sk-test-NOT-A-REAL-CREDENTIAL-7f3a"
FINITE = {"provider-timeout", "provider-transport-failed", "provider-response-too-large",
          "provider-response-invalid", "stream-truncated", "provider-stream-unsupported",
          "provider-refused", "provider-output-truncated", "provider-request-invalid"}


class Recorder:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, method, path, headers, body):
        with self.lock:
            self.calls.append((method, path, headers, body))
        return self.reply(method, path, headers, body)


def backend_for(base, **kw):
    parts = urlsplit(base)
    kw.setdefault("ca_file", CA_FILE)
    return HttpProviderBackend(parts.hostname, parts.port, CREDENTIAL, **kw)


def anthropic_message(text="hello", stop="end_turn", extra_blocks=()):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [*extra_blocks, {"type": "text", "text": text}], "stop_reason": stop,
            "usage": {"input_tokens": 1, "output_tokens": 1}}


def assert_finite(exc: ProviderError):
    reason = exc.reason
    assert reason in FINITE or (reason.startswith("provider-status-") and len(reason) == len("provider-status-000")
                                and reason[-3:].isdigit()), reason
    assert CREDENTIAL not in str(exc) and CREDENTIAL not in repr(exc)
    assert exc.__cause__ is None and (exc.__context__ is None or exc.__suppress_context__ is True)


# ------------------------------------------------------------------ construction
@pytest.mark.parametrize("host", ["10.0.0.5", "provider.example.com", "api.anthropic.com", "127.0.0.2"])
def test_plain_http_is_refused_for_non_loopback_hosts(host):
    with pytest.raises(ValueError, match="loopback"):
        HttpProviderBackend(host, 80, CREDENTIAL, scheme="http")


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_plain_http_is_allowed_only_for_a_loopback_sidecar(host):
    HttpProviderBackend(host, 8080, CREDENTIAL, scheme="http")


@pytest.mark.parametrize("credential", ["", "a\r\nX-Injected: 1", "a\nb", "a\rb", "a\0b", None, 5])
def test_credential_must_be_a_single_header_safe_line(credential):
    with pytest.raises(ValueError):
        HttpProviderBackend("127.0.0.1", 1, credential)


@pytest.mark.parametrize("kw", [
    {"timeout": 0}, {"timeout": 121}, {"timeout": "5"}, {"max_response_bytes": 0},
    {"max_response_bytes": 16 * 1024 * 1024 + 1}, {"max_response_bytes": True}, {"scheme": "ftp"},
    {"wire": "openai"}, {"wire": "anthropic-messages"}, {"wire": "anthropic-messages", "model": " "},
    {"wire": "anthropic-messages", "model": "m\r\nx"}, {"max_tokens": 0}, {"max_tokens": 128_001},
    {"base_path": "relative"}, {"base_path": "/a/../b?x"}, {"ca_file": ""},
])
def test_invalid_configuration_is_refused_at_construction(kw):
    with pytest.raises(ValueError):
        HttpProviderBackend("127.0.0.1", 443, CREDENTIAL, **kw)


@pytest.mark.parametrize("host,port", [("", 1), ("bad host", 1), ("127.0.0.1", 0), ("127.0.0.1", 70000),
                                       ("127.0.0.1", True)])
def test_invalid_host_or_port_is_refused(host, port):
    with pytest.raises(ValueError):
        HttpProviderBackend(host, port, CREDENTIAL)


def test_repr_and_str_redact_the_credential():
    backend = HttpProviderBackend("127.0.0.1", 1, CREDENTIAL)
    assert CREDENTIAL not in repr(backend) and CREDENTIAL not in str(backend)
    assert "<redacted>" in repr(backend)


# --------------------------------------------------------------- agent-os-v1 wire
def test_agent_os_wire_success_over_verified_tls():
    rec = Recorder(lambda *_: json_response(200, {"text": "out"}))
    with tls_server(rec) as base:
        assert backend_for(base).complete("prompt-x") == "out"
    (method, path, headers, body), = rec.calls
    assert (method, path) == ("POST", "/v1/complete")
    assert headers["authorization"] == "Bearer " + CREDENTIAL
    assert json.loads(body) == {"prompt": "prompt-x"}


def test_agent_os_stream_over_tls_and_truncation_is_detected():
    lines = b'{"chunk":"a"}\n{"chunk":"b"}\n{"done":true}\n'
    with tls_server(lambda *_: (200, {}, lines)) as base:
        assert list(backend_for(base).stream("p")) == ["a", "b"]
    with tls_server(lambda *_: (200, {}, b'{"chunk":"a"}\n')) as base:
        with pytest.raises(ProviderError) as exc:
            list(backend_for(base).stream("p"))
    assert exc.value.reason == "stream-truncated"


def test_stream_line_and_total_bounds():
    huge_line = b'{"chunk":"' + b"x" * (70 * 1024) + b'"}\n'
    with tls_server(lambda *_: (200, {}, huge_line)) as base:
        with pytest.raises(ProviderError) as exc:
            list(backend_for(base).stream("p"))
    assert exc.value.reason == "provider-response-too-large"
    many = b'{"chunk":"yyyyyyyyyy"}\n' * 200 + b'{"done":true}\n'
    with tls_server(lambda *_: (200, {}, many)) as base:
        with pytest.raises(ProviderError) as exc:
            list(backend_for(base, max_response_bytes=1024).stream("p"))
    assert exc.value.reason == "provider-response-too-large"


def test_stream_is_lazy_so_failures_surface_inside_the_gateway_stream_guard():
    rec = Recorder(lambda *_: json_response(500, {}))
    with tls_server(rec) as base:
        it = backend_for(base).stream("p")
        assert rec.calls == []  # nothing sent until the first next()
        with pytest.raises(ProviderError) as exc:
            next(it)
    assert exc.value.reason == "provider-status-500"


# ------------------------------------------------------------- anthropic wire
def test_anthropic_messages_wire_shape_and_headers():
    rec = Recorder(lambda *_: json_response(200, anthropic_message(
        "answer", extra_blocks=({"type": "thinking", "thinking": "", "signature": "s"},))))
    with tls_server(rec) as base:
        backend = backend_for(base, wire="anthropic-messages", model="claude-opus-5-5", max_tokens=16000)
        assert backend.complete("hi") == "answer"  # thinking blocks are never forwarded
    (method, path, headers, body), = rec.calls
    assert (method, path) == ("POST", "/v1/messages")
    assert headers["x-api-key"] == CREDENTIAL and headers["anthropic-version"] == ANTHROPIC_VERSION
    assert "authorization" not in headers
    assert json.loads(body) == {"model": "claude-opus-5-5", "max_tokens": 16000,
                                "messages": [{"role": "user", "content": "hi"}]}


def test_anthropic_base_path_is_prefixed():
    rec = Recorder(lambda *_: json_response(200, anthropic_message()))
    with tls_server(rec) as base:
        backend_for(base, wire="anthropic-messages", model="m", base_path="/proxy/anthropic").complete("p")
    assert rec.calls[0][1] == "/proxy/anthropic/v1/messages"


@pytest.mark.parametrize("payload,reason", [
    (anthropic_message(stop="refusal"), "provider-refused"),
    (anthropic_message(stop="max_tokens"), "provider-output-truncated"),
    (anthropic_message(stop="tool_use"), "provider-response-invalid"),
    ({**anthropic_message(), "type": "error"}, "provider-response-invalid"),
    ({**anthropic_message(), "content": [{"type": "thinking", "thinking": ""}]}, "provider-response-invalid"),
    ({**anthropic_message(), "content": [{"type": "text", "text": 3}]}, "provider-response-invalid"),
    ({**anthropic_message(), "content": "text"}, "provider-response-invalid"),
    ([1, 2], "provider-response-invalid"),
])
def test_anthropic_response_shape_is_validated(payload, reason):
    with tls_server(lambda *_: json_response(200, payload)) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base, wire="anthropic-messages", model="m").complete("p")
    assert exc.value.reason == reason
    assert_finite(exc.value)


def test_anthropic_stream_is_unsupported():
    backend = HttpProviderBackend("127.0.0.1", 1, CREDENTIAL, wire="anthropic-messages", model="m")
    with pytest.raises(ProviderError) as exc:
        next(backend.stream("p"))
    assert exc.value.reason == "provider-stream-unsupported"


# --------------------------------------------------------------- failure modes
@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 502, 503, 529])
@pytest.mark.parametrize("wire", ["agent-os-v1", "anthropic-messages"])
def test_http_status_maps_to_a_finite_code_with_exactly_one_request(status, wire):
    secret_body = {"error": {"message": "server detail " + CREDENTIAL}}
    rec = Recorder(lambda *_: json_response(status, secret_body))
    with tls_server(rec) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base, wire=wire, model="m").complete("p")
    assert exc.value.reason == f"provider-status-{status}"
    assert "server detail" not in str(exc.value)
    assert_finite(exc.value)
    assert len(rec.calls) == 1  # never retried, even on 429/5xx


def test_oversized_body_is_a_bounded_failure():
    rec = Recorder(lambda *_: (200, {}, b'{"text":"' + b"z" * 5000 + b'"}'))
    with tls_server(rec) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base, max_response_bytes=1024).complete("p")
    assert exc.value.reason == "provider-response-too-large" and len(rec.calls) == 1


@pytest.mark.parametrize("body", [b"not json", b'{"text": 5}', b"[]", b"\xff\xfe"])
def test_invalid_json_is_refused(body):
    with tls_server(lambda *_: (200, {}, body)) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base).complete("p")
    assert exc.value.reason == "provider-response-invalid"
    assert_finite(exc.value)


def test_timeout_is_a_finite_failure_with_one_request():
    def slow(*_):
        time.sleep(1.5)
        return json_response(200, {"text": "late"})
    rec = Recorder(slow)
    with tls_server(rec) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base, timeout=0.3).complete("p")
    assert exc.value.reason == "provider-timeout" and len(rec.calls) == 1
    assert_finite(exc.value)


def test_untrusted_certificate_is_refused_and_the_credential_is_never_sent():
    rec = Recorder(lambda *_: json_response(200, {"text": "x"}))
    with tls_server(rec) as base:
        parts = urlsplit(base)
        backend = HttpProviderBackend(parts.hostname, parts.port, CREDENTIAL)  # system trust store only
        with pytest.raises(ProviderError) as exc:
            backend.complete("p")
    assert exc.value.reason == "provider-transport-failed" and rec.calls == []
    assert_finite(exc.value)


def test_connection_refused_is_finite():
    with tls_server(lambda *_: json_response(200, {})) as base:
        port = urlsplit(base).port
    with pytest.raises(ProviderError) as exc:
        HttpProviderBackend("127.0.0.1", port, CREDENTIAL, ca_file=CA_FILE).complete("p")
    assert exc.value.reason == "provider-transport-failed"
    assert_finite(exc.value)


def test_non_string_prompt_is_refused_without_a_request():
    rec = Recorder(lambda *_: json_response(200, {"text": "x"}))
    with tls_server(rec) as base:
        with pytest.raises(ProviderError) as exc:
            backend_for(base).complete(b"bytes")  # type: ignore[arg-type]
    assert exc.value.reason == "provider-request-invalid" and rec.calls == []


# ------------------------------------------------- credential hygiene end to end
def test_credential_never_appears_in_errors_repr_or_gateway_trace():
    good = lesson()
    rec = Recorder(lambda *_: json_response(503, {"detail": CREDENTIAL}))
    with tls_server(rec) as base:
        backend = backend_for(base, wire="anthropic-messages", model="m")
        gateway, _, github = guidance_gateway([good], fetch=selected_reader([good]))
        gateway._backend = backend  # the trusted process swaps in the real backend
        out = gateway.invoke(issue_start())
    assert out.admitted is True and out.reason == "admitted-model-failed"
    assert gateway.stats.backend_calls == 1 and len(rec.calls) == 1
    blob = json.dumps(gateway.trace_log, default=str) + repr(out) + repr(backend)
    assert CREDENTIAL not in blob
