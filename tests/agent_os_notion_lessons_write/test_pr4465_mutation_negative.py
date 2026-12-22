"""Negative, adversarial, provider-free admission and reconcile assertions."""
import json
from types import SimpleNamespace

import pytest
from scripts.agent_os_notion_lessons_write import runner, lesson_approval, live, writer
from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.reconcile import reconcile
from scripts.agent_os_notion_lessons_write.sanitize_receipt import sanitize


def args_for(tmp_path, phase="execute", raw="{}"):
    event = tmp_path / "event.json"
    event.write_text(raw, encoding="utf-8")
    result = tmp_path / "result.json"
    return ["--phase", phase, "--event", str(event), "--output", str(result)], result


@pytest.mark.parametrize("raw,code", [
    ("{", "event-invalid-json"), ("[]", "event-invalid-structure"),
    ("null", "event-invalid-structure"),
])
def test_malformed_transport_is_blocked_with_stage(tmp_path, raw, code):
    args, output = args_for(tmp_path, "admit", raw)
    assert runner.main(args) == 1
    result = json.loads(output.read_text())
    assert (result["status"], result["reason_code"], result["stage"]) == (
        "blocked", code, "transport")
    assert result["write_attempts"] == 0


@pytest.mark.parametrize("point,reason,stage", [
    ("admission", "lesson-approval-missing", "admission"),
    ("current-request", "canonical-owner-request-changed", "current-request"),
])
def test_rejection_never_executes_writer(tmp_path, monkeypatch, point, reason, stage):
    req = SimpleNamespace(request_id="v57-ll-031-20261209", comment_id=42)
    def reject(*a, **kw):
        raise WriteBlocked(reason)
    monkeypatch.setattr(runner, "admit", reject if point == "admission" else lambda *a, **kw: req)
    monkeypatch.setattr(runner, "verify_current_request", reject if point == "current-request" else lambda *a, **kw: None)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: pytest.fail("unauthorized write"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    result = json.loads(output.read_text())
    assert (result["status"], result["stage"], result["reason_code"]) == (
        "blocked", stage, reason)
    assert result["write_attempts"] == 0
    verification = json.loads((tmp_path / "verification.json").read_text())
    assert verification["persisted_state_verified"] is False
    assert verification["publication_authorized"] is False


def test_timeout_during_execution_is_uncertain_and_never_retried(tmp_path, monkeypatch):
    req = SimpleNamespace(request_id="v57-ll-031-20261209", comment_id=42)
    monkeypatch.setattr(runner, "admit", lambda *a, **kw: req)
    monkeypatch.setattr(runner, "verify_current_request", lambda *a, **kw: None)
    monkeypatch.setattr(lesson_approval, "approved_lesson", lambda _: None)
    monkeypatch.setattr(live, "LiveLessonsClient", lambda _: object())
    calls = []
    def fail(*a, **kw):
        calls.append(True)
        raise TimeoutError("private-provider-secret")
    monkeypatch.setattr(writer, "execute", fail)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert calls == [True]
    result = json.loads(output.read_text())
    assert result["stage"] == "execution"
    assert result["status"] == "uncertain"
    assert result["write_attempts"] == 1
    assert "private-provider-secret" not in output.read_text()
    verification = json.loads((tmp_path / "verification.json").read_text())
    assert verification["persisted_state_verified"] is False
    assert verification["write_causality_established"] is False


def test_unauthorized_read_cannot_produce_verified_absence():
    class Forbidden:
        def query_by_lesson_id(self, *args):
            pytest.fail("unauthorized read")
    result = reconcile({"lesson_id": "LL-31", "content_fingerprint": "b" * 64},
                       Forbidden(), authorized=False)
    assert result["classification"] == "UNVERIFIED"
    assert result["read_performed"] is False
    assert result["safe_to_retry"] is False
    assert result["write_authorized"] is False
    assert result["publication_authorized"] is False
    assert result["activation_authorized"] is False


def test_unknown_reason_and_private_page_fields_never_escape(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps({
        "status": "blocked", "reason_code": "private-secret",
        "page_id": "private-secret", "write_attempts": 0,
    }), encoding="utf-8")
    result = sanitize(tmp_path, {})
    assert "private-secret" not in json.dumps(result)
    assert result["reason_code"] == "other"
    assert result["safe_to_retry"] is False
