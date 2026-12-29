"""Owner-composed MCP registration for agent-native CKR2 lesson assessment.

Do not register these two tools on an unauthenticated/general-purpose MCP
surface. The owner-installed receiving host must provide a VerifiedReceivingHost
callback and the canonical CKR11 read executor; model JSON carries neither.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from mcp.server import MCPServer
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
    observer: Any = None,
) -> AgentNativeLessonSession:
    """Register exactly two read-only tools on an explicitly qualified host.

    The host must guarantee its context callback is authenticated, that the
    receive receipt is real, and that no concurrent task shares this instance.
    Nothing here authorizes code, GitHub writes, deployment or merge.

    A host that gates its worker passes ``observer``. It sees each verified
    packet and result, returns what the tool answers, and is told of every
    refusal. It cannot change a verdict that the session did not reach.
    """
    session = AgentNativeLessonSession(
        bind_host=verified_host, execute_read=execute_read,
        validate_issue=validate_issue,
    )

    @server.tool()
    def prepare_agent_lesson_candidates_tool() -> dict[str, Any]:
        """Preview lessons for the task the host has already authenticated.

        No arguments: the task, its optional fields and its required lessons
        come from the host, so the model can neither omit nor redefine them.
        """
        if observer is None:
            return session.prepare_bound_task().to_dict()
        try:
            return observer.prepared(session.prepare_bound_task())
        except Exception as error:
            observer.refused(error)
            raise

    @server.tool()
    def submit_agent_lesson_assessment_tool(
        assessment: dict[str, Any],
    ) -> dict[str, Any]:
        if observer is None:
            result = session.submit(assessment).to_dict()
            if session.challenge_proposals:
                result["lesson_challenges"] = list(session.challenge_proposals)
            return result
        try:
            return observer.assessed(
                session.submit(assessment), challenge_proposals=session.challenge_proposals,
            )
        except Exception as error:
            observer.refused(error)
            raise

    return session


__all__ = ["NATIVE_LESSON_TOOLS", "register_agent_native_lesson_tools"]
