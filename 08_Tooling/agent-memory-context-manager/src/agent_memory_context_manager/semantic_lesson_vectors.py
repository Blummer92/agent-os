"""Owner-controlled local vector search over real normalized CKR11 lessons.

This does not create a second selector or confer CKR2/CKR6 admission authority.
The only built-in inference transport is loopback; approval and host deployment
are separately required before using private lesson data.
"""
from __future__ import annotations

import http.client
import json
import math
import re
from dataclasses import dataclass
from typing import Callable, Sequence

from .coding_knowledge_selection import CodingKnowledgeRequest, KnowledgeCurrentness
from .lesson_preflight import LessonRecordEvidence, _lesson_is_eligible

MAX_ROWS = 3200
MAX_DIMENSIONS = 2048
MAX_TEXT_CHARS = 4608
MAX_REQUEST_BYTES = 262144
MAX_RESPONSE_BYTES = 1048576
MODEL_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{1,127}")


class SemanticVectorUnavailable(ValueError):
    """Finite safe reason: never echo sensitive model output or error details."""


@dataclass(frozen=True, slots=True)
class RealLessonVectorLead:
    lesson_id: str
    source_revision: str
    similarity: float
    authoritative: bool = False


def _unit_vector(value: object, dimension: int) -> tuple[float, ...]:
    if type(value) not in (list, tuple) or len(value) != dimension:
        raise SemanticVectorUnavailable("vector-dimension-invalid")
    if any(
        type(x) not in (int, float) or
        (type(x) is int and x.bit_length() > 40) or
        not math.isfinite(x) or abs(x) > 1e8 for x in value
    ):
        raise SemanticVectorUnavailable("vector-component-invalid")
    scale = max(abs(float(x)) for x in value)
    if scale == 0:
        raise SemanticVectorUnavailable("vector-zero-invalid")
    scaled = tuple(float(x) / scale for x in value)
    norm = math.hypot(*scaled)
    if not math.isfinite(norm) or norm == 0:
        raise SemanticVectorUnavailable("vector-norm-invalid")
    return tuple(v / norm for v in scaled)


class LoopbackOllamaEmbeddings:
    """Pinned-model embeddings using HTTP loopback without proxy settings."""

    def __init__(self, *, model: str, dimensions: int, port: int = 11434,
                 timeout_seconds: float = 20.0):
        if (type(model) is not str or MODEL_NAME.fullmatch(model) is None
                or model.endswith(":latest") or ":" not in model):
            raise ValueError("vector-model-pin-required")
        if type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS:
            raise ValueError("vector-dimensions-invalid")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("vector-loopback-port-invalid")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 60:
            raise ValueError("vector-timeout-invalid")
        self.model = model
        self.dimensions = dimensions
        self.port = port
        self.timeout_seconds = timeout_seconds

    def __call__(self, inputs: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        if (type(inputs) is not tuple or not 1 <= len(inputs) <= 16 or
                any(type(s) is not str or not 1 <= len(s) <= MAX_TEXT_CHARS for s in inputs)):
            raise SemanticVectorUnavailable("vector-input-invalid")
        payload = json.dumps({"model": self.model, "input": inputs, "truncate": False}).encode()
        if len(payload) > MAX_REQUEST_BYTES:
            raise SemanticVectorUnavailable("vector-request-oversized")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout_seconds)
        try:
            conn.request("POST", "/api/embed", body=payload,
                         headers={"Content-Type": "application/json", "Accept": "application/json"})
            response = conn.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if response.status != 200 or len(raw) > MAX_RESPONSE_BYTES:
                raise SemanticVectorUnavailable("vector-model-unavailable")
            result = json.loads(raw)
        except (OSError, TimeoutError, ValueError, http.client.HTTPException):
            raise SemanticVectorUnavailable("vector-model-unavailable") from None
        finally:
            conn.close()
        if (type(result) is not dict or result.get("model") != self.model
                or type(result.get("embeddings")) is not list
                or len(result["embeddings"]) != len(inputs)):
            raise SemanticVectorUnavailable("vector-response-invalid")
        return tuple(_unit_vector(row, self.dimensions) for row in result["embeddings"])


