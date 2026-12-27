"""Owner-composed MCP registration for agent-native CKR2 lesson assessment.

Do not register these two tools on an unauthenticated/general-purpose MCP
surface. The owner-installed receiving host must provide a VerifiedReceivingHost
callback and the canonical CKR11 read executor; model JSON carries neither.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from mcp.server import MCPServer
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_memory_context_manager.agent_native_session_adapter import (
    AgentNativeLessonSession, VerifiedReceivingHost,
)

NATIVE_LESSON_TOOLS = frozenset({
    "prepare_agent_lesson_candidates_tool",
    "submit_agent_lesson_assessment_tool",
})


def register_agent_native_lesson_tools(
    server: MCPServer, *,
    verified_host: Callable[[], VerifiedReceivingHost],
    execute_read: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    validate_issue: Callable[[str, int], None],
) -> AgentNativeLessonSession:
    """Register exactly two read-only tools on an explicitly qualified host.

    The host must guarantee its context callback is authenticated, that the
    receive receipt is real, and that no concurrent task shares this instance.
    Nothing here authorizes code, GitHub writes, deployment or merge.
    """
    session = AgentNativeLessonSession(
        bind_host=verified_host, execute_read=execute_read,
        validate_issue=validate_issue,
    )

    @server.tool()
    def prepare_agent_lesson_candidates_tool(
        task_reference: str,
        ecosystem_hints: tuple[str, ...] = (),
        language_hints: tuple[str, ...] = (),
        library_hints: tuple[str, ...] = (),
        capability_keywords: tuple[str, ...] = (),
        target_path_hints: tuple[str, ...] = (),
        canonical_rule_refs: tuple[str, ...] = (),
        known_knowledge_refs: tuple[str, ...] = (),
        required_lesson_ids: tuple[str, ...] = (),
        specialized_knowledge_required: bool = True,
    ) -> dict[str, Any]:
        request = CodingKnowledgeRequest(
            task_reference=task_reference,
            ecosystem_hints=ecosystem_hints, language_hints=language_hints,
            library_hints=library_hints, capability_keywords=capability_keywords,
            target_path_hints=target_path_hints,
            canonical_rule_refs=canonical_rule_refs,
            known_knowledge_refs=known_knowledge_refs,
            specialized_knowledge_required=specialized_knowledge_required,
        )
        return session.prepare(
            request, required_lesson_ids=required_lesson_ids,
        ).to_dict()

    @server.tool()
    def submit_agent_lesson_assessment_tool(
        assessment: dict[str, Any],
    ) -> dict[str, Any]:
        return session.submit(assessment).to_dict()

    return session


__all__ = ["NATIVE_LESSON_TOOLS", "register_agent_native_lesson_tools"]
