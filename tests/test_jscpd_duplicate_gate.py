"""#4484 duplicate-code gate: real Git trees and real scans of a small stand-in engine.

The stand-in is a separate executable that finds equal line runs in the staged
files. It exercises the production runner, staging, normalizer, baseline
comparison and gate end to end; the repaired jscpd build has its own controls.
"""

import json
from pathlib import Path
import sys

import pytest

from scripts import jscpd_duplicate_gate as gate
from tests.test_jscpd_advisory import commit, git, write

ENGINE = r"""
import json, sys
from pathlib import Path
fault = {fault!r}
if sys.argv[1:] == ["--version"]:
    print("4.0.5"); raise SystemExit
if fault == "crash":
    raise SystemExit(3)
args = sys.argv[1:]
least = int(args[args.index("--min-lines") + 1])
assert args[args.index("--mode") + 1] == "strict"
files = [(p, p.read_text().split("\n")[:-1]) for p in sorted(Path(args[0]).iterdir())]
rows = []
for i, (p, a) in enumerate(files):
    for q, b in files[i:]:
        for x in range(len(a)):
            for y in range(x + 1 if p == q else 0, len(b)):
                if a[x] != b[y] or (x and y and a[x - 1] == b[y - 1]):
                    continue
                n = 0
                while x + n < len(a) and y + n < len(b) and a[x + n] == b[y + n] and (p != q or x + n < y):
                    n += 1
                if n >= least:
                    rows.append({{"format": "python", "lines": n,
                                 "firstFile": {{"name": str(p), "start": x + 1, "end": x + n}},
                                 "secondFile": {{"name": str(q), "start": y + 1, "end": y + n}}}})
if fault == "out-of-range" and rows:
    rows[0]["secondFile"]["end"] += 10000
sources = {{str(p): {{"lines": len(a), "tokens": 10 * len(a)}} for p, a in files}}
if fault == "missing-file":
    sources.pop(next(iter(sources)))
lines = sum(v["lines"] for v in sources.values())
Path("native").mkdir()
Path("native/jscpd-report.json").write_text(json.dumps({{"duplicates": rows, "statistics": {{
    "formats": {{"python": {{"sources": sources}}}},
    "total": {{"sources": len(sources), "clones": len(rows), "lines": lines, "tokens": 10 * lines,
              "duplicatedLines": 0, "duplicatedTokens": 0}}}}}}))
"""


def block(name, count=8):
    return "".join(f"{name}_{i} = compute({i}, '{name}')\n" for i in range(count))


def engine(folder, fault=None):
    path = folder / f"engine-{fault}"
    path.write_text(f"#!{sys.executable}\n" + ENGINE.format(fault=fault))
    path.chmod(0o700)
    return str(path)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "--initial-branch=main")
    write(root, "src/a/one.py", block("own_one") + block("legacy") + block("tail_one"))
    write(root, "src/b/two.py", block("own_two") + block("legacy") + block("tail_two"))
    write(root, "src/a/plain.py", block("plain"))
    commit(root, "base")
    return root


def run(root, tmp_path, base=None, fault=None, name="out"):
    head = git(root, "rev-parse", "HEAD")
    return gate.run(
        root,
        tmp_path / name,
        head=head,
        base=base or git(root, "rev-parse", "HEAD^"),
        executable=engine(tmp_path, fault),
    )


def places(rows):
    return sorted(
        tuple(sorted(row[side]["name"] for side in ("firstFile", "secondFile")))
        for row in rows
    )


def test_new_same_file_clone_fails(repo, tmp_path):
    write(repo, "src/a/plain.py", block("plain") + block("gap") + block("plain"))
    commit(repo, "copy within one file")
    result = run(repo, tmp_path)
    assert result["verdict"] == "fail" and result["retained_pairs"] == 1
    assert places(result["new_pairs"]) == [("src/a/plain.py", "src/a/plain.py")]


def test_new_cross_package_clone_fails(repo, tmp_path):
    write(repo, "src/b/copied.py", block("own_copied") + block("plain"))
    commit(repo, "copy into another package")
    result = run(repo, tmp_path)
    assert result["verdict"] == "fail"
    assert places(result["new_pairs"]) == [("src/a/plain.py", "src/b/copied.py")]


def test_third_copy_of_a_legacy_clone_fails(repo, tmp_path):
    write(repo, "src/b/third.py", block("own_third") + block("legacy"))
    commit(repo, "one more copy of known debt")
    result = run(repo, tmp_path)
    assert result["verdict"] == "fail"
    assert all("src/b/third.py" in pair for pair in places(result["new_pairs"]))


def test_unchanged_legacy_clone_passes_and_stays_visible(repo, tmp_path):
    write(repo, "src/a/fresh.py", block("fresh"))
    commit(repo, "unrelated work")
    result = run(repo, tmp_path)
    assert (result["verdict"], result["base_pairs"], result["retained_pairs"]) == (
        "pass",
        1,
        1,
    )
    assert result["base_sha"] == git(repo, "rev-parse", "HEAD^")
    for side in ("base", "head"):
        assert json.loads(
            (tmp_path / f"out/{side}/raw/jscpd-report.json").read_bytes()
        )["duplicates"]


