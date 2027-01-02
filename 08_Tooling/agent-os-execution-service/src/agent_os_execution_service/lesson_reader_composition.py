"""Production composition for bounded read-only Lessons Learned retrieval (#2141 / #2331).

This module binds the existing Agent Memory CKR11 read-executor seam to the
Workflow Scheduler's canonical ``NotionReadOnlyAdapter``. It creates no Notion
client, credential path, write capability, selector, or persistence layer.
``NOTION_TOKEN`` remains owned by the existing adapter; this composition only
resolves the non-secret canonical data-source identity.

#2331 requires one additional distinction: absence of the source binding on the
*current execution surface* is route evidence, not proof that the canonical
Lessons Learned corpus is unavailable. ``resolve_lesson_read_route`` therefore
returns a small non-authorizing route projection while ``build_lesson_read_executor``
remains the compatibility wrapper used by existing callers.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Mapping
from unicodedata import category
from uuid import uuid4

from agent_memory_context_manager.lesson_activation_bridge import (
    _AREA_PROPERTY,
    _LESSON_ID_PROPERTY,
    _TITLE_PROPERTY,
    _rich_text_or_unique_id,
    _read_text_segments,
    _select_name,
    _title_text,
    build_known_reference_query,
    normalize_lesson_row,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
from workflow_scheduler.adapters.notion_readonly_adapter import (
    NotionReadOnlyAdapter,
    NotionReadOnlyAdapterError,
    data_source_query_bounds,
)
from workflow_scheduler.models import Task

LESSONS_LEARNED_DATA_SOURCE_ENV = "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"
LESSON_ACTIVATIONS_ENV = "AGENT_OS_LESSON_ACTIVATIONS_FILE"

ReadExecutor = Callable[[Mapping[str, Any]], Mapping[str, Any]]
_SELECTED_LESSON_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}-[1-9][0-9]{0,8}")
# The adapter interpolates this identity into a Notion API URL path.
# Only one bounded path segment is allowed, never a caller-selected route.
_DATA_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_UTC_REVISION = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
)

_HTTP_FAILURE_RE = re.compile(r"^Notion API returned HTTP ([1-5][0-9]{2}):")


_NOTION_READER_FAILURE_CODES = frozenset({
    # Codes already issued by _read_notion_output; never trust arbitrary
    # LessonReadUnavailableError arguments as public diagnostic data.
    "notion-malformed-pagination", "notion-malformed-response",
    "notion-malformed-output", "notion-adapter-contract-error",
    "notion-timeout", "notion-connection-error", "notion-read-failure",
    "lesson-read-runtime-error", "notion-response-byte-budget-exceeded",
    "notion-snapshot-incomplete", "lesson-activation-records-unavailable",
})

class LessonReadUnavailableError(RuntimeError):
    """The existing read-only Notion surface could not return lesson rows.

    The exception message is always one finite sanitized reason code. Raw
    provider text is deliberately not propagated across the CKR6 boundary.
    """


def _notion_failure_code(message: object, fallback: str) -> str:
    """Map provider messages to stable reason codes without exposing the text."""
    if not isinstance(message, str):
        return fallback
    match = _HTTP_FAILURE_RE.match(message)
    if match:
        return f"notion-http-{match.group(1)}"
    if message == "Notion API response exceeded byte budget":
        return "notion-response-byte-budget-exceeded"
    if message == "Notion API snapshot response is incomplete":
        return "notion-snapshot-incomplete"
    if message.startswith("Notion API connection error:"):
        return "notion-connection-error"
    if message.startswith("Notion API request timed out:"):
        return "notion-timeout"
    if (
        message.startswith("Notion API pagination metadata is malformed")
        or message.startswith("Notion API set has_more without a valid opaque next_cursor")
    ):
        return "notion-malformed-pagination"
    if (
        message == "Notion API returned invalid JSON"
        or message.startswith("Notion API returned invalid JSON:")
        or message.startswith("Notion API returned a non-object JSON payload")
        or message.startswith("Notion API returned a malformed response")
        or message.startswith("Notion API response is missing required")
        or message.startswith("Notion API response 'results' contains a malformed")
    ):
        return "notion-malformed-response"
    if (
        message.startswith("Missing required payload field:")
        or message.startswith("Unsupported action:")
        or "must be between" in message
        or "must be an integer" in message
    ):
        return "notion-adapter-contract-error"
    return fallback


def _read_notion_output(notion: NotionReadOnlyAdapter, task: Task) -> Mapping[str, Any]:
    status = message = output = None
    try:
        result = notion.execute(task)
        if isinstance(result, Mapping):
            status = result.get("status")
            message = result.get("message")
            output = result.get("output")
    except TimeoutError:
        # Keep the preflight orchestrator's established typed classification.
        raise TimeoutError("request timed out") from None
    except ConnectionError:
        raise ConnectionError("connection failed") from None
    except Exception as exc:
        detail = exc.args[0] if len(exc.args) == 1 else None
        code = _notion_failure_code(detail, "lesson-read-runtime-error")
        raise LessonReadUnavailableError(code) from None

    if not isinstance(result, Mapping):
        raise LessonReadUnavailableError("notion-malformed-response")
    if type(status) is not str or status != "success":
        raise LessonReadUnavailableError(_notion_failure_code(message, "notion-read-failure"))
    if not isinstance(output, Mapping):
        raise LessonReadUnavailableError("notion-malformed-output")
    return output


class LessonReadRouteStatus(str, Enum):
    """Finite composition outcomes before CKR6 performs provider retrieval."""

    CONFIGURED_CANONICAL_READER = "configured-canonical-reader"
    CURRENT_SURFACE_UNBOUND = "current-surface-unbound"
    GOVERNED_ROUTE_REQUIRED = "governed-route-required"


@dataclass(frozen=True, slots=True)
class LessonReadRouteResolution:
    """Non-authorizing evidence about the canonical reader on this surface.

    ``CURRENT_SURFACE_UNBOUND`` deliberately does not mean that the canonical
    source is unavailable. It means only that this process cannot construct the
    already-canonical reader because its non-secret source identity is absent.
    """

    status: LessonReadRouteStatus
    execute_read: ReadExecutor | None
    reason_code: str
    canonical_source_unavailable: bool = False
    side_effects_performed: bool = False

    def __post_init__(self) -> None:
        if type(self.status) is not LessonReadRouteStatus:
            raise TypeError("status must be an exact LessonReadRouteStatus")
        if self.execute_read is not None and not callable(self.execute_read):
            raise TypeError("execute_read must be callable or None")
        if type(self.reason_code) is not str or not self.reason_code:
            raise ValueError("reason_code must be non-empty")
        if type(self.canonical_source_unavailable) is not bool:
            raise TypeError("canonical_source_unavailable must be an exact boolean")
        if type(self.side_effects_performed) is not bool:
            raise TypeError("side_effects_performed must be an exact boolean")
        if self.canonical_source_unavailable:
            raise ValueError("composition cannot prove canonical source unavailability")
        if self.side_effects_performed:
            raise ValueError("route resolution must perform no side effects")
        if self.status is LessonReadRouteStatus.CONFIGURED_CANONICAL_READER and self.execute_read is None:
            raise ValueError("configured canonical reader requires execute_read")
        if self.status in {LessonReadRouteStatus.CURRENT_SURFACE_UNBOUND, LessonReadRouteStatus.GOVERNED_ROUTE_REQUIRED} and self.execute_read is not None:
            raise ValueError("unbound route cannot expose execute_read")


def resolve_lesson_read_route(
    *,
    data_source_id: str | None = None,
    adapter: NotionReadOnlyAdapter | None = None,
    governed_route_available: bool = False,
) -> LessonReadRouteResolution:
    """Resolve the canonical reader without conflating local binding and source state."""

    if data_source_id is not None and type(data_source_id) is not str:
        raise TypeError("data_source_id must be a string or None")
    if type(governed_route_available) is not bool:
        raise TypeError("governed_route_available must be a boolean")

    resolved_data_source_id = (
        data_source_id
        if data_source_id is not None
        else os.environ.get(LESSONS_LEARNED_DATA_SOURCE_ENV)
    )
    if not resolved_data_source_id or not resolved_data_source_id.strip():
        if governed_route_available:
            return LessonReadRouteResolution(
                status=LessonReadRouteStatus.GOVERNED_ROUTE_REQUIRED,
                execute_read=None,
                reason_code="governed-github-route-required",
            )
        return LessonReadRouteResolution(
            status=LessonReadRouteStatus.CURRENT_SURFACE_UNBOUND,
            execute_read=None,
            reason_code="connector-surface-unavailable",
        )

    # Validate before creating the transport or interpolating into the URL.
    if _DATA_SOURCE_ID.fullmatch(resolved_data_source_id) is None:
        raise ValueError("data_source_id must be a bounded path-safe identifier")
    notion = adapter if adapter is not None else NotionReadOnlyAdapter()
    source_id = resolved_data_source_id

    def execute_read(query: Mapping[str, Any]) -> Mapping[str, Any]:
        if not isinstance(query, Mapping):
            raise TypeError("lesson query must be a mapping")

        action = "query_data_source"
        payload = dict(query)
        payload.update(action=action, data_source_id=source_id)
        payload.setdefault("page_size", 5)
        payload.setdefault("max_pages", 1)
        payload.setdefault("max_results", payload["page_size"])
        try:
            data_source_query_bounds(payload)
        except NotionReadOnlyAdapterError:
            raise LessonReadUnavailableError("notion-adapter-contract-error") from None

        # These synchronous reads are separate requests, not one queued task.
        identity = f"agent-os-lessons-learned-read-{uuid4().hex}"
        task = Task(
            id=identity,
            workflow_id="agent-os-lessons-learned",
            type="read",
            owner="agent-os-execution-service",
            action=action,
            idempotency_key=identity,
            payload=payload,
        )
        output = _read_notion_output(notion, task)
        if LESSON_ACTIVATIONS_ENV not in os.environ:
            return output
        try:
            # Imported here because this file must also load without its package.
            from .lesson_activation_barrier import hold_unwitnessed_lessons

            return hold_unwitnessed_lessons(output)
        except (ImportError, RuntimeError):
            raise LessonReadUnavailableError("lesson-activation-records-unavailable") from None

    return LessonReadRouteResolution(
        status=LessonReadRouteStatus.CONFIGURED_CANONICAL_READER,
        execute_read=execute_read,
        reason_code="configured-canonical-reader",
    )


_CONNECTOR_TIME = re.compile(
    r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}):\d{2}(?:\.\d+)?(?:Z|\+00:00)"
)
_MAX_CONNECTOR_ROWS = 25


def _connector_text(value: object, kind: str = "rich_text") -> dict[str, Any]:
    if value is not None and type(value) is not str:
        raise LessonReadUnavailableError("connector-rows-invalid")
    items = [{"plain_text": value}] if value else []
    return {"type": kind, kind: items}


def _connector_page(row: object) -> tuple[str, dict[str, Any]]:
    """One connector row as the page shape the canonical row validation reads."""
    if not isinstance(row, Mapping):
        raise LessonReadUnavailableError("connector-rows-invalid")
    identity = row.get("Lesson ID")
    if type(identity) is int:
        identity = f"LL-{identity}"
    if type(identity) is not str or not _SELECTED_LESSON_ID.fullmatch(identity):
        raise LessonReadUnavailableError("connector-rows-invalid")
    applies = row.get("Applies To") or []
    if type(applies) is str:
        try:
            applies = json.loads(applies)
        except ValueError:
            raise LessonReadUnavailableError("connector-rows-invalid") from None
    if type(applies) is not list:
        raise LessonReadUnavailableError("connector-rows-invalid")
    cases = row.get("Supporting Cases") or ""
    if type(cases) is not str:
        raise LessonReadUnavailableError("connector-rows-invalid")
    edited = row.get("Last Edited")
    stamp = _CONNECTOR_TIME.fullmatch(edited) if type(edited) is str else None
    surface = row.get("Surface Before Work?")
    select = lambda name: {"type": "select", "select": {"name": row.get(name)}}
    return identity, {
        "object": "page",
        "url": row.get("url"),
        # The Notion API reports last_edited_time to the minute; connectors add seconds.
        "last_edited_time": f"{stamp[1]}T{stamp[2]}:00.000Z" if stamp else "",
        "properties": {
            "Lesson ID": _connector_text(identity),
            "Lesson Learned": _connector_text(row.get("Lesson Learned"), "title"),
            "Status": select("Status"),
            "Area": select("Area"),
            "Learning Type": select("Learning Type"),
            "Surface Before Work?": {
                "type": "checkbox",
                "checkbox": {"__YES__": True, "__NO__": False}.get(surface, surface)
                if type(surface) is str else surface,
            },
            "Applies To": {"type": "multi_select",
                           "multi_select": [{"name": name} for name in applies]},
            "Source Link": {"type": "url", "url": row.get("Source Link")},
            "Supporting Source Links": _connector_text(row.get("Supporting Source Links")),
            "Supporting Cases": {"type": "rich_text", "rich_text": (
                [{"type": "text", "text": {"content": cases}, "plain_text": cases}]
                if cases else [])},
            "What To Do Next Time": _connector_text(row.get("What To Do Next Time")),
            "Guardrail": _connector_text(row.get("Guardrail")),
        },
    }


def bind_connector_lesson_rows(payload: object) -> Callable[[str], tuple[Mapping[str, Any], ...]]:
    """Rows a calling agent read through its own Notion connector.

    Takes a connector query result (``{"results": [...]}`` or the row list)
    keyed by the data source's column names. It adds no trust: callers pass it
    to ``resolve_guidance``, which requires the selection's exact revision and
    guidance digest, so edited, truncated or invented text is refused.
    """
    rows = payload.get("results") if isinstance(payload, Mapping) else payload
    if type(rows) is not list or not rows or len(rows) > _MAX_CONNECTOR_ROWS:
        raise LessonReadUnavailableError("connector-rows-invalid")
    pages: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        identity, page = _connector_page(row)
        pages.setdefault(identity, []).append(page)

    def fetch(lesson_id: str) -> tuple[Mapping[str, Any], ...]:
        return tuple(pages.get(lesson_id, ()))

    return fetch


def build_lesson_read_executor(
    *,
    data_source_id: str | None = None,
    adapter: NotionReadOnlyAdapter | None = None,
) -> ReadExecutor | None:
    """Compatibility wrapper returning only the canonical CKR11 read executor."""

    return resolve_lesson_read_route(
        data_source_id=data_source_id,
        adapter=adapter,
    ).execute_read


@dataclass(frozen=True)
class LessonCategoryHit:
    """Display metadata only; never CKR6 selection or CKR5 catalogue evidence."""

    lesson_id: str
    title: str
    area: str


def _complete_lesson_rows(raw: object, *, max_results: int) -> list[Any] | None:
    if (
        not isinstance(raw, Mapping)
        or raw.get("has_more") is not False
        or raw.get("next_cursor") is not None
        or type(rows := raw.get("results")) is not list
        or len(rows) > max_results
    ):
        return None
    return rows


def _lesson_page(row: object) -> bool:
    return (
        isinstance(row, Mapping)
        and row.get("object") == "page"
        and row.get("archived", False) is False
        and row.get("in_trash", False) is False
    )


def preview_lessons_by_area(
    *areas: str, execute_read: ReadExecutor | None = None,
) -> tuple[LessonCategoryHit, ...]:
    """Browse exact Notion Area labels, e.g. Testing OR Governance.

    Use an explicit area selection, not task prose. New labels need no code
    changes for browsing. No preview result is an applicability decision,
    complete-catalogue result, or grant. A partial preview raises rather than
    masquerading as an empty search. The canonical reader owns pagination.
    """
    if not 1 <= len(areas) <= 16 or any(
        type(area) is not str
        or not 1 <= len(area) <= 100
        or area != area.strip()
        or any(category(char).startswith("C") for char in area)
        for area in areas
    ):
        raise ValueError("choose 1 to 16 exact Notion Area labels")
    selected = tuple(dict.fromkeys(areas))
    filters = [
        {"property": _AREA_PROPERTY, "select": {"equals": area}} for area in selected
    ]
    page_size, max_pages = 100, 20
    max_results = page_size * max_pages
    read = execute_read if execute_read is not None else build_lesson_read_executor()
    if read is None:
        raise LessonReadUnavailableError("category-preview-reader-unavailable")
    # Do not pass task details, source overrides, or arbitrary query objects.
    raw = read({
        "filter": filters[0] if len(filters) == 1 else {"or": filters},
        "page_size": page_size,
        "max_pages": max_pages,
        "max_results": max_results,
    })
    rows = _complete_lesson_rows(raw, max_results=max_results)
    if rows is None:
        raise LessonReadUnavailableError("category-preview-incomplete")
    hits: dict[str, LessonCategoryHit] = {}
    for row in rows:
        if not _lesson_page(row) or not isinstance(props := row.get("properties"), Mapping):
            raise LessonReadUnavailableError("category-preview-invalid-row")
        lesson_id = _rich_text_or_unique_id(props.get(_LESSON_ID_PROPERTY))
        title = _title_text(props.get(_TITLE_PROPERTY))
        area_property = props.get(_AREA_PROPERTY)
        area = _select_name(area_property)
        if (
            lesson_id is None or not _SELECTED_LESSON_ID.fullmatch(lesson_id)
            or title is None or area is None or area not in selected
            or area_property.get("type") != "select"
            or lesson_id in hits
        ):
            raise LessonReadUnavailableError("category-preview-invalid-row")
        hits[lesson_id] = LessonCategoryHit(lesson_id, title, area)
    return tuple(hits.values())


def validate_selected_lesson_rows(lesson_id: str, rows: object) -> LessonRecordEvidence | None:
    """Accept an empty result or exactly one active page for this selected ID."""
    if type(rows) not in (list, tuple):
        raise LessonReadUnavailableError("selected-lesson-output-invalid")
    if not rows:
        return None
    if len(rows) != 1:
        raise LessonReadUnavailableError("selected-lesson-nonunique")
    row = rows[0]
    if not isinstance(row, Mapping) or row.get("object") != "page":
        raise LessonReadUnavailableError("selected-lesson-row-invalid")
    if row.get("archived", False) is not False or row.get("in_trash", False) is not False:
        raise LessonReadUnavailableError("selected-lesson-inactive")
    lesson = normalize_lesson_row(row)
    if not isinstance(lesson, LessonRecordEvidence):
        raise LessonReadUnavailableError("selected-lesson-row-invalid")
    if lesson.lesson_id != lesson_id:
        raise LessonReadUnavailableError("selected-lesson-identity-mismatch")
    if not _UTC_REVISION.fullmatch(lesson.source_revision):
        raise LessonReadUnavailableError("selected-lesson-revision-invalid")
    try:
        datetime.fromisoformat(lesson.source_revision)
    except ValueError:
        raise LessonReadUnavailableError("selected-lesson-revision-invalid") from None
    return lesson


@dataclass(frozen=True, slots=True)
class SelectedLessonRowReader:
    """Canonical bounded readback, constructed by the trusted host."""

    _execute_read: ReadExecutor

    def __post_init__(self) -> None:
        if not callable(self._execute_read):
            raise TypeError("selected lesson reader requires a bound read executor")

    @property
    def execute_read(self) -> ReadExecutor:
        """The same canonical read, for the complete catalogue a lesson session previews."""
        return self._execute_read

    def __call__(self, lesson_id: str) -> tuple[Mapping[str, Any], ...]:
        if type(lesson_id) is not str or not _SELECTED_LESSON_ID.fullmatch(lesson_id):
            raise LessonReadUnavailableError("selected-lesson-id-invalid")
        query = build_known_reference_query((lesson_id,))
        query.update(page_size=2, max_pages=1, max_results=2)
        raw = self._execute_read(query)
        if not isinstance(raw, Mapping):
            raise LessonReadUnavailableError("selected-lesson-output-invalid")
        if raw.get("has_more") is not False or "next_cursor" not in raw or raw["next_cursor"] is not None:
            raise LessonReadUnavailableError("selected-lesson-pagination-incomplete")
        rows = raw.get("results")
        if not isinstance(rows, list):
            raise LessonReadUnavailableError("selected-lesson-output-invalid")
        validate_selected_lesson_rows(lesson_id, rows)
        return tuple(rows)


def bind_selected_lesson_row_reader(execute_read: ReadExecutor) -> SelectedLessonRowReader:
    """Bind the trusted host's existing canonical read executor for guidance."""
    return SelectedLessonRowReader(execute_read)




