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
        {k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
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
    git(tmp_path, "init", "--quiet", "--initial-branch=inventory-fixture")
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
    "fault,reason,expected_calls",
    [
        ("stale-head", "checkout-head-mismatch", 0),
        ("dirty-file", "input-content-mismatch", 0),
        ("missing-source", "input-path-unverified", 0),
        ("wrong-version", "dependency-version-mismatch", 0),
        ("scanner-timeout", "scanner-timeout", 1),
    ],
)
def test_failed_inputs_or_scan_are_incomplete_not_clean(
    repo, monkeypatch, fault, reason, expected_calls
):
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

    calls = []

    def failed(*args):
        calls.append(args)
        raise black.CheckError("scanner-timeout")

    monkeypatch.setattr(black, "_run", failed)
    r = black.baseline(repo, sha, "repo", workers=1)
    assert r["status"] == "scanner-error"
    assert r["checked_files"] == 0 and r["reason_code"] == reason
    assert len(calls) == expected_calls


@pytest.mark.parametrize(
    "bad",
    [
        b"would reformat a.py\nwould reformat a.py\n2 files would be reformatted.\n",
        b"would reformat a.py\n1 file would be reformatted.\n",
    ],
    ids=["duplicate-findings", "count-mismatch"],
)
def test_parse_rejects_duplicate_or_missing_source_evidence(bad):
    with pytest.raises(black.CheckError, match="scanner-incomplete-scope"):
        black._parse(1, bad, ("a.py", "b.py"))


@pytest.mark.parametrize(
    "escape", ["absolute", "relative", "windows", "staging-symlink"]
)
def test_read_and_stage_contain_paths(repo, escape):
    from dataclasses import replace

    outside = write(repo, "outside.py", "x = 1\n")
    sub = repo / "base"
    sub.mkdir()
    stage = repo / "stage"
    stage.mkdir()
    inv = discover(repo)
    source = next(i for i in inv.files if i.path == "src/old.py")
    if escape == "staging-symlink":
        (stage / "src").symlink_to(repo, target_is_directory=True)
        with pytest.raises(black.CheckError, match="input-path-unverified"):
            black._stage_sources(repo, inv, {"src/old.py": ()}, stage)
        assert not (repo / "old.py").exists()
    else:
        path = {
            "absolute": str(outside),
            "relative": "../outside.py",
            "windows": "C:/outside.py",
        }[escape]
        item = replace(source, path=path)
        with pytest.raises(black.CheckError, match="input-path-unverified"):
            black._read_exact(sub, item)
        with pytest.raises(black.CheckError, match="input-path-unverified"):
            black._stage_sources(sub, replace(inv, files=(item,)), {path: ()}, stage)
    assert outside.read_text() == "x = 1\n"


@pytest.mark.parametrize(
    "mode,path,content",
    [
        ("repo", black.DEFAULT_CONFIG, "[tool.black\n"),
        ("package", "newpkg/pyproject.toml", "[tool.black\n"),
        ("package", "newpkg/pyproject.toml", 'tool = "not a table"\n'),
    ],
)
def test_plan_rejects_invalid_configuration(repo, mode, path, content):
    write(repo, path, content)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "invalid configuration fixture")
    with pytest.raises(black.CheckError, match="invalid-black-config"):
        black.plan(repo, discover(repo), mode)


@pytest.mark.parametrize("kind", ["exit", "timeout", "overflow"])
def test_diagnostics_are_bounded(kind, monkeypatch, tmp_path):
    def run(command, **kw):
        from subprocess import CompletedProcess, TimeoutExpired

        kw["stdout"].write(b"first\x1b" + b"x" * (black.MAX_DIAGNOSTIC + 1))
        if kind == "timeout":
            raise TimeoutExpired(command, 1)
        return CompletedProcess(command, 123)

    monkeypatch.setattr(black.subprocess, "run", run)
    if kind == "overflow":
        monkeypatch.setattr(black, "MAX_OUTPUT", black.MAX_DIAGNOSTIC)
    reason = {
        "exit": "scanner-exit-unexpected",
        "timeout": "scanner-timeout",
        "overflow": "scanner-output-too-large",
    }[kind]
    with pytest.raises(black.CheckError, match=reason) as caught:
        status, raw = black._run(tmp_path, "config", ("a.py",), 1)
        black._parse(status, raw, ("a.py",))
    assert caught.value.diagnostic.startswith("first ")
    assert len(caught.value.diagnostic.encode()) == 2048


