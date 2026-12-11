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

import os
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Mapping
from uuid import uuid4

from agent_memory_context_manager.lesson_activation_bridge import (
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

ReadExecutor = Callable[[Mapping[str, Any]], Mapping[str, Any]]
_SELECTED_LESSON_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}-[1-9][0-9]{0,8}")
_UTC_REVISION = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
)

_HTTP_FAILURE_RE = re.compile(r"^Notion API returned HTTP ([1-5][0-9]{2}):")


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
        message.startswith("Notion API returned invalid JSON:")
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

    notion = adapter if adapter is not None else NotionReadOnlyAdapter()
    source_id = resolved_data_source_id.strip()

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
        return _read_notion_output(notion, task)

    return LessonReadRouteResolution(
        status=LessonReadRouteStatus.CONFIGURED_CANONICAL_READER,
        execute_read=execute_read,
        reason_code="configured-canonical-reader",
    )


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



@dataclass(frozen=True, slots=True)
class BoundedExistingLessonCatalogue:
    """Host-only, read-only catalogue evidence for CKR5 duplicate review.

    A whole-data-source snapshot is marked complete ONLY when it fits the
    existing 25-record review budget. Larger, malformed, paginated, or
    inaccessible corpora hold their candidates for human review. This
    intentionally never mistakes a truncated query for a complete set.
    """

    _execute_read: ReadExecutor

    def __post_init__(self) -> None:
        if not callable(self._execute_read):
            raise TypeError("canonical catalogue requires bound read executor")

    def __call__(self) -> tuple[list[dict[str, Any]], bool]:
        from agent_memory_context_manager.lesson_activation_bridge import normalize_lesson_row
        from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
        from .lesson_publication_review import MAX_EXISTING_LESSONS

        try:
            # Read one additional row so the review bound cannot silently
            # discard a duplicate. Never use offset-based pagination guesses.
            limit = MAX_EXISTING_LESSONS + 1
            raw = self._execute_read({
                "page_size": limit, "max_pages": 1, "max_results": limit,
            })
            if (not isinstance(raw, Mapping)
                    or raw.get("has_more") is not False
                    or raw.get("next_cursor") is not None
                    or type(raw.get("results")) is not list
                    or len(raw["results"]) > MAX_EXISTING_LESSONS):
                return [], False
            output = []
            seen = set()
            for row in raw["results"]:
                if (not isinstance(row, Mapping)
                        or row.get("object") != "page"
                        or row.get("archived", False) is not False
                        or row.get("in_trash", False) is not False):
                    return [], False
                lesson = normalize_lesson_row(row)
                if (type(lesson) is not LessonRecordEvidence
                        or lesson.lesson_id in seen):
                    return [], False
                seen.add(lesson.lesson_id)
                output.append({
                    "lesson_id": lesson.lesson_id,
                    "source_revision": lesson.source_revision,
                    "title": lesson.title,
                    "what_to_do_next_time": lesson.what_to_do_next_time,
                    "guardrail": lesson.guardrail,
                    "canonical_github_refs": list(lesson.canonical_github_refs),
                })
            return output, True
        except Exception:
            # Catalogue failure is NEVER evidence of an empty catalogue.
            return [], False


def bind_existing_lesson_catalogue(execute_read: ReadExecutor) -> BoundedExistingLessonCatalogue:
    """Reuse exactly the same canonical read executor as CKR6 selection."""
    return BoundedExistingLessonCatalogue(execute_read)


__all__ = [
    "LESSONS_LEARNED_DATA_SOURCE_ENV",
    "LessonReadRouteResolution",
    "LessonReadRouteStatus",
    "LessonReadUnavailableError",
    "SelectedLessonRowReader",
    "BoundedExistingLessonCatalogue",
    "bind_existing_lesson_catalogue",
    "bind_selected_lesson_row_reader",
    "build_lesson_read_executor",
    "resolve_lesson_read_route",
    "validate_selected_lesson_rows",
]
