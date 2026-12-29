"""Survivor-killer regressions for the ckr6-pr4519 mutmut campaign.

Exact reason codes, exact result shapes, boundary values and per-field
tamper cases for the F1-F7 corrected functions. CI mutmut is the oracle;
these tests exist so string/operator mutants in those functions die.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ckr2_challenge_journal import journal, proposal  # noqa: E402
from test_ckr2_challenge_revision import NOW, REPO, prepare, reader_for, run  # noqa: E402
from test_ckr2_challenge_wiring import env as wiring_env  # noqa: E402

from agent_os_execution_service.ckr6_production.challenge_wiring import (  # noqa: E402
    ChallengeWiringInvalid, challenge_sink_from_env, list_lesson_challenges,
)
from agent_os_execution_service.ckr6_production.journal import (  # noqa: E402
    JournalUnavailable,
)
from scripts.agent_os_notion_lessons_write import admission, challenge_revision  # noqa: E402

REQUEST = SimpleNamespace(repository=REPO, issue_number=4518)


# --- wiring exact shapes / codes -------------------------------------------

def test_wiring_exact_disabled_and_listed_shapes(tmp_path):
    assert list_lesson_challenges(wiring_env(tmp_path, mode="off")) == {
        "state": "disabled", "slots": [], "more": False}
    mode, sink = challenge_sink_from_env(wiring_env(tmp_path))
    sink(SimpleNamespace(repository=REPO), (proposal(),))
    listed = list_lesson_challenges(wiring_env(tmp_path), limit=1)
    assert listed["state"] == "listed" and listed["more"] is False
    assert len(listed["slots"]) == 1
    assert list_lesson_challenges(
        wiring_env(tmp_path), limit=1, after=listed["slots"][0]) == {
        "state": "listed", "slots": [], "more": False}
    with pytest.raises(ChallengeWiringInvalid,
                       match="^lesson-challenge-journal-dir-required$"):
        challenge_sink_from_env({"AGENT_OS_LESSON_CHALLENGE_MODE": "request-review"})
    with pytest.raises(ChallengeWiringInvalid,
                       match="^lesson-challenge-mode-unsupported$"):
        challenge_sink_from_env({"AGENT_OS_LESSON_CHALLENGE_MODE": "enabled"})


# --- journal discovery boundaries ------------------------------------------

def test_discovery_limit_boundaries_and_exact_codes(tmp_path, monkeypatch):
    j = journal(tmp_path)
    j.stage_lesson_challenges(REQUEST, (proposal(), proposal(packet_id="p2")))
    for bad in (0, 129, -1, True, "2"):
        with pytest.raises(JournalUnavailable, match="^lesson-challenge-invalid$"):
            j.lesson_challenge_page(limit=bad)
    one, more = j.lesson_challenge_page(limit=1)
    assert len(one) == 1 and more is True
    two, more = j.lesson_challenge_page(limit=2)
    assert len(two) == 2 and more is False and two[0] == one[0]
    rest, more = j.lesson_challenge_page(limit=128, after=one[0])
    assert rest == (two[1],) and more is False
    with pytest.raises(JournalUnavailable, match="^lesson-challenge-invalid$"):
        j.lesson_challenge_page(after="lesson-challenge-" + "g" * 64)
    monkeypatch.setattr(os, "scandir", lambda *_: (_ for _ in ()).throw(OSError()))
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-discovery-unavailable$"):
        j.lesson_challenge_page()


# --- independent reader -----------------------------------------------------

def test_independent_client_exact_distinctness(monkeypatch):
    writer = SimpleNamespace(_token="writer-secret")
    seen = []
    reader = SimpleNamespace(_token="reader-secret")
    got = challenge_revision._independent_client(
        lambda rid: seen.append(rid) or reader, "req-1", writer_client=writer)
    assert got is reader and seen == ["req-1"]
    with pytest.raises(admission.WriteBlocked,
                       match="^challenge-independent-reader-not-distinct$"):
        challenge_revision._independent_client(
            lambda _rid: SimpleNamespace(_token="writer-secret"), "req-1",
            writer_client=writer)
    with pytest.raises(admission.WriteBlocked,
                       match="^challenge-independent-reader-not-distinct$"):
        challenge_revision._independent_client(
            lambda _rid: writer, "req-1", writer_client=writer)
    # No writer token: a token-bearing reader is distinct.
    assert challenge_revision._independent_client(
        lambda _rid: reader, "req-1",
        writer_client=SimpleNamespace()) is reader
    # Default factory is the read adapter bound to the env data source.
    captured = []
    monkeypatch.setattr(challenge_revision, "LessonsReadback",
                        lambda source: captured.append(source) or reader)
    monkeypatch.setenv(challenge_revision.DATA_SOURCE_ENV, "source-123")
    assert challenge_revision._independent_client(None, "req-2") is reader
    assert captured == ["source-123"]
    monkeypatch.delenv(challenge_revision.DATA_SOURCE_ENV)
    challenge_revision._independent_client(None, "req-3")
    assert captured[-1] == ""


# --- recorded replay tamper matrix ------------------------------------------

def _recorded(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    assert run(j, slot, ev, client)["status"] == "verified-write"
    return j, slot, ev, client


def _tamper_update(tmp_path, mutate):
    path, = (tmp_path / "private").glob("challenge-update-*.json")
    entry = json.loads(path.read_text())
    mutate(entry)
    path.write_text(json.dumps(entry, sort_keys=True, separators=(",", ":")))


@pytest.mark.parametrize("field,value", [
    ("proposal_sha256", "0" * 64), ("lesson_id", "LL-1"),
    ("original_revision", "2020-01-01T00:00:00.000Z"),
    ("source_preview_digest", "b" * 64), ("page_id", "other-page"),
    ("source_id", 123), ("source_refs", []),
    ("after", {"What To Do Next Time": "substituted"}),
])
def test_recorded_replay_audit_tamper_refused(tmp_path, monkeypatch, field, value):
    j, slot, ev, client = _recorded(tmp_path, monkeypatch)
    _tamper_update(tmp_path, lambda e: e["audit"].__setitem__(field, value))
    result = run(j, slot, ev, client)
    assert result == {"status": "blocked",
                      "reason_code": "challenge-update-replay-conflict",
                      "write_attempts": 0, "readback_verified": False,
                      "activation_authorized": False,
                      "usage_count_authorized": False}, result
    assert client.calls.count("write") == 1


def test_recorded_replay_exact_result_and_proof_variants(tmp_path, monkeypatch):
    j, slot, ev, client = _recorded(tmp_path, monkeypatch)
    assert run(j, slot, ev, client) == {
        "status": "verified-existing", "reason_code": "verified-existing",
        "write_attempts": 0, "readback_verified": True,
        "activation_authorized": False, "usage_count_authorized": False}
    for proof in ({"read_performed": False, "status": "verified-current-state"},
                  {"read_performed": True, "status": "no-new-write"},
                  {"read_performed": True, "status": "unverified"}):
        monkeypatch.setattr(challenge_revision, "verify_persisted_write",
                            lambda *a, **k: proof)
        result = run(j, slot, ev, client)
        assert result["status"] == "blocked", proof
        assert result["reason_code"] == "challenge-update-replay-readback-unconfirmed"
    assert client.calls.count("write") == 1


# --- review comment verification tamper matrix ------------------------------

def test_verify_review_comment_tamper_matrix(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    proposal_doc = j.read_lesson_challenge(slot)["proposal"]
    digest = hashlib.sha256(json.dumps(
        proposal_doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    original = challenge_revision._get

    def variant(**changes):
        def get(path):
            value = original(path)
            if path == "/issues/comments/101":
                value = {**value,
                         "body": f"/agent-os lesson-review {slot} {digest} approved"}
                value.update(changes.get("comment", {}))
            if path == "/issues/4518":
                value = {**value, **changes.get("issue", {})}
            return value
        return get

    def verify():
        return challenge_revision.verify_review_comment(
            slot, proposal_doc, "github-comment:101",
            decision="approved", now=NOW)

    monkeypatch.setattr(challenge_revision, "_get", variant())
    assert verify() == "github-comment:101"
    future = (NOW + timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
    stale = (NOW - timedelta(hours=25)).isoformat().replace("+00:00", "Z")
    cases = [
        {"comment": {"body": "tampered"}},
        {"comment": {"user": {"id": 1, "login": "x", "type": "User"}}},
        {"comment": {"updated_at": future}},
        {"comment": {"created_at": future, "updated_at": future}},
        {"comment": {"created_at": stale, "updated_at": stale}},
        {"comment": {"id": 999}},
        {"issue": {"pull_request": {}}},
        {"issue": {"number": 999}},
    ]
    for changes in cases:
        monkeypatch.setattr(challenge_revision, "_get", variant(**changes))
        with pytest.raises(admission.WriteBlocked,
                           match="^challenge-owner-review-unverified$"):
            verify()
    for reviewer in ("owner", "github-comment:0", "github-comment:01", 101, None):
        with pytest.raises(admission.WriteBlocked,
                           match="^challenge-owner-review-unverified$"):
            challenge_revision.verify_review_comment(
                slot, proposal_doc, reviewer, decision="approved", now=NOW)


# --- claim release exact codes ----------------------------------------------

def test_release_claim_exact_codes_and_shape(tmp_path, monkeypatch):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(
        p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                              decision="approved", reviewer="owner")
    args = dict(comment_id=123, request_id="test-scope",
                original_revision=p["source_revision"])
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-claim-missing$"):
        j.release_challenge_update_claim(slot, **args, reason="x-refused")
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-grant-invalid$"):
        j.release_challenge_update_claim(slot, **args, reason="Not Finite!")
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    for change in ({"comment_id": 124}, {"request_id": "other"},
                   {"original_revision": "2020-01-01T00:00:00.000Z"}):
        with pytest.raises(JournalUnavailable,
                           match="^challenge-update-conflict$"):
            j.release_challenge_update_claim(
                slot, **{**args, **change}, reason="x-refused")
    assert j.release_challenge_update_claim(
        slot, **args, reason="challenge-review-revoked") == "released"
    saved = j.read_challenge_update(slot)
    assert saved["state"] == "released"
    assert saved["release_reason"] == "challenge-review-revoked"
    assert saved["comment_id"] == 123 and saved["request_id"] == "test-scope"
    with pytest.raises(JournalUnavailable, match="^challenge-update-conflict$"):
        j.release_challenge_update_claim(slot, **args, reason="other-reason")


# --- runner main exact forwarding -------------------------------------------

from scripts.agent_os_notion_lessons_write import challenge_review_runner as runner  # noqa: E402


def _runner_env(monkeypatch, tmp_path, *, policy="ask-owner"):
    monkeypatch.setenv(runner.POLICY_ENV, policy)
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path))
    saved = []
    monkeypatch.setattr(runner, "_save_receipt",
                        lambda path, result: saved.append((path, result)) or True)
    return saved


def test_runner_policy_off_and_decide_only_exact(tmp_path, monkeypatch):
    saved = _runner_env(monkeypatch, tmp_path, policy="off")
    out = tmp_path / "out.json"
    for action in ("inspect", "approve", "publish"):
        assert runner.main(["--action", action, "--slot", "s",
                            "--output", str(out)]) == 1
        assert saved[-1] == (out, {"status": "blocked",
            "reason_code": "challenge-update-policy-off",
            "write_attempts": 0, "readback_verified": False})
    monkeypatch.setenv(runner.JOURNAL_ENV, "relative/path")
    assert runner.main(["--action", "reject", "--slot", "s",
                        "--owner-comment-id", "5", "--output", str(out)]) == 1
    assert saved[-1][1]["reason_code"] == "challenge-update-policy-off"


@pytest.mark.parametrize("action,decision", [
    ("approve", "approved"), ("reject", "rejected"), ("revoke", "revoked")])
def test_runner_decide_forwarding_exact(tmp_path, monkeypatch, action, decision):
    saved = _runner_env(monkeypatch, tmp_path,
                        policy="off" if action != "approve" else "ask-owner")
    seen = {}
    monkeypatch.setattr(runner, "decide_from_owner_review_comment",
                        lambda j, slot, **kw: seen.update(slot=slot, **kw) or "decided")
    out = tmp_path / "out.json"
    assert runner.main(["--action", action, "--slot", "slot-1",
                        "--owner-comment-id", "42", "--output", str(out)]) == 0
    assert seen == {"slot": "slot-1", "comment_id": 42, "decision": decision}
    assert saved == [(out, {"status": "decided",
        "reason_code": "owner-review-verified", "write_attempts": 0,
        "readback_verified": True})]
    # Wrong argument combinations fail closed with the unavailable receipt.
    assert runner.main(["--action", action, "--slot", "slot-1",
                        "--output", str(out)]) == 1
    assert saved[-1][1] == {"status": "blocked",
        "reason_code": "challenge-update-invalid-arguments",
        "write_attempts": 0, "readback_verified": False}


def test_runner_publish_context_forwarding_exact(tmp_path, monkeypatch):
    saved = _runner_env(monkeypatch, tmp_path, policy="preauthorized")
    for key, value in (("GITHUB_EVENT_NAME", "issue_comment"),
                       ("GITHUB_REF", "refs/heads/main"),
                       ("GITHUB_WORKFLOW_REF", "wf@refs/heads/main"),
                       ("GITHUB_RUN_ATTEMPT", "1")):
        monkeypatch.setenv(key, value)
    seen = {}
    monkeypatch.setattr(runner, "publish_approved_challenge",
                        lambda j, slot, ev, **kw: seen.update(
                            slot=slot, event=ev, **kw) or
                        {"status": "verified-write", "reason_code": "verified-write",
                         "write_attempts": 1, "readback_verified": True})
    event_file = tmp_path / "event.json"
    event_file.write_text(json.dumps({"action": "created"}))
    out = tmp_path / "out.json"
    assert runner.main(["--action", "publish", "--slot", "slot-9",
                        "--owner-event", str(event_file),
                        "--output", str(out)]) == 0
    assert seen["slot"] == "slot-9" and seen["event"] == {"action": "created"}
    assert seen["policy"] == "preauthorized"
    assert seen["context"] == {"event_name": "issue_comment",
        "ref": "refs/heads/main", "workflow_ref": "wf@refs/heads/main",
        "run_attempt": "1"}
    for payload, code in (('[1,2]', "challenge-update-invalid-owner-event"),
                          ('x' * (runner.MAX_EVENT_BYTES + 1),
                           "challenge-update-oversized-owner-event")):
        event_file.write_text(payload)
        assert runner.main(["--action", "publish", "--slot", "slot-9",
                            "--owner-event", str(event_file),
                            "--output", str(out)]) == 1
        assert saved[-1][1]["reason_code"] == code
    assert runner.main(["--action", "publish", "--slot", "slot-9",
                        "--output", str(out)]) == 1


def test_runner_inspect_preview_guards_exact(tmp_path, monkeypatch):
    saved = _runner_env(monkeypatch, tmp_path)
    os.chmod(tmp_path, 0o700)
    seen = {}
    monkeypatch.setattr(runner, "_PrivateChallengeReader",
                        lambda source: seen.update(source=source) or "reader")
    monkeypatch.setenv(runner.DATA_SOURCE_ENV, "source-9")
    monkeypatch.setattr(runner, "private_review_preview",
                        lambda j, slot, **kw: seen.update(slot=slot, **kw) or
                        {"slot": slot, "guidance": "g"})
    out = tmp_path / "out.json"
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--output", str(out)]) == 0
    assert seen == {"source": "source-9", "slot": "slot-2",
                    "source_reader": "reader"}
    assert saved[-1][1] == {"status": "previewed", "slot": "slot-2",
                            "guidance": "g"}
    # Output outside the private directory, symlink output, loose mode and
    # stray owner arguments all refuse.
    outside = tmp_path.parent / "outside.json"
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--output", str(outside)]) == 1
    assert saved[-1][1]["reason_code"] == \
        "challenge-update-private-preview-location"
    link = tmp_path / "link.json"
    link.symlink_to(out)
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--output", str(link)]) == 1
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--owner-comment-id", "3", "--output", str(out)]) == 1
    os.chmod(tmp_path, 0o755)
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--output", str(out)]) == 1
    assert saved[-1][1]["reason_code"] in (
        "challenge-update-private-preview-location",
        "challenge-update-unavailable")


# --- owner grant tamper matrix ----------------------------------------------

def _grant_result(tmp_path, monkeypatch, mutate_event=None, context=None,
                  mutate_canonical=None):
    from copy import deepcopy
    from test_ckr2_challenge_revision import CONTEXT
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    ev = deepcopy(ev)
    if mutate_event:
        mutate_event(ev)
    if mutate_canonical:
        original = challenge_revision._get
        def get(path):
            value = original(path)
            return mutate_canonical(path, deepcopy(value))
        monkeypatch.setattr(challenge_revision, "_get", get)
        monkeypatch.setattr(admission, "_get", get)
    result = challenge_revision.publish_approved_challenge(
        j, slot, ev, context=context or CONTEXT, policy="ask-owner",
        client_factory=lambda _id: client,
        independent_factory=lambda _id: reader_for(client), now=NOW)
    return result, client


def test_owner_grant_context_and_event_tamper_refused(tmp_path, monkeypatch):
    from test_ckr2_challenge_revision import CONTEXT
    cases = [
        (None, {**CONTEXT, "event_name": "push"}),
        (None, {**CONTEXT, "ref": "refs/heads/feature"}),
        (None, {**CONTEXT, "workflow_ref": "other@refs/heads/main"}),
        (None, {**CONTEXT, "run_attempt": "2"}),
        (lambda ev: ev.update(action="edited"), None),
        (lambda ev: ev["repository"].update(full_name="evil/agent-os"), None),
        (lambda ev: ev["repository"].update(id=1), None),
        (lambda ev: ev["issue"].update(pull_request={}), None),
        (lambda ev: ev["issue"].update(number=999), None),
        (lambda ev: ev["comment"].update(
            user={"id": 1, "login": "x", "type": "User"}), None),
        (lambda ev: ev["comment"].update(id=0), None),
        (lambda ev: ev["comment"].update(id="100"), None),
        (lambda ev: ev["comment"].update(body="/agent-os lesson-challenge-write x"), None),
        (lambda ev: ev["comment"].update(body="unrelated"), None),
    ]
    for index, (mutate, context) in enumerate(cases):
        sub = tmp_path / str(index)
        sub.mkdir()
        result, client = _grant_result(sub, monkeypatch, mutate, context)
        assert result["status"] == "blocked", (index, result)
        assert result["reason_code"].startswith("challenge-grant-"), (index, result)
        assert client.calls.count("write") == 0, index


def test_owner_grant_canonical_tamper_refused(tmp_path, monkeypatch):
    cases = [
        lambda path, v: {**v, "body": "tampered"} if path.endswith("/100") else v,
        lambda path, v: {**v, "id": 999} if path.endswith("/100") else v,
        lambda path, v: {**v, "updated_at": "2030-01-01T00:00:00Z"}
        if path.endswith("/100") else v,
        lambda path, v: {**v, "user": {"id": 1, "login": "x", "type": "User"}}
        if path.endswith("/100") else v,
        lambda path, v: {**v, "number": 999} if path == "/issues/4518" else v,
        lambda path, v: {**v, "pull_request": {}} if path == "/issues/4518" else v,
    ]
    for index, mutate in enumerate(cases):
        sub = tmp_path / str(index)
        sub.mkdir()
        result, client = _grant_result(sub, monkeypatch, mutate_canonical=mutate)
        assert result["status"] == "blocked", (index, result)
        assert client.calls.count("write") == 0, index


# --- proposal validation matrices -------------------------------------------

def test_proposal_valid_tamper_matrix():
    from test_ckr2_challenge_revision import GUIDANCE, REF, REVISION
    base = {
        "repository": REPO, "issue_number": 4518, "lesson_id": "LL-93",
        "source_revision": REVISION, "source_authority": "advisory-only",
        "currentness": "current", "source_preview_digest": "a" * 64,
        "execution_authorized": False, "github_writes_authorized": False,
        "canonical_github_refs": [REF], "proposed_guidance": GUIDANCE,
        "review_required": True, "notion_write_authorized": False,
        "activation_authorized": False,
    }
    assert challenge_revision._proposal_valid(base) is True
    assert challenge_revision._proposal_valid(
        {**base, "issue_number": 1}) is True
    changes = [
        {"repository": "evil/agent-os"}, {"issue_number": 0},
        {"issue_number": "4518"}, {"issue_number": True},
        {"lesson_id": "LL-0"}, {"lesson_id": "LL-93x"}, {"lesson_id": 93},
        {"source_authority": "canonical"}, {"currentness": "stale"},
        {"source_preview_digest": "A" * 64},
        {"source_preview_digest": "a" * 63},
        {"source_preview_digest": 1}, {"execution_authorized": True},
        {"github_writes_authorized": True}, {"notion_write_authorized": True},
        {"activation_authorized": True}, {"review_required": False},
        {"canonical_github_refs": []}, {"canonical_github_refs": REF},
        {"canonical_github_refs": [123]}, {"proposed_guidance": 1},
    ]
    for change in changes:
        assert challenge_revision._proposal_valid({**base, **change}) is False, change
    for key in base:
        if key == "source_revision":
            continue  # bound by the grant, not _proposal_valid
        trimmed = {k: v for k, v in base.items() if k != key}
        assert challenge_revision._proposal_valid(trimmed) is False, key
    assert challenge_revision._proposal_valid([]) is False
    assert challenge_revision._proposal_valid(None) is False


def test_challenge_entry_validation_matrix(tmp_path):
    j = journal(tmp_path)
    valid_identity = {
        "reason_code": "task-condition-matches",
        "alternative_lesson_id": "LL-94",
        "alternative_source": {"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"},
        "source_head_sha": "c" * 40, "agent_id": "coder-1",
        "task_evidence_refs": ["task_reference"],
        "lesson_evidence_refs": ["use_when[0]"],
        "coverage_truncated": False, "required_by_host": True,
    }
    j.stage_lesson_challenges(REQUEST, (proposal(**valid_identity),))
    assert len(j.lesson_challenge_page()[0]) == 1
    invalid = [
        {"unknown_key": 1}, {"lesson_id": "LL-0"}, {"lesson_id": "LL-01"},
        {"lesson_id": 93}, {"concern": ""}, {"concern": " "},
        {"concern": "x" * 513}, {"concern": 1},
        {"proposed_guidance": ""}, {"proposed_guidance": "x" * 513},
        {"proposed_guidance": 1}, {"currentness": "fresh"},
        {"source_authority": "canonical"},
        {"canonical_github_refs": []},
        {"canonical_github_refs": ["https://example.com/x"]},
        {"canonical_github_refs": [123]},
        {"canonical_github_refs": "https://github.com/Blummer92/agent-os/issues/4518"},
        {"canonical_github_refs": [
            "https://github.com/Blummer92/agent-os/issues/4518"] * 6},
        {"source_preview_digest": "A" * 64},
        {"source_preview_digest": "a" * 63},
        {"reason_code": "Bad Code"}, {"reason_code": ""}, {"reason_code": 1},
        {"alternative_lesson_id": "LL-0"}, {"alternative_lesson_id": 94},
        {"alternative_source": "LL-94"},
        {"alternative_source": {"lesson_id": "LL-94"}},
        {"alternative_source": {**{"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"}, "lesson_id": "LL-0"}},
        {"alternative_source": {**{"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"}, "lesson_id": 94}},
        {"alternative_source": {**{"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"}, "source_preview_digest": "B" * 64}},
        {"alternative_source": {**{"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"}, "source_preview_digest": 1}},
        {"alternative_source": {**{"lesson_id": "LL-94", "source_revision": "2026-12-28T01:02:03Z",
                                "canonical_github_refs": [
                                    "https://github.com/Blummer92/agent-os/issues/4518"],
                                "source_preview_digest": "b" * 64,
                                "currentness": "current",
                                "source_authority": "advisory-only"}, "extra": 1}},
        {"source_head_sha": "C" * 40}, {"source_head_sha": "c" * 39},
        {"agent_id": ""}, {"agent_id": "x" * 129}, {"agent_id": 1},
        {"task_evidence_refs": "task_reference"},
        {"task_evidence_refs": ["x"] * 65},
        {"task_evidence_refs": [""]}, {"task_evidence_refs": ["x" * 129]},
        {"task_evidence_refs": [1]},
        {"lesson_evidence_refs": [""]}, {"lesson_evidence_refs": [1]},
        {"coverage_truncated": "no"}, {"required_by_host": 1},
        {"execution_authorized": True}, {"review_required": False},
    ]
    for index, change in enumerate(invalid):
        sub = journal(tmp_path / str(index))
        with pytest.raises(JournalUnavailable,
                           match="^lesson-challenge-invalid$"):
            sub.stage_lesson_challenges(
                REQUEST, (proposal(packet_id=f"p{index}", **change),))
    # Boundary-valid values stage.
    edge = journal(tmp_path / "edge")
    edge.stage_lesson_challenges(REQUEST, (proposal(
        packet_id="edge", concern="x" * 512, proposed_guidance="y" * 512,
        agent_id="x" * 128, task_evidence_refs=["x" * 128] * 64,
        canonical_github_refs=[
            "https://github.com/Blummer92/agent-os/issues/4518"] * 5),))
    assert len(edge.lesson_challenge_page()[0]) == 1
    # Oversized entry has its own exact code.
    big = journal(tmp_path / "big")
    with pytest.raises(JournalUnavailable, match="^lesson-challenge-oversized$"):
        big.stage_lesson_challenges(REQUEST, (proposal(
            packet_id="x" * 70000),))


def test_release_recorded_and_readback_failure_exact(tmp_path, monkeypatch):
    j, slot, ev, client = _recorded(tmp_path, monkeypatch)
    saved = j.read_challenge_update(slot)
    with pytest.raises(JournalUnavailable, match="^challenge-update-conflict$"):
        j.release_challenge_update_claim(
            slot, comment_id=saved["comment_id"], request_id=saved["request_id"],
            original_revision=saved["original_revision"], reason="x-refused")
    # Readback mismatch after release write is unconfirmed, exact code.
    j2 = journal(tmp_path / "second")
    p = proposal()
    j2.stage_lesson_challenges(REQUEST, (p,))
    (slot2,), _ = j2.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(
        p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j2.decide_lesson_challenge(slot2, expected_proposal_sha256=digest,
                               decision="approved", reviewer="owner")
    args = dict(comment_id=7, request_id="r", original_revision=p["source_revision"])
    assert j2.claim_challenge_update_once(slot2, **args) == "claimed"
    original_read = j2._read_json
    calls = []
    def flaky(name, **kw):
        calls.append(name)
        value = original_read(name, **kw)
        return {**value, "state": "claimed"} if len(calls) > 1 else value
    monkeypatch.setattr(j2, "_read_json", flaky)
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-readback-unconfirmed$"):
        j2.release_challenge_update_claim(slot2, **args, reason="x-refused")


def test_verify_review_comment_boundaries_and_issue_url(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    proposal_doc = j.read_lesson_challenge(slot)["proposal"]
    digest = hashlib.sha256(json.dumps(
        proposal_doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    original = challenge_revision._get
    def variant(comment=None, issue=None):
        def get(path):
            value = original(path)
            if path == "/issues/comments/101":
                value = {**value,
                         "body": f"/agent-os lesson-review {slot} {digest} approved"}
                value.update(comment or {})
            if path == "/issues/4518":
                value = {**value, **(issue or {})}
            return value
        return get
    def verify(now=NOW):
        return challenge_revision.verify_review_comment(
            slot, proposal_doc, "github-comment:101",
            decision="approved", now=now)
    edge_future = (NOW + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(challenge_revision, "_get", variant(
        {"created_at": edge_future, "updated_at": edge_future}))
    assert verify() == "github-comment:101"
    created = NOW.isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(challenge_revision, "_get", variant(
        {"created_at": created, "updated_at": created}))
    assert verify(now=NOW + timedelta(hours=24)) == "github-comment:101"
    with pytest.raises(admission.WriteBlocked,
                       match="^challenge-owner-review-unverified$"):
        verify(now=NOW + timedelta(hours=24, seconds=1))
    for comment, code in (
            ({"issue_url": None}, "challenge-review-wrong-issue"),
            ({"issue_url": 4518}, "challenge-review-wrong-issue"),
            ({"issue_url": "https://api.github.com/repos/evil/agent-os/issues/4518"},
             "challenge-review-wrong-issue"),
            ({"issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/0"},
             "challenge-review-bad-issue-identity"),
            ({"issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/04518"},
             "challenge-review-bad-issue-identity"),
            ({"issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/999"},
             "challenge-review-bad-issue-identity"),
            ({"user": None}, "challenge-owner-review-unverified"),
            ({"user": {}}, "challenge-owner-review-unverified"),
            ({"created_at": "not-a-date", "updated_at": "not-a-date"},
             "challenge-owner-review-unverified")):
        monkeypatch.setattr(challenge_revision, "_get", variant(comment))
        with pytest.raises(admission.WriteBlocked, match=f"^{code}$"):
            verify()


def test_independent_reader_tokenless_and_list_forwarding(tmp_path):
    writer = SimpleNamespace(_token="writer-secret")
    reader = SimpleNamespace(_token=None)
    assert challenge_revision._independent_client(
        lambda _rid: reader, "req", writer_client=writer) is reader
    assert challenge_revision._independent_client(
        lambda _rid: SimpleNamespace(), "req", writer_client=writer) is not None
    mode, sink = challenge_sink_from_env(wiring_env(tmp_path))
    for index in range(3):
        sink(SimpleNamespace(repository=REPO), (proposal(packet_id=f"p{index}"),))
    page = list_lesson_challenges(wiring_env(tmp_path), limit=2)
    assert page["state"] == "listed" and len(page["slots"]) == 2
    assert page["more"] is True
    rest = list_lesson_challenges(wiring_env(tmp_path), limit=2,
                                  after=page["slots"][-1])
    assert len(rest["slots"]) == 1 and rest["more"] is False
    assert rest["slots"][0] not in page["slots"]


def _approved_journal(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(
        p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                              decision="approved", reviewer="owner")
    return j, slot, p


def test_claim_exact_codes_shapes_and_tamper(tmp_path, monkeypatch):
    j, slot, p = _approved_journal(tmp_path)
    args = dict(comment_id=9, request_id="req-1",
                original_revision=p["source_revision"])
    for change in ({"comment_id": 0}, {"comment_id": "9"}, {"comment_id": True},
                   {"request_id": "Bad"}, {"request_id": ""},
                   {"request_id": "x" * 81}, {"original_revision": ""},
                   {"original_revision": 1}):
        with pytest.raises(JournalUnavailable,
                           match="^challenge-update-grant-invalid$"):
            j.claim_challenge_update_once(slot, **{**args, **change})
    assert j.claim_challenge_update_once(
        slot, **{**args, "request_id": "x" * 80}) == "claimed"
    saved = j.read_challenge_update(slot)
    assert saved["state"] == "claimed" and saved["comment_id"] == 9
    assert saved["request_id"] == "x" * 80
    assert j.claim_challenge_update_once(
        slot, **{**args, "request_id": "x" * 80}) == "uncertain"
    with pytest.raises(JournalUnavailable, match="^challenge-update-conflict$"):
        j.claim_challenge_update_once(slot, **args)
    # Pending review cannot claim.
    j2 = journal(tmp_path / "pending")
    j2.stage_lesson_challenges(REQUEST, (proposal(),))
    (slot2,), _ = j2.lesson_challenge_page()
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-review-not-approved$"):
        j2.claim_challenge_update_once(slot2, **args)
    # Tampered saved shapes conflict instead of re-arming.
    path, = (tmp_path / "private").glob("challenge-update-*.json")
    entry = json.loads(path.read_text())
    for mutate in (lambda e: e.update(extra=1),
                   lambda e: e.update(state="bogus"),
                   lambda e: e.update(state="recorded"),
                   lambda e: e.update(state="recorded", receipt=[], audit={}),
                   lambda e: e.pop("comment_id")):
        tampered = json.loads(json.dumps(entry))
        mutate(tampered)
        path.write_text(json.dumps(tampered, sort_keys=True,
                                   separators=(",", ":")))
        with pytest.raises(JournalUnavailable,
                           match="^challenge-update-conflict$"):
            j.claim_challenge_update_once(
                slot, **{**args, "request_id": "x" * 80})
    path.write_text(json.dumps(entry, sort_keys=True, separators=(",", ":")))
    # Readback failure after claim write is unconfirmed.
    j3, slot3, _p3 = _approved_journal(tmp_path / "third")
    original_read = j3._read_json
    calls = []
    def flaky(name, **kw):
        value = original_read(name, **kw)
        if name.startswith("challenge-update-"):
            calls.append(name)
            if len(calls) > 1:
                return {**value, "state": "recorded"}
        return value
    monkeypatch.setattr(j3, "_read_json", flaky)
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-readback-unconfirmed$"):
        j3.claim_challenge_update_once(slot3, **args)


def test_reconcile_exact_result_and_audit(tmp_path, monkeypatch):
    # Ambiguous claim, page already applied: reconcile records, no PATCH.
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    from test_ckr2_challenge_revision import GUIDANCE, REQUEST_ID, REVISION
    assert j.claim_challenge_update_once(
        slot, comment_id=100, request_id=REQUEST_ID,
        original_revision=REVISION) == "claimed"
    from test_ckr2_challenge_revision import _prop
    client.page["properties"]["What To Do Next Time"] = _prop(
        "What To Do Next Time", GUIDANCE)
    client.page["last_edited_time"] = "2026-12-29T00:00:00.000Z"
    result = run(j, slot, ev, client)
    assert result == {"status": "verified-existing",
                      "reason_code": "challenge-update-reconciled",
                      "write_attempts": 1, "readback_verified": True,
                      "activation_authorized": False,
                      "usage_count_authorized": False}, result
    assert client.calls.count("write") == 0
    saved = j.read_challenge_update(slot)
    assert saved["state"] == "recorded"
    assert saved["audit"]["reconciled"] is True
    assert saved["audit"]["after"]["What To Do Next Time"] == GUIDANCE
    assert saved["receipt"]["status"] == "persisted"


def test_runner_env_defaults_argparse_and_save_failure(tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(runner, "_save_receipt",
                        lambda path, result: saved.append(result) or True)
    for key in (runner.POLICY_ENV, runner.JOURNAL_ENV, "GITHUB_EVENT_NAME",
                "GITHUB_REF", "GITHUB_WORKFLOW_REF", "GITHUB_RUN_ATTEMPT",
                runner.DATA_SOURCE_ENV):
        monkeypatch.delenv(key, raising=False)
    out = tmp_path / "out.json"
    assert runner.main(["--action", "publish", "--slot", "s",
                        "--output", str(out)]) == 1
    assert saved[-1]["reason_code"] == "challenge-update-policy-off"
    monkeypatch.setenv(runner.POLICY_ENV, "ask-owner")
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path))
    seen = {}
    monkeypatch.setattr(runner, "publish_approved_challenge",
                        lambda j, slot, ev, **kw: seen.update(kw) or
                        {"status": "blocked", "reason_code": "x",
                         "write_attempts": 0, "readback_verified": False})
    event_file = tmp_path / "event.json"
    event_file.write_text("{}")
    assert runner.main(["--action", "publish", "--slot", "s",
                        "--owner-event", str(event_file),
                        "--output", str(out)]) == 1
    assert seen["context"] == {"event_name": "", "ref": "",
                               "workflow_ref": "", "run_attempt": ""}
    assert seen["policy"] == "ask-owner"
    for argv in (["--action", "bogus", "--slot", "s", "--output", str(out)],
                 ["--action", "publish", "--output", str(out)],
                 ["--action", "publish", "--slot", "s"]):
        with pytest.raises(SystemExit) as excinfo:
            runner.main(argv)
        assert excinfo.value.code == 2
    monkeypatch.setattr(runner, "_save_receipt", lambda path, result: False)
    monkeypatch.setattr(runner, "decide_from_owner_review_comment",
                        lambda *a, **kw: "decided")
    assert runner.main(["--action", "reject", "--slot", "s",
                        "--owner-comment-id", "1", "--output", str(out)]) == 1


def test_grant_boundaries_and_distinct_codes(tmp_path, monkeypatch):
    from copy import deepcopy
    # Exact lifetime boundaries remain valid grants.
    j, slot, ev, client = prepare(tmp_path / "a", monkeypatch)
    assert run(j, slot, ev, client, now=NOW + timedelta(hours=24))["status"] \
        == "verified-write"
    j, slot, ev, client = prepare(tmp_path / "b", monkeypatch)
    future = (NOW + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    ev2 = deepcopy(ev)
    ev2["comment"]["created_at"] = future
    ev2["comment"]["updated_at"] = future
    # Canonical reread still returns the original timestamps: changed.
    result = run(j, slot, ev2, client)
    assert result["reason_code"] == "challenge-grant-owner-comment-changed"
    cases = [
        (lambda e: e.update(action="edited"), "challenge-grant-invalid-transport"),
        (lambda e: e["issue"].update(number=0),
         "challenge-grant-invalid-owner-comment"),
        (lambda e: e["comment"].update(body="x" * 513),
         "challenge-grant-invalid-owner-command"),
        (lambda e: e["comment"].update(
            body=e["comment"]["body"] + " extra"),
         "challenge-grant-binding-invalid"),
        (lambda e: e["comment"].update(
            body=e["comment"]["body"].replace("LL-93", "LL-0")),
         "challenge-grant-scope-invalid"),
    ]
    for index, (mutate, code) in enumerate(cases):
        sub = tmp_path / f"c{index}"
        sub.mkdir()
        result, client = _grant_result(sub, monkeypatch, mutate)
        assert result["reason_code"] == code, (index, result)
        assert client.calls.count("write") == 0


def test_publish_exact_results_and_audit(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    result = run(j, slot, ev, client)
    assert result == {"status": "verified-write",
                      "reason_code": "independent-exact-readback-confirmed",
                      "write_attempts": 1, "readback_verified": True,
                      "activation_authorized": False,
                      "usage_count_authorized": False}, result
    saved = j.read_challenge_update(slot)
    assert saved["state"] == "recorded"
    assert saved["comment_id"] == 100
    assert saved["audit"]["lesson_id"] == "LL-93"
    assert saved["audit"]["source_preview_digest"] == "a" * 64
    assert saved["receipt"]["status"] in ("persisted", "unchanged")
    # Policy off blocks before any write, exact shape.
    j2, slot2, ev2, client2 = prepare(tmp_path / "off", monkeypatch)
    blocked = run(j2, slot2, ev2, client2, policy="off")
    assert blocked["status"] == "blocked" and blocked["write_attempts"] == 0
    assert blocked["readback_verified"] is False
    assert client2.calls.count("write") == 0
    # Pending review blocks publish.
    j3, slot3, ev3, client3 = prepare(tmp_path / "pending", monkeypatch,
                                      review="pending")
    pending = run(j3, slot3, ev3, client3)
    assert pending["status"] == "blocked" and pending["write_attempts"] == 0
    assert client3.calls.count("write") == 0


def test_dispatch_exact_routing_and_forwarding(tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import challenge_wiring as wiring
    env = wiring_env(tmp_path, policy="ask-owner")
    env.update({"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_REF": "refs/heads/main",
                "GITHUB_WORKFLOW_REF": "wf", "GITHUB_RUN_ATTEMPT": "1"})
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "hello"}}, env) == {"state": "ignored",
                                                 "write_attempts": 0}
    assert wiring.dispatch_owner_comment("nope", env) == {
        "state": "ignored", "write_attempts": 0}
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-review only-two"}}, env) == {
        "state": "blocked", "reason_code": "challenge-review-command-invalid",
        "write_attempts": 0}
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-review s d bogus"}}, env) == {
        "state": "blocked", "reason_code": "challenge-review-command-invalid",
        "write_attempts": 0}
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-challenge-write a b"}}, env) == {
        "state": "blocked", "reason_code": "challenge-owner-grant-unverified",
        "write_attempts": 0}
    off_env = wiring_env(tmp_path, policy="off")
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-review s d approved",
                     "id": 5}}, off_env) == {
        "state": "blocked", "reason_code": "challenge-update-policy-off",
        "write_attempts": 0}
    seen = {}
    monkeypatch.setattr(challenge_revision, "decide_from_owner_review_comment",
                        lambda j, slot, **kw: seen.update(slot=slot, **kw) or "decided")
    assert wiring.dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-review slot-1 digest rejected",
                     "id": 77}}, off_env) == {
        "state": "decided", "reason_code": "owner-review-verified",
        "write_attempts": 0}
    assert seen == {"slot": "slot-1", "comment_id": 77, "decision": "rejected"}
    monkeypatch.setattr(challenge_revision, "publish_approved_challenge",
                        lambda j, slot, ev, **kw: seen.update(
                            slot=slot, event=ev, **kw) or
                        {"status": "verified-write", "reason_code": "r",
                         "write_attempts": 1, "readback_verified": True})
    event = {"comment": {"body": "/agent-os lesson-challenge-write slot-2 d req LL-93 rev",
                         "id": 78}}
    assert wiring.dispatch_owner_comment(event, env) == {
        "state": "verified-write", "status": "verified-write",
        "reason_code": "r", "write_attempts": 1, "readback_verified": True}
    assert seen["slot"] == "slot-2" and seen["event"] is event
    assert seen["policy"] == "ask-owner"
    assert seen["context"] == {"event_name": "issue_comment",
                               "ref": "refs/heads/main", "workflow_ref": "wf",
                               "run_attempt": "1"}
    assert wiring.dispatch_owner_comment(event, wiring_env(tmp_path, mode="off")) == {
        "state": "disabled", "write_attempts": 0}


def test_noncanonical_journal_entries_refused(tmp_path):
    j, slot, p = _approved_journal(tmp_path)
    args = dict(comment_id=9, request_id="req-1",
                original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    path, = (tmp_path / "private").glob("challenge-update-*.json")
    entry = json.loads(path.read_text())
    path.write_text(json.dumps(entry, indent=2))
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.release_challenge_update_claim(slot, **args, reason="x-refused")
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.claim_challenge_update_once(slot, **args)
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.read_challenge_update(slot)


def test_runner_unavailable_shape_statuses_and_task_id(tmp_path, monkeypatch, capsys):
    saved = _runner_env(monkeypatch, tmp_path)
    monkeypatch.setattr(runner, "decide_from_owner_review_comment",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError()))
    out = tmp_path / "out.json"
    assert runner.main(["--action", "reject", "--slot", "s",
                        "--owner-comment-id", "1", "--output", str(out)]) == 1
    assert saved[-1][1] == {"status": "blocked",
        "reason_code": "challenge-update-unavailable",
        "write_attempts": 0, "readback_verified": False}
    for status, code in (("verified-existing", 0), ("verified-write", 0),
                         ("uncertain", 1), ("blocked", 1)):
        monkeypatch.setattr(runner, "publish_approved_challenge",
                            lambda *a, _s=status, **kw: {"status": _s})
        event_file = tmp_path / "event.json"
        event_file.write_text("{}")
        assert runner.main(["--action", "publish", "--slot", "s",
                            "--owner-event", str(event_file),
                            "--output", str(out)]) == code, status
    # Journal construction identity is exact.
    from agent_os_execution_service.ckr6_production import journal as journal_mod
    seen = {}
    real = journal_mod.FileTaskRequestJournal
    monkeypatch.setattr(journal_mod, "FileTaskRequestJournal",
                        lambda directory, task_id: seen.update(
                            directory=directory, task_id=task_id) or
                        real(directory, task_id=task_id))
    monkeypatch.setattr(runner, "decide_from_owner_review_comment",
                        lambda *a, **kw: "decided")
    assert runner.main(["--action", "reject", "--slot", "s",
                        "--owner-comment-id", "1", "--output", str(out)]) == 0
    assert seen == {"directory": str(tmp_path),
                    "task_id": "private-lesson-challenge"}
    with pytest.raises(SystemExit) as excinfo:
        runner.main(["--help"])
    assert excinfo.value.code == 0
    help_text = capsys.readouterr().out
    for choice in ("inspect", "approve", "reject", "revoke", "publish"):
        assert choice in help_text
    # Unset data-source env forwards the empty default to the reader.
    os.chmod(tmp_path, 0o700)
    monkeypatch.delenv(runner.DATA_SOURCE_ENV, raising=False)
    captured = {}
    monkeypatch.setattr(runner, "_PrivateChallengeReader",
                        lambda source: captured.update(source=source) or "r")
    monkeypatch.setattr(runner, "private_review_preview",
                        lambda *a, **kw: {"slot": "s"})
    assert runner.main(["--action", "inspect", "--slot", "s",
                        "--output", str(out)]) == 0
    assert captured == {"source": ""}


def test_challenge_entry_boundaries_exact(tmp_path):
    j = journal(tmp_path)
    for index, change in enumerate(({"agent_id": "x"},
                                    {"task_evidence_refs": ["x"]},
                                    {"currentness": "stale"},
                                    {"currentness": "unverifiable"})):
        sub = journal(tmp_path / str(index))
        sub.stage_lesson_challenges(REQUEST, (proposal(**change),))
        assert len(sub.lesson_challenge_page()[0]) == 1, change
    with pytest.raises(JournalUnavailable, match="^lesson-challenge-invalid$"):
        j.stage_lesson_challenges(REQUEST, (["not-a-dict"],))
    with pytest.raises(JournalUnavailable, match="^lesson-challenge-invalid$"):
        j.stage_lesson_challenges(REQUEST, (proposal(packet_id={"set"}),))


def test_reconcile_audit_receipt_exact_and_recorded_claim(tmp_path, monkeypatch):
    j, slot, ev, client = _recorded(tmp_path / "rec", monkeypatch)
    saved = j.read_challenge_update(slot)
    assert j.claim_challenge_update_once(
        slot, comment_id=saved["comment_id"], request_id=saved["request_id"],
        original_revision=saved["original_revision"]) == "recorded"
    j2, slot2, ev2, client2 = prepare(tmp_path / "amb", monkeypatch)
    from test_ckr2_challenge_revision import GUIDANCE, REQUEST_ID, REVISION, _prop
    assert j2.claim_challenge_update_once(
        slot2, comment_id=100, request_id=REQUEST_ID,
        original_revision=REVISION) == "claimed"
    client2.page["properties"]["What To Do Next Time"] = _prop(
        "What To Do Next Time", GUIDANCE)
    client2.page["last_edited_time"] = "2026-12-29T00:00:00.000Z"
    result = run(j2, slot2, ev2, client2)
    assert result["reason_code"] == "challenge-update-reconciled"
    saved2 = j2.read_challenge_update(slot2)
    audit = saved2["audit"]
    assert audit["owner_comment_id"] == 100
    assert audit["dormant_required"] is False
    assert audit["lesson_id"] == "LL-93"
    assert audit["original_revision"] == REVISION
    assert audit["before"] == {"What To Do Next Time": None}
    assert audit["after"] == {"What To Do Next Time": GUIDANCE}
    assert audit["reconciled"] is True
    assert set(audit) >= {"proposal_sha256", "page_id", "source_id",
                          "source_refs", "source_preview_digest"}
    assert saved2["receipt"]["request_id"] == REQUEST_ID
    assert saved2["receipt"]["status"] == "persisted"


def test_grant_expired_and_shape_exact_codes(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path / "exp", monkeypatch)
    monkeypatch.setattr(challenge_revision, "verify_review_comment",
                        lambda *a, **kw: "github-comment:101")
    result = run(j, slot, ev, client, now=NOW + timedelta(hours=25))
    assert result["reason_code"] == "challenge-grant-expired", result
    assert client.calls.count("write") == 0
    cases = [
        (lambda e: e.pop("repository"), "challenge-grant-invalid-transport"),
        (lambda e: e["issue"].update(number=True),
         "challenge-grant-invalid-owner-comment"),
        (lambda e: e["comment"].pop("user"),
         "challenge-grant-invalid-owner-comment"),
        (lambda e: e["comment"].update(body=None),
         "challenge-grant-invalid-owner-command"),
    ]
    for index, (mutate, code) in enumerate(cases):
        sub = tmp_path / f"g{index}"
        sub.mkdir()
        result, client = _grant_result(sub, monkeypatch, mutate)
        assert result["reason_code"] == code, (index, result)
        assert client.calls.count("write") == 0
    result, client = _grant_result(
        tmp_path / "canon", monkeypatch,
        mutate_canonical=lambda path, v: {**v, "pull_request": {}}
        if path == "/issues/4518" else v)
    assert result["reason_code"] == "challenge-grant-owner-comment-changed"


def test_recorded_replay_proof_kwargs_exact(tmp_path, monkeypatch):
    j, slot, ev, client = _recorded(tmp_path, monkeypatch)
    seen = {}
    def proof(receipt, factory, **kw):
        seen.update(receipt_status=receipt["status"], **kw)
        return {"read_performed": True, "status": "verified-current-state"}
    monkeypatch.setattr(challenge_revision, "verify_persisted_write", proof)
    assert run(j, slot, ev, client)["status"] == "verified-existing"
    saved = j.read_challenge_update(slot)
    assert seen["expected_request_id"] == saved["request_id"]
    assert seen["require_independent_read"] is True
    assert seen["expected_source_id"] == saved["audit"]["source_id"]
    assert seen["require_dormant"] is False
    # Unchanged receipt requires the no-new-write proof status.
    _tamper_update(tmp_path, lambda e: e["receipt"].update(status="unchanged"))
    monkeypatch.setattr(challenge_revision, "verify_persisted_write",
                        lambda *a, **kw: {"read_performed": True,
                                          "status": "verified-current-state"})
    assert run(j, slot, ev, client)["reason_code"] == \
        "challenge-update-replay-readback-unconfirmed"
    monkeypatch.setattr(challenge_revision, "verify_persisted_write",
                        lambda *a, **kw: {"read_performed": True,
                                          "status": "no-new-write"})
    assert run(j, slot, ev, client)["status"] == "verified-existing"


def test_release_readback_canonical_required(tmp_path, monkeypatch):
    j, slot, p = _approved_journal(tmp_path)
    args = dict(comment_id=9, request_id="req-1",
                original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    original_write = j._write
    def pretty_write(name, entry):
        original_write(name, entry)
        path, = (tmp_path / "private").glob("challenge-update-*.json")
        path.write_text(json.dumps(entry, indent=2))
    monkeypatch.setattr(j, "_write", pretty_write)
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.release_challenge_update_claim(slot, **args, reason="x-refused")


def test_runner_argparse_and_event_boundary_exact(tmp_path, monkeypatch, capsys):
    saved = _runner_env(monkeypatch, tmp_path)
    out = tmp_path / "out.json"
    with pytest.raises(SystemExit) as excinfo:
        runner.main(["--slot", "s", "--output", str(out)])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit):
        runner.main(["--help"])
    assert "Private opt-in host adapter" in capsys.readouterr().out
    seen = {}
    monkeypatch.setattr(runner, "publish_approved_challenge",
                        lambda j, slot, ev, **kw: seen.update(
                            journal=j, slot=slot) or {"status": "blocked"})
    event_file = tmp_path / "event.json"
    payload = json.dumps({"pad": ""})
    payload = json.dumps({"pad": "x" * (runner.MAX_EVENT_BYTES - len(payload))})
    assert len(payload.encode()) == runner.MAX_EVENT_BYTES
    event_file.write_text(payload)
    assert runner.main(["--action", "publish", "--slot", "s",
                        "--owner-event", str(event_file),
                        "--output", str(out)]) == 1
    assert seen["journal"] is not None and seen["slot"] == "s"
    assert runner.main(["--action", "publish", "--slot", "s",
                        "--owner-event", str(event_file),
                        "--owner-comment-id", "3",
                        "--output", str(out)]) == 1
    assert saved[-1][1]["reason_code"] == "challenge-update-invalid-arguments"


def test_reconcile_receipt_reason_and_proof_kwargs(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    from test_ckr2_challenge_revision import GUIDANCE, REQUEST_ID, REVISION, _prop
    assert j.claim_challenge_update_once(
        slot, comment_id=100, request_id=REQUEST_ID,
        original_revision=REVISION) == "claimed"
    client.page["properties"]["What To Do Next Time"] = _prop(
        "What To Do Next Time", GUIDANCE)
    client.page["last_edited_time"] = "2026-12-29T00:00:00.000Z"
    seen = {}
    def proof(receipt, factory, **kw):
        seen.update(receipt=dict(receipt), **kw)
        return {"read_performed": True, "status": "verified-current-state"}
    monkeypatch.setattr(challenge_revision, "verify_persisted_write", proof)
    result = run(j, slot, ev, client)
    assert result["reason_code"] == "challenge-update-reconciled"
    assert seen["receipt"]["reason_code"] == "challenge-update-reconciled"
    assert seen["receipt"]["write_attempts"] == 1
    assert seen["receipt"]["readback_verified"] is True
    assert seen["expected_request_id"] == REQUEST_ID
    assert seen["require_independent_read"] is True
    assert seen["require_dormant"] is False
    assert seen["expected_source_id"] == j.read_challenge_update(slot)["audit"]["source_id"]


def test_claim_readback_canonical_required(tmp_path, monkeypatch):
    j, slot, p = _approved_journal(tmp_path)
    args = dict(comment_id=9, request_id="req-1",
                original_revision=p["source_revision"])
    original_write = j._write
    def pretty_write(name, entry):
        original_write(name, entry)
        if name.startswith("challenge-update-"):
            path, = (tmp_path / "private").glob("challenge-update-*.json")
            path.write_text(json.dumps(entry, indent=2))
    monkeypatch.setattr(j, "_write", pretty_write)
    with pytest.raises(JournalUnavailable, match="^journal-entry-corrupt$"):
        j.claim_challenge_update_once(slot, **args)
