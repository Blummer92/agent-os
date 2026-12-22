"""Positive, provider-free admission/execution stage assertions for PR4465."""
import json
import os
import stat
from pathlib import Path

import pytest
from types import SimpleNamespace
from scripts.agent_os_notion_lessons_write import runner, lesson_approval, live, writer, verify_live_write


def setup_request(monkeypatch):
    req = SimpleNamespace(request_id="v57-ll-031-20261209", comment_id=42)
    monkeypatch.setattr(runner, "admit", lambda event, **kw: req)
    monkeypatch.setattr(runner, "verify_current_request", lambda *a, **kw: None)
    return req


def args_for(tmp_path, phase):
    event = tmp_path / "event.json"
    event.write_text("{}", encoding="utf-8")
    output = tmp_path / "result.json"
    return ["--phase", phase, "--event", str(event), "--output", str(output)], output


def test_admission_stage_is_exact_and_zero_writes(tmp_path, monkeypatch):
    req = setup_request(monkeypatch)
    args, output = args_for(tmp_path, "admit")
    assert runner.main(args) == 0
    assert json.loads(output.read_text()) == {
        "request_id": req.request_id,
        "comment_id": req.comment_id,
        "status": "admitted",
        "reason_code": "explicit-bounded-owner-request",
        "stage": "admission",
        "write_attempts": 0,
        "readback_verified": False,
    }
    assert not (tmp_path / "verification.json").exists()


def test_execute_provisional_stage_and_success_pair(tmp_path, monkeypatch):
    req = setup_request(monkeypatch)
    monkeypatch.setattr(lesson_approval, "approved_lesson", lambda _: None)
    monkeypatch.setattr(live, "LiveLessonsClient", lambda _: object())
    args, output = args_for(tmp_path, "execute")
    observed = []

    def execute_stub(request, client, **kw):
        assert request is req
        provisional = json.loads(output.read_text())
        assert provisional["stage"] == "current-request"
        assert provisional["status"] == "uncertain"
        assert provisional["write_attempts"] == 1
        observed.append("called")
        return {"request_id": req.request_id, "status": "persisted",
                "write_attempts": 1, "readback_verified": True,
                "reason_code": "exact-canonical-readback-confirmed"}

    def verify_stub(candidate, client, **kw):
        assert candidate["stage"] == "execution"
        assert kw == {"expected_request_id": req.request_id,
                      "require_independent_read": True}
        return {"status": "verified-current-state",
                "reason_code": "independent-exact-canonical-state-confirmed",
                "persisted_state_verified": True, "read_performed": True}

    monkeypatch.setattr(writer, "execute", execute_stub)
    monkeypatch.setattr(verify_live_write, "verify_persisted_write", verify_stub)
    assert runner.main(args) == 0
    assert observed == ["called"]
    assert json.loads(output.read_text())["stage"] == "execution"
    # Verification record is stamped with the admitted request identity.
    assert json.loads((tmp_path / "verification.json").read_text()) == {
        "status": "verified-current-state",
        "reason_code": "independent-exact-canonical-state-confirmed",
        "persisted_state_verified": True, "read_performed": True,
        "request_id": req.request_id}


def test_atomic_receipt_replacement(tmp_path):
    path = tmp_path / "receipts" / "receipt.json"
    assert runner._save_receipt(path, {"stage": "admission"})
    assert runner._save_receipt(path, {"stage": "execution"})
    assert json.loads(path.read_text()) == {"stage": "execution"}
    assert sorted(p.name for p in path.parent.iterdir()) == ["receipt.json"]


@pytest.mark.parametrize("missing_parents", [False, True])
def test_receipt_creates_parent_directories_and_exact_canonical_json(tmp_path, missing_parents):
    path = (tmp_path / "deep" / "nested" / "receipt.json"
            if missing_parents else tmp_path / "receipt.json")
    value = {"z": "é", "a": {"later": 2, "earlier": 1}}
    assert runner._save_receipt(path, value) is True
    assert path.read_text(encoding="utf-8") == (
        json.dumps(value, sort_keys=True, indent=2) + "\n"
    )
    assert sorted(p.name for p in path.parent.iterdir()) == ["receipt.json"]


