"""POS-OTHER survivor killers for PR #4519 (mutmut CI is the oracle).

Exact result dicts, anchored reason codes, boundary values, recording-env
defaults and exact kwargs to fakes for dispatch_owner_comment,
stage_lesson_challenges, claim_challenge_update_once, _reconcile_claimed,
plus the pos0 functions challenge_sink_from_env, lesson_challenge_page and
_recorded_replay. Every ``or`` guard is exercised with exactly one failing
condition so an ``or`` -> ``and`` mutant changes the outcome.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ckr2_challenge_journal import journal, proposal  # sibling helpers
from test_ckr2_challenge_revision import prepare, reader_for, run
from test_ckr2_challenge_wiring import env as wiring_env

from agent_os_execution_service.ckr6_production import journal as journal_module
from agent_os_execution_service.ckr6_production.challenge_wiring import (
    JOURNAL_ENV, MODE_ENV, POLICY_ENV, ChallengeWiringInvalid,
    challenge_sink_from_env, dispatch_owner_comment,
)
from agent_os_execution_service.ckr6_production.journal import (
    FileTaskRequestJournal, JournalUnavailable,
)
from scripts.agent_os_notion_lessons_write import challenge_revision

REPO = "Blummer92/agent-os"
REQUEST = SimpleNamespace(repository=REPO, issue_number=4518)
FIELD = "What To Do Next Time"
SLOT = "lesson-challenge-" + "a" * 64
REF = "https://github.com/Blummer92/agent-os/issues/4518"
_OMITTED = object()


class RecordingEnv(dict):
    """Env mapping that records every .get key and exact default."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = []

    def get(self, key, default=_OMITTED):
        self.calls.append(
            (key, "<omitted>" if default is _OMITTED else default))
        return super().get(key, None if default is _OMITTED else default)


class FakeJournal:
    def __init__(self, record_error=None):
        self.record_calls = []
        self._record_error = record_error

    def record_challenge_update(self, slot, *, receipt, audit):
        self.record_calls.append((slot, receipt, audit))
        if self._record_error is not None:
            raise self._record_error
        return "recorded"


