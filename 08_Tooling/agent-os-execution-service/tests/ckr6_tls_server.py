"""Test-only loopback TLS servers for CKR6 production tests.

Real sockets and real TLS against 127.0.0.1 with a TEST-ONLY certificate, so the
production HTTP client is exercised end to end without touching any remote
service. Nothing here is importable from production code.
"""
from __future__ import annotations

import http.server
import json
import ssl
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

TLS_DIR = Path(__file__).with_name("fixtures") / "ckr6_tls"
CA_FILE = str(TLS_DIR / "test-only-localhost.crt")
KEY_FILE = str(TLS_DIR / "test-only-localhost.key")

# handler(method, path, headers(lower-cased dict), body bytes) -> (status, headers dict, body bytes)
Route = Callable[[str, str, dict, bytes], tuple[int, dict, bytes]]


def json_response(status: int, payload: object, headers: dict | None = None) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json", **(headers or {})}, json.dumps(payload).encode()


@contextmanager
def tls_server(route: Route) -> Iterator[str]:
    """Yield ``https://127.0.0.1:<port>`` served by ``route`` until the block exits."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, headers, data = route(self.command, self.path,
                                          {k.lower(): v for k, v in self.headers.items()}, body)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _serve

        def log_message(self, *_args) -> None:  # keep test output clean
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(CA_FILE, KEY_FILE)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
