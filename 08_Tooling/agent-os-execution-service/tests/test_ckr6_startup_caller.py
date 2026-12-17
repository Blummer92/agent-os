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
from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text
from agent_os_execution_service.ckr6_production.host import TaskNotStarted, WorkerRefused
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


RESULT = {"status": "sufficient", "selected_lesson_ids": [], "selected_lessons": []}


def verified_audit_record():
    """One gateway audit record proving the receiving-boundary pass."""
    claim = {"event": "advisory-guidance-composed", "lesson_count": 1,
             "context_sha256": "b" * 64, "guidance_identity_sha256": "c" * 64,
             "selection_provenance": "verified"}
    delivery = {"event": "provider-guidance-received",
                "classification": "provider-received-verified",
                "context_sha256": "b" * 64, "guidance_identity_sha256": "c" * 64,
                "body_sha256": "d" * 64, "provider_request_id": "req_011CPCanaryDryRun01"}
    events = [claim, {"event": "receipt-consumed"}, {"event": "model-call-started"},
              {"event": "model-call-completed"}, delivery]
    return {"kind": "ckr6-gateway", "admitted": True, "request_comment_id": 7,
            "result_sha256": sha256_text(canonical_json(RESULT)), "events": events}


@pytest.fixture(autouse=True)
def coherent_selection(monkeypatch):
    selected = [types.SimpleNamespace(
        lesson_id="LL-1", source_revision="rev-1", guidance_sha256="a" * 64)]
    monkeypatch.setattr(startup, "selection_from_verified_result", lambda result: selected)
    # Audit log starts empty; the worker's call appends the verified record.
    calls = {"n": 0}

    def audit_records(service):
        calls["n"] += 1
        return [] if calls["n"] == 1 else [verified_audit_record()]

    monkeypatch.setattr(startup, "_audit_records", audit_records)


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
        def __init__(self):
            super().__init__()
            self.calls = 0
        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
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


def test_nonzero_exit_worker_cannot_declare_itself_admitted():
    """QA probe: exit 7 + admitted:true + marker reason returned admitted."""
    payload = {"admitted": True, "reason": "SECRET MARKER", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload), returncode=7)
    service, _calls = fake_service(spawn=lambda *a, **k: (proc, None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "worker-exit-nonzero"
    assert outcome.output is None
    assert "SECRET" not in json.dumps(outcome.report)


def test_unbounded_reason_at_clean_exit_is_not_admitted():
    payload = {"admitted": True, "reason": "SECRET MARKER TEXT!", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload), returncode=0)
    service, _calls = fake_service(spawn=lambda *a, **k: (proc, None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.output is None
    assert "SECRET" not in json.dumps(outcome.report)


def test_task_not_started_at_start_is_bounded_outcome():
    """QA probe: TaskNotStarted at start_task escaped StartupOutcome."""
    service, _calls = fake_service()
    host = service.host()

    def refuse_start(metadata):
        raise TaskNotStarted("task-start-required-before-edit")

    host.start_task = refuse_start
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "task-start-required-before-edit"
    assert outcome.report["dispatched"] is False


def test_unverified_delivery_receipt_is_not_admitted_for_coding(monkeypatch):
    """QA probe: admitted output while audit said provider-guidance-unverified."""
    record = verified_audit_record()
    record["events"][-1] = {"event": "provider-guidance-unverified",
                            "reason": "provider-request-id-missing"}
    calls = {"n": 0}

    def audit_records(service):
        calls["n"] += 1
        return [] if calls["n"] == 1 else [record]

    monkeypatch.setattr(startup, "_audit_records", audit_records)
    service, _calls = fake_service()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.delivery_verified is False
    assert outcome.reason == "delivery-unverified"
    assert outcome.output is None
    assert outcome.report["delivery"]["state"] == "attempted-unverified"
    assert outcome.report["delivery"]["provider_received"] is False


def test_verified_delivery_is_carried_into_outcome_and_report():
    service, _calls = fake_service()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is True
    assert outcome.delivery_verified is True
    assert outcome.report["delivery"]["provider_received"] is True
    assert outcome.report["delivery"]["guidance_identity_sha256"] == "c" * 64
    assert outcome.report["delivery"]["provider_request_id"] == "req_011CPCanaryDryRun01"


# --- Scenario QA round 3 regressions (findings M + reason channel) ---

def test_unknown_clean_reason_slug_collapses_to_other_not_admitted():
    payload = {"admitted": True, "reason": "exfiltrated-secret-slug",
               "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload), returncode=0)
    service, _calls = fake_service(spawn=lambda *a, **k: (proc, None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement.")
    assert outcome.admitted is False
    assert outcome.reason == "other"
    assert "exfiltrated" not in json.dumps(outcome.report)


def test_grandchild_holding_stdout_timeout_returns_bounded():
    """Worker spawns a child inheriting stdout; both sleep. The
    timeout must kill the process group and return, not hang on
    the pipe the grandchild holds open."""
    import os
    import sys
    import time

    from agent_os_execution_service import ckr6_delivery_canary as canary

    script = ("import subprocess, sys, time; "
              "subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(30)']); "
              "time.sleep(30)")

    def spawn(task_id, argv, *, prompt_binding):
        proc = canary.plain_worker_spawner(
            [sys.executable, "-c", script],
            pass_fds=(), env={"AOS_GATEWAY_FD": "3"})
        assert os.getpgid(proc.pid) == proc.pid  # own session/group
        return proc, None

    service, _calls = fake_service(spawn=spawn)
    started = time.monotonic()
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement.",
        timeout=0.5)
    elapsed = time.monotonic() - started
    assert outcome.reason == "worker-timeout"
    assert elapsed < 5
