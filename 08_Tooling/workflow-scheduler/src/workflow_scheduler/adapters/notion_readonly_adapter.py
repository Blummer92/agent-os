"""Read-only Notion REST API adapter.

The canonical read path targets Notion API ``2026-03-11``. All network calls are
structurally restricted to GET requests plus POST requests to allowlisted query
endpoints. The collection query model is ``/v1/data_sources/{id}/query``;
database identifiers remain metadata-container identities only.
"""
from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.adapters.notion_response import NotionResponseError, read_notion_json_object
from workflow_scheduler.models import Task

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2026-03-11"

_TRANSIENT_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}
_MAX_PAGE_SIZE = 100
_MAX_PAGES = 20
_MAX_RESULTS = 2000
# A result count is not a byte bound. Keep room for complete upstream pages
# without allowing one provider response to consume unbounded memory.
_MAX_READ_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_ERROR_RESPONSE_BYTES = 16 * 1024
_QUERY_BODY_FIELDS = ("filter", "sorts")

# Sanitized Notion error-body fields: the body is provider-generated diagnostics
# only and never carries the credential, but code/request_id are still
# restricted to a safe token charset so log output cannot be injected.
_NOTION_ERROR_TOKEN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_."
)
_MAX_NOTION_ERROR_MESSAGE_CHARS = 300


class NotionReadOnlyAdapterError(Exception):
    """Controlled adapter failure converted to a Scheduler contract result."""

    def __init__(self, message: str, is_transient: bool = False, retry_after: Optional[float] = None):
        super().__init__(message)
        self.is_transient = is_transient
        self.retry_after = retry_after


def _bounded_int(
    payload: Mapping[str, Any], field: str, default: int, minimum: int, maximum: int
) -> int:
    value = payload.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise NotionReadOnlyAdapterError(f"{field!r} must be an integer")
    if value < minimum or value > maximum:
        raise NotionReadOnlyAdapterError(
            f"{field!r} must be between {minimum} and {maximum}"
        )
    return value


def data_source_query_bounds(payload: Mapping[str, Any]) -> tuple[int, int, int]:
    """Validate the canonical query's page size, page count, and row budget."""
    page_size = _bounded_int(payload, "page_size", 100, 1, _MAX_PAGE_SIZE)
    max_pages = _bounded_int(payload, "max_pages", 1, 1, _MAX_PAGES)
    max_results = _bounded_int(
        payload, "max_results", page_size * max_pages, 1, _MAX_RESULTS
    )
    return page_size, max_pages, max_results


def _retry_after_seconds(headers: Any) -> Optional[float]:
    if headers is None:
        return None
    try:
        value = headers.get("Retry-After")
    except AttributeError:
        return None
    if value in (None, ""):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed if parsed >= 0 else None


def _sanitized_notion_token(value: str) -> str:
    return "".join(ch for ch in value.strip() if ch in _NOTION_ERROR_TOKEN_CHARS)


def _notion_http_error_detail(exc: urllib.error.HTTPError) -> str:
    """Return sanitized Notion JSON error detail for an HTTP error.

    Notion's error body carries the only provider-side subtype signal
    (``code`` / ``message`` / ``request_id``); discarding it makes distinct
    provider failures (unshared source, invalid filter, transient outage)
    indistinguishable downstream. Only the bounded, charset-restricted fields
    below are surfaced, so no credential or response-header material can leak.
    Anything unparseable degrades to an empty detail string, preserving the
    existing ``Notion API returned HTTP <code>: <reason>`` prefix that
    downstream consumers match on.
    """
    try:
        payload = read_notion_json_object(exc, max_bytes=_MAX_ERROR_RESPONSE_BYTES)
    except Exception:
        return ""
    parts: list[str] = []
    code = payload.get("code")
    if isinstance(code, str) and code.strip():
        token = _sanitized_notion_token(code)
        if token:
            parts.append(f"notion_code={token}")
    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        flattened = " ".join(message.split())
        parts.append(f"notion_message={flattened[:_MAX_NOTION_ERROR_MESSAGE_CHARS]}")
    request_id = payload.get("request_id")
    if isinstance(request_id, str) and request_id.strip():
        token = _sanitized_notion_token(request_id)
        if token:
            parts.append(f"request_id={token}")
    return f" ({'; '.join(parts)})" if parts else ""


def _raise_for_http_error(exc: urllib.error.HTTPError, api_name: str) -> None:
    raise NotionReadOnlyAdapterError(
        f"{api_name} returned HTTP {exc.code}: {exc.reason}{_notion_http_error_detail(exc)}",
        is_transient=exc.code in _TRANSIENT_HTTP_STATUS_CODES,
        retry_after=_retry_after_seconds(exc.headers),
    ) from exc


