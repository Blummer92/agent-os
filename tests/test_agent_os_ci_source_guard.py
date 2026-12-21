"""Regression for the PR #4194 hosted source-binding false greens.

``ci-local.sh --hosted`` certified a commit while executing code or reading
inputs the commit does not contain (a tracked test or conftest changed during
the run and restored before the final ``git status``; an ignored data file; an
ignored test module created after collection). Each control commits a small
fixture repository and runs the real ``scripts/validate-all.sh`` under the
guard exactly as ``ci-local.sh`` requests it (``AGENT_OS_SOURCE_GUARD=1``).
Mutations are made by the fixture's own structural step or test, so detection
never depends on what the checkout looks like when validation ends.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import agent_os_ci_source_guard as guard
from scripts.agent_os_ci_junit_diff import junit_outcomes, testcase_property
from tests.test_agent_os_ci_test_completeness import SCRIPTS, _repo, _run

GUARD = "agent_os_ci_source_guard.py"
STRUCTURAL = "07_Agent_Tests/validate-repo-structure.sh"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    ).stdout.strip()


def _committed(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = _repo(tmp_path, files)
    shutil.copy2(SCRIPTS / GUARD, repo / "scripts" / GUARD)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=guard", "-c", "user.email=guard@example.invalid", "commit", "-qm", "fixture")
    return repo


def _guarded(repo: Path, junit_dir: Path) -> tuple[int, str]:
    result = _run(repo, junit_dir, AGENT_OS_SOURCE_GUARD="1", CI_JUNIT_HEAD_SHA=_git(repo, "rev-parse", "HEAD"))
    return result.returncode, result.stdout + result.stderr


def _mutating_structural_step(path: str, old: str, new: str) -> str:
    """The structural step runs before pytest; it rewrites a committed file."""
    return (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f"python3 -c \"import pathlib; p = pathlib.Path('{path}'); "
        f"p.write_text(p.read_text().replace('{old}', '{new}'))\"\n"
    )


def test_clean_commit_passes_with_tree_attestation_and_runtime_artifacts(tmp_path: Path) -> None:
    """A committed suite passes; a file the run itself creates (ignored) is a runtime
    artifact, not an input; every executed testcase names the certified tree."""
    repo = _committed(tmp_path, {
        ".gitignore": "__pycache__/\ntests/out/\n",
        "tests/test_runtime.py": (
            "from pathlib import Path\n\n\ndef test_writes_then_reads():\n"
            "    out = Path(__file__).with_name('out')\n    out.mkdir(exist_ok=True)\n"
            "    (out / 'runtime.txt').write_text('made by this run')\n"
            "    assert (out / 'runtime.txt').read_text() == 'made by this run'\n"
        ),
    })
    junit_dir = tmp_path / "junit"
    code, output = _guarded(repo, junit_dir)
    assert code == 0, output
    assert "PASS | source provenance" in output
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    receipt = json.loads((junit_dir / "test-completeness-root.json").read_text(encoding="utf-8"))
    assert (receipt["verdict"], receipt["source_tree"], receipt["unattested"]) == ("COMPLETE", tree, [])
    attested = testcase_property((junit_dir / "root.xml").read_bytes(), guard.PROPERTY)
    assert attested and set(attested.values()) == {tree}


@pytest.mark.parametrize(("files", "path", "old", "new"), [
    ({"tests/test_contract.py": "def test_contract():\n    assert False\n"},
     "tests/test_contract.py", "assert False", "assert True"),
    ({"tests/conftest.py": "import pytest\n\n\n@pytest.fixture\ndef flag():\n    return False\n",
      "tests/test_contract.py": "def test_contract(flag):\n    assert flag\n"},
     "tests/conftest.py", "return False", "return True"),
], ids=["test-module", "conftest"])
def test_code_that_is_not_the_commit_cannot_pass(tmp_path, files, path, old, new) -> None:
    """The committed test fails; the step before pytest makes it pass. The executed
    bytes are not HEAD's, so the run fails however the checkout ends."""
    repo = _committed(tmp_path, {**files, STRUCTURAL: _mutating_structural_step(path, old, new)})
    code, output = _guarded(repo, tmp_path / "junit")
    assert code == 1, output
    assert f"module-differs-from-head: {path}" in output
    assert "FAIL | source provenance" in output


def test_input_the_commit_does_not_contain_cannot_pass(tmp_path: Path) -> None:
    """A test passing only on an ignored file that predates the run: a fresh
    checkout of the commit would fail, so the certified run must fail too."""
    repo = _committed(tmp_path, {
        ".gitignore": "__pycache__/\ntests/state.txt\n",
        "tests/test_contract.py": (
            "from pathlib import Path\n\n\ndef test_contract():\n"
            "    assert Path(__file__).with_name('state.txt').read_text() == 'OK'\n"
        ),
    })
    (repo / "tests/state.txt").write_text("OK", encoding="utf-8")
    code, output = _guarded(repo, tmp_path / "junit")
    assert code == 1, output
    assert "pre-existing-untracked-input: tests/state.txt" in output


