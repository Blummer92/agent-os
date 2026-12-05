"""Test-only loopback TLS servers for CKR6 production tests.

Real sockets and real TLS against 127.0.0.1 with a TEST-ONLY certificate, so the
production HTTP client is exercised end to end without touching any remote
service. Nothing here is importable from production code.
"""
from __future__ import annotations

import atexit
import http.server
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

_OPENSSL_CONFIG = """[req]
distinguished_name=dn
x509_extensions=ext
prompt=no
[dn]
CN=127.0.0.1
[ext]
subjectAltName=IP:127.0.0.1,DNS:localhost
basicConstraints=critical,CA:TRUE
keyUsage=critical,digitalSignature,keyCertSign,keyEncipherment
extendedKeyUsage=serverAuth
"""


def _generate_test_only_certificate() -> tuple[str, str]:
    """Create a throwaway self-signed loopback certificate per test process.

    No key material is ever committed: the repository is public and ``*.key``
    is ignored by policy. Requires the ``openssl`` CLI (present on CI runners).
    """
    if shutil.which("openssl") is None:
        import pytest
        pytest.skip("openssl CLI unavailable: loopback TLS fixtures cannot be generated", allow_module_level=True)
    directory = Path(tempfile.mkdtemp(prefix="ckr6-tls-"))
    atexit.register(shutil.rmtree, directory, True)
    config = directory / "san.cnf"
    config.write_text(_OPENSSL_CONFIG)
    cert, key = directory / "test-only-localhost.crt", directory / "test-only-localhost.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                    "-out", str(cert), "-days", "2", "-config", str(config)],
                   check=True, capture_output=True)
    os.chmod(key, 0o600)
    os.chmod(cert, 0o600)  # The trusted test CA must also be private under umask 000.
    return str(cert), str(key)


CA_FILE, KEY_FILE = _generate_test_only_certificate()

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
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(CA_FILE, KEY_FILE)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