def _decode_json_response(response: Any) -> Dict[str, Any]:
    try:
        return read_notion_json_object(response, max_bytes=_MAX_READ_RESPONSE_BYTES)
    except NotionResponseError as exc:
        message = {
            "invalid-json": "Notion API returned invalid JSON",
            "non-object-json": "Notion API returned a non-object JSON payload",
            "body-limit-exceeded": "Notion API response exceeded byte budget",
        }[str(exc)]
        raise NotionReadOnlyAdapterError(message, is_transient=False) from None


def _default_http_get(url: str, headers: Dict[str, str], timeout: float) -> Any:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return _decode_json_response(response)
    except urllib.error.HTTPError as exc:
        _raise_for_http_error(exc, "Notion API")
    except urllib.error.URLError as exc:
        raise NotionReadOnlyAdapterError(
            f"Notion API connection error: {exc.reason}", is_transient=True
        ) from exc
    except TimeoutError as exc:
        raise NotionReadOnlyAdapterError(
            f"Notion API request timed out: {exc}", is_transient=True
        ) from exc


def _default_http_post_read(
    url: str, headers: Dict[str, str], body: Dict[str, Any], timeout: float
) -> Any:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return _decode_json_response(response)
    except urllib.error.HTTPError as exc:
        _raise_for_http_error(exc, "Notion API")
    except urllib.error.URLError as exc:
        raise NotionReadOnlyAdapterError(
            f"Notion API connection error: {exc.reason}", is_transient=True
        ) from exc
    except TimeoutError as exc:
        raise NotionReadOnlyAdapterError(
            f"Notion API request timed out: {exc}", is_transient=True
        ) from exc



def _plain_text(rich_text: Any) -> str:
    if not isinstance(rich_text, list):
        return ""
    return "".join(
        item.get("plain_text", "") for item in rich_text if isinstance(item, dict)
    )


