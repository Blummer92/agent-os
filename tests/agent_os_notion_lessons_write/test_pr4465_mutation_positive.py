"""Positive, provider-free admission/execution stage assertions for PR4465."""
import json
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
