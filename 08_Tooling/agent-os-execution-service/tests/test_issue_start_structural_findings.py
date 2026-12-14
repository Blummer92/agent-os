"""Structural-findings wiring: issue-start preflight + MCP tool forwarding.

New tests only. Selection behavior itself is proven in the manager suite;
these tests prove the one wired caller forwards verified findings into the
request, parses MCP input strictly, and leaves the lesson_rows path
unaffected.
"""

from types import SimpleNamespace

import pytest
from agent_memory_context_manager.coding_knowledge_selection import StructuralFinding
from agent_memory_context_manager.lesson_preflight import LessonRetrievalStatus
from agent_os_execution_service import issue_start_lesson_preflight as preflight
from agent_os_execution_service import mcp_server
from agent_os_execution_service.issue_start_lesson_preflight import (
    activate_issue_start_lesson_preflight,
)

PATH = "scripts/agent_os_issue_acceptance/readiness.py"
BLOB = "c1e63f8b" + "a1b2c3d4" * 4
HEAD = "02cd142d" + "0123456789abcdef" * 2
BASE_BLOB = "a1dc84be" + "0123456789abcdef" * 2
POSITIVE_CASE = "deterministic lesson ranking review"
DEF_CASE = (
    f"definition:{PATH}:function_definition:_dependencies_check:971:1034:{BLOB}"
)
FINDING = StructuralFinding(
    source_path=PATH,
    kind="function_definition",
    name="_dependencies_check",
    line_start=971,
    line_end=1034,
    column_start=0,
    column_end=12,
    blob_sha1=BLOB,
    head_sha=HEAD,
    base_sha=BASE_BLOB,
)
FINDING_DICT = {
    "source_path": PATH,
    "kind": "function_definition",
    "name": "_dependencies_check",
    "line_start": 971,
    "line_end": 1034,
    "column_start": 0,
    "column_end": 12,
    "blob_sha1": BLOB,
    "head_sha": HEAD,
    "base_sha": BASE_BLOB,
}


def _stub_result():
    return SimpleNamespace(
        lesson_retrieval_status=LessonRetrievalStatus.SUFFICIENT,
        selected_lesson_ids=[],
        rejected_candidate_provenance=[],
        retrieval_diagnostics={},
        canonical_github_refs=[],
        knowledge_refs=[],
        handoff_projection={
            "known_facts": [],
            "prior_decisions": [],
            "allowed_inspect_first": [],
            "stop_conditions": [],
        },
        selection_reason_codes=[],
    )


def test_preflight_forwards_structural_findings_into_request(monkeypatch):
    captured = {}

    def fake_orchestrate(request, execute_read=None, *, independent_assessment=None):
        captured["request"] = request
        captured["independent_assessment"] = independent_assessment
        return _stub_result()

    monkeypatch.setattr(
        preflight, "orchestrate_lesson_retrieval", fake_orchestrate
    )
    activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=1,
        task_reference="task",
        specialized_knowledge_required=True,
        structural_findings=(FINDING,),
    )
    assert captured["request"].structural_findings == (FINDING,)
    assert captured["independent_assessment"] is False


def test_preflight_defaults_to_empty_structural_findings(monkeypatch):
    captured = {}

    def fake_orchestrate(request, execute_read=None, *, independent_assessment=None):
        captured["request"] = request
        captured["independent_assessment"] = independent_assessment
        return _stub_result()

    monkeypatch.setattr(
        preflight, "orchestrate_lesson_retrieval", fake_orchestrate
    )
    activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=1,
        task_reference="task",
        specialized_knowledge_required=True,
    )
    assert captured["request"].structural_findings == ()
    assert captured["independent_assessment"] is False


def test_preflight_rejects_non_tuple_structural_findings(monkeypatch):
    monkeypatch.setattr(
        preflight,
        "orchestrate_lesson_retrieval",
        lambda request, execute_read=None: _stub_result(),
    )
    with pytest.raises(TypeError):
        activate_issue_start_lesson_preflight(
            repository="Blummer92/agent-os",
            issue_number=1,
            task_reference="task",
            specialized_knowledge_required=True,
            structural_findings=[FINDING],
        )