def _duplicate_review_status(prop: Any) -> tuple[bool, str | None]:
    """Return ``(usable, name)`` for the Status of an existing lesson.

    A known Status option is usable. So is a well-formed *unset* select
    (``{"type": "select", "select": null}``): the canonical writer treats an
    existing page with no Status as a valid dormant state, and activation
    already skips it. Duplicate screening must still compare against it, or a
    copy of a dormant lesson could never be detected. Anything else (a missing
    property, another type, an unknown option or a malformed value) stays
    unusable so it can never become catalogue evidence.
    """
    from agent_memory_context_manager.lesson_activation_bridge import _STATUS_VOCABULARY

    if (isinstance(prop, Mapping) and prop.get("type") == "select"
            and "select" in prop and prop["select"] is None):
        return True, None
    name = _select_name(prop)
    return name in _STATUS_VOCABULARY, name


def _duplicate_review_title(prop: Any) -> str | None:
    """Read a historical title at the trusted comparison bound, not the 512-char activation bound.

    Reuse the canonical bounded rich-text segment parser; never truncate a
    title or widen selected-lesson activation and caller-supplied input limits.
    """
    from .lesson_publication_review import MAX_FIELD_CHARS

    if not isinstance(prop, Mapping) or prop.get("type") != "title":
        return None
    title = _read_text_segments(prop.get("title"))
    return title if title is not None and len(title) <= MAX_FIELD_CHARS else None