def test_resolved_clone_passes(repo, tmp_path):
    write(repo, "src/b/two.py", block("own_two"))
    commit(repo, "remove one copy")
    result = run(repo, tmp_path)
    assert (
        result["verdict"],
        result["head_pairs"],
        result["removed_or_changed_pairs"],
    ) == ("pass", 0, 1)


def test_line_shift_is_retained(repo, tmp_path):
    write(
        repo, "src/a/one.py", block("inserted", 3) + (repo / "src/a/one.py").read_text()
    )
    commit(repo, "shift lines")
    result = run(repo, tmp_path)
    assert (result["verdict"], result["retained_pairs"], result["unmatched_pairs"]) == (
        "pass",
        1,
        0,
    )


def test_rename_and_move_are_carried_not_new(repo, tmp_path):
    git(repo, "mv", "src/b/two.py", "src/b/renamed.py")
    commit(repo, "rename")
    result = run(repo, tmp_path)
    assert result["verdict"] == "pass" and result["unmatched_pairs"] == 1
    assert places(result["carried_pairs"]) == [("src/a/one.py", "src/b/renamed.py")]


def test_rename_cannot_hide_an_added_copy(repo, tmp_path):
    git(repo, "mv", "src/b/two.py", "src/b/renamed.py")
    write(repo, "src/b/extra.py", block("own_extra") + block("legacy"))
    commit(repo, "rename and copy")
    assert run(repo, tmp_path)["verdict"] == "fail"


def test_edit_that_splits_a_legacy_clone_is_carried(repo, tmp_path):
    text = block("own_one") + block("legacy", 20)
    write(repo, "src/a/one.py", text)
    write(repo, "src/b/two.py", block("own_two") + block("legacy", 20))
    base = commit(repo, "long legacy clone")
    write(
        repo, "src/a/one.py", text.replace("legacy_10 = compute", "legacy_10 = other")
    )
    commit(repo, "edit the middle of one side")
    result = run(repo, tmp_path, base)
    assert result["verdict"] == "pass" and len(result["carried_pairs"]) == 2


def test_duplication_that_only_landed_on_the_target_branch_is_not_blamed(
    repo, tmp_path
):
    fork = git(repo, "rev-parse", "HEAD")
    write(repo, "src/b/two.py", block("own_two"))
    moved_main = commit(repo, "main removes a copy")
    git(repo, "checkout", "-q", "-b", "feature", fork)
    write(repo, "src/a/fresh.py", block("fresh"))
    commit(repo, "feature work")
    result = run(repo, tmp_path, moved_main)
    assert (result["verdict"], result["base_sha"]) == ("pass", fork)


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("crash", "scanner-error: scanner-or-install-failed"),
        ("out-of-range", "scanner-error: out-of-range-clone-location"),
        ("missing-file", "scanner-error"),
    ],
)
def test_scanner_crash_and_incomplete_scan_are_not_qualified(
    repo, tmp_path, fault, reason
):
    write(repo, "src/a/fresh.py", block("fresh"))
    commit(repo, "work")
    result = run(repo, tmp_path, fault=fault)
    assert result["verdict"] == "not-qualified" and result["reason"].startswith(reason)
    assert git(repo, "worktree", "list").count("\n") == 0


@pytest.fixture
def evidence(repo, tmp_path):
    """Qualified evidence for both sides, for tampering tests."""
    base = git(repo, "rev-parse", "HEAD")
    write(repo, "src/a/fresh.py", block("fresh"))
    head = commit(repo, "work")
    base_root = tmp_path / "base-tree"
    git(repo, "worktree", "add", "-q", "--detach", str(base_root), base)
    sides = {}
    for name, root, sha in (("base", base_root, base), ("head", repo, head)):
        gate.advisory.scan(
            root,
            tmp_path / name,
            sha=sha,
            profile="production",
            sensitivity="balanced",
            executable=engine(tmp_path),
            mode="strict",
        )
        sides[name] = (root, tmp_path / name, sha)
    assert gate.compare(*sides["head"], *sides["base"])["verdict"] == "pass"
    return sides


def refuse(sides, match):
    with pytest.raises(gate.NotQualified, match=match):
        gate.compare(*sides["head"], *sides["base"])


def test_base_mismatch_is_not_qualified(evidence):
    root, directory, _ = evidence["base"]
    evidence["base"] = (root, directory, "0" * 40)
    refuse(evidence, "stale-sha")