def test_partial_receipt_keeps_completed_batches_on_either_side(repo, monkeypatch):
    monkeypatch.setattr(black, "BATCH", 1)
    monkeypatch.setattr(black, "verify_version", lambda: black.VERSION)

    def run(_stage, _config, sources, _remaining):
        if sources == ("newpkg/src/new.py",):
            return 123, b"scanner failed"
        return (
            1,
            f"would reformat {sources[0]}\n1 file would be reformatted.\n".encode(),
        )

    monkeypatch.setattr(black, "_run", run)
    r = black.baseline(repo, discover(repo).head_sha, "repo", workers=2)
    assert r["status"] == "scanner-error"
    assert r["diagnostic"] == "scanner failed"
    assert (
        r["planned_files"] == 6 and r["checked_files"] == len(r["would_reformat"]) == 5
    )
    assert "src/old.py" in r["would_reformat"]
    assert "newpkg/src/new.py" not in r["would_reformat"]


def test_final_tree_change_is_refused(repo, monkeypatch):
    from dataclasses import replace

    original = discover(repo)
    inventories = iter((original, replace(original, tree_sha="a" * 40)))
    monkeypatch.setattr(black, "discover", lambda _: next(inventories))
    monkeypatch.setattr(black, "verify_version", lambda: black.VERSION)
    monkeypatch.setattr(
        black,
        "_run",
        lambda _root, _config, names, _t: (
            0,
            f"{len(names)} files would be left unchanged.\n".encode(),
        ),
    )
    r = black.baseline(repo, original.head_sha, "repo")
    assert (
        r["status"] == "scanner-error" and r["reason_code"] == "checkout-tree-mismatch"
    )
    assert r["checked_files"] == r["planned_files"] == 6


def test_version_checks_the_isolated_filtered_cli(monkeypatch):
    from subprocess import CompletedProcess

    for k in ("PYTHONPATH", "BLACK_CACHE_DIR", "GH_TOKEN", "PYTHONHASHSEED", "TZ"):
        monkeypatch.setenv(k, "unwanted")

    def run(command, **kw):
        assert command[1:] == ["-P", "-s", "-m", "black", "--version"]
        assert all(
            k not in kw["env"] for k in ("PYTHONPATH", "BLACK_CACHE_DIR", "GH_TOKEN")
        )
        assert kw["env"]["PYTHONHASHSEED"] == "0"
        assert kw["env"]["TZ"] == "UTC"
        kw["stdout"].write(b"black, 25.0.0\n")
        return CompletedProcess(command, 0)

    monkeypatch.setattr(black.subprocess, "run", run)
    assert black.verify_version() == "25.0.0"


def test_output_exists_refuses_before_scan(tmp_path, monkeypatch, capsys):
    import sys

    dest = write(tmp_path, "receipt.json", "existing")
    monkeypatch.setattr(
        sys, "argv", ["black-baseline", "--head", "1" * 40, "--output", str(dest)]
    )
    monkeypatch.setattr(
        black, "baseline", lambda *a: pytest.fail("must not start scanner")
    )
    assert black.main() == 2
    assert dest.read_text() == "existing"
    assert capsys.readouterr().err == "Black baseline: output-exists\n"