def _digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _approved(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("staged",)
    (slot,), more = j.lesson_challenge_page()
    assert more is False
    assert j.decide_lesson_challenge(
        slot, expected_proposal_sha256=_digest(p),
        decision="approved", reviewer="owner") == "decided"
    return j, slot, p


# --- dispatch_owner_comment -------------------------------------------------

def _dispatch_fakes(monkeypatch, *, decide_result="decided",
                    publish_result=None, decide_error=None):
    seen = {"decide": [], "publish": []}

    def decide(journal_arg, slot, *, comment_id, decision):
        seen["decide"].append({
            "journal": journal_arg, "slot": slot,
            "comment_id": comment_id, "decision": decision})
        if decide_error is not None:
            raise decide_error
        return decide_result

    def publish(journal_arg, slot, event, *, context, policy,
                client_factory, independent_factory):
        seen["publish"].append({
            "journal": journal_arg, "slot": slot, "event": event,
            "context": context, "policy": policy,
            "client_factory": client_factory,
            "independent_factory": independent_factory})
        return publish_result or {
            "status": "verified-write",
            "reason_code": "independent-exact-readback-confirmed",
            "write_attempts": 1, "readback_verified": True,
            "activation_authorized": False,
            "usage_count_authorized": False}

    monkeypatch.setattr(
        challenge_revision, "decide_from_owner_review_comment", decide)
    monkeypatch.setattr(
        challenge_revision, "publish_approved_challenge", publish)
    return seen


def _assert_journal_arg(tmp_path, journal_arg):
    assert type(journal_arg) is FileTaskRequestJournal
    assert journal_arg._dir == str(tmp_path / "private")
    assert journal_arg._task_id == "private-lesson-challenge"


def test_dispatch_write_missing_env_keys_default_exact(tmp_path, monkeypatch):
    seen = _dispatch_fakes(monkeypatch)
    env = RecordingEnv({
        MODE_ENV: "request-review",
        JOURNAL_ENV: str(tmp_path / "private"),
    })
    def client_factory(_id):
        return None

    def independent_factory(_id):
        return None
    event = {"comment": {"id": 78, "body":
             "/agent-os lesson-challenge-write slot-2 dig req-1 LL-93 rev-1"}}
    assert dispatch_owner_comment(
        event, env, client_factory=client_factory,
        independent_factory=independent_factory) == {
        "state": "verified-write", "status": "verified-write",
        "reason_code": "independent-exact-readback-confirmed",
        "write_attempts": 1, "readback_verified": True,
        "activation_authorized": False, "usage_count_authorized": False}
    (call,) = seen["publish"]
    _assert_journal_arg(tmp_path, call["journal"])
    assert call["slot"] == "slot-2"
    assert call["event"] is event
    assert call["context"] == {
        "event_name": "", "ref": "", "workflow_ref": "", "run_attempt": ""}
    assert call["policy"] == "off"
    assert call["client_factory"] is client_factory
    assert call["independent_factory"] is independent_factory
    assert seen["decide"] == []
    assert env.calls == [
        (MODE_ENV, "off"), (JOURNAL_ENV, ""), (POLICY_ENV, "off"),
        ("GITHUB_EVENT_NAME", ""), ("GITHUB_REF", ""),
        ("GITHUB_WORKFLOW_REF", ""), ("GITHUB_RUN_ATTEMPT", "")]


def test_dispatch_write_present_env_values_exact(tmp_path, monkeypatch):
    seen = _dispatch_fakes(monkeypatch, publish_result={
        "status": "blocked", "reason_code": "challenge-update-policy-off",
        "write_attempts": 0, "readback_verified": False,
        "activation_authorized": False, "usage_count_authorized": False})
    env = RecordingEnv(wiring_env(tmp_path, policy="preauthorized"))
    env.update({"GITHUB_WORKFLOW_REF": "wf-ref", "GITHUB_RUN_ATTEMPT": "1"})
    event = {"comment": {"id": 79, "body":
             "/agent-os lesson-challenge-write slot-3 dig req-2 LL-93 rev-2"}}
    assert dispatch_owner_comment(event, env) == {
        "state": "blocked", "status": "blocked",
        "reason_code": "challenge-update-policy-off", "write_attempts": 0,
        "readback_verified": False, "activation_authorized": False,
        "usage_count_authorized": False}
    (call,) = seen["publish"]
    assert call["context"] == {
        "event_name": "issue_comment", "ref": "refs/heads/main",
        "workflow_ref": "wf-ref", "run_attempt": "1"}
    assert call["policy"] == "preauthorized"
    assert call["client_factory"] is None
    assert call["independent_factory"] is None


@pytest.mark.parametrize("decision,policy,outcome", [
    ("approved", "ask-owner", "decided"),
    ("approved", "preauthorized", "verified-existing"),
    ("rejected", "off", "decided"),
    ("revoked", "off", "decided"),
    ("rejected", "preauthorized", "verified-existing"),
    ("revoked", "ask-owner", "decided"),
])
def test_dispatch_review_decisions_exact(tmp_path, monkeypatch,
                                         decision, policy, outcome):
    seen = _dispatch_fakes(monkeypatch, decide_result=outcome)
    env = RecordingEnv(wiring_env(tmp_path, policy=policy))
    event = {"comment": {"id": 101, "body":
             f"/agent-os lesson-review slot-1 digest-1 {decision}"}}
    assert dispatch_owner_comment(event, env) == {
        "state": outcome, "reason_code": "owner-review-verified",
        "write_attempts": 0}
    (call,) = seen["decide"]
    _assert_journal_arg(tmp_path, call["journal"])
    assert call["slot"] == "slot-1"
    assert call["comment_id"] == 101
    assert call["decision"] == decision
    assert seen["publish"] == []
    assert env.calls == [
        (MODE_ENV, "off"), (JOURNAL_ENV, ""), (POLICY_ENV, "off")]


def test_dispatch_review_revoked_policy_missing_defaults_off(
        tmp_path, monkeypatch):
    seen = _dispatch_fakes(monkeypatch)
    env = RecordingEnv({MODE_ENV: "request-review",
                        JOURNAL_ENV: str(tmp_path / "private")})
    event = {"comment": {"id": 102, "body":
             "/agent-os lesson-review slot-1 digest-1 revoked"}}
    assert dispatch_owner_comment(event, env) == {
        "state": "decided", "reason_code": "owner-review-verified",
        "write_attempts": 0}
    assert seen["decide"][0]["decision"] == "revoked"
    assert env.calls == [
        (MODE_ENV, "off"), (JOURNAL_ENV, ""), (POLICY_ENV, "off")]


@pytest.mark.parametrize("policy", [None, "off", "bogus", "OFF", ""])
def test_dispatch_approved_policy_gate_exact(tmp_path, monkeypatch, policy):
    seen = _dispatch_fakes(monkeypatch)
    values = wiring_env(tmp_path)
    if policy is None:
        del values[POLICY_ENV]
    else:
        values[POLICY_ENV] = policy
    env = RecordingEnv(values)
    event = {"comment": {"id": 103, "body":
             "/agent-os lesson-review slot-1 digest-1 approved"}}
    assert dispatch_owner_comment(event, env) == {
        "state": "blocked", "reason_code": "challenge-update-policy-off",
        "write_attempts": 0}
    assert seen["decide"] == [] and seen["publish"] == []


@pytest.mark.parametrize("body", [
    "/agent-os lesson-review slot-1  digest-1 approved",
    "/agent-os lesson-review slot-1 digest-1  approved",
    "/agent-os lesson-review  slot-1 digest-1 approved",
    "/agent-os lesson-review slot-1 digest-1 approved ",
    "/agent-os lesson-review slot-1\tdigest-1\tapproved",
    "/agent-os lesson-review slot-1 digest-1",
    "/agent-os lesson-review slot-1 digest-1 approved extra",
    "/agent-os lesson-review slot-1 digest-1 bogus",
    "/agent-os lesson-review slot-1 digest-1 Approved",
    "/agent-os lesson-review slot-1 digest-1 REVOKED",
])
def test_dispatch_review_command_split_exact(tmp_path, monkeypatch, body):
    seen = _dispatch_fakes(monkeypatch)
    event = {"comment": {"id": 104, "body": body}}
    assert dispatch_owner_comment(
        event, wiring_env(tmp_path, policy="preauthorized")) == {
        "state": "blocked", "reason_code": "challenge-review-command-invalid",
        "write_attempts": 0}
    assert seen["decide"] == [] and seen["publish"] == []


@pytest.mark.parametrize("body", [
    "/agent-os lesson-challenge-write slot-2  dig req-1 LL-93 rev-1",
    "/agent-os lesson-challenge-write  slot-2 dig req-1 LL-93 rev-1",
    "/agent-os lesson-challenge-write slot-2 dig req-1 LL-93 rev-1 ",
    "/agent-os lesson-challenge-write slot-2\tdig\treq-1\tLL-93\trev-1",
    "/agent-os lesson-challenge-write slot-2 dig req-1 LL-93",
    "/agent-os lesson-challenge-write slot-2 dig req-1 LL-93 rev-1 extra",
])
def test_dispatch_write_command_split_exact(tmp_path, monkeypatch, body):
    seen = _dispatch_fakes(monkeypatch)
    event = {"comment": {"id": 105, "body": body}}
    assert dispatch_owner_comment(
        event, wiring_env(tmp_path, policy="preauthorized")) == {
        "state": "blocked",
        "reason_code": "challenge-owner-grant-unverified",
        "write_attempts": 0}
    assert seen["decide"] == [] and seen["publish"] == []


@pytest.mark.parametrize("error,reason", [
    (RuntimeError("decide-boom-42"), "decide-boom-42"),
    (ValueError(""), ""),
])
def test_dispatch_decide_exception_exact_blocked(
        tmp_path, monkeypatch, error, reason):
    seen = _dispatch_fakes(monkeypatch, decide_error=error)
    event = {"comment": {"id": 106, "body":
             "/agent-os lesson-review slot-1 digest-1 rejected"}}
    assert dispatch_owner_comment(
        event, wiring_env(tmp_path, policy="off")) == {
        "state": "blocked", "reason_code": reason, "write_attempts": 0}
    assert len(seen["decide"]) == 1 and seen["publish"] == []


@pytest.mark.parametrize("event", [
    "nope", None, {}, {"comment": None}, {"comment": "x"},
    {"comment": {}}, {"comment": {"body": None}},
    {"comment": {"body": 7}}, {"comment": {"body": "hello"}},
    {"comment": {"body": "/agent-os lesson-review"}},
    {"comment": {"body": "/agent-os lesson-reviewx s d approved"}},
    {"comment": {"body": "/agent-os lesson-challenge-write"}},
    {"comment": {"body": " /agent-os lesson-review s d approved"}},
])
def test_dispatch_ignored_exact(tmp_path, monkeypatch, event):
    seen = _dispatch_fakes(monkeypatch)
    assert dispatch_owner_comment(event, wiring_env(tmp_path)) == {
        "state": "ignored", "write_attempts": 0}
    assert seen["decide"] == [] and seen["publish"] == []
    # A string body reaches journal construction before the prefix check;
    # a non-string body is ignored before the journal is touched.
    comment = event.get("comment") if type(event) is dict else None
    body = comment.get("body") if type(comment) is dict else None
    assert (tmp_path / "private").exists() is (type(body) is str)


@pytest.mark.parametrize("values", [
    {}, {MODE_ENV: "off"},
    {MODE_ENV: "off", JOURNAL_ENV: "relative/dir"},
])
def test_dispatch_disabled_exact(tmp_path, monkeypatch, values):
    seen = _dispatch_fakes(monkeypatch)
    env = RecordingEnv(values)
    event = {"comment": {"id": 107, "body":
             "/agent-os lesson-review slot-1 digest-1 approved"}}
    assert dispatch_owner_comment(event, env) == {
        "state": "disabled", "write_attempts": 0}
    assert seen["decide"] == [] and seen["publish"] == []
    assert env.calls == [(MODE_ENV, "off")]
    assert not (tmp_path / "private").exists()


# --- stage_lesson_challenges ------------------------------------------------

@pytest.mark.parametrize("proposals", [
    [], (), "x", None, {"packet_id": "packet-1"},
])
def test_stage_non_tuple_or_empty_exact(tmp_path, proposals):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-invalid$"):
        j.stage_lesson_challenges(REQUEST, proposals)
    assert j.lesson_challenge_page() == ((), False)


def test_stage_list_and_tuple_subclass_rejected_exact(tmp_path):
    j = journal(tmp_path)
    p = proposal()

    class ProposalTuple(tuple):
        pass

    for proposals in ([p], ProposalTuple((p,))):
        with pytest.raises(JournalUnavailable,
                           match="^lesson-challenge-invalid$"):
            j.stage_lesson_challenges(REQUEST, proposals)
    assert j.lesson_challenge_page() == ((), False)


@pytest.mark.parametrize("request_arg", [
    SimpleNamespace(repository="wrong/repo"),
    SimpleNamespace(repository=None),
    SimpleNamespace(),  # no repository attribute at all
    None,
])
def test_stage_request_mismatch_exact(tmp_path, request_arg):
    j = journal(tmp_path)
    with pytest.raises(
            JournalUnavailable,
            match="^lesson-challenge-request-mismatch$"):
        j.stage_lesson_challenges(request_arg, (proposal(),))
    assert j.lesson_challenge_page() == ((), False)


@pytest.mark.parametrize("second", [
    {},
    {"proposed_guidance": "Different guidance"},
    {"concern": "Different concern"},
])
def test_stage_duplicate_slot_conflict_exact(tmp_path, second):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-conflict$"):
        j.stage_lesson_challenges(REQUEST, (proposal(), proposal(**second)))
    assert j.lesson_challenge_page() == ((), False)


def test_stage_saved_conflict_exact_and_atomic(tmp_path):
    j = journal(tmp_path)
    assert j.stage_lesson_challenges(REQUEST, (proposal(),)) == ("staged",)
    (slot,), _ = j.lesson_challenge_page()
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-conflict$"):
        j.stage_lesson_challenges(
            REQUEST,
            (proposal(packet_id="packet-2"),
             proposal(proposed_guidance="Different guidance")))
    assert j.lesson_challenge_page() == ((slot,), False)


def _stage_with_readback(tmp_path, monkeypatch, verified, *, saved=None):
    j = journal(tmp_path)
    p = proposal()
    slot = FileTaskRequestJournal._challenge_slot(p)
    reads = [saved, verified]
    writes, syncs = [], []
    monkeypatch.setattr(
        j, "_read_challenge_locked", lambda _slot: reads.pop(0))
    monkeypatch.setattr(
        j, "_write", lambda key, entry: writes.append((key, entry)))
    monkeypatch.setattr(j, "_sync_directory", lambda: syncs.append(True))
    return j, p, slot, writes, syncs


@pytest.mark.parametrize("status", [
    "pending", "approved", "rejected", "revoked"])
def test_stage_readback_each_review_status_accepted(
        tmp_path, monkeypatch, status):
    p = proposal()
    slot = FileTaskRequestJournal._challenge_slot(p)
    verified = {"proposal": p, "key": slot, "review_status": status}
    j, _p, _slot, writes, syncs = _stage_with_readback(
        tmp_path, monkeypatch, verified)
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("staged",)
    assert writes == [(slot, {
        "version": 1, "key": slot, "state": "pending", "proposal": p,
        "review_status": "pending"})]
    assert syncs == [True]


@pytest.mark.parametrize("verified", [
    None,
    {"proposal": proposal(concern="Other concern"),
     "key": SLOT, "review_status": "pending"},
    {"proposal": proposal(), "key": "lesson-challenge-" + "0" * 64,
     "review_status": "pending"},
    {"proposal": proposal(), "key": SLOT, "review_status": "bogus"},
    {"proposal": proposal(), "key": SLOT, "review_status": None},
])
def test_stage_readback_single_failure_exact(tmp_path, monkeypatch, verified):
    # SLOT is not the real slot for proposal(); fix the key-only cases so
    # exactly one readback condition fails in each variant.
    p = proposal()
    slot = FileTaskRequestJournal._challenge_slot(p)
    assert slot != "lesson-challenge-" + "0" * 64
    if verified is not None and verified["key"] == SLOT:
        verified = {**verified, "key": slot}
    j, _p, _slot, writes, syncs = _stage_with_readback(
        tmp_path, monkeypatch, verified)
    with pytest.raises(
            JournalUnavailable,
            match="^lesson-challenge-readback-unconfirmed$"):
        j.stage_lesson_challenges(REQUEST, (p,))
    assert writes == [(slot, {
        "version": 1, "key": slot, "state": "pending", "proposal": p,
        "review_status": "pending"})]
    assert syncs == [True]


def test_stage_verified_existing_rejected_no_write(tmp_path, monkeypatch):
    p = proposal()
    slot = FileTaskRequestJournal._challenge_slot(p)
    saved = {"version": 1, "key": slot, "state": "pending", "proposal": p,
             "review_status": "rejected", "reviewer": "owner"}
    j, _p, _slot, writes, syncs = _stage_with_readback(
        tmp_path, monkeypatch, saved, saved=saved)
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("verified-existing",)
    assert writes == [] and syncs == [True]


def test_stage_rejected_replay_and_mixed_statuses_exact(tmp_path):
    j = journal(tmp_path)
    first, second = proposal(), proposal(packet_id="packet-2")
    assert j.stage_lesson_challenges(REQUEST, (first,)) == ("staged",)
    (slot,), _ = j.lesson_challenge_page()
    assert j.decide_lesson_challenge(
        slot, expected_proposal_sha256=_digest(first),
        decision="rejected", reviewer="owner") == "decided"
    assert j.stage_lesson_challenges(REQUEST, (first,)) == (
        "verified-existing",)
    assert j.read_lesson_challenge(slot)["review_status"] == "rejected"
    assert j.stage_lesson_challenges(REQUEST, (second, first)) == (
        "staged", "verified-existing")
    assert j.stage_lesson_challenges(REQUEST, (first, second)) == (
        "verified-existing", "verified-existing")
    slots, more = j.lesson_challenge_page()
    assert more is False and len(slots) == 2 and slot in slots


def test_stage_invalid_proposal_exact_code(tmp_path):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-invalid$"):
        j.stage_lesson_challenges(
            REQUEST, (proposal(review_required=False),))
    assert j.lesson_challenge_page() == ((), False)


# --- claim_challenge_update_once --------------------------------------------

def test_claim_comment_id_one_boundary_exact(tmp_path):
    j, slot, p = _approved(tmp_path)
    args = dict(comment_id=1, request_id="req-1",
                original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    assert j.read_challenge_update(slot) == {
        "version": 1,
        "key": "challenge-update-" + slot[len("lesson-challenge-"):],
        "state": "claimed", "challenge_slot": slot, "comment_id": 1,
        "request_id": "req-1", "original_revision": p["source_revision"]}
    assert j.claim_challenge_update_once(slot, **args) == "uncertain"


@pytest.mark.parametrize("comment_id", [0, -1, True, "1", 1.0, None])
def test_claim_invalid_comment_id_exact(tmp_path, comment_id):
    j, slot, p = _approved(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-grant-invalid$"):
        j.claim_challenge_update_once(
            slot, comment_id=comment_id, request_id="req-1",
            original_revision=p["source_revision"])
    assert j.read_challenge_update(slot) is None


@pytest.mark.parametrize("tamper", ["extra-key", "missing-key"])
def test_claim_released_key_set_conflict_exact(tmp_path, tamper):
    j, slot, p = _approved(tmp_path)
    args = dict(comment_id=1, request_id="req-1",
                original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    assert j.release_challenge_update_claim(
        slot, **args, reason="challenge-review-revoked") == "released"
    path, = (tmp_path / "private").glob("challenge-update-*.json")
    entry = json.loads(path.read_text())
    if tamper == "extra-key":
        entry["surprise"] = True
    else:
        del entry["request_id"]
    path.write_text(json.dumps(
        entry, sort_keys=True, separators=(",", ":")))
    with pytest.raises(JournalUnavailable,
                       match="^challenge-update-conflict$"):
        j.claim_challenge_update_once(slot, **args)
    assert j.read_challenge_update(slot)["state"] == "released"


def test_claim_released_reclaim_new_grant_exact(tmp_path):
    j, slot, p = _approved(tmp_path)
    args = dict(comment_id=1, request_id="req-1",
                original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    assert j.release_challenge_update_claim(
        slot, **args, reason="challenge-review-revoked") == "released"
    fresh = dict(comment_id=2, request_id="req-2",
                 original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **fresh) == "claimed"
    saved = j.read_challenge_update(slot)
    assert saved["comment_id"] == 2 and saved["request_id"] == "req-2"
    assert "release_reason" not in saved


# --- _reconcile_claimed ------------------------------------------------------

def _reconcile_setup(monkeypatch, *, entry=None, source=None, proof=None,
                     record_error=None, entry_error=None, source_error=None,
                     proof_error=None):
    p = proposal()
    prior = {"request_id": "req-42", "original_revision": "rev-old",
             "comment_id": 777, "state": "claimed", "challenge_slot": SLOT}
    reader = object()
    fake_journal = FakeJournal(record_error=record_error)
    calls = {"entry_for": [], "independent": [], "source": [], "proof": []}
    if entry is None:
        entry = {"target_lesson_id": p["lesson_id"],
                 "properties": {FIELD: p["proposed_guidance"]}}
    if source is None:
        source = ("page-1", "source-1", p["proposed_guidance"], "rev-new")
    if proof is None:
        proof = {"read_performed": True, "status": "verified-current-state"}

    def entry_for(request_id):
        calls["entry_for"].append(request_id)
        if entry_error is not None:
            raise entry_error
        return entry

    def independent_factory(request_id):
        calls["independent"].append(request_id)
        return reader

    def fake_source(reader_arg, **kwargs):
        calls["source"].append((reader_arg, kwargs))
        if source_error is not None:
            raise source_error
        return source

    def fake_proof(receipt, factory, **kwargs):
        calls["proof"].append((receipt, factory, kwargs))
        if proof_error is not None:
            raise proof_error
        return proof

    monkeypatch.setattr(challenge_revision, "entry_for", entry_for)
    monkeypatch.setattr(challenge_revision, "_source", fake_source)
    monkeypatch.setattr(
        challenge_revision, "verify_persisted_write", fake_proof)
    return p, prior, reader, fake_journal, calls, independent_factory


def _expected_receipt(p):
    return {"request_id": "req-42", "status": "persisted",
            "write_attempts": 1, "readback_verified": True,
            "reason_code": "challenge-update-reconciled",
            "page_id": "page-1", "lesson_id": p["lesson_id"],
            "revision": "rev-new"}


def _expected_audit(p, *, dormant, page_id="page-1", source_id="source-1",
                    original=None, reconciled=True):
    return {
        "proposal_sha256": challenge_revision._digest(p),
        "lesson_id": p["lesson_id"],
        "original_revision": p["source_revision"],
        "source_preview_digest": p["source_preview_digest"],
        "page_id": page_id, "source_id": source_id, "source_refs": [REF],
        "before": {FIELD: original},
        "after": {FIELD: p["proposed_guidance"]},
        "owner_comment_id": 777, "dormant_required": dormant,
        "reconciled": reconciled}


@pytest.mark.parametrize("policy,dormant", [
    ("preauthorized", True), ("ask-owner", False), ("off", False)])
def test_reconcile_happy_exact_kwargs_and_audit(
        monkeypatch, policy, dormant):
    p, prior, reader, fake_journal, calls, factory = _reconcile_setup(
        monkeypatch)
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy=policy,
        independent_factory=factory) == {
        "status": "verified-existing",
        "reason_code": "challenge-update-reconciled", "write_attempts": 1,
        "readback_verified": True, "activation_authorized": False,
        "usage_count_authorized": False}
    assert calls["entry_for"] == ["req-42"]
    assert calls["independent"] == ["req-42"]
    assert calls["source"] == [(reader, {
        "lesson_id": p["lesson_id"], "source_revision": None,
        "source_refs": (REF,), "require_dormant": dormant})]
    (receipt, proof_factory, proof_kwargs), = calls["proof"]
    assert receipt == _expected_receipt(p)
    assert proof_factory("anything") is reader
    assert proof_kwargs == {
        "expected_request_id": "req-42", "require_independent_read": True,
        "expected_source_id": "source-1", "require_dormant": dormant}
    assert fake_journal.record_calls == [
        (SLOT, _expected_receipt(p), _expected_audit(p, dormant=dormant))]


@pytest.mark.parametrize("entry", [
    {"target_lesson_id": "LL-999",
     "properties": {FIELD: "Confirm exact page"}},
    {"target_lesson_id": "LL-132",
     "properties": {FIELD: "Confirm exact page", "Extra": "x"}},
    {"target_lesson_id": "LL-132", "properties": {}},
    {"target_lesson_id": "LL-132",
     "properties": {FIELD: "Different guidance"}},
    {"target_lesson_id": "LL-999",
     "properties": {FIELD: "Different guidance", "Extra": "x"}},
])
def test_reconcile_entry_single_mismatch_returns_none(monkeypatch, entry):
    p, prior, _reader, fake_journal, calls, factory = _reconcile_setup(
        monkeypatch, entry=entry)
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy="preauthorized",
        independent_factory=factory) is None
    assert calls["entry_for"] == ["req-42"]
    assert calls["independent"] == [] and calls["source"] == []
    assert calls["proof"] == [] and fake_journal.record_calls == []


@pytest.mark.parametrize("source", [
    ("page-1", "source-1", "Different guidance", "rev-new"),
    ("page-1", "source-1", "Confirm exact page", "rev-old"),
    ("page-1", "source-1", "Different guidance", "rev-old"),
])
def test_reconcile_source_single_mismatch_returns_none(monkeypatch, source):
    p, prior, reader, fake_journal, calls, factory = _reconcile_setup(
        monkeypatch, source=source)
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy="preauthorized",
        independent_factory=factory) is None
    assert calls["source"] == [(reader, {
        "lesson_id": p["lesson_id"], "source_revision": None,
        "source_refs": (REF,), "require_dormant": True})]
    assert calls["proof"] == [] and fake_journal.record_calls == []


@pytest.mark.parametrize("proof", [
    {"read_performed": False, "status": "verified-current-state"},
    {"read_performed": True, "status": "no-new-write"},
    {"read_performed": 1, "status": "verified-current-state"},
    {"status": "verified-current-state"},
    {"read_performed": True},
    {},
])
def test_reconcile_proof_single_failure_returns_none(monkeypatch, proof):
    p, prior, _reader, fake_journal, calls, factory = _reconcile_setup(
        monkeypatch, proof=proof)
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy="preauthorized",
        independent_factory=factory) is None
    assert len(calls["proof"]) == 1
    assert calls["proof"][0][2]["require_dormant"] is True
    assert fake_journal.record_calls == []


@pytest.mark.parametrize("kwargs", [
    {"entry_error": KeyError("req-42")},
    {"source_error": RuntimeError("source-down")},
    {"proof_error": RuntimeError("proof-down")},
    {"record_error": RuntimeError("record-down")},
])
def test_reconcile_exceptions_return_none(monkeypatch, kwargs):
    p, prior, _reader, fake_journal, _calls, factory = _reconcile_setup(
        monkeypatch, **kwargs)
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy="ask-owner",
        independent_factory=factory) is None


