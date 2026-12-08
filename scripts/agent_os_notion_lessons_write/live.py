"""Separate finite writer; canonical #936/#2283 and CKR6 readers stay read-only."""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
import urllib.request

from .admission import WriteBlocked, notion_id
from .writer import properties
from .catalog import LESSON_ID, REQUEST_ID, lesson_for, target_for

DATA_SOURCE_ENV = "AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"
MAX_RESPONSE_BYTES = 512 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LessonsReadback:
    """Canonical read-only Notion binding, with no mutation credential or methods."""

    def __init__(self, source_id, *, adapter_factory=None) -> None:
        self.source_id = notion_id(source_id)
        from agent_os_notion_binding import new_read_adapter

        self._reader = new_read_adapter() if adapter_factory is None else new_read_adapter(adapter_factory)

    def _read(self, action: str, **payload) -> Mapping:
        from agent_os_notion_binding import build_read_task
        task = build_read_task(task_id="lessons-write-precheck", workflow_id="lessons-write",
                               owner="github-service-agent", action=action,
                               idempotency_key="lessons-write-read", payload={"action": action, **payload})
        result = self._reader.execute(task)
        if result.get("status") != "success" or not isinstance(result.get("output"), Mapping):
            raise WriteBlocked("canonical-notion-read-unavailable")
        return result["output"]

    def verify_binding(self) -> str:
        from scripts.agent_os_notion_read_request.binding_verification import verify_lessons_learned_binding
        # Reuse the current canonical anchor, not a new copied source identity.
        result = verify_lessons_learned_binding(self._reader, generated_at="request-scoped")
        if notion_id(result["lessons_learned"]["data_source_id"]) != self.source_id:
            raise WriteBlocked("canonical-lessons-destination-mismatch")
        return self.source_id

    def schema(self) -> Mapping:
        return self._read("get_data_source", data_source_id=self.source_id)

    def get_page(self, page_id: str) -> Mapping:
        return self._read("get_page", page_id=notion_id(page_id))

class LiveLessonsClient(LessonsReadback):
    """Fixed source + two page-property mutation shapes, no API proxy.

    The mutation body is always exactly ``properties(request_id)``: reviewed
    narrative plus optional reviewed descriptive metadata, never activation.
    """

    def __init__(self, request_id: str = REQUEST_ID, *,
                 reservation_token: str | None = None,
                 reservation_sha: str | None = None) -> None:
        if (reservation_token is None) != (reservation_sha is None):
            raise WriteBlocked("create-reservation-context-incomplete")
        self._reservation_token = reservation_token
        self._reservation_sha = reservation_sha
        self.request_id = request_id
        self._create_reserved = False
        self._token = os.environ.get("NOTION_TOKEN", "").strip()
        if not self._token:
            raise WriteBlocked("existing-notion-credential-unavailable")
        super().__init__(os.environ.get(DATA_SOURCE_ENV))
        self._opener = urllib.request.build_opener(_NoRedirect())

    def find_exact(self, title: str) -> Mapping:
        if title != lesson_for(self.request_id)["Lesson Learned"]:
            raise WriteBlocked("finite-lesson-identity-required")
        return self._read("query_data_source", data_source_id=self.source_id,
                          filter={"property": "Lesson Learned", "title": {"equals": title}},
                          page_size=2, max_pages=1, max_results=2)

    def find_create_candidates(self) -> Mapping:
        # Create-only safety check: read all currently visible titles, not only
        # exact-title hits. A capped, incomplete scan refuses creation; no
        # comment-supplied query or caller-controlled destination is accepted.
        if target_for(self.request_id) is not None:
            raise WriteBlocked("create-only-duplicate-scan")
        return self._read("query_data_source", data_source_id=self.source_id,
                          page_size=100, max_pages=2, max_results=200)

    def find_lesson(self, number: int) -> Mapping:
        # Only the reviewed target of this request's update entry is queryable.
        target = target_for(self.request_id)
        match = LESSON_ID.fullmatch(target) if target is not None else None
        if match is None or int(match.group(1)) != number:
            raise WriteBlocked("finite-lesson-identity-required")
        return self._read("query_data_source", data_source_id=self.source_id,
                          filter={"property": "Lesson ID", "unique_id": {"equals": number}},
                          page_size=2, max_pages=1, max_results=2)

    def _mutate(self, *, page_id: str | None, intended: Mapping) -> Mapping:
        if intended != properties(self.request_id):
            raise WriteBlocked("reviewed-narrative-fields-required")
        if page_id is None:
            path, method = "/pages", "POST"
            body = {"parent": {"type": "data_source_id", "data_source_id": self.source_id},
                    "properties": intended}
        else:
            path, method = "/pages/" + notion_id(page_id), "PATCH"
            body = {"properties": intended}
        request = urllib.request.Request(
            "https://api.notion.com/v1" + path, method=method,
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": "Bearer " + self._token,
                     "Notion-Version": self._reader.notion_version,
                     "Content-Type": "application/json"},
        )
        # No retries, redirects, caller URLs, headers, HTTP methods or body keys.
        from agent_os_notion_binding import read_notion_json_object

        try:
            with self._opener.open(request, timeout=25) as response:
                return read_notion_json_object(response, max_bytes=MAX_RESPONSE_BYTES)
        except Exception:
            raise WriteBlocked("notion-write-outcome-unconfirmed") from None

    def reserve_create(self, request_id: str) -> None:
        """Create a permanent GitHub reservation before ANY Notion POST."""
        if request_id != self.request_id:
            raise WriteBlocked("create-reservation-request-mismatch")
        if self._create_reserved:
            raise WriteBlocked("create-reservation-already-consumed")
        from .create_reservation import reserve_once
        token = getattr(self, "_reservation_token", None)
        sha = getattr(self, "_reservation_sha", None)
        if token is None and sha is None:
            # Preserve the original reviewed owner-command/CI flow.
            reserve_once(request_id)
        else:
            # Protected service must never fall back to GITHUB_SHA/TOKEN.
            reserve_once(request_id, token=token, commit_sha=sha)
        self._create_reserved = True

    def create(self, properties: Mapping) -> Mapping:
        if self._create_reserved is not True:
            raise WriteBlocked("create-reservation-required")
        # Consume BEFORE the POST, even when the network times out or the
        # provider replies with an error. A second call cannot repeat it.
        self._create_reserved = False
        return self._mutate(page_id=None, intended=properties)

    def update(self, page_id: str, properties: Mapping) -> Mapping:
        return self._mutate(page_id=page_id, intended=properties)
