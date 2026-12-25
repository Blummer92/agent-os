"""Bounded HTTPS client: real loopback TLS, no redirects, no proxies, finite errors."""
from __future__ import annotations

import time

import pytest

from agent_os_execution_service.ckr6_production.http import HttpTransportError, UrllibHttpClient

from ckr6_tls_server import CA_FILE, json_response, tls_server


def client(**kw):
    return UrllibHttpClient(timeout=kw.pop("timeout", 5), max_response_bytes=kw.pop("max_bytes", 1024),
                            ca_file=CA_FILE, **kw)


def test_success_and_non_2xx_are_returned_with_bounded_bodies():
    def route(method, path, headers, body):
        return json_response(200 if path == "/ok" else 503, {"path": path, "auth": headers.get("authorization")})
    with tls_server(route) as base:
        ok = client().request("GET", base + "/ok", headers={"Authorization": "Bearer t"})
        bad = client().request("GET", base + "/down", headers={})
    assert ok.status == 200 and b'"auth": "Bearer t"' in ok.body
    assert bad.status == 503


def test_redirects_are_never_followed():
    seen = []

    def route(method, path, headers, body):
        seen.append(path)
        return 302, {"Location": "/elsewhere"}, b""
    with tls_server(route) as base:
        response = client().request("GET", base + "/start", headers={"Authorization": "Bearer t"})
    assert response.status == 302 and seen == ["/start"]


@pytest.mark.parametrize("status", [200, 500])
def test_oversized_bodies_fail_closed(status):
    with tls_server(lambda *a: (status, {}, b"x" * 5000)) as base:
        with pytest.raises(HttpTransportError, match="http-response-too-large"):
            client(max_bytes=1000).request("GET", base + "/", headers={})


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/x", "ftp://x/y", "https://user:pw@127.0.0.1/x", "https:///x"])
def test_only_credential_free_https_urls_are_allowed(url):
    with pytest.raises(HttpTransportError, match="http-url-not-allowed"):
        client().request("GET", url, headers={})


def test_untrusted_certificate_and_timeouts_are_finite_failures():
    with tls_server(lambda *a: json_response(200, {})) as base:
        with pytest.raises(HttpTransportError, match="http-transport-failed"):
            UrllibHttpClient(timeout=5, max_response_bytes=100).request("GET", base + "/", headers={})

    def slow(*_a):
        time.sleep(1.5)
        return json_response(200, {})
    with tls_server(slow) as base:
        with pytest.raises(HttpTransportError, match="http-timeout|http-transport-failed"):
            client(timeout=0.5).request("GET", base + "/", headers={})


def test_methods_and_construction_are_bounded():
    with pytest.raises(HttpTransportError, match="http-method-not-allowed"):
        client().request("DELETE", "https://127.0.0.1/x", headers={})
    for kwargs in ({"timeout": 0, "max_response_bytes": 1}, {"timeout": 121, "max_response_bytes": 1},
                   {"timeout": 1, "max_response_bytes": 0}, {"timeout": 1, "max_response_bytes": 10**9}):
        with pytest.raises(ValueError):
            UrllibHttpClient(**kwargs)


def test_environment_proxies_are_ignored(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")  # would swallow the request if honoured
    with tls_server(lambda *a: json_response(200, {"direct": True})) as base:
        assert client().request("GET", base + "/", headers={}).status == 200
