"""A verified token-only result is neither a line clone nor invalid evidence."""
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from scripts import advisory_evidence_guard as guard
from scripts import jscpd_advisory as scanner
from tests.test_jscpd_advisory_boundaries import _committed_sources
from tests.test_jscpd_unequal_spans import _report

ITEMS = [f"item_{i} + {i}".encode() for i in range(20)]
WRAPPED = [b"result = (", *(b"    " + x + b"," for x in ITEMS), b")"]
UNWRAPPED = [b"result = (" + b",".join(ITEMS) + b",)"]


def classify(tmp_path, left, right, *, min_tokens=60, **shape):
    stage = tmp_path / "inputs"
    report, files = _report(stage, left, right, **shape)
    matches = []
    clones, _, _, invalid = scanner._normalized(
        report, files, stage, quarantine=True, token_matches=matches, min_tokens=min_tokens,
    )
    return clones, matches, invalid


def test_wrapped_match_is_not_promoted_to_line_clone(tmp_path):
    clones, matches, invalid = classify(tmp_path, WRAPPED, UNWRAPPED)
    assert not clones and not invalid
    row, = matches
    assert row["reported_first_lines"] == len(WRAPPED)
    assert "lines" not in row
    assert row["secondFile"]["start"] == row["secondFile"]["end"] == 1
    assert row["token_count"] >= 60
    assert len(row["token_sha256"]) == 64
    assert row["firstFile"]["span_sha256"] == hashlib.sha256(b"\n".join(WRAPPED)).hexdigest()


@pytest.mark.parametrize(("case", "reason"), [
    ("unrelated", "clone-span-length-mismatch"),
    ("wrong-first-length", "clone-span-length-mismatch"),
    ("reversed", "out-of-range-clone-location"),
    ("past-eof", "out-of-range-clone-location"),
    ("too-short", "clone-span-length-mismatch"),
    ("semantic-indentation", "clone-span-length-mismatch"),
    ("non-python", "clone-span-length-mismatch"),
])
def test_invalid_or_unproven_never_becomes_token_evidence(tmp_path, case, reason):
    left, right, limits, shape = WRAPPED, UNWRAPPED, 60, {}
    if case == "unrelated":
        right = [right[0].replace(b"item_19", b"something_else")]
    elif case == "wrong-first-length":
        shape["declared"] = 1
    elif case == "reversed":
        shape["second_start"] = 2
    elif case == "past-eof":
        shape["second_end"] = 2
    elif case == "too-short":
        limits = 1000
    elif case == "semantic-indentation":
        left = [b"if enabled:", *(b"    " + row for row in WRAPPED), b"tail = 0"]
        right = [b"if enabled:", b"    " + UNWRAPPED[0], b"    tail = 0"]
    elif case == "non-python":
        shape["fmt"] = "javascript"
    clones, matches, invalid = classify(tmp_path, left, right, min_tokens=limits, **shape)
    assert not clones and not matches
    assert [row["reason"] for row in invalid] == [reason]