@pytest.mark.parametrize(
    "analyzer,path,job,effect,consumption",
    [
        (
            "jscpd",
            "scripts/agent_os_issue_acceptance/sample.py",
            "#jscpd-advisory",
            "advisory",
            "advisory-guard",
        ),
        (
            "pyan3",
            "scripts/agent_os_issue_acceptance/sample.py",
            "#pyan3-advisory",
            "advisory",
            "advisory-guard",
        ),
        ("black", "Intake", "#python-quality-advisory", "advisory", "python-quality"),
        (
            "black-local-pilot",
            "Intake",
            "#python-quality-advisory",
            "advisory",
            "python-quality",
        ),
        (
            "black-required-intake",
            "Intake",
            "#black-formatting",
            "validation-gate",
            "existing-aggregate-validation",
        ),
        ("mypy", "Intake", "#python-quality-advisory", "advisory", "python-quality"),
        ("vulture", "Intake", "#python-quality-advisory", "advisory", "python-quality"),
        (
            "ruff",
            "src/old.py",
            "#Ruff-lint",
            "validation-gate",
            "existing-aggregate-validation",
        ),
    ],
)
def test_each_analyzer_has_a_truthful_route(
    repo, analyzer, path, job, effect, consumption
):
    if path == "Intake":
        path = "08_Tooling/visual-asset-intake/src/visual_asset_intake/sample.py"
    write(repo, path, "value = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "analyzer route")
    row = current_coverage(
        next(x for x in discover(repo).files if x.path == path), analyzer
    )
    assert row["selection"] == "intended"
    assert row["workflow"].endswith(job)
    assert row["effect"] == effect
    assert row["consumption"].startswith(consumption)


@pytest.mark.parametrize(
    "analyzer",
    ["ruff", "black", "black-local-pilot", "black-required-intake", "mypy", "vulture"],
)
@pytest.mark.parametrize(
    "profile", ["excluded", "review", "configuration", "non-source"]
)
def test_python_analyzers_exclude_ineligible_roles(profile, analyzer):
    from scripts.agent_os_ci_source_inventory import Source

    row = Source(
        "08_Tooling/visual-asset-intake/src/visual_asset_intake/example.py",
        "intake",
        "a" * 40,
        10,
        "100644",
        "python",
        profile,
        "test-fixture",
    )
    assert current_coverage(row, analyzer)["selection"] == "not-selected"


def test_pyproject_is_potential_tool_configuration(repo):
    item = next(x for x in discover(repo).files if x.path == "newpkg/pyproject.toml")
    assert (item.language, item.profile, item.reason) == (
        "toml",
        "configuration",
        "package-metadata-data-schema-or-unqualified-configuration",
    )


def test_git_environment_and_failure_diagnostic(repo, monkeypatch):
    from scripts import agent_os_ci_source_inventory as inventory

    monkeypatch.setenv("GIT_DIR", "unwanted")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/unwanted")
    monkeypatch.setenv("LC_ALL", "other")

    def fail(cmd, **kw):
        env = kw["env"]
        assert "GIT_DIR" not in env and env["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert (
            env["GIT_CONFIG_GLOBAL"] == os.devnull and env["GIT_CONFIG_NOSYSTEM"] == "1"
        )
        assert env["LC_ALL"] == "C" and kw["stderr"] == subprocess.PIPE
        raise subprocess.CalledProcessError(1, cmd, stderr=b"fatal: fixture")

    monkeypatch.setattr(inventory.subprocess, "check_output", fail)
    with pytest.raises(ValueError, match="git-source-inventory-unavailable") as e:
        inventory.discover(repo)
    assert e.value.diagnostic == "fatal: fixture"


@pytest.mark.parametrize("prior", [None, "existing"])
def test_inventory_cli_error_is_json_and_never_overwrites(
    repo, monkeypatch, capsys, prior
):
    import json
    import sys
    from scripts import agent_os_ci_source_inventory as inventory

    dest = repo / "out.json"
    if prior is not None:
        dest.write_text(prior)
    monkeypatch.setattr(
        sys,
        "argv",
        ["inventory", "--root", str(repo), "--revision=--bad", "--output", str(dest)],
    )
    assert inventory.main() == 2
    err = json.loads(capsys.readouterr().err)
    assert (
        err["status"] == "error"
        and err["authority"] == "report-only"
        and err["files"] == []
    )
    if prior is None:
        assert json.loads(dest.read_text()) == err
        assert err["reason_code"] == "invalid-source-revision"
    else:
        assert dest.read_text() == prior
        assert err["reason_code"] == "output-exists"


def test_black_baseline_scope_is_not_the_required_intake_scope(repo):
    item = next(x for x in discover(repo).files if x.path == "src/old.py")
    baseline = current_coverage(item, "black-advisory-baseline")
    assert (baseline["selection"], baseline["effect"], baseline["workflow"]) == (
        "intended",
        "advisory",
        "scripts/agent_os_ci_black_baseline.py#main",
    )
    assert (
        current_coverage(item, "black-required-intake")["selection"] == "not-selected"
    )


def test_policy_fingerprint_binds_rule_sets(monkeypatch):
    from scripts import agent_os_ci_source_inventory as inventory

    before = inventory.policy_sha256()
    assert len(before) == 64 and inventory.policy_sha256() == before
    monkeypatch.setattr(
        inventory, "_TEST_PARTS", inventory._TEST_PARTS | {"new_test_scope"}
    )
    assert inventory.policy_sha256() != before


def test_supported_and_excluded_edge_files(repo):
    for name in (
        "src/fixtures/example.py",
        "src/fixtures/package-lock.json",
        "src/fixtures/tool.min.js",
        "src/fixtures/analysis.ipynb",
        "tests/fixtures/sample.py",
        "src/fixtures/test_example.py",
    ):
        write(repo, name, "")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "file role edge cases")
    files = {row.path: row for row in discover(repo).files}
    assert files["src/fixtures/example.py"].profile == "production"
    assert files["tests/fixtures/sample.py"].profile == "test"
    assert files["src/fixtures/test_example.py"].profile == "test"
    for name in ("package-lock.json", "tool.min.js"):
        row = files["src/fixtures/" + name]
        assert (
            row.profile == "excluded"
            and row.reason == "dependency-generated-vendor-cache-lock-or-output"
        )
    row = files["src/fixtures/analysis.ipynb"]
    assert row.profile == "review" and row.reason == "notebook-analysis-not-qualified"