def test_reconcile_prior_missing_request_id_returns_none(monkeypatch):
    p, prior, _reader, fake_journal, calls, factory = _reconcile_setup(
        monkeypatch)
    del prior["request_id"]
    assert challenge_revision._reconcile_claimed(
        fake_journal, SLOT, p, prior, policy="ask-owner",
        independent_factory=factory) is None
    assert calls["entry_for"] == [] and fake_journal.record_calls == []


# --- challenge_sink_from_env (pos0) ------------------------------------------

@pytest.mark.parametrize("values", [
    {}, {MODE_ENV: "off"}, {MODE_ENV: "off", JOURNAL_ENV: "relative/dir"},
    {JOURNAL_ENV: "/abs/dir"},
])
def test_sink_off_default_exact(tmp_path, values):
    env = RecordingEnv(values)
    assert challenge_sink_from_env(env) == ("off", None)
    assert env.calls == [(MODE_ENV, "off")]
    assert not (tmp_path / "private").exists()


@pytest.mark.parametrize("mode", ["on", "ON", "request_review", "", "off ",
                                  "request-review ", None])
def test_sink_unsupported_mode_exact(mode):
    env = RecordingEnv({MODE_ENV: mode})
    with pytest.raises(ChallengeWiringInvalid,
                       match="^lesson-challenge-mode-unsupported$"):
        challenge_sink_from_env(env)
    assert env.calls == [(MODE_ENV, "off")]