def _document(lesson: LessonRecordEvidence) -> str:
    parts = (lesson.title, lesson.ecosystem, lesson.capability_kind,
             *lesson.keywords, *lesson.applicability_cases,
             lesson.what_to_do_next_time, lesson.guardrail)
    document = "\n".join(parts)
    if not 1 <= len(document) <= MAX_TEXT_CHARS:
        raise SemanticVectorUnavailable("vector-document-oversized")
    return document


def find_real_lesson_vectors(
    request: CodingKnowledgeRequest,
    lessons: Sequence[LessonRecordEvidence],
    *,
    complete_snapshot: bool,
    embed_local: Callable[[tuple[str, ...]], Sequence[Sequence[float]]],
    dimensions: int,
    top_k: int = 5,
    minimum_similarity: float = 0.5,
) -> tuple[RealLessonVectorLead, ...]:
    """Discover real current lesson revisions without granting selection.

    Only a trusted host may supply a complete canonical CKR11 snapshot, an
    approved local model and data-custody controls. Semantic similarity alone
    never satisfies applicability, provenance or policy in the CKR2 selector.
    """
    if type(request) is not CodingKnowledgeRequest or complete_snapshot is not True:
        raise SemanticVectorUnavailable("vector-canonical-snapshot-required")
    if (type(lessons) not in (tuple, list) or len(lessons) > MAX_ROWS
            or type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS
            or type(top_k) is not int or not 1 <= top_k <= 5
            or type(minimum_similarity) not in (int, float)
            or not math.isfinite(minimum_similarity)
            or not 0 < minimum_similarity <= 1 or not callable(embed_local)):
        raise SemanticVectorUnavailable("vector-configuration-invalid")
    candidates: list[LessonRecordEvidence] = []
    identities: dict[str, str] = {}
    admitted: set[str] = set()
    for lesson in lessons:
        if type(lesson) is not LessonRecordEvidence:
            raise SemanticVectorUnavailable("vector-evidence-invalid")
        old = identities.setdefault(lesson.lesson_id, lesson.source_revision)
        if old != lesson.source_revision:
            raise SemanticVectorUnavailable("vector-conflicting-revision")
        if (not _lesson_is_eligible(lesson) or lesson.currentness is not KnowledgeCurrentness.CURRENT
                or lesson.authority_conflict or not lesson.canonical_github_refs):
            continue
        if lesson.lesson_id in admitted:
            continue
        admitted.add(lesson.lesson_id)
        candidates.append(lesson)
    if not candidates:
        return ()
    query = "\n".join((request.task_reference, *request.capability_keywords,
                       *request.target_path_hints, *request.library_hints))
    if len(query) > MAX_TEXT_CHARS:
        raise SemanticVectorUnavailable("vector-query-oversized")
    docs = [_document(item) for item in candidates]
    texts = (query, *docs)
    vectors: list[tuple[float, ...]] = []
    # Scan every eligible real record; no lexical prefilter may remove
    # paraphrase-only candidates before vector discovery.
    for start in range(0, len(texts), 16):
        batch = texts[start:start + 16]
        try:
            result = embed_local(batch)
        except Exception:
            raise SemanticVectorUnavailable("vector-model-unavailable") from None
        if type(result) not in (tuple, list) or len(result) != len(batch):
            raise SemanticVectorUnavailable("vector-response-invalid")
        vectors.extend(_unit_vector(v, dimensions) for v in result)
    reference, *candidate_vectors = vectors
    if len(candidate_vectors) != len(candidates):
        raise SemanticVectorUnavailable("vector-response-invalid")
    scored = []
    for lesson, vector in zip(candidates, candidate_vectors):
        score = max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(reference, vector))))
        if score >= minimum_similarity:
            scored.append((score, lesson.lesson_id, lesson.source_revision))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return tuple(RealLessonVectorLead(lesson_id, revision, round(score, 12))
                 for score, lesson_id, revision in scored[:top_k])
