"""Bounded HTTPS client shared by the CKR6 production transports.

This is the single HTTP seam for production GitHub, Actions and provider I/O:

* HTTPS only, certificate verification always on (an optional CA bundle may
  pin a private trust root; verification is never disabled);
* no redirects are followed (a 3xx is returned to the caller, which decides);
* environment proxies are ignored, so a credential is never sent to a proxy;
* an explicit timeout on every request;
* at most ``max_response_bytes`` are read; a larger body is a bounded failure;
* failures carry only a finite ``reason_code``. Response bodies, header values
  and credentials are never placed in an exception message.

No request is ever retried here. Callers that must not repeat a write (comment
creation, provider dispatch) rely on this.
"""
from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Mapping, Protocol
from urllib.parse import urlsplit

MAX_TIMEOUT_SECONDS = 120.0
MAX_RESPONSE_BYTES_CEILING = 16 * 1024 * 1024


class HttpTransportError(RuntimeError):
    """Bounded transport failure. ``args[0]`` is a finite reason code only."""

    @property
    def reason_code(self) -> str:
        return str(self.args[0]) if self.args else "http-transport-failed"


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]  # lower-cased names
    body: bytes


class HttpClient(Protocol):
    def request(self, method: str, url: str, *, headers: Mapping[str, str],
                body: bytes | None = None) -> HttpResponse: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        return None  # surface the 3xx to the caller; never re-send credentials elsewhere


class UrllibHttpClient:
    """Production client. Construct once in the trusted process."""

    def __init__(self, *, timeout: float, max_response_bytes: int, ca_file: str | None = None) -> None:
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ValueError("http-timeout-invalid")
        if type(max_response_bytes) is not int or not 0 < max_response_bytes <= MAX_RESPONSE_BYTES_CEILING:
            raise ValueError("http-max-response-bytes-invalid")
        if ca_file is not None and (type(ca_file) is not str or not ca_file):
            raise ValueError("http-ca-file-invalid")
        context = ssl.create_default_context(cafile=ca_file)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        self._timeout = float(timeout)
        self._max = max_response_bytes
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
            _NoRedirect(),
        )

    def __repr__(self) -> str:
        return f"UrllibHttpClient(timeout={self._timeout!r}, max_response_bytes={self._max!r})"

    def request(self, method: str, url: str, *, headers: Mapping[str, str],
                body: bytes | None = None) -> HttpResponse:
        if method not in ("GET", "POST", "PUT"):
            raise HttpTransportError("http-method-not-allowed")
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise HttpTransportError("http-url-not-allowed")
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            response = self._opener.open(req, timeout=self._timeout)
        except urllib.error.HTTPError as exc:  # non-2xx: status is evidence, body is bounded and kept
            try:
                data = exc.read(self._max + 1) if exc.fp is not None else b""
            except Exception:  # noqa: BLE001
                data = b""
            finally:
                exc.close()
            if len(data) > self._max:
                raise HttpTransportError("http-response-too-large") from None
            return HttpResponse(exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, data)
        except TimeoutError:
            raise HttpTransportError("http-timeout") from None
        except Exception:  # noqa: BLE001 - URLError, TLS failure, reset: no detail leaves
            raise HttpTransportError("http-transport-failed") from None
        try:
            data = response.read(self._max + 1)
            status = response.status
            response_headers = {k.lower(): v for k, v in response.headers.items()}
        except TimeoutError:
            raise HttpTransportError("http-timeout") from None
        except Exception:  # noqa: BLE001
            raise HttpTransportError("http-transport-failed") from None
        finally:
            response.close()
        if len(data) > self._max:
            raise HttpTransportError("http-response-too-large")
        return HttpResponse(status, response_headers, data)
