"""Native CKR2 tools are opt-in and never model-authorizing."""

import asyncio

from mcp.server import MCPServer

from agent_os_execution_service.ckr2_agent_native_mcp import (
    NATIVE_LESSON_TOOLS, register_agent_native_lesson_tools,
)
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
