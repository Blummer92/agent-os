"""Exact canary report and CLI behavior, with every side effect faked.

The end-to-end canary tests prove the real path works; these pin the
exact text-free report and the exact CLI inputs so that no key, default
or refusal can drift unnoticed.
"""
from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_delivery_canary as canary
from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata, WorkerRefused
from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text

from test_ckr6_trusted_host import meta

HEAD = "c0ffee0123456789abcdef0123456789abcdef01"
SUBJECT = LandingSubject("Blummer92/agent-os", (4026,), 4300, HEAD, "task-1")
RESULT = {"status": "sufficient", "selected_lesson_ids": ["LL-1"]}
SELECTED = (types.SimpleNamespace(lesson_id="LL-1", source_revision="rev-1", guidance_sha256="g" * 64),)
SECRET = "model-text-must-not-leak"


class _Proc:
    def __init__(self, out, err="", returncode=0, timeout=False):
        self.out, self.err, self.returncode, self.timeout = out, err, returncode, timeout
        self.waits = []

    def communicate(self, timeout=None):
        self.waits.append(timeout)
        if self.timeout:
            self.timeout = False
            raise subprocess.TimeoutExpired("w", timeout)
        return self.out, self.err


def _record(**overrides):
    record = {"kind": "ckr6-gateway", "admitted": True, "reason": "admitted",
              "events": [{"event": "invoke"}, {"event": "provider-received"}],
              "result_sha256": "r" * 64}
    record.update(overrides)
    return record


@pytest.fixture
def fake(monkeypatch):
    """A canary world with recording fakes at every seam."""
    seen = {
        "result": dict(RESULT),
        "proc": _Proc(json.dumps({"admitted": True, "reason": "admitted", "output": SECRET})),
        "spawn_error": None,
        "new_records": [_record()],
        "comment_id": 99,
        "inputs": {"provider_claim": {"context_sha256": "c" * 64, "guidance_identity_sha256": "i" * 64},
                   "provider_delivery": {"body_sha256": "b" * 64, "provider_request_id": "req_1"},
                   "extra": "kept-for-review"},
        "steps": [("provider_received", True)],
        "host_kwargs": [], "spawns": [], "comment_calls": [], "lookups": [], "reviews": [],
        "audit_calls": 0,
    }
    observation = types.SimpleNamespace(reason="result-consumed", request_comment_id=7, result=None)

    def start_task(metadata):
        observation.result = seen["result"]
        return types.SimpleNamespace(observation=observation)

    def spawn_worker(task_id, argv, **kwargs):
        seen["spawns"].append((task_id, argv, kwargs))
        if seen["spawn_error"] is not None:
            raise seen["spawn_error"]
        return seen["proc"], object()

    host = types.SimpleNamespace(start_task=start_task, spawn_worker=spawn_worker)

    def make_host(**kwargs):
        seen["host_kwargs"].append(kwargs)
        return host

    service = types.SimpleNamespace(host=make_host)
    base = [{"kind": "ckr6-gateway", "old": True}, {"kind": "other"}]

    def audit_records(passed):
        assert passed is service
        seen["audit_calls"] += 1
        return list(base) if seen["audit_calls"] == 1 else base + seen["new_records"]

    def comment_id(passed, issue, request_comment_id, result_sha256):
        seen["comment_calls"].append((passed, issue, request_comment_id, result_sha256))
        return seen["comment_id"]

    def lookup(*args):
        seen["lookups"].append(args)
        return ("lookup", args)

    def delivery_inputs(record, passed_lookup):
        seen["delivery_inputs"] = (record, passed_lookup)
        return seen["inputs"]

    def review(**kwargs):
        seen["reviews"].append(kwargs)
        return types.SimpleNamespace(steps=seen["steps"], as_dict=lambda: {"review": "ok"})

    monkeypatch.setattr(canary, "selection_from_verified_result", lambda result: SELECTED)
    monkeypatch.setattr(canary, "_audit_records", audit_records)
    monkeypatch.setattr(canary, "_result_comment_id", comment_id)
    monkeypatch.setattr(canary, "LookupEvidence", lookup)
    monkeypatch.setattr(canary, "gateway_audit_delivery_inputs", delivery_inputs)
    monkeypatch.setattr(canary, "review_lesson_application", review)
    seen["service"] = service
    return seen


