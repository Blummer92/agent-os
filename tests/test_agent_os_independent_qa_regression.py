"""Regression evidence made by a pull request's own code never enters the QA assessment.

The head job runs untrusted code on the machine that writes the results. Whatever
that artifact holds, however complete and consistent, was under the author's control.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_agent_os_independent_qa import ADMISSION, GitHub, JOB, record, results, run

ROOT = Path(__file__).resolve().parents[1]
HEAD_REF = f"https://github.com/Blummer92/agent-os/pull/{ADMISSION['pr_number']}/commits/{ADMISSION['head_sha']}"
TEST = "test_old"


def report(outcome, name=TEST):
    failure = f'<failure message="{outcome}">{outcome}</failure>' if outcome else ""
    return (f'<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="1" failures="{int(bool(outcome))}" '
            f'errors="0" skipped="0"><testcase classname="tests.test_calc" name="{name}" time="0.1">{failure}'
            "</testcase></testsuite></testsuites>")


def planted(folder):
    """Written before any collector ran: a complete, consistent, invented result."""
    folder.mkdir()
    (folder / "base-sha").write_text(ADMISSION["base_sha"] + "\n")
    (folder / "files.txt").write_text("tests/test_calc.py\n")
    (folder / "base-0.xml").write_text(report("invented"))
    (folder / "head-0.xml").write_text(report(None))


def replaced(folder):
    """A real result (the test also passes on the base), rewritten by a process that outlived it."""
    planted(folder)
    (folder / "base-0.xml").write_text(report(None))
    (folder / "base-0.xml").write_text(report("invented later"))


def meaningless(folder):
    """A real result of a test that only detects which commit it runs on."""
    planted(folder)
    (folder / "base-0.xml").write_text(report("marker.txt does not exist", "test_marker"))
    (folder / "head-0.xml").write_text(report(None, "test_marker"))


def collector_failed(folder):
    """The collector stopped with an error, and a successful-looking result was left in its place."""
    planted(folder)
    (folder / "collector-exit").write_text("1\n")


@pytest.mark.parametrize("forge", [planted, replaced, meaningless, collector_failed])
def test_forged_regression_evidence_never_reaches_the_assessment(tmp_path, forge):
    base, head = results(tmp_path / "base", ["a"]), results(tmp_path / "head", ["a"])
    forge(head / "regression")
    assert run(["assess", "--base", str(base), "--head", str(head), "--output", str(tmp_path / "a.json")],
               tmp_path, GitHub(record()),
               ADMISSION=json.dumps(ADMISSION, sort_keys=True, separators=(",", ":"))) == 0
    value = json.loads((tmp_path / "a.json").read_text())
    candidate = value["finding_candidate"]
    assert candidate["evidence_refs"] == [HEAD_REF]
    assert candidate["reusable_rule_proven"] is False and candidate["signal"] == "ordinary-pass"
    # The ordinary verdict is still given.
    assert value["qa_job_id"] == JOB and value["verdict"] == "pass"


def test_the_suite_runs_nothing_after_it_has_recorded_its_result():
    text = (ROOT / "scripts/agent_os_independent_qa_suite.sh").read_text()
    assert text.rstrip().endswith('> "$out/exit-code"')
