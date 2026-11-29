"""The same advisory payload must not change validity at a read boundary."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from scripts.advisory_evidence_guard import classify
from scripts.agent_os_ci_evidence_collector import classify_advisory_artifact
from scripts.agent_os_ci_evidence_health import validate_advisory_report_file

HEAD = "a" * 40


def archive(name, data):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as zf:
        zf.writestr(name, json.dumps(data))
    return buffer.getvalue()


@pytest.mark.parametrize(("stream", "tool"), [("pyan", "pyan3"), ("jscpd", "jscpd")])
@pytest.mark.parametrize(
    ("change", "guard_state", "verdict"),
    [
        ({"omit_completeness": True}, "invalid-evidence", "REJECT_SCHEMA"),
        pytest.param(
            {"profile": "production"},
            "invalid-evidence", "REJECT_SCHEMA", id="profile-without-completeness",
        ),
        pytest.param(
            {"scan_status": "complete", "analysis_completeness": "complete-scoped-input"},
            "ok-zero-findings", "EVIDENCE_VALID", id="explicit-complete-analysis",
        ),
        pytest.param(
            {"scan_status": "incomplete", "analysis_completeness": "unobserved-or-incomplete"},
            "invalid-evidence", "REJECT_SCHEMA", id="explicit-incomplete-analysis",
        ),
        pytest.param(
            {"scan_status": None, "analysis_completeness": None},
            "invalid-evidence", "REJECT_SCHEMA", id="explicit-invalid-completeness",
        ),
        ({"candidate_count": 2, "candidates": [{"id": "a"}, {"id": "b"}]}, "ok", "EVIDENCE_VALID"),
        ({"tool": "other"}, "invalid-evidence", "REJECT_SCHEMA"),
        ({"candidate_count": 1}, "invalid-evidence", "REJECT_SCHEMA"),
        ({"candidates": None}, "invalid-evidence", "REJECT_SCHEMA"),
        ({"head_sha": "b" * 40}, "stale-sha", "REJECT_WRONG_HEAD"),
        ({"status": "scanner-error"}, "scanner-error", "REJECT_SCANNER_ERROR"),
        ({"status": "unknown"}, "invalid-evidence", "REJECT_SCHEMA"),
    ],
)
def test_report_identity_and_findings_agree_at_every_boundary(tmp_path, stream, tool, change, guard_state, verdict):
    report = {
        "schema": f"agent-os-{tool}-advisory/1",
        "tool": tool,
        "status": "ok",
        "head_sha": HEAD,
        "candidate_count": 0,
        "candidates": [],
        "profile": "production",
        "scanned_files" if tool == "jscpd" else "parsed_files": 1,
    } | change
    if tool == "jscpd" and report["candidates"] == [{"id": "a"}, {"id": "b"}]:
        report["candidates"] = [{"lines": 8}, {"lines": 9}]
    marker = "scan_status" if tool == "jscpd" else "analysis_completeness"
    report.setdefault(marker, "complete" if tool == "jscpd" else "complete-scoped-input")
    if report.pop("omit_completeness", False) or change == {"profile": "production"}:
        report.pop(marker, None)
    report.pop("analysis_completeness" if tool == "jscpd" else "scan_status", None)
    name = f"{tool}-advisory.json"
    path = tmp_path / name
    path.write_text(json.dumps(report), encoding="utf-8")
    assert classify(tool, path, HEAD)[0] == guard_state
    assert validate_advisory_report_file(path, tool=tool, expected_head=HEAD) == verdict
    data = archive(name, report)
    result = classify_advisory_artifact(
        stream=stream,
        artifact={"name": f"{tool}-advisory-42-attempt-2", "expired": False,
                  "digest": "sha256:" + sha256(data).hexdigest()},
        zip_bytes=data,
        expected_head=HEAD,
        job={"status": "completed", "conclusion": "success", "run_attempt": 2},
        source_run_id=100,
        source_attempt=2,
    )
    assert result["classification"] == verdict
    assert result["job_binding"] == "BY_NAME_DESIGN"


@pytest.mark.parametrize(
    ("receipt_tool", "filename", "expected"),
    [
        ("jscpd", "jscpd-health.json", "REJECT_SCANNER_ERROR"),
        ("pyan3", "jscpd-health.json", None),
        ("jscpd", "pyan3-health.json", None),
        (None, "jscpd-health.json", None),
    ],
)
def test_health_stream_is_not_inferred_from_the_outer_artifact(receipt_tool, filename, expected):
    from scripts.agent_os_ci_evidence_collector import health_classification_from_zip

    data = archive(filename, {
        "schema": "agent-os-ci-evidence-health/1",
        "stream": receipt_tool,
        "run_id": 100,
        "run_attempt": 2,
        "head_sha": HEAD,
        "classification": "EVIDENCE_VALID",
        "generate_outcome": "failure",
    })
    assert health_classification_from_zip(
        data, source_run_id=100, source_attempt=2, expected_head=HEAD, expected_tool="jscpd",
    ) == expected


def test_zip_member_report_matches_on_disk_size_bound(tmp_path, monkeypatch):
    from scripts import advisory_evidence_guard as guard
    from scripts import agent_os_ci_evidence_collector as collector

    report = {
        "schema": "agent-os-jscpd-advisory/1",
        "tool": "jscpd",
        "status": "ok",
        "head_sha": HEAD,
        "candidate_count": 0,
        "candidates": [],
        "notes": "large synthetic report",
    }
    name = "jscpd-advisory.json"
    path = tmp_path / name
    path.write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(guard, "MAX_EVIDENCE_BYTES", 80)
    monkeypatch.setattr(collector, "MAX_EVIDENCE_BYTES", 80)
    assert validate_advisory_report_file(path, tool="jscpd", expected_head=HEAD) == "REJECT_SCHEMA"
    result = classify_advisory_artifact(
        stream="jscpd",
        artifact={"name": "jscpd-advisory-42-attempt-2"},
        zip_bytes=archive(name, report),
        expected_head=HEAD,
        job={"status": "completed", "conclusion": "success", "run_attempt": 2},
        source_run_id=100,
        source_attempt=2,
    )
    assert result["classification"] == "REJECT_SCHEMA"
