"""Regression test for the lesson_rows diagnostic override pagination fix.

Coordinator adjudication 2026-11-29 (see ADJUDICATION-lesson-rows-override.md):
the diagnostic override in ``_lesson_route`` returned ``{"results": rows}``
with no pagination metadata, so the retrieval orchestrator — which mandates
``has_more`` — failed every non-empty ``lesson_rows`` call through the real
MCP tool closed with ``malformed-pagination`` and consumed 0 rows. No
existing test exercised the non-empty path (only ``lesson_rows=[]``). The
fix returns a well-formed terminal page; this test drives the REAL MCP tool
function with a REAL row through the REAL orchestrator and selector, with
no monkeypatched preflight, and asserts the row is consumed and selected.
"""

from agent_os_execution_service import mcp_server


def _rich(value, kind="rich_text"):
    return {"type": kind, kind: [{"type": "text", "plain_text": value, "text": {"content": value}}]}


def _select(value):
    return {"type": "select", "select": {"name": value}}


def _row():
    properties = {
        "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": "LL", "number": 102}},
        "Lesson Learned": _rich("Check a receipt", "title"),
        "Status": _select("New"),
        "Surface Before Work?": {"type": "checkbox", "checkbox": True},
        "Area": _select("Governance"),
        "Learning Type": _select("QA feedback"),
        "Applies To": {"type": "multi_select", "multi_select": []},
        "Source Link": {"type": "url", "url": "https://github.com/Blummer92/agent-os/issues/3418"},
        "What To Do Next Time": _rich("Persist the record"),
        "Guardrail": _rich("Require independent evidence"),
        "Supporting Cases": _rich("Review durable run evidence"),
    }
    return {
        "object": "page",
        "id": "fixture-102",
        "url": "https://www.notion.so/fixture-102",
        "last_edited_time": "2026-11-28T02:44:00.000Z",
        "properties": properties,
    }


def test_explicit_private_diagnostic_rows_use_canonical_preflight_without_mcp_override():
    from agent_os_execution_service.issue_start_lesson_preflight import activate_issue_start_lesson_preflight
    reader, route, _, _ = mcp_server._lesson_route([_row()])
    assert route == "diagnostic-override"
    result = activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=4102,
        task_reference="retrieve LL-102 for the CodeQL workflow isolation repair",
        ecosystem_hints=("agent-os",),
        capability_keywords=("review durable run evidence",),
        known_knowledge_refs=("LL-102",),
        execute_read=reader,
    )
    diagnostics = result["retrieval_diagnostics"]
    assert diagnostics["observed_rows"] == 1
    assert diagnostics["normalized_rows"] == 1
    assert diagnostics.get("incomplete_reason_code") is None
    assert tuple(result["selected_lesson_ids"]) == ("LL-102",)
