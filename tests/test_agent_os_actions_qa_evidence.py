"""Adversarial evidence acceptance checks for the hosted Actions QA runner."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess

import pytest

from scripts.agent_os_actions_qa_evidence import build_evidence


def _env(*, code="0", head="a" * 40):
    return {
        "EXPECTED_SHA": head,
        "TEST_EXIT_CODE": code,
        "REPOSITORY": "Blummer92/agent-os",
        "RUN_ID": "100",
        "RUN_ATTEMPT": "1",
        "RUNNER_OS": "Linux",
        "EVENT_NAME": "pull_request",
    }


def _junit(tmp_path, *, xml=None):
    path = tmp_path / "report.xml"
    path.write_text(
        xml or '<testsuite tests="2" failures="0" errors="0" skipped="0">'
        '<testcase name="a"/><testcase name="b"/></testsuite>'
    )
    return path


def test_valid_exact_head_real_cases(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "a" * 40 + "\n")
    path = _junit(tmp_path)
    result = build_evidence(path, _env())
    assert result["status"] == "pass"
    assert result["tests"] == 2
    assert result["junit_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result["independent_qa_verified"] is False
    assert result["external_write_authorized"] is False


@pytest.mark.parametrize("xml", [
    '<testsuite tests="2" failures="0" errors="0" skipped="0"><testcase name="a"/></testsuite>',
    '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="a"><failure/></testcase></testsuite>',
    '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="a"><error/></testcase></testsuite>',
    '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="a"><skipped/></testcase></testsuite>',
    '<testsuite tests="1" failures="-1" errors="0" skipped="0"><testcase name="a"/></testsuite>',
    '<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase name="a">',
    '<testsuites/>',
    '<html><testsuite tests="1"/></html>',
])
def test_malformed_or_misleading_junit_refused(monkeypatch, tmp_path, xml):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "a" * 40 + "\n")
    with pytest.raises((ValueError, Exception)) as err:
        build_evidence(_junit(tmp_path, xml=xml), _env())
    assert err.value is not None


@pytest.mark.parametrize("env,actual", [
    (_env(head="b" * 40), "a" * 40),
    (_env(head=""), "a" * 40),
    (_env(code=""), "a" * 40),
    (_env(code="-1"), "a" * 40),
])
def test_invalid_sha_or_exit_code_refused(monkeypatch, tmp_path, env, actual):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: actual + "\n")
    with pytest.raises(ValueError):
        build_evidence(_junit(tmp_path), env)


def test_nonzero_test_exit_never_passes(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "a" * 40 + "\n")
    result = build_evidence(_junit(tmp_path), _env(code="1"))
    assert result["status"] == "fail"