@pytest.mark.parametrize("values", [
    {MODE_ENV: "request-review"},
    {MODE_ENV: "request-review", JOURNAL_ENV: ""},
    {MODE_ENV: "request-review", JOURNAL_ENV: "relative/dir"},
    {MODE_ENV: "request-review", JOURNAL_ENV: "./private"},
])
def test_sink_journal_dir_required_exact(values):
    env = RecordingEnv(values)
    with pytest.raises(ChallengeWiringInvalid,
                       match="^lesson-challenge-journal-dir-required$"):
        challenge_sink_from_env(env)
    assert env.calls == [(MODE_ENV, "off"), (JOURNAL_ENV, "")]


def test_sink_lazy_stages_exact_and_replays(tmp_path):
    env = RecordingEnv(wiring_env(tmp_path))
    mode, sink = challenge_sink_from_env(env)
    assert mode == "request-review" and callable(sink)
    assert not (tmp_path / "private").exists()  # lazy: nothing touched yet
    p = proposal()
    assert sink(SimpleNamespace(repository=REPO), (p,)) is None
    assert (tmp_path / "private").is_dir()
    j = journal(tmp_path)
    (slot,), more = j.lesson_challenge_page()
    assert more is False
    saved = j.read_lesson_challenge(slot)
    assert saved["proposal"] == p and saved["review_status"] == "pending"
    assert sink(SimpleNamespace(repository=REPO), (p,)) is None
    assert j.lesson_challenge_page() == ((slot,), False)


