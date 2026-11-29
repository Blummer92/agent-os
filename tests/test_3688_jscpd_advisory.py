"""Offline #3688 scanner-plumbing checks, not evidence of native clone detection."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from scripts import agent_os_ci_source_inventory as source_policy
from scripts import jscpd_advisory as scanner
from scripts.jscpd_advisory import scan
from tests.jscpd_fake_cli import EXPECTED_THRESHOLDS, PIN, fake_jscpd_executable


PILOT_ROOTS = ("scripts/agent_os_issue_acceptance", "08_Tooling/agent-os-execution-service/src")
PILOT_MODULES = tuple(path + "/module.py" for path in PILOT_ROOTS)
OUTSIDE = "outside_pilot/module.py"
TEST_SUPPORT = PILOT_ROOTS[0] + "/tests/module.py"


def _source(path, *, yaml=False):
    assignment = ":" if yaml else " ="
    return f"# fixture: {path}\n" + "".join(f"item_{i}{assignment} {i}\n" for i in range(120))


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.check_output(
        ["git", "-C", str(root), *args], env=env, text=True, timeout=15,
    ).strip()


def _write(root, path, body):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))


def _commit(root, message):
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=QA", "-c", "user.email=qa@example.test", "commit", "-qm", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def pilot(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for path in (*PILOT_MODULES, OUTSIDE, TEST_SUPPORT):
        _write(root, path, _source(path))
    return root, _commit(root, "tracked pilot"), tmp_path / "output"


def _fake_npx(tmp_path, *, clones=0, pairs=(), staged=None, **options):
    if staged is None:
        staged = {path: (".py", _source(path)) for path in PILOT_MODULES}
    if clones:
        pairs = [(PILOT_MODULES[0], 1, PILOT_MODULES[1], i + 1) for i in range(clones)]
    return fake_jscpd_executable(
        tmp_path, staged=staged, use_npx=True, calls=str(tmp_path / "npx-calls"), pairs=pairs, **options,
    )


def _json(path):
    return json.loads(path.read_bytes())


def test_success_and_clone_evidence(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=1))
    assert result["status"] == "ok"
    assert result["scope"] == list(PILOT_ROOTS)
    assert result["candidate_count"] == 1
    assert result["head_sha"] == head
    saved = _json(output / "jscpd-advisory.json")
    row = saved["candidates"][0]
    endpoints = {row[key]["name"] for key in ("firstFile", "secondFile")}
    assert endpoints == set(PILOT_MODULES)


def test_clean_report(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path))
    assert result["status"] == "ok"
    assert result["candidate_count"] == 0
    assert result["scanned_files"] == 2


def test_clean_needs_native_coverage(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, coverage=False))
    assert result["status"] == "scanner-error"
    assert result["detail"] == "missing-native-coverage"


def test_missing_binary_is_reported_not_fatal(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=str(tmp_path / "not-present"))
    assert result["status"] == "scanner-error"
    assert result["detail"] == "scanner-executable-missing"
    assert (output / "jscpd-advisory.md").exists()


def test_nonzero_exit_is_scanner_error(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, scan_exit=1))
    assert result["status"] == "scanner-error"
    assert result["scanner_returncode"] == 1


def test_truncates_large_candidate_set(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=105))
    assert result["truncated"]
    assert result["candidate_count"] == 105
    assert len(result["candidates"]) == 100
    assert result["raw_full"]
    raw = _json(output / "raw" / "jscpd-report.json")
    assert len(raw["duplicates"]) == 105


@pytest.mark.parametrize(("version", "probe_exit", "reason"), [
    ("9.9.9", 0, "scanner-version-mismatch"),
    ("", 17, "dependency-acquisition-or-version-probe-failed"),
])
def test_version_probe_refuses_before_scan(pilot, tmp_path, version, probe_exit, reason):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, version=version, probe_exit=probe_exit))
    assert result["status"] == "scanner-error"
    assert result["detail"] == reason
    assert (tmp_path / "npx-calls").read_text().splitlines() == ["version"]
    if probe_exit:
        assert result["dependency_probe_returncode"] == probe_exit
    else:
        assert result["observed_version"] == version
    assert not (output / "raw/jscpd-report.json").exists()


def test_stale_head_retires_previous_success_without_scanner(pilot, tmp_path):
    root, head, output = pilot
    command = _fake_npx(tmp_path, clones=1)
    assert scan(root, output, sha=head, command=command)["status"] == "ok"
    raw = output / "raw"
    assert (raw / "jscpd-report.json").exists()
    assert (raw / "source-inventory.json").exists()
    (raw / "quarantined-report.json").write_text('{"status":"incomplete"}\n')
    old_calls = (tmp_path / "npx-calls").read_bytes()
    result = scan(root, output, sha="f" * 40, command=command)
    assert result["status"] == "scanner-error"
    assert result["detail"] == "stale-or-invalid-head"
    assert result["head_sha"] == head
    assert result["requested_sha"] == "f" * 40
    assert (tmp_path / "npx-calls").read_bytes() == old_calls
    assert _json(output / "jscpd-advisory.json") == result
    assert not list(raw.iterdir())


def test_repository_without_head_never_starts_scanner(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    output = tmp_path / "output"
    result = scan(root, output, command=_fake_npx(tmp_path))
    assert result["status"] == "scanner-error"
    assert result["head_sha"] == "unavailable"
    assert result["detail"] == "git-source-acquisition-failed"
    assert not (tmp_path / "npx-calls").exists()
    assert _json(output / "jscpd-advisory.json") == result
    assert not list((output / "raw").iterdir())


@pytest.mark.parametrize(("fault", "reason"), [
    ("out-of-range", "out-of-range-clone-location"),
    ("self-clone", "self-clone-location"),
    ("unbound", "unbound-native-path"),
    ("unbound-format", "unbound-clone-format"),
])
def test_invalid_clone_row_quarantines_separately_from_good_row(pilot, tmp_path, fault, reason):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=2, fault=fault))
    assert result["status"] == "scanner-error"
    assert result["scan_status"] == "incomplete"
    assert result["detail"] == reason
    assert result["accepted_count"] == result["invalid_candidate_count"] == 1
    assert result["native_candidate_count"] == 2
    assert result["raw_full"] is False
    raw = output / "raw"
    assert not (raw / "jscpd-report.json").exists()
    quarantine = _json(raw / "quarantined-report.json")
    assert [(row["native_row"], row["reason"]) for row in quarantine["invalid_rows"]] == [(0, reason)]
    assert len(quarantine["duplicates"]) == 1


@pytest.mark.parametrize(("fault", "reason"), [
    ("duplicate-coverage", "bad-native-coverage"),
    ("wrong-totals", "inconsistent-native-statistics"),
])
def test_invalid_coverage_refuses_entire_report(pilot, tmp_path, fault, reason):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=1, fault=fault))
    assert result["status"] == "scanner-error"
    assert result["scan_status"] == "error"
    assert result["detail"] == reason
    assert result["raw_full"] is False
    assert result["candidates"] == []
    assert not (output / "raw/jscpd-report.json").exists()
    assert not (output / "raw/quarantined-report.json").exists()


CONFIG = ".github/workflows/pilot.yml"


@pytest.mark.parametrize(("profile", "sensitivity", "thresholds", "paths"), [
    ("production", "balanced", EXPECTED_THRESHOLDS["balanced"], (*PILOT_MODULES, OUTSIDE)),
    ("production", "sensitive", EXPECTED_THRESHOLDS["sensitive"], (*PILOT_MODULES, OUTSIDE)),
    ("test", "balanced", EXPECTED_THRESHOLDS["balanced"], (TEST_SUPPORT,)),
    ("configuration", "sensitive", EXPECTED_THRESHOLDS["sensitive"], (CONFIG,)),
])
def test_selected_profile_bounds_and_stage(pilot, tmp_path, profile, sensitivity, thresholds, paths):
    root, _, output = pilot
    _write(root, CONFIG, _source(CONFIG, yaml=True))
    head = _commit(root, "tracked automation")
    expected = {path: (Path(path).suffix, _source(path, yaml=path == CONFIG)) for path in paths}
    result = scan(
        root, output, sha=head, profile=profile, sensitivity=sensitivity,
        command=_fake_npx(tmp_path, staged=expected, thresholds=thresholds),
    )
    assert result["status"] == "ok"
    assert result["scanned_files"] == len(paths)
    assert result["profile"] == profile
    assert result["sensitivity"] == sensitivity
    assert result["thresholds"] == dict(zip(("min_lines", "min_tokens"), thresholds))
    sources = _json(output / "raw/jscpd-report.json")["statistics"]["covered_sources"]
    assert {source["path"] for source in sources} == set(paths)


def test_pilot_markdown_and_unsupported_source_decisions(pilot, tmp_path):
    root, _, output = pilot
    prefix = PILOT_ROOTS[0] + "/"
    markdown = prefix + "REFERENCE.MD"
    _write(root, markdown, _source(markdown))
    exclusions = {
        "binary.py": (b"contains\x00", "unsupported-binary"),
        "not-utf8.py": (b"contains\xff", "unsupported-encoding"),
        "empty.py": (b"\n", "empty-source"),
        "short.py": ("x = 1\n" * 7, "below-engine-minimum-lines"),
        "output.GEN.PY": ("generated = True\n" * 8, "non-executable-declaration-or-generated-output"),
        "unknown.zzz": ("file data\n" * 8, "no-known-analyzer-format"),
    }
    for path, (body, _) in exclusions.items():
        _write(root, prefix + path, body)
    head = _commit(root, "pilot source edge cases")
    staged = {path: (".py", _source(path)) for path in PILOT_MODULES}
    staged[markdown] = (".md", _source(markdown))
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, staged=staged))
    assert result["status"] == "ok"
    assert result["scanned_files"] == 3
    inventory = _json(output / "raw/source-inventory.json")
    decisions = {entry["path"]: entry["reason"] for entry in inventory["entries"]}
    assert decisions[markdown] == "eligible"
    assert {path: decisions[prefix + path] for path in exclusions} == {
        path: reason for path, (_, reason) in exclusions.items()
    }


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_pinned_baseline_compares_new_removed_and_retained_pairs(pilot, tmp_path):
    root, base_head, output = pilot
    base_output = tmp_path / "baseline"
    first, second = PILOT_MODULES
    retained = (first, 1, second, 1)
    before = [retained, (first, 1, second, 11)]
    after = [retained, (first, 1, second, 21)]
    original = scan(root, base_output, sha=base_head, command=_fake_npx(tmp_path, pairs=before))
    assert original["status"] == "ok"
    baseline = base_output / "raw/jscpd-report.json"
    assert _digest(baseline) == original["full_report_sha256"]
    _write(root, OUTSIDE, "# tracked change outside the pilot scope\n")
    head = _commit(root, "next head")
    assert head != base_head
    result = scan(
        root, output, sha=head, command=_fake_npx(tmp_path, pairs=after),
        baseline=(baseline, base_head, original["full_report_sha256"]),
    )
    assert result["status"] == "ok"
    assert result["baseline"] == {
        "status": "compared",
        "base_sha": base_head,
        "retained_pairs": 1,
        "new_pairs": 1,
        "removed_or_changed_pairs": 1,
    }
    assert _json(output / "jscpd-advisory.json")["baseline"] == result["baseline"]


def test_complete_receipt_binds_config_policy_and_artifacts(pilot, tmp_path):
    root, head, output = pilot
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path, clones=1))
    raw = output / "raw"
    expected = {
        "schema": "agent-os-jscpd-advisory/1",
        "status": "ok",
        "tool": "jscpd",
        "version": PIN,
        "observed_version": PIN,
        "profile": "pilot",
        "sensitivity": "conservative",
        "thresholds": {"min_lines": 8, "min_tokens": 60},
        "profile_sha256": _digest(Path(scanner.__file__).with_name("jscpd-advisory-profiles.json")),
        "source_policy_sha256": _digest(source_policy.__file__),
        "head_sha": head,
        "requested_sha": head,
        "scan_status": "complete",
        "baseline": {"status": "not-requested"},
        "report_only": True,
        "merge_authority": False,
        "raw_full": True,
        "full_report_sha256": _digest(raw / "jscpd-report.json"),
        "source_inventory_sha256": _digest(raw / "source-inventory.json"),
    }
    assert {name: result[name] for name in expected} == expected
    assert _json(output / "jscpd-advisory.json") == result


def test_distinct_pair_ranking_span_hashes_and_native_count(pilot, tmp_path):
    root, _, output = pilot
    first, second = PILOT_MODULES
    sibling = PILOT_ROOTS[0] + "/sibling.py"
    _write(root, sibling, _source(sibling))
    head = _commit(root, "same-component peer")
    within = (first, 1, sibling, 11)
    cross_single = (first, 21, second, 21)
    cross_linked = (first, 1, second, 1)
    reversed_repeat = (second, 1, first, 1)
    staged = {path: (".py", _source(path)) for path in (*PILOT_MODULES, sibling)}
    result = scan(
        root, output, sha=head,
        command=_fake_npx(tmp_path, pairs=[within, cross_single, cross_linked, reversed_repeat], staged=staged),
    )
    assert result["status"] == "ok"
    assert result["native_candidate_count"] == 4
    assert result["candidate_count"] == 3
    assert result["duplicate_clone_count"] == 1
    assert result["cross_component_pairs"] == 2
    assert result["linked_span_groups"] == 2
    rows = result["candidates"]
    for row, (a, x, b, y), is_cross, group_size in zip(
        rows, (cross_linked, cross_single, within), (True, True, False), (3, 2, 3), strict=True,
    ):
        assert row["cross_component"] is is_cross
        assert row["linked_source_spans"] == group_size
        for field, path, start in (("firstFile", a, x), ("secondFile", b, y)):
            end = start + 8
            content = (root / path).read_bytes().splitlines()
            assert row[field] == {
                "name": path,
                "start": start,
                "end": end,
                "blob_sha": _git(root, "rev-parse", f"{head}:{path}"),
                "span_sha256": hashlib.sha256(b"\n".join(content[start - 1:end])).hexdigest(),
            }
    raw = _json(output / "raw/jscpd-report.json")
    assert raw["duplicates"] == rows
    assert raw["statistics"]["total"]["clones"] == 3
    assert raw["statistics"]["native_total"]["clones"] == 4


def test_inventory_accounts_for_tracked_exclusions_not_worktree_edits(pilot, tmp_path):
    root, head, output = pilot
    _write(root, PILOT_MODULES[0], "# uncommitted replacement\n")
    untracked = PILOT_ROOTS[1] + "/untracked.py"
    _write(root, untracked, _source(untracked))
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path))
    assert result["status"] == "ok"
    assert result["eligible_files"] == result["scanned_files"] == 2
    assert result["excluded_files"] == 2
    assert result["input_totals"] == {"eligible": 2, "other-profile": 2}
    receipt = _json(output / "raw/source-inventory.json")
    assert receipt["head_sha"] == head
    assert receipt["profile"] == "pilot"
    entries = {entry["path"]: entry for entry in receipt["entries"]}
    assert {path: entry["reason"] for path, entry in entries.items()} == {
        **dict.fromkeys(PILOT_MODULES, "eligible"),
        OUTSIDE: "other-profile",
        TEST_SUPPORT: "other-profile",
    }
    assert entries[PILOT_MODULES[0]]["blob"] == _git(root, "rev-parse", f"{head}:{PILOT_MODULES[0]}")
    assert entries[PILOT_MODULES[0]]["physical_lines"] == 121
    assert entries[OUTSIDE]["physical_lines"] is entries[TEST_SUPPORT]["physical_lines"] is None


def test_git_fixture_is_bounded_and_scanner_environment_is_filtered(pilot, tmp_path, monkeypatch):
    root, head, output = pilot
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent-git-directory"))
    monkeypatch.setenv("JSCPD_TEST_PARENT_ONLY", "local non-secret fixture marker")
    calls = []
    real_check_output = subprocess.check_output

    def observe(args, **kwargs):
        calls.append((args, kwargs))
        return real_check_output(args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", observe)
    assert _git(root, "branch", "--show-current") == "main"
    assert _git(root, "rev-parse", "HEAD") == head
    for _, call in calls:
        assert call["timeout"] == 15
        assert "GIT_DIR" not in call["env"]
        assert call["env"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert call["env"]["GIT_CONFIG_GLOBAL"] == os.devnull
    result = scan(root, output, sha=head, command=_fake_npx(tmp_path))
    assert result["status"] == "ok"
    assert (tmp_path / "npx-calls").read_text().splitlines() == ["version", "scan"]
