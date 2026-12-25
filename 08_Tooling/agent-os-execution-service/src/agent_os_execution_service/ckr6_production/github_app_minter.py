"""Host-side GitHub App installation-token minter (F-01 slice 2).

One App, one capability (permission-creep rule, E1/D6): the QA status App
(``agent-os-independent-qa``, Commit statuses only) and the approver App
(``agent-os-qa-approver``, Pull requests only) get separate minter
instances, separate keys, and downscoped token requests. A minter refuses
a slug belonging to the other capability and refuses to mint for a
capability it was not configured for, so cross-use is a configuration
error, never a silent widening.

The Apps do not exist yet; this module is code-only preparation. Key
material is injected by the host (a provider callable returning PEM
bytes), is never logged, persisted, or placed in an exception, and the
minted token is cached in memory only until near expiry.

RS256 signing is stdlib-only (DER parsing of PKCS#1/PKCS#8 RSA keys plus
RSASSA-PKCS1-v1_5 with SHA-256): the execution service declares no crypto
dependency, and adding one for a single deterministic signature was not
justified. Signing happens host-locally on a short JWT; the construction
is the standard deterministic padding GitHub verifies.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import math
import re
import time

from .http import HttpClient

CAPABILITY_QA_STATUS = "qa-status"
CAPABILITY_QA_APPROVER = "qa-approver"

# capability -> (expected slug prefix, downscoped permissions)
_CAPABILITIES: dict[str, tuple[str, dict[str, str]]] = {
    CAPABILITY_QA_STATUS: ("agent-os-independent-qa", {"statuses": "write"}),
    CAPABILITY_QA_APPROVER: ("agent-os-qa-approver", {"pull_requests": "write"}),
}
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,99}\Z")
_API_BASE = "https://api.github.com"
_JWT_LIFETIME_SECONDS = 540  # GitHub allows at most 600
_CLOCK_SKEW_SECONDS = 60
_CACHE_MARGIN_SECONDS = 300
# GitHub installation tokens live ~1 hour; a response claiming much
# longer (or already-expired) is not trusted (QA P2-1 fail-open fix).
_MAX_TOKEN_LIFETIME_SECONDS = 3900
_PERMISSION_RANKS = {"read": 1, "write": 2, "admin": 3}
# DigestInfo prefix for SHA-256 (RFC 8017).
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
_RSA_ENCRYPTION_OID = bytes.fromhex("2a864886f70d010101")


class AppTokenError(RuntimeError):
    """Finite reason code only; never carries key, JWT, or token material."""


@dataclass(frozen=True)
class GitHubAppConfig:
    """One App's identity for one capability. Identifiers are not secrets."""

    capability: str
    app_id: int
    installation_id: int
    slug: str
    repository_id: int | None = None

    def __post_init__(self) -> None:
        if self.capability not in _CAPABILITIES:
            raise AppTokenError("github-app-capability-invalid")
        for value in (self.app_id, self.installation_id):
            if type(value) is not int or value <= 0:
                raise AppTokenError("github-app-identifier-invalid")
        if self.repository_id is not None and (
                type(self.repository_id) is not int or self.repository_id <= 0):
            raise AppTokenError("github-app-identifier-invalid")
        prefix, _ = _CAPABILITIES[self.capability]
        if (type(self.slug) is not str or _SLUG.fullmatch(self.slug) is None
                or self.slug.endswith("-") or "--" in self.slug):
            raise AppTokenError("github-app-slug-invalid")
        if self.slug != prefix and not self.slug.startswith(prefix + "-"):
            # Cross-use (approver slug on the status minter or vice versa)
            # or an unrelated App: refuse rather than mint under a
            # capability the identity was not created for. A hyphenated
            # suffix variant is allowed (name taken, E2); a bare prefix
            # extension (``...-qaevil``) is a different App (QA P2-2).
            # The slug is additionally verified against GitHub itself
            # (GET /app) before the first mint.
            raise AppTokenError("github-app-slug-capability-mismatch")


# --------------------------------------------------------------------------
# Minimal DER reader + RSA PKCS#1 v1.5 signing (stdlib only)
# --------------------------------------------------------------------------

