"""PR #4514 QA regressions R1: F-01/F-08/F-09/F-14 (failing-first)."""
from __future__ import annotations

import json

import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.coding_worker_lesson_session import LessonSessionRefused
from agent_os_execution_service.coding_worker_workspace import GitWorkspace, WorkerOutputReceipts
from agent_os_execution_service.lesson_reader_composition import SelectedLessonRowReader
from _scheduler_coding_worker_fixtures import verified_result, worker_request
from test_coding_worker_claude_scheduler_host import _host
from test_coding_worker_lesson_session import MODEL, VERSION, Worker

VALID = {
    "schema": "agent-os/lesson-session/v1", "outcome": "sufficient",
    "session_id": "s1", "model": MODEL, "packet_id": "p1",
    "selected_lesson_ids": ["LL-43"],
    "guidance_identity_sha256": "a" * 64, "context_sha256": "b" * 64,
    "assessment_request_id": "req_1", "receiving_request_id": "req_2",
    "request_id_source": "claude-code-reported",
}


def _store(tmp_path, evidence):
    folder = tmp_path / "journal"
    folder.mkdir(mode=0o700)
    journal = FileTaskRequestJournal(str(folder), task_id="coding-worker-output")
    store = WorkerOutputReceipts(journal, object.__new__(GitWorkspace))
    request = worker_request()
    completed = verified_result(request, files_changed=(), files_inspected=())
    store.write(request, completed, evidence)
    return store, request, completed


def test_trusted_ports_require_lesson_task():
    host, _, _ = _host()
    reader = SelectedLessonRowReader(
        lambda query: {"results": [], "has_more": False, "next_cursor": None})
    with pytest.raises(TypeError):
        host.trusted_scheduler_ports(reader)
    with pytest.raises(TypeError, match="lesson-task-required"):
        host.trusted_scheduler_ports(reader, lesson_task=None)


@pytest.mark.parametrize("evidence", [
    {"schema": "agent-os/lesson-session/v1", "outcome": "refused",
     "reason": "required-agent-lesson-not-relevant", "session_id": "s1"},
    {"schema": "agent-os/lesson-session/v1", "outcome": "sufficient",
     "session_id": "s2", "selected_lesson_ids": ["LL-999"]},
    {**VALID, "guidance_identity_sha256": "not-a-digest"},
    {**VALID, "receiving_request_id": "req_1"},
])
def test_completed_receipt_with_bad_lesson_evidence_does_not_settle(tmp_path, evidence):
    store, request, _ = _store(tmp_path, evidence)
    assert store.read(request) is None


def test_completed_receipt_with_valid_lesson_evidence_settles(tmp_path):
    store, request, completed = _store(tmp_path, VALID)
    assert store.read(request) == completed


def test_stream_events_without_session_id_are_refused():
    worker = Worker()
    worker.admit()
    worker.turn()
    worker._event({"type": "result", "is_error": False, "result": "{}"})
    stripped = [{k: v for k, v in event.items() if k != "session_id"}
                if event.get("subtype") != "init" else event
                for event in worker.stream]
    with pytest.raises(LessonSessionRefused, match="session-identity-mismatch"):
        worker.session.verify_stream(
            "\n".join(json.dumps(event) for event in stripped).encode(),
            model=MODEL, version=VERSION)
