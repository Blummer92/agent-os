"""Focused regression for #1309-O: Markdown line count is advisory, not a gate.

Exercises the real `07_Agent_Tests/validate-repo-structure.sh` against this
repository. Line count alone must never fail the structural validator once a
frequently loaded governance Markdown file exceeds the ~200-line target; it
is surfaced only as a non-blocking advisory note.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "07_Agent_Tests" / "validate-repo-structure.sh"


def _run(script: Path = SCRIPT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script)],
        cwd=script.parents[1],
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture(scope="module")
def pristine_validation() -> subprocess.CompletedProcess[str]:
    # Share only identical, unchanged-tree input between the two checks.
    # The long-file probe always has its own invocation and cleans up its file.
    return _run()


def test_structural_validator_exits_zero_on_current_repository(
    pristine_validation: subprocess.CompletedProcess[str],
) -> None:
    result = pristine_validation
    assert result.returncode == 0, result.stdout + result.stderr


def test_markdown_line_count_check_never_fails(
    pristine_validation: subprocess.CompletedProcess[str],
) -> None:
    result = pristine_validation
    assert "PASS - Markdown line-count advisory reviewed" in result.stdout
    assert "FAIL - Markdown" not in result.stdout
    assert "FAIL - All non-exempt Markdown files" not in result.stdout


def _copy_repository(destination: Path) -> Path:
    """Copy the working-tree files (tracked, or untracked and not ignored).

    The structural validator ``cd``s to the repository that contains it, so the
    copy is validated exactly like the real tree. ``--cached --others`` keeps
    uncommitted additions in the copy, so a local run judges the same files.
    """
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, check=True, timeout=60,
    ).stdout
    for name in filter(None, listing.decode("utf-8").split("\0")):
        source = ROOT / name
        if source.is_file() or source.is_symlink():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
    return destination


def test_a_file_over_the_target_is_surfaced_as_advisory_not_a_failure(
    tmp_path: Path,
) -> None:
    # The probe lives in a private copy of the repository: writing it into the
    # real checkout would let any concurrently running test (or root lane) that
    # scans the tree observe a file that is not part of the repository.
    copy = _copy_repository(tmp_path / "repository")
    probe = copy / "_tmp_advisory_probe_long.md"
    probe.write_text("\n".join(f"line {i}" for i in range(250)), encoding="utf-8")
    result = _run(copy / "07_Agent_Tests" / "validate-repo-structure.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ADVISORY - Markdown files over the ~200-line target" in result.stdout
    assert probe.name in result.stdout
    assert "FAIL" not in "\n".join(
        line for line in result.stdout.splitlines() if "Markdown" in line
    )
    # The real checkout was never touched by the probe.
    assert not (ROOT / probe.name).exists()
