"""Terminal artifact-content QA (#3258).

Proves that the PERSISTED final artifact contains the governed required
content and governed required visuals, attributable to the current build
and artifact state.

Agent OS must not declare a build complete solely because generation
succeeded, text replacement succeeded, visual placement succeeded, a
placement receipt exists, a Google Doc/Slides artifact exists, an export
succeeded, or repository tests are green. Terminal success requires
evidence read back from the persisted artifact itself:

- artifact identity (correct Docs/Slides file),
- artifact revision/content identity (evidence bound to the current state),
- required text present and correct (no unresolved ``{{tokens}}``),
- required visuals present, matching the governed selected assets and
  verified placement receipts, at their expected targets,
- no stale, conflicting, or incomplete evidence,
- attribution to the same governed build / idempotency identity.

Upstream ownership is unchanged: visual selection (#944/visual_reuse),
asset provenance (reusable_visual_identity, asset_content_identity #3256),
placement (connected_visual_placement #3257), and receipt creation /
verification (placement_receipts, verify_placement_receipt #2087) are
consumed here, never reimplemented. The existing
``worksheet_revision_qa.validate_revision_render_visuals`` /
``visual_completeness`` contracts are wired into the visual dimension so
no parallel QA framework is created.

Fail-closed throughout: missing, stale, conflicting, or inaccessible
evidence never admits terminal success.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .placement_receipts import (
    PlacementStoreIntegrityError,
    BATCH_PROOF_CONTRACT,
    batch_proof_fingerprint,
    batch_proofs_fingerprint,
    load_batch_proofs,
    load_receipt_store_snapshot,
    validate_batch_proof_structure,
    receipt_set_fingerprint,
    assert_no_unresolved_placement_attempts,
    load_placement_evidence,
    load_placement_records,
)
from .connected_visual_placement import _revision_chain_is_current
from .docs_requests import provenance_caption_token
from .image_provenance import (
    ImageProvenance,
    ImageProvenanceError,
    image_provenance_from_mapping,
    provenance_qa_outcome,
    student_visible_caption,
)
from .visual_role_fulfillment import (
    UNCONSTRAINED_REPRESENTATION_CLASS,
    VisualRoleFulfillmentError,
    check_visual_role_fulfillment,
    validate_representation_class,
)
from .worksheet_pagination import HeadingParagraph, heading_paragraphs
from .worksheet_revision_qa import validate_revision_render_visuals


TERMINAL_QA_CONTRACT = "terminal-artifact-content-qa-v1"
# v2 (#3416): verified evidence now includes the heading keep-with-next
# check, so v1 evidence recorded before that rule is never recovered.
QA_EVIDENCE_CONTRACT = "terminal-qa-evidence-v4"

# Default directory for durable terminal-QA evidence (mirrors the
# placement-receipts default; the CLI overrides it with --qa-evidence-dir).
DEFAULT_QA_EVIDENCE_DIR = "reports/terminal-qa"

# Required QA result states (#3258 contract). ``not-run`` is the initial
# value carried on receipts before QA executes.
QA_STATE_VERIFIED = "verified"
QA_STATE_TOKEN_UNRESOLVED = "token-unresolved"
QA_STATE_CONTENT_MISSING = "content-missing"
QA_STATE_CONTENT_MISMATCH = "content-mismatch"
QA_STATE_VISUAL_MISSING = "visual-missing"
QA_STATE_VISUAL_MISMATCH = "visual-mismatch"
# #3386: a placed visual failed the semantic visual-role (representation
# class) fulfillment check -- the image exists and is placed, but it is
# the wrong kind of visual for the required role.
QA_STATE_VISUAL_ROLE_MISMATCH = "visual-role-mismatch"
QA_STATE_PLACEMENT_UNVERIFIED = "placement-unverified"
# #3389: a placed student-facing image carries unresolved provenance
# (unknown origin, or a human photograph with no known creator). The
# image cannot be presented as ordinary sourced photography; the role
# routes to manual review.
QA_STATE_PROVENANCE_UNRESOLVED = "provenance-unresolved"
QA_STATE_PAGINATION_UNVERIFIED = "pagination-unverified"  # #3416
QA_STATE_ARTIFACT_STALE = "artifact-stale"
QA_STATE_ARTIFACT_INACCESSIBLE = "artifact-inaccessible"
QA_STATE_ARTIFACT_CONFLICT = "artifact-conflict"
QA_STATE_EVIDENCE_INCOMPLETE = "evidence-incomplete"
QA_STATE_VERIFICATION_RUNTIME_UNAVAILABLE = "verification-runtime-unavailable"
QA_STATE_NOT_RUN = "not-run"

# Worst-state precedence for aggregating findings into one artifact state.
# Anything other than ``verified`` refuses terminal completion. Visual
# proof failures (11) outrank the generic token/content states (10): the
# visual dimension carries role/slot/receipt attribution, the more
# actionable diagnosis, while the token-level finding is still recorded
# per the #3258 acceptance criterion.
_STATE_SEVERITY = {
    QA_STATE_VERIFIED: 0,
    QA_STATE_TOKEN_UNRESOLVED: 10,
    QA_STATE_CONTENT_MISSING: 10,
    QA_STATE_CONTENT_MISMATCH: 10,
    QA_STATE_PAGINATION_UNVERIFIED: 10,
    QA_STATE_VISUAL_MISSING: 11,
    QA_STATE_VISUAL_MISMATCH: 11,
    QA_STATE_VISUAL_ROLE_MISMATCH: 11,
    QA_STATE_PLACEMENT_UNVERIFIED: 11,
    QA_STATE_PROVENANCE_UNRESOLVED: 11,
    QA_STATE_ARTIFACT_STALE: 20,
    QA_STATE_ARTIFACT_CONFLICT: 20,
    QA_STATE_EVIDENCE_INCOMPLETE: 30,
    QA_STATE_ARTIFACT_INACCESSIBLE: 40,
    QA_STATE_VERIFICATION_RUNTIME_UNAVAILABLE: 40,
    QA_STATE_NOT_RUN: 50,
}

# Unresolved template tokens: {{...}} markers that must never survive into
# a final artifact. Newlines are excluded so multi-line prose is not
# misread as a token.
_TOKEN_RE = re.compile(r"\{\{[^{}\n]*\}\}")

# Cap on token findings listed per artifact; the count is always exact.
_MAX_TOKEN_FINDINGS = 10

# Cap on headings listed in the #3416 pagination finding; the count is
# always exact.
_MAX_HEADING_DETAILS = 10


class ArtifactInaccessibleError(RuntimeError):
    """The persisted artifact could not be read back."""


class VerificationRuntimeUnavailableError(RuntimeError):
    """No artifact-readback capability exists for this run.

    Distinct from inaccessibility: the runtime itself (injected service)
    cannot perform persisted-artifact reads, so QA cannot even attempt
    verification. Terminal admission must treat this as blocked/nonterminal,
    never success.
    """


def normalize_text(text: str) -> str:
    """Whitespace-fold comparison text.

    Collapses every whitespace run to a single space and strips the ends.
    This is the ONLY normalization applied: it never permits materially
    incorrect content (no case folding, no punctuation stripping, no fuzzy
    matching). ``matchCase=True`` semantics from the write requests are
    preserved.
    """
    return " ".join(str(text).split())


def scan_unresolved_tokens(text: str) -> tuple[str, ...]:
    """Return every unresolved ``{{token}}`` marker present in observed text."""
    return tuple(sorted(set(_TOKEN_RE.findall(text or ""))))


@dataclass(frozen=True)
class ContentExpectation:
    """One governed required-content expectation for one artifact."""

    artifact_type: str  # "docs" | "slides"
    token: str  # e.g. "{{title}}"; must be absent from the final artifact
    expected_text: str  # governed correct text; must be present
    location_hint: Mapping[str, Any] | None = None  # e.g. {"slide_index": 2}
    max_occurrences: int | None = None  # when set, more occurrences => mismatch


@dataclass(frozen=True)
class VisualExpectation:
    """One governed required/optional visual expectation (Wave 3 binding)."""

    role_id: str
    slot_id: str
    asset_id: str
    content_identity: Mapping[str, Any]
    required: bool = True
    # #3386: the representation class the governed plan declared for this
    # role ("unspecified" = no kind constraint was declared). The
    # fulfillment check never invents a constraint the plan did not
    # declare.
    expected_representation_class: str = UNCONSTRAINED_REPRESENTATION_CLASS
    # #3389: student-visible provenance/AI-disclosure evidence carried from
    # the placement binding (dict form of ImageProvenance). None = the
    # upstream path carries no provenance evidence; terminal QA reports
    # every student-visible image with missing provenance as
    # provenance-unresolved (manual review) -- unknown origin never
    # rides to verified.
    provenance: Mapping[str, Any] | None = None

    def marker(self) -> str:
        return "{{visual:" + self.role_id + "}}"


@dataclass(frozen=True)
class TerminalQAExpectations:
    """The governed expectations terminal QA evaluates the artifact against."""

    idempotency_key: str
    docs_content: tuple[ContentExpectation, ...] = ()
    slides_content: tuple[ContentExpectation, ...] = ()
    visuals: tuple[VisualExpectation, ...] = ()

    @staticmethod
    def build_from_requests(
        *,
        idempotency_key: str,
        docs_requests: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]] = (),
        slides_requests: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]] = (),
        visual_placements: tuple[Any, ...] = (),
    ) -> "TerminalQAExpectations":
        """Derive expectations from the governed planned build inputs.

        Content expectations come from the planned ``replaceAllText``
        requests: the ``containsText`` token must be gone from the persisted
        artifact and the ``replaceText`` must be present. Visual expectations
        come from the Wave 3 placement bindings (role/slot/asset/exact
        content identity). Nothing is inferred beyond these governed inputs.
        #3386: an invalid ``expected_representation_class`` on a binding is
        an upstream contract breach and fails closed here.
        #3389: provenance evidence carried on a binding flows into the
        # visual expectation; malformed carried evidence fails closed here.
        """
        visuals: list[VisualExpectation] = []
        for binding in visual_placements or ():
            raw_provenance = getattr(binding, "image_provenance", None)
            if raw_provenance is None:
                provenance_dict: Mapping[str, Any] | None = None
            else:
                try:
                    provenance_dict = image_provenance_from_mapping(
                        raw_provenance.to_dict()
                        if isinstance(raw_provenance, ImageProvenance)
                        else raw_provenance
                    ).to_dict()
                except ImageProvenanceError as exc:
                    raise ValueError(
                        f"visual expectation for role {getattr(binding, 'role_id', '?')} "
                        f"carries invalid image provenance: {exc}"
                    ) from exc
            raw_expected = getattr(binding, "expected_representation_class", None)
            if raw_expected is None or (isinstance(raw_expected, str) and not raw_expected.strip()):
                expected_kind = UNCONSTRAINED_REPRESENTATION_CLASS
            else:
                try:
                    expected_kind = validate_representation_class(
                        raw_expected, name="expected representation_class"
                    )
                except VisualRoleFulfillmentError as exc:
                    raise ValueError(
                        f"visual expectation for role {getattr(binding, 'role_id', '?')} "
                        f"carries an invalid expected representation class: {exc}"
                    ) from exc
            visuals.append(
                VisualExpectation(
                    role_id=str(binding.role_id),
                    slot_id=str(binding.slot_id),
                    asset_id=str(binding.asset_id),
                    content_identity=dict(binding.content_identity or {}),
                    required=bool(binding.required),
                    # #3386: direct-route and plan-route bindings both carry
                    # the required visual kind into terminal QA.
                    expected_representation_class=expected_kind,
                    provenance=provenance_dict,
                )
            )
        return TerminalQAExpectations(
            idempotency_key=str(idempotency_key or ""),
            docs_content=tuple(
                expectation
                for expectation in (
                    _expectation_from_request("docs", request) for request in docs_requests or ()
                )
                if expectation is not None
            ),
            slides_content=tuple(
                expectation
                for expectation in (
                    _expectation_from_request("slides", request) for request in slides_requests or ()
                )
                if expectation is not None
            ),
            visuals=tuple(visuals),
        )

    def expectations_hash(self) -> str:
        payload = {
            "docs": [
                {"token": e.token, "text": e.expected_text,
                 "location": dict(e.location_hint or {}),
                 "max_occurrences": e.max_occurrences}
                for e in self.docs_content
            ],
            "slides": [
                {"token": e.token, "text": e.expected_text,
                 "location": dict(e.location_hint or {}),
                 "max_occurrences": e.max_occurrences}
                for e in self.slides_content
            ],
            "visuals": [
                {"role_id": v.role_id, "slot_id": v.slot_id, "asset_id": v.asset_id,
                 "content_identity": dict(v.content_identity), "required": v.required,
                 "expected_representation_class": v.expected_representation_class,
                 # #3389: carried provenance is part of the governed QA
                 # identity; changing it changes the expectations hash.
                 "provenance": dict(v.provenance) if v.provenance else None}
                for v in self.visuals
            ],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def for_artifact(self, artifact_type: str) -> tuple[ContentExpectation, ...]:
        if artifact_type == "docs":
            return self.docs_content
        return self.slides_content


def _expectation_from_request(artifact_type: str, request: Mapping[str, Any]) -> ContentExpectation | None:
    try:
        replace = request.get("replaceAllText") if isinstance(request, Mapping) else None
        contains = replace.get("containsText") if isinstance(replace, Mapping) else None
        token = contains.get("text") if isinstance(contains, Mapping) else None
        expected = replace.get("replaceText") if isinstance(replace, Mapping) else None
    except AttributeError:
        return None
    if not isinstance(token, str) or not token:
        return None
    if isinstance(expected, dict):
        # Test-fake shape: {"text": ...}; production requests carry a plain
        # string. Both are governed replacement text.
        expected = expected.get("text")
    if not isinstance(expected, str):
        return None
    return ContentExpectation(artifact_type=artifact_type, token=token, expected_text=expected)


@dataclass(frozen=True)
class ArtifactObservation:
    """Structured readback of the persisted artifact at QA time."""

    artifact_type: str
    artifact_id: str
    revision_id: str
    full_text: str
    token_hits: tuple[str, ...] = ()
    image_element_ids: tuple[str, ...] = ()
    slide_texts: tuple[str, ...] = ()  # per-slide normalized text; () for docs
    observed_at: str = ""
    headings: tuple[HeadingParagraph, ...] = ()  # #3416; () for slides
    # #3389: ordered structural Docs blocks (paragraph / table-cell /
    # document-tab paths with real inlineObjectIds); () for slides and
    # for observations built without a structure walk.
    docs_blocks: tuple[DocsContentBlock, ...] = ()
    image_element_containers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class QAFinding:
    code: str
    severity: str  # "fail" | "advisory"
    state: str  # the QA state this finding contributes
    message: str
    detail: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ArtifactQAReport:
    artifact_type: str
    artifact_id: str
    revision_id: str
    idempotency_key: str
    state: str
    findings: tuple[QAFinding, ...] = ()
    expectations_hash: str = ""
    recovered: bool = False
    receipt_set_fingerprint: str = ""
    batch_proof_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": TERMINAL_QA_CONTRACT,
            "artifact_type": self.artifact_type,
            "artifact_id": self.artifact_id,
            "revision_id": self.revision_id,
            "idempotency_key": self.idempotency_key,
            "state": self.state,
            "expectations_hash": self.expectations_hash,
            "recovered": self.recovered,
            "receipt_set_fingerprint": self.receipt_set_fingerprint,
            "batch_proof_fingerprint": self.batch_proof_fingerprint,
            "findings": [
                {"code": f.code, "severity": f.severity, "state": f.state,
                 "message": f.message, "detail": dict(f.detail)}
                for f in self.findings
            ],
        }


@dataclass(frozen=True)
class TerminalQAReport:
    idempotency_key: str
    slides: ArtifactQAReport
    worksheet: ArtifactQAReport
    state: str
    generated_at: str = ""
    placement_evidence_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": TERMINAL_QA_CONTRACT,
            "idempotency_key": self.idempotency_key,
            "state": self.state,
            "generated_at": self.generated_at,
            "placement_evidence_hash": self.placement_evidence_hash,
            "slides": self.slides.to_dict(),
            "worksheet": self.worksheet.to_dict(),
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Persisted-artifact observation (read-only)
# ---------------------------------------------------------------------------

def _read_resource(service: Any, artifact_type: str, artifact_id: str) -> dict[str, Any]:
    """Read the full persisted resource; fail closed on any read problem."""
    resource_fn_name = "documents" if artifact_type == "docs" else "presentations"
    accessor = getattr(service, resource_fn_name, None)
    if accessor is None or not callable(accessor):
        raise VerificationRuntimeUnavailableError(
            "verification-runtime-unavailable: the injected "
            f"{artifact_type} service exposes no {resource_fn_name}() read surface"
        )
    resource_fn = accessor()
    read = getattr(resource_fn, "get", None)
    if read is None or not callable(read):
        raise VerificationRuntimeUnavailableError(
            "verification-runtime-unavailable: the injected "
            f"{artifact_type} resource exposes no get() read operation"
        )
    try:
        if artifact_type == "docs":
            resource = read(documentId=artifact_id).execute()
        else:
            resource = read(presentationId=artifact_id).execute()
    except (VerificationRuntimeUnavailableError, ArtifactInaccessibleError):
        raise
    except Exception as exc:
        raise ArtifactInaccessibleError(
            f"artifact-inaccessible: persisted {artifact_type} artifact "
            f"{artifact_id} could not be read back: {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(resource, dict):
        raise ArtifactInaccessibleError(
            f"artifact-inaccessible: persisted {artifact_type} artifact "
            f"{artifact_id} readback did not return a resource mapping"
        )
    return resource


@dataclass(frozen=True)
class DocsContentBlock:
    """One structural text block in a Docs artifact (#3389).

    A paragraph's concatenated text plus the inline images it holds,
    located by its container path: ``("body",)`` for top-level body
    paragraphs, ``("body", "table", <ti>, "row", <ri>, "cell", <ci>)``
    for table cells, ``("tab", <tab_id>, ...)`` for document tabs.
    The ``(container, index)`` pair orders blocks within their
    container, which is what caption adjacency is evaluated against.
    """

    container: tuple[str, ...]
    index: int
    text: str
    image_ids: tuple[str, ...] = ()


def docs_content_blocks(document: Mapping[str, Any]) -> tuple[DocsContentBlock, ...]:
    """Walk a Docs resource into ordered structural blocks.

    Retains paragraph, table-cell, and document-tab paths and reads the
    real ``inlineObjectElement.inlineObjectId`` field (the previous
    walker read ``embeddedObjectId``, which is not a Docs API field, so
    it missed every real image and was masked only by the
    ``inlineObjects`` map fallback).
    """
    blocks: list[DocsContentBlock] = []
    counts: dict[tuple[str, ...], int] = {}

    def _emit(container: tuple[str, ...], text: str, image_ids: list[str]) -> None:
        index = counts.get(container, 0)
        counts[container] = index + 1
        blocks.append(
            DocsContentBlock(
                container=container,
                index=index,
                text=text,
                image_ids=tuple(image_ids),
            )
        )

    def _walk_paragraph(paragraph: Mapping[str, Any], container: tuple[str, ...]) -> None:
        texts: list[str] = []
        image_ids: list[str] = []
        elements = paragraph.get("elements")
        if not isinstance(elements, list):
            elements = []
        for child in elements:
            if not isinstance(child, dict):
                continue
            text_run = child.get("textRun")
            if isinstance(text_run, dict):
                texts.append(str(text_run.get("content", "")))
            inline = child.get("inlineObjectElement")
            if isinstance(inline, dict):
                object_id = inline.get("inlineObjectId")
                if isinstance(object_id, str) and object_id:
                    image_ids.append(object_id)
        _emit(container, "".join(texts), image_ids)

    def _walk_content(content: Any, container: tuple[str, ...]) -> None:
        if not isinstance(content, list):
            return
        for element in content:
            if not isinstance(element, dict):
                continue
            paragraph = element.get("paragraph")
            if isinstance(paragraph, dict):
                _walk_paragraph(paragraph, container)
            table = element.get("table")
            if isinstance(table, dict):
                rows = table.get("tableRows")
                if not isinstance(rows, list):
                    continue
                for row_index, row in enumerate(rows):
                    if not isinstance(row, dict):
                        continue
                    cells = row.get("tableCells")
                    if not isinstance(cells, list):
                        continue
                    for cell_index, cell in enumerate(cells):
                        if not isinstance(cell, dict):
                            continue
                        _walk_content(
                            cell.get("content"),
                            container
                            + ("table", str(row_index), "cell", str(cell_index)),
                        )

    def _walk_tabs(tabs: Any) -> None:
        if not isinstance(tabs, list):
            return
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            document_tab = tab.get("documentTab")
            if not isinstance(document_tab, dict):
                continue
            properties = tab.get("tabProperties")
            tab_id = (
                properties.get("tabId")
                if isinstance(properties, dict)
                else None
            )
            container = ("tab", str(tab_id)) if isinstance(tab_id, str) and tab_id else ("tab", "?")
            body = document_tab.get("body")
            _walk_content(
                (body or {}).get("content") if isinstance(body, dict) else None,
                container,
            )
            _walk_tabs(tab.get("childTabs"))

    body = document.get("body")
    _walk_content(
        (body or {}).get("content") if isinstance(body, dict) else None,
        ("body",),
    )
    _walk_tabs(document.get("tabs"))
    return tuple(blocks)


def _docs_text_and_images(document: Mapping[str, Any]) -> tuple[str, list[str]]:
    """Extract Docs body text and inline-object (image) element ids."""
    blocks = docs_content_blocks(document)
    image_ids: list[str] = []
    for block in blocks:
        for object_id in block.image_ids:
            if object_id not in image_ids:
                image_ids.append(object_id)
    inline_objects = document.get("inlineObjects") or {}
    if isinstance(inline_objects, dict):
        for object_id in inline_objects:
            if str(object_id) not in image_ids:
                image_ids.append(str(object_id))
    return "".join(block.text for block in blocks), image_ids


def _slides_text_and_images(
    presentation: Mapping[str, Any],
) -> tuple[list[str], list[str], dict[str, str]]:
    """Extract text and actual image IDs, preserving each image's slide.

    Object IDs of shapes, tables, and lines are never image evidence.
    Ambiguous duplicate image IDs lose their location proof.
    """
    slide_texts: list[str] = []
    element_ids: list[str] = []
    image_containers: dict[str, str] = {}
    slides = presentation.get("slides")
    if not isinstance(slides, list):
        return [], [], {}
    for slide in slides:
        if not isinstance(slide, dict):
            slide_texts.append("")
            continue
        parts: list[str] = []
        slide_id = slide.get("objectId")
        for element in slide.get("pageElements", []):
            if not isinstance(element, dict):
                continue
            object_id = element.get("objectId")
            if (isinstance(object_id, str) and object_id
                    and isinstance(element.get("image"), dict)):
                element_ids.append(object_id)
                if isinstance(slide_id, str) and slide_id:
                    if object_id in image_containers:
                        image_containers[object_id] = ""  # ambiguous ID, fail closed
                    else:
                        image_containers[object_id] = slide_id
            shape = element.get("shape")
            if isinstance(shape, dict):
                text = shape.get("text")
                if isinstance(text, dict):
                    for text_element in text.get("textElements", []):
                        if not isinstance(text_element, dict):
                            continue
                        text_run = text_element.get("textRun")
                        if isinstance(text_run, dict):
                            parts.append(str(text_run.get("content", "")))
        slide_texts.append(normalize_text("".join(parts)))
    return slide_texts, element_ids, image_containers


def observe_artifact(service: Any, artifact_type: str, artifact_id: str) -> ArtifactObservation:
    """Read back the persisted artifact and structure it for QA.

    Raises ``VerificationRuntimeUnavailableError`` when the injected
    service has no read surface, ``ArtifactInaccessibleError`` when the
    read fails or returns an unusable resource.
    """
    resource = _read_resource(service, artifact_type, artifact_id)
    revision_id = resource.get("revisionId")
    if not isinstance(revision_id, str) or not revision_id:
        raise ArtifactInaccessibleError(
            f"artifact-inaccessible: persisted {artifact_type} artifact "
            f"{artifact_id} readback carries no revisionId; QA evidence "
            "cannot be bound to an artifact state"
        )
    # Identity check when the resource echoes its own id (defensive: we
    # read by id, but a misbehaving service must not silently substitute).
    echoed = resource.get("documentId") if artifact_type == "docs" else resource.get("presentationId")
    if isinstance(echoed, str) and echoed and echoed != artifact_id:
        raise ArtifactInaccessibleError(
            f"artifact-conflict: readback for {artifact_id} returned a "
            f"different {artifact_type} artifact {echoed}"
        )
    headings: tuple[HeadingParagraph, ...] = ()
    docs_blocks: tuple[DocsContentBlock, ...] = ()
    image_containers: dict[str, str] = {}
    if artifact_type == "docs":
        full_text, image_ids = _docs_text_and_images(resource)
        docs_blocks = docs_content_blocks(resource)
        slide_texts: tuple[str, ...] = ()
        headings = heading_paragraphs(resource)
    else:
        slide_texts_list, image_ids, image_containers = _slides_text_and_images(resource)
        slide_texts = tuple(slide_texts_list)
        full_text = "\n".join(slide_texts_list)
    return ArtifactObservation(
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        revision_id=revision_id,
        full_text=full_text,
        token_hits=scan_unresolved_tokens(full_text),
        image_element_ids=tuple(image_ids),
        slide_texts=slide_texts,
        observed_at=_utc_now(),
        headings=headings,
        docs_blocks=docs_blocks,
        image_element_containers=image_containers,
    )


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _fail(code: str, state: str, message: str, **detail: Any) -> QAFinding:
    return QAFinding(code=code, severity="fail", state=state, message=message, detail=detail)


def _advisory(code: str, state: str, message: str, **detail: Any) -> QAFinding:
    return QAFinding(code=code, severity="advisory", state=state, message=message, detail=detail)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _evaluate_content(
    *,
    artifact_type: str,
    observation: ArtifactObservation,
    expectations: tuple[ContentExpectation, ...],
) -> list[QAFinding]:
    findings: list[QAFinding] = []
    normalized_full = normalize_text(observation.full_text)
    for expectation in expectations:
        norm_expected = normalize_text(expectation.expected_text)
        if not norm_expected:
            continue  # vacuous expectation: nothing governed to prove
        scope_text = observation.full_text
        normalized_scope = normalized_full
        hint = expectation.location_hint or {}
        slide_index = hint.get("slide_index")
        if slide_index is not None:
            if artifact_type != "slides" or not isinstance(slide_index, int) or not (
                0 <= slide_index < len(observation.slide_texts)
            ):
                findings.append(
                    _fail(
                        "qa-location-hint-invalid", QA_STATE_EVIDENCE_INCOMPLETE,
                        f"Content expectation for token {expectation.token} carries an "
                        f"unevaluable location hint {dict(hint)}; QA cannot prove "
                        "structural location.",
                        token=expectation.token, location_hint=dict(hint),
                    )
                )
                continue
            scope_text = observation.slide_texts[slide_index]
            # slide_texts are already normalized
            normalized_scope = scope_text
        if expectation.token in scope_text:
            findings.append(
                _fail(
                    "qa-token-unresolved", QA_STATE_TOKEN_UNRESOLVED,
                    f"Unresolved template token {expectation.token} persists in the "
                    f"{artifact_type} artifact; the write did not fully apply.",
                    token=expectation.token,
                )
            )
            continue
        if norm_expected not in normalized_scope:
            findings.append(
                _fail(
                    "qa-content-missing", QA_STATE_CONTENT_MISSING,
                    f"Required content for token {expectation.token} is absent from "
                    f"the persisted {artifact_type} artifact.",
                    token=expectation.token,
                )
            )
            continue
        if expectation.max_occurrences is not None:
            occurrences = normalized_scope.count(norm_expected)
            if occurrences > expectation.max_occurrences:
                findings.append(
                    _fail(
                        "qa-content-duplicated", QA_STATE_CONTENT_MISMATCH,
                        f"Required content for token {expectation.token} appears "
                        f"{occurrences} times in the persisted {artifact_type} "
                        f"artifact (max {expectation.max_occurrences}); invalid "
                        "duplication.",
                        token=expectation.token, occurrences=occurrences,
                        max_occurrences=expectation.max_occurrences,
                    )
                )
    return findings


def _evaluate_pagination(observation: ArtifactObservation) -> list[QAFinding]:
    """#3416: every worksheet heading must keep with its following content."""
    unkept = [heading for heading in observation.headings if not heading.keep_with_next]
    if not unkept:
        return []
    return [
        _fail(
            "qa-heading-keep-with-next-missing", QA_STATE_PAGINATION_UNVERIFIED,
            f"{len(unkept)} worksheet heading(s) lack an effective keepWithNext "
            "and can be stranded at the bottom of a page, apart from their "
            "section.",
            count=len(unkept),
            headings=[
                {"start_index": heading.start_index,
                 "named_style_type": heading.named_style_type,
                 "text": heading.text[:80]}
                for heading in unkept[:_MAX_HEADING_DETAILS]
            ],
        )
    ]


def _check_provenance_caption_binding(
    *,
    visual: "VisualExpectation",
    carried: ImageProvenance,
    inserted_element_id: Any,
    blocks: tuple[DocsContentBlock, ...],
    consumed: dict[tuple[tuple[str, ...], int], str],
) -> QAFinding | None:
    """Bind the student-visible caption to its image structurally (#3389).

    Returns None when the caption is proven adjacent; otherwise the
    failing QAFinding. Rules:

    - the receipt's inserted element must be locatable in the observed
      Docs structure by its real ``inlineObjectId``;
    - the exact expected caption text must appear in the image's own
      block or the immediately following block of the same container
      (paragraph / table cell / document tab) -- global caption
      presence cannot attribute a caption to an image, count one
      caption per image, or prove adjacency;
    - one caption occurrence satisfies exactly one image: a block
      already consumed by another role fails as shared.
    """
    caption_text = student_visible_caption(carried)
    element_id = str(inserted_element_id) if inserted_element_id else ""
    if not element_id:
        return _fail(
            "qa-caption-not-adjacent", QA_STATE_VISUAL_MISMATCH,
            f"Verified receipt for role {visual.role_id} names no inserted "
            "element id; the provenance caption cannot be bound to an image.",
            role_id=visual.role_id, slot_id=visual.slot_id,
        )
    image_blocks = [block for block in blocks if element_id in block.image_ids]
    if not image_blocks:
        return _fail(
            "qa-caption-not-adjacent", QA_STATE_VISUAL_MISMATCH,
            f"Inserted element {element_id} for role {visual.role_id} is not "
            "locatable in the observed Docs structure; the provenance "
            "caption cannot be proven adjacent to its image.",
            role_id=visual.role_id, slot_id=visual.slot_id,
            inserted_element_id=element_id,
        )
    block = image_blocks[0]
    candidates = [block]
    for other in blocks:
        if other.container == block.container and other.index == block.index + 1:
            candidates.append(other)
            break
    caption_block = next(
        (candidate for candidate in candidates if caption_text in candidate.text),
        None,
    )
    if caption_block is None:
        return _fail(
            "qa-caption-not-adjacent", QA_STATE_VISUAL_MISMATCH,
            f"Provenance caption {caption_text!r} for role {visual.role_id} "
            f"(slot {visual.slot_id}) is not rendered immediately following "
            "its image in the same figure/container; a caption elsewhere "
            "in the document cannot be attributed to this image.",
            role_id=visual.role_id, slot_id=visual.slot_id,
            expected_caption=caption_text,
            inserted_element_id=element_id,
        )
    key = (caption_block.container, caption_block.index)
    owner = consumed.get(key)
    if owner is not None and owner != visual.role_id:
        return _fail(
            "qa-caption-shared", QA_STATE_VISUAL_MISMATCH,
            f"Provenance caption {caption_text!r} for role {visual.role_id} "
            f"is already bound to role {owner}; one caption occurrence "
            "satisfies exactly one image.",
            role_id=visual.role_id, slot_id=visual.slot_id,
            expected_caption=caption_text,
            bound_to_role=owner,
        )
    consumed[key] = visual.role_id
    return None


def preflight_template_caption_anchors(
    document: Mapping[str, Any],
    bindings: tuple[Any, ...] | list[Any],
) -> list[str]:
    """Pre-write template check: the template must prove marker/caption pairing.

    For each binding carrying ``image_provenance``, the template must
    contain the visual marker (``{{visual:<role>}}`` or
    ``{{visual:<role>:<slot>}}``) and the caption token
    ``{{provenance_caption_<role>.<slot>}}`` in the marker's block or the
    immediately following block of the same container (paragraph / table
    cell / document tab). Returns a list of failure messages; empty means
    the template proves every pairing. Bindings without carried
    provenance need no caption anchor (nothing is invented for them).

    A template that cannot prove the pairing fails closed here -- before
    any write -- instead of producing an unattributed placed image.
    """
    failures: list[str] = []
    blocks = docs_content_blocks(document)
    for binding in bindings or ():
        provenance = getattr(binding, "image_provenance", None)
        if provenance is None:
            continue
        role_id = str(getattr(binding, "role_id", "") or "")
        slot_id = str(getattr(binding, "slot_id", "") or "")
        try:
            token = "{{" + provenance_caption_token(role_id=role_id, slot_id=slot_id) + "}}"
        except Exception as exc:
            failures.append(
                f"role {role_id!r} slot {slot_id!r}: caption token cannot be "
                f"built: {exc}"
            )
            continue
        markers = (
            "{{visual:" + role_id + "}}",
            "{{visual:" + role_id + ":" + slot_id + "}}",
        )
        marker_blocks = [
            block for block in blocks
            if any(marker in block.text for marker in markers)
        ]
        if not marker_blocks:
            failures.append(
                f"role {role_id!r} slot {slot_id!r}: visual marker "
                f"{markers[0]!r} not found in the template; placement would "
                "fail closed after the write"
            )
            continue
        marker_block = marker_blocks[0]
        candidates = [marker_block]
        for other in blocks:
            if (
                other.container == marker_block.container
                and other.index == marker_block.index + 1
            ):
                candidates.append(other)
                break
        if not any(token in candidate.text for candidate in candidates):
            failures.append(
                f"role {role_id!r} slot {slot_id!r}: caption token {token!r} "
                "is not adjacent to the visual marker in the template; "
                "the placed image would have no attributable caption"
            )
    return failures


def _verify_single_batch_proof(
    *,
    proof: Mapping[str, Any],
    artifact_type: str,
    artifact_id: str,
    observation: ArtifactObservation,
    placement_records: tuple[dict[str, Any], ...],
) -> tuple[str, dict[tuple[str, str], Mapping[str, Any]], list[QAFinding]]:
    """Verify one reconciled batch proof against the current observation.

    Returns (status, members, findings) where status is "verified",
    "invalid" (tampered/corrupt/conflicting), or "stale" (the artifact
    moved after reconciliation). Members maps (role_id, slot_id) to the
    proof's member entries. A missing or conflicting proof is never
    verification: callers route those to manual review.
    """
    # Verify structural integrity before fingerprinting or iterating any member.
    issues = validate_batch_proof_structure(proof)
    if issues:
        return ("invalid", {}, [_fail(
            "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
            "Batch proof has invalid structure: " + "; ".join(issues),
            artifact_type=artifact_type, artifact_id=artifact_id,
        )])
    claimed: dict[tuple[str, str], Mapping[str, Any]] = {}
    for member in proof["ordered_members"]:
        if isinstance(member, Mapping):
            claimed[(str(member.get("role_id")), str(member.get("slot_id")))] = member
    stored_fingerprint = proof.get("proof_fingerprint")
    if (
        not isinstance(stored_fingerprint, str)
        or not stored_fingerprint
        or stored_fingerprint != batch_proof_fingerprint(proof)
    ):
        return (
            "invalid",
            claimed,
            [
                _fail(
                    "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
                    f"Batch placement proof for {artifact_type} {artifact_id} "
                    "failed fingerprint verification; the proof was tampered "
                    "with or corrupted. Manual review required; the batch is "
                    "not verified.",
                    artifact_type=artifact_type,
                    artifact_id=artifact_id,
                )
            ],
        )
    if str(proof.get("final_revision_id")) != observation.revision_id:
        return (
            "stale",
            claimed,
            [
                _fail(
                    "qa-artifact-stale", QA_STATE_ARTIFACT_STALE,
                    f"Artifact {artifact_id} revision {observation.revision_id} "
                    "no longer matches the reconciled batch proof revision "
                    f"{proof.get('final_revision_id')}; the artifact mutated "
                    "after reconciliation and the batch must be re-verified. "
                    "Manual review required.",
                    proof_final_revision_id=str(proof.get("final_revision_id")),
                    current_revision_id=observation.revision_id,
                )
            ],
        )
    members: dict[tuple[str, str], Mapping[str, Any]] = {}
    for key, member in claimed.items():
        match: dict[str, Any] | None = None
        for record in placement_records:
            if (
                record.get("state") == "verified"
                and str(record.get("role_id")) == key[0]
                and str(record.get("slot_id")) == key[1]
                and record.get("artifact_type") == artifact_type
                and str(record.get("artifact_id")) == artifact_id
                and _canonical_json(record.get("content_identity"))
                == _canonical_json(member.get("content_identity"))
            ):
                match = record
                break
        if match is None:
            return (
                "invalid",
                claimed,
                [
                    _fail(
                        "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
                        f"Batch proof member role={key[0]} slot={key[1]} has no "
                        "matching stored verified receipt; the proof's member "
                        "set conflicts with the receipt store. Manual review "
                        "required.",
                        role_id=key[0], slot_id=key[1],
                    )
                ],
            )
        for field in ("asset_id", "inserted_element_id", "post_insertion_revision_id"):
            if str(match.get(field)) != str(member.get(field)):
                return (
                    "invalid",
                    claimed,
                    [
                        _fail(
                            "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
                            f"Batch proof member role={key[0]} slot={key[1]} "
                            f"diverges from its stored receipt on {field}; "
                            "conflicting evidence. Manual review required.",
                            role_id=key[0], slot_id=key[1], field=field,
                        )
                    ],
                )
        # Bind each newly placed member to the actual insertion's before/
        # after revision chain, not merely to its final recorded image id.
        if member.get("member_source") == "placed":
            edges = [
                edge for edge in proof["insertion_continuity"]
                if str(edge.get("role_id")) == key[0]
                and str(edge.get("slot_id")) == key[1]
            ]
            if len(edges) != 1 or (
                str(edges[0].get("pre_revision_id")) != str(match.get("artifact_revision_id"))
                or str(edges[0].get("post_revision_id")) != str(match.get("post_insertion_revision_id"))
                or str(edges[0].get("inserted_element_id")) != str(match.get("inserted_element_id"))
            ):
                return ("invalid", claimed, [_fail(
                    "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
                    "Batch proof insertion continuity is inconsistent with its stored receipt.",
                    role_id=key[0], slot_id=key[1],
                )])
        element_id = str(member.get("inserted_element_id") or "")
        if element_id not in observation.image_element_ids:
            return (
                "stale",
                claimed,
                [
                    _fail(
                        "qa-visual-element-mismatch", QA_STATE_VISUAL_MISMATCH,
                        f"Batch proof member role={key[0]} slot={key[1]} names "
                        f"inserted element {element_id}, but the persisted "
                        f"{artifact_type} artifact contains no such element; "
                        "the persisted visual cannot be observed.",
                        role_id=key[0], slot_id=key[1],
                        inserted_element_id=element_id,
                    )
                ],
            )
        members[key] = member
    receipt_members = {
        (str(record.get("role_id")), str(record.get("slot_id")))
        for record in placement_records
        if record.get("state") == "verified"
        and record.get("artifact_type") == artifact_type
        and str(record.get("artifact_id")) == artifact_id
    }
    # Reject omitted as well as fabricated members; canonical proof must
    # cover the complete record set for this artifact and build.
    if set(members) != receipt_members:
        return ("invalid", members, [_fail(
            "qa-batch-proof-invalid", QA_STATE_ARTIFACT_CONFLICT,
            "Batch proof membership differs from the complete verified receipt set.",
            missing_members=sorted(receipt_members - set(members)),
            extra_members=sorted(set(members) - receipt_members),
        )])
    return ("verified", members, [])


def _resolve_batch_proof(
    batch_proofs: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None,
    *,
    artifact_type: str,
    artifact_id: str,
    observation: ArtifactObservation,
    placement_records: tuple[dict[str, Any], ...],
) -> tuple[str, dict[tuple[str, str], Mapping[str, Any]], list[QAFinding]]:
    """Select and verify the batch proof for one artifact.

    Status "absent" keeps the pre-repair per-receipt revision semantics;
    "conflict"/"invalid"/"stale" each carry their own fail-closed finding;
    "verified" carries the revalidated member map terminal QA may consume.
    """
    candidates = [
        proof for proof in batch_proofs or ()
        if isinstance(proof, dict)
        and proof.get("proof_contract") == BATCH_PROOF_CONTRACT
        and proof.get("artifact_type") == artifact_type
        and str(proof.get("artifact_id")) == artifact_id
    ]
    if not candidates:
        # A legacy single-image receipt can still be checked at its exact
        # revision. Multiple image insertions require a batch proof instead
        # of assuming the intervening revisions came only from placement.
        placed = [
            record for record in placement_records
            if record.get("state") == "verified"
            and record.get("artifact_type") == artifact_type
            and str(record.get("artifact_id")) == artifact_id
        ]
        if len(placed) > 1:
            return ("absent", {}, [_fail(
                "qa-batch-proof-missing", QA_STATE_ARTIFACT_STALE,
                "Multiple placed images lack a reconciled batch proof.",
                artifact_type=artifact_type, artifact_id=artifact_id,
            )])
        return ("absent", {}, [])
    if len(candidates) > 1:
        return (
            "conflict",
            {},
            [
                _fail(
                    "qa-batch-proof-conflict", QA_STATE_ARTIFACT_CONFLICT,
                    f"{len(candidates)} batch placement proofs claim "
                    f"{artifact_type} {artifact_id}; conflicting evidence. "
                    "Manual review required; the batch is not verified.",
                    artifact_type=artifact_type,
                    artifact_id=artifact_id,
                    proof_count=len(candidates),
                )
            ],
        )
    return _verify_single_batch_proof(
        proof=candidates[0],
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        observation=observation,
        placement_records=placement_records,
    )


def _evaluate_visuals(
    *,
    artifact_type: str,
    artifact_id: str,
    observation: ArtifactObservation,
    visual_expectations: tuple[VisualExpectation, ...],
    placement_records: tuple[dict[str, Any], ...],
    batch_proofs: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = (),
) -> list[QAFinding]:
    findings: list[QAFinding] = []
    verified_roles: list[str] = []
    unresolved_roles: list[str] = []
    required_roles_here: list[str] = []
    # #3389: caption occurrence consumption for this QA run: maps
    # (container, block index) -> role_id. One caption occurrence
    # satisfies exactly one image.
    caption_consumed: dict[tuple[tuple[str, ...], int], str] = {}

    # #3258: a verified reconciled batch proof re-binds the ordered complete
    # receipt set to the observed final revision, so members it revalidates
    # are not rejected as stale for their original per-insertion revisions.
    # Missing proofs keep the pre-repair per-receipt semantics; conflicting
    # or invalid proofs fail closed with their own finding, never verify.
    proof_status, proof_members, proof_findings = _resolve_batch_proof(
        batch_proofs,
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        observation=observation,
        placement_records=placement_records,
    )
    findings.extend(proof_findings)

    for visual in visual_expectations:
        records_here = [
            record for record in placement_records
            if record.get("state") == "verified"
            and record.get("role_id") == visual.role_id
            and str(record.get("slot_id")) == str(visual.slot_id)
            and record.get("artifact_type") == artifact_type
        ]
        records_anywhere = [
            record for record in placement_records
            if record.get("state") == "verified"
            and record.get("role_id") == visual.role_id
            and str(record.get("slot_id")) == str(visual.slot_id)
        ]
        if not records_anywhere:
            if visual.required:
                # A required visual was never verified-placed in any artifact:
                # terminal QA cannot admit the build. Named explicitly so the
                # unresolved roles can be routed to manual review.
                unresolved_roles.append(visual.role_id)
                findings.append(
                    _fail(
                        "qa-placement-unverified", QA_STATE_PLACEMENT_UNVERIFIED,
                        f"Required visual role {visual.role_id} (slot {visual.slot_id}) "
                        f"has no verified placement receipt in any artifact; the "
                        "build cannot be terminal.",
                        role_id=visual.role_id, slot_id=visual.slot_id,
                    )
                )
            continue
        if not records_here:
            # Placed in another artifact (marker routing); not expected here.
            continue
        if visual.required:
            required_roles_here.append(visual.role_id)
        proof_key = (visual.role_id, str(visual.slot_id))
        if proof_status in ("stale", "invalid", "conflict") and (
            proof_status == "conflict" or proof_key in proof_members
        ):
            # The batch proof already failed this visual with its own
            # fail-closed finding; do not re-verify or double-report it.
            continue
        if len(records_here) > 1:
            findings.append(
                _fail(
                    "qa-receipt-conflict", QA_STATE_ARTIFACT_CONFLICT,
                    f"Multiple verified placement receipts for role {visual.role_id} "
                    f"slot {visual.slot_id} in {artifact_type} {artifact_id}; "
                    "conflicting evidence.",
                    role_id=visual.role_id, slot_id=visual.slot_id,
                    receipt_count=len(records_here),
                )
            )
            continue
        record = records_here[0]
        if str(record.get("artifact_id")) != artifact_id:
            findings.append(
                _fail(
                    "qa-receipt-artifact-conflict", QA_STATE_ARTIFACT_CONFLICT,
                    f"Placement receipt for role {visual.role_id} references artifact "
                    f"{record.get('artifact_id')}, not the inspected {artifact_id}.",
                    role_id=visual.role_id,
                    receipt_artifact_id=str(record.get("artifact_id")),
                    inspected_artifact_id=artifact_id,
                )
            )
            continue
        if str(record.get("asset_id")) != visual.asset_id or _canonical_json(
            record.get("content_identity")
        ) != _canonical_json(dict(visual.content_identity)):
            findings.append(
                _fail(
                    "qa-receipt-asset-mismatch", QA_STATE_VISUAL_MISMATCH,
                    f"Placement receipt for role {visual.role_id} references asset "
                    f"{record.get('asset_id')} with a different content identity "
                    "than the governed selection; the persisted visual is not "
                    "the approved revision.",
                    role_id=visual.role_id,
                    receipt_asset_id=str(record.get("asset_id")),
                    expected_asset_id=visual.asset_id,
                )
            )
            continue
        post_revision = record.get("post_insertion_revision_id")
        # #3258: a member revalidated by a verified batch proof is bound to
        # the proof's observed final revision, not to its original
        # per-insertion revision. Without such a proof the pre-repair rule
        # stands: any post-placement mutation invalidates the receipt.
        # The original per-insertion revisions are never rewritten.
        proof_covers = proof_status == "verified" and proof_key in proof_members
        if post_revision and str(post_revision) != observation.revision_id and not proof_covers:
            # The artifact mutated after the verified placement: the receipt
            # no longer describes the current artifact state. Never reuse
            # stale placement evidence for terminal admission.
            findings.append(
                _fail(
                    "qa-artifact-stale", QA_STATE_ARTIFACT_STALE,
                    f"Artifact {artifact_id} revision {observation.revision_id} no "
                    f"longer matches the post-placement revision {post_revision} "
                    f"on the verified receipt for role {visual.role_id}; the "
                    "artifact mutated after placement and the visual must be "
                    "re-verified.",
                    role_id=visual.role_id,
                    post_insertion_revision_id=str(post_revision),
                    current_revision_id=observation.revision_id,
                )
            )
            continue
        if visual.marker() in observation.full_text:
            findings.append(
                _fail(
                    "qa-visual-missing", QA_STATE_VISUAL_MISSING,
                    f"Visual marker {visual.marker()} still present in the persisted "
                    f"{artifact_type} artifact; the visual for role {visual.role_id} "
                    "was not actually placed.",
                    role_id=visual.role_id, marker=visual.marker(),
                )
            )
            continue
        inserted_id = record.get("inserted_element_id")
        if not inserted_id:
            findings.append(
                _fail(
                    "qa-visual-element-missing", QA_STATE_PLACEMENT_UNVERIFIED,
                    f"Receipt for role {visual.role_id} has no inserted-element "
                    "identity, so the actual visual cannot be verified.",
                    role_id=visual.role_id,
                )
            )
            continue
        if str(inserted_id) not in observation.image_element_ids:
            findings.append(
                _fail(
                    "qa-visual-element-mismatch", QA_STATE_VISUAL_MISMATCH,
                    f"Verified receipt for role {visual.role_id} names inserted "
                    f"element {inserted_id}, but the persisted {artifact_type} "
                    "artifact contains no such element; the persisted visual "
                    "cannot be observed.",
                    role_id=visual.role_id,
                    inserted_element_id=str(inserted_id),
                )
            )
            continue
        # #3389: student-visible provenance/AI disclosure. Unknown origin
        # is UNRESOLVED for every student-visible image: carried evidence
        # is enforced strictly (an AI-generated image and a human
        # photograph with a known creator pass; an unknown origin or a
        # human photograph with no known creator routes to manual review),
        # and MISSING provenance evidence is unresolved too -- it can no
        # longer ride to verified. Image presence alone is never
        # sufficient provenance evidence.
        if visual.provenance is None:
            findings.append(
                _fail(
                    "qa-provenance-unresolved", QA_STATE_PROVENANCE_UNRESOLVED,
                    f"Placed image for role {visual.role_id} (slot "
                    f"{visual.slot_id}) carries no image-provenance "
                    "evidence; the origin is unknown and the image cannot "
                    "be presented as sourced photography. Route to manual "
                    "review.",
                    role_id=visual.role_id, slot_id=visual.slot_id,
                )
            )
            continue
        try:
            carried = image_provenance_from_mapping(visual.provenance)
        except ImageProvenanceError as exc:
            findings.append(
                _fail(
                    "qa-provenance-evidence-invalid", QA_STATE_EVIDENCE_INCOMPLETE,
                    f"Carried provenance evidence for role {visual.role_id} "
                    f"is malformed: {exc}; terminal success is refused.",
                    role_id=visual.role_id, slot_id=visual.slot_id,
                )
            )
            continue
        assert carried is not None
        if provenance_qa_outcome(carried) != "verified":
            caption = student_visible_caption(carried)
            findings.append(
                _fail(
                    "qa-provenance-unresolved", QA_STATE_PROVENANCE_UNRESOLVED,
                    f"Placed image for role {visual.role_id} (slot "
                    f"{visual.slot_id}) has unresolved provenance: the "
                    f"student-visible disclosure would read "
                    f"{caption!r}. The image cannot be presented as "
                    "sourced photography; route to manual review.",
                    role_id=visual.role_id, slot_id=visual.slot_id,
                    provenance=carried.to_dict(),
                    student_visible_caption=caption,
                )
            )
            continue
        # #3389: structural caption binding (Docs). The student-visible
        # caption must be rendered IMMEDIATELY following its image in the
        # same figure/container -- global caption presence cannot bind a
        # caption to an image. One caption occurrence satisfies exactly
        # one image. (Slides has no caption-token mechanism yet; the
        # provenance outcome rule above still applies.)
        if artifact_type == "docs":
            caption_failure = _check_provenance_caption_binding(
                visual=visual,
                carried=carried,
                inserted_element_id=inserted_id,
                blocks=observation.docs_blocks,
                consumed=caption_consumed,
            )
            if caption_failure is not None:
                findings.append(caption_failure)
                continue
        # #3386: semantic visual-role fulfillment. Presence and placement
        # checks above prove *an* image exists for this role; this check
        # proves it is the *right kind* of visual. A declared kind
        # constraint with a mismatching placed asset fails with an
        # explicit finding naming the required and observed classes. A
        # declared constraint with no governed kind evidence on the placed
        # asset is unverifiable: it routes to manual review with the role
        # named, never to a false pass.
        fulfillment = check_visual_role_fulfillment(
            role_id=visual.role_id,
            slot_id=visual.slot_id,
            required_representation_class=visual.expected_representation_class,
            observed_representation_class=record.get("observed_representation_class"),
        )
        if fulfillment.status == "mismatch":
            findings.append(
                _fail(
                    "qa-visual-role-kind-mismatch", QA_STATE_VISUAL_ROLE_MISMATCH,
                    fulfillment.message()
                    + " Image count/placement alone cannot satisfy this "
                    "required visual role.",
                    role_id=visual.role_id, slot_id=visual.slot_id,
                    required_representation_class=fulfillment.required,
                    observed_representation_class=fulfillment.observed,
                )
            )
            continue
        if fulfillment.status == "unverifiable":
            findings.append(
                _advisory(
                    "qa-visual-role-kind-unverifiable", QA_STATE_PLACEMENT_UNVERIFIED,
                    fulfillment.message(),
                    role_id=visual.role_id, slot_id=visual.slot_id,
                    required_representation_class=fulfillment.required,
                    source="visual_role_fulfillment",
                )
            )
            continue
        if artifact_type == "slides":
            expected_slide = record.get("container_id")
            actual_slide = observation.image_element_containers.get(str(inserted_id))
            if (not isinstance(expected_slide, str) or not expected_slide
                    or actual_slide != expected_slide):
                findings.append(
                    _fail(
                        "qa-visual-container-mismatch", QA_STATE_VISUAL_MISMATCH,
                        f"Image {inserted_id} for role {visual.role_id} is not "
                        f"observed as an image on recorded slide {expected_slide!r}; "
                        f"actual slide is {actual_slide!r}.",
                        role_id=visual.role_id, inserted_element_id=str(inserted_id),
                        expected_container_id=expected_slide,
                        observed_container_id=actual_slide,
                    )
                )
                continue
        verified_roles.append(visual.role_id)

    # Wire the existing revision/visual-completeness contract into the build
    # path (#3258 acceptance): required roles verified against the persisted
    # render, keyed to stable role identities; unresolved roles route to
    # manual review with the roles named, never to a false pass.
    revision_result = validate_revision_render_visuals(
        required_role_ids=tuple(sorted(set(required_roles_here))),
        rendered_visual_role_ids=tuple(sorted(set(verified_roles))),
        unresolved_visual_role_ids=tuple(sorted(set(unresolved_roles))),
    )
    for revision_finding in revision_result.findings:
        if revision_finding.severity == "fail":
            findings.append(
                _fail(
                    "qa-" + revision_finding.code,
                    QA_STATE_VISUAL_MISSING,
                    revision_finding.message,
                    source="worksheet_revision_qa",
                )
            )
        else:
            findings.append(
                _advisory(
                    "qa-" + revision_finding.code,
                    QA_STATE_PLACEMENT_UNVERIFIED,
                    revision_finding.message
                    + " Unresolved roles: "
                    + ", ".join(sorted(set(unresolved_roles)))
                    + ".",
                    source="worksheet_revision_qa",
                )
            )
    return findings


def evaluate_artifact_qa(
    *,
    artifact_type: str,
    artifact_id: str,
    expectations: TerminalQAExpectations | None,
    observation: ArtifactObservation,
    placement_records: tuple[dict[str, Any], ...],
    idempotency_key: str,
    batch_proofs: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = (),
) -> ArtifactQAReport:
    """Evaluate one persisted artifact against its governed expectations."""
    findings: list[QAFinding] = []

    # #3258: only this build's proofs are consumable here.
    proofs_for_build = tuple(
        proof for proof in batch_proofs or ()
        if isinstance(proof, dict) and str(proof.get("idempotency_key") or "") == idempotency_key
    )
    receipt_fp = receipt_set_fingerprint(placement_records)
    proof_fp = batch_proofs_fingerprint(proofs_for_build)

    def _report(state: str, extra: list[QAFinding] | None = None) -> ArtifactQAReport:
        all_findings = findings + list(extra or ())
        worst = state
        for finding in all_findings:
            if _STATE_SEVERITY.get(finding.state, 99) > _STATE_SEVERITY.get(worst, 99):
                worst = finding.state
        return ArtifactQAReport(
            artifact_type=artifact_type,
            artifact_id=observation.artifact_id,
            revision_id=observation.revision_id,
            idempotency_key=idempotency_key,
            state=worst,
            findings=tuple(all_findings),
            expectations_hash=expectations.expectations_hash() if expectations else "",
            receipt_set_fingerprint=receipt_fp,
            batch_proof_fingerprint=proof_fp,
        )

    if observation.artifact_id != artifact_id:
        findings.append(
            _fail(
                "qa-artifact-identity-conflict", QA_STATE_ARTIFACT_CONFLICT,
                f"QA inspected artifact {observation.artifact_id}, not the built "
                f"artifact {artifact_id}; evidence is not attributable.",
                inspected_artifact_id=observation.artifact_id,
                expected_artifact_id=artifact_id,
            )
        )
        return _report(QA_STATE_ARTIFACT_CONFLICT)
    if expectations is None or not expectations.idempotency_key:
        findings.append(
            _fail(
                "qa-expectations-missing", QA_STATE_EVIDENCE_INCOMPLETE,
                "No governed QA expectations were supplied for this build; "
                "terminal content cannot be proven.",
            )
        )
        return _report(QA_STATE_EVIDENCE_INCOMPLETE)
    if expectations.idempotency_key != idempotency_key:
        findings.append(
            _fail(
                "qa-build-attribution-mismatch", QA_STATE_ARTIFACT_CONFLICT,
                "QA expectations are bound to a different build idempotency key; "
                "evidence is not attributable to this build.",
                expectations_key=expectations.idempotency_key,
                build_key=idempotency_key,
            )
        )
        return _report(QA_STATE_ARTIFACT_CONFLICT)

    # Global unresolved-token scan: any surviving {{token}} fails QA with a
    # token-level finding, even for tokens outside the expectation list.
    for token in observation.token_hits[:_MAX_TOKEN_FINDINGS]:
        findings.append(
            _fail(
                "qa-token-unresolved", QA_STATE_TOKEN_UNRESOLVED,
                f"Unresolved template token {token} persists in the "
                f"{artifact_type} artifact.",
                token=token,
            )
        )
    if len(observation.token_hits) > _MAX_TOKEN_FINDINGS:
        findings.append(
            _advisory(
                "qa-token-unresolved-truncated", QA_STATE_TOKEN_UNRESOLVED,
                f"{len(observation.token_hits) - _MAX_TOKEN_FINDINGS} further "
                "unresolved tokens omitted from this report.",
                total_token_hits=len(observation.token_hits),
            )
        )

    findings.extend(
        _evaluate_content(
            artifact_type=artifact_type,
            observation=observation,
            expectations=expectations.for_artifact(artifact_type),
        )
    )
    findings.extend(_evaluate_pagination(observation))
    findings.extend(
        _evaluate_visuals(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            observation=observation,
            visual_expectations=expectations.visuals,
            placement_records=placement_records,
            batch_proofs=proofs_for_build,
        )
    )
    return _report(QA_STATE_VERIFIED)


# ---------------------------------------------------------------------------
# Durable QA evidence store + terminal QA entry point
# ---------------------------------------------------------------------------

def qa_evidence_path(qa_evidence_dir: str | Path, idempotency_key: str) -> Path:
    key = str(idempotency_key or "").strip()
    if not key:
        raise ValueError("idempotency_key is required for the QA evidence store")
    if "/" in key or "\\" in key or ".." in key:
        raise ValueError("idempotency_key is not a safe QA-evidence file name")
    return Path(qa_evidence_dir) / f"{key}.json"


def load_qa_evidence(qa_evidence_dir: str | Path, idempotency_key: str) -> dict[str, Any] | None:
    path = qa_evidence_path(qa_evidence_dir, idempotency_key)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("evidence_contract_version") != QA_EVIDENCE_CONTRACT:
        return None
    return payload


def _write_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def persist_qa_report(qa_evidence_dir: str | Path, report: TerminalQAReport) -> Path:
    """Persist the terminal QA report, atomically, bound to build + revisions."""
    path = qa_evidence_path(qa_evidence_dir, report.idempotency_key)
    payload = dict(report.to_dict())
    payload["evidence_contract_version"] = QA_EVIDENCE_CONTRACT
    # Top-level expectations hash for recovery comparison (both artifact
    # reports carry the same hash; the slides side is authoritative).
    payload["expectations_hash"] = report.slides.expectations_hash
    _write_atomic(path, payload)
    return path


def _try_recover_verified(
    *,
    qa_evidence_dir: str | Path,
    expectations: TerminalQAExpectations,
    artifact_type: str,
    artifact_id: str,
    observation: ArtifactObservation,
    placement_evidence_hash: str | None,
    receipt_set_fingerprint_value: str = "",
    batch_proof_fingerprint_value: str = "",
) -> ArtifactQAReport | None:
    """Recover a prior verified QA result when identity assumptions still hold.

    Reuse is allowed only when: the stored report verified this exact
    artifact, the expectations hash matches the current governed
    expectations, and the artifact revision is unchanged. Anything else
    requires fresh verification.
    """
    stored = load_qa_evidence(qa_evidence_dir, expectations.idempotency_key)
    if stored is None or stored.get("state") != QA_STATE_VERIFIED:
        return None
    key = "slides" if artifact_type == "slides" else "worksheet"
    stored_artifact = stored.get(key)
    if not isinstance(stored_artifact, dict):
        return None
    if stored_artifact.get("state") != QA_STATE_VERIFIED:
        return None
    if stored_artifact.get("artifact_id") != artifact_id:
        return None
    if stored_artifact.get("revision_id") != observation.revision_id:
        return None
    if stored.get("expectations_hash") != expectations.expectations_hash():
        return None
    # The positive cache is valid only for the exact current receipt snapshot.
    # None means the placement evidence is unavailable/invalid; never recover.
    if placement_evidence_hash is None or stored.get("placement_evidence_hash") != placement_evidence_hash:
        return None
    if stored_artifact.get("receipt_set_fingerprint", "") != receipt_set_fingerprint_value:
        return None
    if stored_artifact.get("batch_proof_fingerprint", "") != batch_proof_fingerprint_value:
        return None
    findings = tuple(
        QAFinding(
            code=str(item.get("code", "")),
            severity=str(item.get("severity", "")),
            state=str(item.get("state", "")),
            message=str(item.get("message", "")),
            detail=dict(item.get("detail") or {}),
        )
        for item in stored_artifact.get("findings", [])
        if isinstance(item, dict)
    )
    return ArtifactQAReport(
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        revision_id=observation.revision_id,
        idempotency_key=expectations.idempotency_key,
        state=QA_STATE_VERIFIED,
        findings=findings,
        expectations_hash=expectations.expectations_hash(),
        recovered=True,
        receipt_set_fingerprint=receipt_set_fingerprint_value,
        batch_proof_fingerprint=batch_proof_fingerprint_value,
    )


def _qa_one_artifact(
    *,
    artifact_type: str,
    artifact_id: str,
    service: Any,
    expectations: TerminalQAExpectations,
    placement_records: tuple[dict[str, Any], ...],
    placement_evidence_hash: str | None,
    pending_attempt_issue: str | None,
    qa_evidence_dir: str | Path | None,
    batch_proofs: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = (),
) -> ArtifactQAReport:
    """Observe, evaluate (or recover), and persist QA for one artifact."""
    # Attempt evidence is separate from verified receipt JSON. A pending
    # fence MUST block both fresh admission and cached success, including
    # an optional-only or now-abandoned visual binding.
    if pending_attempt_issue is not None:
        return ArtifactQAReport(
            artifact_type=artifact_type, artifact_id=artifact_id, revision_id="",
            idempotency_key=expectations.idempotency_key,
            state=QA_STATE_EVIDENCE_INCOMPLETE,
            findings=(_fail(
                "qa-placement-attempt-unresolved", QA_STATE_EVIDENCE_INCOMPLETE,
                "A placement attempt has an unresolved or invalid durable fence; "
                "terminal verification is blocked: " + pending_attempt_issue,
            ),),
            expectations_hash=expectations.expectations_hash(),
        )
    if expectations.visuals and placement_evidence_hash is None:
        return ArtifactQAReport(
            artifact_type=artifact_type, artifact_id=artifact_id, revision_id="",
            idempotency_key=expectations.idempotency_key,
            state=QA_STATE_EVIDENCE_INCOMPLETE,
            findings=(_fail(
                "qa-placement-evidence-unavailable", QA_STATE_EVIDENCE_INCOMPLETE,
                "Placement evidence is malformed, unreadable, or unavailable; "
                "terminal success is refused.",
            ),),
            expectations_hash=expectations.expectations_hash(),
        )
    try:
        observation = observe_artifact(service, artifact_type, artifact_id)
    except VerificationRuntimeUnavailableError as exc:
        return ArtifactQAReport(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            revision_id="",
            idempotency_key=expectations.idempotency_key,
            state=QA_STATE_VERIFICATION_RUNTIME_UNAVAILABLE,
            findings=(
                _fail(
                    "qa-verification-runtime-unavailable",
                    QA_STATE_VERIFICATION_RUNTIME_UNAVAILABLE,
                    str(exc),
                ),
            ),
            expectations_hash=expectations.expectations_hash(),
        )
    except ArtifactInaccessibleError as exc:
        return ArtifactQAReport(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            revision_id="",
            idempotency_key=expectations.idempotency_key,
            state=QA_STATE_ARTIFACT_INACCESSIBLE,
            findings=(
                _fail("qa-artifact-inaccessible", QA_STATE_ARTIFACT_INACCESSIBLE, str(exc)),
            ),
            expectations_hash=expectations.expectations_hash(),
        )
    except Exception as exc:  # fail closed on unexpected QA errors
        return ArtifactQAReport(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            revision_id="",
            idempotency_key=expectations.idempotency_key,
            state=QA_STATE_EVIDENCE_INCOMPLETE,
            findings=(
                _fail(
                    "qa-evaluation-error", QA_STATE_EVIDENCE_INCOMPLETE,
                    f"Terminal QA evaluation raised {type(exc).__name__}: {exc}; "
                    "evidence is incomplete and terminal success is refused.",
                ),
            ),
            expectations_hash=expectations.expectations_hash(),
        )
    if qa_evidence_dir is not None:
        proofs_for_build = tuple(p for p in batch_proofs or () if isinstance(p, dict) and str(p.get("idempotency_key") or "") == expectations.idempotency_key)
        recovered = _try_recover_verified(
            qa_evidence_dir=qa_evidence_dir,
            expectations=expectations,
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            observation=observation,
            placement_evidence_hash=placement_evidence_hash,
            receipt_set_fingerprint_value=receipt_set_fingerprint(placement_records),
            batch_proof_fingerprint_value=batch_proofs_fingerprint(proofs_for_build),
        )
        if recovered is not None:
            return recovered
    return evaluate_artifact_qa(
        artifact_type=artifact_type,
        artifact_id=artifact_id,
        expectations=expectations,
        observation=observation,
        placement_records=placement_records,
        idempotency_key=expectations.idempotency_key,
        batch_proofs=batch_proofs,
    )


def run_terminal_qa(
    *,
    expectations: TerminalQAExpectations | None,
    slides_service: Any,
    docs_service: Any,
    slides_file_id: str,
    worksheet_file_id: str,
    receipts_dir: str | Path | None,
    qa_evidence_dir: str | Path | None = None,
) -> TerminalQAReport:
    """Run terminal artifact-content QA for the built Slides/Docs pair.

    Fail-closed: with no governed expectations, both artifacts report
    ``evidence-incomplete`` without touching the services. Otherwise each
    artifact is observed from its persisted state and evaluated; verified
    prior evidence is recovered only while artifact revision and
    expectations still match. The report is persisted to
    ``qa_evidence_dir`` when one is supplied.
    """
    if expectations is None or not expectations.idempotency_key:
        key = ""
        empty_report = lambda artifact_type, artifact_id: ArtifactQAReport(
            artifact_type=artifact_type,
            artifact_id=artifact_id,
            revision_id="",
            idempotency_key=key,
            state=QA_STATE_EVIDENCE_INCOMPLETE,
            findings=(
                _fail(
                    "qa-expectations-missing", QA_STATE_EVIDENCE_INCOMPLETE,
                    "No governed QA expectations were supplied for this build; "
                    "terminal content cannot be proven.",
                ),
            ),
        )
        report = TerminalQAReport(
            idempotency_key=key,
            slides=empty_report("slides", slides_file_id),
            worksheet=empty_report("worksheet", worksheet_file_id),
            state=QA_STATE_EVIDENCE_INCOMPLETE,
            generated_at=_utc_now(),
        )
        return report

    placement_records: tuple[dict[str, Any], ...] = ()
    batch_proofs: tuple[dict[str, Any], ...] = ()
    placement_evidence_hash: str | None = "no-visual-expectations"
    if expectations.visuals:
        placement_evidence_hash = None
        if receipts_dir is not None:
            # Snapshot and digest come from the same read, avoiding a cache
            # fingerprint detached from the evidence the evaluator consumed.
            # All facets and hash must originate in a single snapshot.
            placement_records, batch_proofs, placement_evidence_hash = (
                load_receipt_store_snapshot(receipts_dir, expectations.idempotency_key)
            )

    pending_attempt_issue: str | None = None
    if receipts_dir is not None:
        try:
            assert_no_unresolved_placement_attempts(
                receipts_dir, expectations.idempotency_key,
            )
        except PlacementStoreIntegrityError as exc:
            pending_attempt_issue = str(exc)

    slides_report = _qa_one_artifact(
        artifact_type="slides",
        artifact_id=slides_file_id,
        service=slides_service,
        expectations=expectations,
        placement_records=placement_records,
        placement_evidence_hash=placement_evidence_hash,
        pending_attempt_issue=pending_attempt_issue,
        qa_evidence_dir=qa_evidence_dir,
        batch_proofs=batch_proofs,
    )
    worksheet_report = _qa_one_artifact(
        artifact_type="docs",
        artifact_id=worksheet_file_id,
        service=docs_service,
        expectations=expectations,
        placement_records=placement_records,
        placement_evidence_hash=placement_evidence_hash,
        pending_attempt_issue=pending_attempt_issue,
        qa_evidence_dir=qa_evidence_dir,
        batch_proofs=batch_proofs,
    )
    overall = QA_STATE_VERIFIED
    for candidate in (slides_report.state, worksheet_report.state):
        if _STATE_SEVERITY.get(candidate, 99) > _STATE_SEVERITY.get(overall, 99):
            overall = candidate
    report = TerminalQAReport(
        idempotency_key=expectations.idempotency_key,
        slides=slides_report,
        worksheet=worksheet_report,
        state=overall,
        generated_at=_utc_now(),
        placement_evidence_hash=placement_evidence_hash,
    )
    if qa_evidence_dir is not None:
        persist_qa_report(qa_evidence_dir, report)
    return report
