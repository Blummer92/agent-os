"""Owner-controlled read-only discovery of CKR11 lesson vector leads.

This is NOT a CKR2 selector or CKR6 admission path. The local embedding host
must be provisioned and approved independently before any real lesson text
is passed to an embedder. Tests may replace the host gate ONLY with synthetic
data; doing so is not authorization for live runtime use.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .coding_knowledge_selection import CodingKnowledgeRequest, KnowledgeCurrentness
from .lesson_activation_bridge import _LESSON_ID_REFERENCE
from .lesson_preflight import LessonRecordEvidence, _lesson_is_eligible, _text

MAX_ROWS = 3200
MAX_DIMENSIONS = 2048
MAX_TEXT_CHARS = 4608
MAX_REQUEST_BYTES = 262144
MAX_RESPONSE_BYTES = 1048576
EMBED_BATCH_SIZE = 16
# The model name is a bounded repository:tag reference, NOT a cryptographic pin.
# The separately approved host must bind the exact model digest/process.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}:[A-Za-z0-9][A-Za-z0-9_.-]{0,126}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_OWNER_APPROVAL = Path("/opt/agent-os/ckr11_vector_runtime_approval.json")
_SAFE_REASONS = frozenset({
    "vector-model-unavailable", "vector-input-invalid",
    "vector-request-oversized", "vector-response-invalid",
    "vector-dimension-invalid", "vector-component-invalid",
    "vector-zero-invalid", "vector-norm-invalid",
})


class SemanticVectorUnavailable(ValueError):
    """Finite safe reason; no private model output or exception text."""


@dataclass(frozen=True, slots=True)
class RealLessonVectorLead:
    lesson_id: str
    source_revision: str
    similarity: float
    authoritative: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        # CKR11's Notion identity is a unique_id prefix plus <=9-digit number
        # (or its bare numeric form). Its revision is bounded nonblank text;
        # the canonical producer currently does NOT enforce an ISO date regex.
        if (type(self.lesson_id) is not str
                or _LESSON_ID_REFERENCE.fullmatch(self.lesson_id) is None):
            raise ValueError("vector-lead-identity-invalid")
        try:
            _text(self.source_revision, "source_revision")
        except (ValueError, TypeError):
            raise ValueError("vector-lead-revision-invalid") from None
        if (type(self.similarity) is not float or
                not math.isfinite(self.similarity) or
                not -1.0 <= self.similarity <= 1.0):
            raise ValueError("vector-lead-similarity-invalid")


def _unit_vector(value: object, dimension: int) -> tuple[float, ...]:
    if type(value) not in (list, tuple) or len(value) != dimension:
        raise SemanticVectorUnavailable("vector-dimension-invalid")
    if any(
        # The bound comes first: comparing any int with a float is exact, while
        # math.isfinite raises OverflowError for an int beyond float range.
        type(x) not in (int, float) or abs(x) > 1e8 or
        not math.isfinite(x) for x in value
    ):
        raise SemanticVectorUnavailable("vector-component-invalid")
    scale = max(abs(float(x)) for x in value)
    if scale == 0:
        raise SemanticVectorUnavailable("vector-zero-invalid")
    scaled = tuple(float(x) / scale for x in value)
    # The largest scaled coordinate is exactly +/-1 and the dimension is
    # bounded, so this norm is always finite and at least 1.
    norm = math.hypot(*scaled)
    return tuple(v / norm for v in scaled)


def _strict_json(raw: bytes) -> object:
    """Reject malformed, ambiguous or unbounded provider JSON."""
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate JSON key")
            out[key] = value
        return out

    def integer(value):
        if len(value) > 20:
            raise ValueError("oversized JSON integer")
        return int(value)

    def constant(_value):
        raise ValueError("non-finite JSON constant")

    return json.loads(raw, object_pairs_hook=pairs, parse_int=integer,
                      parse_constant=constant)


@dataclass(frozen=True, slots=True)
class LoopbackOllamaEmbeddings:
    """Loopback-only transport. A tag is not a cryptographic model digest."""

    model: str
    dimensions: int
    port: int = 11434
    timeout_seconds: float = 20.0

    def __post_init__(self) -> None:
        if (type(self.model) is not str or len(self.model) > 128
                or MODEL_NAME.fullmatch(self.model) is None
                or self.model.split(":")[1].casefold() == "latest"):
            raise ValueError("vector-model-pin-required")
        if type(self.dimensions) is not int or not 1 <= self.dimensions <= MAX_DIMENSIONS:
            raise ValueError("vector-dimensions-invalid")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("vector-loopback-port-invalid")
        if (type(self.timeout_seconds) not in (int, float)
                or not 0 < self.timeout_seconds <= 60
                or not math.isfinite(self.timeout_seconds)):
            raise ValueError("vector-timeout-invalid")

    def __call__(self, inputs: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        if (type(inputs) is not tuple or not 1 <= len(inputs) <= EMBED_BATCH_SIZE
                or any(type(s) is not str or not 1 <= len(s) <= MAX_TEXT_CHARS
                       for s in inputs)):
            raise SemanticVectorUnavailable("vector-input-invalid")
        # Exact strings only (checked above), and json.dumps escapes to ASCII,
        # so neither serialization nor encoding can fail here.
        payload = json.dumps({"model": self.model, "input": inputs,
                              "truncate": False}).encode()
        if len(payload) > MAX_REQUEST_BYTES:
            raise SemanticVectorUnavailable("vector-request-oversized")
        # Enforce custody at the actual data-egress boundary, not only in
        # find_real_lesson_vectors. Direct callers may never bypass approval.
        # This is intentionally before socket creation or any HTTP request.
        _require_owner_approval(self, self.dimensions)
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=self.timeout_seconds)
        reply = None
        try:
            conn.request("POST", "/api/embed", body=payload,
                         headers={"Content-Type": "application/json",
                                  "Accept": "application/json"})
            response = conn.getresponse()
            reply = response.status, response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, TimeoutError, ValueError, http.client.HTTPException):
            pass  # Refused below, outside the except scope: no private context.
        finally:
            conn.close()
        if reply is None or reply[0] != 200 or len(reply[1]) > MAX_RESPONSE_BYTES:
            raise SemanticVectorUnavailable("vector-model-unavailable")
        try:
            result = _strict_json(reply[1])
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            raise SemanticVectorUnavailable("vector-response-invalid") from None
        if (type(result) is not dict or result.get("model") != self.model
                or type(result.get("embeddings")) is not list
                or len(result["embeddings"]) != len(inputs)):
            raise SemanticVectorUnavailable("vector-response-invalid")
        return tuple(_unit_vector(row, self.dimensions) for row in result["embeddings"])


def _require_owner_approval(embed_local: object, dimensions: int) -> None:
    """Fail closed until the owner provisions an OS-protected host attestation.

    The file is not installed by this repository, tests, or CI. It attests an
    independently reviewed local process, model digest, log custody, and port
    isolation; it is NOT CKR2/CKR6 lesson admission. The service must run in
    an OS trust domain where untrusted processes cannot seize the loopback port.
    """
    if type(embed_local) is not LoopbackOllamaEmbeddings:
        raise SemanticVectorUnavailable("vector-host-not-approved")
    try:
        parent = os.lstat(_OWNER_APPROVAL.parent)
        meta = os.lstat(_OWNER_APPROVAL)
        if (not stat.S_ISDIR(parent.st_mode) or not stat.S_ISREG(meta.st_mode)
                or parent.st_uid != 0 or meta.st_uid != 0
                or stat.S_IMODE(parent.st_mode) & 0o022
                or stat.S_IMODE(meta.st_mode) & 0o022
                or meta.st_size < 2 or meta.st_size > 4096):
            raise ValueError("untrusted approval file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(_OWNER_APPROVAL, flags)
        try:
            observed = os.fstat(fd)
            if (not stat.S_ISREG(observed.st_mode) or observed.st_uid != 0
                    or observed.st_ino != meta.st_ino or observed.st_dev != meta.st_dev
                    or stat.S_IMODE(observed.st_mode) & 0o022):
                raise ValueError("changed approval file")
            raw = os.read(fd, 4097)
        finally:
            os.close(fd)
        if len(raw) > 4096:
            raise ValueError("oversized approval")
        approval = _strict_json(raw)
        if (type(approval) is not dict
                or approval.get("owner") != "Blummer92"
                or approval.get("scope") != "ckr11-private-local-vector-embedding"
                or approval.get("approved") is not True
                or approval.get("host_isolation_verified") is not True
                or approval.get("loopback_port_custody_verified") is not True
                or approval.get("model_digest_verified") is not True
                or approval.get("private_request_logging_disabled") is not True
                or type(approval.get("model_digest_sha256")) is not str
                or _SHA256.fullmatch(approval["model_digest_sha256"]) is None
                or approval.get("model") != embed_local.model
                or type(approval.get("dimensions")) is not int
                or approval["dimensions"] != dimensions
                or dimensions != embed_local.dimensions
                or type(approval.get("port")) is not int
                or approval["port"] != embed_local.port
                or type(approval.get("timeout_seconds")) not in (int, float)
                or approval["timeout_seconds"] != embed_local.timeout_seconds):
            raise ValueError("unapproved local runtime")
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise SemanticVectorUnavailable("vector-host-not-approved") from None


def _document(lesson: LessonRecordEvidence) -> str:
    parts = (lesson.title, lesson.ecosystem, lesson.capability_kind,
             *lesson.keywords, *lesson.applicability_cases,
             lesson.what_to_do_next_time, lesson.guardrail)
    if any(type(part) is not str for part in parts):
        raise SemanticVectorUnavailable("vector-document-invalid")
    document = "\n".join(parts)
    # At least five parts are joined, so a document is never empty.
    if len(document) > MAX_TEXT_CHARS:
        raise SemanticVectorUnavailable("vector-document-oversized")
    return document


def _batches(texts: tuple[str, ...], model: str):
    """Keep batches <=16 and inside the exact serialized HTTP request cap."""
    batch: list[str] = []
    for text in texts:
        proposed = (*batch, text)
        size = len(json.dumps({"model": model, "input": proposed,
                               "truncate": False}).encode())
        if batch and (len(proposed) > EMBED_BATCH_SIZE or size > MAX_REQUEST_BYTES):
            yield tuple(batch)
            batch = [text]
            size = len(json.dumps({"model": model, "input": batch,
                                   "truncate": False}).encode())
        else:
            batch = list(proposed)
        if size > MAX_REQUEST_BYTES:
            raise SemanticVectorUnavailable("vector-request-oversized")
    if batch:
        yield tuple(batch)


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
    """Produce non-authoritative leads from a canonical snapshot on an approved host.

    complete_snapshot=True is a caller ASSERTION, not a proof; an independently
    qualified CKR11 producer/host must bind that assertion to actual terminal
    pagination. A deployed runtime cannot use this API without root-provisioned
    approval for the precise local model/dimension/port configuration.
    """
    if type(request) is not CodingKnowledgeRequest or complete_snapshot is not True:
        raise SemanticVectorUnavailable("vector-canonical-snapshot-required")
    if (type(lessons) not in (tuple, list) or len(lessons) > MAX_ROWS
            or type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS
            or type(top_k) is not int or not 1 <= top_k <= 5
            or type(minimum_similarity) not in (int, float)
            or not 0 < minimum_similarity <= 1
            or not math.isfinite(minimum_similarity)
            or not callable(embed_local)):
        raise SemanticVectorUnavailable("vector-configuration-invalid")

    # Compare ALL normalized CKR11 evidence before filtering: an ineligible
    # conflicting twin may not silently confer a clean identity to its sibling.
    identities: dict[str, LessonRecordEvidence] = {}
    for lesson in lessons:
        if type(lesson) is not LessonRecordEvidence:
            raise SemanticVectorUnavailable("vector-evidence-invalid")
        previous = identities.get(lesson.lesson_id)
        if previous is not None and previous.source_revision != lesson.source_revision:
            raise SemanticVectorUnavailable("vector-conflicting-revision")
        if previous is not None and previous != lesson:
            raise SemanticVectorUnavailable("vector-duplicate-identity-conflict")
        identities[lesson.lesson_id] = lesson

    # Capture identity, revision AND entire document before first embedding.
    # A malicious callback cannot change output IDs by mutating a frozen row.
    candidates = []
    for lesson in identities.values():
        if (not _lesson_is_eligible(lesson)
                or lesson.currentness is not KnowledgeCurrentness.CURRENT
                or lesson.authority_conflict or not lesson.canonical_github_refs):
            continue
        candidates.append((lesson.lesson_id, lesson.source_revision, _document(lesson)))
    if not candidates:
        return ()
    query = "\n".join((request.task_reference, *request.capability_keywords,
                       *request.target_path_hints, *request.library_hints))
    if len(query) > MAX_TEXT_CHARS:
        raise SemanticVectorUnavailable("vector-query-oversized")
    if not query.strip():
        raise SemanticVectorUnavailable("vector-query-invalid")

    # Owner approval is mandatory BEFORE private query or lesson text enters
    # any injected callback. CI explicitly monkeypatches it for fake lessons.
    _require_owner_approval(embed_local, dimensions)

    # One embedding per DISTINCT exact text. Query and identical document
    # share the same vector; no retry resends text on ambiguous failure.
    texts = tuple(dict.fromkeys((query, *(doc for _, _, doc in candidates))))
    model = embed_local.model if type(embed_local) is LoopbackOllamaEmbeddings else "0" * 128
    vectors_by_text: dict[str, tuple[float, ...]] = {}
    for batch in _batches(texts, model):
        refusal = None
        try:
            result = embed_local(batch)
        except Exception as exc:
            refusal = "vector-model-unavailable"
            if type(exc) is SemanticVectorUnavailable and str(exc) in _SAFE_REASONS:
                refusal = str(exc)
        if refusal is not None:
            # Out of the except scope: __context__ and __cause__ expose no
            # confidential embedder exception object to callers.
            raise SemanticVectorUnavailable(refusal)
        if type(result) not in (tuple, list) or len(result) != len(batch):
            raise SemanticVectorUnavailable("vector-response-invalid")
        for text, row in zip(batch, result):
            vectors_by_text[text] = _unit_vector(row, dimensions)

    reference = vectors_by_text[query]
    scored = []
    for lesson_id, revision, document in candidates:
        vector = vectors_by_text[document]
        # Rounding can lift a unit dot product just above 1. The threshold is
        # positive, so only the upper bound is observable.
        score = min(1.0, math.fsum(a * b for a, b in zip(reference, vector)))
        rounded = round(score, 12)
        # A reported lead must itself satisfy the published threshold.
        if score >= minimum_similarity and rounded >= minimum_similarity:
            scored.append((score, lesson_id, revision, rounded))
    # Lesson identities are unique here, so they settle every score tie.
    scored.sort(key=lambda item: (-item[0], item[1]))
    return tuple(RealLessonVectorLead(lesson_id, revision, float(rounded))
                 for _, lesson_id, revision, rounded in scored[:top_k])