def _initial(**overrides):
    report = {
        "task_start": "result-consumed", "request_comment_id": 7,
        "selected": [], "worker": None, "events": [], "gateway": {}, "review": None,
        "provider_received": False, "applied_proven": False, "independent_qa": "not-verified",
        "provider_log_corroboration": "not-checked",
    }
    report.update(overrides)
    return report


_SELECTED_REPORT = [{"lesson_id": "LL-1", "source_revision": "rev-1", "guidance_sha256": "g" * 64}]
_WORKER_OK = {"returncode": 0, "admitted": True, "reason": "admitted"}


def test_run_canary_full_report_is_exact(fake):
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ("py", "-I", "w.py"))
    assert report == _initial(
        selected=_SELECTED_REPORT, worker=_WORKER_OK, events=["invoke", "provider-received"],
        gateway={"admitted": True, "reason": "admitted",
                 "context_sha256": "c" * 64, "guidance_identity_sha256": "i" * 64,
                 "request_body_sha256": "b" * 64, "provider_request_id": "req_1"},
        review={"review": "ok"}, provider_received=True)
    assert SECRET not in json.dumps(report)
    # Defaults: no spawner override, the canned prompt binding, a 180 s deadline.
    assert fake["host_kwargs"] == [{}]
    assert fake["spawns"] == [("task-1", ["py", "-I", "w.py"], {"prompt_binding": "Write the patch now."})]
    assert type(fake["spawns"][0][1]) is list
    assert fake["proc"].waits == [180]
    assert fake["comment_calls"] == [(fake["service"], 4026, 7, "r" * 64)]
    digest = sha256_text(canonical_json(RESULT))
    assert fake["lookups"] == [(SUBJECT, 7, digest, SELECTED)]
    lookup = ("lookup", (SUBJECT, 7, digest, SELECTED))
    assert fake["delivery_inputs"] == (_record(), lookup)
    assert fake["reviews"] == [{"lookup": lookup, "result": RESULT, "result_comment_id": 99,
                                **fake["inputs"]}]


def test_run_canary_passes_spawner_binding_and_timeout(fake):
    spawner = object()
    canary.run_canary(fake["service"], meta(), SUBJECT, ["w"], spawner=spawner,
                      prompt_binding="Fix the bug.", timeout=12)
    assert fake["host_kwargs"] == [{"spawn_worker": spawner}]
    assert fake["spawns"][0][2] == {"prompt_binding": "Fix the bug."}
    assert fake["proc"].waits == [12]


def test_run_canary_provider_received_needs_the_review_step(fake):
    fake["steps"] = [("provider_received", 0), ("other", True)]
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report["provider_received"] is False
    fake["steps"] = []
    assert canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])["provider_received"] is False


def test_run_canary_missing_claim_and_delivery_are_none(fake):
    fake["inputs"] = {}
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report["gateway"] == {"admitted": True, "reason": "admitted", "context_sha256": None,
                                 "guidance_identity_sha256": None, "request_body_sha256": None,
                                 "provider_request_id": None}


@pytest.mark.parametrize("result", [None, [], {"status": "insufficient"}, {}])
def test_run_canary_unsufficient_result_is_the_initial_report(fake, result):
    fake["result"] = result
    assert canary.run_canary(fake["service"], meta(), SUBJECT, ["w"]) == _initial()
    assert fake["spawns"] == []


def test_run_canary_refused_spawn_report_is_exact(fake):
    fake["spawn_error"] = WorkerRefused("ckr6-not-enforcing")
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report == _initial(selected=_SELECTED_REPORT,
                              worker={"returncode": None, "reason": "ckr6-not-enforcing"})


def test_run_canary_timeout_report_is_exact(fake, monkeypatch):
    from agent_os_execution_service import ckr6_worker_process
    fake["proc"] = _Proc("", returncode=-9, timeout=True)
    monkeypatch.setattr(ckr6_worker_process, "kill_and_reap", lambda proc: ("", ""))
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report == _initial(selected=_SELECTED_REPORT,
                              worker={"returncode": -9, "reason": "worker-timeout"})


def test_run_canary_non_object_output_still_reads_the_audit(fake):
    fake["proc"] = _Proc("[1]", err="e", returncode=4)
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report["worker"] == {"returncode": 4, "reason": "worker-output-not-object",
                                "stderr_bytes": 1, "stderr_sha256": canary._stderr_evidence("e")["stderr_sha256"]}
    assert report["provider_received"] is True


