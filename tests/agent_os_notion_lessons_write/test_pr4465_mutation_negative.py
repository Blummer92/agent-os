"""Negative, adversarial, provider-free admission and reconcile assertions.

Includes the adopted QA proposed runner.main regression tests (lanes
runner-main-a/b, 36 cases) adapted to the B-2/B-5 behavior: verification
records carry read_performed/persisted_state_verified and are stamped with
the admitted request_id; unchanged success requires an independent
reused-state read. Collaborators are monkeypatched; main() itself is
invoked in every runner test. Exact-dict receipt assertions throughout.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.agent_os_notion_lessons_write import (
    lesson_approval, live, runner, verify_live_write, writer)
from scripts.agent_os_notion_lessons_write.admission import (
    MAX_EVENT_BYTES, WriteBlocked)
from scripts.agent_os_notion_lessons_write.reconcile import reconcile
from scripts.agent_os_notion_lessons_write.sanitize_receipt import sanitize

REQ = SimpleNamespace(request_id="v57-ll-031-20261209", comment_id=42)
PROVISIONAL = {"request_id": REQ.request_id, "status": "uncertain",
               "reason_code": "execution-incomplete", "comment_id": 42,
               "write_attempts": 1, "readback_verified": False,
               "stage": "current-request"}
ENV = {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_REF": "refs/heads/main",
       "GITHUB_WORKFLOW_REF": "wf-ref", "GITHUB_RUN_ATTEMPT": "1",
       "GITHUB_TOKEN": "fake-token", "GITHUB_SHA": "fake-sha"}


def args_for(tmp_path, phase="execute", raw="{}"):
    event = tmp_path / "event.json"
    if isinstance(raw, bytes):
        event.write_bytes(raw)
    else:
        event.write_text(raw, encoding="utf-8")
    result = tmp_path / "result.json"
    return ["--phase", phase, "--event", str(event), "--output", str(result)], result


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def setup_env(monkeypatch, present=True):
    for key, value in ENV.items():
        if present:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)


def recording_admit(calls):
    def admit(event, **kw):
        calls.append((event, kw))
        return REQ
    return admit


def admit_ok(monkeypatch):
    monkeypatch.setattr(runner, "admit", lambda *a, **kw: REQ)
    monkeypatch.setattr(runner, "verify_current_request", lambda *a, **kw: None)
    monkeypatch.setattr(lesson_approval, "approved_lesson", lambda _: None)
    monkeypatch.setattr(live, "LiveLessonsClient", lambda rid: ("client", rid))


def candidate(status="persisted", request_id=REQ.request_id, **extra):
    record = {"request_id": request_id, "status": status,
              "reason_code": ("exact-canonical-readback-confirmed"
                              if status == "persisted"
                              else "identical-canonical-content"),
              "write_attempts": 1 if status == "persisted" else 0,
              "readback_verified": True, "comment_id": 42}
    record.update(extra)
    return record


def verification(status, **extra):
    record = {
        "status": status,
        "reason_code": {
            "verified-current-state":
                "independent-exact-canonical-state-confirmed",
            "no-new-write": "independent-reused-state-confirmed",
            "unverified": "independent-content-mismatch",
        }[status],
        "persisted_state_verified": status == "verified-current-state",
        "read_performed": True,
    }
    record.update(extra)
    return record


def stamped(record, request_id=REQ.request_id):
    return {**record, "request_id": request_id}


# --- Existing negative assertions, strengthened to exact dicts ---

@pytest.mark.parametrize("raw,code", [
    ("{", "event-invalid-json"), ("[]", "event-invalid-structure"),
    ("null", "event-invalid-structure"),
])
def test_malformed_transport_is_blocked_with_stage(tmp_path, raw, code):
    args, output = args_for(tmp_path, "admit", raw)
    assert runner.main(args) == 1
    assert load(output) == {
        "request_id": None, "status": "blocked", "reason_code": code,
        "write_attempts": 0, "readback_verified": False, "stage": "transport"}
    assert not (tmp_path / "verification.json").exists()


@pytest.mark.parametrize("point,reason,stage", [
    ("admission", "lesson-approval-missing", "admission"),
    ("current-request", "canonical-owner-request-changed", "current-request"),
])
def test_rejection_never_executes_writer(tmp_path, monkeypatch, point, reason, stage):
    def reject(*a, **kw):
        raise WriteBlocked(reason)
    monkeypatch.setattr(runner, "admit", reject if point == "admission" else lambda *a, **kw: REQ)
    monkeypatch.setattr(runner, "verify_current_request", reject if point == "current-request" else lambda *a, **kw: None)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: pytest.fail("unauthorized write"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {
        "request_id": REQ.request_id if point == "current-request" else None,
        "status": "blocked", "reason_code": reason, "write_attempts": 0,
        "readback_verified": False, "stage": stage}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"),
        REQ.request_id if point == "current-request" else None)


def test_timeout_during_execution_is_uncertain_and_never_retried(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    calls = []
    def fail(*a, **kw):
        calls.append(True)
        raise TimeoutError("private-provider-secret")
    monkeypatch.setattr(writer, "execute", fail)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert calls == [True]
    assert load(output) == {**PROVISIONAL,
                            "reason_code": "bounded-request-unavailable",
                            "stage": "execution"}
    assert "private-provider-secret" not in output.read_text()
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"))


def test_unauthorized_read_cannot_produce_verified_absence():
    class Forbidden:
        def query_by_lesson_id(self, *args):
            pytest.fail("unauthorized read")
    result = reconcile({"lesson_id": "LL-31", "content_fingerprint": "b" * 64},
                       Forbidden(), authorized=False)
    assert result == {
        "classification": "UNVERIFIED",
        "reason_code": "reconciliation-not-authorized", "lesson_id": "LL-31",
        "match_count": None, "read_performed": False,
        "write_authorized": False, "publication_authorized": False,
        "activation_authorized": False, "safe_to_retry": False}


def test_unknown_reason_and_private_page_fields_never_escape(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps({
        "status": "blocked", "reason_code": "private-secret",
        "page_id": "private-secret", "write_attempts": 0,
    }), encoding="utf-8")
    result = sanitize(tmp_path, {})
    assert "private-secret" not in json.dumps(result)
    assert result["reason_code"] == "other"
    assert result["safe_to_retry"] is False


@pytest.mark.parametrize("reason", [
    "writer-did-not-confirm-persistence",
    "writer-request-binding-mismatch",
    "independent-verifier-unavailable",
])
def test_unverified_receipt_exact_fail_closed_contract(reason):
    assert runner._unverified(reason) == {
        "status": "unverified",
        "reason_code": reason,
        "independent_readback_verified": False,
        "persisted_state_verified": False,
        "write_causality_established": False,
        "read_performed": False,
        "verification_write_performed": False,
        "publication_authorized": False,
        "activation_authorized": False,
    }


def test_execution_refusal_has_exact_verification_receipt(tmp_path, monkeypatch):
    def reject(*args, **kwargs):
        raise WriteBlocked("lesson-approval-missing")
    monkeypatch.setattr(runner, "admit", reject)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"), None)
    assert load(output) == {
        "request_id": None, "status": "blocked",
        "reason_code": "lesson-approval-missing", "write_attempts": 0,
        "readback_verified": False, "stage": "admission"}


# --- Adopted lane A: CLI, byte bound, context, protected draft ---

def test_cli_invalid_phase_and_missing_required(tmp_path, capsys):
    args, _ = args_for(tmp_path)
    with pytest.raises(SystemExit) as exc:
        runner.main(["--phase", "bogus"] + args[2:])
    assert exc.value.code == 2
    for bad in (args[2:], args[:2] + args[4:], args[:4]):
        with pytest.raises(SystemExit) as exc:
            runner.main(bad)
        assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        runner.main(["--help"])
    assert exc.value.code == 0
    assert "Secret-free admission" in capsys.readouterr().out


def test_blocked_receipt_exact(tmp_path, monkeypatch):
    setup_env(monkeypatch)
    monkeypatch.setattr(runner, "admit",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            WriteBlocked("lesson-approval-missing")))
    args, out = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(out) == {
        "request_id": None, "status": "blocked",
        "reason_code": "lesson-approval-missing", "write_attempts": 0,
        "readback_verified": False, "stage": "admission"}


def test_event_exactly_max_bytes_admitted(tmp_path, monkeypatch):
    setup_env(monkeypatch)
    calls = []
    monkeypatch.setattr(runner, "admit", recording_admit(calls))
    raw = b"{}" + b" " * (MAX_EVENT_BYTES - 2)
    assert len(raw) == MAX_EVENT_BYTES
    args, out = args_for(tmp_path, "admit", raw)
    assert runner.main(args) == 0
    assert load(out)["status"] == "admitted"


def test_event_over_max_and_invalid_encoding(tmp_path, monkeypatch):
    setup_env(monkeypatch)
    monkeypatch.setattr(runner, "admit", recording_admit([]))
    raw = b"{}" + b" " * (MAX_EVENT_BYTES - 1)  # MAX+1, valid if truncated
    args, out = args_for(tmp_path, "admit", raw)
    assert runner.main(args) == 1
    assert load(out) == {
        "request_id": None, "status": "blocked",
        "reason_code": "event-byte-bound-exceeded", "write_attempts": 0,
        "readback_verified": False, "stage": "transport"}
    args, out = args_for(tmp_path, "admit", b"\xff")
    assert runner.main(args) == 1
    assert load(out) == {
        "request_id": None, "status": "blocked",
        "reason_code": "event-invalid-encoding", "write_attempts": 0,
        "readback_verified": False, "stage": "transport"}


def test_event_read_is_bounded(tmp_path, monkeypatch):
    # Resource-bound contract test (implementation-shape by design, flagged
    # by QA): read(None)/read(MAX+2) are output-identical on regular files;
    # the bound is what prevents an unbounded event read. Only the read
    # size/mode are asserted, not internal structure beyond that contract.
    setup_env(monkeypatch)
    monkeypatch.setattr(runner, "admit", recording_admit([]))
    reads = []
    real_open = Path.open

    class Reader:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            reads.append(n)
            return b"{}"

    def fake_open(self, mode="r", *a, **kw):
        return Reader() if mode == "rb" else real_open(self, mode, *a, **kw)

    monkeypatch.setattr(Path, "open", fake_open)
    args, _ = args_for(tmp_path, "admit")
    assert runner.main(args) == 0
    assert reads == [MAX_EVENT_BYTES + 1]


@pytest.mark.parametrize("present,expected", [
    (True, {"event_name": "issue_comment", "ref": "refs/heads/main",
            "workflow_ref": "wf-ref", "run_attempt": "1"}),
    (False, {"event_name": "", "ref": "", "workflow_ref": "",
             "run_attempt": ""}),
])
def test_admit_call_context_and_success_receipt(tmp_path, monkeypatch,
                                                present, expected):
    setup_env(monkeypatch, present)
    calls = []
    monkeypatch.setattr(runner, "admit", recording_admit(calls))
    args, out = args_for(tmp_path, "admit", b'{"k": 1}')
    assert runner.main(args) == 0
    assert calls == [({"k": 1}, expected)]
    assert load(out) == {
        "request_id": REQ.request_id, "status": "admitted",
        "reason_code": "explicit-bounded-owner-request", "comment_id": 42,
        "write_attempts": 0, "readback_verified": False, "stage": "admission"}
    assert not (tmp_path / "verification.json").exists()


def _execute_setup(tmp_path, monkeypatch, draft, present=True):
    setup_env(monkeypatch, present)
    rec = {"admit": [], "verify_req": [], "approved": [], "live": [],
           "protected": [], "execute": [], "verify_write": [],
           "provisional": []}
    monkeypatch.setattr(runner, "admit", recording_admit(rec["admit"]))

    def verify_req(event, request, context=None):
        rec["verify_req"].append((event, request, context))
    monkeypatch.setattr(runner, "verify_current_request", verify_req)

    def approved(request_id):
        rec["approved"].append(request_id)
        return draft
    monkeypatch.setattr(lesson_approval, "approved_lesson", approved)

    class Live:
        def __init__(self, request_id):
            rec["live"].append(request_id)
    monkeypatch.setattr(live, "LiveLessonsClient", Live)

    class Protected:
        def __init__(self, *a, **kw):
            rec["protected"].append((a, kw))
    monkeypatch.setattr(live, "ProtectedNovelLessonsClient", Protected)

    args, out = args_for(tmp_path, "execute", b'{"k": 1}')

    def execute(request, client, **kw):
        rec["execute"].append((request, type(client).__name__, sorted(kw)))
        if "recheck_approval" in kw:
            rec["recheck_result"] = kw["recheck_approval"]()
            rec["approved_draft_kw"] = kw.get("approved_draft")
        rec["provisional"].append(load(out))
        return {"status": "persisted", "request_id": REQ.request_id,
                "reason_code": "exact-canonical-readback-confirmed",
                "write_attempts": 1, "readback_verified": True,
                "comment_id": 42}
    monkeypatch.setattr(writer, "execute", execute)

    def verify_write(result, live_client, **kw):
        live_client(kw["expected_request_id"])
        rec["verify_write"].append((result, kw))
        return verification("verified-current-state")
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        verify_write)
    return args, out, rec


def test_execute_persisted_unprotected_exact(tmp_path, monkeypatch):
    args, out, rec = _execute_setup(tmp_path, monkeypatch, draft=None)
    assert runner.main(args) == 0
    assert rec["verify_req"] == [({"k": 1}, REQ, {
        "event_name": "issue_comment", "ref": "refs/heads/main",
        "workflow_ref": "wf-ref", "run_attempt": "1"})]
    assert rec["approved"] == [REQ.request_id]
    assert rec["live"] == [REQ.request_id, REQ.request_id]  # writer+verifier
    assert rec["execute"] == [(REQ, "Live", [])]
    assert rec["provisional"] == [PROVISIONAL]
    assert rec["verify_write"][0][1] == {
        "expected_request_id": REQ.request_id,
        "require_independent_read": True}
    assert load(tmp_path / "verification.json") == stamped(
        verification("verified-current-state"))


@pytest.mark.parametrize("present,token,sha", [
    (True, "fake-token", "fake-sha"), (False, "", "")])
def test_execute_persisted_protected_exact(tmp_path, monkeypatch,
                                           present, token, sha):
    draft = {"lesson_id": "LL-999", "title": "t"}
    args, out, rec = _execute_setup(tmp_path, monkeypatch, draft, present)
    assert runner.main(args) == 0
    assert rec["protected"] == [((REQ.request_id, draft),
                                  {"reservation_token": token,
                                   "reservation_sha": sha})]
    assert rec["execute"] == [(REQ, "Protected",
                               ["approved_draft", "recheck_approval"])]
    assert rec["approved_draft_kw"] == draft
    assert rec["recheck_result"] == draft
    assert rec["approved"] == [REQ.request_id, REQ.request_id]
    assert rec["provisional"] == [PROVISIONAL]
    assert rec["verify_write"][0][1] == {
        "expected_request_id": REQ.request_id,
        "require_independent_read": True, "approved_draft": draft}


# --- Adopted lane B: success/mismatch pairs, binding, save failures ---

def test_execute_persisted_verified_exact(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    seen = {}
    def execute(request, client, **approval):
        seen["execute_args"] = (request, client, approval)
        seen["provisional"] = load(tmp_path / "result.json")
        return candidate("persisted", page_id="page-1", lesson_id="LL-31",
                         revision="2026-12-21T00:00:00.000Z")
    monkeypatch.setattr(writer, "execute", execute)
    def verify(result, factory, **kw):
        seen["verify_args"] = (result, kw)
        seen["factory_client"] = factory(kw["expected_request_id"])
        return verification("verified-current-state")
    monkeypatch.setattr(verify_live_write, "verify_persisted_write", verify)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 0
    assert seen["execute_args"] == (REQ, ("client", REQ.request_id), {})
    assert seen["provisional"] == PROVISIONAL
    expected_candidate = candidate(
        "persisted", page_id="page-1", lesson_id="LL-31",
        revision="2026-12-21T00:00:00.000Z")
    assert seen["verify_args"][0] == {**expected_candidate, "stage": "execution"}
    assert seen["verify_args"][1] == {
        "expected_request_id": REQ.request_id,
        "require_independent_read": True}
    assert seen["factory_client"] == ("client", REQ.request_id)
    # Extra candidate fields pass through untouched.
    assert load(output) == {**expected_candidate, "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(
        verification("verified-current-state"))


def test_execute_unchanged_independent_read_exact(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    seen = {}
    monkeypatch.setattr(writer, "execute",
                        lambda *a, **kw: candidate("unchanged"))
    def verify(result, factory, **kw):
        seen["kw"] = kw
        return verification("no-new-write")
    monkeypatch.setattr(verify_live_write, "verify_persisted_write", verify)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 0
    assert seen["kw"] == {"expected_request_id": REQ.request_id,
                          "require_independent_read": True}
    assert load(output) == {**candidate("unchanged"), "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(
        verification("no-new-write"))


@pytest.mark.parametrize("cand,verif", [
    (candidate("persisted"), verification(
        "verified-current-state",
        reason_code="independent-active-readback-and-cases-confirmed")),
    (candidate("unchanged", reason_code="direct-duplicate-reused"),
     verification("no-new-write")),
])
def test_execute_success_reason_variants_exit_0(tmp_path, monkeypatch,
                                                cand, verif):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: cand)
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: verif)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 0
    assert load(tmp_path / "verification.json") == stamped(verif)


@pytest.mark.parametrize("status,vstatus", [
    ("persisted", "unverified"), ("persisted", "no-new-write"),
    ("unchanged", "verified-current-state"), ("unchanged", "unverified"),
])
def test_execute_mismatched_success_pair_exits_1(tmp_path, monkeypatch, status, vstatus):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate(status))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: verification(vstatus))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {**candidate(status), "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(verification(vstatus))


@pytest.mark.parametrize("status,record", [
    ("persisted", verification("verified-current-state",
                               persisted_state_verified=False)),
    ("persisted", verification("verified-current-state",
                               read_performed=False)),
    ("unchanged", verification("no-new-write", read_performed=False)),
    ("unchanged", verification(
        "no-new-write", reason_code="writer-confirmed-unchanged",
        read_performed=False)),
    ("unchanged", verification(
        "no-new-write", reason_code="writer-confirmed-unchanged")),
])
def test_exit_zero_requires_independent_evidence(tmp_path, monkeypatch,
                                                 status, record):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate(status))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: record)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(tmp_path / "verification.json") == stamped(record)


@pytest.mark.parametrize("status", ["persisted", "unchanged"])
def test_binding_mismatch_never_calls_verifier(tmp_path, monkeypatch, status):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute",
                        lambda *a, **kw: candidate(status, "v57-ll-999-20261209"))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: pytest.fail("verifier called on mismatch"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-request-binding-mismatch"))


def test_blocked_candidate_never_calls_verifier(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("blocked"))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: pytest.fail("verifier called for blocked"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"))


def test_verifier_exception_is_unverified_exact(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("persisted"))
    def verify(*a, **kw):
        raise RuntimeError("verifier down")
    monkeypatch.setattr(verify_live_write, "verify_persisted_write", verify)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("independent-verifier-unavailable"))


# --- B-5: malformed candidate / verifier shapes never crash ---

@pytest.mark.parametrize("bad_candidate", [
    ["not", "a", "dict"], "persisted", None, 42,
    {**candidate(), "status": "bogus"},
    {**candidate(), "status": ["persisted"]},
    {**candidate(), "status": None},
    {key: value for key, value in candidate().items() if key != "status"},
    {**candidate(), "request_id": 42},
    {**candidate(), "request_id": None},
    {**candidate(), "reason_code": 42},
    {**candidate(), "reason_code": None},
    {**candidate(), "write_attempts": True},
    {**candidate(), "write_attempts": "1"},
    {**candidate(), "readback_verified": 1},
    {**candidate(), "readback_verified": "yes"},
])
def test_invalid_candidate_shape_is_uncertain_exact(tmp_path, monkeypatch,
                                                    bad_candidate):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: bad_candidate)
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: pytest.fail("verifier called"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {**PROVISIONAL,
                            "reason_code": "execution-incomplete",
                            "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"))


@pytest.mark.parametrize("bad_verification", [
    ["not", "a", "dict"], "verified-current-state", None,
    {**verification("verified-current-state"), "status": "bogus"},
    {**verification("verified-current-state"), "status": ["verified"]},
    {**verification("verified-current-state"), "reason_code": 42},
    {**verification("verified-current-state"),
     "persisted_state_verified": "yes"},
    {**verification("verified-current-state"), "read_performed": "yes"},
    {key: value for key, value in
     verification("verified-current-state").items()
     if key != "read_performed"},
])
def test_invalid_verification_shape_is_unverified_exact(
        tmp_path, monkeypatch, bad_verification):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("persisted"))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: bad_verification)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {**candidate("persisted"), "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("independent-verifier-unavailable"))


def test_verifier_supplied_request_id_is_overwritten(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("persisted"))
    monkeypatch.setattr(
        verify_live_write, "verify_persisted_write",
        lambda *a, **kw: verification(
            "verified-current-state", request_id="forged-request-id-1"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 0
    assert load(tmp_path / "verification.json")["request_id"] == REQ.request_id


def test_independent_read_unchanged_partial_update_without_source_link():
    # Review M-4: a partial update that never touched Source Link must not
    # fail the forced independent read on unrelated source metadata. The
    # page has no Source Link property at all; only reviewed fields compare.
    draft = {"Lesson Learned": "Partial lesson", "Guardrail": "Keep it bounded"}
    page_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    source_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    text = lambda value: [{"type": "text", "plain_text": value,
                           "text": {"content": value, "link": None}}]
    page = {"id": page_id, "archived": False, "in_trash": False,
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "last_edited_time": "2026-12-21T00:00:00.000Z",
            "properties": {
                "Lesson Learned": {"type": "title",
                                   "title": text("Partial lesson")},
                "Guardrail": {"type": "rich_text",
                              "rich_text": text("Keep it bounded")},
                "Lesson ID": {"type": "unique_id",
                              "unique_id": {"prefix": "LL", "number": 93}}}}
    class Client:
        def verify_binding(self):
            return source_id
        def get_page(self, requested):
            assert requested == page_id
            return page
    receipt = {"status": "unchanged", "request_id": REQ.request_id,
               "reason_code": "identical-canonical-content",
               "write_attempts": 0, "readback_verified": True,
               "page_id": page_id, "lesson_id": "LL-93",
               "revision": "2026-12-21T00:00:00.000Z"}
    outcome = verify_live_write.verify_persisted_write(
        receipt, lambda rid: Client(), expected_request_id=REQ.request_id,
        require_independent_read=True, approved_draft=draft)
    assert outcome["status"] == "no-new-write"
    assert outcome["reason_code"] == "independent-reused-state-confirmed"
    assert outcome["read_performed"] is True


@pytest.mark.parametrize("exc,reason", [
    (WriteBlocked("lesson-approval-missing"), "lesson-approval-missing"),
    (OSError("provider io"), "bounded-request-unavailable"),
    (RuntimeError("boom"), "bounded-request-unavailable"),
])
def test_execution_exception_exact_uncertain(tmp_path, monkeypatch, exc, reason):
    admit_ok(monkeypatch)
    def execute(*a, **kw):
        raise exc
    monkeypatch.setattr(writer, "execute", execute)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {**PROVISIONAL, "reason_code": reason,
                            "stage": "execution"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"))


@pytest.mark.parametrize("exc,reason", [
    (OSError("io"), "bounded-request-unavailable"),
    (RuntimeError("boom"), "bounded-request-unavailable"),
    (WriteBlocked("private-secret-code"), "bounded-request-unavailable"),
])
def test_admission_exception_exact_blocked(tmp_path, monkeypatch, exc, reason):
    def admit(*a, **kw):
        raise exc
    monkeypatch.setattr(runner, "admit", admit)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {"request_id": None, "status": "blocked",
                            "reason_code": reason, "write_attempts": 0,
                            "readback_verified": False, "stage": "admission"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"), None)
    assert "private-secret-code" not in output.read_text()


def test_missing_event_file_is_event_unreadable_transport(tmp_path):
    output = tmp_path / "result.json"
    args = ["--phase", "execute", "--event", str(tmp_path / "absent.json"),
            "--output", str(output)]
    assert runner.main(args) == 1
    assert load(output) == {"request_id": None, "status": "blocked",
                            "reason_code": "event-unreadable",
                            "write_attempts": 0, "readback_verified": False,
                            "stage": "transport"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"), None)


def _save_wrapper(monkeypatch, fail_on_call):
    real = runner._save_receipt
    calls = []
    def wrapper(path, value):
        calls.append((path.name, value))
        if len(calls) == fail_on_call:
            return False
        return real(path, value)
    monkeypatch.setattr(runner, "_save_receipt", wrapper)
    return calls


def test_provisional_save_failure_never_executes(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute",
                        lambda *a, **kw: pytest.fail("write without provisional"))
    calls = _save_wrapper(monkeypatch, fail_on_call=1)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert calls == [("result.json", PROVISIONAL)]
    assert not (tmp_path / "verification.json").exists()


def test_verification_save_failure_exits_1(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("persisted"))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: verification("verified-current-state"))
    calls = _save_wrapper(monkeypatch, fail_on_call=2)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert [name for name, _ in calls] == ["result.json", "verification.json"]


def test_final_result_save_failure_exits_1(tmp_path, monkeypatch):
    admit_ok(monkeypatch)
    monkeypatch.setattr(writer, "execute", lambda *a, **kw: candidate("persisted"))
    monkeypatch.setattr(verify_live_write, "verify_persisted_write",
                        lambda *a, **kw: verification("verified-current-state"))
    calls = _save_wrapper(monkeypatch, fail_on_call=3)
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert [name for name, _ in calls] == [
        "result.json", "verification.json", "result.json"]
    assert load(tmp_path / "verification.json") == stamped(
        verification("verified-current-state"))


# --- B-2 verifier flag: independent read without dormant/reader gates ---

def test_require_independent_read_forces_unchanged_read_path():
    receipt = {"status": "unchanged", "request_id": REQ.request_id,
               "write_attempts": 0, "readback_verified": True,
               "page_id": None, "lesson_id": None, "revision": None}
    factories = []
    # Default: no-read self-attestation, factory never called.
    outcome = verify_live_write.verify_persisted_write(
        receipt, lambda rid: factories.append(rid),
        expected_request_id=REQ.request_id)
    assert outcome["status"] == "no-new-write"
    assert outcome["reason_code"] == "writer-confirmed-unchanged"
    assert outcome["read_performed"] is False
    assert factories == []
    # Independent read demanded: identity is checked before any GET, so a
    # receipt without page identity fails closed instead of self-attesting.
    outcome = verify_live_write.verify_persisted_write(
        receipt, lambda rid: factories.append(rid),
        expected_request_id=REQ.request_id, require_independent_read=True)
    assert outcome["status"] == "unverified"
    assert outcome["reason_code"] == "writer-receipt-identity-invalid"
    assert outcome["read_performed"] is False
    assert factories == []


@pytest.mark.parametrize("exc,reason", [
    (OSError("io"), "bounded-request-unavailable"),
    (RuntimeError("boom"), "bounded-request-unavailable"),
    (WriteBlocked("canonical-owner-request-changed"),
     "canonical-owner-request-changed"),
])
def test_current_request_exception_exact_blocked(tmp_path, monkeypatch,
                                                 exc, reason):
    admit_ok(monkeypatch)
    def verify_req(*a, **kw):
        raise exc
    monkeypatch.setattr(runner, "verify_current_request", verify_req)
    monkeypatch.setattr(writer, "execute",
                        lambda *a, **kw: pytest.fail("unauthorized write"))
    args, output = args_for(tmp_path)
    assert runner.main(args) == 1
    assert load(output) == {
        "request_id": REQ.request_id, "status": "blocked",
        "reason_code": reason, "write_attempts": 0,
        "readback_verified": False, "stage": "current-request"}
    assert load(tmp_path / "verification.json") == stamped(
        runner._unverified("writer-did-not-confirm-persistence"))
