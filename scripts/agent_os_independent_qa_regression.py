"""Run a pull request's changed tests on its head, then on its base source.

usage: agent_os_independent_qa_regression.py CHECKOUT OUTPUT_DIR

A test that fails without the fix and passes with it is evidence for a lesson
review. ``agent_os_independent_qa.regression_refs`` reads it as untrusted data.
It never affects the QA verdict. The checkout is changed and must be disposable.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import time

MAX_FILES = 20
TEST_FILE = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*tests/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*test_[A-Za-z0-9_]+\.py")
# For everything here together, well inside the job's own limit.
LIMIT_SECONDS = 600


def _git(checkout: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(checkout), *args], check=True, capture_output=True,
                          text=True, timeout=LIMIT_SECONDS).stdout


def _project(checkout: Path, test: str) -> Path:
    """Run each test as its own package does: from the folder that holds its configuration."""
    for folder in (checkout / test).parents:
        if folder == checkout or (folder / "pyproject.toml").is_file():
            return folder
    raise ValueError("test-outside-checkout")


def _run(checkout: Path, tests: list[str], out: Path, side: str, deadline: float) -> None:
    for number, test in enumerate(tests):
        folder = _project(checkout, test)
        subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
             f"--junitxml={out / f'{side}-{number}.xml'}", str((checkout / test).relative_to(folder))],
            cwd=folder, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=max(deadline - time.monotonic(), 0))


def main(checkout: Path, output: Path) -> int:
    deadline = time.monotonic() + LIMIT_SECONDS
    head = _git(checkout, "rev-parse", "HEAD").strip()
    # The suite's checkout is shallow; the merge base needs the history.
    _git(checkout, "fetch", "--quiet", "--no-tags", "--depth=2147483647", "origin", head,
         "+refs/heads/main:refs/remotes/origin/main")
    base = _git(checkout, "merge-base", head, "refs/remotes/origin/main").strip()
    changed = [name for name in _git(checkout, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM",
                                     base, head).split("\0") if name]
    tests = [name for name in changed if TEST_FILE.fullmatch(name)]
    if not 0 < len(tests) <= MAX_FILES:
        return 0
    helpers = [name for name in changed if "tests" in name.split("/")[:-1]]
    out = (output / "regression").resolve()
    out.mkdir(parents=True)
    _run(checkout, tests, out, "head", deadline)
    # In place, because installed packages point at this checkout.
    _git(checkout, "checkout", "--quiet", "--force", "--detach", base)
    _git(checkout, "checkout", "--quiet", head, "--", *helpers)
    _run(checkout, tests, out, "base", deadline)
    (out / "files.txt").write_text("".join(f"{name}\n" for name in tests), encoding="utf-8")
    (out / "base-sha").write_text(base + "\n", encoding="ascii")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2])))
