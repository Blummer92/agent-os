"""One finite create/update with reconciliation and immediate exact readback.

The injected client owns credential/network capability. No raw response, private
value, credential or provider diagnostic is emitted as public result evidence.

Create entries reconcile by exact title and fail closed on a bounded semantic
duplicate-candidate scan before reserving or creating. Update entries (#3417) address their
reviewed target by canonical ``Lesson ID`` and require the owner command to bind
the exact current revision; a stale revision is refused with zero writes.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
import unicodedata
from .admission import AdmittedRequest, WriteBlocked, notion_id
from .catalog import LESSON_ID, MAX_SUPPORTING_REFS, NARRATIVE_TYPES, PROTECTED_FIELDS, REQUEST_ID, SOURCE_LINK, SUPPORTING_CASES, SUPPORTING_SOURCE_LINKS, WRITABLE_TYPES, _valid_supporting_ref, entry_for, lesson_for, valid_supporting_cases, validate_entry


def properties(request_id: str = REQUEST_ID) -> dict:
    """Notion property payload for exactly the reviewed fields of one entry."""
    return _lesson_properties(lesson_for(request_id))


def _lesson_properties(lesson: Mapping) -> dict:
    # Refuse before the field lookup: owner-only fields are not writable
    # types, so checking the built payload could never be reached.
    if set(lesson) & PROTECTED_FIELDS:
        raise WriteBlocked("protected-activation-field-refused")
    payload = {}
    for name, value in lesson.items():
        kind = WRITABLE_TYPES[name]
        if name == SUPPORTING_SOURCE_LINKS:
            # One canonical ref per rich_text item; the catalog already
            # bounded and validated the tuple (max five, distinct, canonical).
            # A GitHub ref also carries a link annotation with the same
            # URL: that annotation is what Notion renders clickable. A
            # plain-text URL sent through the API is not reliably linkified,
            # so without it the refs would be visible but not clickable.
            # The link belongs INSIDE the `text` object per the Notion
            # rich_text schema (responses mirror it as top-level `href`);
            # a top-level `link` key is not part of the API shape.
            # Repo-relative governance paths are not URLs and stay plain.
            items = []
            for ref in value:
                item = {"type": "text", "text": {"content": ref}}
                if ref.startswith("https://"):
                    item["text"]["link"] = {"url": ref}
                items.append(item)
            payload[name] = {"rich_text": items}
        elif kind in ("title", "rich_text"):
            payload[name] = {kind: [{"type": "text", "text": {"content": value}}]}
        elif kind == "select":
            payload[name] = {"select": {"name": value}}
        elif kind == "multi_select":
            payload[name] = {"multi_select": [{"name": item} for item in value]}
        else:
            payload[name] = {"url": value}
    return payload


def _text(items: object) -> str:
    if type(items) is not list or len(items) > 100:
        raise WriteBlocked("malformed-page-properties")
    texts = []
    for item in items:
        if not isinstance(item, Mapping) or item.get("type") != "text":
            raise WriteBlocked("non-text-lesson-content")
        text = item.get("text", {})
        if not isinstance(text, Mapping):
            raise WriteBlocked("malformed-page-properties")
        value = item.get("plain_text", text.get("content"))
        if ("plain_text" in item and "content" in text
                and item["plain_text"] != text["content"]):
            raise WriteBlocked("inconsistent-page-text")
        if type(value) is not str or len(value) > 2000:
            raise WriteBlocked("malformed-page-properties")
        texts.append(value)
    return "".join(texts)


# Before applicability clauses, Supporting Cases held only labelled evidence links.
_LEGACY_CASE_LINE = re.compile(r"(?:DIRECT|SUPPORTING): (" + SOURCE_LINK.pattern + ")")


def _legacy_case_links(items: object) -> tuple[str, ...] | None:
    """Links of an old ``DIRECT:``/``SUPPORTING:`` value; None for anything else.

    Every line must be exactly one label and one canonical link, so no note,
    mention or hidden link target can be mistaken for replaceable text.
    """
    if type(items) is not list or not 1 <= len(items) <= 20:
        return None
    try:
        lines = _text(items).split("\n")
    except WriteBlocked:
        return None
    for item in items:
        text = item.get("text", {})
        content, link = text.get("content"), text.get("link")
        if (type(content) is not str
                or (link is not None and (not isinstance(link, Mapping) or link.get("url") != content))
                or item.get("href") not in (None, content)):
            return None
    matches = [_LEGACY_CASE_LINE.fullmatch(line) for line in lines]
    return tuple(match.group(1) for match in matches) if all(matches) else None


def _values(page: Mapping, names, *, allow_old_cases: bool = False) -> dict:
    """Comparable values for the named reviewed fields only.

    ``allow_old_cases`` is for the page BEFORE an update: an empty or legacy
    Supporting Cases value then compares as empty instead of being refused.
    """
    raw = page.get("properties")
    if not isinstance(raw, Mapping):
        raise WriteBlocked("malformed-page-properties")
    values = {}
    for name in names:
        kind = WRITABLE_TYPES[name]
        prop = raw.get(name)
        if not isinstance(prop, Mapping) or prop.get("type") != kind:
            raise WriteBlocked("page-property-type-mismatch")
        if kind in ("title", "rich_text", "multi_select") and (
                prop.get("has_more", False) is not False or prop.get("next_cursor") is not None):
            raise WriteBlocked("incomplete-page-property")
        if name == SUPPORTING_CASES:
            items = prop.get("rich_text")
            if allow_old_cases and (items == [] or _legacy_case_links(items) is not None):
                values[name] = ""
                continue
            if type(items) is not list or not 1 <= len(items) <= 20:
                raise WriteBlocked("malformed-supporting-cases")
            parts = []
            for segment in items:
                if not isinstance(segment, Mapping) or segment.get("type") != "text":
                    raise WriteBlocked("malformed-supporting-cases")
                text = segment.get("text")
                if (not isinstance(text, Mapping) or type(text.get("content")) is not str
                        or text.get("link") is not None or segment.get("href") is not None
                        or segment.get("plain_text", text["content"]) != text["content"]):
                    raise WriteBlocked("malformed-supporting-cases")
                parts.append(text["content"])
            value = "".join(parts)
            if not valid_supporting_cases(value):
                raise WriteBlocked("malformed-supporting-cases")
            values[name] = value
            continue
        if name == SUPPORTING_SOURCE_LINKS:
            # Read back one ref per rich_text item, in order; joining them
            # into one string would destroy the per-ref boundary the
            # catalog validated.
            items = prop.get("rich_text")
            if type(items) is not list or len(items) > MAX_SUPPORTING_REFS:
                raise WriteBlocked("malformed-page-properties")
            refs = []
            for entry in items:
                value = _text([entry])
                text = entry.get("text", {})
                link = text.get("link")
                # _text already refuses content that differs from plain_text.
                if (not value.strip() or len(value) > 512 or value in refs
                        or (entry.get("href") is not None and entry["href"] != value)
                        or (link is not None and (
                            not isinstance(link, Mapping) or link.get("url") != value
                        ))):
                    raise WriteBlocked("malformed-duplicate-source-state")
                refs.append(value)
            values[name] = tuple(refs)
            continue
        item = prop.get(kind)
        if kind in ("title", "rich_text"):
            values[name] = _text(item)
        elif kind == "select":
            values[name] = item.get("name") if isinstance(item, Mapping) else None
        elif kind == "multi_select":
            if type(item) is not list or len(item) > 100:
                raise WriteBlocked("malformed-page-properties")
            options = []
            for option in item:
                name_value = option.get("name") if isinstance(option, Mapping) else None
                if (type(name_value) is not str or not 1 <= len(name_value) <= 100
                        or name_value.strip() != name_value or name_value in options):
                    raise WriteBlocked("malformed-page-properties")
                options.append(name_value)
            values[name] = tuple(options)
        else:
            values[name] = item
    return values


def _lesson_id(page: Mapping) -> str | None:
    prop = page.get("properties", {}).get("Lesson ID")
    if not isinstance(prop, Mapping) or prop.get("type") != "unique_id":
        return None
    value = prop.get("unique_id") or {}
    number, prefix = value.get("number"), value.get("prefix")
    if type(number) is not int or prefix != "LL":
        return None
    return f"LL-{number}"


def _page(page: Mapping, source_id: str, expected_id: str | None = None) -> str:
    if not isinstance(page, Mapping):
        raise WriteBlocked("malformed-page")
    page_id = notion_id(page.get("id"))
    if expected_id is not None and page_id != notion_id(expected_id):
        raise WriteBlocked("page-identity-mismatch")
    if any(page.get(key) is True for key in ("archived", "is_archived", "in_trash")):
        raise WriteBlocked("inactive-page")
    parent = page.get("parent", {})
    if parent.get("type") != "data_source_id" or notion_id(parent.get("data_source_id")) != source_id:
        raise WriteBlocked("page-destination-mismatch")
    if type(page.get("last_edited_time")) is not str or not page["last_edited_time"]:
        raise WriteBlocked("page-revision-required")
    return page_id


def _require_complete_query(result: object, reason: str) -> Mapping:
    if (
        not isinstance(result, Mapping)
        or result.get("has_more") is not False
        or result.get("next_cursor") is not None
    ):
        raise WriteBlocked(reason)
    return result


def _single(result: object, source_id: str) -> Mapping | None:
    result = _require_complete_query(result, "incomplete-reconciliation")
    rows = result.get("results")
    if type(rows) is not list or len(rows) > 1:
        raise WriteBlocked("ambiguous-lesson")
    if not rows:
        return None
    _page(rows[0], source_id)
    return rows[0]


def _find_title(client, source_id: str, lesson: Mapping) -> Mapping | None:
    row = _single(client.find_exact(lesson["Lesson Learned"]), source_id)
    if row is not None and _values(row, ("Lesson Learned",))["Lesson Learned"] != lesson["Lesson Learned"]:
        raise WriteBlocked("query-identity-mismatch")
    return row


# Bounded, deterministic duplicate *qualification*, not semantic equivalence proof.
# Normalize common wording differences in lesson titles. A possible match is
# sent to reviewed Lesson-ID update; it is never modified by a create entry.
_DUPLICATE_WORDS = {
    "hosts": "host", "consumer": "host", "consumers": "host",
    "runtime": "host", "runtimes": "host", "runner": "host", "runners": "host",
    "continuation": "continue", "continuations": "continue",
    "continues": "continue", "continued": "continue",
    "resumption": "continue", "resume": "continue", "resuming": "continue",
    "execution": "execute", "executed": "execute", "executing": "execute",
    "dispatch": "execute", "dispatched": "execute", "dispatching": "execute",
    "automatic": "automate", "automatically": "automate", "automated": "automate",
    "payload": "signal", "payloads": "signal", "metadata": "signal",
    "decision": "signal", "decisions": "signal", "emitted": "signal",
    "emits": "signal", "emit": "signal", "signals": "signal",
}
_DUPLICATE_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "before", "by", "do",
    "for", "from", "in", "into", "is", "it", "must", "not", "of",
    "on", "or", "only", "the", "to", "when", "with", "without",
})
_MAX_DUPLICATE_ROWS = 200


def _title_terms(title: str) -> frozenset[str]:
    if type(title) is not str or not title.strip() or len(title) > 2000:
        raise WriteBlocked("malformed-duplicate-title")
    tokens = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKC", title).casefold())
    return frozenset(_DUPLICATE_WORDS.get(token, token) for token in tokens
                     if token not in _DUPLICATE_STOPWORDS)


def _possible_same_lesson(title: str, other_title: str) -> bool:
    """High-recall *review* signal, with shared concepts AND proportional overlap.

    This heuristic intentionally does not claim that distinct phrasing is proof
    of duplication. It only blocks risky automatic creation. Missing matches
    remain possible and must be covered by the human catalog review.
    """
    left, right = _title_terms(title), _title_terms(other_title)
    if not left or not right:
        raise WriteBlocked("malformed-duplicate-title")
    if left == right:
        return True
    shared = len(left & right)
    return shared >= 3 and 2 * shared >= min(len(left), len(right))


def _primary_source(row: Mapping) -> str | None:
    value = _values(row, ("Source Link",))["Source Link"]
    if ("url" not in row["properties"]["Source Link"]
            or (value is not None
                and (type(value) is not str or SOURCE_LINK.fullmatch(value) is None))):
        raise WriteBlocked("malformed-duplicate-source-state")
    return value


def _duplicate_sources(row: Mapping) -> tuple[str | None, tuple[str, ...]]:
    """Canonical source metadata for a duplicate comparison, never write authority."""
    primary = _primary_source(row)
    supporting = _values(row, (SUPPORTING_SOURCE_LINKS,))[SUPPORTING_SOURCE_LINKS]
    if not all(map(_valid_supporting_ref, supporting)):
        raise WriteBlocked("malformed-duplicate-source-state")
    return primary, supporting


def _duplicate_evidence_review(row: Mapping, lesson: Mapping, lesson_id: str) -> dict:
    """Bounded, read-only handoff; not a claim of verified evidence or identity.

    Only reviewed catalog refs and field *names* enter the public receipt.
    Provider-supplied narrative, URLs and private property values never do.
    A reviewer must verify evidence and register a canonical Lesson-ID update
    separately; an overlap match alone does not authorize any mutation.
    """
    candidate_refs = tuple(dict.fromkeys(
        ([lesson["Source Link"]] if "Source Link" in lesson else [])
        + list(lesson.get(SUPPORTING_SOURCE_LINKS, ()))
    ))
    review = {
        "lesson_id": lesson_id,
        "candidate_source_refs_to_verify": list(candidate_refs),
        "new_source_refs_to_review": [],
        "source_comparison": "unavailable",
        "primary_source_comparison": "unavailable",
        "claim_fields_to_review": [],
        "claim_comparison": "unavailable",
        "review_action": "register-reviewed-lesson-id-update",
        "automatic_update_authorized": False,
    }
    try:
        primary, supporting_refs = _duplicate_sources(row)
        supporting = set(supporting_refs)
        current_refs = supporting if primary is None else supporting | {primary}
        additional = [value for value in candidate_refs if value not in current_refs]
        proposed = supporting | set(additional)
        review.update(
            source_comparison="complete",
            primary_source_comparison=(
                "not-proposed" if "Source Link" not in lesson
                else "same" if primary == lesson["Source Link"] else "different"
            ),
            new_source_refs_to_review=additional,
            supporting_source_capacity=("available" if len(proposed) <= MAX_SUPPORTING_REFS
                                        else "limit-exceeded"),
        )
    except WriteBlocked:
        # The duplicate still blocks create; never infer that missing source
        # metadata means the candidate's references are novel or safe.
        pass
    try:
        review["claim_fields_to_review"] = [
            field for field in NARRATIVE_TYPES
            if field in lesson and _values(row, (field,))[field] != lesson[field]
        ]
        review["claim_comparison"] = "text-difference-only"
    except WriteBlocked:
        # Semantic equivalence, contradiction and evidentiary weight require
        # independent human/source review even when texts compare cleanly.
        review["claim_fields_to_review"] = []
    return review


def _check_evidence_append(existing: Mapping, lesson: Mapping) -> tuple[str, ...] | None:
    """An evidence-only patch may append, never erase old supporting sources.

    Omitting Source Link preserves the primary source through the existing
    non-routine-property readback guard. Existing broader source repairs that
    deliberately replace Source Link remain separately reviewed operations.
    """
    if SUPPORTING_SOURCE_LINKS not in lesson or "Source Link" in lesson:
        return None
    _primary_source(existing)
    old = _values(existing, (SUPPORTING_SOURCE_LINKS,))[SUPPORTING_SOURCE_LINKS]
    wanted = lesson[SUPPORTING_SOURCE_LINKS]
    if not set(old).issubset(wanted):
        raise WriteBlocked("supporting-evidence-would-be-lost")
    return tuple(value for value in wanted if value not in old)


def _check_legacy_links_kept(existing: Mapping, lesson: Mapping) -> None:
    """Replacing legacy Supporting Cases may never drop a link saved nowhere else.

    The link must remain in Source Link or Supporting Source Links once this
    update is applied. Unrelated fields are guarded by the exact readback.
    """
    if SUPPORTING_CASES not in lesson:
        return
    prop = existing["properties"].get(SUPPORTING_CASES)
    links = _legacy_case_links(prop.get("rich_text")) if isinstance(prop, Mapping) else None
    if not links:
        return
    missing = set(links) - {lesson.get("Source Link") or _primary_source(existing)}
    if missing:
        missing -= set(lesson[SUPPORTING_SOURCE_LINKS] if SUPPORTING_SOURCE_LINKS in lesson
                       else _values(existing, (SUPPORTING_SOURCE_LINKS,))[SUPPORTING_SOURCE_LINKS])
    if missing:
        raise WriteBlocked("legacy-source-link-would-be-lost")


def _direct_duplicate(row: Mapping, lesson: Mapping) -> bool:
    """Only a fully comparable, no-new-evidence lesson can be reused.

    Title paraphrases are allowed ONLY after the duplicate title scan has
    identified a single candidate and all substantive guidance, guardrails,
    relevant metadata and known sources have been compared. Title overlap
    by itself is not enough. Unknown fields fail closed to review.
    """
    try:
        expected = {
            name: value for name, value in lesson.items()
            if name not in ("Lesson Learned", SUPPORTING_SOURCE_LINKS)
        }
        # A reviewed Source Link is compared above; the row must still hold one.
        if _values(row, expected) != expected:
            return False
        primary, supporting = _duplicate_sources(row)
        if primary is None:
            return False
        return set(lesson.get(SUPPORTING_SOURCE_LINKS, ())).issubset({primary, *supporting})
    except (WriteBlocked, TypeError, ValueError, KeyError):
        return False


def _read_stable_duplicate(client, source_id: str, row: Mapping) -> tuple[str, Mapping, str] | None:
    page_id = _page(row, source_id)
    current = client.get_page(page_id)
    _page(current, source_id, page_id)
    lesson_id = _lesson_id(current)
    if (_page_state(current) != _page_state(row)
            or lesson_id is None or LESSON_ID.fullmatch(lesson_id) is None):
        return None
    return page_id, current, lesson_id


def _reuse_scanned_duplicate(client, source_id: str, row: Mapping, result: dict) -> dict:
    """Read back a single qualified duplicate; log reuse but not fake usage.

    The outcome is an immutable, no-mutation writer receipt; the actual
    applied-lesson metrics are calculated separately from verified CKR6/CKR7
    GitHub application receipts, never from duplicate title encounters.
    """
    snapshot = _read_stable_duplicate(client, source_id, row)
    # The scan already qualified the row, and the GET confirmed all properties.
    if snapshot is None:
        result.update(status="conflict", reason_code="duplicate-changed-before-reuse")
        return result
    page_id, current, lesson_id = snapshot
    revision = current["last_edited_time"]
    result.update(
        status="unchanged", reason_code="direct-duplicate-reused",
        readback_verified=True, page_id=page_id,
        lesson_id=lesson_id, revision=revision,
        follow_existing_lesson=True,
        reuse_log={
            "event": "direct-duplicate-encountered",
            "lesson_id": lesson_id,
            "source_revision": revision,
            "counted_as_applied": False,
            "application_receipt_required": True,
        },
        activation_prerequisites=activation_prerequisites(current),
    )
    return result


def _review_exact_duplicate(client, source_id: str, row: Mapping, lesson: Mapping,
                            result: dict, *, appeared: bool = False) -> dict:
    """Use the same bounded evidence projection for a stable exact-title conflict."""
    result.update(status="conflict", reason_code=(
        "lesson-appeared-before-create" if appeared else "existing-lesson-requires-reviewed-update-entry"
    ))
    try:
        snapshot = _read_stable_duplicate(client, source_id, row)
    except WriteBlocked:
        return result
    if snapshot is None:
        return result
    page_id, current, lesson_id = snapshot
    result.update(page_id=page_id, lesson_id=lesson_id, revision=current["last_edited_time"])
    if not appeared:
        try:
            identical = _values(current, lesson) == lesson
        except WriteBlocked:
            identical = False
        if identical:
            result.update(status="unchanged", reason_code="identical-canonical-content",
                          readback_verified=True, activation_prerequisites=activation_prerequisites(current))
            return result
    result.update(duplicate_lesson_ids=[lesson_id],
                  duplicate_evidence_reviews=[_duplicate_evidence_review(current, lesson, lesson_id)])
    return result


def _find_semantic_duplicates(client, source_id: str, lesson: Mapping) -> tuple[tuple[str, ...], list[dict], Mapping | None]:
    """Inspect one complete, capped canonical catalog snapshot; never mutate.

    Incomplete pagination, malformed identities, duplicates and schema drift
    all refuse before reservation. Returned IDs are canonical and bounded;
    raw Notion content never enters public receipts.
    """
    result = _require_complete_query(client.find_create_candidates(), "incomplete-duplicate-scan")
    rows = result.get("results")
    if type(rows) is not list or len(rows) > _MAX_DUPLICATE_ROWS:
        raise WriteBlocked("incomplete-duplicate-scan")
    reviews = {}
    direct_row = None
    seen_page_ids = set()
    seen_lesson_ids = set()
    for row in rows:
        page_id = _page(row, source_id)
        row_title = _values(row, ("Lesson Learned",))["Lesson Learned"]
        lesson_id = _lesson_id(row)
        if (
            page_id in seen_page_ids
            or lesson_id is None
            or LESSON_ID.fullmatch(lesson_id) is None
            or lesson_id in seen_lesson_ids
        ):
            raise WriteBlocked("ambiguous-duplicate-scan")
        seen_page_ids.add(page_id)
        seen_lesson_ids.add(lesson_id)
        if _possible_same_lesson(lesson["Lesson Learned"], row_title):
            reviews[lesson_id] = _duplicate_evidence_review(row, lesson, lesson_id)
            if _direct_duplicate(row, lesson):
                direct_row = row
    if len(reviews) > 10:
        raise WriteBlocked("ambiguous-duplicate-scan")
    ordered = tuple(sorted(reviews, key=lambda value: int(value[3:])))
    return ordered, [reviews[lesson_id] for lesson_id in ordered], direct_row if len(ordered) == 1 else None


def _find_lesson_id(client, source_id: str, lesson_id: str) -> Mapping | None:
    match = LESSON_ID.fullmatch(lesson_id)
    if match is None:
        raise WriteBlocked("reviewed-target-lesson-mismatch")
    row = _single(client.find_lesson(int(match.group(1))), source_id)
    if row is not None and _lesson_id(row) != lesson_id:
        raise WriteBlocked("query-identity-mismatch")
    return row


def _check_schema(schema: object, source_id: str, lesson: Mapping, *,
                  extra_types: Mapping | None = None) -> None:
    if not isinstance(schema, Mapping) or notion_id(schema.get("id")) != source_id:
        raise WriteBlocked("schema-destination-mismatch")
    if any(schema.get(key) is True for key in ("archived", "is_archived", "in_trash")):
        raise WriteBlocked("inactive-data-source")
    raw = schema.get("properties")  # absent: refused as drift below
    expected = {**{name: WRITABLE_TYPES[name] for name in lesson},
                "Lesson ID": "unique_id", "Status": "select",
                **(extra_types or {})}
    if not isinstance(raw, Mapping) or any(
        not isinstance(raw.get(name), Mapping) or raw[name].get("type") != kind
        for name, kind in expected.items()
    ):
        raise WriteBlocked("live-schema-drift")
    # A select/multi-select value outside the live options would make Notion
    # create a new option: that is a schema change, never a routine write.
    for name, value in lesson.items():
        kind = WRITABLE_TYPES[name]
        if kind not in ("select", "multi_select"):
            continue
        options = raw[name].get(kind, {}).get("options")
        names = {item.get("name") for item in options or () if isinstance(item, Mapping)}
        wanted = value if kind == "multi_select" else (value,)
        if not names or any(item not in names for item in wanted):
            raise WriteBlocked("descriptive-option-not-in-live-schema")


def activation_prerequisites(page: Mapping) -> dict:
    """Report which CKR6-required fields are still missing on one canonical readback.

    A persisted lesson is not a retrievable lesson: the CKR6 reader needs Area,
    Learning Type, Status and a Source Link (without a usable one the lesson is
    only ``manual-review``), and retrieval needs Surface Before Work? checked.
    Status and Surface are owner-only (``PROTECTED_FIELDS``); the rest are
    reviewed catalog metadata.

    ``required_fields_present`` is a NECESSARY condition, never eligibility. It
    reads non-blank presence of those five fields only (Status as a ``select``,
    as the live schema requires). It still shows True for
    a present but unrecognized Area, Learning Type or Status, Status "Archived
    note", a Source Link the reader will not accept (anything but ``https://
    github.com/`` or a repo-relative governance path, or over 512 characters),
    and missing narrative fields the reader also needs. The reader alone decides
    eligibility; contract tests pin that it never selects a page this reports as
    incomplete. Nothing here is written or authorized.
    """
    props = page.get("properties") if isinstance(page, Mapping) else None
    props = props if isinstance(props, Mapping) else {}

    def selected(name: str) -> bool:
        prop = props.get(name)
        choice = prop.get("select") if isinstance(prop, Mapping) else None
        return isinstance(choice, Mapping) and type(choice.get("name")) is str and bool(choice["name"].strip())

    surface = props.get("Surface Before Work?")
    link = props.get("Source Link")
    present = {
        "Area": selected("Area"), "Learning Type": selected("Learning Type"), "Status": selected("Status"),
        "Source Link": isinstance(link, Mapping) and type(link.get("url")) is str and bool(link["url"].strip()),
        "Surface Before Work?": isinstance(surface, Mapping) and surface.get("checkbox") is True,
    }
    missing = [name for name, ok in present.items() if not ok]
    return {
        "required_fields_present": not missing,
        "missing_owner_activation": [name for name in missing if name in PROTECTED_FIELDS],
        "missing_reviewed_metadata": [name for name in missing if name not in PROTECTED_FIELDS],
    }


def _create_protected_fields_safe(page: Mapping, *, require_new: bool) -> bool:
    """A newly created lesson cannot acquire owner-only activation by accident.

    The live database may default Status to New; Surface remains false. An
    unexpected activated or malformed state cannot certify a routine write.
    This is NOT proof the page was created by this request.
    """
    props = page.get("properties")
    if not isinstance(props, Mapping):
        return False
    status = props.get("Status")
    surface = props.get("Surface Before Work?")
    if (not isinstance(status, Mapping) or status.get("type") != "select"
            or not isinstance(surface, Mapping) or surface.get("type") != "checkbox"
            or surface.get("checkbox") is not False):
        return False
    selection = status.get("select")
    # Only an explicit False lets a new page arrive with no Status; any other
    # policy value fails closed to the stricter New requirement.
    return (require_new is False and selection is None) or (
        isinstance(selection, Mapping) and selection.get("name") == "New"
    )


def _page_state(page: Mapping) -> tuple:
    """Compare write-relevant state, not volatile read-adapter request IDs."""
    return tuple(page.get(key) for key in (
        "id", "parent", "properties", "last_edited_time",
        "archived", "is_archived", "in_trash",
    ))


# Notion-managed properties may change as a side effect of a legitimate PATCH.
# Compare only the non-requested, owner-controlled properties.
_SERVER_DERIVED_TYPES = frozenset({"last_edited_time", "last_edited_by", "formula", "rollup"})


def _routine_properties_unchanged(before: Mapping, after: Mapping, lesson: Mapping) -> bool:
    """Allow derived-value recalculation, never a property identity/type change."""
    old = {key: value for key, value in before["properties"].items() if key not in lesson}
    new = {key: value for key, value in after["properties"].items() if key not in lesson}
    if old.keys() != new.keys():
        return False
    for key, previous in old.items():
        current = new[key]
        if (isinstance(previous, Mapping) and isinstance(current, Mapping)
                and previous.get("type") in _SERVER_DERIVED_TYPES
                and current.get("type") == previous.get("type")
                and current.get("id") == previous.get("id")):
            continue
        if current != previous:
            return False
    return True


def execute(request: AdmittedRequest, client, *, approved_draft=None, recheck_approval=None,
            recheck_update_approval=None) -> dict:
    """Consume owner admission under the existing policy, never infer authority.

    ``approved_draft`` is the exact text the owner approved on a merged PR. The
    approval is read again immediately before the permanent create reservation.
    """
    if approved_draft is not None:
        def reserve(_source_id):
            recheck_approval()
            client.reserve_create(request.request_id)

        return _execute_entry(client, request_id=request.request_id, comment_id=request.comment_id,
                              draft_lesson=approved_draft, reserve_draft=reserve, require_new_status=False)
    return _execute_entry(
        client, request_id=request.request_id, comment_id=request.comment_id,
        expected_lesson_id=request.expected_lesson_id, expected_revision=request.expected_revision,
        before_update=recheck_update_approval,
    )


def _execute_entry(client, *, request_id, comment_id=None, expected_lesson_id=None,
                   expected_revision=None, draft_lesson=None, reserve_draft=None,
                   require_reader_contract=False, before_draft_create=None,
                   require_new_status=True, before_update=None) -> dict:
    """Shared guarded writer; the optional protected draft routes are create-only.

    ``require_reader_contract`` is the caller's policy: only a route whose
    reviewed payload carries explicit applicability may demand it.
    ``require_new_status=False`` keeps the owner-command rule for a draft: the
    database sets no Status default, so a new page may have none.
    """
    result = {
        "request_id": request_id, "comment_id": comment_id,
        # Every return path sets reason_code, so it has no placeholder.
        "status": "blocked",
        "write_attempts": 0, "readback_verified": False,
        "page_id": None, "lesson_id": None, "revision": None,
        "activation_prerequisites": None,
    }
    try:
        if draft_lesson is None:
            if before_draft_create is not None:
                raise WriteBlocked("qa-draft-create-only")
            entry = entry_for(request_id)
        else:
            if expected_lesson_id is not None or expected_revision is not None or reserve_draft is None:
                raise WriteBlocked("qa-draft-create-only")
            entry = validate_entry({"target_lesson_id": None, "properties": draft_lesson})
        lesson, target = dict(entry["properties"]), entry["target_lesson_id"]
        if target != expected_lesson_id:
            raise WriteBlocked("reviewed-target-lesson-mismatch")
        source_id = notion_id(client.verify_binding())
        _check_schema(client.schema(), source_id, lesson)
        if target is not None:
            existing = _find_lesson_id(client, source_id, target)
            if existing is None:
                raise WriteBlocked("update-target-missing")
        else:
            existing = _find_title(client, source_id, lesson)
            if existing is not None and not _direct_duplicate(existing, lesson):
                return _review_exact_duplicate(client, source_id, existing, lesson, result)
            # A possible direct duplicate still needs a unique, complete
            # scan and a stable independent readback before reuse.
            possible, reviews, direct_row = _find_semantic_duplicates(client, source_id, lesson)
            if direct_row is not None:
                if existing is not None and _page_state(direct_row) != _page_state(existing):
                    result.update(status="conflict", reason_code="duplicate-changed-before-reuse")
                    return result
                return _reuse_scanned_duplicate(client, source_id, direct_row, result)
            if possible:
                result.update(reason_code="possible-semantic-duplicate",
                              duplicate_lesson_ids=list(possible), duplicate_evidence_reviews=reviews)
                return result
            if existing is not None:
                result.update(status="conflict", reason_code="duplicate-changed-before-reuse")
                return result
        page_id = None
        if existing is not None:
            page_id = _page(existing, source_id)
            existing = client.get_page(page_id)
            _page(existing, source_id, page_id)
            if _lesson_id(existing) != target:
                raise WriteBlocked("lesson-identity-changed")
            result.update(page_id=page_id, lesson_id=_lesson_id(existing),
                          revision=existing["last_edited_time"])
            added_supporting_refs = _check_evidence_append(existing, lesson)
            _check_legacy_links_kept(existing, lesson)
            if _values(existing, lesson, allow_old_cases=True) == lesson:
                if before_update is not None:
                    # Identical content still re-proves owner approval at
                    # the boundary; no PATCH occurs on this path (F6).
                    before_update()
                if before_update is not None and expected_revision != existing["last_edited_time"]:
                    result.update(status="conflict", reason_code="stale-revision-refused")
                    return result
                result.update(status="unchanged", reason_code="identical-canonical-content", readback_verified=True,
                              activation_prerequisites=activation_prerequisites(existing))
                return result
            if expected_revision != existing["last_edited_time"]:
                result.update(status="conflict", reason_code="stale-revision-refused")
                return result
            # Reacquire at the mutation boundary. Never overwrite a newer page.
            current = client.get_page(page_id)
            _page(current, source_id, page_id)
            if _page_state(current) != _page_state(existing):
                result.update(status="conflict", reason_code="page-changed-before-write")
                return result
        else:
            late = _find_title(client, source_id, lesson)
            if late is not None:
                return _review_exact_duplicate(client, source_id, late, lesson, result, appeared=True)
            # Close the read-only pre-reservation window; an ambiguous page
            # must never be resolved by POST or a force-rearmed tag.
            possible, reviews, direct_row = _find_semantic_duplicates(client, source_id, lesson)
            if direct_row is not None:
                return _reuse_scanned_duplicate(client, source_id, direct_row, result)
            if possible:
                result.update(reason_code="possible-semantic-duplicate",
                              duplicate_lesson_ids=list(possible), duplicate_evidence_reviews=reviews)
                return result
        intended = _lesson_properties(lesson)
        if page_id is None:
            # Durable, atomic create-once reservation BEFORE any Notion POST.
            # GitHub's fixed ref namespace is keyed by normalized reviewed
            # title, so another authorized request cannot race a lagging
            # Notion title index. A failed/previously held reservation refuses
            # with ZERO Notion attempts; never reuse or automatically release.
            if draft_lesson is None:
                client.reserve_create(request_id)
            else:
                reserve_draft(source_id)
            result["create_reservation_acquired"] = True
            # Keep the final protected check adjacent to the provider call,
            # and outside the block that reports an attempted write.
            if before_draft_create is not None:
                before_draft_create(source_id)
        if page_id is not None and before_update is not None:
            # Protected challenge-updates alone must reread the owner grant
            # adjacent to PATCH. A revoked/edited owner comment fails closed.
            before_update()
            newest = client.get_page(page_id)
            _page(newest, source_id, page_id)
            if _page_state(newest) != _page_state(current):
                result.update(status="conflict", reason_code="page-changed-before-write")
                return result
        # No automatic retry, including timeout/429/provider errors. Once a
        # write is attempted, uncertainty must never be reported as zero writes.
        result.update(write_attempts=1, status="uncertain", reason_code="write-or-readback-unconfirmed")
        # An update keeps its stable page identity unless its receipt names
        # another page. Any malformed receipt goes to recovery below.
        written = page_id
        try:
            receipt = client.update(page_id, intended) if page_id else client.create(intended)
            written = notion_id(receipt.get("id") if isinstance(receipt, Mapping) else None)
            if page_id is None:
                page_id = written
        except Exception:
            if page_id is None:
                # The POST may have committed. Do not retry it. A bounded,
                # single title lookup may recover a candidate page identity.
                try:
                    recovered = _find_title(client, source_id, lesson)
                    if recovered is None:
                        result["recovery_reason"] = "recovery-not-visible"
                        return result
                    page_id = _page(recovered, source_id)
                except WriteBlocked as exc:
                    result["recovery_reason"] = {
                        "ambiguous-lesson": "recovery-ambiguous",
                        "incomplete-reconciliation": "recovery-incomplete",
                        "page-destination-mismatch": "recovery-identity-invalid",
                        "query-identity-mismatch": "recovery-identity-invalid",
                        "inactive-page": "recovery-identity-invalid",
                    }.get(str(exc), "recovery-unavailable")
                    return result
                except Exception:
                    result["recovery_reason"] = "recovery-unavailable"
                    return result
                written = page_id
                # Recovered identity proves current state only, NOT causality.
                result["create_receipt_recovered"] = True
            else:
                # PATCH may have succeeded despite its missing response. The
                # original stable page identity permits a direct GET.
                result["update_receipt_recovered"] = True
        result["page_id"] = page_id
        readback = client.get_page(page_id)
        _page(readback, source_id, page_id)
        if existing is None and not _create_protected_fields_safe(readback, require_new=draft_lesson is not None and require_new_status):
            result.update(reason_code="protected-field-present-after-create")
            return result
        if written != page_id:
            result.update(reason_code="write-receipt-target-mismatch")
            return result
        if _values(readback, lesson) != lesson:
            result.update(reason_code="canonical-readback-mismatch")
            return result
        if require_reader_contract:
            from .relevance_qualification import reader_contract_accepts

            if not reader_contract_accepts(readback):
                result.update(reason_code="canonical-reader-contract-invalid")
                return result
        if existing is not None:
            if not _routine_properties_unchanged(existing, readback, lesson):
                result.update(reason_code="non-routine-property-changed")
                return result
        result.update(status="persisted", reason_code="exact-canonical-readback-confirmed",
                      readback_verified=True, lesson_id=_lesson_id(readback),
                      revision=readback["last_edited_time"],
                      activation_prerequisites=activation_prerequisites(readback))
        if target is not None and added_supporting_refs is not None:
            # This is a writer readback receipt, not proof of independent
            # verification or of the credibility of the new evidence.
            result["evidence_update"] = {
                "target_lesson_id": target,
                "added_supporting_source_links": list(added_supporting_refs),
                "primary_source_preserved": True,
                "independent_verification_required": True,
            }
    except WriteBlocked as exc:
        result["reason_code"] = str(exc)
    except Exception:
        result["reason_code"] = "provider-capability-or-read-unavailable"
    return result
