"""Verify Agent OS profile routing without opening MCP transports."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_os_execution_service import ast_grep_tool, mcp_server


class FakeServer:
    def __init__(self, name: str, registered=()):
        self.name = name
        self.names = set(registered)
        self.runs = []

    async def list_tools(self):
        return [SimpleNamespace(name=x) for x in sorted(self.names)]

    def remove_tool(self, name):
        self.names.remove(name)

    def tool(self, *, name):
        def attach(callback):
            self.names.add(name)
            return callback
        return attach

    def run(self, *, transport):
        self.runs.append(transport)


@pytest.fixture
def profile_harness(monkeypatch):
    # The actual register_ast_grep_tool checks trusted operator bindings
    # before registering anything. Satisfy that contract without I/O or git.
    root = Path(mcp_server.__file__).resolve().parents[4]
    assert (root / "scripts/agent_os_ast_grep_advisory.py").is_file()
    assert (root / "scripts/agent_os_ci_source_inventory.py").is_file()
    monkeypatch.setenv("AGENT_OS_AST_GREP_APPLICATION_ROOT", str(root))
    monkeypatch.setenv("AGENT_OS_AST_GREP_REPOSITORY_ROOT", str(root))
    monkeypatch.setenv("AGENT_OS_AST_GREP_HEAD", "a" * 40)
    monkeypatch.delenv("AGENT_OS_AST_GREP_BASE", raising=False)
    monkeypatch.delenv("AGENT_OS_AST_GREP_ALLOWED_ROOTS", raising=False)

    approved = set().union(*mcp_server._MCP_PUBLICATION_PROFILES.values())
    default = FakeServer("default", approved)
    created = []

    def factory(name):
        server = FakeServer(name)
        created.append(server)
        return server

    monkeypatch.setattr(mcp_server, "mcp", default)
    monkeypatch.setattr(mcp_server, "MCPServer", factory)
    return monkeypatch, default, created


def test_local_ast_grep_profile_exposes_exactly_one_tool(profile_harness):
    monkeypatch, default, created = profile_harness
    monkeypatch.setenv("AGENT_OS_MCP_TOOL_PROFILE", ast_grep_tool.PROFILE)
    try:
        mcp_server.main()
    except RuntimeError:
        pytest.fail("the approved local profile must start its isolated server", pytrace=False)
    assert len(created) == 1
    assert created[0].names == {ast_grep_tool.TOOL}
    assert created[0].runs == ["stdio"]
    assert default.runs == []
    assert ast_grep_tool.TOOL not in default.names


def test_unknown_profile_fails_closed_before_server_launch(profile_harness):
    monkeypatch, default, created = profile_harness
    monkeypatch.setenv("AGENT_OS_MCP_TOOL_PROFILE", "untrusted-profile")
    with pytest.raises(RuntimeError, match="Unrecognized AGENT_OS_MCP_TOOL_PROFILE"):
        mcp_server.main()
    assert created == []
    assert default.runs == []


@pytest.mark.parametrize("profile", sorted(mcp_server._MCP_PUBLICATION_PROFILES))
def test_approved_publication_profile_remains_separate(profile_harness, profile):
    monkeypatch, default, created = profile_harness
    monkeypatch.setenv("AGENT_OS_MCP_TOOL_PROFILE", profile)
    try:
        mcp_server.main()
    except RuntimeError:
        pytest.fail("the approved publication profile must start the default server", pytrace=False)
    assert created == []
    assert default.runs == ["stdio"]
    assert default.names == mcp_server._MCP_PUBLICATION_PROFILES[profile]
    assert ast_grep_tool.TOOL not in default.names


def test_unset_profile_uses_default_server(profile_harness):
    monkeypatch, default, created = profile_harness
    monkeypatch.delenv("AGENT_OS_MCP_TOOL_PROFILE", raising=False)
    mcp_server.main()
    assert created == []
    assert default.runs == ["stdio"]
    assert ast_grep_tool.TOOL not in default.names
