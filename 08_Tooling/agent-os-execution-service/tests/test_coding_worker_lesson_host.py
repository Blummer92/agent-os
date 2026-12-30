"""The protected host with a lesson session: real processes, real socket, real CKR2 tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
from agent_os_execution_service import coding_worker_claude_scheduler_host as scheduler_host
from agent_os_execution_service.ckr6_scheduler_dispatch import GuidanceCarriage
from agent_os_execution_service.ckr_guidance_delivery import advisory_context
from agent_os_execution_service.coding_worker_claude_scheduler_host import (
    CodingWorkerWorkspaceReadback, ProtectedClaudeCodingWorkerHost,
)
from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
from agent_os_execution_service.coding_worker_lesson_session import LessonTask
from agent_os_execution_service.lesson_reader_composition import bind_selected_lesson_row_reader
from workflow_scheduler.execution.external_outcome import ExternalExecutionOutcomeUncertain
from _scheduler_coding_worker_fixtures import verified_result, worker_request
from test_ckr2_agent_native_mcp import HEAD, REPO, lesson_row
from test_coding_worker_lesson_session import guidance

PATH = "08_Tooling/workflow-scheduler/new.py"
SCRIPT = '''#!{python}
import sys
sys.path[:0] = {path!r}
from pathlib import Path
from claude_cli_double import lesson_cli
sys.stdin.read()
def edit(): Path("edited").write_text("x")
result = {result!r}
{body}
'''
NORMAL = '''
cli = lesson_cli(sys.argv)
cli.assess()
if cli.tool("Edit", file_path="x")[0]: edit()
cli.finish(result)
'''


@pytest.fixture
def host(tmp_path, monkeypatch):
    owned_socket_dirs: set[Path] = set()
    lesson_launch = scheduler_host.ClaudeLessonLaunch

    def track_lesson_launch(**kwargs):
        launch = lesson_launch(**kwargs)
        owned_socket_dirs.add(Path(launch.socket_path).parent)
        return launch

    monkeypatch.setattr(scheduler_host, "ClaudeLessonLaunch", track_lesson_launch)

    def make(body=NORMAL, *, rows=(42, 43), environment=None, version="2.1.358", current=lambda: None,
             timeout=30.0, read=None, lesson_task=None):
        work = tmp_path / "work"
        work.mkdir()
        request = worker_request()
        done = verified_result(request, files_changed=(PATH,), files_inspected=(PATH,))
        binary = tmp_path / "claude"
        binary.write_text(SCRIPT.format(python=sys.executable, path=[p for p in sys.path if p],
                                        result=json.dumps(done.to_dict()), body=body))
        binary.chmod(0o755)
        receipts = []
        made = ProtectedClaudeCodingWorkerHost(
            request=request, workflow_id="workflow-4267", expected_owner="system",
            implementation_packet={"objective": "bounded"}, packet_source_fingerprint="1" * 64,
            source_identity_fingerprint="2" * 64, executable_path=str(binary), observed_version=version,
            authenticated=True, working_directory=str(work),
            receipt_writer=lambda *saved: receipts.append(saved),
            receipt_reader=lambda _request: receipts[-1][1] if receipts else None,
            workspace_reader=lambda bound: CodingWorkerWorkspaceReadback(
                repository=bound.repository, base_sha=bound.base_sha, workspace_identity=bound.workspace_identity,
                changed_paths=(PATH,) if (work / "edited").exists() else ()),
            environment={"ANTHROPIC_MODEL": "claude-test-1"} if environment is None else environment,
            timeout_seconds=timeout)
        made.receipts, made.work = receipts, work
        table = [lesson_row(n) for n in rows]
        reader = bind_selected_lesson_row_reader(read or (lambda _query: {"results": table, "has_more": False}))
        made.ports = made.trusted_scheduler_ports(reader, lesson_task=lesson_task or (lambda: LessonTask(
            CodingKnowledgeRequest(task_reference="issue:#42: recover", capability_keywords=("recovery",)),
            REPO, 42, HEAD, current)))
        return made
    yield make
    leaked = {directory for directory in owned_socket_dirs if directory.exists()}
    assert not leaked, f"lesson socket directories left behind: {sorted(leaked)}"


def carriage(*lessons):
    lessons = lessons or (guidance(43),)
    return GuidanceCarriage("sufficient", lessons, "1" * 64, "2" * 64, advisory_context(lessons))


def run(made):
    _prompt, launch = made.ports["guided_launcher"](made.request, carriage())
    return launch()


def test_an_admitted_assessment_lets_the_worker_edit_and_is_recorded(host):
    made = host()
    result = run(made)
    assert result.status is CodingWorkerStatus.COMPLETED and (made.work / "edited").exists()
    (_request, saved, evidence), = made.receipts
    assert saved == result and evidence["outcome"] == "sufficient"
    assert evidence["assessment_request_id"] == "req_2" and evidence["receiving_request_id"] == "req_3"
    assert made._verify(made.request, result) is True


@pytest.mark.parametrize("body,reason", [
    (NORMAL.replace("cli.assess()", 'cli.assess("not_relevant")'), "required-agent-lesson-not-relevant"),
    (NORMAL.replace("cli.assess()", 'cli.assess("uncertain")'), "required-agent-lesson-uncertain"),
    (NORMAL.replace("cli.assess()", ""), "assessment-not-completed"),
    (NORMAL.replace("cli.assess()", "packet = cli.prepare()"), "assessment-not-completed"),
])
def test_an_attempt_that_is_not_admitted_ends_blocked_without_an_edit(host, body, reason):
    """Even a worker that claims success is recorded as a refused attempt."""
    made = host(body)
    result = run(made)
    assert not (made.work / "edited").exists()
    assert result.status is CodingWorkerStatus.BLOCKED and result.files_changed == ()
    assert result.blocked_reason_or_none == "ckr6-lesson-" + reason
    (_request, _saved, evidence), = made.receipts
    assert evidence["outcome"] == "refused" and evidence["reason"] == reason
    assert made._verify(made.request, result) is True


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError()])
def test_a_failed_lesson_search_ends_blocked(host, error):
    def read(_query):
        raise error
    result = run(host(read=read))
    assert result.blocked_reason_or_none == "ckr6-lesson-canonical-candidate-read-unavailable"


def test_a_missing_required_lesson_ends_blocked(host):
    assert run(host(rows=(42,))).blocked_reason_or_none == "ckr6-lesson-required-agent-lesson-source-missing"


def test_an_edit_in_the_assessment_turn_is_denied_but_the_next_one_works(host):
    made = host('''
cli = lesson_cli(sys.argv)
submit = cli.assessment(cli.prepare())
allowed = cli.turn(submit, ("Write", {"file_path": "x"}))
assert allowed[0][0] and not allowed[1][0]
if cli.tool("Edit", file_path="x")[0]: edit()
cli.finish(result)
''')
    assert run(made).status is CodingWorkerStatus.COMPLETED


def test_a_worker_that_ignores_the_hook_holds_the_claim(host):
    """Files changed without admission: nothing may settle and nothing may be retried."""
    made = host("cli = lesson_cli(sys.argv)\nedit()\ncli.finish(result)")
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        run(made)
    assert made.receipts == []


def test_edits_without_a_correlated_provider_request_hold_the_claim(host):
    made = host(NORMAL.replace("lesson_cli(sys.argv)", "lesson_cli(sys.argv, request_ids=False)"))
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        run(made)


def test_another_model_holds_the_claim(host):
    made = host(NORMAL.replace("lesson_cli(sys.argv)", 'lesson_cli(sys.argv, model="claude-other")'))
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        run(made)


def test_a_worker_that_never_answers_holds_the_claim(host):
    made = host("import time\ntime.sleep(60)", timeout=1.0)
    with pytest.raises(ExternalExecutionOutcomeUncertain):
        run(made)


def test_a_worker_that_fails_without_edits_settles_as_a_failure(host):
    made = host("cli = lesson_cli(sys.argv)\ncli.finish('no', code=1)")
    assert run(made).status is CodingWorkerStatus.EXECUTION_FAILURE


@pytest.mark.parametrize("changes", [
    {"environment": {}}, {"environment": {"ANTHROPIC_MODEL": ""}}, {"version": "2.1.294"},
])
def test_a_launch_that_could_not_be_locked_is_refused_before_any_claim(host, changes):
    made = host(**changes)
    with pytest.raises(ValueError):
        made.ports["guided_launcher"](made.request, carriage())


def test_a_task_that_cannot_be_read_is_refused_before_any_claim(host):
    made = host()

    def unavailable():
        raise RuntimeError("private detail")
    ports = made.trusted_scheduler_ports(bind_selected_lesson_row_reader(lambda _q: {}), lesson_task=unavailable)
    with pytest.raises(ValueError, match="^guided-Claude-lesson-task-unavailable$"):
        ports["guided_launcher"](made.request, carriage())


def test_not_needed_uses_the_plain_launch_with_no_lesson_session(host):
    """A signed ``not-needed`` admission codes normally, with every MCP tool still disallowed."""
    made = host("assert lesson_cli(sys.argv) is None\nedit()\n"
                "import json\nprint(json.dumps({'type': 'result', 'is_error': False, 'result': result}))")
    assert "mcp__*" in made.invocation.native_invocation.argv[-1]
    result = made.ports["provider_invoke"](made.request)
    assert result.status is CodingWorkerStatus.COMPLETED
    assert len(made.receipts[0]) == 2, "no lesson evidence is invented"


def test_the_two_socket_programs_use_a_python_the_sandbox_can_read():
    from agent_os_execution_service.coding_worker_sandbox import _SYSTEM
    from workflow_scheduler.execution.claude_code_executor_adapter import ClaudeLessonLaunch

    default = ClaudeLessonLaunch(session_id="", model="", socket_path="").python_path
    assert any(default.startswith(root + "/") for root in _SYSTEM) and Path(default).exists()
    assert os.access(default, os.X_OK)


def test_trusted_lesson_task_is_consumed_once_and_current_before_launch(host):
    """Kills accept-but-ignore lesson_task and a removed prelaunch currentness check."""
    events = []

    def task():
        events.append("lesson_task")
        return LessonTask(
            CodingKnowledgeRequest(task_reference="issue:#42: recover", capability_keywords=("recovery",)),
            REPO, 42, HEAD, lambda: events.append("require_current"),
        )

    made = host(lesson_task=task)
    prompt, launch = made.ports["guided_launcher"](made.request, carriage())
    assert isinstance(prompt, str) and callable(launch)
    # Scheduler has not claimed or launched the worker yet.
    assert events == ["lesson_task", "require_current"]
    assert made.receipts == []
    assert not (made.work / "edited").exists()


def test_a_stale_lesson_task_refuses_before_worker_process_or_receipt(host):
    """No admission-currentness check may be postponed until a worker MCP call."""
    events = []

    def current():
        events.append("require_current")
        raise RuntimeError("head no longer authorized")

    made = host(current=current)
    with pytest.raises(ValueError, match="^guided-Claude-lesson-task-not-current$"):
        made.ports["guided_launcher"](made.request, carriage())
    assert events == ["require_current"]
    assert made.receipts == []
    assert not (made.work / "edited").exists()
