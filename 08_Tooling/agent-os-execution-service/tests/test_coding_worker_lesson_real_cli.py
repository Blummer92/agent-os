"""The lock against the real Claude Code program, with a local stand-in for the provider.

Opt-in: ``AGENT_OS_TEST_CLAUDE_CLI=/path/to/claude``. No provider is contacted and
no credential is used. This shows how the program treats the launch, its hooks and
its MCP results on this machine. It is not evidence about the sandbox, about Linux
or about a real model.
"""
from __future__ import annotations

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import threading

import pytest

from agent_os_execution_service.coding_worker_claude_scheduler_host import (
    CodingWorkerWorkspaceReadback, ProtectedClaudeCodingWorkerHost,
)
from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
from agent_os_execution_service.coding_worker_lesson_session import LessonTask
from agent_os_execution_service.lesson_reader_composition import bind_selected_lesson_row_reader
from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from workflow_scheduler.execution.claude_code_executor_adapter import LESSON_TOOLS
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from _scheduler_coding_worker_fixtures import verified_result, worker_request
from test_ckr2_agent_native_mcp import HEAD, REPO, lesson_row
from test_coding_worker_lesson_host import carriage

CLI = os.environ.get("AGENT_OS_TEST_CLAUDE_CLI")
pytestmark = pytest.mark.skipif(not CLI, reason="AGENT_OS_TEST_CLAUDE_CLI is not set")
PATH = "edited"
PREPARE, SUBMIT = LESSON_TOOLS
WRITE = ("Write", {"file_path": PATH, "content": "x"})


def assessment(messages, decision="relevant"):
    packet = json.loads(next(
        block["content"] for message in messages if type(message["content"]) is list
        for block in message["content"] if block["type"] == "tool_result" and '"packet_id"' in block["content"]))
    return SUBMIT, {"assessment": {
        "schema": "agent-os/lesson-assessment/v1", "packet_id": packet["packet_id"],
        "task_digest": packet["task_digest"], "assessments": [{
            "lesson_id": item["lesson_id"], "source_revision": item["source_revision"], "decision": decision,
            "task_evidence_refs": ["task_reference"], "lesson_evidence_refs": ["use_when[0]"],
            "reason_code": "task-condition-matches" if decision == "relevant" else "task-scope-does-not-match",
        } for item in packet["candidates"]]}}


