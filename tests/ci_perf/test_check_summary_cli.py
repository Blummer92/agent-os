"""Exercise the check-summary CLI without importing it during collection."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[2]
MODULE = "scripts.ci_perf.check_summary"
HEAD = "a" * 40


def invoke(*args):
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


@pytest.fixture
def args(tmp_path):
    jobs = tmp_path / "jobs.json"
    jobs.write_text(json.dumps({"total_count": 0, "jobs": []}), encoding="utf-8")
    return {"--head": HEAD, "--run": "17", "--attempt": "2", "--jobs": str(jobs)}


def cli(args):
    return invoke("-m", MODULE, *(part for item in args.items() for part in item))


@pytest.mark.parametrize("missing", ["--run", "--attempt"])
def test_cli_rejects_missing_identity_before_emitting_evidence(args, missing):
    del args[missing]
    result = cli(args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert f"the following arguments are required: {missing}" in result.stderr


@pytest.mark.parametrize("malformed", [None, "--checks", "--jobs"])
def test_cli_reports_unavailable_evidence_without_certifying_it(args, tmp_path, malformed):
    if malformed is not None:
        broken = tmp_path / "malformed.json"
        broken.write_text("malformed", encoding="utf-8")
        args[malformed] = str(broken)
    result = cli(args)
    assert result.returncode == 0 and result.stderr == ""
    assert "## CI evidence summary (advisory)" in result.stdout
    if malformed == "--jobs":
        assert "Report unavailable" in result.stdout and "Source run:" not in result.stdout
    else:
        assert f"Source run: 17, attempt: 2, head: `{HEAD}`." in result.stdout
        assert "Aggregate: unavailable" in result.stdout
        assert ("CKR6: unavailable" in result.stdout) == (malformed == "--checks")


def test_import_is_quiet_and_does_not_parse_cli_arguments():
    result = invoke("-c", f"import {MODULE}", "--intentionally-invalid-cli-argument")
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
