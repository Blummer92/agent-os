"""Generate a reviewable lesson enrollment using the existing catalog and writer.

This is a pure preparation step within the original engineering task. It performs
no GitHub or Notion I/O and grants no publication or activation authority.
Only the protected host supplies a verified journal event, independently authored
relevance scenarios and the exact current repository source snapshots. Committing
the returned patch requires existing scoped GitHub write admission and review.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from typing import Mapping

from .auto_publish import _manifest, enrollment_request_id, reviewed_entry_digest, MAX_ENTRIES, _DIGEST
from .catalog import LESSONS, SOURCE_LINK, SUPPORTING_SOURCE_LINKS, WRITABLE_TYPES, validate_entry
from .relevance_qualification import qualify_unenrolled_create

_EVENT = re.compile(r"ckr6-learning-v1:[a-f0-9]{64}\Z")
_CATALOG_ANCHOR = "\n})\n\n\n_CASE_EXCLUSION"
_CASE_ANCHOR = "\n}\n\n\ndef _automatic_requests"


class EnrollmentBlocked(ValueError):
    """Refusal to generate a reviewable source patch; never an auto-write grant."""


@dataclass(frozen=True, slots=True)
class EnrollmentPatch:
    request_id: str
    digest: str
    catalog_source: str
    relevance_source: str
    manifest_bytes: bytes
    reviewed_draft: dict
    publication_authorized: bool = False
    activation_authorized: bool = False


def _cases(requests, source_ref):
    """Serialize only independently verified, bounded canonical CKR2 cases."""
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest

    if (type(requests) is not tuple or not 1 <= len(requests) <= 8
            or any(type(r) is not CodingKnowledgeRequest for r in requests)):
        raise EnrollmentBlocked("enrollment-independent-cases-required")
    ecosystem = None
    packed = []
    for r in requests:
        if (r.specialized_knowledge_required is not True or r.known_knowledge_refs
                # These signals are not representable in the catalog scenario format.
                or r.language_hints or r.library_hints or r.target_path_hints
                or r.attempted_retrieval or r.structural_findings
                or type(r.task_reference) is not str or not r.task_reference.strip()
                or len(r.task_reference) > 512
                or type(r.ecosystem_hints) is not tuple or len(r.ecosystem_hints) != 1
                or type(r.canonical_rule_refs) is not tuple
                or r.canonical_rule_refs != (source_ref,)
                or type(r.capability_keywords) is not tuple
                or not r.capability_keywords or len(r.capability_keywords) > 8
                or any(type(v) is not str or not v.strip() or len(v) > 128
                       for v in r.capability_keywords)):
            raise EnrollmentBlocked("enrollment-independent-case-binding-invalid")
        if ecosystem is None:
            ecosystem = r.ecosystem_hints[0]
        if r.ecosystem_hints != (ecosystem,):
            raise EnrollmentBlocked("enrollment-case-ecosystem-mismatch")
        packed.append((r.task_reference, r.capability_keywords))
    return ecosystem, tuple(packed)


def prepare_reviewed_enrollment(
    event_key: str, staged: object, *,
    positive_requests: tuple,
    hard_negative_requests: tuple,
    independent_metadata: Mapping[str, object],
    catalog_source: str,
    relevance_source: str,
    manifest_bytes: bytes,
) -> EnrollmentPatch:
    """Prepare one content-pinned reviewed create for the existing automatic writer.

    The caller MUST authenticate the protected independent QA outcome, complete
    CKR6 read, exact PR head, full existing lesson snapshot, and case provenance
    before passing them here. This function independently rejects ineligible
    or ambiguous content. It cannot merge the patch, publish to Notion, or
    enable CKR6 lessons.
    """
    if (type(event_key) is not str or not _EVENT.fullmatch(event_key)
            or type(staged) is not dict
            or staged.get("repository") != "Blummer92/agent-os"
            or staged.get("publication_authorized") is not False
            or staged.get("activation_authorized") is not False
            or type(staged.get("assignment_id")) is not str
            or not staged["assignment_id"]
            or type(staged.get("issue_number")) is not int
            or staged["issue_number"] < 1
            or type(staged.get("pr_number")) is not int
            or staged["pr_number"] < 1
            or type(staged.get("head_sha")) is not str
            or re.fullmatch("[a-f0-9]{40}", staged["head_sha"]) is None):
        raise EnrollmentBlocked("enrollment-staged-identity-invalid")
    gap = staged.get("knowledge_gap")
    if type(gap) is not dict:
        raise EnrollmentBlocked("enrollment-complete-no-match-required")
    issue_start = (
        gap.get("selection_basis") == "no-relevant-signal"
        and type(gap.get("request_comment_id")) is int
        and gap["request_comment_id"] > 0
    )
    # EngineeringLearningIntake emits this marker only after the protected
    # aggregate verifier independently verifies a complete no-match on the
    # completed PR head. This is private journal evidence, not a grant.
    exact_head = (
        set(gap) == {"selection_basis", "head_sha", "receipt_digest"}
        and gap["selection_basis"] == "verified-zero-selection"
        and type(gap["head_sha"]) is str
        and gap["head_sha"] == staged["head_sha"]
        and type(gap["receipt_digest"]) is str
        and _DIGEST.fullmatch(gap["receipt_digest"]) is not None
    )
    if not (issue_start or exact_head):
        raise EnrollmentBlocked("enrollment-complete-no-match-required")
    outcome = staged.get("outcome")
    if type(outcome) is not dict or outcome.get("status") != "reusable-new":
        raise EnrollmentBlocked("enrollment-qualified-outcome-required")
    proposal = outcome.get("lesson_proposal")
    if (type(proposal) is not dict or proposal.get("operation") != "create"
            or proposal.get("catalog_ready") is not True):
        raise EnrollmentBlocked("enrollment-create-proposal-required")
    review = proposal.get("publication_review")
    if (type(review) is not dict or review.get("verdict") != "no-lexical-match"
            or review.get("publication_authorized") is not False
            or review.get("authority_created") is not False):
        raise EnrollmentBlocked("enrollment-novelty-review-required")
    entry = proposal.get("catalog_entry_draft")
    if type(entry) is not dict or type(entry.get("properties")) is not dict:
        raise EnrollmentBlocked("enrollment-create-content-invalid")
    # Reuse the canonical catalog validator; never normalize bad or protected
    # fields into a permitted shape.
    # CKR5 creates a narrative proposal, but normally cannot know the exact
    # applicability or catalog Area. Only the separately authenticated QA
    # metadata reader may supply these descriptive fields. A worker field
    # cannot override the original candidate or claim protected status.
    if (type(independent_metadata) is not dict
            or set(independent_metadata) -
            {"Area", "Learning Type", "Applies To", "Supporting Cases", "Supporting Source Links"}
            or set(independent_metadata) & set(entry["properties"])):
        raise EnrollmentBlocked("enrollment-independent-metadata-invalid")
    full_values = {**entry["properties"], **independent_metadata}
    values = {
        name: tuple(value) if type(value) is list and (
            name == SUPPORTING_SOURCE_LINKS or WRITABLE_TYPES.get(name) == "multi_select"
        ) else value
        for name, value in full_values.items()
    }
    try:
        validated = validate_entry({"target_lesson_id": entry.get("target_lesson_id"),
                                    "properties": values})
    except (ValueError, TypeError, KeyError):
        raise EnrollmentBlocked("enrollment-create-content-invalid") from None
    if validated["target_lesson_id"] is not None:
        raise EnrollmentBlocked("enrollment-create-only")
    source_ref = values.get("Source Link")
    if (type(source_ref) is not str or SOURCE_LINK.fullmatch(source_ref) is None
            or source_ref not in (
                "https://github.com/Blummer92/agent-os/issues/" + str(staged["issue_number"]),
                "https://github.com/Blummer92/agent-os/pull/" + str(staged["pr_number"]),
            )):
        raise EnrollmentBlocked("enrollment-source-binding-invalid")
    digest = reviewed_entry_digest(validated)
    quality = qualify_unenrolled_create(
        {"target_lesson_id": None, "properties": dict(values)},
        expected_entry_digest=digest, positive_requests=positive_requests,
        hard_negative_requests=hard_negative_requests,
    )
    if quality.qualified is not True:
        raise EnrollmentBlocked("enrollment-relevance-" + quality.reason_codes[0])
    pos_ecosystem, positive = _cases(positive_requests, source_ref)
    neg_ecosystem, negative = _cases(hard_negative_requests, source_ref)
    if (type(pos_ecosystem) is not str or not pos_ecosystem.strip()
            or len(pos_ecosystem) > 128 or pos_ecosystem != neg_ecosystem):
        raise EnrollmentBlocked("enrollment-case-ecosystem-mismatch")

    if (type(catalog_source) is not str or type(relevance_source) is not str
            or type(manifest_bytes) is not bytes or len(catalog_source) > 200000
            or len(relevance_source) > 50000
            or catalog_source.count(_CATALOG_ANCHOR) != 1
            or relevance_source.count(_CASE_ANCHOR) != 1):
        raise EnrollmentBlocked("enrollment-source-snapshot-invalid")
    try:
        manifest = _manifest(manifest_bytes)
    except (ValueError, TypeError) as exc:
        raise EnrollmentBlocked("enrollment-manifest-invalid") from exc
    if len(manifest) >= MAX_ENTRIES or any(v is None for v in manifest.values()):
        raise EnrollmentBlocked("enrollment-manifest-legacy-or-full")
    request_id = enrollment_request_id(event_key)
    if request_id in manifest or request_id in LESSONS or repr(request_id) in catalog_source or repr(request_id) in relevance_source:
        raise EnrollmentBlocked("enrollment-event-already-enrolled")

    # Render quoted Python literals, not code from external documents. The
    # protected host must commit the resulting diff through the original task.
    properties_literal = "\n".join(
        "            " + repr(name) + ": " + repr(value) + ","
        for name, value in values.items()
    )
    entry_source = (
        "    " + repr(request_id) + ": MappingProxyType({\n"
        "        'target_lesson_id': None,\n"
        "        'properties': MappingProxyType({\n"
        + properties_literal + "\n"
        "        }),\n"
        "    }),"
    )
    case_source = (
        "    " + repr(request_id) + ": (\n"
        "        " + repr(source_ref) + ",\n"
        "        " + repr(pos_ecosystem) + ",\n"
        "        " + repr(positive) + ",\n"
        "        " + repr(negative) + ",\n"
        "    ),"
    )
    new_catalog = catalog_source.replace(_CATALOG_ANCHOR, "\n" + entry_source + _CATALOG_ANCHOR)
    new_relevance = relevance_source.replace(_CASE_ANCHOR, "\n" + case_source + _CASE_ANCHOR)
    try:
        ast.parse(new_catalog)
        ast.parse(new_relevance)
    except SyntaxError as exc:
        raise EnrollmentBlocked("enrollment-generated-source-invalid") from exc
    manifest[request_id] = digest
    snapshot = {
        "version": 2, "request_ids": sorted(manifest),
        "entry_sha256": dict(sorted(manifest.items())),
    }
    raw = (json.dumps(snapshot, indent=2, ensure_ascii=True) + "\n").encode("ascii")
    # Verify the candidate is a one-entry extension, never a reassignment.
    if _manifest(raw) != snapshot["entry_sha256"]:
        raise EnrollmentBlocked("enrollment-generated-manifest-invalid")
    return EnrollmentPatch(request_id, digest, new_catalog, new_relevance, raw,
                           dict(validated["properties"]))