@pytest.mark.skipif(os.name != "posix", reason="fixture uses a POSIX byte filename")
def test_non_utf8_committed_name_refuses_inventory(repo):
    name = os.fsencode(repo) + b"/source-\xff.py"
    with open(name, "wb") as output:
        output.write(b"value = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "non-UTF8 name")
    with pytest.raises(ValueError, match="unreadable-source-tree-entry"):
        discover(repo)


def test_compact_output_keeps_identical_source_roster(repo, monkeypatch):
    import json
    import sys
    from scripts import agent_os_ci_source_inventory as inventory

    reports = []
    for name, flags in (("full", ()), ("compact", ("--omit-file-coverage",))):
        dest = repo / f"{name}.json"
        monkeypatch.setattr(
            sys, "argv", ["inv", "--root", str(repo), "--output", str(dest), *flags]
        )
        assert inventory.main() == 0
        reports.append(json.loads(dest.read_text()))
    full, compact = reports
    assert full["file_coverage_included"] and not compact["file_coverage_included"]
    assert all("current" not in row for row in compact["files"])
    assert [
        {k: v for k, v in row.items() if k != "current"} for row in full["files"]
    ] == compact["files"]
    assert full["policy_sha256"] == compact["policy_sha256"]


def test_stage_has_no_excluded_inputs(repo, tmp_path):
    inv = discover(repo)
    stage = tmp_path / "stage"
    stage.mkdir()
    groups = black.plan(repo, inv, "repo")
    black._stage_sources(repo, inv, groups, stage)
    materialized = {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()}
    assert materialized == set(groups) | {p for batch in groups.values() for p in batch}
    assert not (stage / "newpkg/samples/lab.py").exists()
    assert not (stage / "newpkg/node_modules").exists()
    assert not (stage / ".gitignore").exists()


def test_findings_are_sorted_and_cli_exit_codes(repo, monkeypatch, tmp_path):
    import json
    import sys

    sha = discover(repo).head_sha
    monkeypatch.setattr(black, "verify_version", lambda: black.VERSION)

    def found(_stage, _config, names, _remaining):
        rows = "".join(f"would reformat {p}\n" for p in reversed(names))
        return 1, (rows + f"{len(names)} files would be reformatted.\n").encode()

    monkeypatch.setattr(black, "_run", found)
    r = black.baseline(repo, sha, "repo", workers=1)
    assert (r["status"], r["checked_files"]) == ("findings", 6)
    assert r["would_reformat"] == sorted(python_sources(repo))

    for tag, fake, rc in (
        ("clean", lambda _r, _c, s, _t: (0, f"{len(s)} files would be left unchanged.\n".encode()), 0),
        ("findings", found, 0),
        ("scanner-error", lambda *_a: (123, b"failed"), 2),
    ):
        monkeypatch.setattr(black, "_run", fake)
        dest = tmp_path / (tag + ".json")
        monkeypatch.setattr(sys, "argv", ["black-baseline", "--head", sha,
                            "--root", str(repo), "--output", str(dest), "--batch-workers", "1"])
        assert black.main() == rc
        receipt = json.loads(dest.read_text())
        assert receipt["status"] == tag and receipt["authority"] == "advisory-only"


def test_real_black_clean_summary_and_unowned_path():
    clean = "All done! ✨ 🍰 ✨\n2 files would be left unchanged.\n".encode()
    assert black._parse(0, clean, ("a.py", "b.py")) == []
    with pytest.raises(black.CheckError, match="scanner-incomplete-scope"):
        black._parse(1, b"would reformat c.py\n1 file would be reformatted, 1 file would be left unchanged.\n",
                     ("a.py", "b.py"))


def test_coverage_matrix_names_every_analyzer():
    from scripts import agent_os_ci_source_inventory as inventory

    assert set(inventory._ANALYZERS) == {
        "jscpd", "pyan3", "black", "black-local-pilot", "black-required-intake",
        "black-advisory-baseline", "mypy", "vulture", "ruff",
    }


@pytest.mark.parametrize("fault", ["blob", "size", "symlink"])
def test_read_exact_rejects_unverified_bytes_or_symlink(repo, fault):
    from dataclasses import replace

    inv = discover(repo)
    item = next(row for row in inv.files if row.path == "src/old.py")
    assert black._read_exact(repo, item) == b"x = 1\n"
    if fault == "blob":
        item = replace(item, blob="a" * 40)
        reason = "input-content-mismatch"
    elif fault == "size":
        item = replace(item, size=item.size + 1)
        reason = "input-content-mismatch"
    else:
        sibling = write(repo, "outside.py", "x = 1\n")
        repo = repo / "restricted"
        link = repo / item.path
        link.parent.mkdir(parents=True)
        link.symlink_to(sibling)
        reason = "input-path-unverified"
    with pytest.raises(black.CheckError, match=f"^{reason}$"):
        black._read_exact(repo, item)


def test_package_plan_uses_nearest_black_table_or_committed_default(repo):
    write(repo, "newpkg/pyproject.toml", '[project]\nname = "example"\n')
    write(repo, "newpkg/src/nested/pyproject.toml", "[tool.black]\nline-length=100\n")
    write(repo, "newpkg/src/nested/deep/example.py", "x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "nested configuration fixture")
    modes = black.plan(repo, discover(repo), "package")
    assert set(modes) == {black.DEFAULT_CONFIG, "newpkg/src/nested/pyproject.toml"}
    assert "newpkg/src/new.py" in modes[black.DEFAULT_CONFIG]
    assert modes["newpkg/src/nested/pyproject.toml"] == ("newpkg/src/nested/deep/example.py",)
    git(repo, "rm", black.DEFAULT_CONFIG)
    git(repo, "commit", "-qm", "missing default fixture")
    with pytest.raises(black.CheckError, match="^missing-repo-config$"):
        black.plan(repo, discover(repo), "package")


def test_batching_over_256_files_covers_each_path_once(repo, monkeypatch):
    for i in range(260):
        write(repo, f"large/src/f{i:03}.py", "x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "large batching fixture")
    expected = sorted(python_sources(repo))
    assert len(expected) > 256
    calls = []

    def run(_root, _config, names, _remaining):
        calls.append(names)
        return 0, f"{len(names)} files would be left unchanged.\n".encode()

    monkeypatch.setattr(black, "verify_version", lambda: black.VERSION)
    monkeypatch.setattr(black, "_run", run)
    r = black.baseline(repo, discover(repo).head_sha, "repo", workers=2)
    assert r["status"] == "clean" and r["checked_files"] == len(expected)
    assert sorted(map(len, calls)) == [len(expected) - 256, 256]
    assert sorted(p for batch in calls for p in batch) == expected


@pytest.mark.parametrize("workers", [0, 5, False, 1.5])
def test_worker_budget_refuses_before_discovery(repo, workers, monkeypatch):
    monkeypatch.setattr(black, "discover", lambda *_a: pytest.fail("must not discover"))
    monkeypatch.setattr(black, "_run", lambda *_a: pytest.fail("must not scan"))
    r = black.baseline(repo, "0" * 40, "repo", workers=workers)
    assert (r["status"], r["reason_code"]) == ("scanner-error", "invalid-worker-budget")


def test_unrecognized_executable_and_review_root_keep_explicit_reasons(repo):
    tool = write(repo, "scripts/unknown-tool", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    write(repo, "docs/code.py", "x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "review roles")
    by_path = {row.path: row for row in discover(repo).files}
    assert by_path["scripts/unknown-tool"].profile == "review"
    assert by_path["scripts/unknown-tool"].reason == "unclassified-executable"
    assert by_path["docs/code.py"].profile == "excluded"
    assert by_path["docs/code.py"].reason == "documentation-reference-example-template-or-archive"


def test_fixture_git_is_isolated_from_the_callers_config(repo, monkeypatch):
    assert git(repo, "symbolic-ref", "--short", "HEAD") == "inventory-fixture"
    monkeypatch.setenv("GIT_DIR", "/fixture-env-must-not-leak")
    assert git(repo, "rev-parse", "--show-toplevel") == str(repo)
    assert git(repo, "config", "--global", "--list") == ""
