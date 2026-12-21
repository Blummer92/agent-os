"""Exact-behavior controls for the Independent QA issuer script (#4391).

Added from a positive/negative mutmut 3.10 campaign: each test pins a result,
refusal reason or input/output format that a mutant changed while the older
tests stayed green. Fixtures are synthetic; nothing here reaches GitHub.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from scripts import agent_os_independent_qa as qa
from tests.test_agent_os_independent_qa import (
    ADMISSION, EVENT, HEAD, ISSUE, JOB, NOW, PR, REPO, RUN, TASK, GitHub, record, results, run,
)

COMPACT_ADMISSION = json.dumps(ADMISSION, sort_keys=True, separators=(",", ":"))
HEADER = "suite_name\tjunit_file\tjunit_exists\tstatus\texit_code\tclassification\n"


def _exact(error: pytest.ExceptionInfo, reason: str) -> None:
    assert str(error.value) == reason


def _manifest(directory: Path, *rows: str) -> Path:
    directory.mkdir(exist_ok=True)
    (directory / "manifest.tsv").write_text(HEADER + "".join(row + "\n" for row in rows))
    return directory


def _report(directory: Path, name: str, tests) -> None:
    cases = "".join(f'<testcase classname="t" name="{test}"></testcase>' for test in tests)
    (directory / name).write_text(f'<testsuite tests="{len(tests)}">{cases}</testsuite>')


# ------------------------------------------------------------------ _executed

def test_suites_are_read_by_name_and_a_missing_report_ran_nothing(tmp_path):
    directory = _manifest(tmp_path / "d",
                          "test selection completeness: x\tnone.xml\tno\tPASS\t124\tX",
                          "root\troot.xml\tyes\tPASS\t0\tEXECUTED_PASS",
                          "extra\tmissing.xml\tno\tPASS\t1\tX")
    _report(directory, "root.xml", ["a", "b"])
    suites, green = qa._executed(directory)
    # The completeness row is skipped, not a stop: later suites still count.
    assert suites == {"root": {"t::a", "t::b"}, "extra": set()}
    assert type(suites["extra"]) is set and green is True


def test_any_non_pass_status_is_not_green(tmp_path):
    directory = _manifest(tmp_path / "d", "root\troot.xml\tyes\tPASS\t0\tX",
                          "other\tother.xml\tyes\tFAIL\t1\tX")
    _report(directory, "root.xml", ["a"])
    _report(directory, "other.xml", ["b"])
    assert qa._executed(directory)[1] is False


@pytest.mark.parametrize("rows", [
    (),
    ("root\troot.xml\tyes\tPASS\t0\tX", "root\troot.xml\tyes\tPASS\t0\tX"),
])
def test_an_empty_or_duplicated_manifest_is_invalid(tmp_path, rows):
    directory = _manifest(tmp_path / "d", *rows)
    _report(directory, "root.xml", ["a"])
    with pytest.raises(ValueError) as error:
        qa._executed(directory)
    _exact(error, "test-manifest-invalid")


def test_unfinished_suite_reason_is_exact(tmp_path):
    directory = _manifest(tmp_path / "d", "root\troot.xml\tyes\tFAIL\t124\tX")
    with pytest.raises(ValueError) as error:
        qa._executed(directory)
    _exact(error, "test-suite-did-not-finish")


@pytest.mark.parametrize("name", ["../root.xml", "sub/root.xml"])
def test_report_path_reason_is_exact(tmp_path, name):
    directory = _manifest(tmp_path / "d", f"root\t{name}\tyes\tPASS\t0\tX")
    with pytest.raises(ValueError) as error:
        qa._executed(directory)
    _exact(error, "test-report-path-invalid")


def test_report_size_limit_is_inclusive(tmp_path, monkeypatch):
    directory = _manifest(tmp_path / "d", "root\troot.xml\tyes\tPASS\t0\tX")
    _report(directory, "root.xml", ["a"])
    size = (directory / "root.xml").stat().st_size
    monkeypatch.setattr(qa, "_MAX_REPORT_BYTES", size)
    assert qa._executed(directory)[0] == {"root": {"t::a"}}
    monkeypatch.setattr(qa, "_MAX_REPORT_BYTES", size - 1)
    with pytest.raises(ValueError) as error:
        qa._executed(directory)
    _exact(error, "test-report-too-large")


@pytest.mark.parametrize("declaration", [b"<!DOCTYPE x>", b"<!ENTITY y 'z'>"])
def test_each_xml_declaration_is_refused_on_its_own(tmp_path, declaration):
    directory = _manifest(tmp_path / "d", "root\troot.xml\tyes\tPASS\t0\tX")
    (directory / "root.xml").write_bytes(declaration + b'<testsuite tests="0"/>')
    with pytest.raises(ValueError) as error:
        qa._executed(directory)
    _exact(error, "test-report-declaration-refused")


def test_manifest_is_read_as_utf8_csv_without_newline_translation(tmp_path, monkeypatch):
    directory = _manifest(tmp_path / "d", "root\troot.xml\tyes\tPASS\t0\tX")
    _report(directory, "root.xml", ["a"])
    seen = []
    original = Path.open

    def spy(self, *args, **kwargs):
        if self.name == "manifest.tsv":
            seen.append((args, kwargs))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    qa._executed(directory)
    assert seen == [((), {"encoding": "utf-8", "newline": ""})]


# -------------------------------------------------------------- judge, exit

def test_judge_refusal_reasons_are_exact(tmp_path):
    base, head = results(tmp_path / "base", ["a"]), results(tmp_path / "head", ["a"])
    with pytest.raises(ValueError) as error:
        qa.judge(base, head, base_exit=0, head_exit=2)
    _exact(error, "test-runner-did-not-finish")
    empty = results(tmp_path / "empty", [])
    with pytest.raises(ValueError) as error:
        qa.judge(base, empty, base_exit=0, head_exit=0)
    _exact(error, "no-tests-executed")


@pytest.mark.parametrize("text, code", [("0", 0), ("1", 1), ("124", 124), ("137\n", 137)])
def test_exit_code_accepts_up_to_three_ascii_digits(tmp_path, text, code):
    (tmp_path / "exit-code").write_text(text)
    assert qa._exit_code(tmp_path) == code


@pytest.mark.parametrize("raw", [b"x", b"1000", b"", b"-1", "\u0661".encode()])
def test_exit_code_refusal_is_exact(tmp_path, raw):
    (tmp_path / "exit-code").write_bytes(raw)
    with pytest.raises(ValueError) as error:
        qa._exit_code(tmp_path)
    expected = "test-exit-code-invalid"
    if raw == "\u0661".encode():
        # Not ASCII at all: refused while decoding, before any digit check.
        assert isinstance(error.value, UnicodeDecodeError)
    else:
        _exact(error, expected)


def test_exit_code_is_decoded_as_ascii(tmp_path, monkeypatch):
    (tmp_path / "exit-code").write_text("0")
    seen = []
    original = Path.read_text

    def spy(self, *args, **kwargs):
        seen.append(kwargs)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    qa._exit_code(tmp_path)
    assert seen == [{"encoding": "ascii"}]


# ----------------------------------------------------------------- assessment

@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_assessment_is_exactly_what_the_signer_accepts(verdict):
    counts = {"base_tests": 3, "head_tests": 4, "lost_tests": 0 if verdict == "pass" else 1}
    ref = f"https://github.com/{REPO}/pull/{PR}/commits/{HEAD}"
    passed = verdict == "pass"
    assert qa.assessment(ADMISSION, verdict, counts, run_id=RUN, job_id=JOB) == {
        "assignment_id": TASK, "repository": REPO, "issue_number": ISSUE, "pr_number": PR,
        "head_sha": HEAD, "qa_run_id": RUN, "qa_job_id": JOB, "qualified": True,
        "verdict": verdict,
        "finding_candidate": {
            "source_reference": ref, "evidence_refs": [ref],
            "signal": "ordinary-pass" if passed else "substantive-review-finding",
            "failure_signature": f"independent-qa-{verdict}",
            "ecosystem": "python", "capability_kind": "full-test-suite",
            "severity": "low" if passed else "medium",
            "owner_agent": "independent-qa-workflow",
            "lesson_summary": f"Independent QA verdict: {verdict}.",
            "what_happened": (
                f"The full test suite ran on the base (3 tests) and on this head (4 tests). "
                f"{counts['lost_tests']} base tests no longer run. Verdict: {verdict}."),
            "reusable_rule_proven": False,
        },
    }


# ----------------------------------------------------------------------- main

def _assess(tmp_path, github, *, tests=("a",), admission=COMPACT_ADMISSION, **env):
    base, head = results(tmp_path / "base", ["a"]), results(tmp_path / "head", list(tests))
    command = ["assess", "--base", str(base), "--head", str(head), "--output", str(tmp_path / "a.json")]
    return run(command, tmp_path, github, ADMISSION=admission, **env)


def test_admit_writes_the_exact_compact_admission_and_prints_it(tmp_path, capsys):
    assert run(["admit"], tmp_path, GitHub(record())) == 0
    assert (tmp_path / "out").read_text() == f"admission={COMPACT_ADMISSION}\n"
    assert capsys.readouterr().out == COMPACT_ADMISSION + "\n"


def test_not_eligible_is_printed_with_its_reason(tmp_path, capsys):
    assert run(["admit"], tmp_path, GitHub()) == 0
    assert capsys.readouterr().out == "not eligible: no-current-owner-record\n"


def test_assess_writes_sorted_json_and_prints_the_counts(tmp_path, capsys):
    assert _assess(tmp_path, GitHub(record())) == 0
    written = (tmp_path / "a.json").read_text()
    value = json.loads(written)
    assert written == json.dumps(value, sort_keys=True) + "\n"
    assert value["verdict"] == "pass"
    assert capsys.readouterr().out.splitlines()[-1] == json.dumps(
        {"verdict": "pass", "base_tests": 1, "head_tests": 1, "lost_tests": 0}, sort_keys=True)


def test_assess_needs_exactly_one_qa_job(tmp_path):
    github = GitHub(record())
    github.list_run_jobs = lambda run_id: [{"id": 1, "name": qa.JOB_NAME}, {"id": 2, "name": qa.JOB_NAME}]
    with pytest.raises(ValueError) as error:
        _assess(tmp_path, github)
    _exact(error, "qa-job-not-unique")
    assert not (tmp_path / "a.json").exists()


def test_main_refusal_reasons_are_exact(tmp_path):
    with pytest.raises(ValueError) as error:
        run(["admit"], tmp_path, GitHub(record()), GITHUB_EVENT_NAME="push")
    _exact(error, "qa-issuer-event-not-trusted")
    with pytest.raises(ValueError) as error:
        _assess(tmp_path, GitHub(record()), admission="{}")
    _exact(error, "admission-changed")


def test_files_are_written_as_utf8(tmp_path, monkeypatch):
    opened, written = [], []
    original_write = Path.write_text

    def spy_open(path, mode="r", **kwargs):
        opened.append((Path(path).name, mode, kwargs))
        return open(path, mode, **kwargs)  # noqa: SIM115 - delegate to the builtin

    def spy_write(self, data, **kwargs):
        written.append((self.name, kwargs))
        return original_write(self, data, **kwargs)

    monkeypatch.setattr(qa, "open", spy_open, raising=False)
    monkeypatch.setattr(Path, "write_text", spy_write)
    run(["admit"], tmp_path, GitHub(record()))
    run(["admit"], tmp_path, GitHub())
    _assess(tmp_path, GitHub(record()))
    assert opened == [("out", "a", {"encoding": "utf-8"})] * 2
    assert ("a.json", {"encoding": "utf-8"}) in written


def test_event_is_read_as_utf8(tmp_path, monkeypatch):
    seen = []
    original = Path.read_text

    def spy(self, *args, **kwargs):
        if self.name == "event.json":
            seen.append(kwargs)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    run(["admit"], tmp_path, GitHub(record()))
    assert seen == [{"encoding": "utf-8"}]


@pytest.mark.parametrize("argv", [[], ["assess"], ["assess", "--base", "b", "--head", "h"]])
def test_the_command_and_every_assess_path_are_required(tmp_path, argv):
    with pytest.raises(SystemExit):
        run(argv, tmp_path, GitHub(record()))


def test_defaults_use_the_process_environment_and_utc_now(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return NOW

    (tmp_path / "event.json").write_text(json.dumps(EVENT))
    for name, value in {"GITHUB_EVENT_PATH": str(tmp_path / "event.json"),
                        "GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_RUN_ID": str(RUN),
                        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": REPO,
                        "GITHUB_SHA": HEAD, "GITHUB_REF": "refs/heads/work"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(qa, "datetime", Clock)
    assert qa.main(["admit"], transport=GitHub(record())) == 0
    assert (tmp_path / "out").read_text() == f"admission={COMPACT_ADMISSION}\n"


def test_the_default_transport_is_the_bounded_rest_client(tmp_path, monkeypatch):
    seen = {}
    github = GitHub(record())

    def http(**kwargs):
        seen["http"] = kwargs
        return "http-client"

    def transport(client, **kwargs):
        seen["transport"] = (client, kwargs)
        return github

    def tokens(env):
        seen["token_env"] = env
        return "token-source"

    monkeypatch.setattr(qa, "UrllibHttpClient", http)
    monkeypatch.setattr(qa, "GitHubRestTransport", transport)
    monkeypatch.setattr(qa, "env_token_source", tokens)
    (tmp_path / "event.json").write_text(json.dumps(EVENT))
    env = {"GITHUB_EVENT_PATH": str(tmp_path / "event.json"), "GITHUB_OUTPUT": str(tmp_path / "out"),
           "GITHUB_RUN_ID": str(RUN), "GITHUB_EVENT_NAME": "workflow_dispatch",
           "GITHUB_REPOSITORY": REPO, "GITHUB_SHA": HEAD, "GITHUB_REF": "refs/heads/work"}
    assert qa.main(["admit"], env=env, clock=lambda: NOW) == 0
    assert seen == {"http": {"timeout": 30, "max_response_bytes": 4 * 1024 * 1024},
                    "transport": ("http-client", {"repository": REPO, "token_source": "token-source"}),
                    "token_env": env}
