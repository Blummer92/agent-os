"""Independent read-only verification of one already-authorized Notion write.

This is a pure read-only post-write observer invoked by the existing
owner-authorized execution runner. It performs a separate exact-page GET
through the canonical Notion reader. Matching state is not proof of write
causality; unchanged results cannot claim a new write.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .admission import notion_id
from .catalog import LESSON_ID, lesson_for
from .writer import _create_protected_fields_safe, _direct_duplicate, _lesson_id, _page, _values

def _outcome(status: str, reason_code: str, *, read_performed: bool = False) -> dict[str, object]:
    return {
        "status": status,
        "reason_code": reason_code,
        "independent_readback_verified": status == "verified-current-state",
        "persisted_state_verified": status == "verified-current-state",
        # State equality cannot prove that this particular write caused it.
        "write_causality_established": False,
        "read_performed": read_performed,
        "verification_write_performed": False,
        "publication_authorized": False,
        "activation_authorized": False,
    }


def verify_persisted_write(
    writer_result: object,
    client_factory: Callable[[str], Any],
    *,
    expected_request_id: str | None = None,
    require_dormant: bool = False,
    require_reader_compatible: bool = False,
    require_independent_read: bool = False,
    active_source_id: str | None = None,
    expected_source_id: str | None = None,
    include_dormant_binding: bool = False,
    verified_novel_draft: Mapping[str, object] | None = None,
    approved_draft: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Verify current state after an authorized, reported write attempt.

    No client is created for invalid receipts, or for unchanged receipts unless
    the caller demands a dormant or reader-compatible state, or an
    independent read (``require_independent_read``: the same exact-page GET
    and reused-state confirmation, without imposing the dormant or
    reader-compatible gates an unchanged lesson may not satisfy). Only finite codes
    are returned, never raw Notion properties, credentials or provider errors.
    An opt-in active check additionally requires the canonical source ID and
    reviewed request ID from trusted configuration, a persisted receipt for the
    observed revision, untouched catalog content, and reviewed CKR scenarios
    against the actual page. It never performs or proves a live selection query.
    A matching page does NOT prove this execution caused the data to change.
    """
    if verified_novel_draft is not None and (expected_request_id is None
            or not require_dormant or not require_reader_compatible):
        return _outcome('unverified', 'novel-create-independent-context-invalid')
    if include_dormant_binding and not require_dormant:
        return _outcome("unverified", "dormant-readback-context-invalid")
    if active_source_id is not None:
        if require_dormant or type(expected_request_id) is not str or not expected_request_id:
            return _outcome("unverified", "active-readback-context-invalid")
        try:
            active_source_id = notion_id(active_source_id)
        except (TypeError, ValueError):
            return _outcome("unverified", "active-readback-context-invalid")
    if expected_source_id is not None:
        try:
            expected_source_id = notion_id(expected_source_id)
        except (TypeError, ValueError):
            return _outcome("unverified", "readback-source-invalid")
    if not isinstance(writer_result, Mapping):
        return _outcome("unverified", "invalid-writer-result")
    status = writer_result.get("status")
    request_id = writer_result.get("request_id")
    # Apply admission-to-receipt identity binding to BOTH success-like results.
    if (status in ("persisted", "unchanged") and expected_request_id is not None
            and request_id != expected_request_id):
        return _outcome("unverified", "writer-request-binding-mismatch")
    reused = status == "unchanged"
    if reused and active_source_id is not None:
        return _outcome("unverified", "active-readback-receipt-required")
    if reused:
        if not (type(writer_result.get("write_attempts")) is int and writer_result["write_attempts"] == 0
                and writer_result.get("readback_verified") is True):
            return _outcome("unverified", "invalid-unchanged-receipt")
        if not (require_dormant or require_reader_compatible
                or require_independent_read):
            return _outcome("no-new-write", "writer-confirmed-unchanged")
    elif status != "persisted":
        return _outcome("unverified", "writer-did-not-confirm-persistence")
    elif (type(writer_result.get("write_attempts")) is not int
            or writer_result["write_attempts"] != 1
            or writer_result.get("readback_verified") is not True):
        return _outcome("unverified", "writer-receipt-incomplete")

    page_id = writer_result.get("page_id")
    lesson_id = writer_result.get("lesson_id")
    revision = writer_result.get("revision")
    if (type(request_id) is not str or type(page_id) is not str
            or type(lesson_id) is not str or LESSON_ID.fullmatch(lesson_id) is None
            or type(revision) is not str or not revision):
        return _outcome("unverified", "writer-receipt-identity-invalid")
    try:
        if approved_draft is not None:
            # Exact text the owner approved on a merged PR; not a catalog entry.
            expected = approved_draft
        elif verified_novel_draft is None:
            expected = lesson_for(request_id)
        else:
            from .catalog import validate_entry
            if type(verified_novel_draft) is not dict or status not in ('persisted', 'unchanged'):
                raise ValueError('novel-verification-invalid')
            expected = validate_entry({'target_lesson_id': None,
                                       'properties': verified_novel_draft})['properties']
        exact_page_id = notion_id(page_id)
    except Exception:
        return _outcome('unverified', 'writer-receipt-identity-invalid')

    # Exactly one page GET after the source binding check. Neither verification
    # nor the factory ever calls create/update, and the live adapter is read-only
    # at this invocation site. A provider failure is not proof of absence.
    try:
        client = client_factory(request_id)
        source_id = notion_id(client.verify_binding())
        if expected_source_id is not None and source_id != expected_source_id:
            return _outcome("unverified", "independent-source-mismatch")
        if active_source_id is not None and source_id != active_source_id:
            return _outcome("unverified", "active-readback-source-mismatch")
        current = client.get_page(exact_page_id)
    except Exception:
        return _outcome("unverified", "independent-read-unavailable")
    try:
        _page(current, source_id, exact_page_id)
    except Exception:
        return _outcome("unverified", "independent-page-identity-invalid", read_performed=True)
    if require_dormant and not _create_protected_fields_safe(current, require_new=True):
        return _outcome("unverified", "independent-draft-state-invalid", read_performed=True)
    if current.get("last_edited_time") != revision:
        return _outcome("unverified", "independent-revision-mismatch", read_performed=True)
    try:
        current_lesson_id = _lesson_id(current)
    except (AttributeError, TypeError, ValueError):
        return _outcome("unverified", "independent-lesson-id-invalid", read_performed=True)
    if current_lesson_id != lesson_id:
        return _outcome("unverified", "independent-lesson-id-mismatch", read_performed=True)
    try:
        # Reuse may carry a paraphrased title, so it keeps the writer's own
        # direct-duplicate rule; a reported write must match exactly.
        # Novel recovery requires full exact independently verified content;
        # an advisory duplicate-title heuristic cannot settle a lost receipt.
        if verified_novel_draft is not None:
            matches = _values(current, expected) == expected
        elif reused and require_independent_read and not (
                require_dormant or require_reader_compatible):
            # Runner-forced independent read of an unchanged receipt must
            # use the writer's own unchanged semantics: identical-content
            # updates compare only the reviewed lesson fields (partial
            # updates may omit Source Link; legacy Supporting Cases map
            # to empty), while duplicate reuse keeps the direct-duplicate
            # source-link rule that declared it reusable.
            if writer_result.get("reason_code") == "direct-duplicate-reused":
                matches = _direct_duplicate(current, expected)
            else:
                matches = _values(
                    current, expected, allow_old_cases=True) == expected
        else:
            matches = (_direct_duplicate(current, expected) if reused
                       else _values(current, expected) == expected)
        if not matches:
            return _outcome("unverified", "independent-content-mismatch", read_performed=True)
    except Exception:
        return _outcome("unverified", "independent-content-invalid", read_performed=True)
    if active_source_id is not None:
        from .relevance_qualification import qualify_active_readback

        if (current.get("in_trash") is not False
                or any(key in current and current[key] is not False for key in ("archived", "is_archived"))):
            return _outcome("unverified", "independent-page-currentness-unverified", read_performed=True)
        try:
            state = current["properties"]["Status"]
            switch = current["properties"]["Surface Before Work?"]
            active = (state.get("type") == "select" and state["select"]["name"] == "New"
                      and switch.get("type") == "checkbox" and switch.get("checkbox") is True)
        except (KeyError, TypeError, AttributeError):
            active = False
        if not active:
            return _outcome("unverified", "independent-active-state-invalid", read_performed=True)
        try:
            selected = qualify_active_readback(request_id, current)
        except (KeyError, TypeError, ValueError, AttributeError):
            selected = False
        if not selected:
            return _outcome("unverified", "independent-active-relevance-invalid", read_performed=True)
        return {
            **_outcome("verified-current-state", "independent-active-readback-and-cases-confirmed",
                       read_performed=True),
            "active_readback_and_cases_verified": True,
            "live_retrieval_verified": False,
        }
    if require_reader_compatible:
        from .relevance_qualification import reader_contract_accepts

        if not reader_contract_accepts(current):
            return _outcome("unverified", "independent-reader-contract-invalid", read_performed=True)
    if reused:
        result = _outcome("no-new-write", "independent-reused-state-confirmed", read_performed=True)
        if expected_source_id is not None:
            result["independent_existing_state_verified"] = True
        return result
    result = _outcome("verified-current-state", "independent-exact-canonical-state-confirmed", read_performed=True)
    if include_dormant_binding:
        # This is private in-process evidence; callers must not publish it.
        result["dormant_binding"] = (request_id, source_id, exact_page_id, lesson_id, revision)
    return result

