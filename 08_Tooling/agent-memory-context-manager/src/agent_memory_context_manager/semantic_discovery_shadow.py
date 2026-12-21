"""Phase 5 offline semantic discovery experiment; no production authority.

The embedder is an injected local test function, never an external API. No
private lesson text, credentials, storage, network, CKR2 selection, or provider
execution is accessed here. Outputs are *unqualified* discovery leads only.
Promotion requires a blinded #4054 paraphrase recall deficit and explicit
owner approval for private-data custody and a local embedding runtime.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Callable, Sequence

MAX_RECORDS = 128
MAX_DIMENSIONS = 256
MAX_TOP_K = 10
MAX_INPUT_CHARS = 192
MAX_ABS_COORDINATE = 1_000_000.0


@dataclass(frozen=True, slots=True)
class SemanticFixture:
    identity: str
    public_hint: str


@dataclass(frozen=True, slots=True)
class UnqualifiedSemanticLead:
    identity: str
    cosine_similarity: float
    authoritative: bool = False


@dataclass(frozen=True, slots=True)
class SemanticShadowResult:
    state: str
    reason: str
    unqualified_semantic_leads: tuple[UnqualifiedSemanticLead, ...] = ()
    corpus_sha256: str | None = None
    selection_authorized: bool = False
    embedding_runtime_approved: bool = False


def _validate_hint(value: object) -> str:
    if (type(value) is not str or not 1 <= len(value) <= MAX_INPUT_CHARS
            or not value.isascii() or not all(
                ch.isalnum() or ch in " _./-" for ch in value
            )):
        raise ValueError("semantic-hint-invalid")
    return value


def _vector(value: object) -> tuple[float, ...]:
    if type(value) is not tuple or not 1 <= len(value) <= MAX_DIMENSIONS:
        raise ValueError("semantic-vector-invalid")
    if any(type(x) not in (int, float) or not math.isfinite(x)
           or abs(x) > MAX_ABS_COORDINATE for x in value):
        raise ValueError("semantic-vector-invalid")
    norm = math.sqrt(sum(float(x) ** 2 for x in value))
    if norm <= 0 or not math.isfinite(norm):
        raise ValueError("semantic-vector-invalid")
    return tuple(float(x) / norm for x in value)


def evaluate_synthetic_semantic_discovery(
    query: str, fixtures: Sequence[SemanticFixture],
    *, embed_local: Callable[[str], tuple[float, ...]],
    top_k: int = 5, enabled: bool = False,
) -> SemanticShadowResult:
    """Deterministic local comparison; enabled is *experiment-only*.

    This function cannot receive approval credentials and cannot return a
    selected lesson ID, applicability verdict or production admission.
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
        _validate_hint(fixture.identity)
        _validate_hint(fixture.public_hint)
        if fixture.identity in seen:
            raise ValueError("semantic-fixture-duplicate")
        seen.add(fixture.identity)
    rows = tuple(sorted(fixtures, key=lambda f: f.identity))
    reference = _vector(embed_local(query))
    matches = []
    for fixture in rows:
        candidate = _vector(embed_local(fixture.public_hint))
        if len(candidate) != len(reference):
            raise ValueError("semantic-dimension-mismatch")
        score = sum(a * b for a, b in zip(reference, candidate))
        # Scores are diagnostics, never authority or a threshold admission.
        matches.append(UnqualifiedSemanticLead(
            identity=fixture.identity, cosine_similarity=round(score, 12)))
    matches.sort(key=lambda lead: (-lead.cosine_similarity, lead.identity))
    payload = {
        "contract": "agent-os-synthetic-semantic-shadow/v1",
        "query": query,
        "fixtures": [[f.identity, f.public_hint] for f in rows],
        "scores": [[m.identity, m.cosine_similarity] for m in matches],
    }
    digest = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return SemanticShadowResult(
        "scored", "synthetic-unqualified-leads",
        tuple(matches[:top_k]), digest,
    )