def test_run_canary_worker_claim_is_bounded(fake):
    fake["proc"] = _Proc(json.dumps({"admitted": True, "reason": "made-up", "x": SECRET}), returncode=1)
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report["worker"] == {"returncode": 1, "admitted": False, "reason": "other"}


@pytest.mark.parametrize("records", [[], [_record(), _record()]])
def test_run_canary_needs_exactly_one_new_gateway_record(fake, records):
    fake["new_records"] = records
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report == _initial(selected=_SELECTED_REPORT, worker=_WORKER_OK,
                              gateway={"audit_records": len(records)})
    assert fake["comment_calls"] == []


@pytest.mark.parametrize("events, expected", [
    ([{"event": "invoke"}, {"event": "denied"}], ["invoke", "denied"]),
    (None, []),
])
def test_run_canary_denied_record_report_is_exact(fake, events, expected):
    record = _record(admitted=False, reason="denied")
    if events is None:
        del record["events"]
    else:
        record["events"] = events
    fake["new_records"] = [record]
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report == _initial(selected=_SELECTED_REPORT, worker=_WORKER_OK, events=expected,
                              gateway={"admitted": False, "reason": "denied"})
    assert fake["comment_calls"] == []


@pytest.mark.parametrize("with_events", [True, False])
def test_run_canary_unlocated_comment_report_is_exact(fake, with_events):
    fake["comment_id"] = None
    if not with_events:
        record = _record()
        del record["events"]
        fake["new_records"] = [record]
    report = canary.run_canary(fake["service"], meta(), SUBJECT, ["w"])
    assert report == _initial(
        selected=_SELECTED_REPORT, worker=_WORKER_OK,
        events=["invoke", "provider-received"] if with_events else [],
        gateway={"admitted": True, "reason": "admitted"},
        review={"reason": "result-comment-unlocated"})
    assert fake["lookups"] == []


# ------------------------------------------------------------------------ CLI

_READY = {"ready": True, "missing": [], "live_provider": False, "worker_isolation": "kernel-isolated"}
_FULL = ["--run", "--issue", "4026", "--confirm-issue", "4026", "--pr", "4300",
         "--head", HEAD, "--task-reference", "  wire it  "]


@pytest.fixture
def cli(monkeypatch):
    seen = {"ready": dict(_READY), "preflight": 0, "service": 0, "stage": [], "run": [],
            "report": {"provider_received": True, "z": 1, "a": 2}}
    service = object()
    staged = ["python", "-I", "staged.py"]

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

    def run(*args, **kwargs):
        seen["run"].append((args, kwargs))
        return seen["report"]

    monkeypatch.setattr(canary, "preflight", preflight)
    monkeypatch.setattr(canary, "build_production_ckr6_service", build_service)
    monkeypatch.setattr(canary, "stage_worker", stage)
    monkeypatch.setattr(canary, "run_canary", run)
    seen["service_obj"], seen["staged"] = service, staged
    return seen


@pytest.mark.parametrize("argv", [[], ["--preflight"], ["--preflight", "--run"], _FULL[1:]])
@pytest.mark.parametrize("ready, code", [(True, 0), (False, 1)])
def test_cli_preflight_prints_sorted_readiness(cli, capsys, argv, ready, code):
    cli["ready"] = {"worker_isolation": "x", "ready": ready, "missing": ["b", "a"]}
    assert canary.main(argv) == code
    assert capsys.readouterr().out == json.dumps(cli["ready"], sort_keys=True) + "\n"
    assert cli["service"] == 0 and cli["run"] == []


def test_cli_run_refuses_when_not_ready(cli, capsys):
    cli["ready"] = {"worker_isolation": "kernel-isolated", "ready": False, "missing": ["m"]}
    assert canary.main(_FULL) == 1
    assert capsys.readouterr().out == json.dumps(cli["ready"], sort_keys=True) + "\n"
    assert cli["service"] == 0


def test_cli_isolated_worker_requires_isolation(cli, capsys):
    cli["ready"] = {"worker_isolation": "unavailable-on-this-host", "ready": True, "missing": [], "z": 0}
    assert canary.main(_FULL) == 1
    expected = {"worker_isolation": "unavailable-on-this-host", "ready": False,
                "missing": ["worker-isolation-unavailable"], "z": 0}
    assert capsys.readouterr().out == json.dumps(expected, sort_keys=True) + "\n"
    assert cli["service"] == 0
    # Explicitly isolated is the same refusal; plain runs without isolation.
    assert canary.main(_FULL + ["--worker", "isolated"]) == 1
    capsys.readouterr()
    assert canary.main(_FULL + ["--worker", "plain"]) == 0


