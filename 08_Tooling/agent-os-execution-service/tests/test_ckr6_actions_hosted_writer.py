"""Hosted writer composition: real Scheduler claim, fenced reservation, patch."""
from __future__ import annotations

import subprocess

import pytest

from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.coding_worker_contract import (
    CODING_WORKER_SCHEMA_VERSION, CodingWorkerResult, CodingWorkerStatus,
)

from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt


@pytest.fixture(autouse=True)
def _admitted(monkeypatch):
    receipt = admitting_receipt()
    monkeypatch.setattr(hosted, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "_authenticated_result", lambda *_a, **_k: {
        "status": "not-needed", "selected_lessons": [], "selected_lesson_ids": []})
    return receipt


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "mod.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(ws), "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "base"], check=True)
    return ws


def _result(request, changed=("mod.py",)):
    return CodingWorkerResult(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        request_id=request.request_id, task_id=request.task_id,
        repository=request.repository, base_sha=request.base_sha,
        workspace_identity=request.workspace_identity,
        status=CodingWorkerStatus.COMPLETED, summary="done",
        files_inspected=changed, files_changed=changed,
        commands_run=(), tests_run=(), test_result_ids=(), diagnostic_ids=(),
        assumption_ids=(), unresolved_question_ids=(), scope_violation_paths=(),
        blocked_reason_or_none=None, patch_identity_or_none="patch:hosted",
        result_sha_or_none=None,
    )


def test_coding_stage_settles_claim_and_captures_patch(tmp_path, _admitted):
    ws = _workspace(tmp_path)
    calls = []

    def provider(request):
        calls.append(request.request_id)
        (ws / "mod.py").write_text("x = 2\n")
        return _result(request)

    outcome = hosted.run_coding_stage(
        event(), _admitted, transport=object(), reader=object(),
        workspace=ws, state_dir=tmp_path / "state",
        allowed_paths=("mod.py",), provider_invoke=provider,
        verify_result=lambda *_: True,
    )
    assert calls and outcome["changed_paths"] == ["mod.py"]
    assert b"x = 2" in outcome["patch"]
    assert outcome["merge_authorized"] is False


def test_replay_of_same_task_cannot_relaunch(tmp_path, _admitted):
    ws = _workspace(tmp_path)
    state = {}

    def create(name, sha):
        if name in state:
            from scripts.agent_os_actions_native_claim import RefAlreadyExists
            raise RefAlreadyExists()
        state[name] = sha
        return name, sha

    hosted.reserve_claim(event(), _admitted, source_sha="a" * 40, attempt=1,
                         create_ref=create, read_ref=lambda n: state[n])
    with pytest.raises(hosted.HostedWriterBlocked,
                       match="native-claim-already-reserved"):
        hosted.reserve_claim(event(), _admitted, source_sha="a" * 40, attempt=1,
                             create_ref=create, read_ref=lambda n: state[n])


def test_unadmitted_receipt_never_reserves(_admitted):
    bad = dict(_admitted, admitted=False)
    with pytest.raises(hosted.HostedWriterBlocked):
        hosted.reserve_claim(event(), bad, source_sha="a" * 40, attempt=1,
                             create_ref=lambda *_: pytest.fail("write attempted"),
                             read_ref=lambda _: "a" * 40)


def test_workflow_scope_and_empty_scope_refused(_admitted):
    with pytest.raises(hosted.HostedWriterBlocked, match="workflow-scope"):
        hosted.build_worker_request(_admitted, (".github/workflows/x.yml",))
    with pytest.raises(hosted.HostedWriterBlocked, match="scope-empty"):
        hosted.build_worker_request(_admitted, ())


def test_patch_out_of_scope_refused(tmp_path):
    ws = _workspace(tmp_path)
    (ws / "other.py").write_text("y = 1\n")
    with pytest.raises(hosted.HostedWriterBlocked, match="out-of-scope"):
        hosted.capture_patch(ws, ("mod.py",))


def test_identity_is_deterministic_and_head_bound(_admitted):
    one = hosted.task_identity(_admitted)
    assert one == hosted.task_identity(dict(_admitted))
    assert one != hosted.task_identity(dict(_admitted, head_sha="b" * 40))