def test_receipt_unique_temp_in_same_dir_and_atomic_replace(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    value = {"stage": "execution"}
    observed = []
    original = os.replace

    def inspect_replace(source, destination):
        observed.append((Path(source), Path(destination),
                         Path(source).read_text(encoding="utf-8"),
                         stat.S_IMODE(Path(source).stat().st_mode)))
        return original(source, destination)

    monkeypatch.setattr(os, "replace", inspect_replace)
    assert runner._save_receipt(path, value) is True
    assert len(observed) == 1
    source, destination, payload, mode = observed[0]
    # Unique O_EXCL temp (never the predictable receipt.json.tmp), same
    # directory so replace is atomic, mode 0o600, exact canonical payload.
    assert source.parent == tmp_path
    assert source.name.startswith("receipt.json.")
    assert source.name.endswith(".tmp")
    assert source.name != "receipt.json.tmp"
    assert destination == path
    assert payload == json.dumps(value, sort_keys=True, indent=2) + "\n"
    assert mode == 0o600
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]


def test_receipt_fsyncs_file_then_directory(tmp_path, monkeypatch):
    # Durability contract: file fsync before replace, directory fsync after.
    path = tmp_path / "receipt.json"
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def record_fsync(fd):
        events.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode)))
        return real_fsync(fd)

    def record_replace(source, destination):
        events.append(("replace", Path(destination).name))
        return real_replace(source, destination)

    monkeypatch.setattr(os, "fsync", record_fsync)
    monkeypatch.setattr(os, "replace", record_replace)
    assert runner._save_receipt(path, {"stage": "execution"}) is True
    assert events == [("fsync", False), ("replace", "receipt.json"),
                      ("fsync", True)]


def test_receipt_io_error_fails_closed_without_success_claim(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text("previous", encoding="utf-8")

    def deny_replace(source, destination):
        raise OSError("simulated atomic replacement failure")

    monkeypatch.setattr(os, "replace", deny_replace)
    assert runner._save_receipt(path, {"stage": "execution"}) is False
    assert path.read_text(encoding="utf-8") == "previous"
    # Temp file cleaned up on failure.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]


def test_receipt_file_fsync_failure_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text("previous", encoding="utf-8")

    def deny_fsync(fd):
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", deny_fsync)
    assert runner._save_receipt(path, {"stage": "execution"}) is False
    assert path.read_text(encoding="utf-8") == "previous"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]


def test_receipt_directory_fsync_failure_reports_false(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    real_fsync = os.fsync
    calls = []

    def fail_second_fsync(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError("simulated directory fsync failure")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_second_fsync)
    assert runner._save_receipt(path, {"stage": "execution"}) is False
    assert len(calls) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]


def test_receipt_symlink_victim_never_followed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("victim", encoding="utf-8")
    # Pre-planted predictable temp symlink and a symlinked destination.
    (tmp_path / "receipt.json.tmp").symlink_to(victim)
    path = tmp_path / "receipt.json"
    path.symlink_to(victim)
    assert runner._save_receipt(path, {"stage": "execution"}) is True
    assert victim.read_text(encoding="utf-8") == "victim"
    assert not path.is_symlink()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "stage": "execution"}


@pytest.mark.parametrize("value", [
    {"stage": object()}, {"stage": {"nested": object()}},
])
def test_receipt_non_serializable_fails_closed(tmp_path, value):
    path = tmp_path / "receipt.json"
    assert runner._save_receipt(path, value) is False
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


def test_receipt_circular_value_fails_closed(tmp_path):
    value = {"stage": "execution"}
    value["self"] = value
    path = tmp_path / "receipt.json"
    assert runner._save_receipt(path, value) is False
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


def test_receipt_parent_is_file_fails_closed(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")
    assert runner._save_receipt(blocker / "receipt.json",
                                {"stage": "execution"}) is False
    assert blocker.read_text(encoding="utf-8") == "file"


def test_receipt_utf8_payload_exact_bytes(tmp_path):
    path = tmp_path / "receipt.json"
    assert runner._save_receipt(path, {"note": "café"}) is True
    assert path.read_bytes() == (
        json.dumps({"note": "café"}, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def test_receipt_cleanup_failure_still_fails_closed(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text("previous", encoding="utf-8")

    def deny_replace(source, destination):
        raise OSError("replace denied")

    def deny_unlink(target):
        raise OSError("unlink denied")

    monkeypatch.setattr(os, "replace", deny_replace)
    monkeypatch.setattr(os, "unlink", deny_unlink)
    assert runner._save_receipt(path, {"stage": "execution"}) is False
    assert path.read_text(encoding="utf-8") == "previous"