@pytest.mark.parametrize("drop, replace", [
    ("--issue", None), ("--confirm-issue", None), ("--pr", None), ("--head", None),
    ("--task-reference", None), (None, ("--confirm-issue", "4027")),
    (None, ("--head", "")), (None, ("--task-reference", "   ")),
])
def test_cli_run_refuses_incomplete_arguments(cli, capsys, drop, replace):
    argv = list(_FULL)
    if drop is not None:
        i = argv.index(drop)
        del argv[i:i + 2]
    if replace is not None:
        argv[argv.index(replace[0]) + 1] = replace[1]
    assert canary.main(argv) == 1
    assert capsys.readouterr().out == '{"ready": false, "missing": ["live-run-arguments-incomplete"]}\n'
    assert cli["service"] == 0 and cli["run"] == []


def test_cli_run_dispatches_exact_inputs(cli, capsys):
    argv = _FULL + ["--task-id", "task-9", "--worker", "plain",
                    "--hint", "ecosystem_hints=python", "--hint", "capability_keywords=a=b",
                    "--hint", "ecosystem_hints=node"]
    assert canary.main(argv) == 0
    assert capsys.readouterr().out == '{"a": 2, "provider_received": true, "z": 1}\n'
    (args, kwargs), = cli["run"]
    assert args == (
        cli["service_obj"],
        TrustedTaskMetadata("task-9", "Blummer92/agent-os", (4026,), "  wire it  ",
                            {"ecosystem_hints": ("python", "node"), "capability_keywords": ("a=b",)}),
        LandingSubject("Blummer92/agent-os", (4026,), 4300, HEAD, "task-9"),
        cli["staged"],
    )
    assert type(args[1].hints["ecosystem_hints"]) is tuple
    assert kwargs == {"spawner": canary.plain_worker_spawner}
    assert cli["service"] == 1 and len(cli["stage"]) == 1
    assert not cli["stage"][0].exists()  # the staging directory is temporary


def test_cli_run_defaults(cli, capsys):
    cli["report"] = {"provider_received": False}
    assert canary.main(_FULL) == 2
    assert capsys.readouterr().out == '{"provider_received": false}\n'
    (args, kwargs), = cli["run"]
    assert args[1] == TrustedTaskMetadata("ckr6-delivery-canary", "Blummer92/agent-os", (4026,),
                                          "  wire it  ", {})
    assert args[2] == LandingSubject("Blummer92/agent-os", (4026,), 4300, HEAD, "ckr6-delivery-canary")
    assert kwargs == {"spawner": None}


@pytest.mark.parametrize("argv", [["--worker", "other"], ["--issue", "x"], ["--pr", "x"],
                                  ["--confirm-issue", "x"], ["--unknown"]])
def test_cli_rejects_bad_arguments(cli, capsys, argv):
    with pytest.raises(SystemExit) as exc:
        canary.main(argv)
    assert exc.value.code == 2
    assert capsys.readouterr().err.startswith("usage: ")
    assert cli["preflight"] == 0


def test_cli_help_is_exact(cli, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as exc:
        canary.main(["--help"])
    assert exc.value.code == 0
    usage = " ".join(capsys.readouterr().out.split())
    assert canary.__doc__.splitlines()[0] in usage
    for text in (
        "[--preflight] [--run] [--issue ISSUE] [--confirm-issue CONFIRM_ISSUE] [--pr PR] [--head HEAD]"
        " [--task-id TASK_ID] [--task-reference TASK_REFERENCE] [--hint FIELD=VALUE]"
        " [--worker {isolated,plain}]",
        "--preflight local readiness check only; no network, no spend",
        "--run LIVE: one task-start request and one provider call",
        "--confirm-issue CONFIRM_ISSUE must repeat --issue to authorize the live run",
        "--head HEAD exact 40-hex head of the canary Draft PR",
    ):
        assert text in usage


def test_cli_reads_sys_argv_when_none(cli, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["canary", "--preflight"])
    assert canary.main() == 0
    assert cli["preflight"] == 1
