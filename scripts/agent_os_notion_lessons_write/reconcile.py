"""Bounded read-only reconciliation classifier for one lesson write outcome.

Synthetic-fixture tested only. This module is NOT wired to live Notion and
carries no authorization to read protected lessons: a caller must supply an
already-authorized read client, and even then the output never authorizes a
write, retry, republication, or activation (``safe_to_retry`` is always
False). It exists so an uncertain outcome can be classified read-first
instead of retried blind.

The client protocol is a single read: ``query_by_lesson_id(lesson_id)``
returning ``{"complete": bool, "canonical": bool, "authorized": bool,
"evidence": str, "has_more": bool, "next_cursor": str | None,
"pages": [page, ...]}`` where each page is a normalized
``{"lesson_id", "revision", "content_fingerprint", "identity_valid"}``
mapping (``archived``/``in_trash`` true is present-but-mismatched, never
exact; a non-bool ``archived``/``in_trash`` is unverified, never exact).

Completeness evidence is required for EVERY classification, not only
absence: ``complete``/``canonical``/``authorized`` exactly True, the finite
evidence token, ``has_more`` exactly False, and ``next_cursor`` exactly
None. Shape validation runs first; then completeness is checked before any
page classification (including duplicate/identity ambiguity), so an
incomplete or paginated query is ``UNVERIFIED``/``incomplete-query`` with
``match_count`` set to the number of pages actually returned -- incomplete
evidence never produces ``PRESENT_*``, ``ABSENT_VERIFIED``, or ``AMBIGUOUS``.
Revision timestamps accept ``Z`` or the equivalent ``+00:00`` offset and
1-6 fractional digits, normalized to the same instant; naive timestamps,
other offsets, and impossible dates fail closed. A revision later than
expected -- including a future-dated revision -- is ``PRESENT_REVISED``
(a later legitimate edit is the only explanation the classifier claims);
it is never ``PRESENT_EXACT`` when an expected revision was supplied. Writer primitives were not reused: they are coupled to the live
client's raw page shape and sit beside mutation paths, so importing them
here would widen this module's surface for no classification benefit.

Exact semantics:
- ``PRESENT_EXACT``: one identity-valid match, fingerprint equal, and
  revision equal when an expected revision was supplied.
- ``PRESENT_REVISED``: one identity-valid match whose revision is later
  than expected (a later legitimate edit), regardless of fingerprint, or
  fingerprint equal at a different revision.
- ``PRESENT_MISMATCH``: one identity-valid match, fingerprint different,
  and no later-revision explanation.
- ``ABSENT_VERIFIED``: zero matches AND a complete, canonical, authorized
  query with the finite completeness evidence token. Nothing else is
  absence: timeout, incomplete query, missing credential, or ambiguous
  identity is ``UNVERIFIED`` / ``AMBIGUOUS``, never ``ABSENT_VERIFIED``.
- ``AMBIGUOUS``: multiple matches or ambiguous page identity.
- ``UNVERIFIED``: everything else, including no authorization to read.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from collections.abc import Mapping
from typing import Any

CLASSIFICATIONS = frozenset((
    "PRESENT_EXACT", "PRESENT_REVISED", "PRESENT_MISMATCH",
    "ABSENT_VERIFIED", "AMBIGUOUS", "UNVERIFIED",
))

_COMPLETE_EVIDENCE = "complete-canonical-query"
_LESSON_ID = re.compile(r"LL-[1-9][0-9]{0,8}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_REVISION = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)")
_MAX_PAGES = 100


def _outcome(classification: str, reason_code: str, lesson_id: str | None,
             *, match_count: int | None = None, read_performed: bool = False) -> dict:
    return {
        "classification": classification,
        "reason_code": reason_code,
        "lesson_id": lesson_id,
        "match_count": match_count,
        "read_performed": read_performed,
        # Classification is evidence only; it authorizes nothing.
        "write_authorized": False,
        "publication_authorized": False,
        "activation_authorized": False,
        "safe_to_retry": False,
    }


def _valid(value: object, pattern: re.Pattern[str]) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _revision(value: object) -> datetime | None:
    """Parse a revision timestamp; impossible dates fail closed (QA F2)."""
    if not _valid(value, _REVISION):
        return None
    # The regex admits only Z / +00:00, so the wall time is already UTC;
    # %z parses the offset and replace() pins the canonical tzinfo.
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def reconcile(expected: object, client: Any, *, authorized: bool = False,
              credential_present: bool = True) -> dict:
    """Classify current state for ``expected`` via one bounded read.

    ``expected`` is ``{"lesson_id", "content_fingerprint",
    "expected_revision"?}``. Fails closed (``UNVERIFIED``, no read) on a
    malformed expectation, missing read authorization, or missing
    credential. Provider exception text is never projected.
    """
    if not isinstance(expected, Mapping):
        return _outcome("UNVERIFIED", "invalid-expected-identity", None)
    lesson_id = expected.get("lesson_id")
    fingerprint = expected.get("content_fingerprint")
    expected_revision = expected.get("expected_revision")
    if not _valid(lesson_id, _LESSON_ID) or not _valid(fingerprint, _FINGERPRINT):
        return _outcome("UNVERIFIED", "invalid-expected-identity", None)
    if expected_revision is not None and _revision(expected_revision) is None:
        return _outcome("UNVERIFIED", "invalid-expected-identity", lesson_id)
    if authorized is not True:
        return _outcome("UNVERIFIED", "reconciliation-not-authorized", lesson_id)
    if credential_present is not True:
        return _outcome("UNVERIFIED", "credential-unavailable", lesson_id)
    try:
        result = client.query_by_lesson_id(lesson_id)
    except TimeoutError:
        return _outcome("UNVERIFIED", "read-timeout", lesson_id, read_performed=True)
    except Exception:
        return _outcome("UNVERIFIED", "read-unavailable", lesson_id, read_performed=True)
    if not isinstance(result, Mapping):
        return _outcome("UNVERIFIED", "incomplete-query", lesson_id, read_performed=True)
    pages = result.get("pages")
    if type(pages) is not list or len(pages) > _MAX_PAGES:
        return _outcome("UNVERIFIED", "incomplete-query", lesson_id, read_performed=True)
    if not (result.get("complete") is True and result.get("canonical") is True
            and result.get("authorized") is True
            and result.get("evidence") == _COMPLETE_EVIDENCE
            and result.get("has_more") is False
            and "next_cursor" in result
            and result.get("next_cursor") is None):
        return _outcome("UNVERIFIED", "incomplete-query", lesson_id,
                        match_count=len(pages), read_performed=True)
    for page in pages:
        if (not isinstance(page, Mapping) or page.get("identity_valid") is not True
                or page.get("lesson_id") != lesson_id):
            return _outcome("AMBIGUOUS", "ambiguous-identity", lesson_id,
                            match_count=len(pages), read_performed=True)
    if len(pages) > 1:
        return _outcome("AMBIGUOUS", "multiple-matches", lesson_id,
                        match_count=len(pages), read_performed=True)
    if not pages:
        # Completeness evidence was already required above for every
        # classification, so an empty complete query is verified absence.
        return _outcome("ABSENT_VERIFIED", "complete-canonical-query-empty",
                        lesson_id, match_count=0, read_performed=True)
    page = pages[0]
    page_fingerprint = page.get("content_fingerprint")
    page_revision = page.get("revision")
    archived = page.get("archived")
    in_trash = page.get("in_trash")
    if ((archived is not None and type(archived) is not bool)
            or (in_trash is not None and type(in_trash) is not bool)):
        # Truthy non-bool flags (1, "true") are malformed evidence, not a
        # live page and not proof of archival: fail closed unverified.
        return _outcome("UNVERIFIED", "content-unverified", lesson_id,
                        match_count=1, read_performed=True)
    if archived is True or in_trash is True:
        return _outcome("PRESENT_MISMATCH", "archived-page-present", lesson_id,
                        match_count=1, read_performed=True)
    if not _valid(page_fingerprint, _FINGERPRINT) or _revision(page_revision) is None:
        return _outcome("UNVERIFIED", "content-unverified", lesson_id,
                        match_count=1, read_performed=True)
    if page_fingerprint == fingerprint and (
            expected_revision is None
            or _revision(page_revision) == _revision(expected_revision)):
        return _outcome("PRESENT_EXACT", "exact-content-confirmed", lesson_id,
                        match_count=1, read_performed=True)
    if expected_revision is not None and _revision(page_revision) > _revision(expected_revision):
        return _outcome("PRESENT_REVISED", "later-revision-present", lesson_id,
                        match_count=1, read_performed=True)
    if page_fingerprint == fingerprint:
        # Same content at an earlier/other revision: revised, not exact.
        return _outcome("PRESENT_REVISED", "revision-differs-content-equal",
                        lesson_id, match_count=1, read_performed=True)
    return _outcome("PRESENT_MISMATCH", "content-mismatch", lesson_id,
                    match_count=1, read_performed=True)
