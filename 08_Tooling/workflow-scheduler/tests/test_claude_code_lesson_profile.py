"""The lesson launch profile: exact tools, no repository settings, and a hook that fails closed."""
import json
import shlex
import subprocess
import sys

import pytest

from workflow_scheduler.execution.claude_code_executor_adapter import (
    LESSON_TOOLS, ClaudeCodeAdapterError, ClaudeLessonLaunch, build_claude_code_invocation,
)

SESSION = "0b6d1f4e-3c0f-4a53-9b6f-2f3a5d1c7e11"
LAUNCH = dict(session_id=SESSION, model="claude-test-1", socket_path="/tmp/agent-os-lesson-x/s")
DEFAULT = ("/opt/claude", "-p", "--output-format", "json", "--permission-mode", "acceptEdits",
           "--max-turns", "8", "--no-session-persistence", "--no-chrome", "--disable-slash-commands",
           "--setting-sources=", "--strict-mcp-config",
           "--tools", "Read,Edit,Write,Glob,Grep", "--disallowedTools", "Bash,WebFetch,WebSearch,mcp__*")


def build(lesson=None, version="2.1.358", **changes):
    return build_claude_code_invocation(**{**dict(
        implementation_packet={"objective": "x"}, packet_source_fingerprint="1" * 64,
        source_identity_fingerprint="2" * 64, executable_path="/opt/claude", observed_version=version,
        authenticated=True, working_directory="/work", max_turns=8, lesson=lesson), **changes})


def option(argv, name):
    return argv[argv.index(name) + 1]


def test_the_default_profile_is_unchanged():
    assert build().argv == DEFAULT
    assert "lesson" not in build().prompt


def test_the_lesson_profile_adds_exactly_the_two_tools_and_pins_the_session():
    argv = build(ClaudeLessonLaunch(**LAUNCH)).argv
    assert option(argv, "--allowedTools").split(",") == list(LESSON_TOOLS)
    assert option(argv, "--tools") == "Read,Edit,Write,Glob,Grep"
    assert option(argv, "--disallowedTools") == "Bash,WebFetch,WebSearch"
    assert option(argv, "--session-id") == SESSION and option(argv, "--model") == "claude-test-1"
    assert option(argv, "--output-format") == "stream-json" and "--verbose" in argv
    # A pull request's own .claude/settings.json could otherwise switch the hook off.
    assert "--setting-sources=" in argv and "--strict-mcp-config" in argv
    assert list(json.loads(option(argv, "--mcp-config"))["mcpServers"]) == ["lessons"]


@pytest.mark.parametrize("lesson", [None, ClaudeLessonLaunch(**LAUNCH)], ids=["plain", "lesson"])
def test_no_launch_loads_the_checkouts_settings_hooks_or_mcp_servers(lesson):
    """The checkout is pull-request content, and its hooks are shell commands."""
    argv = build(lesson).argv
    assert argv.count("--setting-sources=") == argv.count("--strict-mcp-config") == 1
    assert ("--settings" in argv) is (lesson is not None), "only the host's own hooks are added"


def test_every_hook_fails_closed():
    settings = json.loads(option(build(ClaudeLessonLaunch(**LAUNCH)).argv, "--settings"))
    assert settings["disableAllHooks"] is False
    assert set(settings["hooks"]) == {"PreToolUse", "PostToolBatch"}
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "*"
    for (group,) in settings["hooks"].values():
        (hook,) = group["hooks"]
        assert hook["type"] == "command" and hook["onFailure"] == "block"


def test_the_prompt_explains_the_lock_without_a_second_packet_marker():
    prompt = build(ClaudeLessonLaunch(**LAUNCH)).prompt
    assert prompt.count("implementation_packet=") == 1
    assert "agent-os/lesson-assessment/v1" in prompt.partition("implementation_packet=")[0]


@pytest.mark.parametrize("version", ["2.1.233", "2.1.294"])
def test_a_version_whose_hooks_cannot_fail_closed_is_refused(version):
    with pytest.raises(ClaudeCodeAdapterError, match="cannot fail closed"):
        build(ClaudeLessonLaunch(**LAUNCH), version=version)
    build(version=version)  # the default profile does not depend on hooks


def test_the_first_supported_version_is_accepted():
    build(ClaudeLessonLaunch(**LAUNCH), version="2.1.295")


@pytest.mark.parametrize("change", [
    {"model": ""}, {"model": None}, {"model": "a b"}, {"model": "--resume"}, {"session_id": "x"},
    {"session_id": SESSION.upper()}, {"socket_path": "relative"}, {"socket_path": "/tmp/" + "x" * 100},
    {"python_path": "python3"},
])
def test_an_unpinned_or_unsafe_lesson_launch_is_refused(change):
    with pytest.raises(ClaudeCodeAdapterError):
        build(ClaudeLessonLaunch(**{**LAUNCH, **change}))


def hook_command(path):
    launch = ClaudeLessonLaunch(**{**LAUNCH, "socket_path": path, "python_path": sys.executable})
    settings = json.loads(option(build(launch).argv, "--settings"))
    return shlex.split(settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"])


def test_the_hook_blocks_when_the_host_is_gone(tmp_path):
    done = subprocess.run(hook_command("/tmp/agent-os-lesson-absent/s"), input=b"{}", capture_output=True, timeout=30)
    assert done.returncode == 2


@pytest.mark.parametrize("reply,code", [
    (b'{"deny": null}', 0), (b'{"deny": "locked"}', 2), (b"", 2), (b"{}", 2), (b"[]", 2), (b"garbage", 2),
    (b'{"deny": false}', 2), (b'{"deny": ""}', 2),
])
def test_the_hook_passes_only_an_explicit_answer(reply, code):
    import os
    import socket
    import tempfile
    import threading

    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = os.path.join(folder, "s")
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(1)

        def answer():
            connection, _ = server.accept()
            while connection.recv(4096):
                pass
            connection.sendall(reply)
            connection.close()
        thread = threading.Thread(target=answer)
        thread.start()
        done = subprocess.run(hook_command(path), input=b"{}", capture_output=True, timeout=30)
        thread.join()
        server.close()
    assert done.returncode == code
    assert done.stdout == b""
