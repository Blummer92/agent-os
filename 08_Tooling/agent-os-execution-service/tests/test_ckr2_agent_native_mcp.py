"""Native CKR2 tools are opt-in and never model-authorizing."""

import asyncio
import json

import pytest
from mcp.server import MCPServer

from agent_os_execution_service.ckr2_agent_native_mcp import (
    NATIVE_LESSON_TOOLS, register_agent_native_lesson_tools,
)
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.agent_native_session_adapter import VerifiedReceivingHost


def test_native_mcp_exposes_only_two_advisory_operations():
    server = MCPServer("CKR2 native bounded contract")
    register_agent_native_lesson_tools(
        server,
        verified_host=lambda: VerifiedReceivingHost(
            "Blummer92/agent-os", 42, "a" * 40, "chatgpt", "attempt-1",
            authenticated=False,
        ),
        execute_read=lambda _query: (_ for _ in ()).throw(
            AssertionError("a tool listing must never read Notion")
        ),
        validate_issue=lambda _repo, _issue: (_ for _ in ()).throw(
            AssertionError("a tool listing must never invoke a guard")
        ),
    )
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == NATIVE_LESSON_TOOLS
    assert all("merge" not in name and "execute" not in name for name in names)


REPO, HEAD = "Blummer92/agent-os", "a" * 40


def lesson_row(number):
    def text(value):
        return {"type": "rich_text", "rich_text": [{"type": "text", "plain_text": value,
                                                    "text": {"content": value}}]}

    def select(value):
        return {"type": "select", "select": {"name": value}}
    return {
        "object": "page", "id": f"row-{number}", "url": f"https://www.notion.so/{number}",
        "last_edited_time": "2026-11-04T12:00:00.000Z",
        "properties": {
            "Lesson ID": text(f"LL-{number}"),
            "Lesson Learned": {"type": "title", "title": [{"type": "text", "plain_text": "Recheck",
                                                            "text": {"content": "Recheck"}}]},
            "Status": select("Applied"), "Area": select("Testing"),
            "Learning Type": select("Testing lesson"),
            "Surface Before Work?": {"type": "checkbox", "checkbox": True},
            "Applies To": {"type": "multi_select", "multi_select": [{"name": "Notion"}]},
            "Source Link": {"type": "url", "url": f"https://github.com/{REPO}/issues/42"},
            "Guardrail": text("Never reuse stale evidence."),
            "What To Do Next Time": text("Reacquire evidence after the head advances."),
        },
    }


class Client:
    """Real MCP tools over the real reader for one authenticated host task."""

    def __init__(self, required=(), **task):
        self.issues, self.request = [], CodingKnowledgeRequest(
            task_reference="issue:#42: recover", **task)
        self.received = None
        self.server = MCPServer("CKR2 native task binding")
        register_agent_native_lesson_tools(
            self.server,
            verified_host=lambda: VerifiedReceivingHost(
                REPO, 42, HEAD, "chatgpt", "attempt-1", True, self.received,
                self.request, required),
            execute_read=lambda _query: {
                "results": [lesson_row(n) for n in (42, 43)], "has_more": False},
            validate_issue=lambda *issue: self.issues.append(issue))

    def call(self, name, **arguments):
        result = asyncio.run(self.server.call_tool(name, arguments))
        content = getattr(result, "structured_content", None)
        if content is None:
            content = result[1] if isinstance(result, tuple) else json.loads(result.content[0].text)
        return content.get("result", content)

    def prepare(self, **arguments):
        packet = self.call("prepare_agent_lesson_candidates_tool", **arguments)
        self.received = packet["packet_id"]
        return packet


