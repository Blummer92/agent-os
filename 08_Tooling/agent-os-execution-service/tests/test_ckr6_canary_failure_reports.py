"""Failure-report contract for ``run_canary`` (PR #4389).

Dedicated module for the bounded refusal reports added to
``ckr6_delivery_canary.run_canary``: every failure mode returns a text-free
report dict instead of raising, leaking a worker process, or leaking worker
stderr text. The end-to-end dry-run coverage stays in
``test_ckr6_delivery_canary.py``; these are unit-level branch tests with fake
host/worker seams.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import types

import pytest

from agent_os_execution_service import ckr6_delivery_canary as canary
from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject
from agent_os_execution_service.ckr6_production.host import TaskNotStarted, WorkerRefused
from agent_os_execution_service.ckr_guidance_delivery import DeliveryRefused

from test_ckr6_trusted_host import meta

HEAD = "c0ffee0123456789abcdef0123456789abcdef01"
SUBJECT = LandingSubject("Blummer92/agent-os", (4026,), 4300, HEAD, "task-1")


def fake_service(monkeypatch, *, spawn=None, selection=(), status="sufficient"):
    observation = types.SimpleNamespace(
        reason="result-consumed", request_comment_id=7,
        result={"status": status, "selected_lesson_ids": [], "selected_lessons": []})
    host = types.SimpleNamespace(
        start_task=lambda metadata: types.SimpleNamespace(observation=observation),
        spawn_worker=spawn or (lambda *a, **k: (_ for _ in ()).throw(AssertionError("no spawn"))))
    service = types.SimpleNamespace(host=lambda **kwargs: host)
    if isinstance(selection, Exception):
        monkeypatch.setattr(canary, "selection_from_verified_result",
                            lambda result: (_ for _ in ()).throw(selection))
    else:
        monkeypatch.setattr(canary, "selection_from_verified_result", lambda result: selection)
    monkeypatch.setattr(canary, "_audit_records", lambda service: [])
    return service


class FakeProc:
    def __init__(self, out="", err="", returncode=0):
        self.out, self.err, self.returncode = out, err, returncode
        self.killed = False

    def communicate(self, timeout=None):
        return self.out, self.err

    def kill(self):
        self.killed = True


def test_incoherent_selection_is_a_refusal_report_not_a_crash(monkeypatch):
    service = fake_service(monkeypatch, selection=DeliveryRefused("selection-incoherent-with-result"))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["review"] == {"reason": "selection-incoherent-with-result"}
    assert report["worker"] is None
    assert report["provider_received"] is False
    assert report["applied_proven"] is False


@pytest.mark.parametrize("refusal", [WorkerRefused("ckr6-not-enforcing"),
                                     TaskNotStarted("task-start-required-before-edit")])
def test_spawn_refusals_are_reports_not_crashes(monkeypatch, refusal):
    def refuse(*a, **k):
        raise refusal
    service = fake_service(monkeypatch, spawn=refuse)
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"] == {"returncode": None, "reason": str(refusal)}
    assert report["provider_received"] is False


def test_worker_timeout_kills_and_reaps_the_worker(monkeypatch):
    class SlowProc(FakeProc):
        def __init__(self):
            super().__init__()
            self.calls = 0
        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            self.returncode = -9
            return "", "secret-stderr-text"
    proc = SlowProc()
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"], timeout=0.01)
    assert proc.killed is True
    assert report["worker"]["returncode"] == -9
    assert report["worker"]["reason"] == "worker-timeout"
    assert report["worker"]["stderr_bytes"] == len("secret-stderr-text")
    assert report["worker"]["stderr_sha256"] == hashlib.sha256(b"secret-stderr-text").hexdigest()
    assert "secret-stderr-text" not in json.dumps(report)
    assert report["provider_received"] is False


@pytest.mark.parametrize("out", ["[]", '"text"', "42", "not json", ""])
def test_non_object_worker_output_is_a_report_not_a_type_error(monkeypatch, out):
    proc = FakeProc(out=out, err="boom")
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["reason"] == "worker-output-not-object"
    assert report["worker"]["stderr_sha256"] == hashlib.sha256(b"boom").hexdigest()
    assert "boom" not in json.dumps(report)


def test_dict_worker_output_is_merged_and_stderr_stays_text_free(monkeypatch):
    proc = FakeProc(out='{"admitted": false, "reason": "denied"}', err=b"bytes-stderr")
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["admitted"] is False
    assert report["worker"]["reason"] == "denied"
    assert report["worker"]["stderr_bytes"] == len(b"bytes-stderr")
    assert report["worker"]["stderr_sha256"] == hashlib.sha256(b"bytes-stderr").hexdigest()
    assert "bytes-stderr" not in json.dumps(report)


def test_clean_worker_output_adds_no_stderr_fields(monkeypatch):
    proc = FakeProc(out='{"admitted": true, "reason": "admitted"}', err="")
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert "stderr_bytes" not in report["worker"]
    assert "stderr_sha256" not in report["worker"]


@pytest.mark.parametrize("status", ["not-needed", "insufficient", "manual-review"])
def test_non_sufficient_result_dispatches_no_worker(monkeypatch, status):
    service = fake_service(monkeypatch, status=status)
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"] is None
    assert report["selected"] == []
    assert report["provider_received"] is False


def test_arbitrary_worker_fields_never_enter_report(monkeypatch):
    """QA probe: synthetic model_output in worker JSON was serialized."""
    proc = FakeProc(out='{"admitted": true, "reason": "admitted", '
                        '"model_output": "SECRET-MODEL-TEXT", "extra": [1, 2]}')
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["admitted"] is True
    assert report["worker"]["reason"] == "admitted"
    assert "model_output" not in report["worker"]
    assert "extra" not in report["worker"]
    assert "SECRET-MODEL-TEXT" not in json.dumps(report)


def test_unbounded_worker_reason_is_replaced_not_copied(monkeypatch):
    proc = FakeProc(out='{"admitted": false, "reason": "SECRET MARKER TEXT!"}')
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["reason"] == "worker-reason-invalid"
    assert "SECRET" not in json.dumps(report)


def test_stderr_digest_is_over_original_non_utf8_bytes(monkeypatch):
    raw = b"\xff\xfe\x80binary-stderr"
    proc = FakeProc(out='{"admitted": false, "reason": "denied"}', err=raw)
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["stderr_bytes"] == len(raw)
    assert report["worker"]["stderr_sha256"] == hashlib.sha256(raw).hexdigest()


# --- Scenario QA round 3 regressions (findings M + reason channel) ---

def test_unknown_clean_reason_slug_collapses_to_other(monkeypatch):
    proc = FakeProc(
        out='{"admitted": true, "reason": "exfiltrated-secret-slug"}')
    service = fake_service(monkeypatch, spawn=lambda *a, **k: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"]["reason"] == "other"
    assert report["worker"]["admitted"] is False
    assert "exfiltrated" not in json.dumps(report)


def test_grandchild_holding_stdout_timeout_returns_bounded(monkeypatch):
    """Worker spawns a child inheriting stdout; both sleep. The
    timeout must kill the process group and return bounded."""
    import os
    import sys
    import time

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

    service = fake_service(monkeypatch, spawn=spawn)
    started = time.monotonic()
    report = canary.run_canary(
        service, meta(), SUBJECT, ["worker"], timeout=0.5)
    elapsed = time.monotonic() - started
    assert report["worker"]["reason"] == "worker-timeout"
    assert elapsed < 5


@pytest.mark.parametrize("reason", [["admitted"], {"code": "admitted"}])
def test_malformed_reason_returns_bounded_canary_report(monkeypatch, reason):
    proc = FakeProc(out=json.dumps({"admitted": True, "reason": reason}))
    service = fake_service(monkeypatch, spawn=lambda *a, **kw: (proc, None))
    report = canary.run_canary(service, meta(), SUBJECT, ["worker"])
    assert report["worker"] == {
        "returncode": 0, "admitted": False, "reason": "worker-reason-invalid",
    }