def test_mcp_tool_forwards_parsed_structural_findings(monkeypatch):
    captured = {}

    def fake_preflight(**kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(
        mcp_server, "activate_issue_start_lesson_preflight", fake_preflight
    )
    result = mcp_server.activate_agent_os_issue_start_lessons_tool(
        repository="Blummer92/agent-os",
        issue_number=2781,
        task_reference="issue:#2781",
        specialized_knowledge_required=True,
        structural_findings=[dict(FINDING_DICT)],
    )
    assert captured["structural_findings"] == (FINDING,)
    # The fake preflight never invokes the deferred reader, so the route
    # state stays at its initial value; the forwarding assertion above is
    # the contract under test.
    assert "lesson_read_route_status" in result


def test_mcp_tool_defaults_to_empty_findings_and_rejects_diagnostic_rows(monkeypatch):
    captured = {}

    def fake_preflight(**kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(
        mcp_server, "activate_issue_start_lesson_preflight", fake_preflight
    )
    result = mcp_server.activate_agent_os_issue_start_lessons_tool(
        repository="Blummer92/agent-os",
        issue_number=2781,
        task_reference="issue:#2781",
        specialized_knowledge_required=True,
    )
    assert captured["structural_findings"] == ()
    assert result["lesson_read_route_status"] == "not-needed"
    with pytest.raises(TypeError, match="lesson_rows"):
        mcp_server.activate_agent_os_issue_start_lessons_tool(
            repository="Blummer92/agent-os", issue_number=2781,
            task_reference="issue:#2781", lesson_rows=[],
        )


def test_mcp_tool_rejects_malformed_structural_findings_before_retrieval(monkeypatch):
    called = []

    def fake_preflight(**kwargs):
        called.append(kwargs)
        return {}

    monkeypatch.setattr(
        mcp_server, "activate_issue_start_lesson_preflight", fake_preflight
    )
    malformed = [
        [{"source_path": PATH}],
        [dict(FINDING_DICT, support="observed")],
        [dict(FINDING_DICT, line_start="971")],
        [dict(FINDING_DICT, unexpected=1)],
        "not-a-list",
    ]
    for value in malformed:
        with pytest.raises(ValueError):
            mcp_server.activate_agent_os_issue_start_lessons_tool(
                repository="Blummer92/agent-os",
                issue_number=2781,
                task_reference="issue:#2781",
                specialized_knowledge_required=True,
                structural_findings=value,
            )
    assert called == []


def _rich(text):
    # Authored segment shape the normalizer requires: type "text" with
    # text.content (plain_text alone is not authored evidence).
    return {
        "type": "rich_text",
        "rich_text": [
            {"type": "text", "plain_text": text, "text": {"content": text}}
        ],
    }


def _select(name):
    return {"type": "select", "select": {"name": name}}


def _lesson_row():
    return {
        "object": "page",
        "id": "fixture-900",
        "url": "https://www.notion.so/fixture-900",
        "last_edited_time": "2026-11-29T00:00:00.000Z",
        "properties": {
            "Lesson ID": {
                "type": "unique_id",
                "unique_id": {"prefix": "LL", "number": 900},
            },
            "Lesson Learned": {
                "type": "title",
                "title": [{"plain_text": "Deterministic lesson ranking review"}],
            },
            "Status": _select("Applied"),
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Area": _select("Governance"),
            "Learning Type": _select("QA feedback"),
            "Applies To": {"type": "multi_select", "multi_select": []},
            "Source Link": {
                "type": "url",
                "url": "https://github.com/Blummer92/agent-os/issues/1",
            },
            "What To Do Next Time": _rich(
                "Review deterministic lesson ranking for bounded candidate selection."
            ),
            "Guardrail": _rich(
                "Keep the existing deterministic order when coverage is equal."
            ),
            "Supporting Cases": _rich(f"{POSITIVE_CASE}; {DEF_CASE}"),
        },
    }


def _call_preflight(**kwargs):
    # Mirror the MCP diagnostic override's terminal pagination envelope.
    return activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os",
        issue_number=2781,
        task_reference="issue:#2781",
        capability_keywords=("deterministic lesson ranking",),
        specialized_knowledge_required=True,
        execute_read=lambda query: {
            "results": [_lesson_row()], "has_more": False, "next_cursor": None
        },
        **kwargs,
    )


def test_preflight_end_to_end_matching_finding_selects_lesson():
    result = _call_preflight(structural_findings=(FINDING,))
    assert result["selected_lesson_ids"] == ["LL-900"]
    assert result["selected_lessons"][0]["selection_reason_codes"] == [
        "applicability-evidence-text-match",
        "definition-case-matched",
    ]


def test_preflight_end_to_end_wrong_blob_finding_blocks_lesson():
    wrong_blob = StructuralFinding(
        source_path=PATH,
        kind="function_definition",
        name="_dependencies_check",
        line_start=971,
        line_end=1034,
        column_start=0,
        column_end=12,
        blob_sha1="d" * 40,
        head_sha=HEAD,
        base_sha=BASE_BLOB,
    )
    result = _call_preflight(structural_findings=(wrong_blob,))
    assert result["selected_lesson_ids"] == []


def test_preflight_end_to_end_empty_findings_abstains_and_selects():
    result = _call_preflight()
    assert result["selected_lesson_ids"] == ["LL-900"]
    assert result["selected_lessons"][0]["selection_reason_codes"] == [
        "applicability-evidence-text-match",
    ]


def test_preflight_false_hint_still_requests_independent_assessment(monkeypatch):
    captured = {}

    def fake_orchestrate(request, execute_read=None, *, independent_assessment=None):
        captured["request"] = request
        captured["independent_assessment"] = independent_assessment
        return _stub_result()

    monkeypatch.setattr(preflight, "orchestrate_lesson_retrieval", fake_orchestrate)
    activate_issue_start_lesson_preflight(
        repository="Blummer92/agent-os", issue_number=1,
        task_reference="task", specialized_knowledge_required=False,
        structural_findings=(FINDING,),
    )
    assert captured["request"].structural_findings == (FINDING,)
    assert captured["request"].specialized_knowledge_required is True
    assert captured["independent_assessment"] is True
