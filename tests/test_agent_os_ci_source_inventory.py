"""Pinned discovery and Black baseline controls; no formatter writes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from scripts import agent_os_ci_black_baseline as black
from scripts.agent_os_ci_source_inventory import (
    current_coverage,
    discover,
    python_sources,
)


def git(root: Path, *args: str) -> str:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="fixture",
        GIT_COMMITTER_NAME="fixture",
        GIT_AUTHOR_EMAIL="fixture@example.test",
        GIT_COMMITTER_EMAIL="fixture@example.test",
    )
    return subprocess.check_output(
        ["git", "-C", str(root), *args], env=env, text=True
    ).strip()


def write(root, path, text):
    f = root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    return f


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "--quiet")
    write(tmp_path, "src/old.py", "x = 1\n")
    write(tmp_path, "scripts/ci-python-quality.toml", "[tool.black]\nline-length=88\n")
    write(tmp_path, "newpkg/pyproject.toml", "[tool.black]\nline-length=93\n")
    write(tmp_path, "newpkg/src/new.py", "value = 1\n")
    write(tmp_path, "newpkg/src/content_spec.py", "value = 1\n")
    write(tmp_path, "newpkg/src/front.spec.ts", "assert(true)\n")
    write(tmp_path, "newpkg/test/test_new.py", "assert 1\n")
    write(tmp_path, "newpkg/node_modules/a.js", "ignored()")
    write(tmp_path, "newpkg/fixtures/mock.py", "value = 1\n")
    write(tmp_path, "newpkg/fixtures/static.html", "<p>fixture</p>")
    write(tmp_path, "newpkg/samples/lab.py", "value = 1\n")
    write(tmp_path, ".github/workflows/check.yaml", "on: [push]\n")
    write(tmp_path, "reference/new.pyi", "a: str\n")
    (tmp_path / "newpkg/linked.py").symlink_to("src/new.py")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "fixture")
    return tmp_path


def test_new_tracked_package_automatic_and_historical_revision_immutable(repo):
    first = discover(repo)
    write(repo, "entirely_new/source.py", "x = 1\n")
    assert "entirely_new/source.py" not in python_sources(repo)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "new tracked source")
    assert "entirely_new/source.py" in python_sources(repo)
    assert "entirely_new/source.py" not in python_sources(repo, first.head_sha)


def test_ownership_languages_reasons_and_advisory_classification(repo):
    inventory = discover(repo)
    by_path = {x.path: x for x in inventory.files}
    assert by_path["newpkg/src/new.py"].component == "newpkg"
    assert by_path["newpkg/src/content_spec.py"].profile == "production"
    assert by_path["newpkg/src/front.spec.ts"].profile == "test"
    assert by_path["newpkg/node_modules/a.js"].reason.startswith("dependency-")
    assert (
        by_path["newpkg/test/test_new.py"].profile
        == by_path["newpkg/fixtures/mock.py"].profile
        == "test"
    )
    assert by_path["newpkg/fixtures/static.html"].reason.startswith("static-test")
    assert (
        by_path["newpkg/linked.py"].profile
        == by_path["newpkg/samples/lab.py"].profile
        == "excluded"
    )
    assert by_path[".github/workflows/check.yaml"].profile == "configuration"
    assert by_path["reference/new.pyi"].language == "python"
    assert (
        current_coverage(by_path["newpkg/src/new.py"], "vulture")["selection"]
        == "not-selected"
    )
    assert (
        current_coverage(by_path["newpkg/src/new.py"], "ruff")["effect"]
        == "validation-gate"
    )


def test_bad_revision_never_becomes_git_option(repo):
    with pytest.raises(ValueError, match="invalid-source-revision"):
        discover(repo, "--help")


def test_black_repo_vs_package_contract_all_followed(repo, monkeypatch):
    inv = discover(repo)
    shared = black.plan(repo, inv, "repo")
    scoped = black.plan(repo, inv, "package")
    assert len(shared) == 1 and len(scoped) == 2
    assert sum(map(len, shared.values())) == sum(map(len, scoped.values())) == 6
    assert "newpkg/src/new.py" in scoped["newpkg/pyproject.toml"]
    monkeypatch.setattr(black, "verify_version", lambda: black.VERSION)
    seen = []

    def run(root, config, sources, remaining):
        seen.append((config, sources))
        assert root != repo and remaining > 0
        assert all((root / path).is_file() for path in (*sources, config))
        return 0, f"{len(sources)} files would be left unchanged.\n".encode()

    monkeypatch.setattr(black, "_run", run)
    r = black.baseline(repo, inv.head_sha, "package")
    assert r["status"] == "clean" and r["checked_files"] == 6
    assert sorted(seen) == sorted(scoped.items())


@pytest.mark.parametrize(
    "status, stdout",
    [
        (0, b""),
        (0, b"1 file would be left unchanged."),
        (1, b""),
        (0, b"2 files would be reformatted."),
        (
            1,
            b"would reformat unknown.py\n1 file would be reformatted, 1 file would be left unchanged.",
        ),
        (123, b"1 file would be left unchanged."),
        (-9, b""),
    ],
)
def test_black_malformed_or_failed_output_is_not_clean(status, stdout):
    with pytest.raises(black.CheckError):
        black._parse(status, stdout, ("a.py", "b.py"))


def test_black_normal_non_authorizing_finding():
    assert black._parse(
        1,
        b"would reformat a.py\n1 file would be reformatted, 1 file would be left unchanged.\n",
        ("a.py", "b.py"),
    ) == ["a.py"]


@pytest.mark.parametrize(
    "fault",
    ["stale-head", "dirty-file", "missing-source", "wrong-version", "scanner-timeout"],
)
def test_failed_inputs_or_scan_are_incomplete_not_clean(repo, monkeypatch, fault):
    sha = discover(repo).head_sha
    monkeypatch.setattr(
        black,
        "verify_version",
        lambda: black.VERSION if fault != "wrong-version" else "0.0.0",
    )
    if fault == "stale-head":
        sha = "0" * 40
    elif fault == "dirty-file":
        write(repo, "src/old.py", "mutated=2\n")
    elif fault == "missing-source":
        (repo / "src/old.py").unlink()

    def failed(*_args):
        raise black.CheckError("scanner-timeout")

    monkeypatch.setattr(black, "_run", failed)
    r = black.baseline(repo, sha, "package")
    assert r["status"] == "scanner-error"
    assert r["checked_files"] == 0 and r["reason_code"] in {
        "checkout-head-mismatch",
        "input-content-mismatch",
        "input-path-unverified",
        "dependency-version-mismatch",
        "scanner-timeout",
    }
