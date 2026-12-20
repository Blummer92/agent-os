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
from agent_os_execution_service.ckr6_worker_process import WORKER_REASONS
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
        preflight_verdict=lambda _: "green",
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


# --- Mutmut survivor kills (PR4393): exact-output assertions -------------
# Every expected value below is the full output (dict / string / outcome),
# so a mutation to any key, value, branch condition, or call argument in
# build_metadata, task_prompt_binding, _delivery_evidence, run_startup, or
# _bounded_reason changes an asserted value and fails.

def _assert_exact(actual, expected):
    """Equality plus exact types (True != 1, False != 0 for our purposes)."""
    assert type(actual) is type(expected), f"expected type {type(expected)}, got {type(actual)}: {actual!r}"
    if isinstance(expected, dict):
        assert list(actual) == list(expected), f"expected keys {list(expected)}, got {list(actual)}"
        for key in expected:
            _assert_exact(actual[key], expected[key])
    elif isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected), f"expected {expected!r}, got {actual!r}"
        for actual_item, expected_item in zip(actual, expected):
            _assert_exact(actual_item, expected_item)
    else:
        assert actual == expected, f"expected {expected!r}, got {actual!r}"


def _assert_outcome(outcome, *, admitted, reason, output, report, delivery_verified):
    _assert_exact(
        (outcome.admitted, outcome.reason, outcome.output,
         outcome.report, outcome.delivery_verified),
        (admitted, reason, output, report, delivery_verified),
    )


_SELECTED = [{"lesson_id": "LL-1", "source_revision": "rev-1",
              "guidance_sha256": "a" * 64}]
_DELIVERY_VERIFIED = {
    "state": "provider-received", "provider_received": True, "audit_records": 1,
    "guidance_identity_sha256": "c" * 64, "context_sha256": "b" * 64,
    "provider_request_id": "req_011CPCanaryDryRun01",
}
_WORKER_ADMITTED = {
    "returncode": 0, "admitted": True, "reason": "admitted",
    "output_bytes": 41,
    "output_sha256": hashlib.sha256(SECRET_OUTPUT.encode()).hexdigest(),
    "stderr_bytes": 42,
    "stderr_sha256": hashlib.sha256(SECRET_STDERR.encode()).hexdigest(),
}


def _exact_report(**overrides):
    report = {
        "task_id": "task-1", "issue": 4310, "task_start": "result-consumed",
        "preflight": "GREEN" if overrides.get("status", "sufficient") in ("sufficient", "not-needed") else "BLOCKED",
        "request_comment_id": 7, "status": "sufficient",
        "selected": [dict(_SELECTED[0])], "worker": None, "dispatched": False,
        "delivery": {"state": "not-dispatched", "provider_received": False},
        "applied_proven": False,
    }
    report.update(overrides)
    return report


def _exact_service(*, result="__default__", reason="result-consumed",
                   request_comment_id=7, spawn=None, start_error=None):
    """Recording fake service; host(spawn_worker=...) installs the spawner."""
    if result == "__default__":
        result = dict(RESULT)
    observation = types.SimpleNamespace(
        reason=reason, request_comment_id=request_comment_id, result=result)
    calls = {"host_kwargs": [], "start": [], "spawn": []}

    def default_spawn(task_id, argv, *, prompt_binding):
        calls["spawn"].append((task_id, argv, prompt_binding))
        payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
        return FakeProc(out=json.dumps(payload), err=SECRET_STDERR), None

    def start_task(metadata):
        calls["start"].append(metadata)
        if start_error is not None:
            raise start_error
        return types.SimpleNamespace(observation=observation)

    host = types.SimpleNamespace(start_task=start_task,
                                 preflight_verdict=lambda _: "green" if request_comment_id else "blocked",
                                 spawn_worker=spawn or default_spawn)

    def host_factory(**kwargs):
        calls["host_kwargs"].append(kwargs)
        if "spawn_worker" in kwargs:
            host.spawn_worker = kwargs["spawn_worker"]
        return host

    return types.SimpleNamespace(host=host_factory), calls


def _run(service, **kwargs):
    kwargs.setdefault("task_prompt", "Implement the caller.")
    return startup.run_startup(service, make_metadata(), ["worker"], **kwargs)


# build_metadata: exact fields, exact refusal codes.

@pytest.mark.parametrize("hints,expected_hints", [
    (None, {}),
    ({}, {}),
    ({"ecosystem_hints": ["a", "b"]}, {"ecosystem_hints": ("a", "b")}),
    ({"ecosystem_hints": ["a", "b"], "language_hints": ("py",),
      "target_path_hints": []},
     {"ecosystem_hints": ("a", "b"), "language_hints": ("py",),
      "target_path_hints": ()}),
    ({"ecosystem_hints": "ab"}, {"ecosystem_hints": ("a", "b")}),
])
def test_build_metadata_exact_fields(hints, expected_hints):
    metadata = startup.build_metadata(
        task_id="task-1", linked_issue_numbers=[4310],
        task_reference="wire the startup caller", hints=hints)
    _assert_exact(
        (metadata.task_id, metadata.repository, metadata.linked_issue_numbers,
         metadata.task_reference, metadata.hints),
        ("task-1", "Blummer92/agent-os", (4310,),
         "wire the startup caller", expected_hints),
    )


@pytest.mark.parametrize("issues", [[], [4310, 4311], (4310, 4310), [1, 2, 3]])
def test_build_metadata_nonunique_issue_exact_reason(issues):
    with pytest.raises(startup.StartupRefused) as caught:
        make_metadata(linked_issue_numbers=issues)
    assert type(caught.value) is startup.StartupRefused
    assert str(caught.value) == "task-issue-link-not-unique"
    assert caught.value.args == ("task-issue-link-not-unique",)


@pytest.mark.parametrize("overrides,expected_reason", [
    ({"task_id": "bad id!"}, "task-id-invalid"),
    ({"task_id": ""}, "task-id-invalid"),
    ({"task_id": None}, "task-id-invalid"),
    ({"task_id": 4310}, "task-id-invalid"),
    ({"linked_issue_numbers": [0]}, "task-linked-issues-invalid"),
    ({"linked_issue_numbers": [-1]}, "task-linked-issues-invalid"),
    ({"linked_issue_numbers": [True]}, "task-linked-issues-invalid"),
    ({"linked_issue_numbers": ["4310"]}, "task-linked-issues-invalid"),
    ({"linked_issue_numbers": [4310.0]}, "task-linked-issues-invalid"),
    ({"task_reference": ""}, "task-reference-invalid"),
    ({"task_reference": "   "}, "task-reference-invalid"),
    ({"task_reference": None}, "task-reference-invalid"),
    ({"hints": {"bogus_hints": ["x"]}}, "task-hints-invalid"),
    ({"hints": {"ecosystem_hints": [1]}}, "task-hints-invalid"),
    ({"hints": {"ecosystem_hints": ["x"] * 21}}, "task-hints-invalid"),
])
def test_build_metadata_validation_exact_reasons(overrides, expected_reason):
    with pytest.raises(ValueError) as caught:
        make_metadata(**overrides)
    assert type(caught.value) is ValueError
    assert str(caught.value) == expected_reason