@pytest.mark.parametrize(("mode", "add_bad", "expected"), [
    ("mild", False, "ok"),
    ("mild", True, "scanner-error"),
    ("strict", False, "scanner-error"),
])
def test_report_lane_and_guard(tmp_path, monkeypatch, mode, add_bad, expected):
    root = tmp_path / "repo"
    pad = [b""] * 10
    left, right = WRAPPED + pad, UNWRAPPED + pad
    head = _committed_sources(root, {
        "scripts/agent_os_issue_acceptance/a.py": b"\n".join(left)+b"\n",
        "scripts/agent_os_issue_acceptance/b.py": b"\n".join(right)+b"\n",
    })
    original_run = subprocess.run

    def probe(args, *pos, **kwargs):
        if args[0] == "/fixture/jscpd":
            assert args[1:] == ["--version"]
            return subprocess.CompletedProcess(args, 0, stdout=scanner.VERSION+"\n")
        return original_run(args, *pos, **kwargs)

    def fake_scan(args, cwd):
        report, _ = _report(cwd / "oracle", left, right, second_end=1, declared=len(WRAPPED))
        dup = report["duplicates"][0]
        dup["firstFile"]["end"] = len(WRAPPED)
        if add_bad:
            bad = json.loads(json.dumps(dup))
            bad["secondFile"].update(start=2, end=1)
            report["duplicates"].append(bad)
            report["statistics"]["total"]["clones"] += 1
        dest = cwd / "native"
        dest.mkdir()
        (dest/"jscpd-report.json").write_text(json.dumps(report))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(scanner, "which", lambda _: "/fixture/jscpd")
    monkeypatch.setattr(scanner.subprocess, "run", probe)
    monkeypatch.setattr(scanner, "_run_scanner", fake_scan)
    output = tmp_path / "report"
    summary = scanner.scan(root, output, sha=head, executable="fixture-jscpd", mode=mode)
    assert summary["status"] == expected
    assert guard.classify_payload("jscpd", summary, head)[0] == expected
    assert summary["candidate_count"] == 0
    if mode == "mild":
        assert summary.get("verified_token_match_count") == 1
        raw_name = "jscpd-report.json" if expected == "ok" else "quarantined-report.json"
        raw = json.loads((output/"raw"/raw_name).read_text())
        assert raw["duplicates"] == []
        assert isinstance(raw.get("verified_token_matches"), list)
        assert len(raw["verified_token_matches"]) == 1
    else:
        assert "verified_token_match_count" not in summary
    if add_bad:
        assert summary["detail"] == "out-of-range-clone-location"
    if expected == "ok":
        assert summary["duplicate_clone_count"] == 0
        for changes in (
            {"verified_token_match_count": 2},
            {"verified_token_match_count": True},
            {"mode": "strict"},
            {"duplicate_clone_count": -1, "native_candidate_count": 0},
        ):
            forged = {**summary, **changes}
            assert guard.classify_payload("jscpd", forged, head)[0] == "invalid-evidence"


def test_token_floor_is_inclusive(tmp_path):
    expected = 4 * len(ITEMS) + 4  # assignment, parens, and four tokens per item
    clones, matches, invalid = classify(tmp_path, WRAPPED, UNWRAPPED, min_tokens=expected)
    assert not clones and not invalid
    assert [row["token_count"] for row in matches] == [expected]


def test_comments_are_still_compared(tmp_path):
    left = [*WRAPPED[:-1], WRAPPED[-1] + b"  # first"]
    right = [UNWRAPPED[0] + b"  # second"]
    clones, matches, invalid = classify(tmp_path, left, right)
    assert not clones and not matches
    assert [row["reason"] for row in invalid] == ["clone-span-length-mismatch"]


def test_token_proof_stops_at_cumulative_byte_budget(tmp_path, monkeypatch):
    cost = sum(len(b"\n".join(lines) + b"\n") for lines in (WRAPPED, UNWRAPPED))
    monkeypatch.setattr(scanner, "MAX_UNEQUAL_PROOF_BYTES", cost - 1)
    clones, matches, invalid = classify(tmp_path, WRAPPED, UNWRAPPED)
    assert not clones and not matches
    assert [row["reason"] for row in invalid] == ["clone-span-length-mismatch"]


def test_embedded_expression_counts_must_reconcile_and_need_strict_mode():
    sha = "a" * 40
    base = {
        "schema": "agent-os-jscpd-advisory/1", "tool": "jscpd", "head_sha": sha, "status": "ok", "profile": "production",
        "scan_status": "complete", "candidate_count": 0, "candidates": [], "truncated": False, "scanned_files": 2,
        "raw_full": True, "mode": "strict", "native_candidate_count": 1, "duplicate_clone_count": 0,
        "embedded_expression_match_count": 1,
    }
    assert guard.classify_payload("jscpd", base, sha)[0] == "ok"
    for changes in (
        {"mode": "mild"}, {"embedded_expression_match_count": 0}, {"embedded_expression_match_count": True},
        {"native_candidate_count": 2}, {"duplicate_clone_count": -1}, {"verified_token_match_count": 1},
    ):
        assert guard.classify_payload("jscpd", {**base, **changes}, sha)[0] == "invalid-evidence", changes
