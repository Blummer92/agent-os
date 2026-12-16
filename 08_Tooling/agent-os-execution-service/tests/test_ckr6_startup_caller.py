"""Production startup caller: lesson reaches the model outside the canary.

Fake host/worker seams only -- no GitHub, Notion, or provider traffic.
The dry-run proof is that a verified "sufficient" result dispatches the
worker exactly once with a task-derived prompt binding and returns the
model output to the host caller, while every other status dispatches
nothing.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import types

import pytest

from agent_os_execution_service import ckr6_startup_caller as startup
from agent_os_execution_service.ckr6_production.host import WorkerRefused
from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused

SECRET_OUTPUT = "model-text-that-must-not-enter-the-report"
SECRET_STDERR = "stderr-text-that-must-not-enter-the-report"


def make_metadata(**overrides):
    inputs = {
        "task_id": "task-1",
        "linked_issue_numbers": (4310,),
        "task_reference": "wire the startup caller",
    }
    inputs.update(overrides)
    return startup.build_metadata(**inputs)


class FakeProc:
    def __init__(self, out="", err="", returncode=0):
        self.out, self.err, self.returncode = out, err, returncode
        self.killed = False

    def communicate(self, timeout=None):
        return self.out, self.err

    def kill(self):
        self.killed = True


def fake_service(*, status="sufficient", spawn=None, selection=()):
    """A service whose host reports one task-start observation."""
    observation = types.SimpleNamespace(
        reason="result-consumed",
        request_comment_id=7,
        result={"status": status, "selected_lesson_ids": [], "selected_lessons": []},
    )
    calls = {"spawn": []}

    def default_spawn(task_id, argv, *, prompt_binding):
        calls["spawn"].append((task_id, argv, prompt_binding))
        payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
        return FakeProc(out=json.dumps(payload), err=SECRET_STDERR), None

    host = types.SimpleNamespace(
        start_task=lambda metadata: types.SimpleNamespace(observation=observation),
        spawn_worker=spawn or default_spawn,
    )
    service = types.SimpleNamespace(host=lambda **kwargs: host)
    return service, calls


@pytest.fixture(autouse=True)
def coherent_selection(monkeypatch):
    selected = [types.SimpleNamespace(
        lesson_id="LL-1", source_revision="rev-1", guidance_sha256="a" * 64)]
    monkeypatch.setattr(startup, "selection_from_verified_result", lambda result: selected)


def test_sufficient_result_dispatches_once_and_returns_output():
    service, calls = fake_service()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")

    assert outcome.admitted is True
    assert outcome.output == SECRET_OUTPUT
    assert outcome.report["dispatched"] is True
    assert outcome.report["selected"][0]["lesson_id"] == "LL-1"
    # Exactly one dispatch, with a prompt derived from this task --
    # never the canary's generic default.
    assert len(calls["spawn"]) == 1
    _task_id, _argv, prompt_binding = calls["spawn"][0]
    assert "wire the startup caller" in prompt_binding
    assert "Implement the caller." in prompt_binding
    assert prompt_binding != "Write the patch now."


def test_report_is_text_free():
    service, _calls = fake_service()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    rendered = json.dumps(outcome.report)
    assert SECRET_OUTPUT not in rendered
    assert SECRET_STDERR not in rendered
    assert outcome.report["worker"]["output_sha256"] == \
        hashlib.sha256(SECRET_OUTPUT.encode()).hexdigest()
    assert outcome.report["worker"]["stderr_sha256"] == \
        hashlib.sha256(SECRET_STDERR.encode()).hexdigest()
    assert outcome.report["applied_proven"] is False


def test_not_needed_dispatches_nothing_and_is_not_a_failure():
    service, calls = fake_service(status="not-needed")
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "knowledge-not-needed"
    assert outcome.output is None
    assert outcome.report["dispatched"] is False
    assert calls["spawn"] == []


@pytest.mark.parametrize("status", ["insufficient", "manual-review", "unavailable", None])
def test_unverified_status_never_dispatches(status):
    service, calls = fake_service(status=status)
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.report["dispatched"] is False
    assert calls["spawn"] == []


def test_incoherent_selection_refuses_without_dispatch(monkeypatch):
    def refuse(result):
        raise DeliveryRefused("selection-incoherent-with-result")
    monkeypatch.setattr(startup, "selection_from_verified_result", refuse)
    service, calls = fake_service()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.reason == "selection-incoherent-with-result"
    assert calls["spawn"] == []


def test_worker_refusal_is_a_named_outcome_not_a_crash():
    def refuse(task_id, argv, *, prompt_binding):
        raise WorkerRefused("ckr6-not-enforcing")
    service, _calls = fake_service(spawn=refuse)
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "ckr6-not-enforcing"
    assert outcome.report["worker"] == {"returncode": None, "reason": "ckr6-not-enforcing"}


def test_worker_timeout_kills_and_reaps():
    class SlowProc(FakeProc):
        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired("worker", timeout)
            self.returncode = -9
            return "", SECRET_STDERR
    proc = SlowProc()
    service, _calls = fake_service(spawn=lambda *a, **k: (proc, None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"],
        task_prompt="Implement the caller.", timeout=0.01)
    assert proc.killed is True
    assert outcome.reason == "worker-timeout"
    assert SECRET_STDERR not in json.dumps(outcome.report)


@pytest.mark.parametrize("out", ["[]", '"text"', "not json", ""])
def test_non_object_worker_output_is_a_named_refusal(out):
    service, _calls = fake_service(spawn=lambda *a, **k: (FakeProc(out=out), None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "worker-output-not-object"
    assert outcome.output is None


def test_denied_worker_returns_no_output_to_caller():
    payload = {"admitted": False, "reason": "guidance-mismatch", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload))
    service, _calls = fake_service(spawn=lambda *a, **k: (proc, None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.output is None


@pytest.mark.parametrize("issues", [(), (4310, 4311)])
def test_metadata_requires_exactly_one_linked_issue(issues):
    with pytest.raises(startup.StartupRefused, match="task-issue-link-not-unique"):
        make_metadata(linked_issue_numbers=issues)


def test_metadata_shape_is_validated():
    with pytest.raises(ValueError, match="task-id-invalid"):
        make_metadata(task_id="bad id!")


def test_blank_task_prompt_fails_before_dispatch():
    service, calls = fake_service()
    with pytest.raises(startup.StartupRefused, match="task-prompt-invalid"):
        startup.run_startup(service, make_metadata(), ["worker"], task_prompt="  ")
    assert calls["spawn"] == []