# task_prompt_binding: exact string, exact refusal.

@pytest.mark.parametrize("prompt,expected_prompt", [
    ("Implement the caller.", "Implement the caller."),
    ("  Implement the caller.  ", "Implement the caller."),
    ("\n\tline one\nline two\n", "line one\nline two"),
    ("x", "x"),
])
def test_task_prompt_binding_exact_string(prompt, expected_prompt):
    actual = startup.task_prompt_binding(make_metadata(), prompt)
    assert actual == (
        "Task task-1 for issue #4310: wire the startup caller\n\n"
        + expected_prompt)


@pytest.mark.parametrize("prompt", ["", "  ", " \n\t ", None, 4310, b"prompt",
                                    ["prompt"], True])
def test_task_prompt_binding_invalid_exact_reason(prompt):
    with pytest.raises(startup.StartupRefused) as caught:
        startup.task_prompt_binding(make_metadata(), prompt)
    assert str(caught.value) == "task-prompt-invalid"


def test_task_prompt_binding_rejects_str_subclass():
    class Prompt(str):
        pass
    with pytest.raises(startup.StartupRefused) as caught:
        startup.task_prompt_binding(make_metadata(), Prompt("Implement."))
    assert str(caught.value) == "task-prompt-invalid"


# _bounded_reason: exact table including slug boundaries.

def test_worker_reasons_vocabulary_is_exact():
    assert WORKER_REASONS == frozenset({
        "admitted", "denied", "guidance-mismatch", "closed", "bad-frame",
        "gateway-connection-closed", "dispatch-refused",
        "provider-call-failed", "admitted-model-failed", "invalid-request",
        "stream-not-started", "stream-consumed", "stream-aborted-no-retry",
        "session-admitted", "child-session-admitted", "unknown-session",
        "session-expired-needs-new-admission", "subagent-limit-reached",
        "session-turn-budget-exhausted", "composition-claim-not-unique",
        "provider-receipt-unsupported", "provider-request-id-missing",
        "invocation-id-reuse-mismatch", "invocation-in-flight",
        "ckr6-not-enforcing", "task-start-required-before-edit",
        "task-id-binding-mismatch", "task-start-failed",
        "task-preflight-not-enforcing", "task-preflight-not-admitted",
        "issue-link-not-unique", "one-shot-pilot-prompt-unbound",
        "one-shot-pilot-requires-guidance", "task-start-receipt-unavailable",
        "selection-incoherent-with-result", "knowledge-not-needed",
        "delivery-unverified", "worker-timeout", "worker-output-not-object",
        "worker-exit-nonzero", "worker-reason-invalid", "other",
    })


@pytest.mark.parametrize("value", sorted(WORKER_REASONS))
def test_bounded_reason_known_vocabulary_passes_through(value):
    assert startup._bounded_reason(value) == value


@pytest.mark.parametrize("value,expected", [
    ("exfiltrated-secret-slug", "other"),
    ("a", "other"),
    ("a-", "other"),
    ("a9-", "other"),
    ("z" * 64, "other"),
    ("a" + "0" * 63, "other"),
    ("z" * 65, "worker-reason-invalid"),
    ("a" + "0" * 64, "worker-reason-invalid"),
    ("", "worker-reason-invalid"),
    ("-a", "worker-reason-invalid"),
    ("9a", "worker-reason-invalid"),
    ("Admitted", "worker-reason-invalid"),
    ("ADMITTED", "worker-reason-invalid"),
    ("a_b", "worker-reason-invalid"),
    ("a b", "worker-reason-invalid"),
    ("a!", "worker-reason-invalid"),
    ("admitted!", "worker-reason-invalid"),
    ("admitted\n", "worker-reason-invalid"),
    (" admitted", "worker-reason-invalid"),
    ("admitted ", "worker-reason-invalid"),
    (None, "worker-reason-invalid"),
    (4310, "worker-reason-invalid"),
    (True, "worker-reason-invalid"),
    (b"admitted", "worker-reason-invalid"),
    (["admitted"], "worker-reason-invalid"),
    ({"admitted"}, "worker-reason-invalid"),
    ({"reason": "admitted"}, "worker-reason-invalid"),
])
def test_bounded_reason_exact_table(value, expected):
    assert startup._bounded_reason(value) == expected


def test_bounded_reason_rejects_str_subclass():
    class Reason(str):
        pass
    assert startup._bounded_reason(Reason("admitted")) == "worker-reason-invalid"
    assert startup._bounded_reason(Reason("clean-slug")) == "worker-reason-invalid"


# _delivery_evidence: exact dict for every branch.

def _evidence(monkeypatch, records, *, before=0, request_comment_id=7,
              result=None, service=None):
    seen = []
    if service is None:
        service = object()

    def audit_records(passed_service):
        seen.append(passed_service)
        if isinstance(records, BaseException):
            raise records
        return records

    monkeypatch.setattr(startup, "_audit_records", audit_records)
    actual = startup._delivery_evidence(
        service, before=before, request_comment_id=request_comment_id,
        result=dict(RESULT) if result is None else result)
    assert seen == [service]
    assert seen[0] is service
    return actual


def test_delivery_evidence_verified_exact_dict(monkeypatch):
    actual = _evidence(monkeypatch, [verified_audit_record()])
    _assert_exact(actual, _DELIVERY_VERIFIED)


@pytest.mark.parametrize("records", [
    RuntimeError("audit gone"), ValueError("bad"), None, 42,
    {"kind": "ckr6-gateway"},
])
def test_delivery_evidence_unreadable_exact_dict(monkeypatch, records):
    actual = _evidence(monkeypatch, records)
    _assert_exact(actual, {"state": "audit-unreadable",
                           "provider_received": False, "audit_records": 0})


@pytest.mark.parametrize("records,expected_count", [
    ([], 0),
    ([{"kind": "other"}, "junk", 42, None], 0),
    ([verified_audit_record(), verified_audit_record()], 2),
    ([verified_audit_record()] * 3, 3),
])
def test_delivery_evidence_count_invalid_exact_dict(
        monkeypatch, records, expected_count):
    actual = _evidence(monkeypatch, records)
    _assert_exact(actual, {"state": "audit-record-count-invalid",
                           "provider_received": False,
                           "audit_records": expected_count})