def test_sink_stages_tuple_in_order(tmp_path):
    _mode, sink = challenge_sink_from_env(wiring_env(tmp_path))
    first, second = proposal(), proposal(packet_id="packet-2")
    assert sink(SimpleNamespace(repository=REPO), (first, second)) is None
    j = journal(tmp_path)
    slots, more = j.lesson_challenge_page()
    assert more is False and len(slots) == 2
    assert {j.read_lesson_challenge(s)["proposal"]["packet_id"]
            for s in slots} == {"packet-1", "packet-2"}


def test_sink_forwards_repository_and_proposals_exact(tmp_path):
    _mode, sink = challenge_sink_from_env(wiring_env(tmp_path))
    with pytest.raises(
            JournalUnavailable,
            match="^lesson-challenge-request-mismatch$"):
        sink(SimpleNamespace(repository="wrong/repo"), (proposal(),))
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-invalid$"):
        sink(SimpleNamespace(repository=REPO), [proposal()])
    with pytest.raises(AttributeError, match="repository"):
        sink(SimpleNamespace(), (proposal(),))
    assert journal(tmp_path).lesson_challenge_page() == ((), False)


def test_sink_reads_journal_dir_from_env_at_call_time(tmp_path):
    env = wiring_env(tmp_path)
    _mode, sink = challenge_sink_from_env(env)
    other = tmp_path / "other"
    env[JOURNAL_ENV] = str(other)
    assert sink(SimpleNamespace(repository=REPO), (proposal(),)) is None
    assert not (tmp_path / "private").exists()
    slots, more = FileTaskRequestJournal(
        str(other), task_id="check").lesson_challenge_page()
    assert len(slots) == 1 and more is False


