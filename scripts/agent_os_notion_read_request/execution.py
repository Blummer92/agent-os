"""Bounded execution seam for one admitted #2283 Notion read.

This module composes the existing governed Agent OS read-only path. It does not
model or depend on a native/direct ChatGPT Notion connector.

- #2282 owns the bounded read-only action boundary;
- #980 owns request-sensitive read planning;
- #971 owns relation-first Visual Asset Library retrieval;
- #975 owns provider-neutral evidence assembly;
- #973 owns currentness, conflict, and authority resolution;
- #936 owns the read-only Notion adapter and the ``NOTION_TOKEN`` contract.

No Notion client, curriculum context engine, asset registry, cache, queue,
scheduler, retry loop, or source of truth is created here. Routine reads never
require GCE: the injected executor is supplied by the GitHub-controlled job.
"""

from __future__ import annotations

import re
from typing import Callable, Mapping

from instructional_workflow_contracts.common import thaw_json
from instructional_workflow_contracts.current_curriculum_state import (
    resolve_current_curriculum_state,
)
from navigation_registry.connectors.base import ConnectorError
from navigation_registry.connectors.curriculum_execution_surface_router import (
    FALLBACK_ROUTE,
    MAX_RESULTS,
    READ_ONLY_ACTIONS,
    CurriculumSurfaceError,
    _relation_filter,
    build_scheduler_fallback_read_executor,
    retrieve_curriculum_evidence,
)
from navigation_registry.connectors.scheduler_notion_evidence import (
    SchedulerNotionEvidenceAdapter,
)

from .admission import build_curriculum_read_request
from .models import (
    CanonicalUnitBinding,
    NotionReadAdmission,
    NotionReadCatalog,
    NotionReadRequestError,
    NotionReadSource,
)
from .projection import LESSON_UNIT_RELATION_PROPERTY, validate_lesson_unit_identity

SchedulerTaskExecutorFactory = Callable[[], Callable[[Mapping[str, object]], object]]

_NOTION_UUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


def _notion_identity_key(value: str) -> str:
    """Normalize only Notion UUID formatting while preserving non-UUID identities."""
    compact = value.replace("-", "").casefold()
    return compact if _NOTION_UUID_HEX_RE.fullmatch(compact) else value


def _same_notion_identity(observed: str, expected: str) -> bool:
    return _notion_identity_key(observed) == _notion_identity_key(expected)