def _read_der(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """(tag, content, next_offset) for one DER TLV; strict bounds."""
    if offset + 2 > len(data):
        raise AppTokenError("github-app-key-malformed")
    tag = data[offset]
    first = data[offset + 1]
    cursor = offset + 2
    if first & 0x80:
        count = first & 0x7F
        if count == 0 or count > 4 or cursor + count > len(data):
            raise AppTokenError("github-app-key-malformed")
        length = int.from_bytes(data[cursor:cursor + count], "big")
        cursor += count
        if length < 0x80:  # non-minimal long form
            raise AppTokenError("github-app-key-malformed")
    else:
        length = first
    if cursor + length > len(data):
        raise AppTokenError("github-app-key-malformed")
    return tag, data[cursor:cursor + length], cursor + length


def _der_items(content: bytes) -> list[tuple[int, bytes]]:
    items = []
    offset = 0
    while offset < len(content):
        item_tag, item, offset = _read_der(content, offset)
        items.append((item_tag, item))
    return items


def _der_sequence(data: bytes) -> list[tuple[int, bytes]]:
    tag, content, end = _read_der(data, 0)
    if tag != 0x30 or end != len(data):
        raise AppTokenError("github-app-key-malformed")
    return _der_items(content)


def _der_int(item: tuple[int, bytes]) -> int:
    tag, content = item
    if tag != 0x02 or not content or content[0] & 0x80:
        raise AppTokenError("github-app-key-malformed")
    return int.from_bytes(content, "big")


def _parse_rsa_private_key(pem: bytes) -> tuple[int, int, int]:
    """(modulus, public exponent, private exponent) from a PEM RSA key."""
    if type(pem) is not bytes or not pem.strip():
        raise AppTokenError("github-app-key-unavailable")
    try:
        text = pem.decode("ascii")
    except UnicodeDecodeError:
        raise AppTokenError("github-app-key-malformed") from None
    match = re.search(
        r"-----BEGIN (RSA PRIVATE KEY|PRIVATE KEY)-----(.+?)"
        r"-----END \1-----",
        text, re.DOTALL)
    if match is None:
        raise AppTokenError("github-app-key-malformed")
    try:
        der = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
    except Exception:
        raise AppTokenError("github-app-key-malformed") from None
    items = _der_sequence(der)
    if match.group(1) == "PRIVATE KEY":
        # PKCS#8: SEQUENCE { version, AlgorithmIdentifier, OCTET STRING }
        if len(items) != 3 or items[1][0] != 0x30 or items[2][0] != 0x04:
            raise AppTokenError("github-app-key-malformed")
        algorithm = _der_items(items[1][1])
        if not algorithm or algorithm[0] != (0x06, _RSA_ENCRYPTION_OID):
            raise AppTokenError("github-app-key-not-rsa")
        items = _der_sequence(items[2][1])
    # PKCS#1: SEQUENCE { version, n, e, d, ... }
    if len(items) < 4 or _der_int(items[0]) != 0:
        raise AppTokenError("github-app-key-malformed")
    modulus, exponent, private = (_der_int(items[1]), _der_int(items[2]),
                                  _der_int(items[3]))
    if (modulus.bit_length() < 1024 or modulus % 2 == 0
            or exponent < 3 or exponent % 2 == 0 or private <= 0):
        raise AppTokenError("github-app-key-weak-or-malformed")
    return modulus, exponent, private


def _sign_rs256(signing_input: bytes, modulus: int, private: int) -> bytes:
    digest = hashlib.sha256(signing_input).digest()
    tail = _SHA256_DIGEST_INFO + digest
    size = (modulus.bit_length() + 7) // 8
    if size < len(tail) + 11:
        raise AppTokenError("github-app-key-weak-or-malformed")
    encoded = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    signature = pow(int.from_bytes(encoded, "big"), private, modulus)
    return signature.to_bytes(size, "big")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


# --------------------------------------------------------------------------
# Minter
# --------------------------------------------------------------------------

class GitHubAppTokenMinter:
    """Mint (and briefly cache) one App's installation token.

    ``key_provider`` returns the PEM private key bytes; it is called only
    when a fresh JWT is needed. ``http`` is the bounded host HTTP client.
    ``clock`` returns epoch seconds (injected for tests).
    """

    def __init__(self, config: GitHubAppConfig, *, http: HttpClient,
                 key_provider: Callable[[], bytes],
                 clock: Callable[[], float] = time.time) -> None:
        if not callable(key_provider) or not callable(clock):
            raise AppTokenError("github-app-minter-unconfigured")
        self._config = config
        self._http = http
        self._key_provider = key_provider
        self._clock = clock
        self._cached: tuple[str, float] | None = None  # (token, expires_at)
        self._identity_verified = False

    def __repr__(self) -> str:
        return (f"GitHubAppTokenMinter(capability={self._config.capability!r}, "
                f"slug={self._config.slug!r})")

    @property
    def config(self) -> GitHubAppConfig:
        return self._config

    def _now(self, now: float | None = None) -> float:
        value = self._clock() if now is None else now
        if (type(value) not in (int, float) or not math.isfinite(value)
                or value <= 0):
            raise AppTokenError("github-app-clock-invalid")
        return float(value)

    def build_jwt(self, now: float | None = None) -> str:
        """Short-lived RS256 JWT: App ID issuer, skew allowance, ≤10 min."""
        issued = int(self._now(now))
        header = {"alg": "RS256", "typ": "JWT"}
        payload = {
            "iat": issued - _CLOCK_SKEW_SECONDS,
            "exp": issued + _JWT_LIFETIME_SECONDS,
            "iss": str(self._config.app_id),
        }
        signing_input = ".".join(
            _b64url(json.dumps(part, separators=(",", ":")).encode("utf-8"))
            for part in (header, payload)).encode("ascii")
        try:
            pem = self._key_provider()
        except Exception:
            raise AppTokenError("github-app-key-unavailable") from None
        modulus, _exponent, private = _parse_rsa_private_key(pem)
        return signing_input.decode("ascii") + "." + _b64url(
            _sign_rs256(signing_input, modulus, private))

    def _headers(self, jwt: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + jwt,
            "User-Agent": "agent-os-github-app-minter/1",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _verify_identity(self, jwt: str) -> None:
        """Bind slug+app_id to GitHub's own record before first mint.

        The configured slug is otherwise a local label: an operator
        pointing this capability at the other App's id/key with a
        plausible slug must be refused here, not by luck (QA P2-2).
        """
        if self._identity_verified:
            return
        try:
            response = self._http.request(
                "GET", f"{_API_BASE}/app", headers=self._headers(jwt))
        except Exception:
            raise AppTokenError("github-app-identity-unavailable") from None
        if response.status != 200:
            raise AppTokenError("github-app-identity-unavailable")
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception:
            raise AppTokenError("github-app-identity-invalid") from None
        if (not isinstance(payload, Mapping)
                or payload.get("id") != self._config.app_id
                or payload.get("slug") != self._config.slug):
            raise AppTokenError("github-app-identity-mismatch")
        self._identity_verified = True

    def token(self, capability: str | None = None) -> str:
        """Installation token for this minter's capability, cached in memory."""
        if capability is not None and capability != self._config.capability:
            raise AppTokenError("github-app-capability-mismatch")
        now = self._now()
        if self._cached is not None and now < self._cached[1] - _CACHE_MARGIN_SECONDS:
            return self._cached[0]
        _prefix, permissions = _CAPABILITIES[self._config.capability]
        body: dict[str, object] = {"permissions": dict(permissions)}
        if self._config.repository_id is not None:
            body["repository_ids"] = [self._config.repository_id]
        jwt = self.build_jwt(now)
        self._verify_identity(jwt)
        try:
            response = self._http.request(
                "POST",
                f"{_API_BASE}/app/installations/{self._config.installation_id}"
                "/access_tokens",
                headers={**self._headers(jwt),
                         "Content-Type": "application/json"},
                body=json.dumps(body, separators=(",", ":")).encode("utf-8"))
        except Exception:
            raise AppTokenError("github-app-token-exchange-failed") from None
        if response.status != 201:
            # Status class only; the body may echo request detail and is
            # never surfaced.
            if response.status in (401, 403):
                raise AppTokenError("github-app-token-unauthorized")
            if response.status == 404:
                raise AppTokenError("github-app-installation-not-found")
            raise AppTokenError("github-app-token-exchange-failed")
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except Exception:
            raise AppTokenError("github-app-token-response-invalid") from None
        if not isinstance(payload, Mapping):
            raise AppTokenError("github-app-token-response-invalid")
        token = payload.get("token")
        if (type(token) is not str or not 0 < len(token) <= 1024
                or any(not 33 <= ord(ch) <= 126 for ch in token)):
            raise AppTokenError("github-app-token-response-invalid")
        # Fail-closed response trust (QA P2-1): every scope claim the
        # module relies on must be present and exact; an omitted field
        # refuses instead of skipping its check.
        if "permissions" not in payload:
            raise AppTokenError("github-app-token-response-invalid")
        self._verify_granted_permissions(payload["permissions"], permissions)
        self._verify_granted_scope(payload)
        expires_at = self._parse_expiry(payload.get("expires_at"), now)
        self._cached = (token, expires_at)
        return token

    def _verify_granted_scope(self, payload: Mapping[str, object]) -> None:
        """Repository/App scope of the granted token must match config."""
        slug = payload.get("app_slug")
        if slug is not None and slug != self._config.slug:
            raise AppTokenError("github-app-token-scope-mismatch")
        selection = payload.get("repository_selection")
        if selection not in ("selected", "all"):
            raise AppTokenError("github-app-token-response-invalid")
        repositories = payload.get("repositories")
        granted_ids: list[int] | None = None
        if repositories is not None:
            if type(repositories) is not list or any(
                    not isinstance(row, Mapping)
                    or type(row.get("id")) is not int or row["id"] <= 0
                    for row in repositories):
                raise AppTokenError("github-app-token-response-invalid")
            granted_ids = [row["id"] for row in repositories]
        wanted = self._config.repository_id
        if wanted is not None:
            if selection != "selected" or granted_ids != [wanted]:
                raise AppTokenError("github-app-token-scope-mismatch")
        elif selection == "selected" and not granted_ids:
            raise AppTokenError("github-app-token-response-invalid")

    @staticmethod
    def _verify_granted_permissions(granted: object,
                                    requested: Mapping[str, str]) -> None:
        """Refuse a token wider than requested (permission-creep evidence)."""
        if not isinstance(granted, Mapping):
            raise AppTokenError("github-app-token-response-invalid")
        for name, level in granted.items():
            if name == "metadata" and level == "read":
                continue  # automatic, unavoidable
            if (type(name) is not str or type(level) is not str
                    or level not in _PERMISSION_RANKS):
                raise AppTokenError("github-app-token-response-invalid")
            if name not in requested:
                raise AppTokenError(
                    "github-app-token-permissions-wider-than-requested")
            if _PERMISSION_RANKS[level] > _PERMISSION_RANKS[requested[name]]:
                raise AppTokenError(
                    "github-app-token-permissions-wider-than-requested")
            if _PERMISSION_RANKS[level] < _PERMISSION_RANKS[requested[name]]:
                raise AppTokenError(
                    "github-app-token-permissions-narrower-than-requested")
        for name, level in requested.items():
            if granted.get(name) != level:
                raise AppTokenError(
                    "github-app-token-permissions-narrower-than-requested")

    @staticmethod
    def _parse_expiry(expires: object, now: float) -> float:
        """Strict expiry: parseable, future, within GitHub's ~1h life."""
        if type(expires) is str:
            try:
                from datetime import datetime, timezone
                parsed = datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ")
                expires_at = parsed.replace(
                    tzinfo=timezone.utc).timestamp()
            except (ValueError, OverflowError, OSError):
                expires_at = None
            if (expires_at is not None
                    and now < expires_at <= now + _MAX_TOKEN_LIFETIME_SECONDS):
                return expires_at
        raise AppTokenError("github-app-token-expiry-invalid")


__all__ = [
    "CAPABILITY_QA_APPROVER", "CAPABILITY_QA_STATUS", "AppTokenError",
    "GitHubAppConfig", "GitHubAppTokenMinter",
]
