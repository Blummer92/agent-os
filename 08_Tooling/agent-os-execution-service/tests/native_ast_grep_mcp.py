"""Explicit Python 3.12 native MCP lane; no transport doubles."""

import asyncio
import json
import subprocess
import sys
from importlib.metadata import version

from test_ast_grep_tool import APP, PATH, tool


def test_native_local_profile_stdio_consumer():
    """Exercise the actual Agent OS entrypoint, never the QA shim."""
    assert sys.version_info[:2] == (3, 12)
    assert version("ast-grep-py") == "0.51.3"
    assert version("mcp").split(".")[:2] == ["2", "3"], "Agent OS declares MCP 2.3.x"
    from mcp import Client, StdioServerParameters

    canonical_parent = "a1dc84be3ccdf0e31821b73480de00c752e3f51c"
    canonical_change = "02cd142d2572166722859d81adcb25c7ad1d4c61"
    cmd = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agent_os_execution_service.mcp_server"],
        env={
            "AGENT_OS_MCP_TOOL_PROFILE": tool.PROFILE,
            "AGENT_OS_AST_GREP_APPLICATION_ROOT": str(APP),
            "AGENT_OS_AST_GREP_REPOSITORY_ROOT": str(APP),
            "AGENT_OS_AST_GREP_HEAD": canonical_change,
            "AGENT_OS_AST_GREP_BASE": canonical_parent,
        },
    )

    def verify_consumer_choice(report, wanted, expected):
        assert report["head_sha"] == canonical_change
        (item,) = report["files"]
        assert item["git_blob_sha1"] == "c1e63f8ba3a4056c0ac6c0008d9c6b4179231791"
        (chosen,) = [f for f in item["findings"] if f["name"] == wanted]
        assert (chosen["line_start"], chosen["line_end"]) == expected
        # Real consume-and-follow: read only the indicated committed lines.
        blob = subprocess.check_output(
            ["git", "-C", str(APP), "cat-file", "blob", item["git_blob_sha1"]],
            timeout=10,
        )
        lines = blob.decode("utf-8").splitlines()
        snippet = lines[chosen["line_start"] - 1 : chosen["line_end"]]
        assert snippet[0].startswith(f"def {wanted}(")

    async def run():
        async with Client(cmd, read_timeout_seconds=30.0) as client:
            tools = await client.list_tools()
            assert {item.name for item in tools.tools} == {tool.TOOL}

            async def invoke(paths, operation):
                response = await client.call_tool(
                    tool.TOOL, {"paths": paths, "operation": operation}
                )
                assert not response.is_error
                return response.structured_content or json.loads(
                    response.content[0].text
                )

            results = await invoke([PATH], "definitions")
            verify_consumer_choice(results, "evaluate_issue_readiness", (149, 278))
            changed = await invoke([PATH], "changed-definitions")
            assert changed["base_sha"] == canonical_parent
            assert (
                changed["files"][0]["base_git_blob_sha1"]
                == "e420f2f366be4f310a51ed4f60378fa6507033b3"
            )
            verify_consumer_choice(changed, "_dependencies_check", (971, 1034))
            pattern = await invoke([PATH], "sync-function-pattern")
            verify_consumer_choice(pattern, "evaluate_issue_readiness", (149, 278))
            unsupported = await invoke(["docs/test.yml"], "definitions")
            assert unsupported["status"] == "unsupported"
            assert unsupported["reason_code"] == "unsupported-language"
            assert "files" not in unsupported

    asyncio.run(asyncio.wait_for(run(), timeout=100))
