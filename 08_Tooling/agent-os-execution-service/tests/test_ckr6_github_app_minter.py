"""Adversarial tests for the GitHub App token minter (F-01 slice 2).

Synthetic and offline: a throwaway RSA key is generated in-test (never
embedded), the HTTP exchange is a fake, and signature correctness is
verified mathematically (and, when available, against ``cryptography``).
These prove minting/refusal logic, never hosted App behavior -- the Apps
do not exist yet.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import random

import pytest

from agent_os_execution_service.ckr6_production.github_app_minter import (
    CAPABILITY_QA_APPROVER, CAPABILITY_QA_STATUS, AppTokenError,
    GitHubAppConfig, GitHubAppTokenMinter,
)
from agent_os_execution_service.ckr6_production.http import HttpResponse

# ---------------------------------------------------------- synthetic RSA key

def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    for small in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % small == 0:
            return n == small
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2
        r += 1
    for base in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        x = pow(base, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(rng: random.Random, bits: int) -> int:
    while True:
        candidate = rng.getrandbits(bits) | (0b11 << (bits - 2)) | 1
        if _is_prime(candidate):
            return candidate


def _der_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_length(len(content)) + content


def _der_int(value: int) -> bytes:
    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _der(0x02, raw)


@pytest.fixture(scope="module")
def rsa_key():
    """(n, e, d, pkcs1_pem, pkcs8_pem) for a synthetic 1024-bit key."""
    rng = random.Random(20261220)
    p, q = _prime(rng, 512), _prime(rng, 512)
    n, phi, e = p * q, (p - 1) * (q - 1), 65537
    assert math.gcd(e, phi) == 1
    d = pow(e, -1, phi)
    pkcs1 = _der(0x30, b"".join(_der_int(v) for v in (
        0, n, e, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p))))
    algorithm = _der(0x30, _der(0x06, bytes.fromhex("2a864886f70d010101"))
                     + _der(0x05, b""))
    pkcs8 = _der(0x30, _der_int(0) + algorithm + _der(0x04, pkcs1))

    def pem(label: str, der: bytes) -> bytes:
        body = base64.encodebytes(der).decode()
        return f"-----BEGIN {label}-----\n{body}-----END {label}-----\n".encode()

    return n, e, d, pem("RSA PRIVATE KEY", pkcs1), pem("PRIVATE KEY", pkcs8)


class FakeHttp:
    def __init__(self, *, status=201, payload=None, error=None):
        self.status, self.payload, self.error = status, payload, error
        self.requests = []

    def request(self, method, url, *, headers, body=None):
        self.requests.append((method, url, dict(headers), body))
        if self.error is not None:
            raise self.error
        payload = self.payload if self.payload is not None else {
            "token": "ghs_synthetic-token",
            "expires_at": "2025-12-29T10:20:00Z",
            "permissions": {"statuses": "write", "metadata": "read"},
        }
        return HttpResponse(self.status, {}, json.dumps(payload).encode())


def config(capability=CAPABILITY_QA_STATUS, **overrides):
    fields = {"capability": capability, "app_id": 12345,
              "installation_id": 67890,
              "slug": "agent-os-independent-qa"
              if capability == CAPABILITY_QA_STATUS else "agent-os-qa-approver"}
    fields.update(overrides)
    return GitHubAppConfig(**fields)


def minter(rsa_key, http=None, *, capability=CAPABILITY_QA_STATUS,
           pem_index=4, clock=lambda: 1_767_000_000.0, **cfg):
    return GitHubAppTokenMinter(
        config(capability, **cfg), http=http or FakeHttp(),
        key_provider=lambda: rsa_key[pem_index], clock=clock)


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


# --------------------------------------------------------------------- JWT

@pytest.mark.parametrize("pem_index", [3, 4], ids=["pkcs1", "pkcs8"])
def test_jwt_shape_and_signature_verify(rsa_key, pem_index):
    n, e, _d, _p1, _p8 = rsa_key
    jwt = minter(rsa_key, pem_index=pem_index).build_jwt(now=1_767_000_000)
    header_b64, payload_b64, signature_b64 = jwt.split(".")
    header = json.loads(_b64url_decode(header_b64))
    payload = json.loads(_b64url_decode(payload_b64))
    assert header == {"alg": "RS256", "typ": "JWT"}, header
    assert payload["iss"] == "12345", payload
    assert payload["iat"] == 1_767_000_000 - 60, payload  # skew allowance
    assert 0 < payload["exp"] - 1_767_000_000 <= 600, payload
    # Verify RSASSA-PKCS1-v1_5 mathematically with the public exponent.
    signature = int.from_bytes(_b64url_decode(signature_b64), "big")
    encoded = pow(signature, e, n).to_bytes((n.bit_length() + 7) // 8, "big")
    digest = hashlib.sha256(f"{header_b64}.{payload_b64}".encode()).digest()
    assert encoded.endswith(digest), "signature does not cover the JWT digest"
    assert encoded[:2] == b"\x00\x01" and b"\x00" in encoded[2:], encoded[:8]


def test_jwt_signature_verifies_with_cryptography_when_available(rsa_key):
    crypto = pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    jwt = minter(rsa_key).build_jwt(now=1_767_000_000)
    header_b64, payload_b64, signature_b64 = jwt.split(".")
    key = serialization.load_pem_private_key(rsa_key[4], password=None)
    key.public_key().verify(
        _b64url_decode(signature_b64),
        f"{header_b64}.{payload_b64}".encode(),
        padding.PKCS1v15(), hashes.SHA256())  # raises on mismatch


# ------------------------------------------------------------------ exchange

def test_exchange_downscopes_and_caches(rsa_key):
    http = FakeHttp()
    now = [1_767_000_000.0]
    subject = minter(rsa_key, http, clock=lambda: now[0])
    assert subject.token() == "ghs_synthetic-token"
    assert subject.token(CAPABILITY_QA_STATUS) == "ghs_synthetic-token"
    assert len(http.requests) == 1, "second call must hit the cache"
    method, url, headers, body = http.requests[0]
    assert method == "POST" and url.endswith(
        "/app/installations/67890/access_tokens"), url
    assert headers["Authorization"].startswith("Bearer eyJ"), headers.keys()
    assert json.loads(body) == {"permissions": {"statuses": "write"}}, body
    # Past the expiry margin (expires 2026-12-20T22:00Z = 1767132000? use
    # the parsed expiry): advance beyond it and expect a re-mint.
    now[0] += 2 * 3600
    assert subject.token() == "ghs_synthetic-token"
    assert len(http.requests) == 2, "expired cache must re-mint"


def test_approver_minter_requests_pull_requests_only(rsa_key):
    http = FakeHttp(payload={
        "token": "ghs_approver", "expires_at": "2025-12-29T10:20:00Z",
        "permissions": {"pull_requests": "write", "metadata": "read"}})
    subject = minter(rsa_key, http, capability=CAPABILITY_QA_APPROVER)
    assert subject.token() == "ghs_approver"
    assert json.loads(http.requests[0][3]) == {
        "permissions": {"pull_requests": "write"}}


@pytest.mark.parametrize("status,code", [
    (401, "github-app-token-unauthorized"),
    (403, "github-app-token-unauthorized"),
    (404, "github-app-installation-not-found"),
    (500, "github-app-token-exchange-failed"),
])
def test_exchange_failures_are_finite_and_secret_free(rsa_key, status, code):
    http = FakeHttp(status=status, payload={"message": "detail with ghs_leak"})
    with pytest.raises(AppTokenError, match=code) as caught:
        minter(rsa_key, http).token()
    assert "ghs_leak" not in str(caught.value)
    assert "PRIVATE KEY" not in str(caught.value)


def test_wider_granted_permissions_refused(rsa_key):
    http = FakeHttp(payload={
        "token": "ghs_x", "expires_at": "2025-12-29T10:20:00Z",
        "permissions": {"statuses": "write", "contents": "write"}})
    with pytest.raises(AppTokenError, match="permissions-wider"):
        minter(rsa_key, http).token()


def test_narrower_granted_permissions_refused(rsa_key):
    http = FakeHttp(payload={
        "token": "ghs_x", "expires_at": "2025-12-29T10:20:00Z",
        "permissions": {"metadata": "read"}})
    with pytest.raises(AppTokenError, match="permissions-narrower"):
        minter(rsa_key, http).token()


def test_malformed_token_response_refused(rsa_key):
    for payload in ({"expires_at": "2025-12-29T10:20:00Z"},
                    {"token": "has space"}, {"token": ""}):
        with pytest.raises(AppTokenError, match="response-invalid"):
            minter(rsa_key, FakeHttp(payload=payload)).token()


# --------------------------------------------------------------- cross-use

def test_cross_capability_mint_refused(rsa_key):
    with pytest.raises(AppTokenError, match="capability-mismatch"):
        minter(rsa_key).token(CAPABILITY_QA_APPROVER)
    with pytest.raises(AppTokenError, match="capability-mismatch"):
        minter(rsa_key, capability=CAPABILITY_QA_APPROVER).token(
            CAPABILITY_QA_STATUS)


@pytest.mark.parametrize("capability,slug", [
    (CAPABILITY_QA_STATUS, "agent-os-qa-approver"),
    (CAPABILITY_QA_APPROVER, "agent-os-independent-qa"),
    (CAPABILITY_QA_STATUS, "some-other-app"),
])
def test_cross_use_slug_refused(capability, slug):
    with pytest.raises(AppTokenError, match="slug-capability-mismatch"):
        config(capability, slug=slug)


def test_suffix_slug_variant_allowed():
    assert config(slug="agent-os-independent-qa-zb").slug.endswith("-zb")


@pytest.mark.parametrize("overrides", [
    {"app_id": 0}, {"app_id": True}, {"installation_id": -1},
    {"slug": "Bad Slug"}, {"capability": "everything"},
])
def test_invalid_config_refused(overrides):
    with pytest.raises(AppTokenError):
        config(**overrides)


# --------------------------------------------------------------------- keys

@pytest.mark.parametrize("pem", [
    b"", b"not a key", b"-----BEGIN PRIVATE KEY-----\naGVsbG8=\n"
    b"-----END PRIVATE KEY-----\n",
    b"-----BEGIN EC PRIVATE KEY-----\naGVsbG8=\n-----END EC PRIVATE KEY-----\n",
])
def test_malformed_keys_refused_without_leakage(rsa_key, pem):
    subject = GitHubAppTokenMinter(
        config(), http=FakeHttp(), key_provider=lambda: pem)
    with pytest.raises(AppTokenError) as caught:
        subject.token()
    assert pem.decode(errors="ignore")[:20] not in str(caught.value) \
        or not pem.strip()


def test_key_provider_failure_is_finite(rsa_key):
    def boom():
        raise OSError("host path /secret/key.pem missing")
    subject = GitHubAppTokenMinter(config(), http=FakeHttp(), key_provider=boom)
    with pytest.raises(AppTokenError, match="key-unavailable") as caught:
        subject.token()
    assert "/secret/" not in str(caught.value)


def test_repr_carries_no_secret(rsa_key):
    text = repr(minter(rsa_key))
    assert "agent-os-independent-qa" in text
    assert "PRIVATE" not in text and "ghs_" not in text
