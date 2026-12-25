"""Phase 5 offline semantic discovery experiment; no production authority.

The embedder is an injected, FULLY TRUSTED Python callback. This module has
no filesystem or network access of its own, but cannot sandbox the callback,
validate that its strings are private-data-free, or enforce an approved runtime.
Only reviewed, synthetic, non-sensitive inputs and callbacks may be supplied.
Its outputs are non-authoritative diagnostics, NEVER CKR2/CKR6 selections.
This research scaffold is not approved for production activation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Sequence

MAX_RECORDS = 128
MAX_DIMENSIONS = 256
MAX_TOP_K = 10
MAX_INPUT_CHARS = 192
MAX_ABS_COORDINATE = 1_000_000.0

__all__ = ("SemanticFixture", "UnqualifiedSemanticLead",
           "SemanticShadowResult", "evaluate_synthetic_semantic_discovery")


@dataclass(frozen=True, slots=True)
class SemanticFixture:
    identity: str
    public_hint: str


@dataclass(frozen=True, slots=True)
class UnqualifiedSemanticLead:
    identity: str
    cosine_similarity: float
    authoritative: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        _validate_synthetic_identity(self.identity)
        if (type(self.cosine_similarity) not in (int, float)
                or not math.isfinite(self.cosine_similarity)
                or not -1.0 <= self.cosine_similarity <= 1.0):
            raise ValueError("semantic-score-invalid")


@dataclass(frozen=True, slots=True)
class SemanticShadowResult:
    state: str
    reason: str
    unqualified_semantic_leads: tuple[UnqualifiedSemanticLead, ...] = ()
    selection_authorized: bool = field(default=False, init=False)
    embedding_runtime_approved: bool = field(default=False, init=False)


def _validate_hint(value: object) -> str:
    """Validate a limited diagnostic alphabet, NOT personal-data provenance."""
    if (type(value) is not str or not 1 <= len(value) <= MAX_INPUT_CHARS
            or not value.isascii() or not all(
                ch.isalnum() or ch in (chr(32), chr(95), chr(46), chr(47), chr(45))
                for ch in value
            ) or not any(ch.isalnum() for ch in value)
            or value != value.strip() or ".." in value
            or value.startswith("/")):
        raise ValueError("semantic-hint-invalid")
    return value


def _validate_synthetic_identity(value: object) -> str:
    """Require a clearly synthetic namespace; never echo real lesson IDs."""
    _validate_hint(value)
    if not value.startswith("SYN-") or not all(
        ch.isascii() and (ch.isupper() or ch.isdigit() or ch in ("_", "-"))
        for ch in value[4:]
    ) or not value[4:]:
        raise ValueError("semantic-fixture-identity-invalid")
    return value


def _to_unit_length(value: Sequence[float], scale: float) -> tuple[float, ...]:
    """Normalize checked coordinates; ``scale`` is their largest magnitude."""
    scaled = tuple(float(x) / scale for x in value)
    # The largest scaled coordinate is exactly +/-1 and the dimension is
    # bounded, so this norm is always finite and at least 1.
    norm = math.hypot(*scaled)
    return tuple(x / norm for x in scaled)


def _vector(value: object) -> tuple[float, ...]:
    if type(value) is not tuple or not 1 <= len(value) <= MAX_DIMENSIONS:
        raise ValueError("semantic-vector-invalid")
    if any(type(x) not in (int, float) or abs(x) > MAX_ABS_COORDINATE
           or not math.isfinite(x) for x in value):
        raise ValueError("semantic-vector-invalid")
    scale = max(abs(float(x)) for x in value)
    if scale == 0.0:
        raise ValueError("semantic-vector-invalid")
    return _to_unit_length(value, scale)


def _embed_vector(embed_local: Callable[[str], tuple[float, ...]], hint: str) -> tuple[float, ...]:
    # Exception sanitization cannot undo side effects of a malicious callback.
    try:
        result = embed_local(hint)
    except Exception:
        raise ValueError("semantic-embedder-failed") from None
    return _vector(result)


def evaluate_synthetic_semantic_discovery(
    query: str, fixtures: Sequence[SemanticFixture],
    *, embed_local: Callable[[str], tuple[float, ...]],
    top_k: int = 5, enabled: bool = False,
) -> SemanticShadowResult:
    """Deterministic local comparison; enabled is *experiment-only*.

    enabled=True is a local experiment switch, NOT authorization. The caller
    must supply synthetic public hints and a trusted, side-effect-free callback.
    This function does not grant lesson selection or production admission.
    """
    if enabled is not True:
        return SemanticShadowResult("unscorable", "semantic-shadow-disabled")
    _validate_hint(query)
    if (type(fixtures) not in (tuple, list)
            or not 1 <= len(fixtures) <= MAX_RECORDS
            or type(top_k) is not int or not 1 <= top_k <= MAX_TOP_K
            or not callable(embed_local)):
        raise ValueError("semantic-experiment-invalid")
    seen: set[str] = set()
    for fixture in fixtures:
        if type(fixture) is not SemanticFixture:
            raise ValueError("semantic-fixture-invalid")
        _validate_synthetic_identity(fixture.identity)
        _validate_hint(fixture.public_hint)
        if fixture.identity.casefold() in seen:
            raise ValueError("semantic-fixture-duplicate")
        seen.add(fixture.identity.casefold())
    rows = tuple(sorted(fixtures, key=lambda f: f.identity))
    reference = _embed_vector(embed_local, query)
    scored: list[tuple[float, str]] = []
    for fixture in rows:
        candidate = _embed_vector(embed_local, fixture.public_hint)
        if len(candidate) != len(reference):
            raise ValueError("semantic-dimension-mismatch")
        score = math.fsum(a * b for a, b in zip(reference, candidate))
        # Rounding can lift a unit dot product just above 1. A negative score
        # is never a lead, so only the upper bound is observable.
        score = min(1.0, score)
        # The ordering uses unrounded scores. A non-positive diagnostic is
        # not a lead; this is not an applicability threshold or admission.
        if score > 0.0:
            scored.append((score, fixture.identity))
    scored.sort(key=lambda row: (-row[0], row[1]))
    matches = tuple(UnqualifiedSemanticLead(
        identity=identity, cosine_similarity=round(score, 12))
        for score, identity in scored[:top_k])
    return SemanticShadowResult(
        "scored" if matches else "unscorable",
        "synthetic-unqualified-leads" if matches else "no-positive-synthetic-leads",
        matches,
    )