@pytest.mark.parametrize(
    "change,match",
    [
        (
            {"thresholds": {"min_lines": 50, "min_tokens": 400}},
            "evidence-policy-mismatch",
        ),
        ({"mode": "mild"}, "evidence-policy-mismatch"),
        ({"profile": "pilot"}, "evidence-policy-mismatch"),
    ],
)
def test_relaxed_policy_is_not_qualified(evidence, change, match):
    receipt = evidence["head"][1] / "jscpd-advisory.json"
    receipt.write_text(json.dumps({**json.loads(receipt.read_text()), **change}))
    refuse(evidence, match)


@pytest.mark.parametrize("key", ["profile_sha256", "source_policy_sha256"])
def test_sides_scanned_under_different_policy_are_not_qualified(evidence, key):
    directory = evidence["base"][1]
    report = directory / "raw/jscpd-report.json"
    report.write_text(json.dumps({**json.loads(report.read_text()), key: "0" * 64}))
    receipt = directory / "jscpd-advisory.json"
    digest = gate.hashlib.sha256(report.read_bytes()).hexdigest()
    receipt.write_text(
        json.dumps({**json.loads(receipt.read_text()), "full_report_sha256": digest})
    )
    refuse(evidence, "baseline-incompatible")


@pytest.mark.parametrize("side", ["base", "head"])
@pytest.mark.parametrize(
    "name,body,match",
    [
        ("jscpd-advisory.json", None, "artifact-missing"),
        ("jscpd-advisory.json", "{", "invalid-evidence"),
        ("raw/jscpd-report.json", None, "evidence-unreadable"),
        ("raw/jscpd-report.json", "[]", "evidence-unreadable"),
        ("raw/jscpd-report.json", "{}", "evidence-policy-mismatch"),
    ],
)
def test_missing_or_malformed_artifact_is_not_qualified(
    evidence, side, name, body, match
):
    path = evidence[side][1] / name
    path.unlink() if body is None else path.write_text(body)
    refuse(evidence, match)


def test_edited_report_with_a_stale_digest_is_not_qualified(evidence):
    path = evidence["head"][1] / "raw/jscpd-report.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "duplicates": []}))
    refuse(evidence, "evidence-digest-or-identity-mismatch")


def test_wrong_or_dirty_checkout_and_unknown_base_are_not_qualified(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD")
    tool = engine(tmp_path)

    def reason(name, **changes):
        call = {"head": head, "base": head, "executable": tool, **changes}
        result = gate.run(repo, tmp_path / name, **call)
        assert result["verdict"] == "not-qualified"
        return result["reason"]

    assert reason("a", head="0" * 40) == "checkout-is-not-the-exact-head"
    assert reason("b", base="0" * 40) == "git-rev-parse-failed"
    assert (
        reason("c") == "git-rev-parse-failed"
    )  # a root commit has no parent to compare with
    write(repo, "src/a/plain.py", "changed = 1\n")
    assert reason("d") == "checkout-is-not-clean"


def test_cli_exit_codes_and_evidence_on_every_outcome(
    repo, tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def call(name, fault=None):
        code = gate.main(
            [
                "--root",
                str(repo),
                "--head",
                git(repo, "rev-parse", "HEAD"),
                "--base",
                git(repo, "rev-parse", "HEAD^"),
                "--executable",
                engine(tmp_path, fault),
                "--output",
                str(tmp_path / name),
            ]
        )
        return (
            code,
            json.loads((tmp_path / name / "duplicate-delta.json").read_bytes())[
                "verdict"
            ],
        )

    write(repo, "src/a/fresh.py", block("fresh"))
    commit(repo, "work")
    assert call("ok") == (0, "pass")
    assert call("bad", "crash") == (2, "not-qualified")
    write(repo, "src/b/copied.py", block("own_copied") + block("fresh"))
    commit(repo, "copy")
    capsys.readouterr()
    assert call("dup") == (1, "fail")
    assert (
        "::error::New production duplication: src/a/fresh.py:1-8 duplicates src/b/copied.py:9-16"
        in capsys.readouterr().out
    )
    assert call("dup-again") == (1, "fail")
    assert (
        gate.main(
            [
                "--root",
                str(repo),
                "--head",
                git(repo, "rev-parse", "HEAD"),
                "--base",
                "main",
                "--executable",
                "unused",
                "--output",
                str(tmp_path / "ok"),
            ]
        )
        == 2
    )  # stale output is never reused


def test_policy_edits_are_reported(repo, tmp_path):
    write(repo, "scripts/jscpd-advisory-profiles.json", "{}\n")
    commit(repo, "touch policy")
    result = run(repo, tmp_path)
    assert result["policy_changed_paths"] == ["scripts/jscpd-advisory-profiles.json"]
    assert "edits the gate's own policy" in gate.summary(result)


def test_pinned_thresholds_match_the_shared_profile():
    profiles = json.loads(Path(gate.advisory.PROFILES).read_text())["thresholds"]
    assert gate.THRESHOLDS == {
        name: profiles[name] for name in ("balanced", "sensitive")
    }
    assert gate.THRESHOLDS["balanced"] == {"min_lines": 5, "min_tokens": 40}
