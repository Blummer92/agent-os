"""Regression evidence: which tests fail on the base source and pass on the head."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_os_execution_service.ckr6_production.lesson_review import regression_ref
from scripts import agent_os_independent_qa as qa

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/agent_os_independent_qa_regression.py"
HEAD_REF = f"https://github.com/Blummer92/agent-os/pull/12/commits/{'a' * 40}"


def git(directory, *args):
    # No outer repository may leak in, and no user configuration is needed.
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(directory), *args],
        check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(directory, files, message):
    for name, text in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(directory, "add", "-A")
    git(directory, "commit", "-q", "-m", message)
    return git(directory, "rev-parse", "HEAD")


FIX = {
    "calc.py": "def add(a, b):\n    return a + b\n",
    "tests/helpers.py": "TWO = 2\n",
    "tests/test_calc.py": (
        "import pytest\nfrom calc import add\nfrom helpers import TWO\n\n"
        "def test_old():\n    assert add(0, 0) == 0\n\n"
        "def test_adds():\n    assert add(TWO, TWO + 1) == 5\n\n"
        "class TestAdd:\n    @pytest.mark.parametrize('n', [0, 3])\n"
        "    def test_cases(self, n):\n        assert add(n, 1) == n + 1\n"),
}


@pytest.fixture
def checkout(tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    base = commit(upstream, {
        "calc.py": "def add(a, b):\n    return a\n",
        "pytest.ini": "[pytest]\npythonpath = . tests\n",
        "tests/test_calc.py": "from calc import add\n\ndef test_old():\n    assert add(0, 0) == 0\n"}, "base")
    git(upstream, "checkout", "-q", "-b", "work")
    commit(upstream, FIX, "fix")
    git(upstream, "checkout", "-q", "main")
    commit(upstream, {"later.txt": "main moved on\n"}, "later")
    # Shallow, exactly like actions/checkout.
    subject = tmp_path / "subject"
    subject.mkdir()
    git(subject, "init", "-q")
    git(subject, "remote", "add", "origin", f"file://{upstream}")
    git(subject, "fetch", "-q", "--depth=1", "origin", "work")
    git(subject, "checkout", "-q", "--detach", "FETCH_HEAD")
    return subject, base


def collect(subject, out):
    return subprocess.run([sys.executable, str(SCRIPT), str(subject), str(out)],
                          capture_output=True, text=True)


def push(subject, files, message):
    commit(subject, files, message)
    git(subject, "push", "-q", "--force", "origin", "HEAD:refs/heads/work")


def ids(*names):
    return sorted(regression_ref(HEAD_REF, f"tests/test_calc.py::{name}") for name in names)


def test_only_tests_that_fail_on_the_base_and_pass_on_the_head_are_evidence(checkout, tmp_path):
    subject, base = checkout
    done = collect(subject, tmp_path / "out")
    assert done.returncode == 0, done.stderr
    refs = qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF)
    assert sorted(refs) == ids("test_adds", "TestAdd::test_cases")


def test_evidence_for_another_base_is_ignored(checkout, tmp_path):
    subject, _ = checkout
    collect(subject, tmp_path / "out")
    assert qa.regression_refs(tmp_path / "out", base_sha="b" * 40, head_ref=HEAD_REF) == ()


def test_a_test_that_also_fails_on_the_head_is_not_evidence(checkout, tmp_path):
    subject, base = checkout
    push(subject, {"calc.py": "def add(a, b):\n    return a + b if a else 7\n"}, "half a fix")
    assert collect(subject, tmp_path / "out").returncode == 0
    refs = qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF)
    assert sorted(refs) == ids("test_adds")


def test_a_base_that_cannot_even_import_the_test_is_not_a_failing_test(checkout, tmp_path):
    subject, base = checkout
    push(subject, {"new.py": "X = 1\n", "tests/test_calc.py": "from new import X\n\ndef test_x():\n    assert X\n"},
         "a new module")
    assert collect(subject, tmp_path / "out").returncode == 0
    assert "test_x" in (tmp_path / "out/regression/head-0.xml").read_text()
    assert qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF) == ()


def test_a_commit_already_on_main_has_nothing_to_compare(checkout, tmp_path):
    subject, base = checkout
    git(subject, "fetch", "-q", "origin", "main")
    git(subject, "checkout", "-q", "--detach", "FETCH_HEAD")
    assert collect(subject, tmp_path / "out").returncode == 0
    assert not (tmp_path / "out/regression").exists()
    assert qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF) == ()


def too_many(directory):
    """Real reports for every file, so only the limit can refuse them."""
    for number in range(1, qa.MAX_FILES + 1):
        for side in ("base", "head"):
            (directory / f"{side}-{number}.xml").write_bytes((directory / f"{side}-0.xml").read_bytes())
    (directory / "files.txt").write_text("tests/test_calc.py\n" * (qa.MAX_FILES + 1))


@pytest.mark.parametrize("damage", [
    lambda d: (d / "base-0.xml").unlink(),
    lambda d: (d / "head-0.xml").write_text("<testsuite"),
    lambda d: (d / "base-0.xml").write_text('<!DOCTYPE x><testsuite tests="0"/>'),
    lambda d: (d / "files.txt").write_text("../../etc/tests/test_x.py\n"),
    lambda d: (d / "files.txt").write_text("../tests/test_calc.py\n"),  # its reports exist and match
    lambda d: (d / "files.txt").write_text("tests/test_calc.py\n" * 30),
    too_many,
    lambda d: (d / "head-0.xml").rename(d / "x.xml") and (d / "head-0.xml").symlink_to(d / "x.xml"),
])
def test_damaged_evidence_is_no_evidence(checkout, tmp_path, damage):
    subject, base = checkout
    collect(subject, tmp_path / "out")
    damage(tmp_path / "out/regression")
    assert qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF) == ()


def test_a_slow_test_gives_no_evidence_instead_of_using_up_the_job(checkout, tmp_path, monkeypatch):
    from scripts import agent_os_independent_qa_regression as regression

    subject, base = checkout
    push(subject, {"tests/test_calc.py": "import time\n\ndef test_slow():\n    time.sleep(60)\n"}, "slow")
    monkeypatch.setattr(regression, "LIMIT_SECONDS", 3)
    with pytest.raises(subprocess.TimeoutExpired):
        regression.main(subject, tmp_path / "out")
    assert qa.regression_refs(tmp_path / "out", base_sha=base, head_ref=HEAD_REF) == ()


def test_the_suite_script_collects_evidence_only_after_its_own_result_is_written():
    text = (ROOT / "scripts/agent_os_independent_qa_suite.sh").read_text()
    recorded = text.index('> "$out/exit-code"')
    assert text.index("agent_os_independent_qa_regression.py\"", recorded) > recorded
    assert text.rstrip().endswith("|| echo 'No regression evidence was collected.' >&2")


def test_the_assessment_carries_the_evidence_but_claims_no_rule(checkout, tmp_path):
    from tests.test_agent_os_independent_qa import ADMISSION, GitHub, JOB, record, results, run
    import json

    subject, base = checkout
    base_results, head_results = results(tmp_path / "base", ["a"]), results(tmp_path / "head", ["a"])
    collect(subject, head_results)
    github = GitHub(record())
    github.read_base_comparison = lambda old, head: (
        {"status": "ahead", "merge_base_commit": {"sha": base}, "files": [{"filename": "docs/a.md", "status": "modified"}]})
    admission = json.dumps({**ADMISSION, "base_sha": base}, sort_keys=True, separators=(",", ":"))
    assert run(["assess", "--base", str(base_results), "--head", str(head_results),
                "--output", str(tmp_path / "a.json")], tmp_path, github, ADMISSION=admission) == 0
    value = json.loads((tmp_path / "a.json").read_text())
    candidate = value["finding_candidate"]
    assert value["qa_job_id"] == JOB and value["verdict"] == "pass"
    assert candidate["evidence_refs"][0] == HEAD_REF
    assert sorted(candidate["evidence_refs"][1:]) == ids("test_adds", "TestAdd::test_cases")
    assert candidate["reusable_rule_proven"] is False and candidate["signal"] == "ordinary-pass"
    assert "test_adds" not in (tmp_path / "a.json").read_text()


def test_a_failing_head_carries_no_regression_evidence():
    from tests.test_agent_os_independent_qa import ADMISSION

    counts = {"base_tests": 1, "head_tests": 1, "lost_tests": 1}
    result = qa.assessment(ADMISSION, "fail", counts, run_id=1, job_id=2, regressions=ids("test_adds"))
    assert result["finding_candidate"]["evidence_refs"] == [HEAD_REF]