# --- lesson_challenge_page (pos0) ---------------------------------------------

def _plant(tmp_path, names):
    j = journal(tmp_path)
    for name in names:
        (tmp_path / "private" / name).write_text("garbage-not-json")
    return j


def _slot_name(char):
    return "lesson-challenge-" + char * 64


def test_page_empty_and_filtering_ordering_exact(tmp_path):
    j = journal(tmp_path)
    assert j.lesson_challenge_page() == ((), False)
    assert j.lesson_challenge_page(limit=1) == ((), False)
    _plant(tmp_path, [
        _slot_name("c") + ".json", _slot_name("a") + ".json",
        _slot_name("b") + ".json",
        _slot_name("A") + ".json", _slot_name("g") + ".json",
        "lesson-challenge-" + "a" * 63 + ".json",
        "lesson-challenge-" + "a" * 65 + ".json",
        "challenge-update-" + "a" * 64 + ".json",
        _slot_name("d") + ".txt", _slot_name("e") + ".json.tmp",
        _slot_name("f") + ".JSON", "other.json",
    ])
    assert j.lesson_challenge_page() == (
        (_slot_name("a"), _slot_name("b"), _slot_name("c")), False)


def test_page_pagination_cursor_boundaries_exact(tmp_path):
    names = [_slot_name(c) for c in "abcde"]
    j = _plant(tmp_path, [name + ".json" for name in names])
    assert j.lesson_challenge_page(limit=5) == (tuple(names), False)
    assert j.lesson_challenge_page(limit=4) == (tuple(names[:4]), True)
    page1, more1 = j.lesson_challenge_page(limit=2)
    assert (page1, more1) == (tuple(names[:2]), True)
    page2, more2 = j.lesson_challenge_page(limit=2, after=page1[-1])
    assert (page2, more2) == (tuple(names[2:4]), True)
    page3, more3 = j.lesson_challenge_page(limit=2, after=page2[-1])
    assert (page3, more3) == ((names[4],), False)
    # Cursor is exclusive and need not exist on disk.
    assert j.lesson_challenge_page(after=names[4]) == ((), False)
    assert j.lesson_challenge_page(after=_slot_name("0")) == (
        tuple(names), False)
    assert j.lesson_challenge_page(after=_slot_name("f")) == ((), False)
    assert j.lesson_challenge_page(limit=1, after=names[0]) == (
        (names[1],), True)
    assert j.lesson_challenge_page(limit=128, after=names[3]) == (
        (names[4],), False)


