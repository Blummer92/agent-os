"""Optional MCP analysis stays local, bounded and separate from governance."""

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from agent_os_execution_service import ast_grep_tool as tool

APP = Path(__file__).resolve().parents[3]
PATH = "scripts/agent_os_issue_acceptance/readiness.py"
HEAD = "a" * 40
BASE = "b" * 40


class Registrar:
    def tool(self, *, name):
        assert name == tool.TOOL

        def register(callback):
            self.invoke = callback
            return callback

        return register


@pytest.fixture
def invoke(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_OS_AST_GREP_APPLICATION_ROOT", str(APP))
    monkeypatch.setenv("AGENT_OS_AST_GREP_REPOSITORY_ROOT", str(tmp_path))
    monkeypatch.setenv("AGENT_OS_AST_GREP_HEAD", HEAD)
    monkeypatch.setenv("AGENT_OS_AST_GREP_BASE", BASE)
    monkeypatch.delenv("AGENT_OS_AST_GREP_ALLOWED_ROOTS", raising=False)
    server = Registrar()
    tool.register_ast_grep_tool(server)
    return server.invoke


def success(**updates):
    value = dict(
        schema="agent-os-ast-grep-advisory/1",
        status="observed",
        advisory_only=True,
        merge_authority=False,
        ckr_integration=False,
        operation="definitions",
        head_sha=HEAD,
        base_sha=None,
        engine={"name": "ast-grep-py", "version": "0.51.3"},
        files=[{"path": PATH}],
    )
    value.update(updates)
    return SimpleNamespace(returncode=0, stdout=json.dumps(value).encode())


@pytest.mark.parametrize(
    ("paths", "operation", "status", "reason"),
    [
        ([PATH], "prove-semantic-impact", "unsupported", "unsupported-operation"),
        (["workflow.yml"], "definitions", "unsupported", "unsupported-language"),
        ([], "definitions", "blocked", "invalid-path-inventory"),
        ([PATH, PATH], "definitions", "blocked", "invalid-path-inventory"),
        ([PATH] * 11, "definitions", "blocked", "invalid-path-inventory"),
    ],
)
def test_refuses_unbounded_requests_before_dispatch(
    invoke, monkeypatch, paths, operation, status, reason
):
    runner = Mock(side_effect=AssertionError("must not be called"))
    monkeypatch.setattr(tool.subprocess, "run", runner)
    assert_refusal(invoke(paths, operation), status, reason)
    runner.assert_not_called()



def assert_refusal(result, status, reason):
    # Exact shape also prohibits authority, findings or an action payload.
    assert result == {
        "schema": "agent-os-ast-grep-advisory/1",
        "status": status,
        "reason_code": reason,
        "advisory_only": True,
        "merge_authority": False,
        "ckr_integration": False,
    }

def test_exact_host_binding_and_clean_child_environment(invoke, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "do-not-inherit")
    runner = Mock(return_value=success(operation="changed-definitions", base_sha=BASE))
    monkeypatch.setattr(tool.subprocess, "run", runner)
    assert invoke([PATH], "changed-definitions")["status"] == "observed"
    args, kwargs = runner.call_args
    assert "--path=" + PATH in args[0]
    assert args[0][args[0].index("--revision") + 1] == HEAD
    assert args[0][args[0].index("--base-revision") + 1] == BASE
    assert kwargs["timeout"] == 25
    assert kwargs["env"]["PYTHONPATH"] == str(APP)
    assert "GH_TOKEN" not in kwargs["env"]
    assert kwargs["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize(
    "mutation",
    [
        {"head_sha": BASE},
        {"base_sha": BASE},
        {"merge_authority": True},
        {"engine": {"name": "ast-grep-py", "version": "0.0.0"}},
        {"files": [{"path": "wrong.py"}]},
        {"operation": "changed-definitions"},
    ],
)
def test_stale_mismatched_or_authoritative_child_output_refused(
    invoke, monkeypatch, mutation
):
    monkeypatch.setattr(tool.subprocess, "run", Mock(return_value=success(**mutation)))
    assert_refusal(invoke([PATH]), "blocked", "analysis-invalid-response")


def test_timeout_is_not_observed_success(invoke, monkeypatch):
    monkeypatch.setattr(
        tool.subprocess,
        "run",
        Mock(side_effect=subprocess.TimeoutExpired("fixture", 25)),
    )
    assert_refusal(invoke([PATH]), "blocked", "analysis-timeout")


def test_unavailable_analysis_is_blocked(invoke, monkeypatch):
    runner = Mock(side_effect=OSError("unavailable in fixture"))
    monkeypatch.setattr(tool.subprocess, "run", runner)
    assert_refusal(invoke([PATH]), "blocked", "analysis-unavailable")
    runner.assert_called_once()


def test_default_operator_roots_allow_local_registration(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_OS_AST_GREP_APPLICATION_ROOT", str(APP))
    monkeypatch.setenv("AGENT_OS_AST_GREP_REPOSITORY_ROOT", str(tmp_path))
    monkeypatch.setenv("AGENT_OS_AST_GREP_HEAD", HEAD)
    monkeypatch.delenv("AGENT_OS_AST_GREP_BASE", raising=False)
    monkeypatch.delenv("AGENT_OS_AST_GREP_ALLOWED_ROOTS", raising=False)
    server = Registrar()
    try:
        tool.register_ast_grep_tool(server)
    except (RuntimeError, TypeError):
        pytest.fail("unset optional roots must allow local registration", pytrace=False)
    assert callable(server.invoke)


def test_existing_profile_surfaces_never_register_structural_tool():
    from agent_os_execution_service import mcp_server

    assert tool.PROFILE not in mcp_server._MCP_PUBLICATION_PROFILES
    assert tool.TOOL not in {
        spec.name for spec in asyncio.run(mcp_server.mcp.list_tools())
    }
    assert all(
        tool.TOOL not in names
        for names in mcp_server._MCP_PUBLICATION_PROFILES.values()
    )


def test_host_roots_are_passed_without_expanding_tool_schema(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_OS_AST_GREP_APPLICATION_ROOT", str(APP))
    monkeypatch.setenv("AGENT_OS_AST_GREP_REPOSITORY_ROOT", str(tmp_path))
    monkeypatch.setenv("AGENT_OS_AST_GREP_HEAD", HEAD)
    monkeypatch.setenv("AGENT_OS_AST_GREP_ALLOWED_ROOTS", '["src/one","src/two"]')
    server = Registrar()
    tool.register_ast_grep_tool(server)
    runner = Mock(return_value=success())
    monkeypatch.setattr(tool.subprocess, "run", runner)
    assert server.invoke([PATH])["status"] == "observed"
    args = runner.call_args.args[0]
    assert [arg for arg in args if arg.startswith("--allowed-root=")] == [
        "--allowed-root=src/one",
        "--allowed-root=src/two",
    ]
    with pytest.raises(TypeError):
        server.invoke([PATH], allowed_roots=["."])


@pytest.mark.parametrize("value", ["bad", "[]", '{"root":"src"}', "[1]", "[null]"])
def test_invalid_operator_envelope_prevents_startup(monkeypatch, value):
    monkeypatch.setenv("AGENT_OS_AST_GREP_ALLOWED_ROOTS", value)
    with pytest.raises(RuntimeError, match="invalid operator source roots"):
        tool.register_ast_grep_tool(Registrar())