@pytest.mark.parametrize("task", [
    {"capability_keywords": ("recovery",), "specialized_knowledge_required": None},
    {"capability_keywords": ("recovery", "bounded retry"),
     "approved_criterion_groups": (("recovery", "bounded retry"),)},
    {"capability_keywords": ("recovery",), "specialized_knowledge_required": True,
     "language_hints": ("python",)},
])
def test_host_task_is_prepared_whatever_optional_fields_it_has(task):
    client = Client(required=("LL-43",), **task)
    packet = client.prepare()
    assert packet["required_lesson_ids"] == ["LL-43"]
    assert {item["lesson_id"] for item in packet["candidates"]} == {"LL-42", "LL-43"}
    assert packet["execution_authorized"] is False
    assert client.issues == [(REPO, 42)]
    result = client.call("submit_agent_lesson_assessment_tool", assessment={
        "schema": "agent-os/lesson-assessment/v1", "packet_id": packet["packet_id"],
        "task_digest": packet["task_digest"],
        "assessments": [{
            "lesson_id": item["lesson_id"], "source_revision": item["source_revision"],
            "decision": "relevant", "task_evidence_refs": ["task_reference"],
            "lesson_evidence_refs": ["use_when[0]"], "reason_code": "task-condition-matches",
        } for item in packet["candidates"]]})
    assert "LL-43" in result["selected_lesson_ids"]
    assert result["authority_created"] is False


def test_model_cannot_supply_or_change_task_facts():
    client = Client(required=("LL-43",), capability_keywords=("recovery",),
                    specialized_knowledge_required=True)
    schema = {tool.name: tool for tool in asyncio.run(client.server.list_tools())}[
        "prepare_agent_lesson_candidates_tool"]
    declared = getattr(schema, "input_schema", None) or schema.inputSchema
    assert declared.get("properties", {}) == {}
    packet = client.prepare()
    other = Client(required=("LL-43",), capability_keywords=("recovery",),
                   specialized_knowledge_required=True)
    try:
        forged = other.prepare(required_lesson_ids=[], task_reference="another task")
    except Exception:
        return  # refusing undeclared arguments is equally safe
    assert forged == packet


def test_host_without_a_task_cannot_prepare():
    client = Client(capability_keywords=("recovery",))
    client.request = None
    with pytest.raises(Exception):
        client.prepare()
    assert client.issues == []


def test_authenticated_agent_can_question_a_lesson_without_notion_write():
    client = Client(required=("LL-43",), capability_keywords=("recovery",),
                    specialized_knowledge_required=True)
    packet = client.prepare()
    items = [{
        "lesson_id": item["lesson_id"], "source_revision": item["source_revision"],
        "decision": "relevant", "task_evidence_refs": ["task_reference"],
        "lesson_evidence_refs": ["use_when[0]"], "reason_code": "task-condition-matches",
    } for item in packet["candidates"]]
    target = next(item for item in items if item["lesson_id"] == "LL-43")
    target["challenge"] = {
        "reason_code": "overly-restrictive",
        "concern": "Net line reduction is not the only valid benefit.",
        "proposed_guidance": "Compare shared invariants with maintenance risks.",
        "alternative_lesson_id": None,
    }
    result = client.call("submit_agent_lesson_assessment_tool", assessment={
        "schema": "agent-os/lesson-assessment/v1",
        "packet_id": packet["packet_id"], "task_digest": packet["task_digest"],
        "assessments": items,
    })
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["notion_write_performed"] is False
    assert len(result["lesson_challenges"]) == 1
    proposal = result["lesson_challenges"][0]
    assert proposal["lesson_id"] == "LL-43"
    assert proposal["source_revision"] == target["source_revision"]
    original = next(item for item in packet["candidates"] if item["lesson_id"] == "LL-43")
    assert proposal["canonical_github_refs"] == original["canonical_github_refs"]
    assert proposal["source_preview_digest"] == original["preview_digest"]
    assert proposal["currentness"] == original["currentness"]
    assert proposal["source_authority"] == packet["source_authority"] == "advisory-only"
    assert proposal["execution_authorized"] is False
    assert proposal["github_writes_authorized"] is False
    assert proposal["required_by_host"] is True
    assert proposal["review_required"] is True
    assert proposal["notion_write_authorized"] is False
    assert proposal["activation_authorized"] is False