class NotionReadOnlyAdapter(TaskAdapter):
    """Bounded read-only Notion adapter for Scheduler ``read:notion`` tasks."""

    def __init__(
        self,
        token: Optional[str] = None,
        http_get: Optional[Callable[[str, Dict[str, str], float], Any]] = None,
        http_post_query_data_source: Optional[
            Callable[[str, Dict[str, str], Dict[str, Any], float], Any]
        ] = None,
        timeout: float = 10.0,
        notion_version: str = NOTION_VERSION,
    ):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a finite positive number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        self.token = token if token is not None else os.environ.get("NOTION_TOKEN")
        self._http_get = http_get or _default_http_get
        self._http_post_query_data_source = (
            http_post_query_data_source or _default_http_post_read
        )
        self.timeout = timeout
        self.notion_version = notion_version

    def execute(self, task: Task) -> Dict[str, Any]:
        payload = task.payload or {}
        try:
            action = self._require(payload, "action")
            handler = self.ACTIONS.get(action)
            if handler is None:
                raise NotionReadOnlyAdapterError(
                    f"Unsupported action: {action!r}. Supported: {sorted(self.ACTIONS)}"
                )
            output = handler(self, payload)
            return {
                "status": "success",
                "message": f"Notion {action!r} succeeded",
                "output": output,
            }
        except NotionReadOnlyAdapterError as exc:
            if exc.is_transient:
                retry_after = exc.retry_after
                if retry_after is None:
                    retry_after = min(5.0 * (2 ** task.retry_count), 300.0)
                return {
                    "status": "retryable",
                    "message": str(exc),
                    "retry_after": retry_after,
                }
            return {"status": "failure", "message": str(exc)}

    def _require(self, payload: Dict[str, Any], field: str) -> Any:
        if field not in payload or payload[field] in (None, ""):
            raise NotionReadOnlyAdapterError(
                f"Missing required payload field: {field!r}"
            )
        return payload[field]

    def _headers(self) -> Dict[str, str]:
        headers = {"Notion-Version": self.notion_version}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get(self, path: str) -> Dict[str, Any]:
        data = self._http_get(
            f"{NOTION_API_BASE}{path}", self._headers(), self.timeout
        )
        return self._require_object(data)

    def _post_query_data_source(
        self,
        data_source_id: str,
        body: Dict[str, Any],
        filter_properties: Sequence[str] = (),
    ) -> Dict[str, Any]:
        url = f"{NOTION_API_BASE}/data_sources/{data_source_id}/query"
        if filter_properties:
            query = urllib.parse.urlencode(
                [("filter_properties", item) for item in filter_properties]
            )
            url = f"{url}?{query}"
        data = self._http_post_query_data_source(
            url, {**self._headers(), "Content-Type": "application/json"}, body, self.timeout
        )
        return self._require_object(data)

    def _require_object(self, data: Any) -> Dict[str, Any]:
        if not isinstance(data, dict):
            raise NotionReadOnlyAdapterError(
                "Notion API returned a malformed response; expected an object"
            )
        return data

    def _require_results(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        if "results" not in data or not isinstance(data["results"], list):
            raise NotionReadOnlyAdapterError(
                "Notion API response is missing required list field 'results'"
            )
        if any(not isinstance(item, dict) for item in data["results"]):
            raise NotionReadOnlyAdapterError(
                "Notion API response 'results' contains a malformed non-object entry"
            )
        return data["results"]

    def _filter_properties(self, payload: Dict[str, Any]) -> List[str]:
        value = payload.get("filter_properties")
        if value is None:
            return []
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not item for item in value
        ):
            raise NotionReadOnlyAdapterError(
                "'filter_properties' must be a list of non-empty strings"
            )
        return value

    def _query_body(self, payload: Dict[str, Any], page_size: int) -> Dict[str, Any]:
        body: Dict[str, Any] = {"page_size": page_size}
        for field in _QUERY_BODY_FIELDS:
            if field in payload and payload[field] is not None:
                body[field] = payload[field]
        return body

    def _collect_post_pages(
        self,
        data_source_id: str,
        body: Dict[str, Any],
        filter_properties: Sequence[str],
        max_pages: int,
        max_results: int,
    ) -> Dict[str, Any]:
        # Strict pagination contract (#4016 R-1/R-2): the adapter reports the
        # provider's pagination evidence exactly as received. It never
        # fabricates completeness from a missing or malformed ``has_more``,
        # and never silently trims a provider page: oversized or cumulative
        # overflow is reported whole with truthful ``has_more`` so the
        # consuming layer (lesson snapshot, lesson-content read) can reject
        # it with its own bound classification. Only a single page larger
        # than the adapter's absolute result ceiling is rejected here, as a
        # memory bound, never as a completeness claim.
        results: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        seen_cursors = {body.get("start_cursor")}
        # Bounds validated by the public query action require at least one page.
        # Every successful path assigns last in this loop.
        last: Dict[str, Any]
        for _ in range(max_pages):
            request_body = dict(body)
            if cursor is not None:
                request_body["start_cursor"] = cursor
            last = self._post_query_data_source(
                data_source_id, request_body, filter_properties
            )
            # Explicit provider completion is authoritative when present.
            # The aggregated response deliberately does not expose provider
            # metadata, so reject a non-complete page before discarding it.
            # Legacy Notion responses without this optional field retain the
            # canonical cursor/has_more validation below.
            if "request_status" in last:
                request_status = last["request_status"]
                if (type(request_status) is not dict
                        or request_status.get("type") != "complete"):
                    raise NotionReadOnlyAdapterError(
                        "Notion API snapshot response is incomplete"
                    )
            page_results = self._require_results(last)
            if len(page_results) > _MAX_RESULTS:
                raise NotionReadOnlyAdapterError(
                    "Notion API returned a malformed response: provider page "
                    "exceeds the maximum result count"
                )
            if "has_more" not in last:
                raise NotionReadOnlyAdapterError(
                    "Notion API pagination metadata is malformed: response "
                    "is missing required field 'has_more'"
                )
            has_more = last["has_more"]
            if type(has_more) is not bool:
                raise NotionReadOnlyAdapterError(
                    "Notion API pagination metadata is malformed: "
                    "'has_more' must be a boolean"
                )
            results.extend(page_results)
            if not has_more:
                # A terminal response with a continuation cursor is not a
                # complete provider snapshot, even when the caller is at
                # its local page/result budget.
                if last.get("next_cursor") is not None:
                    raise NotionReadOnlyAdapterError(
                        "Notion API pagination metadata is malformed: "
                        "terminal page has unexpected next_cursor"
                    )
                break
            # Validate provider continuation evidence even when the result
            # budget or page limit stops this scan. An invalid or repeated
            # cursor must not be returned as a successful partial snapshot.
            next_cursor = last.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise NotionReadOnlyAdapterError(
                    "Notion API set has_more without a valid opaque next_cursor"
                )
            if next_cursor in seen_cursors:
                raise NotionReadOnlyAdapterError(
                    "Notion API pagination metadata is malformed: repeated cursor"
                )
            if len(results) >= max_results:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return {
            "results": results,
            "has_more": last["has_more"],
            "next_cursor": last.get("next_cursor"),
            "request_id": last.get("request_id"),
        }

    def _action_get_page(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        page_id = self._require(payload, "page_id")
        data = self._get(f"/pages/{page_id}")
        if not data.get("id"):
            raise NotionReadOnlyAdapterError(
                "Notion page response is missing required field 'id'"
            )
        return {
            "id": data.get("id"),
            "url": data.get("url"),
            "public_url": data.get("public_url"),
            "archived": data.get("archived"),
            "in_trash": data.get("in_trash"),
            "properties": data.get("properties"),
            "parent": data.get("parent"),
            "created_time": data.get("created_time"),
            "last_edited_time": data.get("last_edited_time"),
            "request_id": data.get("request_id"),
            # Query rows carry this flag, so dropping it here makes an unchanged
            # page differ from its own row and hides that a page is archived.
            **({"is_archived": data["is_archived"]} if "is_archived" in data else {}),
        }

    def _action_get_block_children(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        block_id = self._require(payload, "block_id")
        page_size = _bounded_int(payload, "page_size", 100, 1, _MAX_PAGE_SIZE)
        params = {"page_size": page_size}
        if "start_cursor" in payload and payload["start_cursor"] is not None:
            start_cursor = payload["start_cursor"]
            if not isinstance(start_cursor, str) or not start_cursor:
                raise NotionReadOnlyAdapterError(
                    "'start_cursor' must be a non-empty opaque string"
                )
            params["start_cursor"] = start_cursor
        data = self._get(
            f"/blocks/{block_id}/children?{urllib.parse.urlencode(params)}"
        )
        blocks = [
            {
                "id": block.get("id"),
                "type": block.get("type"),
                "has_children": block.get("has_children"),
                "archived": block.get("archived"),
                "in_trash": block.get("in_trash"),
            }
            for block in self._require_results(data)
        ]
        return {
            "blocks": blocks,
            "has_more": data.get("has_more"),
            "next_cursor": data.get("next_cursor"),
            "request_id": data.get("request_id"),
        }

    def _action_get_database(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        database_id = self._require(payload, "database_id")
        data = self._get(f"/databases/{database_id}")
        if not data.get("id"):
            raise NotionReadOnlyAdapterError(
                "Notion database response is missing required field 'id'"
            )
        return {
            "id": data.get("id"),
            "url": data.get("url"),
            "archived": data.get("archived"),
            "in_trash": data.get("in_trash"),
            "title": _plain_text(data.get("title")),
            "data_sources": data.get("data_sources"),
            "created_time": data.get("created_time"),
            "last_edited_time": data.get("last_edited_time"),
            "request_id": data.get("request_id"),
        }

    def _action_get_data_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data_source_id = self._require(payload, "data_source_id")
        data = self._get(f"/data_sources/{data_source_id}")
        if not data.get("id"):
            raise NotionReadOnlyAdapterError(
                "Notion data source response is missing required field 'id'"
            )
        return {
            "id": data.get("id"),
            "url": data.get("url"),
            "archived": data.get("archived"),
            "in_trash": data.get("in_trash"),
            "name": data.get("name"),
            "properties": data.get("properties"),
            "parent": data.get("parent"),
            "created_time": data.get("created_time"),
            "last_edited_time": data.get("last_edited_time"),
            "request_id": data.get("request_id"),
        }

    def _action_query_data_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data_source_id = self._require(payload, "data_source_id")
        page_size, max_pages, max_results = data_source_query_bounds(payload)
        body = self._query_body(payload, page_size)
        start_cursor = payload.get("start_cursor")
        if start_cursor is not None:
            # Opaque provider cursors must not be coerced from caller input.
            # A list/bool/int cursor is malformed evidence, not a string
            # representation that the provider should be asked to interpret.
            if type(start_cursor) is not str or not start_cursor.strip():
                raise NotionReadOnlyAdapterError(
                    "'start_cursor' must be a non-empty opaque string"
                )
            body["start_cursor"] = start_cursor
        return self._collect_post_pages(
            data_source_id,
            body,
            self._filter_properties(payload),
            max_pages,
            max_results,
        )

    def _action_get_page_property(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        page_id = self._require(payload, "page_id")
        property_id = self._require(payload, "property_id")
        page_size = _bounded_int(payload, "page_size", 100, 1, _MAX_PAGE_SIZE)
        params = {"page_size": page_size}
        if payload.get("start_cursor") is not None:
            params["start_cursor"] = str(payload["start_cursor"])
        data = self._get(
            f"/pages/{page_id}/properties/{urllib.parse.quote(str(property_id), safe='')}?"
            f"{urllib.parse.urlencode(params)}"
        )
        output = {
            "id": data.get("id"),
            "type": data.get("type"),
            "object": data.get("object"),
            "has_more": data.get("has_more"),
            "next_cursor": data.get("next_cursor"),
            "request_id": data.get("request_id"),
        }
        if "results" in data:
            output["results"] = self._require_results(data)
        else:
            output["property_item"] = data
        return output

    ACTIONS: Dict[
        str, Callable[["NotionReadOnlyAdapter", Dict[str, Any]], Dict[str, Any]]
    ] = {
        "get_page": _action_get_page,
        "get_block_children": _action_get_block_children,
        "get_database": _action_get_database,
        "get_data_source": _action_get_data_source,
        "query_data_source": _action_query_data_source,
        "get_page_property": _action_get_page_property,
    }