def test_page_default_limit_is_128_exact(tmp_path):
    slots = [f"lesson-challenge-{index:064x}" for index in range(130)]
    j = _plant(tmp_path, [slot + ".json" for slot in slots])
    assert j.lesson_challenge_page() == (tuple(slots[:128]), True)
    assert j.lesson_challenge_page(limit=128) == (tuple(slots[:128]), True)
    assert j.lesson_challenge_page(limit=1) == ((slots[0],), True)
    assert j.lesson_challenge_page(limit=128, after=slots[127]) == (
        tuple(slots[128:]), False)
    assert j.lesson_challenge_page(limit=2, after=slots[126]) == (
        tuple(slots[127:129]), True)
    assert j.lesson_challenge_page(limit=2, after=slots[128]) == (
        (slots[129],), False)


@pytest.mark.parametrize("limit", [0, 129, -1, True, False, 1.0, "2", None])
def test_page_invalid_limit_exact(tmp_path, limit):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-invalid$"):
        j.lesson_challenge_page(limit=limit)


@pytest.mark.parametrize("after", [
    "", "not-a-slot", _slot_name("A"), _slot_name("g"),
    "lesson-challenge-" + "a" * 63, "lesson-challenge-" + "a" * 65,
    "challenge-update-" + "a" * 64, 123, b"lesson-challenge-" + b"a" * 64,
])
def test_page_invalid_after_exact(tmp_path, after):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable,
                       match="^lesson-challenge-invalid$"):
        j.lesson_challenge_page(after=after)


def test_page_scandir_failure_exact(tmp_path, monkeypatch):
    j = journal(tmp_path)

    def boom(_path):
        raise OSError("nope")

    monkeypatch.setattr(journal_module.os, "scandir", boom)
    with pytest.raises(
            JournalUnavailable,
            match="^lesson-challenge-discovery-unavailable$"):
        j.lesson_challenge_page()


# --- _recorded_replay (pos0) ---------------------------------------------------

def _replay_setup(monkeypatch, *, receipt_status="persisted",
                  proof=None, source=None):
    p = proposal()
    receipt = {"request_id": "req-42", "status": receipt_status,
               "write_attempts": 1, "readback_verified": True,
               "reason_code": "independent-exact-readback-confirmed",
               "page_id": "page-1", "lesson_id": p["lesson_id"],
               "revision": "rev-new"}
    audit = _expected_audit(p, dormant=True, original="Old guidance",
                            reconciled=False)
    prior = {"request_id": "req-42", "comment_id": 777,
             "original_revision": "rev-old", "state": "recorded",
             "challenge_slot": SLOT, "receipt": receipt, "audit": audit}
    reader = object()
    fake_journal = FakeJournal()
    calls = {"independent": [], "source": [], "proof": []}
    if proof is None:
        proof = {"read_performed": True,
                 "status": "verified-current-state"
                 if receipt_status == "persisted" else "no-new-write"}
    if source is None:
        source = ("page-1", "source-1", p["proposed_guidance"], "rev-new")

    def independent_factory(request_id):
        calls["independent"].append(request_id)
        return reader

    def fake_source(reader_arg, **kwargs):
        calls["source"].append((reader_arg, kwargs))
        return source

    def fake_proof(receipt_arg, factory, **kwargs):
        calls["proof"].append((receipt_arg, factory, kwargs))
        return proof

    monkeypatch.setattr(challenge_revision, "_source", fake_source)
    monkeypatch.setattr(
        challenge_revision, "verify_persisted_write", fake_proof)
    return p, prior, reader, fake_journal, calls, independent_factory


@pytest.mark.parametrize("receipt_status,policy,dormant", [
    ("persisted", "preauthorized", True),
    ("persisted", "ask-owner", False),
    ("unchanged", "preauthorized", True),
    ("unchanged", "off", False),
    ("persisted", "bogus", False),
])
def test_replay_happy_exact_kwargs_verified_existing(
        monkeypatch, receipt_status, policy, dormant):
    p, prior, reader, fake_journal, calls, factory = _replay_setup(
        monkeypatch, receipt_status=receipt_status)
    assert challenge_revision._recorded_replay(
        fake_journal, SLOT, p, prior, policy=policy,
        independent_factory=factory) == {
        "status": "verified-existing", "reason_code": "verified-existing",
        "write_attempts": 0, "readback_verified": True,
        "activation_authorized": False, "usage_count_authorized": False}
    assert calls["independent"] == ["req-42"]
    (receipt, proof_factory, proof_kwargs), = calls["proof"]
    assert receipt is prior["receipt"]
    assert proof_factory("anything") is reader
    assert proof_kwargs == {
        "expected_request_id": "req-42", "require_independent_read": True,
        "expected_source_id": "source-1", "require_dormant": dormant}
    assert calls["source"] == [(reader, {
        "lesson_id": p["lesson_id"], "source_revision": "rev-new",
        "source_refs": (REF,), "require_dormant": dormant})]
    assert fake_journal.record_calls == []