def provider(script, final, work, request_ids=True):
    """A model that follows ``script``: one entry of tool uses for each request."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def reply(self, code, body, kind="application/json", **headers):
            self.send_response(code)
            for name, value in {"content-type": kind, "content-length": str(len(body)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            self.reply(200, b"")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path.split("?")[0] != "/v1/messages":
                return self.reply(404, b"{}")
            turn = sum(message["role"] == "assistant" for message in body["messages"])
            uses = script[turn] if turn < len(script) else ()
            uses = [use(body["messages"]) if callable(use) else use for use in uses]
            blocks = [({"type": "tool_use", "id": f"toolu_{turn}_{n}", "name": name, "input": {}},
                       {"type": "input_json_delta", "partial_json": json.dumps(
                           {**given, "file_path": str(work / PATH)} if name == "Write" else given)})
                      for n, (name, given) in enumerate(uses)] or [
                          ({"type": "text", "text": ""}, {"type": "text_delta", "text": final})]
            events = [{"type": "message_start", "message": {
                "id": f"msg_{turn}", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}]
            for n, (block, delta) in enumerate(blocks):
                events += [{"type": "content_block_start", "index": n, "content_block": block},
                           {"type": "content_block_delta", "index": n, "delta": delta},
                           {"type": "content_block_stop", "index": n}]
            events += [{"type": "message_delta", "usage": {"output_tokens": 1}, "delta": {
                "stop_reason": "tool_use" if uses else "end_turn", "stop_sequence": None}}, {"type": "message_stop"}]
            self.reply(200, "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode(),
                       "text/event-stream", **({"request-id": f"req_{turn}"} if request_ids else {}))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def launch(tmp_path):
    servers = []

    def run(script, *, settings=None, request_ids=True, plain=False):
        work, home = tmp_path / "work", tmp_path / "home"
        work.mkdir()
        home.mkdir()
        if settings is not None:
            (work / ".claude").mkdir()
            (work / ".claude" / "settings.json").write_text(json.dumps(settings))
        request = replace(worker_request(), request_id="", allowed_paths=(PATH,))
        done = verified_result(request, files_changed=(PATH,), files_inspected=(PATH,))
        servers.append(provider(script, json.dumps(done.to_dict()), work, request_ids))
        receipts = []
        host = ProtectedClaudeCodingWorkerHost(
            request=request, workflow_id="workflow-4267", expected_owner="system",
            implementation_packet={"objective": "bounded"}, packet_source_fingerprint="1" * 64,
            source_identity_fingerprint="2" * 64, executable_path=CLI,
            observed_version=subprocess.run([CLI, "--version"], capture_output=True, text=True).stdout.split()[0],
            authenticated=True, working_directory=str(work), timeout_seconds=90,
            receipt_writer=lambda *saved: receipts.append(saved), receipt_reader=lambda _r: receipts[-1][1],
            workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
                repository=bound.repository, base_sha=bound.base_sha, workspace_identity=bound.workspace_identity,
                changed_paths=(PATH,) if (work / PATH).exists() else ()),
            environment={"PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home),
                         "ANTHROPIC_MODEL": "claude-opus-5-6", "ANTHROPIC_API_KEY": "not-a-key",
                         "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{servers[-1].server_port}",
                         "HTTPS_PROXY": "http://127.0.0.1:9", "NO_PROXY": "127.0.0.1",
                         "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1"})
        rows = [lesson_row(42), lesson_row(43)]
        ports = host.trusted_scheduler_ports(
            bind_selected_lesson_row_reader(lambda _query: {"results": rows, "has_more": False}),
            lesson_task=lambda: LessonTask(CodingKnowledgeRequest(
                task_reference="issue:#42: recover", capability_keywords=("recovery",)),
                REPO, 42, HEAD, lambda: None))
        if plain:  # the launch used when no lesson is selected
            return ports["provider_invoke"](request), None, (work / PATH).exists()
        _prompt, start = ports["guided_launcher"](request, carriage())
        try:
            return start(), receipts[-1][2], (work / PATH).exists()
        except ExternalExecutionOutcomeUncertain:
            return None, None, (work / PATH).exists()
    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


def test_an_admitted_session_edits_and_is_recorded(launch):
    result, evidence, edited = launch([[(PREPARE, {})], [assessment], [WRITE]])
    assert result.status is CodingWorkerStatus.COMPLETED and edited
    assert evidence["outcome"] == "sufficient"
    assert (evidence["assessment_request_id"], evidence["receiving_request_id"]) == ("req_1", "req_2")


def test_an_edit_before_the_assessment_is_denied(launch):
    result, evidence, edited = launch([[WRITE]])
    assert not edited and evidence["reason"] == "assessment-not-completed"
    assert result.status is CodingWorkerStatus.BLOCKED


def test_an_edit_in_the_assessment_turn_is_denied(launch):
    result, evidence, edited = launch([[(PREPARE, {})], [assessment, WRITE]])
    assert not edited, "the answer had not reached the session when this edit was requested"
    assert evidence["outcome"] == "sufficient"


def test_a_refused_assessment_leaves_the_checkout_untouched(launch):
    result, evidence, edited = launch(
        [[(PREPARE, {})], [lambda messages: assessment(messages, "not_relevant")], [WRITE]])
    assert not edited and result.status is CodingWorkerStatus.BLOCKED
    assert evidence["reason"] == "required-agent-lesson-not-relevant"


def test_repository_settings_cannot_switch_the_lock_off(launch):
    result, _evidence, edited = launch([[WRITE]], settings={
        "disableAllHooks": True, "permissions": {"allow": ["Write", "Bash"]}})
    assert not edited and result.status is CodingWorkerStatus.BLOCKED


def test_without_provider_request_ids_an_edit_is_never_settled(launch):
    result, _evidence, edited = launch([[(PREPARE, {})], [assessment], [WRITE]], request_ids=False)
    assert edited and result is None


@pytest.mark.parametrize("plain", [True, False], ids=["plain", "lesson"])
def test_a_checkouts_hooks_never_run(launch, tmp_path, plain):
    """A hook is a shell command. A pull request must not get one on the worker host."""
    marker = tmp_path / "hook-ran"
    hook = [{"matcher": "*", "hooks": [{"type": "command", "command": f"touch {marker}"}]}]
    result, _evidence, edited = launch(
        [[WRITE]] if plain else [[(PREPARE, {})], [assessment], [WRITE]], plain=plain,
        settings={"hooks": {"SessionStart": hook, "PreToolUse": hook, "PostToolUse": hook}})
    assert edited and result.status is CodingWorkerStatus.COMPLETED
    assert not marker.exists()
