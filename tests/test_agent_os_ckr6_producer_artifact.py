"""The producer's real workflow step must distinguish idle from missing evidence."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / ".github/workflows/agent-os-ckr6-autonomous-producer.yml"
)


def _job():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["produce"]


@pytest.mark.parametrize(
    ("state", "receipt", "expected"),
    [
        ("awaiting-independent-aggregate", "present", "true"),
        ("awaiting-independent-aggregate", "empty", None),
        ("awaiting-independent-aggregate", "missing", None),
        ("idle", "missing", "false"),
        ("idle", "present", None),
        ("blocked", "missing", None),
    ],
)
def test_producer_step_classifies_artifact_before_upload(tmp_path, state, receipt, expected):
    if not all(shutil.which(name) for name in ("bash", "jq")):
        pytest.skip("hosted producer step requires bash and jq")
    step = next(s for s in _job()["steps"] if s["name"] == "Evaluate live head with canonical CKR6")
    mock = tmp_path / "python"
    mock.write_text(
        '#!/bin/bash\n'
        'case "$TEST_RECEIPT" in\n'
        '  present) echo "{}" > "${@: -1}" ;;\n'
        '  empty) : > "${@: -1}" ;;\n'
        'esac\n'
        'printf "%s\\n" "$TEST_DECISION"\n',
        encoding="utf-8",
    )
    mock.chmod(0o755)
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        env=dict(
            os.environ,
            PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            RUNNER_TEMP=str(tmp_path),
            GITHUB_OUTPUT=str(output),
            PR_NUMBER="4255",
            RUN_ID="1",
            TEST_DECISION=json.dumps({"state": state}),
            TEST_RECEIPT=receipt,
        ),
        check=False,
        capture_output=True,
        timeout=10,
        text=True,
    )
    if expected is None:
        assert result.returncode != 0
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert output.read_text(encoding="utf-8") == f"receipt_ready={expected}\n"


def test_producer_artifact_is_required_only_for_explicit_production():
    job = _job()
    assert job["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "read"}
    step = next(s for s in job["steps"] if s["name"] == "Attach signed receipt to this run")
    assert step["if"] == "${{ steps.evaluate.outputs.receipt_ready == 'true' }}"
    assert step["with"]["if-no-files-found"] == "error"