@pytest.mark.parametrize("receipt_status,proof", [
    ("persisted", {"read_performed": True, "status": "no-new-write"}),
    ("unchanged", {"read_performed": True,
                   "status": "verified-current-state"}),
    ("persisted", {"read_performed": False,
                   "status": "verified-current-state"}),
    ("persisted", {"read_performed": 1,
                   "status": "verified-current-state"}),
    ("unchanged", {"read_performed": True, "status": "bogus"}),
    ("persisted", {}),
])
def test_replay_proof_single_failure_exact(
        monkeypatch, receipt_status, proof):
    p, prior, _reader, fake_journal, calls, factory = _replay_setup(
        monkeypatch, receipt_status=receipt_status, proof=proof)
    with pytest.raises(
            challenge_revision.WriteBlocked,
            match="^challenge-update-replay-readback-unconfirmed$"):
        challenge_revision._recorded_replay(
            fake_journal, SLOT, p, prior, policy="preauthorized",
            independent_factory=factory)
    assert len(calls["proof"]) == 1 and calls["source"] == []
    assert fake_journal.record_calls == []


def _tamper_cases():
    def audit_field(field, value):
        return lambda prior: prior["audit"].__setitem__(field, value)

    return [
        pytest.param(lambda prior: prior.__setitem__("receipt", "x"),
                     id="receipt-not-dict"),
        pytest.param(lambda prior: prior.__setitem__("audit", []),
                     id="audit-not-dict"),
        pytest.param(audit_field("proposal_sha256", "0" * 64),
                     id="proposal-sha"),
        pytest.param(audit_field("lesson_id", "LL-999"), id="lesson-id"),
        pytest.param(audit_field("original_revision", "rev-other"),
                     id="original-revision"),
        pytest.param(audit_field("source_preview_digest", "b" * 64),
                     id="preview-digest"),
        pytest.param(audit_field("page_id", "page-2"), id="audit-page"),
        pytest.param(audit_field("source_id", 123), id="source-id-int"),
        pytest.param(audit_field("source_id", None), id="source-id-none"),
        pytest.param(audit_field("source_refs", []), id="refs-empty"),
        pytest.param(audit_field(
            "source_refs",
            ["https://github.com/Blummer92/agent-os/issues/9999"]),
            id="refs-other"),
        pytest.param(audit_field("source_refs", (REF,)), id="refs-tuple"),
        pytest.param(audit_field("after", {FIELD: "Different"}),
                     id="after-guidance"),
        pytest.param(audit_field(
            "after", {FIELD: "Confirm exact page", "Extra": "x"}),
            id="after-extra"),
        pytest.param(audit_field("after", {}), id="after-empty"),
        pytest.param(lambda prior: prior["receipt"].__delitem__("page_id"),
                     id="receipt-page-missing"),
        pytest.param(lambda prior: prior["receipt"].__setitem__(
            "page_id", "page-2"), id="receipt-page-other"),
    ]


@pytest.mark.parametrize("tamper", _tamper_cases())
def test_replay_audit_tamper_single_field_exact(monkeypatch, tamper):
    p, prior, _reader, fake_journal, calls, factory = _replay_setup(
        monkeypatch)
    tamper(prior)
    with pytest.raises(challenge_revision.WriteBlocked,
                       match="^challenge-update-replay-conflict$"):
        challenge_revision._recorded_replay(
            fake_journal, SLOT, p, prior, policy="preauthorized",
            independent_factory=factory)
    assert calls["independent"] == [] and calls["proof"] == []
    assert calls["source"] == [] and fake_journal.record_calls == []


@pytest.mark.parametrize("source", [
    ("page-2", "source-1", "Confirm exact page", "rev-new"),
    ("page-1", "source-2", "Confirm exact page", "rev-new"),
    ("page-1", "source-1", "Different guidance", "rev-new"),
])
def test_replay_source_single_mismatch_exact(monkeypatch, source):
    p, prior, _reader, fake_journal, calls, factory = _replay_setup(
        monkeypatch, source=source)
    with pytest.raises(
            challenge_revision.WriteBlocked,
            match="^challenge-update-replay-readback-unconfirmed$"):
        challenge_revision._recorded_replay(
            fake_journal, SLOT, p, prior, policy="ask-owner",
            independent_factory=factory)
    assert len(calls["source"]) == 1
    assert fake_journal.record_calls == []


def test_replay_source_revision_and_unchecked_audit_fields(monkeypatch):
    p, prior, _reader, fake_journal, calls, factory = _replay_setup(
        monkeypatch,
        source=("page-1", "source-1", "Confirm exact page", "rev-later"))
    prior = deepcopy(prior)
    prior["audit"].update({
        "owner_comment_id": 999, "before": {FIELD: "Anything"},
        "dormant_required": False, "reconciled": True, "extra": "kept"})
    result = challenge_revision._recorded_replay(
        fake_journal, SLOT, p, prior, policy="preauthorized",
        independent_factory=factory)
    assert result["status"] == "verified-existing"
    assert result["write_attempts"] == 0
    assert fake_journal.record_calls == []


def test_verified_write_then_verified_existing_replay_exact(
        tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    assert run(j, slot, ev, client) == {
        "status": "verified-write",
        "reason_code": "independent-exact-readback-confirmed",
        "write_attempts": 1, "readback_verified": True,
        "activation_authorized": False, "usage_count_authorized": False}
    assert client.calls.count("write") == 1
    assert run(j, slot, ev, client,
               independent=lambda _id: reader_for(client)) == {
        "status": "verified-existing", "reason_code": "verified-existing",
        "write_attempts": 0, "readback_verified": True,
        "activation_authorized": False, "usage_count_authorized": False}
    assert client.calls.count("write") == 1


def test_page_discovery_bound_is_exactly_limit_plus_one(tmp_path, monkeypatch):
    # limit+2 returns identical pages; pin the bounded-discovery argument.
    j = journal(tmp_path)
    calls = []
    real = journal_module.heapq.nsmallest
    def recording(n, iterable):
        calls.append(n)
        return real(n, iterable)
    monkeypatch.setattr(journal_module.heapq, "nsmallest", recording)
    assert j.lesson_challenge_page(limit=7) == ((), False)
    assert calls == [8]
