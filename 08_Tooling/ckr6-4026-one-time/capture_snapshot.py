"""Owner-run: capture one complete Lessons Learned snapshot through the CANONICAL reader.

NOT RUN in the evaluation session (no NOTION_TOKEN / AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID
there, and the governed live route requires a GitHub post the protocol forbids).

Requires, on an approved read-only surface: NOTION_TOKEN (read-only integration) and
AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID, with the pinned runtime installed.

Reads exactly what orchestrate_lesson_retrieval would read for every frozen request:
the single canonical snapshot query (Surface Before Work? = true AND Status != Archived
note, page_size 100), following cursors with the orchestrator's bounds (<= 5 pages,
<= 100 rows/page, no repeated cursor). Writes each executor output verbatim plus a
page-completion receipt. The output contains raw catalog rows: keep it private; never
post it to a public surface. Performs no writes.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest,
    RetrievalEscalation,
)
from agent_memory_context_manager.lesson_retrieval_orchestrator import (
    SNAPSHOT_MAX_PAGES,
    SNAPSHOT_PAGE_SIZE,
    build_escalation_query,
)
from agent_os_execution_service.lesson_reader_composition import resolve_lesson_read_route


from workflow_scheduler.adapters.notion_readonly_adapter import (
    NotionReadOnlyAdapter,
    NotionReadOnlyAdapterError,
)


class _CompleteSnapshotAdapter(NotionReadOnlyAdapter):
    """Check provider completeness before the pinned adapter projects it away."""

    def _post_query_data_source(self, *args, **kwargs):
        page = super()._post_query_data_source(*args, **kwargs)
        status = page.get("request_status")
        if "request_status" in page and (not isinstance(status, dict) or status.get("type") != "complete"):
            raise NotionReadOnlyAdapterError("Notion API snapshot response is incomplete")
        return page


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=False)
    route = resolve_lesson_read_route(adapter=_CompleteSnapshotAdapter())
    if route.execute_read is None:
        print(f"blocked: {route.status.value} / {route.reason_code}")
        return 2
    query = build_escalation_query(
        CodingKnowledgeRequest(task_reference="ckr500-snapshot-capture", specialized_knowledge_required=True),
        RetrievalEscalation.WORKSPACE_SEARCH,
    )
    pages, cursor, seen = [], None, set()
    for index in range(SNAPSHOT_MAX_PAGES):
        if cursor in seen:
            print("blocked: repeated cursor")
            return 3
        seen.add(cursor)
        page = route.execute_read(query if cursor is None else {**query, "start_cursor": cursor})
        results = page.get("results")
        if not isinstance(results, list) or len(results) > SNAPSHOT_PAGE_SIZE:
            print("blocked: malformed or oversized page")
            return 3
        raw = json.dumps(page, sort_keys=True, separators=(",", ":")).encode()
        name = f"page_{index:03d}.json"
        (out / name).write_bytes(raw)
        pages.append({"file": name, "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(results),
                      "has_more": page.get("has_more"), "next_cursor_present": bool(page.get("next_cursor"))})
        if page.get("has_more") is False:
            break
        cursor = page.get("next_cursor")
        if type(page.get("has_more")) is not bool or not isinstance(cursor, str) or not cursor:
            print("blocked: malformed pagination evidence")
            return 3
    complete = bool(pages) and pages[-1]["has_more"] is False
    receipt = {"schema": "ckr500-canonical-snapshot/v1", "captured_utc": datetime.now(timezone.utc).isoformat(),
               "selector_commit": "cd068fc9af0e9bdb5310fa1adaa798fcb2f934c5", "query": query,
               "complete": complete, "total_rows": sum(p["rows"] for p in pages), "pages": pages}
    (out / "receipt.json").write_text(json.dumps(receipt, sort_keys=True, indent=1))
    print("complete" if complete else "incomplete", receipt["total_rows"], "rows", len(pages), "pages")
    return 0 if complete else 3


if __name__ == "__main__":
    raise SystemExit(main())