def test_test_module_appearing_after_collection_cannot_pass(tmp_path: Path) -> None:
    """An ignored test module created during execution was never collected or run."""
    repo = _committed(tmp_path, {
        ".gitignore": "__pycache__/\ntests/test_late.py\n",
        "tests/test_writer.py": (
            "from pathlib import Path\n\n\ndef test_writes_a_test_module():\n"
            "    Path(__file__).with_name('test_late.py').write_text('def test_late():\\n    assert False\\n')\n"
        ),
    })
    code, output = _guarded(repo, tmp_path / "junit")
    assert code == 1, output
    assert "untracked-test-input-at-end: tests/test_late.py" in output


def test_guard_never_raises_into_the_test_it_observes(tmp_path: Path) -> None:
    """Tests monkeypatch path primitives (the real suite's
    tests/unit/test_external_repository_governance_validator.py makes os.path.realpath
    raise). Neither test body may see the guard, and an ignored input read while
    os.lstat is broken is still reported (classified by its lexical path)."""
    repo = _committed(tmp_path, {
        ".gitignore": "__pycache__/\ntests/state.txt\n",
        "tests/data.txt": "tracked\n",
        "tests/test_contract.py": (
            "import os\nfrom pathlib import Path\n\nHERE = Path(__file__).parent\n\n\n"
            "def _boom(*args, **kwargs):\n    raise OSError('simulated I/O failure')\n\n\n"
            "def test_realpath_broken(monkeypatch):\n"
            "    monkeypatch.setattr(os.path, 'realpath', _boom)\n"
            "    assert (HERE / 'data.txt').read_text() == 'tracked\\n'\n\n\n"
            "def test_lstat_broken(monkeypatch):\n"
            "    monkeypatch.setattr(os, 'lstat', _boom)\n"
            "    assert (HERE / 'state.txt').read_text() == 'OK'\n"
        ),
    })
    (repo / "tests/state.txt").write_text("OK", encoding="utf-8")
    junit_dir = tmp_path / "junit"
    code, output = _guarded(repo, junit_dir)
    assert code == 1, output
    assert "pre-existing-untracked-input: tests/state.txt" in output
    outcomes = junit_outcomes((junit_dir / "root.xml").read_bytes())
    assert (outcomes["failures"], outcomes["errors"]) == (0, 0), output


def test_untracked_test_module_present_at_start_cannot_pass(tmp_path: Path) -> None:
    repo = _committed(tmp_path, {})
    (repo / "tests/test_uncommitted.py").write_text("def test_new():\n    assert True\n", encoding="utf-8")
    code, output = _guarded(repo, tmp_path / "junit")
    assert code == 1, output
    assert "untracked-test-file: tests/test_uncommitted.py" in output


def test_certified_head_must_be_checked_out(tmp_path: Path) -> None:
    repo = _committed(tmp_path, {})
    result = _run(repo, tmp_path / "junit", AGENT_OS_SOURCE_GUARD="1", CI_JUNIT_HEAD_SHA="f" * 40)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "cannot bind validation to the committed source tree" in result.stderr


def test_plugin_refuses_to_run_unguarded(tmp_path: Path) -> None:
    (tmp_path / "test_x.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != guard.ENV_DIR}
    env["PYTHONPATH"] = str(SCRIPTS)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", guard.PLUGIN, "-p", "no:cacheprovider", "test_x.py"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0
    assert "refusing an unguarded run" in result.stdout + result.stderr


def test_blob_id_and_moved_head(tmp_path: Path) -> None:
    repo = _committed(tmp_path, {})
    data = (repo / "tests/test_a.py").read_bytes()
    assert guard.blob_id(data) == _git(repo, "hash-object", "tests/test_a.py")
    record = guard.prepare(repo, tmp_path / "guard", _git(repo, "rev-parse", "HEAD"))
    assert record["blobs"]["tests/test_a.py"] == guard.blob_id(data)
    assert guard.verify(tmp_path / "guard") == (0, [])
    _git(repo, "-c", "user.name=g", "-c", "user.email=g@example.invalid", "commit", "-q", "--allow-empty", "-m", "x")
    code, problems = guard.verify(tmp_path / "guard")
    assert code == 1 and problems[0].startswith("head-changed:")


def test_compiled_code_is_shared_only_for_committed_bytes(tmp_path: Path) -> None:
    """The run-private code cache: a second process reuses code compiled from HEAD's
    bytes; bytes that differ from HEAD are reported and never looked up."""
    repo = _committed(tmp_path, {})
    guard.prepare(repo, tmp_path / "guard", None)
    path = repo / "tests/test_a.py"
    data = path.read_bytes()
    first = guard._Guard(tmp_path / "guard")
    blob = first.check_module(path, data)
    assert blob == guard.blob_id(data)
    built: list[int] = []

    def build():  # type: ignore[no-untyped-def]
        built.append(1)
        return compile(data, str(path), "exec", dont_inherit=True)

    code = first.code("source", str(path), blob, build)
    second = guard._Guard(tmp_path / "guard")  # another process of the same run
    assert second.code("source", str(path), blob, build).co_code == code.co_code
    assert built == [1]
    assert second.check_module(path, data + b"# changed\n") is None
    assert second.violations == [("module-differs-from-head", "tests/test_a.py")]
