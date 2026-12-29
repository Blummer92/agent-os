"""Exact behavior of the shared one-shot gateway-worker helpers.

The delivery canary and the startup caller both stage, spawn, wait for
and read one gateway worker through these helpers, so each must refuse
the same way for both callers.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_os_execution_service import ckr6_worker_process as wp
from agent_os_execution_service.ckr6_model_gateway import worker_client


# ---------------------------------------------------------------- staging

def test_stage_gateway_worker_exact_argv_and_files(tmp_path):
    directory = tmp_path / "nested" / "worker"
    argv = wp.stage_gateway_worker(directory, script_name="one_worker.py", source="print('hi')\n")
    assert argv == [sys.executable, "-I", str(directory / "one_worker.py")]
    assert type(argv) is list
    assert sorted(p.name for p in directory.iterdir()) == ["one_worker.py", "worker_client.py"]
    assert (directory / "one_worker.py").read_text() == "print('hi')\n"
    assert (directory / "worker_client.py").read_bytes() == Path(worker_client.__file__).read_bytes()


def test_stage_gateway_worker_restages_into_an_existing_directory(tmp_path):
    wp.stage_gateway_worker(tmp_path, script_name="w.py", source="first")
    argv = wp.stage_gateway_worker(tmp_path, script_name="w.py", source="second")
    assert argv == [sys.executable, "-I", str(tmp_path / "w.py")]
    assert (tmp_path / "w.py").read_text() == "second"


# ------------------------------------------------------------------ hints

def test_parse_hints_groups_by_field_in_order():
    hints = wp.parse_hints(["a=1", "b=2", "a=3=4", "c", "d="])
    assert hints == {"a": ["1", "3=4"], "b": ["2"], "c": [""], "d": [""]}
    assert list(hints) == ["a", "b", "c", "d"]


def test_parse_hints_empty_and_iterator_inputs():
    assert wp.parse_hints([]) == {}
    assert wp.parse_hints(iter(["x=y"])) == {"x": ["y"]}


# ---------------------------------------------------------- audit records

class _DictChild(dict):
    pass


def _gw(n):
    return {"kind": "ckr6-gateway", "n": n}


def test_gateway_records_since_keeps_only_new_gateway_dicts():
    records = [_gw(0), _gw(1), {"kind": "other"}, "text", None, _gw(2),
               _DictChild(kind="ckr6-gateway"), {"n": 9}]
    assert wp.gateway_records_since(records, 1) == [_gw(1), _gw(2)]
    assert wp.gateway_records_since(records, 0) == [_gw(0), _gw(1), _gw(2)]
    assert wp.gateway_records_since(records, 2) == [_gw(2)]
    assert wp.gateway_records_since(records, len(records)) == []
    assert wp.gateway_records_since([], 0) == []


@pytest.mark.parametrize("before", [None, "1", 1.0])
def test_gateway_records_since_refuses_an_unknown_start(before):
    with pytest.raises(TypeError):
        wp.gateway_records_since([_gw(0)], before)


# ---------------------------------------------------------- worker output

@pytest.mark.parametrize("out, expected", [
    ('{"admitted": true}', {"admitted": True}),
    (b'{"a": 1}', {"a": 1}),
    ("{}", {}),
    ("[1]", None), ("1", None), ("null", None), ('"x"', None),
    ("not json", None), ("", None), (None, None), (5, None),
])
def test_worker_reply_only_json_objects(out, expected):
    assert wp.worker_reply(out) == expected


@pytest.mark.parametrize("reply, expected", [
    ({"admitted": True, "reason": "admitted"}, (True, "admitted")),
    ({"admitted": True, "reason": "denied"}, (True, "denied")),
    ({"admitted": False, "reason": "denied"}, (False, "denied")),
    ({"admitted": 1, "reason": "admitted"}, (False, "admitted")),
    ({"admitted": "true", "reason": "admitted"}, (False, "admitted")),
    ({"reason": "admitted"}, (False, "admitted")),
    ({"admitted": True, "reason": "made-up-slug"}, (False, "other")),
    ({"admitted": True, "reason": "Not A Slug"}, (False, "worker-reason-invalid")),
    ({"admitted": True}, (False, "worker-reason-invalid")),
    ({}, (False, "worker-reason-invalid")),
])
def test_worker_claim_requires_flag_and_bounded_reason(reply, expected):
    assert wp.worker_claim(reply) == expected


# -------------------------------------------------------------- spawning

class _Refused(Exception):
    pass


class _Proc:
    def __init__(self, result=("out", "err"), returncode=0, timeout=False):
        self.result = result
        self.returncode = returncode
        self.timeout = timeout
        self.waits = []

    def communicate(self, timeout=None):
        self.waits.append(timeout)
        if self.timeout:
            raise subprocess.TimeoutExpired("worker", timeout)
        return self.result


class _Host:
    def __init__(self, proc=None, error=None):
        self.proc = proc
        self.error = error
        self.calls = []

    def spawn_worker(self, task_id, argv, **kwargs):
        self.calls.append((task_id, argv, kwargs))
        if self.error is not None:
            raise self.error
        return self.proc, object()


def test_run_gateway_worker_completes(monkeypatch):
    monkeypatch.setattr(wp, "kill_and_reap", lambda proc: pytest.fail("no kill on success"))
    proc = _Proc(("{}", b"warn"), returncode=3)
    host = _Host(proc)
    result = wp.run_gateway_worker(host, "task-1", ("py", "-I", "w.py"),
                                   prompt_binding="Write it.", timeout=7.5,
                                   refused=(_Refused,))
    assert result == (proc, "{}", b"warn", None)
    assert host.calls == [("task-1", ["py", "-I", "w.py"], {"prompt_binding": "Write it."})]
    assert type(host.calls[0][1]) is list
    assert proc.waits == [7.5]


@pytest.mark.parametrize("message, reason", [
    ("denied", "denied"), ("brand-new-slug", "other"), ("Free Text!", "worker-reason-invalid"),
])
def test_run_gateway_worker_refused_spawn_is_bounded(message, reason):
    host = _Host(error=_Refused(message))
    result = wp.run_gateway_worker(host, "t", ["w"], prompt_binding="p", timeout=1,
                                   refused=(ValueError, _Refused))
    assert result == (None, None, None, {"returncode": None, "reason": reason})
    assert len(host.calls) == 1


def test_run_gateway_worker_other_errors_propagate():
    host = _Host(error=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        wp.run_gateway_worker(host, "t", ["w"], prompt_binding="p", timeout=1, refused=(_Refused,))


def test_run_gateway_worker_timeout_kills_and_reports(monkeypatch):
    proc = _Proc(timeout=True, returncode=None)
    reaped = []

    def fake_reap(target):
        reaped.append(target)
        target.returncode = -9
        return "partial", "late-stderr"

    monkeypatch.setattr(wp, "kill_and_reap", fake_reap)
    result = wp.run_gateway_worker(_Host(proc), "t", ["w"], prompt_binding="p", timeout=2,
                                   refused=(_Refused,))
    assert reaped == [proc]
    assert proc.waits == [2]
    raw = b"late-stderr"
    assert result == (proc, "partial", "late-stderr", {
        "returncode": -9, "reason": "worker-timeout",
        "stderr_bytes": len(raw), "stderr_sha256": wp.sha256_bytes(raw),
    })


def test_run_gateway_worker_timeout_without_stderr(monkeypatch):
    proc = _Proc(timeout=True, returncode=-15)
    monkeypatch.setattr(wp, "kill_and_reap", lambda target: ("", ""))
    result = wp.run_gateway_worker(_Host(proc), "t", ["w"], prompt_binding="p", timeout=1,
                                   refused=(_Refused,))
    assert result == (proc, "", "", {"returncode": -15, "reason": "worker-timeout"})
    assert json.dumps(result[3])  # text-free and serializable
