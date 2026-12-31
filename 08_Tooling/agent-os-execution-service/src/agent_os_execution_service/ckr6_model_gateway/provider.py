"""Provider client held ONLY by the trusted gateway process.

The credential lives in this object's private state, is never put in an
environment variable, argv, trace, or repr, and is never handed to a worker.

Production rules enforced here:

* HTTPS with certificate verification always on (an optional CA bundle may pin
  a private trust root). Plain HTTP is accepted only for a loopback host, for a
  local credential sidecar; any other plain-HTTP target is refused at
  construction.
* An explicit timeout on every request and a bounded response size (also per
  stream line and per stream in total).
* Exactly one HTTP request per ``complete()``/``stream()`` call. Nothing here
  retries: the gateway's one-time receipt is the exactly-once authority.
* Every failure raises ``ProviderError`` whose only content is a finite reason
  code. Response bodies, header values, exception text and the credential are
  never placed in an error.

Wire formats:

* ``agent-os-v1``: ``{"prompt"} -> {"text"}`` at ``/v1/complete`` and NDJSON at
  ``/v1/stream`` (the gateway's internal provider protocol).
* ``openai-responses``: the OpenAI Responses API (``POST /v1/responses``,
  ``store=false``). Same one-request, bounded-read rules; streaming refused.
* ``anthropic-messages``: the Claude Messages API (``POST /v1/messages``). Raw
  HTTP is used deliberately instead of the SDK: the SDK retries 408/409/429/5xx
  by default and does not bound the response read, both of which this boundary
  forbids. Streaming is not offered on this wire (the guidance gateway refuses
  streams); ``stream()`` raises ``provider-stream-unsupported``.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import re
import socket
import ssl
from dataclasses import dataclass, field
from typing import Iterator

WIRES = frozenset({"agent-os-v1", "anthropic-messages", "openai-responses"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
ANTHROPIC_VERSION = "2023-06-01"
MAX_TIMEOUT_SECONDS = 120.0
MAX_RESPONSE_BYTES_CEILING = 16 * 1024 * 1024
MAX_STREAM_LINE_BYTES = 64 * 1024
_MAX_TOKENS_CEILING = 128_000
_BASE_PATH = re.compile(r"(/[A-Za-z0-9._~-]+)*")
_HOST = re.compile(r"[A-Za-z0-9.-]{1,253}|::1")
_OK_STOP_REASONS = frozenset({"end_turn", "stop_sequence"})
# The provider's own request identifier: the only provider-issued value kept.
PROVIDER_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")


@dataclass(frozen=True, slots=True)
class ProviderDelivery:
    """Request-bytes-sent + HTTP-acknowledgment evidence for ONE request.

    ``received_prompt`` is parsed back from the exact request bytes that were
    transmitted and answered with HTTP 200, not from the caller's prompt
    variable. It stays in memory for the gateway's immediate check and is
    never put in a repr, trace or audit record. ``provider_request_id`` is the
    provider's own ``request-id`` response header (None when absent or not a
    bounded identifier), which lets an owner correlate with provider records.
    """

    received_prompt: str = field(repr=False)
    request_body_sha256: str
    provider_request_id: str | None

    def __post_init__(self) -> None:
        # Evidence invariants at construction: a malformed receipt object
        # can never be presented as provider acknowledgment downstream.
        if (type(self.received_prompt) is not str
                or type(self.request_body_sha256) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", self.request_body_sha256)
                or (self.provider_request_id is not None
                    and (type(self.provider_request_id) is not str
                         or not PROVIDER_REQUEST_ID.fullmatch(
                             self.provider_request_id)))):
            raise ValueError("provider-delivery-invalid")


class ProviderError(RuntimeError):
    """Finite provider failure. ``args[0]`` is the only content: a reason code."""

    @property
    def reason(self) -> str:
        return str(self.args[0]) if self.args else "provider-transport-failed"


class HttpProviderBackend:
    def __init__(self, host: str, port: int, credential: str, *, timeout: float = 30.0,
                 scheme: str = "https", wire: str = "agent-os-v1", model: str | None = None,
                 max_tokens: int = 4096, max_response_bytes: int = 4 * 1024 * 1024,
                 ca_file: str | None = None, base_path: str = "",
                 ca_data: str | bytes | None = None) -> None:
        if (type(credential) is not str or not 1 <= len(credential) <= 512
                or any(not 33 <= ord(c) <= 126 for c in credential)):
            raise ValueError("provider credential is required and must be a single header-safe line")
        if type(host) is not str or not _HOST.fullmatch(host):
            raise ValueError("provider host is invalid")
        if type(port) is not int or isinstance(port, bool) or not 0 < port < 65536:
            raise ValueError("provider port is invalid")
        if scheme not in ("https", "http"):
            raise ValueError("provider scheme must be https")
        if scheme == "http" and host not in LOOPBACK_HOSTS:
            raise ValueError("plain http is allowed only for a loopback provider sidecar")
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ValueError("provider timeout is invalid")
        if (type(max_response_bytes) is not int or isinstance(max_response_bytes, bool)
                or not 0 < max_response_bytes <= MAX_RESPONSE_BYTES_CEILING):
            raise ValueError("provider max_response_bytes is invalid")
        if wire not in WIRES:
            raise ValueError("provider wire is invalid")
        if wire in ("anthropic-messages", "openai-responses") and (
                type(model) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", model)):
            raise ValueError(f"provider model is required for the {wire} wire")
        if type(max_tokens) is not int or isinstance(max_tokens, bool) or not 0 < max_tokens <= _MAX_TOKENS_CEILING:
            raise ValueError("provider max_tokens is invalid")
        if type(base_path) is not str or not _BASE_PATH.fullmatch(base_path):
            raise ValueError("provider base_path is invalid")
        if ca_file is not None and (type(ca_file) is not str or not ca_file):
            raise ValueError("provider ca_file is invalid")
        if ca_data is not None and (type(ca_data) not in (str, bytes) or not ca_data or ca_file is not None):
            raise ValueError("provider ca_data is invalid")
        self._host, self._port, self._credential, self._timeout = host, port, credential, float(timeout)
        self._scheme, self._wire, self._model, self._max_tokens = scheme, wire, model, max_tokens
        self._max = max_response_bytes
        self._base_path = base_path
        self._context: ssl.SSLContext | None = None
        if scheme == "https":
            context = ssl.create_default_context(cafile=ca_file, cadata=ca_data)
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            self._context = context

    def __repr__(self) -> str:  # never leak the credential through logs/tracebacks
        return (f"HttpProviderBackend(scheme={self._scheme!r}, host={self._host!r}, port={self._port!r}, "
                f"wire={self._wire!r}, credential=<redacted>)")

    __str__ = __repr__

    # ------------------------------------------------------------------ transport
    def _connection(self) -> http.client.HTTPConnection:
        if self._context is not None:
            return http.client.HTTPSConnection(self._host, self._port, timeout=self._timeout,
                                               context=self._context)
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _headers(self) -> dict[str, str]:
        if self._wire == "anthropic-messages":
            return {"x-api-key": self._credential, "anthropic-version": ANTHROPIC_VERSION,
                    "content-type": "application/json"}
        return {"Authorization": "Bearer " + self._credential, "Content-Type": "application/json"}

    def _post(self, path: str, payload: dict, *, sent: list[bytes] | None = None,
              ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        """Exactly one request. On any failure the connection is closed and a finite code raised.

        ``sent`` (when given) receives the exact body bytes handed to the connection."""
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError):
            raise ProviderError("provider-request-invalid") from None
        if sent is not None:
            sent.append(body)
        conn = self._connection()
        try:
            conn.request("POST", self._base_path + path, body=body, headers=self._headers())
            response = conn.getresponse()
        except (TimeoutError, socket.timeout):
            conn.close()
            raise ProviderError("provider-timeout") from None
        except Exception:  # noqa: BLE001 - TLS, refused, reset: no detail leaves this object
            conn.close()
            raise ProviderError("provider-transport-failed") from None
        if response.status != 200:
            status = response.status
            try:
                response.read(self._max + 1)  # drain bounded; content is never surfaced
            except Exception:  # noqa: BLE001
                pass
            conn.close()
            code = status if type(status) is int and 100 <= status <= 599 else 599
            raise ProviderError(f"provider-status-{code:03d}")
        return conn, response

    def _read_bounded(self, conn: http.client.HTTPConnection, response: http.client.HTTPResponse) -> bytes:
        try:
            data = response.read(self._max + 1)
        except (TimeoutError, socket.timeout):
            raise ProviderError("provider-timeout") from None
        except Exception:  # noqa: BLE001
            raise ProviderError("provider-transport-failed") from None
        finally:
            response.close()
            conn.close()
        if len(data) > self._max:
            raise ProviderError("provider-response-too-large")
        return data

    @staticmethod
    def _json(data: bytes) -> object:
        """Parse provider replies through the existing bounded CKR6 JSON contract.

        Reuse the private handoff's strict parser: duplicate keys, malformed
        Unicode, nonfinite numbers, overdeep content and oversized numeric
        literals are refused identically at both private-data boundaries.
        Keep provider-specific failure reasons and never surface input text.
        """
        from ..ckr6_private_github_handoff import strict_json_loads
        try:
            return strict_json_loads(data, max_bytes=MAX_RESPONSE_BYTES_CEILING)
        except ValueError:
            raise ProviderError("provider-response-invalid") from None

    # -------------------------------------------------------------------- calls
    def complete(self, prompt: str) -> str:
        return self.complete_with_receipt(prompt)[0]

    def complete_with_receipt(self, prompt: str) -> tuple[str, ProviderDelivery]:
        """One request; output plus bytes-sent/HTTP-ack evidence (not consumption proof)."""
        if type(prompt) is not str:
            raise ProviderError("provider-request-invalid")
        sent: list[bytes] = []
        if self._wire == "anthropic-messages":
            conn, response = self._post("/v1/messages", {
                "model": self._model, "max_tokens": self._max_tokens,
                "messages": [{"role": "user", "content": prompt}]}, sent=sent)
            request_id = self._request_id(response)
            text = self._anthropic_text(self._json(self._read_bounded(conn, response)))
        elif self._wire == "openai-responses":
            conn, response = self._post("/v1/responses", {
                "model": self._model, "input": prompt, "store": False,
                "max_output_tokens": self._max_tokens}, sent=sent)
            request_id = self._request_id(response)
            text = self._openai_text(self._json(self._read_bounded(conn, response)))
        else:
            conn, response = self._post("/v1/complete", {"prompt": prompt}, sent=sent)
            request_id = self._request_id(response)
            payload = self._json(self._read_bounded(conn, response))
            if not isinstance(payload, dict) or type(payload.get("text")) is not str:
                raise ProviderError("provider-response-invalid")
            text = payload["text"]
        return text, ProviderDelivery(
            self._sent_prompt(sent[0]), hashlib.sha256(sent[0]).hexdigest(), request_id)

    @staticmethod
    def _request_id(response: http.client.HTTPResponse) -> str | None:
        try:
            value = response.getheader("request-id")
        except Exception:  # noqa: BLE001 - a missing header is evidence absence, not a call failure
            return None
        return value if type(value) is str and PROVIDER_REQUEST_ID.fullmatch(value) else None

    def _sent_prompt(self, body: bytes) -> str:
        """The prompt as it exists in the transmitted bytes (independent of the caller's string)."""
        sent = self._json(body)
        if self._wire == "anthropic-messages":
            return sent["messages"][0]["content"]
        return sent["input"] if self._wire == "openai-responses" else sent["prompt"]

    @staticmethod
    def _anthropic_text(payload: object) -> str:
        if (not isinstance(payload, dict) or payload.get("type") != "message"
                or not isinstance(payload.get("content"), list)):
            raise ProviderError("provider-response-invalid")
        stop = payload.get("stop_reason")
        if stop == "refusal":
            raise ProviderError("provider-refused")
        if stop == "max_tokens":
            raise ProviderError("provider-output-truncated")
        if stop not in _OK_STOP_REASONS:
            raise ProviderError("provider-response-invalid")
        parts = []
        for block in payload["content"]:
            if not isinstance(block, dict) or type(block.get("type")) is not str:
                raise ProviderError("provider-response-invalid")
            if block["type"] == "text":
                if type(block.get("text")) is not str:
                    raise ProviderError("provider-response-invalid")
                parts.append(block["text"])
            # thinking / other non-text blocks are never forwarded
        if not parts:
            raise ProviderError("provider-response-invalid")
        return "".join(parts)

    @staticmethod
    def _openai_text(payload: object) -> str:
        if not isinstance(payload, dict) or payload.get("status") not in ("completed", None):
            raise ProviderError("provider-response-invalid")
        if type(payload.get("output_text")) is str and payload["output_text"]:
            return payload["output_text"]
        parts = []
        output = payload.get("output")
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                content = item.get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if (isinstance(block, dict) and block.get("type") == "output_text"
                            and type(block.get("text")) is str):
                        parts.append(block["text"])
        if not parts:
            raise ProviderError("provider-response-invalid")
        return "".join(parts)

    def stream(self, prompt: str) -> Iterator[str]:
        """Lazy: the single request is sent at the first ``next()``, inside the gateway's
        stream guard, so any failure surfaces there as a bounded stream abort."""
        if self._wire != "agent-os-v1":
            raise ProviderError("provider-stream-unsupported")
        if type(prompt) is not str:
            raise ProviderError("provider-request-invalid")
        conn, response = self._post("/v1/stream", {"prompt": prompt})
        yield from self._iter_stream(conn, response)

    def _iter_stream(self, conn: http.client.HTTPConnection, response: http.client.HTTPResponse) -> Iterator[str]:
        total = 0
        try:
            done = False
            while True:
                try:
                    raw = response.readline(MAX_STREAM_LINE_BYTES + 1)
                except (TimeoutError, socket.timeout):
                    raise ProviderError("provider-timeout") from None
                except ProviderError:
                    raise
                except Exception:  # noqa: BLE001
                    raise ProviderError("provider-transport-failed") from None
                if not raw:
                    break
                total += len(raw)
                if len(raw) > MAX_STREAM_LINE_BYTES or total > self._max:
                    raise ProviderError("provider-response-too-large")
                line = self._json(raw)
                if not isinstance(line, dict):
                    raise ProviderError("provider-response-invalid")
                if line.get("done") is True:
                    done = True
                    break
                if type(line.get("chunk")) is not str:
                    raise ProviderError("provider-response-invalid")
                yield line["chunk"]
            if not done:
                raise ProviderError("stream-truncated")
        finally:
            response.close()
            conn.close()
