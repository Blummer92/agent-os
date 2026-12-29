"""A stand-in ``claude`` for a lesson launch. It obeys the launch it was given, like the real program.

It starts the configured MCP server, asks the configured hook before every tool,
reports each finished batch, and prints the same stream of events. It never edits
by itself: ``tool`` says whether the hook allowed the call.
"""
from __future__ import annotations

import json
import subprocess
import sys


class LessonCli:
    def __init__(self, argv, *, request_ids=True, model=None, version="2.1.358"):
        option = lambda name: argv[argv.index(name) + 1]  # noqa: E731
        self.session, self.model = option("--session-id"), model or option("--model")
        (self.server_name, server), = json.loads(option("--mcp-config"))["mcpServers"].items()
        self.hooks = json.loads(option("--settings"))["hooks"]
        self.request_ids, self.turns = request_ids, 0
        self.mcp = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True)
        self._rpc("initialize", protocolVersion="2025-06-18", capabilities={},
                  clientInfo={"name": "double", "version": "1"})
        self._send(method="notifications/initialized")
        tools = [f"mcp__{self.server_name}__{tool['name']}" for tool in self._rpc("tools/list")["tools"]]
        self.emit(type="system", subtype="init", model=self.model, claude_code_version=version,
                  tools=["Edit", "Glob", "Grep", "Read", "Write", *tools],
                  mcp_servers=[{"name": self.server_name, "status": "connected"}])

    def emit(self, **event):
        print(json.dumps({"session_id": self.session, **event}), flush=True)

    def _send(self, **message):
        self.mcp.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.mcp.stdin.flush()

    def _rpc(self, method, **params):
        self._send(id=1, method=method, params=params)
        while True:
            answer = json.loads(self.mcp.stdout.readline())
            if answer.get("id") == 1:
                return answer["result"]

    def _hook(self, kind, **fields):
        (group,), event = self.hooks[kind], {"hook_event_name": kind, "session_id": self.session, **fields}
        return subprocess.run(group["hooks"][0]["command"], shell=True, input=json.dumps(event).encode(),
                              capture_output=True).returncode == 0

    def turn(self, *uses, text=None):
        """Run one assistant message and return whether each tool use was allowed, and its answer."""
        self.turns += 1
        blocks, outcome, batch, results = [], [], [], []
        for index, (name, arguments) in enumerate(uses):
            use = f"toolu_{self.turns}_{index}"
            blocks.append({"type": "tool_use", "id": use, "name": name, "input": arguments})
            allowed = self._hook("PreToolUse", tool_name=name, tool_input=arguments, tool_use_id=use)
            answer, failed = "ok", not allowed
            if allowed and name.startswith("mcp__"):
                reply = self._rpc("tools/call", name=name.split("__", 2)[2], arguments=arguments)
                failed = bool(reply.get("isError"))
                # Claude Code 2.1.358 passes on a structured result as one compact JSON string.
                answer = reply["content"] if failed else json.dumps(reply["structuredContent"], separators=(",", ":"))
            if allowed and not failed:
                batch.append({"tool_name": name, "tool_use_id": use, "tool_response": answer})
            results.append({"type": "tool_result", "tool_use_id": use, "is_error": failed, "content": answer})
            outcome.append((allowed and not failed, answer))
        if text is not None:
            blocks.append({"type": "text", "text": text})
        self.emit(type="assistant", parent_tool_use_id=None,
                  request_id=f"req_{self.turns}" if self.request_ids else None,
                  message={"id": f"msg_{self.turns}", "model": self.model, "content": blocks})
        if uses:
            self.emit(type="user", message={"content": results})
        if batch:
            self._hook("PostToolBatch", tool_calls=batch)
        return outcome

    def tool(self, name, **arguments):
        return self.turn((name, arguments))[0]

    def prepare(self):
        done, answer = self.tool(f"mcp__{self.server_name}__prepare_agent_lesson_candidates_tool")
        return json.loads(answer) if done else None

    def assessment(self, packet, decision="relevant"):
        reason = {"relevant": "task-condition-matches", "uncertain": "insufficient-evidence"}
        return (f"mcp__{self.server_name}__submit_agent_lesson_assessment_tool", {"assessment": {
            "schema": "agent-os/lesson-assessment/v1", "packet_id": packet["packet_id"],
            "task_digest": packet["task_digest"], "assessments": [{
                "lesson_id": item["lesson_id"], "source_revision": item["source_revision"], "decision": decision,
                "task_evidence_refs": ["task_reference"], "lesson_evidence_refs": ["use_when[0]"],
                "reason_code": reason.get(decision, "task-scope-does-not-match"),
            } for item in packet["candidates"]]}})

    def assess(self, decision="relevant"):
        packet = self.prepare()
        if packet is not None:
            self.turn(self.assessment(packet, decision))

    def finish(self, result, code=0):
        self.turn(text=result)
        self.emit(type="result", is_error=code != 0, result=result)
        self.mcp.stdin.close()
        self.mcp.wait(5)
        sys.exit(code)


def lesson_cli(argv, **options):
    return LessonCli(argv, **options) if "--mcp-config" in argv else None