def execute_admitted_notion_read(
    admission: NotionReadAdmission,
    *,
    catalog: NotionReadCatalog,
    scheduler_task_executor_factory: SchedulerTaskExecutorFactory,
    current_context: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Run one admitted bounded read and return normalized #973 state evidence."""
    if not isinstance(admission, NotionReadAdmission):
        raise NotionReadRequestError("admission evidence is required")
    if admission.status != "admitted" or admission.secret_dispatch_authorized is not True:
        raise NotionReadRequestError(
            "secret-bearing dispatch requires an admitted #2283 request"
        )
    if not callable(scheduler_task_executor_factory):
        raise NotionReadRequestError("scheduler task executor factory must be callable")

    unit = catalog.canonical_unit(str(admission.canonical_unit_key))
    if unit is None or not unit.dispatchable:
        raise NotionReadRequestError("canonical unit binding is not dispatchable")

    request = build_curriculum_read_request(str(admission.request_class))

    def resolve_identity(logical_source: str) -> dict[str, object]:
        binding = catalog.source(logical_source)
        if binding is None or not binding.dispatchable:
            raise NotionReadRequestError(
                f"logical source is not an approved binding: {logical_source!r}"
            )
        return {
            "logical_source": binding.logical_source,
            "data_source_id": binding.data_source_id,
            "human_review_required": False,
        }

    execute_task = _bounded_read_task_executor(
        scheduler_task_executor_factory(), require_complete_query=True,
    )
    unit_status = _resolve_live_unit_status(unit, execute_task)
    execute_read = build_scheduler_fallback_read_executor(
        execute_scheduler_task=execute_task
    )

    routed = retrieve_curriculum_evidence(
        request=request,
        canonical_unit={
            "stable_id": unit.stable_id,
            "status": unit_status,
            "provider_page_id": unit.provider_page_id,
        },
        resolve_identity=resolve_identity,
        execute_read=execute_read,
        current_context=current_context,
    )

    packet = routed["curriculum_evidence"]
    state = resolve_current_curriculum_state(packet)
    if state.record is None:
        raise NotionReadRequestError("bounded read produced no #973 state record")

    return {
        "read_route": routed["read_route"],
        "expected_read_route": FALLBACK_ROUTE,
        "state_status": state.status.value,
        "state_payload": thaw_json(state.record.payload),
    }


def execute_destination_verification(
    admission: NotionReadAdmission,
    *,
    scheduler_task_executor_factory: SchedulerTaskExecutorFactory,
) -> dict[str, object]:
    """Verify one fixed Notion page identity without publishing page content."""
    if admission.status != "admitted" or admission.secret_dispatch_authorized is not True:
        raise NotionReadRequestError("destination verification requires admitted evidence")
    if admission.request_class != "destination-verification":
        raise NotionReadRequestError("destination verification request class required")
    if not admission.fixed_page_id or not admission.expected_title:
        raise NotionReadRequestError("fixed destination binding is incomplete")

    execute_task = _bounded_read_task_executor(scheduler_task_executor_factory())
    result = execute_task({"action": "get_page", "page_id": admission.fixed_page_id})
    resource = SchedulerNotionEvidenceAdapter().from_scheduler_result("get_page", result)
    if isinstance(resource, ConnectorError):
        raise NotionReadRequestError(f"destination evidence is unavailable: {resource.message}")
    if not _same_notion_identity(resource.canonical_id, admission.fixed_page_id):
        raise NotionReadRequestError("destination identity mismatch")

    title_matches = resource.display_name == admission.expected_title
    public_url = resource.metadata.get("public_url")
    archived = resource.metadata.get("archived")
    raw_output = resource.metadata.get("raw_scheduler_output")
    in_trash = raw_output.get("in_trash") if isinstance(raw_output, Mapping) else None
    return {
        "destination_id": admission.fixed_page_id,
        "expected_title": admission.expected_title,
        "observed_title": resource.display_name,
        "title_matches": title_matches,
        "reachable": True,
        "archived": archived,
        "in_trash": in_trash,
        "public_url_present": bool(public_url),
        "last_edited_time": resource.metadata.get("last_edited_time"),
        "write_allowed": False,
        "production_authorized": False,
        "sharing_evidence_scope": "public-url-only",
    }


def _bounded_read_task_executor(
    execute_task: object, *, require_complete_query: bool = False,
) -> Callable[[Mapping[str, object]], object]:
    """Refuse any action outside the inherited #2282 read-only bound."""
    if not callable(execute_task):
        raise NotionReadRequestError("scheduler task executor must be callable")

    def execute(payload: Mapping[str, object]) -> object:
        action = payload.get("action") if isinstance(payload, Mapping) else None
        if action not in READ_ONLY_ACTIONS:
            raise NotionReadRequestError(
                f"action is outside the bounded read surface: {action!r}"
            )
        result = execute_task(payload)
        if isinstance(result, Mapping) and str(result.get("status") or "").strip().lower() == "success":
            if result.get("error") is not None:
                raise NotionReadRequestError("execution-returned-non-success")
            if require_complete_query and action == "query_data_source":
                output = result.get("output")
                if not isinstance(output, Mapping) or output.get("has_more") is not False or (
                    output.get("next_cursor") is not None
                    or not isinstance(output.get("results"), list)
                    or len(output["results"]) > payload["max_results"]
                ):
                    raise NotionReadRequestError("visual-asset query completeness is unproven")
        return result

    return execute


def _resolve_live_unit_status(
    unit: CanonicalUnitBinding,
    execute_task: Callable[[Mapping[str, object]], object],
) -> str:
    """Resolve the canonical unit's #973 status from live evidence."""
    result = execute_task({"action": "get_page", "page_id": unit.provider_page_id})
    resource = SchedulerNotionEvidenceAdapter().from_scheduler_result("get_page", result)
    if isinstance(resource, ConnectorError):
        raise NotionReadRequestError(
            f"canonical unit evidence is unavailable: {resource.message}"
        )
    if not _same_notion_identity(resource.canonical_id, unit.provider_page_id):
        raise NotionReadRequestError("canonical unit identity mismatch")

    if resource.metadata.get("archived") is True:
        return "archived"
    if resource.human_review_required:
        return "human-review-required"
    return "active"


def execute_source_schema(
    admission: NotionReadAdmission,
    *,
    catalog: NotionReadCatalog,
    scheduler_task_executor_factory: SchedulerTaskExecutorFactory,
) -> dict[str, object]:
    """Read one catalog-declared source schema through the bounded read surface.

    The governed plan is exactly one ``get_data_source`` step against the
    admission-bound logical source: no filter step exists, so the #3476
    coursewide guard is bypassed by construction rather than relaxed. The
    ``_bounded_read_task_executor`` still enforces the inherited #2282 action
    allowlist around the dispatch.

    The adapter output is returned unprojected; the projection module owns the
    public surface and selects only property id/name/type triples from it.
    """
    if not isinstance(admission, NotionReadAdmission):
        raise NotionReadRequestError("admission evidence is required")
    if admission.status != "admitted" or admission.secret_dispatch_authorized is not True:
        raise NotionReadRequestError("secret-bearing dispatch requires an admitted #2283 request")
    if admission.request_class != "source-schema":
        raise NotionReadRequestError("source-schema request class required")
    if not callable(scheduler_task_executor_factory):
        raise NotionReadRequestError("scheduler task executor factory must be callable")
    if len(admission.required_logical_sources) != 1:
        raise NotionReadRequestError(
            "source-schema admission must bind exactly one logical source"
        )

    logical_source = admission.required_logical_sources[0]
    binding = catalog.source(logical_source)
    if binding is None or not binding.dispatchable:
        raise NotionReadRequestError(
            f"logical source is not an approved binding: {logical_source!r}"
        )

    execute_task = _bounded_read_task_executor(scheduler_task_executor_factory())
    result = execute_task(
        {"action": "get_data_source", "data_source_id": binding.data_source_id}
    )
    if not isinstance(result, Mapping):
        raise NotionReadRequestError("Notion adapter returned malformed task evidence")
    if str(result.get("status") or "").strip().lower() != "success":
        raise NotionReadRequestError(
            f"source schema read was not successful: {result.get('status')!r}"
        )
    output = result.get("output")
    if not isinstance(output, Mapping):
        raise NotionReadRequestError("source schema output is not a mapping")
    observed_id = output.get("id")
    if not isinstance(observed_id, str) or not _same_notion_identity(observed_id, binding.data_source_id):
        raise NotionReadRequestError("source schema identity mismatch")
    properties = output.get("properties")
    if not isinstance(properties, Mapping):
        raise NotionReadRequestError("source schema output is missing properties")
    return {
        "logical_source": logical_source,
        "properties": properties,
    }


#: #3580: lesson reads use the existing #936 adapter's own bounded pagination
#: (``max_pages``/``max_results``/``next_cursor``); no second pagination loop
#: exists here. At most ``MAX_RESULTS`` lessons are published. The adapter is
#: asked for one record more than that, so reaching its bound always means the
#: unit holds more lessons than may be published: completeness is proven only
#: when the adapter stops below its bound with ``has_more`` false.
_LESSON_PAGE_SIZE = MAX_RESULTS
_LESSON_MAX_PAGES = 5
_LESSON_ADAPTER_MAX_RESULTS = MAX_RESULTS + 1


def resolve_lesson_unit_page_id(catalog: NotionReadCatalog, canonical_unit_key: object) -> str:
    """Return the verified dashed page id of the admitted canonical unit.

    This is the existing catalog lookup applied strictly, not a new resolver:
    exactly one catalog unit must carry the key, it must be verified, its
    provider page id must be a Notion UUID, and no other catalog unit may bind
    the same page. Any failure raises before a lesson query can be built.
    """
    if not isinstance(canonical_unit_key, str) or not canonical_unit_key:
        raise NotionReadRequestError("lesson-content admission names no canonical unit")
    matches = [
        unit for unit in catalog.canonical_units
        if unit.canonical_unit_key == canonical_unit_key
    ]
    if len(matches) != 1:
        raise NotionReadRequestError("canonical unit identity is missing or ambiguous")
    unit = matches[0]
    if not unit.dispatchable:
        raise NotionReadRequestError("canonical unit binding is not dispatchable")
    page_key = _notion_identity_key(str(unit.provider_page_id))
    if not _NOTION_UUID_HEX_RE.fullmatch(page_key):
        raise NotionReadRequestError("canonical unit page id is not a Notion id")
    sharing = [
        other for other in catalog.canonical_units
        if other.provider_page_id is not None
        and _notion_identity_key(other.provider_page_id) == page_key
    ]
    if len(sharing) != 1:
        raise NotionReadRequestError("canonical unit page id is bound more than once")
    return (
        f"{page_key[0:8]}-{page_key[8:12]}-{page_key[12:16]}"
        f"-{page_key[16:20]}-{page_key[20:32]}"
    )


def execute_lesson_content(
    admission: NotionReadAdmission,
    *,
    catalog: NotionReadCatalog,
    scheduler_task_executor_factory: SchedulerTaskExecutorFactory,
) -> dict[str, object]:
    """Read one canonical unit's lesson records from one catalog-declared source.

    The governed plan is exactly one ``query_data_source`` step against the
    admission-bound logical source, scoped by the existing #2282 relation
    filter shape (``Canonical Unit`` contains the verified unit page id). The
    #3476 coursewide checkbox filter is untouched: this path never builds a
    property filter. The ``_bounded_read_task_executor`` still enforces the
    inherited #2822 action allowlist around the dispatch.

    The query filter is not proof of record identity: every returned record's
    ``Canonical Unit`` relation is validated independently, and any foreign,
    unit-less, ambiguous, malformed or duplicate record rejects the whole
    read. Incomplete retrieval (more results remain, inconsistent termination
    metadata, or the adapter bound reached) is rejected, never published.

    The adapter output is returned unprojected; the projection module owns the
    public surface and selects only the 7 governed lesson fields from it.
    """
    if not isinstance(admission, NotionReadAdmission):
        raise NotionReadRequestError("admission evidence is required")
    if admission.status != "admitted" or admission.secret_dispatch_authorized is not True:
        raise NotionReadRequestError("secret-bearing dispatch requires an admitted #2283 request")
    if admission.request_class != "lesson-content":
        raise NotionReadRequestError("lesson-content request class required")
    if not callable(scheduler_task_executor_factory):
        raise NotionReadRequestError("scheduler task executor factory must be callable")
    if len(admission.required_logical_sources) != 1:
        raise NotionReadRequestError(
            "lesson-content admission must bind exactly one logical source"
        )

    logical_source = admission.required_logical_sources[0]
    binding = catalog.source(logical_source)
    if binding is None or not binding.dispatchable:
        raise NotionReadRequestError(
            f"logical source is not an approved binding: {logical_source!r}"
        )
    unit_page_id = resolve_lesson_unit_page_id(catalog, admission.canonical_unit_key)
    unit_filter = lesson_unit_filter(unit_page_id)
    execute_task = _bounded_read_task_executor(scheduler_task_executor_factory())
    return {
        "logical_source": logical_source,
        "canonical_unit_page_id": unit_page_id,
        "records": query_unit_lesson_records(binding, unit_page_id, unit_filter, execute_task),
    }


def lesson_unit_filter(unit_page_id: str) -> dict[str, object]:
    """Build the existing #2282 relation filter scoping lessons to one unit page."""
    try:
        return _relation_filter(
            {
                "property": LESSON_UNIT_RELATION_PROPERTY,
                "contains_page_id": unit_page_id,
            }
        )
    except CurriculumSurfaceError as exc:
        raise NotionReadRequestError("lesson unit filter is unsupported") from exc


def query_unit_lesson_records(
    binding: NotionReadSource,
    unit_page_id: str,
    unit_filter: Mapping[str, object],
    execute_task: Callable[[Mapping[str, object]], object],
) -> list[Mapping[str, object]]:
    """Run the one bounded lesson query for one unit page and validate every record.

    Shared by the issue-comment path and the Teacher OS read path so both apply
    the identical relation filter, completeness proof and per-record identity
    validation. ``execute_task`` must already be action-bounded.
    """
    result = execute_task(
        {
            "action": "query_data_source",
            "data_source_id": binding.data_source_id,
            "page_size": _LESSON_PAGE_SIZE,
            "max_pages": _LESSON_MAX_PAGES,
            "max_results": _LESSON_ADAPTER_MAX_RESULTS,
            "filter": unit_filter,
        }
    )
    if not isinstance(result, Mapping):
        raise NotionReadRequestError("Notion adapter returned malformed task evidence")
    if str(result.get("status") or "").strip().lower() != "success":
        raise NotionReadRequestError(
            f"lesson content read was not successful: {result.get('status')!r}"
        )
    output = result.get("output")
    if not isinstance(output, Mapping):
        raise NotionReadRequestError("lesson content output is not a mapping")
    records = complete_records(output)
    seen: set[str] = set()
    for record in records:
        record_id = record.get("id")
        if not isinstance(record_id, str) or not _NOTION_UUID_HEX_RE.fullmatch(
            _notion_identity_key(record_id)
        ):
            raise NotionReadRequestError("lesson record has no valid Notion id")
        key = _notion_identity_key(record_id)
        if key in seen:
            # A replayed page or cursor surfaces as a repeated record.
            raise NotionReadRequestError("record retrieval returned a duplicate record")
        seen.add(key)
        validate_lesson_unit_identity(record, unit_page_id)
    return records


def complete_records(output: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Accept the adapter's lesson records only with proof that none remain.

    Consumes the existing adapter's termination evidence (``has_more`` and
    ``next_cursor`` of its final page) rather than paginating again.
    """
    records = output.get("results")
    if not isinstance(records, list) or any(
        not isinstance(record, Mapping) for record in records
    ):
        raise NotionReadRequestError("lesson content output is missing results")
    has_more = output.get("has_more")
    if type(has_more) is not bool:
        raise NotionReadRequestError("record retrieval termination metadata is malformed")
    if has_more:
        raise NotionReadRequestError(
            "record retrieval is incomplete: more results remain beyond the read bound"
        )
    if output.get("next_cursor") is not None:
        raise NotionReadRequestError(
            "record retrieval termination metadata is inconsistent"
        )
    if len(records) >= _LESSON_ADAPTER_MAX_RESULTS:
        raise NotionReadRequestError(
            "record retrieval reached its read bound; completeness is unproven"
        )
    return records


__all__ = ["SchedulerTaskExecutorFactory", "execute_admitted_notion_read", "execute_destination_verification", "execute_source_schema", "execute_lesson_content", "complete_records", "lesson_unit_filter", "query_unit_lesson_records", "resolve_lesson_unit_page_id"]
