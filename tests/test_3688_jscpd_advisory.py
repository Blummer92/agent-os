"""Offline compatibility coverage for the pilot's actual native-report adapter."""
import json

from scripts.jscpd_advisory import SCOPE, scan
from tests.test_3759_advisory_evidence_guard import _run_jscpd_fixture


def test_success_and_clone_evidence(tmp_path):
    sha, path, report = _run_jscpd_fixture(tmp_path, clones=1)
    assert report["status"] == "ok" and report["scan_status"] == "complete"
    assert report["scope"] == list(SCOPE) and report["scanned_files"] == 2
    assert report["candidate_count"] == 1 and report["head_sha"] == sha
    assert json.loads(path.read_text())["candidates"]


def test_clean_report(tmp_path):
    _, _, report = _run_jscpd_fixture(tmp_path)
    assert report["candidate_count"] == 0 and report["scan_status"] == "complete"
    assert report["scanned_files"] == 2


def test_missing_native_population_never_signals_complete(tmp_path):
    _, _, report = _run_jscpd_fixture(tmp_path, missing_statistics=True)
    assert report["status"] == "scanner-error" and report["scanned_files"] == 0


def test_missing_binary_is_reported_not_fatal(tmp_path):
    report = scan(tmp_path, tmp_path / "output", sha="a"*40, command="/not-present")
    assert report["status"] == "scanner-error"


def test_nonzero_exit_is_scanner_error(tmp_path):
    _, _, report = _run_jscpd_fixture(tmp_path, fail=True)
    assert report["status"] == "scanner-error" and report["scanner_returncode"] == 9


def test_truncates_large_candidate_set(tmp_path):
    _, _, report = _run_jscpd_fixture(tmp_path, clones=105)
    assert report["truncated"] and report["candidate_count"] == 105
    assert len(report["candidates"]) == 100
