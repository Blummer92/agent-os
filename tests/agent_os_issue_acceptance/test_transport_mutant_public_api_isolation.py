"""Run seven source mutants through real approval/projection APIs in copied trees.

Every subprocess imports source files from its own temporary copy of scripts.
No monkeypatching of the public API or private function is used in the child.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.agent_os_issue_acceptance import approval_records as records
from scripts.agent_os_issue_acceptance import approved_execution_projection as projection
from tests.agent_os_issue_acceptance import test_approved_execution_projection as fixtures
from tests.agent_os_issue_acceptance import test_shared_binding_validation as shared
from tests.agent_os_issue_acceptance.test_transport_source_mutant_replay import MUTANTS


ROOT = Path(__file__).resolve().parents[2]
RUNNER = Path(__file__).with_name("transport_mutant_api_runner.py")
SOURCE = ROOT / "scripts/agent_os_issue_acceptance/approval_records.py"


def _fixtures(tmp_path):
    binding = shared._build("binding")
    record = fixtures._approved()[0]
    projected = shared._build("projection")
    path = tmp_path / "api-fixtures.json"
    path.write_text(json.dumps({
        "approval_binding": json.loads(records.serialize_approval_binding(binding)),
        "approval_record": json.loads(records.serialize_approval_record(record)),
        "approved_projection": json.loads(
            projection.serialize_approved_execution_projection(projected)
        ),
    }), encoding="utf-8")
    return path


def _run(tmp_path, fixture_path, mutant_id, mutated_source=None):
    target = tmp_path / ("mutated" if mutated_source is not None else "clean")
    # Copy the real production source tree, never link back to its Python files.
    shutil.copytree(ROOT / "scripts", target / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    file = target / "scripts/agent_os_issue_acceptance/approval_records.py"
    if mutated_source is not None:
        file.write_text(mutated_source, encoding="utf-8")
    assert file.resolve() != SOURCE.resolve()
    assert (target / "scripts/agent_os_issue_acceptance/approved_execution_projection.py").is_file()
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((
        str(target), str(ROOT / "08_Tooling/workflow-scheduler/src")
    ))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Run the runner from the isolated cwd, not from the original tests tree.
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); sys.path.insert(1, sys.argv[2]); "
         "exec(compile(open(sys.argv[3]).read(), sys.argv[3], 'exec'), "
         "{'__name__': '__main__', '__file__': sys.argv[3]})",
         str(target), str(ROOT / "08_Tooling/workflow-scheduler/src"),\n         str(RUNNER), str(fixture_path), str(target), mutant_id],
        cwd=target, env=env, capture_output=True, text=True, timeout=120,
        check=False,
    )
    assert result.returncode == 0, (
        f"{mutant_id} isolated runner exit={result.returncode}\n"
        f"stdout={result.stdout}\nstderr={result.stderr}"
    )
    output = json.loads(result.stdout.strip().splitlines()[-1])
    assert output["isolated_source_root"] == str(target.resolve())
    assert output["approval_records_sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert output["projection_source_sha256"] == hashlib.sha256(
        (target / "scripts/agent_os_issue_acceptance/approved_execution_projection.py").read_bytes()
    ).hexdigest()
    return output["public_api_oracles"]


@pytest.mark.parametrize("mutant_id,function_name,old,new", MUTANTS, ids=[m[0] for m in MUTANTS])
def test_mutated_isolated_source_is_detected_by_public_apis(
    tmp_path, mutant_id, function_name, old, new
):
    fixtures_path = _fixtures(tmp_path)
    baseline = _run(tmp_path, fixtures_path, mutant_id)
    assert all(baseline.values()), f"baseline public API contract failed: {baseline}"
    source = SOURCE.read_text(encoding="utf-8")
    assert source.count(old) == 1, f"{mutant_id}: source mutation anchor drift"
    # Verify that the anchor is inside the intended function.
    import inspect
    fn_source = inspect.getsource(getattr(records, function_name))
    assert fn_source.count(old) == 1
    mutated = source.replace(old, new, 1)
    assert mutated != source
    observed = _run(tmp_path, fixtures_path, mutant_id, mutated)
    assert not all(observed.values()), (
        f"{mutant_id} survived both public API entry points: {observed}"
    )