def test_delivery_evidence_filters_non_gateway_and_non_dict(monkeypatch):
    class Record(dict):
        pass
    records = [
        "junk", 42, None, ["kind"], {"kind": "other"},
        {"kind": "ckr6-gateway2"}, {"no-kind": True},
        Record(verified_audit_record()),
        verified_audit_record(),
    ]
    actual = _evidence(monkeypatch, records)
    _assert_exact(actual, _DELIVERY_VERIFIED)


@pytest.mark.parametrize("before,expected", [
    (0, {"state": "audit-record-count-invalid", "provider_received": False,
         "audit_records": 2}),
    (1, _DELIVERY_VERIFIED),
    (2, {"state": "audit-record-count-invalid", "provider_received": False,
         "audit_records": 0}),
    (5, {"state": "audit-record-count-invalid", "provider_received": False,
         "audit_records": 0}),
])
def test_delivery_evidence_before_slice_exact(monkeypatch, before, expected):
    records = [verified_audit_record(), verified_audit_record()]
    _assert_exact(_evidence(monkeypatch, records, before=before), expected)


@pytest.mark.parametrize("mutate", [
    {"admitted": False}, {"admitted": 1}, {"admitted": "true"},
    {"admitted": None}, {"request_comment_id": 8},
    {"request_comment_id": None}, {"request_comment_id": "7"},
    {"result_sha256": "0" * 64}, {"result_sha256": None},
])
def test_delivery_evidence_unbound_exact_dict(monkeypatch, mutate):
    # Trace proves provider-received, but the record does not bind to this
    # request/result: claim/delivery fields stay None, never leaked.
    record = verified_audit_record()
    record.update(mutate)
    actual = _evidence(monkeypatch, [record])
    _assert_exact(actual, {
        "state": "provider-received", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def test_delivery_evidence_wrong_result_exact_dict(monkeypatch):
    actual = _evidence(
        monkeypatch, [verified_audit_record()],
        result={"status": "sufficient", "selected_lesson_ids": ["LL-9"],
                "selected_lessons": []})
    _assert_exact(actual, {
        "state": "provider-received", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def test_delivery_evidence_missing_events_exact_dict(monkeypatch):
    record = verified_audit_record()
    del record["events"]
    _assert_exact(_evidence(monkeypatch, [record]), {
        "state": "invalid-trace", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def test_delivery_evidence_unverified_trace_exact_dict(monkeypatch):
    record = verified_audit_record()
    record["events"][-1] = {"event": "provider-guidance-unverified",
                            "reason": "provider-request-id-missing"}
    _assert_exact(_evidence(monkeypatch, [record]), {
        "state": "attempted-unverified", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def _evidence_with_trace(monkeypatch, *, state, inputs, record=None):
    """Delivery evidence with the trace readers pinned to exact values."""
    record = verified_audit_record() if record is None else record
    seen = {"state": [], "inputs": []}

    def fake_state(events):
        seen["state"].append(events)
        return state

    def fake_inputs(events):
        seen["inputs"].append(events)
        return inputs

    monkeypatch.setattr(startup, "gateway_delivery_state", fake_state)
    monkeypatch.setattr(startup, "gateway_delivery_inputs", fake_inputs)
    actual = _evidence(monkeypatch, [record])
    assert seen == {"state": [record["events"]], "inputs": [record["events"]]}
    assert seen["state"][0] is record["events"]
    return actual


_CLAIM = {"guidance_identity_sha256": "c" * 64, "context_sha256": "b" * 64}
_DELIVERY = {"provider_request_id": "req_exact"}


@pytest.mark.parametrize("inputs,expected", [
    ({"provider_claim": _CLAIM, "provider_delivery": _DELIVERY},
     {"state": "provider-received", "provider_received": True,
      "audit_records": 1, "guidance_identity_sha256": "c" * 64,
      "context_sha256": "b" * 64, "provider_request_id": "req_exact"}),
    # Bound, but claim/delivery absent: defaults are empty dicts, so the
    # fields are None (a None/no-default mutation crashes here).
    ({"launch_binding": {"classification": "x"}},
     {"state": "provider-received", "provider_received": True,
      "audit_records": 1, "guidance_identity_sha256": None,
      "context_sha256": None, "provider_request_id": None}),
    ({"provider_claim": _CLAIM},
     {"state": "provider-received", "provider_received": True,
      "audit_records": 1, "guidance_identity_sha256": "c" * 64,
      "context_sha256": "b" * 64, "provider_request_id": None}),
    ({"provider_delivery": _DELIVERY},
     {"state": "provider-received", "provider_received": True,
      "audit_records": 1, "guidance_identity_sha256": None,
      "context_sha256": None, "provider_request_id": "req_exact"}),
    ({"provider_claim": {}, "provider_delivery": {}},
     {"state": "provider-received", "provider_received": True,
      "audit_records": 1, "guidance_identity_sha256": None,
      "context_sha256": None, "provider_request_id": None}),
])
def test_delivery_evidence_bound_claim_delivery_exact(
        monkeypatch, inputs, expected):
    actual = _evidence_with_trace(
        monkeypatch, state={"state": "provider-received"}, inputs=inputs)
    _assert_exact(actual, expected)


@pytest.mark.parametrize("state", [{}, {"other": "provider-received"}])
def test_delivery_evidence_stateless_trace_is_invalid_trace(monkeypatch, state):
    actual = _evidence_with_trace(
        monkeypatch, state=state,
        inputs={"provider_claim": _CLAIM, "provider_delivery": _DELIVERY})
    _assert_exact(actual, {
        "state": "invalid-trace", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def test_delivery_evidence_inputs_without_received_state_not_bound(monkeypatch):
    # Everything binds except the state: not bound, fields stay None.
    # (An `and`->`or` mutation on the last bound conjunct flips this.)
    actual = _evidence_with_trace(
        monkeypatch, state={"state": "attempted-unverified"},
        inputs={"provider_claim": _CLAIM, "provider_delivery": _DELIVERY})
    _assert_exact(actual, {
        "state": "attempted-unverified", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


def test_delivery_evidence_empty_inputs_not_bound(monkeypatch):
    actual = _evidence_with_trace(
        monkeypatch, state={"state": "provider-received"}, inputs={})
    _assert_exact(actual, {
        "state": "provider-received", "provider_received": False,
        "audit_records": 1, "guidance_identity_sha256": None,
        "context_sha256": None, "provider_request_id": None})


# run_startup: exact outcome + report for every branch.

def test_run_startup_admitted_exact_outcome_and_calls(monkeypatch):
    selected = [
        types.SimpleNamespace(lesson_id="LL-1", source_revision="rev-1",
                              guidance_sha256="a" * 64),
        types.SimpleNamespace(lesson_id="LL-2", source_revision="rev-9",
                              guidance_sha256="e" * 64),
    ]
    seen_results = []
    monkeypatch.setattr(
        startup, "selection_from_verified_result",
        lambda result: seen_results.append(result) or selected)
    result = dict(RESULT)
    service, calls = _exact_service(result=result)
    metadata = make_metadata()
    outcome = startup.run_startup(
        service, metadata, ("worker", "--flag"),
        task_prompt="  Implement the caller.  ")
    _assert_outcome(
        outcome, admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(
            selected=_SELECTED + [{"lesson_id": "LL-2",
                                   "source_revision": "rev-9",
                                   "guidance_sha256": "e" * 64}],
            worker=dict(_WORKER_ADMITTED), dispatched=True,
            delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)
    assert calls["host_kwargs"] == [{}]
    assert calls["start"] == [metadata]
    assert calls["start"][0] is metadata
    assert seen_results == [RESULT]
    assert seen_results[0] is result
    assert calls["spawn"] == [(
        "task-1", ["worker", "--flag"],
        "Task task-1 for issue #4310: wire the startup caller\n\n"
        "Implement the caller.")]
    assert type(calls["spawn"][0][1]) is list


def test_run_startup_empty_selection_exact(monkeypatch):
    monkeypatch.setattr(startup, "selection_from_verified_result",
                        lambda result: [])
    service, _calls = _exact_service()
    _assert_outcome(
        _run(service), admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(selected=[], worker=dict(_WORKER_ADMITTED),
                             dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


@pytest.mark.parametrize("prompt", ["", "   ", None, 4310])
def test_run_startup_bad_prompt_refuses_before_host(prompt):
    service, calls = _exact_service()
    with pytest.raises(startup.StartupRefused) as caught:
        startup.run_startup(service, make_metadata(), ["worker"],
                            task_prompt=prompt)
    assert str(caught.value) == "task-prompt-invalid"
    assert calls == {"host_kwargs": [], "start": [], "spawn": []}


def test_run_startup_not_needed_exact():
    service, calls = _exact_service(
        result={"status": "not-needed", "selected_lesson_ids": [],
                "selected_lessons": []})
    _assert_outcome(
        _run(service), admitted=False, reason="knowledge-not-needed",
        output=None,
        report=_exact_report(status="not-needed", selected=[]),
        delivery_verified=False)
    assert calls["spawn"] == []


@pytest.mark.parametrize("result,expected_status,expected_reason", [
    ({"status": "insufficient"}, "insufficient", "lesson-status-insufficient"),
    ({"status": "manual-review"}, "manual-review",
     "lesson-status-manual-review"),
    ({"status": "unavailable"}, "unavailable", "lesson-status-unavailable"),
    ({"status": "sufficient-ish"}, "sufficient-ish",
     "lesson-status-sufficient-ish"),
    ({"status": None}, None, "lesson-status-malformed"),
    ({}, None, "lesson-status-malformed"),
    ({"status": ""}, "", "lesson-status-malformed"),
    ({"status": 0}, 0, "lesson-status-malformed"),
    ({"status": False}, False, "lesson-status-malformed"),
    ({"status": 4310}, 4310, "lesson-status-4310"),
    ({"status": True}, True, "lesson-status-True"),
    (None, None, "lesson-status-malformed"),
    ("sufficient", None, "lesson-status-malformed"),
    (["sufficient"], None, "lesson-status-malformed"),
    (4310, None, "lesson-status-malformed"),
])
def test_run_startup_unverified_status_exact(
        result, expected_status, expected_reason):
    service, calls = _exact_service(result=result)
    _assert_outcome(
        _run(service), admitted=False, reason=expected_reason, output=None,
        report=_exact_report(status=expected_status, selected=[]),
        delivery_verified=False)
    assert calls["spawn"] == []


def test_run_startup_dict_subclass_result_is_malformed():
    class Result(dict):
        pass
    service, calls = _exact_service(result=Result(RESULT))
    _assert_outcome(
        _run(service), admitted=False, reason="lesson-status-malformed",
        output=None, report=_exact_report(status=None, selected=[]),
        delivery_verified=False)
    assert calls["spawn"] == []


@pytest.mark.parametrize("error,expected_reason", [
    (TaskNotStarted("task-start-required-before-edit"),
     "task-start-required-before-edit"),
    (TaskNotStarted("some-unknown-slug"), "other"),
    (TaskNotStarted("NOT A SLUG!"), "worker-reason-invalid"),
    (WorkerRefused("ckr6-not-enforcing"), "ckr6-not-enforcing"),
    (WorkerRefused("unknown-clean-slug"), "other"),
    (WorkerRefused(""), "worker-reason-invalid"),
])
def test_run_startup_start_refusal_exact(error, expected_reason):
    service, calls = _exact_service(start_error=error)
    _assert_outcome(
        _run(service), admitted=False, reason=expected_reason, output=None,
        report=_exact_report(task_start=None, request_comment_id=None,
                             status=None, selected=[]),
        delivery_verified=False)
    assert calls["spawn"] == []


def test_run_startup_selection_refusal_exact(monkeypatch):
    def refuse(result):
        raise DeliveryRefused("selection-incoherent-with-result")
    monkeypatch.setattr(startup, "selection_from_verified_result", refuse)
    service, calls = _exact_service()
    report = _exact_report(selected=[])
    report["review"] = {"reason": "selection-incoherent-with-result"}
    _assert_outcome(
        _run(service), admitted=False,
        reason="selection-incoherent-with-result", output=None,
        report=report, delivery_verified=False)
    assert calls["spawn"] == []


@pytest.mark.parametrize("error,expected_reason", [
    (WorkerRefused("ckr6-not-enforcing"), "ckr6-not-enforcing"),
    (WorkerRefused("unknown-clean-slug"), "other"),
    (TaskNotStarted("task-start-required-before-edit"),
     "task-start-required-before-edit"),
    (TaskNotStarted("NOT A SLUG!"), "worker-reason-invalid"),
])
def test_run_startup_spawn_refusal_exact(error, expected_reason):
    def refuse(task_id, argv, *, prompt_binding):
        raise error
    service, _calls = _exact_service(spawn=refuse)
    _assert_outcome(
        _run(service), admitted=False, reason=expected_reason, output=None,
        report=_exact_report(
            preflight="BLOCKED", worker={"returncode": None, "reason": expected_reason}),
        delivery_verified=False)


def test_run_startup_spawner_argument_exact():
    # A falsy-but-present spawner is still passed through by identity.
    class FalsySpawner:
        def __bool__(self):
            return False
        def __call__(self, task_id, argv, *, prompt_binding):
            seen.append((task_id, argv, prompt_binding))
            payload = {"admitted": True, "reason": "admitted",
                       "output": SECRET_OUTPUT}
            return FakeProc(out=json.dumps(payload), err=SECRET_STDERR), None

    seen = []
    spawner = FalsySpawner()
    service, calls = _exact_service()
    outcome = startup.run_startup(
        service, make_metadata(), ("worker",),
        task_prompt="Implement the caller.", spawner=spawner)
    _assert_outcome(
        outcome, admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(worker=dict(_WORKER_ADMITTED), dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)
    assert calls["host_kwargs"] == [{"spawn_worker": spawner}]
    assert calls["host_kwargs"][0]["spawn_worker"] is spawner
    assert seen == [(
        "task-1", ["worker"],
        "Task task-1 for issue #4310: wire the startup caller\n\n"
        "Implement the caller.")]


def test_run_startup_timeout_exact():
    class SlowProc(FakeProc):
        def __init__(self):
            super().__init__()
            self.timeouts = []
        def communicate(self, timeout=None):
            self.timeouts.append(timeout)
            if len(self.timeouts) == 1:
                raise subprocess.TimeoutExpired("worker", timeout)
            self.returncode = -9
            return "", SECRET_STDERR

    proc = SlowProc()
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    outcome = _run(service, timeout=12.5)
    _assert_outcome(
        outcome, admitted=False, reason="worker-timeout", output=None,
        report=_exact_report(
            worker={"returncode": -9, "reason": "worker-timeout",
                    "stderr_bytes": 42,
                    "stderr_sha256":
                        hashlib.sha256(SECRET_STDERR.encode()).hexdigest()},
            dispatched=True),
        delivery_verified=False)
    assert proc.killed is True
    assert proc.timeouts == [12.5, 2.0]


@pytest.mark.parametrize("out,err,returncode,expected_worker", [
    ("[]", "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ('"text"', "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ("123", "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ("null", "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ("true", "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ("not json", "", 0,
     {"returncode": 0, "reason": "worker-output-not-object"}),
    ("", "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    (None, "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    (4310, "", 0, {"returncode": 0, "reason": "worker-output-not-object"}),
    ("[]", SECRET_STDERR, 3,
     {"returncode": 3, "reason": "worker-output-not-object",
      "stderr_bytes": 42,
      "stderr_sha256": hashlib.sha256(SECRET_STDERR.encode()).hexdigest()}),
    ("{}", "", 0, None),  # object: falls through to the final branch below
])
def test_run_startup_non_object_output_exact(
        out, err, returncode, expected_worker):
    proc = FakeProc(out=out, err=err, returncode=returncode)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    outcome = _run(service)
    if expected_worker is None:
        # "{}" is an object with no admitted/reason/output fields.
        _assert_outcome(
            outcome, admitted=False, reason="worker-reason-invalid",
            output=None,
            report=_exact_report(
                worker={"returncode": 0, "admitted": False,
                        "reason": "worker-reason-invalid", "output_bytes": 0,
                        "output_sha256": None},
                dispatched=True, delivery=dict(_DELIVERY_VERIFIED)),
            delivery_verified=True)
    else:
        _assert_outcome(
            outcome, admitted=False, reason="worker-output-not-object",
            output=None,
            report=_exact_report(worker=expected_worker, dispatched=True),
            delivery_verified=False)


def _payload_service(payload, *, returncode=0, err=""):
    proc = FakeProc(out=json.dumps(payload), err=err, returncode=returncode)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    return service


def _final_worker(*, returncode=0, admitted=False, reason="denied",
                  output=SECRET_OUTPUT, err=""):
    worker = {"returncode": returncode, "admitted": admitted, "reason": reason}
    if type(output) is str and output:
        raw = output.encode()
        worker["output_bytes"] = len(raw)
        worker["output_sha256"] = hashlib.sha256(raw).hexdigest()
    else:
        worker["output_bytes"] = 0
        worker["output_sha256"] = None
    if err:
        raw = err.encode() if type(err) is str else err
        worker["stderr_bytes"] = len(raw)
        worker["stderr_sha256"] = hashlib.sha256(raw).hexdigest()
    return worker


@pytest.mark.parametrize(
    "payload,returncode,expected_admitted,expected_reason,expected_output",
    [
        ({"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT},
         0, True, "admitted", SECRET_OUTPUT),
        ({"admitted": False, "reason": "denied", "output": SECRET_OUTPUT},
         0, False, "denied", None),
        ({"admitted": False, "reason": "guidance-mismatch",
          "output": SECRET_OUTPUT}, 0, False, "guidance-mismatch", None),
        ({"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT},
         7, False, "worker-exit-nonzero", None),
        ({"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT},
         -9, False, "worker-exit-nonzero", None),
        ({"admitted": True, "reason": "unknown-clean-slug",
          "output": SECRET_OUTPUT}, 0, False, "other", None),
        ({"admitted": True, "reason": "unknown-clean-slug",
          "output": SECRET_OUTPUT}, 7, False, "worker-exit-nonzero", None),
        ({"admitted": True, "reason": None, "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": True, "reason": ["admitted"], "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": True, "reason": {"code": "admitted"}, "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": True, "reason": 4310, "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": True, "reason": True, "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": True, "output": SECRET_OUTPUT},
         0, False, "worker-reason-invalid", None),
        ({"admitted": 1, "reason": "admitted", "output": SECRET_OUTPUT},
         0, False, "admitted", None),
        ({"admitted": "true", "reason": "admitted", "output": SECRET_OUTPUT},
         0, False, "admitted", None),
        ({"reason": "admitted", "output": SECRET_OUTPUT},
         0, False, "admitted", None),
        ({"admitted": True, "reason": "denied", "output": SECRET_OUTPUT},
         0, True, "denied", SECRET_OUTPUT),
        ({"admitted": True, "reason": "admitted", "output": 4310},
         0, True, "admitted", None),
        ({"admitted": True, "reason": "admitted", "output": None},
         0, True, "admitted", None),
        ({"admitted": True, "reason": "admitted"},
         0, True, "admitted", None),
        ({"admitted": True, "reason": "admitted", "output": ""},
         0, True, "admitted", ""),
        ({"admitted": True, "reason": "admitted", "output": ["x"]},
         0, True, "admitted", None),
        ({"admitted": True, "reason": "admitted", "output": "héllo"},
         0, True, "admitted", "héllo"),
    ])
def test_run_startup_final_branch_exact(
        payload, returncode, expected_admitted, expected_reason,
        expected_output):
    # Delivery is verified in every row (autouse audit fixture), so
    # delivery_verified is True even when the worker is not admitted.
    service = _payload_service(payload, returncode=returncode)
    _assert_outcome(
        _run(service), admitted=expected_admitted, reason=expected_reason,
        output=expected_output,
        report=_exact_report(
            worker=_final_worker(
                returncode=returncode, admitted=expected_admitted,
                reason=expected_reason, output=payload.get("output")),
            dispatched=True, delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


@pytest.mark.parametrize("err", ["", None, b"raw-stderr", "héllo-stderr"])
def test_run_startup_stderr_evidence_exact(err):
    payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload), err=err)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    _assert_outcome(
        _run(service), admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(
            worker=_final_worker(admitted=True, reason="admitted", err=err),
            dispatched=True, delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


def test_run_startup_bytes_worker_output_exact():
    payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload).encode(), err=SECRET_STDERR)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    _assert_outcome(
        _run(service), admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(worker=dict(_WORKER_ADMITTED), dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


def test_run_startup_false_returncode_is_clean_exit_exact():
    payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
    proc = FakeProc(out=json.dumps(payload), err=SECRET_STDERR,
                    returncode=False)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    outcome = _run(service)
    worker = dict(_WORKER_ADMITTED, returncode=False)
    _assert_outcome(
        outcome, admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(worker=worker, dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)
    assert outcome.report["worker"]["returncode"] is False


def _audit_sequence(monkeypatch, sequence):
    """_audit_records returns/raises each sequence item in turn."""
    items = list(sequence)
    calls = []

    def audit_records(service):
        calls.append(service)
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(startup, "_audit_records", audit_records)
    return calls


_UNVERIFIED_DELIVERY = {
    "state": "attempted-unverified", "provider_received": False,
    "audit_records": 1, "guidance_identity_sha256": None,
    "context_sha256": None, "provider_request_id": None,
}


def _unverified_record():
    record = verified_audit_record()
    record["events"][-1] = {"event": "provider-guidance-unverified",
                            "reason": "provider-request-id-missing"}
    return record


@pytest.mark.parametrize("payload,expected_reason", [
    ({"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT},
     "delivery-unverified"),
    # Worker already denied: reason stays "denied", not delivery-unverified.
    ({"admitted": False, "reason": "denied", "output": SECRET_OUTPUT},
     "denied"),
    ({"admitted": True, "reason": "unknown-clean-slug",
      "output": SECRET_OUTPUT}, "other"),
])
def test_run_startup_unverified_delivery_exact(
        monkeypatch, payload, expected_reason):
    _audit_sequence(monkeypatch, [[], [_unverified_record()]])
    service = _payload_service(payload, err=SECRET_STDERR)
    _assert_outcome(
        _run(service), admitted=False, reason=expected_reason, output=None,
        report=_exact_report(
            worker=_final_worker(admitted=False, reason=expected_reason,
                                 err=SECRET_STDERR),
            dispatched=True, delivery=dict(_UNVERIFIED_DELIVERY)),
        delivery_verified=False)


def test_run_startup_audit_always_unreadable_exact(monkeypatch):
    _audit_sequence(monkeypatch, [RuntimeError("audit gone")])
    service, _calls = _exact_service()
    _assert_outcome(
        _run(service), admitted=False, reason="delivery-unverified",
        output=None,
        report=_exact_report(
            worker=_final_worker(admitted=False, reason="delivery-unverified",
                                 err=SECRET_STDERR),
            dispatched=True,
            delivery={"state": "audit-unreadable", "provider_received": False,
                      "audit_records": 0}),
        delivery_verified=False)


def test_run_startup_audit_before_failure_then_verified_exact(monkeypatch):
    # audit_before read fails (-> 0), delivery read then succeeds.
    _audit_sequence(monkeypatch,
                    [RuntimeError("transient"), [verified_audit_record()]])
    service, _calls = _exact_service()
    _assert_outcome(
        _run(service), admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(worker=dict(_WORKER_ADMITTED), dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


def test_run_startup_audit_before_offset_exact(monkeypatch):
    # Two pre-existing gateway records must be sliced off by audit_before.
    old = [verified_audit_record(), verified_audit_record()]
    _audit_sequence(monkeypatch, [old, old + [verified_audit_record()]])
    service, _calls = _exact_service()
    _assert_outcome(
        _run(service), admitted=True, reason="admitted", output=SECRET_OUTPUT,
        report=_exact_report(worker=dict(_WORKER_ADMITTED), dispatched=True,
                             delivery=dict(_DELIVERY_VERIFIED)),
        delivery_verified=True)


def test_run_startup_no_new_audit_record_exact(monkeypatch):
    _audit_sequence(monkeypatch, [[], []])
    service, _calls = _exact_service()
    _assert_outcome(
        _run(service), admitted=False, reason="delivery-unverified",
        output=None,
        report=_exact_report(
            worker=_final_worker(admitted=False, reason="delivery-unverified",
                                 err=SECRET_STDERR),
            dispatched=True,
            delivery={"state": "audit-record-count-invalid",
                      "provider_received": False, "audit_records": 0}),
        delivery_verified=False)


@pytest.mark.parametrize("provider_received,expected_admitted,"
                         "expected_reason,expected_verified", [
    (True, True, "admitted", True),
    (1, True, "admitted", True),
    ("yes", True, "admitted", True),
    (False, False, "delivery-unverified", False),
    (0, False, "delivery-unverified", False),
    ("", False, "delivery-unverified", False),
    (None, False, "delivery-unverified", False),
])
def test_run_startup_delivery_seam_exact(
        monkeypatch, provider_received, expected_admitted, expected_reason,
        expected_verified):
    delivery = {"state": "custom-state",
                "provider_received": provider_received, "audit_records": 1}
    seen = []

    def fake_delivery(service, *, before, request_comment_id, result):
        seen.append((service, before, request_comment_id, result))
        return delivery

    monkeypatch.setattr(startup, "_delivery_evidence", fake_delivery)
    # audit_before reads two pre-existing records.
    _audit_sequence(monkeypatch, [[{"kind": "x"}, {"kind": "y"}]])
    service, _calls = _exact_service()
    outcome = _run(service)
    _assert_outcome(
        outcome, admitted=expected_admitted, reason=expected_reason,
        output=SECRET_OUTPUT if expected_admitted else None,
        report=_exact_report(
            worker=_final_worker(admitted=expected_admitted,
                                 reason=expected_reason, err=SECRET_STDERR),
            dispatched=True, delivery=dict(delivery)),
        delivery_verified=expected_verified)
    assert seen == [(service, 2, 7, RESULT)]
    assert seen[0][0] is service
    assert outcome.delivery_verified is expected_verified
    assert outcome.admitted is expected_admitted


def test_run_startup_observation_fields_exact():
    service, calls = _exact_service(reason=None, request_comment_id=None)
    outcome = _run(service)
    assert outcome.report == _exact_report(task_start=None, request_comment_id=None, preflight="BLOCKED", selected=[])
    assert not outcome.admitted and not calls["spawn"]


@pytest.mark.parametrize("status", ["sufficient", "not-needed"])
@pytest.mark.parametrize("verdict", ["blocked", "pending", "observe-only", "disabled"])
def test_cli_cannot_promote_an_unverified_observation(status, verdict):
    service, calls = fake_service(status=status)
    service.host().preflight_verdict = lambda _: verdict
    outcome = _run(service)
    assert outcome.report["preflight"] == ("PENDING" if verdict == "pending" else "BLOCKED")
    assert not outcome.admitted and not calls["spawn"]


def test_run_startup_selection_refusal_without_args_exact(monkeypatch):
    def refuse(result):
        raise DeliveryRefused()
    monkeypatch.setattr(startup, "selection_from_verified_result", refuse)
    service, calls = _exact_service()
    report = _exact_report(selected=[])
    report["review"] = {"reason": "delivery-refused"}
    _assert_outcome(
        _run(service), admitted=False, reason="delivery-refused", output=None,
        report=report, delivery_verified=False)
    assert calls["spawn"] == []


def test_run_startup_default_timeout_exact():
    timeouts = []

    class RecordingProc(FakeProc):
        def communicate(self, timeout=None):
            timeouts.append(timeout)
            return super().communicate(timeout=timeout)

    payload = {"admitted": True, "reason": "admitted", "output": SECRET_OUTPUT}
    proc = RecordingProc(out=json.dumps(payload), err=SECRET_STDERR)
    service, _calls = _exact_service(spawn=lambda *a, **k: (proc, None))
    outcome = _run(service)
    assert outcome.admitted is True
    assert timeouts == [180]


def test_delivery_evidence_request_id_equality_not_identity(monkeypatch):
    record = verified_audit_record()
    record["request_comment_id"] = True
    _assert_exact(
        _evidence(monkeypatch, [record], request_comment_id=1),
        _DELIVERY_VERIFIED)


def test_delivery_evidence_provider_received_is_bool(monkeypatch):
    class TruthyState(str):
        def __eq__(self, other):
            return 1
        __hash__ = str.__hash__

    state_value = TruthyState("provider-received")
    actual = _evidence_with_trace(
        monkeypatch, state={"state": state_value},
        inputs={"provider_claim": _CLAIM, "provider_delivery": _DELIVERY})
    assert actual["provider_received"] is True
    assert actual["state"] is state_value
    _assert_exact(actual, {
        "state": state_value, "provider_received": True, "audit_records": 1,
        "guidance_identity_sha256": "c" * 64, "context_sha256": "b" * 64,
        "provider_request_id": "req_exact"})


# _delivery_evidence: an unknown starting count is never read as "from 0".

@pytest.mark.parametrize("before", [None, "0", 0.0])
def test_delivery_evidence_non_integer_before_is_unreadable(monkeypatch, before):
    actual = _evidence(monkeypatch, [verified_audit_record()], before=before)
    _assert_exact(actual, {"state": "audit-unreadable",
                           "provider_received": False, "audit_records": 0})


# run_startup: worker stdout that parses but is not an object is refused.

@pytest.mark.parametrize("out", ["", "not json", "null", "[]", '"admitted"', "0", None, b"{"])
def test_run_startup_worker_output_not_object_exact(out):
    service, _calls = fake_service(
        spawn=lambda *a, **k: (FakeProc(out=out, err=SECRET_STDERR), None))
    outcome = startup.run_startup(
        service, make_metadata(), ["worker"], task_prompt="Implement the caller.")
    assert outcome.admitted is False
    assert outcome.reason == "worker-output-not-object"
    assert outcome.output is None
    assert outcome.report["worker"]["reason"] == "worker-output-not-object"
    assert outcome.report["worker"]["returncode"] == 0
    assert SECRET_STDERR not in json.dumps(outcome.report)


# stage_startup_worker: exact argv and staged files.

def test_stage_startup_worker_exact_argv_and_files(tmp_path):
    import sys

    from agent_os_execution_service.ckr6_model_gateway import worker_client

    directory = tmp_path / "nested" / "worker"
    argv = startup.stage_startup_worker(directory)
    script = directory / "startup_worker.py"
    assert argv == [sys.executable, "-I", str(script)]
    assert type(argv) is list
    assert sorted(p.name for p in directory.iterdir()) == [
        "startup_worker.py", "worker_client.py"]
    assert script.read_text() == startup._WORKER
    with open(worker_client.__file__, "rb") as source:
        assert (directory / "worker_client.py").read_bytes() == source.read()
    # Staging again into the same directory is allowed and idempotent.
    assert startup.stage_startup_worker(directory) == argv
    assert script.read_text() == startup._WORKER


def test_staged_startup_worker_prints_only_the_three_fields(tmp_path):
    argv = startup.stage_startup_worker(tmp_path)
    # Replace the gateway client with a stub so the staged script runs
    # without a gateway: it must print exactly admitted/reason/output.
    (tmp_path / "worker_client.py").write_text(textwrap_stub())
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          env={"AOS_GATEWAY_FD": "9"}, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "admitted": True, "reason": "admitted", "output": "fd=9"}


def textwrap_stub():
    return (
        "class GatewayClient:\n"
        "    def __init__(self, fd):\n"
        "        self.fd = fd\n"
        "    def invoke(self):\n"
        "        return {'admitted': True, 'reason': 'admitted',\n"
        "                'output': 'fd=%d' % self.fd, 'secret': 'never'}\n"
    )


# main: guarded CLI, exact stdout and exit codes, no live traffic.

_READY = {"ready": True, "missing": [], "worker_isolation": "kernel-isolated",
          "live_provider": False}


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """Patch every side-effecting seam of ``main`` with recording fakes."""
    seen = {"preflight": 0, "service": 0, "stage": [], "run": [],
            "metadata": [], "ready": dict(_READY),
            "outcome": startup.StartupOutcome(
                True, "admitted", SECRET_OUTPUT, {"z": 1, "a": 2})}
    service = object()
    staged = ["python", "-I", "staged-worker.py"]

    def preflight():
        seen["preflight"] += 1
        return seen["ready"]

    def build_service():
        seen["service"] += 1
        return service

    def stage(directory):
        assert directory.is_dir()
        seen["stage"].append(directory)
        return staged

    def run(passed_service, metadata, argv, **kwargs):
        seen["run"].append((passed_service, metadata, argv, kwargs))
        return seen["outcome"]

    real_build_metadata = startup.build_metadata

    def build_metadata(**kwargs):
        seen["metadata"].append(kwargs)
        return real_build_metadata(**kwargs)

    monkeypatch.setattr(startup, "preflight", preflight)
    monkeypatch.setattr(startup, "build_production_ckr6_service", build_service)
    monkeypatch.setattr(startup, "stage_startup_worker", stage)
    monkeypatch.setattr(startup, "run_startup", run)
    monkeypatch.setattr(startup, "build_metadata", build_metadata)
    seen["service_obj"], seen["staged"] = service, staged
    return seen


_RUN_ARGS = ["run", "--task-id", "task-1", "--issue", "4310",
             "--confirm-issue", "4310", "--task-reference", "wire it",
             "--task-prompt", "Implement the caller."]


@pytest.mark.parametrize("ready,code", [(True, 0), (False, 1)])
def test_main_preflight_prints_sorted_readiness(cli, capsys, ready, code):
    cli["ready"] = {"worker_isolation": "x", "ready": ready, "missing": ["m"]}
    assert startup.main(["preflight"]) == code
    out = capsys.readouterr().out
    assert out == json.dumps(cli["ready"], sort_keys=True) + "\n"
    assert out.index('"missing"') < out.index('"ready"') < out.index('"worker_isolation"')
    assert cli["preflight"] == 1
    assert cli["service"] == 0 and cli["run"] == [] and cli["stage"] == []


def test_main_run_refuses_when_not_ready(cli, capsys):
    cli["ready"] = {"worker_isolation": "x", "ready": 0, "missing": ["provider-unconfigured"]}
    assert startup.main(_RUN_ARGS) == 1
    out = capsys.readouterr().out
    assert out == json.dumps(
        {"missing": ["provider-unconfigured"], "ready": False,
         "worker_isolation": "x"}, sort_keys=True) + "\n"
    assert cli["preflight"] == 1
    assert cli["metadata"] == [] and cli["run"] == [] and cli["service"] == 0


@pytest.mark.parametrize("extra", [
    ["--task-id", "task-1"],
    ["--task-id", "task-1", "--issue", "4310"],
    ["--task-id", "task-1", "--confirm-issue", "4310"],
    ["--task-id", "task-1", "--issue", "4310", "--confirm-issue", "4311"],
])
def test_main_run_refuses_without_matching_confirmation(cli, capsys, extra):
    assert startup.main(["run", "--task-reference", "r", *extra]) == 1
    assert capsys.readouterr().out == (
        '{"ready": false, "missing": ["confirm-issue-mismatch"]}\n')
    assert cli["metadata"] == [] and cli["run"] == [] and cli["service"] == 0


def test_main_run_dispatches_with_exact_inputs(cli, capsys):
    args = _RUN_ARGS + ["--hint", "target_path_hints=a.py", "--hint", "target_path_hints=b=c.py",
                        "--hint", "language_hints=python"]
    assert startup.main(args) == 0
    out = capsys.readouterr().out
    assert out == '{"a": 2, "z": 1}\n' + SECRET_OUTPUT + "\n"
    assert cli["metadata"] == [{
        "task_id": "task-1", "linked_issue_numbers": (4310,),
        "task_reference": "wire it", "pr_number": None, "head_sha": None,
        "hints": {"target_path_hints": ["a.py", "b=c.py"], "language_hints": ["python"]},
    }]
    assert type(cli["metadata"][0]["linked_issue_numbers"][0]) is int
    assert cli["service"] == 1
    assert len(cli["stage"]) == 1
    # The temporary worker directory is removed once the run returns.
    assert not cli["stage"][0].exists()
    ((service, metadata, argv, kwargs),) = cli["run"]
    assert service is cli["service_obj"]
    assert argv is cli["staged"]
    assert kwargs == {"task_prompt": "Implement the caller."}
    assert metadata.task_id == "task-1"
    assert metadata.linked_issue_numbers == (4310,)
    assert metadata.task_reference == "wire it"
    assert metadata.hints == {"target_path_hints": ("a.py", "b=c.py"), "language_hints": ("python",)}


def test_main_run_defaults_reach_metadata(cli, capsys):
    # No --task-id, --task-reference, --task-prompt or --hint: every
    # default is empty, and empty metadata is refused before dispatch.
    assert startup.main(["run", "--issue", "4310", "--confirm-issue", "4310"]) == 1
    assert capsys.readouterr().out == (
        '{"ready": false, "missing": ["task-id-invalid"]}\n')
    assert cli["metadata"] == [{
        "task_id": "", "linked_issue_numbers": (4310,),
        "task_reference": "", "pr_number": None, "head_sha": None, "hints": {}}]
    assert cli["run"] == [] and cli["service"] == 0


def test_main_run_passes_empty_task_prompt_default(cli, capsys):
    args = ["run", "--task-id", "task-1", "--issue", "4310",
            "--confirm-issue", "4310", "--task-reference", "wire it"]
    assert startup.main(args) == 0
    ((_s, _m, _a, kwargs),) = cli["run"]
    assert kwargs == {"task_prompt": ""}


@pytest.mark.parametrize("hint,expected", [
    ("touched_paths", {"touched_paths": [""]}),
    ("touched_paths=", {"touched_paths": [""]}),
    ("=x", {"": ["x"]}),
])
def test_main_run_hint_partition_exact(cli, capsys, hint, expected):
    startup.main(_RUN_ARGS + ["--hint", hint])
    assert cli["metadata"][0]["hints"] == expected


def test_main_run_metadata_refusal_prints_reason(cli, capsys):
    args = list(_RUN_ARGS)
    args[args.index("wire it")] = "   "
    assert startup.main(args) == 1
    assert capsys.readouterr().out == (
        '{"ready": false, "missing": ["task-reference-invalid"]}\n')
    assert cli["run"] == [] and cli["service"] == 0 and cli["stage"] == []


@pytest.mark.parametrize("admitted,output,code,tail", [
    (False, None, 2, ""),
    (False, "", 2, ""),
    (True, "", 0, ""),
    (True, SECRET_OUTPUT, 0, SECRET_OUTPUT + "\n"),
])
def test_main_run_exit_code_and_output(cli, capsys, admitted, output, code, tail):
    cli["outcome"] = startup.StartupOutcome(admitted, "r", output, {"b": 1, "a": [2]})
    assert startup.main(_RUN_ARGS) == code
    assert capsys.readouterr().out == '{"a": [2], "b": 1}\n' + tail


@pytest.mark.parametrize("argv", [[], ["launch"], ["run", "--issue", "x"]])
def test_main_rejects_bad_arguments_with_program_name(cli, capsys, argv):
    with pytest.raises(SystemExit) as exc:
        startup.main(argv)
    assert exc.value.code == 2
    assert capsys.readouterr().err.startswith("usage: ckr6-startup-caller ")
    assert cli["preflight"] == 0 and cli["run"] == []


def test_main_usage_names_every_option(cli, capsys):
    with pytest.raises(SystemExit):
        startup.main(["--help"])
    usage = capsys.readouterr().out
    assert usage.startswith(
        "usage: ckr6-startup-caller [-h] [--task-id TASK_ID] [--issue ISSUE]")
    for option in ("--confirm-issue CONFIRM_ISSUE", "--task-reference TASK_REFERENCE",
                   "--task-prompt TASK_PROMPT", "--hint HINT", "{preflight,run}"):
        assert option in usage


def test_main_reads_sys_argv_when_none(cli, capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["ckr6-startup-caller", "preflight"])
    assert startup.main() == 0
    assert cli["preflight"] == 1