def _duplicate_review_summary(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Parse only the evidence needed to compare an existing lesson for duplication.

    Activation eligibility and duplicate screening are different contracts:
    an old lesson with a missing Area, Learning Type, Applies To, Surface Before
    Work or Supporting Cases field may still be a prior duplicate. Reuse the
    canonical Notion field parsers instead of demanding activation eligibility.

    Identity, revision, status, title and BOTH guidance fields remain
    mandatory. Status may be a known option or a well-formed unset select (a
    dormant lesson, never archived). A malformed comparison field must never
    be treated as an absent lesson or as proof of novelty.
    """
    from agent_memory_context_manager.lesson_activation_bridge import (
        _guidance_text, _github_source_link, _supporting_source_links,
    )
    from .lesson_publication_review import LESSON_ID, REVISION, MAX_FIELD_CHARS

    props = row.get("properties")
    if not isinstance(props, Mapping):
        return None
    identity = _rich_text_or_unique_id(props.get(_LESSON_ID_PROPERTY))
    revision = row.get("last_edited_time")
    title = _duplicate_review_title(props.get(_TITLE_PROPERTY))
    status_usable, status = _duplicate_review_status(props.get("Status"))
    next_time, next_state = _guidance_text(props.get("What To Do Next Time"))
    guardrail, guardrail_state = _guidance_text(props.get("Guardrail"))
    if (
        type(identity) is not str or LESSON_ID.fullmatch(identity) is None
        or type(revision) is not str or REVISION.fullmatch(revision) is None
        or type(title) is not str or not title.strip()
        or not status_usable
        or next_state != "ok" or guardrail_state != "ok"
        or type(next_time) is not str or type(guardrail) is not str
        or any(len(value) > MAX_FIELD_CHARS for value in (title, next_time, guardrail))
    ):
        return None

    primary = _github_source_link(props.get("Source Link"))
    supporting, _dropped = _supporting_source_links(
        props.get("Supporting Source Links"), primary,
    )
    return {
        "lesson_id": identity,
        "source_revision": revision,
        "title": title,
        "what_to_do_next_time": next_time,
        "guardrail": guardrail,
        "canonical_github_refs": list((primary,) + supporting) if primary else [],
        "archived": status == "Archived note",
    }


@dataclass(frozen=True, slots=True)
class BoundedExistingLessonCatalogue:
    """Host-only, read-only catalogue evidence for CKR5 duplicate review.

    The canonical adapter follows provider cursors, stopping at the terminal
    page or its safety budget. A partial or malformed scan cannot prove novelty.
    """

    _execute_read: ReadExecutor

    def __post_init__(self) -> None:
        if not callable(self._execute_read):
            raise TypeError("canonical catalogue requires bound read executor")

    def __call__(self) -> tuple[list[dict[str, Any]], bool]:
        """Preserve the original two-field trusted-catalogue callback contract."""
        rows, complete, _reason = self.inspect()
        return rows, complete

    def inspect(self) -> tuple[list[dict[str, Any]], bool, str]:
        """Return bounded, content-free diagnostic evidence alongside the verdict.

        Never expose provider messages, row contents, cursors, IDs or offsets.
        A diagnostic must never turn an incomplete scan into a complete one.
        """
        from .lesson_publication_review import MAX_TRUSTED_EXISTING_LESSONS, MAX_FIELD_CHARS

        try:
            # Keep the single canonical paginated CKR11 read and its safety bounds.
            raw = self._execute_read({
                "page_size": 100, "max_pages": 20, "max_results": MAX_TRUSTED_EXISTING_LESSONS,
            })
            if not isinstance(raw, Mapping) or type(raw.get("results")) is not list:
                return [], False, "catalogue-response-malformed"
            if len(raw["results"]) > MAX_TRUSTED_EXISTING_LESSONS:
                return [], False, "catalogue-result-budget-exceeded"
            if raw.get("has_more") is True:
                if not isinstance(raw.get("next_cursor"), str) or not raw["next_cursor"]:
                    return [], False, "catalogue-pagination-malformed"
                return [], False, "catalogue-pagination-incomplete"
            if _complete_lesson_rows(raw, max_results=MAX_TRUSTED_EXISTING_LESSONS) is None:
                return [], False, "catalogue-pagination-malformed"

            output = []
            seen = set()
            for row in raw["results"]:
                # Physically archived records still enter the duplicate scan.
                if (not isinstance(row, Mapping) or row.get("object") != "page"
                        or ("archived" in row and type(row["archived"]) is not bool)
                        or ("is_archived" in row and type(row["is_archived"]) is not bool)):
                    return [], False, "catalogue-row-malformed"
                if row.get("in_trash", False) is not False:
                    return [], False, "catalogue-row-trashed"
                lesson = _duplicate_review_summary(row)
                if lesson is None:
                    return [], False, "catalogue-row-unusable"
                if lesson["lesson_id"] in seen:
                    return [], False, "catalogue-duplicate-identity"
                seen.add(lesson["lesson_id"])
                # _duplicate_review_summary already required the properties mapping.
                props = row["properties"]
                cause = None
                if "Root Cause" in props:
                    root = props["Root Cause"]
                    if not isinstance(root, Mapping) or root.get("type") != "rich_text":
                        return [], False, "catalogue-root-cause-malformed"
                    rich_text = root.get("rich_text")
                    if rich_text == []:
                        # Notion represents an intentionally unset optional
                        # rich-text property with a well-formed empty array.
                        cause = None
                    else:
                        cause = _read_text_segments(rich_text)
                        if cause is None or len(cause) > MAX_FIELD_CHARS:
                            return [], False, "catalogue-root-cause-malformed"
                output.append({
                    **lesson,
                    "root_cause": cause,
                    # Both provider flags, if present, were type-checked above.
                    "archived": bool(lesson["archived"] or row.get("archived") is True
                                     or row.get("is_archived") is True),
                })
            return output, True, "catalogue-complete"
        except TimeoutError:
            return [], False, "catalogue-provider-timeout"
        except ConnectionError:
            return [], False, "catalogue-provider-connection-error"
        except LessonReadUnavailableError as exc:
            # The canonical adapter has already removed provider text. Retain
            # only its finite known codes, never an arbitrary exception string.
            code = exc.args[0] if len(exc.args) == 1 else None
            if type(code) is str and (
                code in _NOTION_READER_FAILURE_CODES
                or re.fullmatch(r"notion-http-[1-5][0-9]{2}", code)
            ):
                return [], False, code
            return [], False, "catalogue-provider-unavailable"
        except Exception:
            return [], False, "catalogue-reader-error"


def bind_existing_lesson_catalogue(execute_read: ReadExecutor) -> BoundedExistingLessonCatalogue:
    """Reuse exactly the same canonical read executor as CKR6 selection."""
    return BoundedExistingLessonCatalogue(execute_read)


__all__ = [
    "LESSONS_LEARNED_DATA_SOURCE_ENV",
    "LessonReadRouteResolution",
    "LessonReadRouteStatus",
    "LessonReadUnavailableError",
    "LessonCategoryHit",
    "preview_lessons_by_area",
    "SelectedLessonRowReader",
    "BoundedExistingLessonCatalogue",
    "bind_connector_lesson_rows",
    "bind_existing_lesson_catalogue",
    "bind_selected_lesson_row_reader",
    "build_lesson_read_executor",
    "resolve_lesson_read_route",
    "validate_selected_lesson_rows",
]

