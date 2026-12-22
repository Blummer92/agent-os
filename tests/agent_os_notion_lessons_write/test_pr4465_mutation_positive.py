"""Positive, provider-free admission/execution stage assertions for PR4465."""
import json
from pathlib import Path
from unittest.mock import patch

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
        assert kw["expected_request_id"] == req.request_id
        return {"status": "verified-current-state", "persisted_state_verified": True}

    monkeypatch.setattr(writer, "execute", execute_stub)
    monkeypatch.setattr(verify_live_write, "verify_persisted_write", verify_stub)
    assert runner.main(args) == 0
    assert observed == ["called"]
    assert json.loads(output.read_text())["stage"] == "execution"
    assert json.loads((tmp_path / "verification.json").read_text())["status"] == "verified-current-state"


def test_atomic_receipt_replacement(tmp_path):
    path = tmp_path / "receipts" / "receipt.json"
    assert runner._save_receipt(path, {"stage": "admission"})
    assert runner._save_receipt(path, {"stage": "execution"})
    assert json.loads(path.read_text()) == {"stage": "execution"}
    assert not path.with_name("receipt.json.tmp").exists()


@pytest.mark.parametrize("missing_parents", [False, True])
def test_receipt_creates_parent_directories_and_exact_canonical_json(tmp_path, missing_parents):
    path = (tmp_path / "deep" / "nested" / "receipt.json"
            if missing_parents else tmp_path / "receipt.json")
    value = {"z": "é", "a": {"later": 2, "earlier": 1}}
    assert runner._save_receipt(path, value) is True
    assert path.read_text(encoding="utf-8") == (
        json.dumps(value, sort_keys=True, indent=2) + "\\n"
    )
    assert not path.with_name(path.name + ".tmp").exists()


def test_receipt_uses_exact_temp_name_and_atomic_replace(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    value = {"stage": "execution"}
    observed = []
    original = Path.replace

    def inspect_replace(source, destination):
        observed.append((source, destination, source.read_text(encoding="utf-8")))
        assert source == path.with_name("receipt.json.tmp")
        assert destination == path
        assert not path.exists()
        return original(source, destination)

    monkeypatch.setattr(Path, "replace", inspect_replace)
    assert runner._save_receipt(path, value) is True
    assert len(observed) == 1
    assert observed[0][2] == json.dumps(value, sort_keys=True, indent=2) + "\\n"


def test_receipt_io_error_fails_closed_without_success_claim(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text("previous", encoding="utf-8")

    def deny_replace(source, destination):
        raise OSError("simulated atomic replacement failure")

    monkeypatch.setattr(Path, "replace", deny_replace)
    assert runner._save_receipt(path, {"stage": "execution"}) is False
    assert path.read_text(encoding="utf-8") == "previous"


def test_receipt_explicit_utf8_encoding(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    original = Path.write_text
    observed = []

    def capture_write(self, data, encoding=None, errors=None, newline=None):
        observed.append(encoding)
        return original(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", capture_write)
    assert runner._save_receipt(path, {"note": "é"}) is True
    assert observed == ["utf-8"]
