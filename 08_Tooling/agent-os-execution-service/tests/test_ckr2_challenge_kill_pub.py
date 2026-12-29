"""Kill mutmut survivors in publish_approved_challenge (PR #4519, shard
positive-1): every branch driven with recording fakes at the module boundary
and exact assertions on result dicts, call arguments, audit/receipt
projections, and journal side effects. Helpers reused from
test_ckr2_challenge_revision (prepare/reader_for/run fixtures and constants).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json

import pytest

from scripts.agent_os_notion_lessons_write import challenge_revision
from scripts.agent_os_notion_lessons_write.admission import (
    AdmittedRequest, WriteBlocked,
)
from test_ckr2_challenge_revision import (
    CONTEXT, GUIDANCE, NOW, PAGE_ID, REF, REQUEST_ID, REVISION, SOURCE_ID,
    prepare,
)

ORIGINAL = "Original guidance before the approved update."
NEW_REVISION = "2026-10-07T00:00:00.000Z"
REF2 = "https://github.com/Blummer92/agent-os/issues/4519"


def R(status, reason, attempts=0, verified=False):
    """The exact _result dict shape, asserted whole everywhere."""
    return {"status": status, "reason_code": reason,
            "write_attempts": attempts, "readback_verified": verified,
            "activation_authorized": False, "usage_count_authorized": False}


def receipt(**over):
    base = {"request_id": REQUEST_ID, "status": "persisted",
            "write_attempts": 1, "readback_verified": True,
            "reason_code": "persisted-ok", "page_id": PAGE_ID,
            "lesson_id": "LL-93", "revision": NEW_REVISION}
    base.update(over)
    return base


class JournalSpy:
    """Recording proxy over the real journal; per-method overrides may be a
    value, an exception instance, a callable, or a list consumed in order."""

    METHODS = ("read_lesson_challenge", "read_challenge_update",
               "claim_challenge_update_once", "release_challenge_update_claim",
               "record_challenge_update")

    def __init__(self, harness):
        self._h = harness

    def __getattr__(self, name):
        if name not in self.METHODS:
            raise AttributeError(name)
        harness = self._h

        def call(*args, **kwargs):
            harness.calls["journal." + name].append((args, kwargs))
            if name in harness.journal_overrides:
                outcome = harness.journal_overrides[name]
                if isinstance(outcome, list):
                    outcome = outcome.pop(0)
                if isinstance(outcome, BaseException):
                    raise outcome
                if callable(outcome):
                    return outcome(*args, **kwargs)
                return outcome
            return getattr(harness.real_journal, name)(*args, **kwargs)

        return call


class H:
    """One prepared challenge plus recording fakes for every publish callee."""

    def __init__(self, tmp_path, monkeypatch):
        journal, slot, ev, client = prepare(tmp_path, monkeypatch)
        self.real_journal, self.slot, self.ev = journal, slot, ev
        self.real_client = client
        self.review = journal.read_lesson_challenge(slot)
        self.proposal = self.review["proposal"]
        self.calls = defaultdict(list)
        self.journal_overrides = {}
        self.journal = JournalSpy(self)
        self.client = object()
        self.reader = object()
        self.request = AdmittedRequest(100, "LL-93", REVISION, REQUEST_ID, 4518)
        # Configurable fake outcomes.
        self.verify_outcomes = []          # exceptions to raise, in order
        self.grants = None                 # list of AdmittedRequest/exceptions
        self.entry = {"target_lesson_id": "LL-93",
                      "properties": {"What To Do Next Time": GUIDANCE}}
        self.source = (PAGE_ID, SOURCE_ID, ORIGINAL, REVISION)
        self.receipt = receipt()
        self.execute_hook = None           # callable(recheck) -> receipt
        self.proof = {"read_performed": True, "status": "verified-current-state"}
        self.replay_result = R("verified-existing", "verified-existing",
                               verified=True)
        self.reconcile_result = None
        self.independent_exc = None
        # Capture record calls by default; one test re-enables the real one.
        self.journal_overrides["record_challenge_update"] = "recorded"
        self._install(monkeypatch)

    # -- fake plumbing -----------------------------------------------------
    def _record(self, name, outcome):
        def fake(*args, **kwargs):
            self.calls[name].append((args, kwargs))
            value = outcome() if callable(outcome) else outcome
            if isinstance(value, BaseException):
                raise value
            return value
        return fake

    def _install(self, monkeypatch):
        cr = challenge_revision

        def verify_review_comment(*args, **kwargs):
            self.calls["verify_review_comment"].append((args, kwargs))
            if self.verify_outcomes:
                raise self.verify_outcomes.pop(0)
            return args[2]

        def owner_grant(*args, **kwargs):
            self.calls["_owner_grant"].append((args, kwargs))
            grants = self.grants if self.grants is not None else [self.request]
            value = grants.pop(0) if len(grants) > 1 else grants[0]
            if isinstance(value, BaseException):
                raise value
            return value

        def execute(request, client, *, recheck_update_approval):
            self.calls["execute"].append(
                ((request, client), {"recheck_update_approval":
                                     recheck_update_approval}))
            if self.execute_hook is not None:
                return self.execute_hook(recheck_update_approval)
            if isinstance(self.receipt, BaseException):
                raise self.receipt
            return self.receipt

        def verify_persisted_write(rcpt, factory, **kwargs):
            self.calls["verify_persisted_write"].append(
                ((rcpt, factory), kwargs))
            if isinstance(self.proof, BaseException):
                raise self.proof
            return self.proof

        def independent_client(factory, request_id, writer_client=None):
            self.calls["_independent_client"].append(
                ((factory, request_id), {"writer_client": writer_client}))
            if self.independent_exc is not None:
                raise self.independent_exc
            return self.reader

        monkeypatch.setattr(cr, "verify_review_comment", verify_review_comment)
        monkeypatch.setattr(cr, "_owner_grant", owner_grant)
        monkeypatch.setattr(cr, "entry_for",
                            self._record("entry_for", lambda: self.entry))
        monkeypatch.setattr(cr, "_source",
                            self._record("_source", lambda: self.source))
        monkeypatch.setattr(cr, "execute", execute)
        monkeypatch.setattr(cr, "verify_persisted_write", verify_persisted_write)
        monkeypatch.setattr(cr, "_independent_client", independent_client)
        monkeypatch.setattr(cr, "_recorded_replay",
                            self._record("_recorded_replay",
                                         lambda: self.replay_result))
        monkeypatch.setattr(cr, "_reconcile_claimed",
                            self._record("_reconcile_claimed",
                                         lambda: self.reconcile_result))

    def client_factory(self, request_id):
        self.calls["client_factory"].append(((request_id,), {}))
        return self.client

    def independent_factory(self, request_id):  # identity token; never called
        self.calls["independent_factory"].append(((request_id,), {}))
        return self.reader

    def publish(self, policy="ask-owner", now=NOW, client_factory="default",
                independent_factory="default", context=CONTEXT, event=None):
        return challenge_revision.publish_approved_challenge(
            self.journal, self.slot, self.ev if event is None else event,
            context=context, policy=policy,
            client_factory=(self.client_factory if client_factory == "default"
                            else client_factory),
            independent_factory=(self.independent_factory
                                 if independent_factory == "default"
                                 else independent_factory),
            now=now)

    def journal_calls(self, name):
        return self.calls["journal." + name]

    def expected_audit(self, *, policy="ask-owner", comment_id=100,
                       refs=(REF,), original=ORIGINAL):
        return {
            "proposal_sha256": hashlib.sha256(json.dumps(
                self.proposal, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest(),
            "lesson_id": "LL-93", "original_revision": REVISION,
            "source_preview_digest": "a" * 64,
            "page_id": PAGE_ID, "source_id": SOURCE_ID,
            "source_refs": list(refs),
            "before": {"What To Do Next Time": original},
            "after": {"What To Do Next Time": GUIDANCE},
            "owner_comment_id": comment_id,
            "dormant_required": policy == "preauthorized",
            "reconciled": False,
        }


@pytest.fixture()
def h(tmp_path, monkeypatch):
    return H(tmp_path, monkeypatch)


# --------------------------------------------------------------------------
# Policy gate
# --------------------------------------------------------------------------

def test_policy_default_is_off_and_blocks_before_touching_journal(h):
    sig = inspect.signature(challenge_revision.publish_approved_challenge)
    assert sig.parameters["policy"].default == "off"
    assert sig.parameters["client_factory"].default is None
    assert sig.parameters["independent_factory"].default is None
    assert sig.parameters["now"].default is None
    h.journal_overrides["read_lesson_challenge"] = AssertionError("touched")
    result = challenge_revision.publish_approved_challenge(
        h.journal, h.slot, h.ev, context=CONTEXT)
    assert result == R("blocked", "challenge-update-policy-off")
    assert h.calls == {}


@pytest.mark.parametrize("policy", [
    "off", "OFF", "XXoffXX", "", "ask_owner", "preauthorized-x",
    "ASK-OWNER", "Preauthorized", None, True, 0, b"ask-owner",
])
def test_non_authorizing_policies_block_exactly(h, policy):
    assert h.publish(policy=policy) == R("blocked",
                                         "challenge-update-policy-off")
    assert h.calls == {}


# --------------------------------------------------------------------------
# Review / proposal gates
# --------------------------------------------------------------------------

@pytest.mark.parametrize("review", [
    None, {}, {"review_status": "pending"}, {"review_status": "rejected"},
    {"review_status": "revoked"}, {"review_status": "Approved"},
    {"review_status": None}, {"review_status": "approved "},
])
def test_missing_or_unapproved_review_blocks_exactly(h, review):
    if review:
        review = {**review, "proposal": h.proposal, "reviewer": "x"}
    h.journal_overrides["read_lesson_challenge"] = review
    assert h.publish() == R("blocked", "challenge-review-not-approved")
    assert [name for name in h.calls] == ["journal.read_lesson_challenge"]
    assert h.journal_calls("read_lesson_challenge") == [((h.slot,), {})]


@pytest.mark.parametrize("mutate", [
    {"currentness": "stale"}, {"review_required": False},
    {"notion_write_authorized": True}, {"activation_authorized": True},
    {"execution_authorized": True}, {"github_writes_authorized": True},
    {"lesson_id": "XX-1"}, {"lesson_id": None}, {"issue_number": 0},
    {"issue_number": True}, {"repository": "other/repo"},
    {"source_authority": "canonical"}, {"source_preview_digest": "zz"},
    {"canonical_github_refs": []}, {"canonical_github_refs": REF},
    {"canonical_github_refs": [123]}, {"proposed_guidance": "   "},
    {"proposed_guidance": None},
])
def test_invalid_proposal_blocks_exactly(h, mutate):
    proposal = {**h.proposal, **mutate}
    h.journal_overrides["read_lesson_challenge"] = {
        **h.review, "proposal": proposal}
    assert h.publish() == R("blocked", "challenge-source-unverified")
    assert h.journal_calls("read_challenge_update") == []
    assert h.calls["verify_review_comment"] == []


@pytest.mark.parametrize("proposal", [None, [], "proposal", 7])
def test_non_dict_proposal_blocks_exactly(h, proposal):
    h.journal_overrides["read_lesson_challenge"] = {
        **h.review, "proposal": proposal}
    assert h.publish() == R("blocked", "challenge-source-unverified")


# --------------------------------------------------------------------------
# Prior update states: recorded replay / claimed reconcile / other
# --------------------------------------------------------------------------

@pytest.mark.parametrize("policy", ["ask-owner", "preauthorized"])
def test_recorded_prior_delegates_to_replay_with_exact_args(h, policy):
    prior = {"state": "recorded", "request_id": REQUEST_ID,
             "receipt": {"status": "persisted"}, "audit": {"page_id": PAGE_ID}}
    h.journal_overrides["read_challenge_update"] = prior
    sentinel = {"sentinel": True}
    h.replay_result = sentinel
    assert h.publish(policy=policy) is sentinel
    assert h.calls["_recorded_replay"] == [
        ((h.journal, h.slot, h.proposal, prior),
         {"policy": policy, "independent_factory": h.independent_factory})]
    assert h.calls["verify_review_comment"] == []
    assert h.calls["execute"] == []
    assert h.journal_calls("claim_challenge_update_once") == []


@pytest.mark.parametrize("policy", ["ask-owner", "preauthorized"])
def test_claimed_prior_reconcile_none_is_uncertain_exactly(h, policy):
    prior = {"state": "claimed", "request_id": REQUEST_ID}
    h.journal_overrides["read_challenge_update"] = prior
    h.reconcile_result = None
    assert h.publish(policy=policy) == R(
        "uncertain", "challenge-update-claim-uncertain", attempts=1)
    assert h.calls["_reconcile_claimed"] == [
        ((h.journal, h.slot, h.proposal, prior),
         {"policy": policy, "independent_factory": h.independent_factory})]
    assert h.calls["execute"] == []
    assert h.journal_calls("claim_challenge_update_once") == []


def test_claimed_prior_reconcile_result_passes_through(h):
    h.journal_overrides["read_challenge_update"] = {"state": "claimed"}
    sentinel = R("verified-existing", "challenge-update-reconciled",
                 attempts=1, verified=True)
    h.reconcile_result = sentinel
    assert h.publish() is sentinel


@pytest.mark.parametrize("prior", [
    None, {}, {"state": "released"}, {"state": "unknown"},
    {"state": None}, {"state": "Recorded"}, {"state": "CLAIMED"},
])
def test_other_prior_states_proceed_to_publish(h, prior):
    h.journal_overrides["read_challenge_update"] = prior
    assert h.publish() == R("verified-write",
                            "independent-exact-readback-confirmed",
                            attempts=1, verified=True)


@pytest.mark.parametrize("prior", [[], "recorded", 7])
def test_non_dict_prior_is_unavailable_exactly(h, prior):
    h.journal_overrides["read_challenge_update"] = prior
    assert h.publish() == R("blocked", "challenge-update-unavailable")
    assert h.calls["execute"] == []


# --------------------------------------------------------------------------
# Happy path: every call argument exact, both policies
# --------------------------------------------------------------------------

@pytest.mark.parametrize("policy,dormant", [("ask-owner", False),
                                            ("preauthorized", True)])
def test_happy_path_exact_calls_and_result(h, policy, dormant):
    result = h.publish(policy=policy)
    assert result == R("verified-write",
                       "independent-exact-readback-confirmed",
                       attempts=1, verified=True)
    assert h.journal_calls("read_lesson_challenge") == [((h.slot,), {})]
    assert h.journal_calls("read_challenge_update") == [((h.slot,), {})]
    assert h.calls["verify_review_comment"] == [
        ((h.slot, h.proposal, "github-comment:101"),
         {"decision": "approved", "now": NOW})]
    assert h.calls["_owner_grant"] == [
        ((h.ev,), {"context": CONTEXT, "now": NOW, "slot": h.slot,
                   "proposal": h.proposal})]
    assert h.calls["entry_for"] == [((REQUEST_ID,), {})]
    assert h.calls["client_factory"] == [((REQUEST_ID,), {})]
    assert h.calls["_independent_client"] == [
        ((h.independent_factory, REQUEST_ID), {"writer_client": h.client})]
    assert h.calls["independent_factory"] == []
    assert h.calls["_source"] == [
        ((h.client,), {"lesson_id": "LL-93", "source_revision": REVISION,
                       "source_refs": (REF,), "require_dormant": dormant})]
    assert h.journal_calls("claim_challenge_update_once") == [
        ((h.slot,), {"comment_id": 100, "request_id": REQUEST_ID,
                     "original_revision": REVISION})]
    (exec_args, exec_kwargs), = h.calls["execute"]
    assert exec_args[0] is h.request and exec_args[1] is h.client
    assert callable(exec_kwargs["recheck_update_approval"])
    (proof_args, proof_kwargs), = h.calls["verify_persisted_write"]
    assert proof_args[0] is h.receipt
    assert proof_args[1]("any-request-id") is h.reader
    assert proof_kwargs == {"expected_request_id": REQUEST_ID,
                            "require_independent_read": True,
                            "expected_source_id": SOURCE_ID,
                            "require_dormant": dormant}
    assert proof_kwargs["require_independent_read"] is True
    assert h.journal_calls("record_challenge_update") == [
        ((h.slot,), {"receipt": receipt(),
                     "audit": h.expected_audit(policy=policy)})]
    assert h.journal_calls("release_challenge_update_claim") == []


def test_happy_path_values_come_from_grant_and_proposal(h):
    """Distinct comment/request/lesson/revision/refs prove no hardcoding."""
    proposal = {**h.proposal, "lesson_id": "LL-94",
                "source_revision": "2026-11-02T00:00:00.000Z",
                "canonical_github_refs": [REF, REF2]}
    h.proposal = proposal
    h.journal_overrides["read_lesson_challenge"] = {
        **h.review, "proposal": proposal}
    h.request = AdmittedRequest(777, "LL-94", "2026-11-02T00:00:00.000Z",
                                "req-xyz-9", 4518)
    h.entry = {"target_lesson_id": "LL-94",
               "properties": {"What To Do Next Time": GUIDANCE}}
    h.receipt = receipt(request_id="req-xyz-9", lesson_id="LL-94")
    assert h.publish() == R("verified-write",
                            "independent-exact-readback-confirmed",
                            attempts=1, verified=True)
    assert h.calls["entry_for"] == [(("req-xyz-9",), {})]
    assert h.calls["client_factory"] == [(("req-xyz-9",), {})]
    assert h.calls["_independent_client"][0][0][1] == "req-xyz-9"
    assert h.calls["_source"] == [
        ((h.client,), {"lesson_id": "LL-94",
                       "source_revision": "2026-11-02T00:00:00.000Z",
                       "source_refs": (REF, REF2),
                       "require_dormant": False})]
    assert h.journal_calls("claim_challenge_update_once") == [
        ((h.slot,), {"comment_id": 777, "request_id": "req-xyz-9",
                     "original_revision": "2026-11-02T00:00:00.000Z"})]
    assert h.calls["verify_persisted_write"][0][1][
        "expected_request_id"] == "req-xyz-9"
    audit = h.journal_calls("record_challenge_update")[0][1]["audit"]
    assert audit["owner_comment_id"] == 777
    assert audit["lesson_id"] == "LL-94"
    assert audit["original_revision"] == "2026-11-02T00:00:00.000Z"
    assert audit["source_refs"] == [REF, REF2]


def test_record_projection_drops_extras_and_fills_missing(h):
    h.receipt = {"status": "persisted", "write_attempts": 1,
                 "page_id": PAGE_ID, "lesson_id": "LL-93",
                 "private_text": "must not be recorded", "extra": 1}
    assert h.publish()["status"] == "verified-write"
    recorded = h.journal_calls("record_challenge_update")[0][1]["receipt"]
    assert recorded == {"request_id": None, "status": "persisted",
                        "write_attempts": 1, "readback_verified": None,
                        "reason_code": None, "page_id": PAGE_ID,
                        "lesson_id": "LL-93", "revision": None}


def test_real_journal_records_exact_receipt_and_audit(tmp_path, monkeypatch):
    harness = H(tmp_path, monkeypatch)
    harness.journal_overrides.pop("record_challenge_update")
    assert harness.publish() == R("verified-write",
                                  "independent-exact-readback-confirmed",
                                  attempts=1, verified=True)
    stored = harness.real_journal.read_challenge_update(harness.slot)
    assert stored["state"] == "recorded"
    assert stored["receipt"] == receipt()
    assert stored["audit"] == harness.expected_audit()


def test_default_factories_and_now(h, monkeypatch):
    made = []

    def live_client(request_id):
        made.append(request_id)
        return h.client

    monkeypatch.setattr(challenge_revision, "LiveLessonsClient", live_client)
    before = datetime.now(timezone.utc)
    result = h.publish(now=None, client_factory=None, independent_factory=None)
    after = datetime.now(timezone.utc)
    assert result["status"] == "verified-write"
    assert made == [REQUEST_ID]
    assert h.calls["_independent_client"] == [
        ((None, REQUEST_ID), {"writer_client": h.client})]
    now_arg = h.calls["verify_review_comment"][0][1]["now"]
    assert now_arg.tzinfo is not None
    assert before - timedelta(seconds=5) <= now_arg <= after + timedelta(seconds=5)
    assert h.calls["_owner_grant"][0][1]["now"] is now_arg


# --------------------------------------------------------------------------
# Grant scope / no-diff / claim gates (single-field mismatches)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("entry,grant", [
    ({"target_lesson_id": "LL-94",
      "properties": {"What To Do Next Time": GUIDANCE}}, None),
    (None, AdmittedRequest(100, "LL-94", REVISION, REQUEST_ID, 4518)),
    (None, AdmittedRequest(100, "LL-93", "2026-11-02T00:00:00.000Z",
                           REQUEST_ID, 4518)),
    (None, AdmittedRequest(100, None, REVISION, REQUEST_ID, 4518)),
    (None, AdmittedRequest(100, "LL-93", None, REQUEST_ID, 4518)),
    ({"target_lesson_id": "LL-93",
      "properties": {"What To Do Next Time": GUIDANCE, "Status": "New"}}, None),
    ({"target_lesson_id": "LL-93", "properties": {}}, None),
    ({"target_lesson_id": "LL-93",
      "properties": {"What To Do Next Time": "Substitute"}}, None),
    ({"target_lesson_id": "LL-93",
      "properties": {"What To Do Next Time": GUIDANCE.lower()}}, None),
])
def test_grant_scope_single_mismatch_blocks_exactly(h, entry, grant):
    if entry is not None:
        h.entry = entry
    if grant is not None:
        h.request = grant
    assert h.publish() == R("blocked", "challenge-grant-scope-mismatch")
    assert h.calls["client_factory"] == []
    assert h.calls["_source"] == []
    assert h.journal_calls("claim_challenge_update_once") == []
    assert h.calls["execute"] == []


def test_no_diff_blocks_exactly_before_claim(h):
    h.source = (PAGE_ID, SOURCE_ID, GUIDANCE, REVISION)
    assert h.publish() == R("blocked", "challenge-no-diff-to-publish")
    assert h.journal_calls("claim_challenge_update_once") == []
    assert h.calls["execute"] == []


@pytest.mark.parametrize("original", [GUIDANCE + " ", GUIDANCE.lower(),
                                      " " + GUIDANCE, ""])
def test_near_diff_originals_still_publish(h, original):
    h.source = (PAGE_ID, SOURCE_ID, original, REVISION)
    assert h.publish()["status"] == "verified-write"
    audit = h.journal_calls("record_challenge_update")[0][1]["audit"]
    assert audit["before"] == {"What To Do Next Time": original}


@pytest.mark.parametrize("state", ["released", "recorded", "CLAIMED", "",
                                   None, True, 1])
def test_claim_not_granted_is_uncertain_exactly(h, state):
    h.journal_overrides["claim_challenge_update_once"] = state
    assert h.publish() == R("uncertain", "challenge-update-claim-uncertain",
                            attempts=1)
    assert h.calls["execute"] == []
    assert h.calls["verify_persisted_write"] == []
    assert h.journal_calls("record_challenge_update") == []
    assert h.journal_calls("release_challenge_update_claim") == []


# --------------------------------------------------------------------------
# Recheck at the PATCH boundary
# --------------------------------------------------------------------------

def _rechecking(h):
    h.execute_hook = lambda recheck: (recheck(), h.receipt)[1]


@pytest.mark.parametrize("updated", [
    None,
    {"review_status": "revoked"},
    {"review_status": "pending"},
    {"review_status": "rejected"},
    {"review_status": "approved", "proposal": "altered"},
])
def test_recheck_revoked_or_altered_is_uncertain_exactly(h, updated):
    if updated and updated.get("proposal") == "altered":
        updated = {**h.review,
                   "proposal": {**h.proposal, "proposed_guidance": "Other."}}
    elif updated:
        updated = {**h.review, **updated}
    h.journal_overrides["read_lesson_challenge"] = [h.review, updated]
    _rechecking(h)
    assert h.publish() == R("uncertain", "challenge-review-revoked",
                            attempts=1)
    # Revocation is detected before any second comment/grant verification.
    assert len(h.calls["verify_review_comment"]) == 1
    assert len(h.calls["_owner_grant"]) == 1
    assert h.journal_calls("record_challenge_update") == []


@pytest.mark.parametrize("second", [
    AdmittedRequest(101, "LL-93", REVISION, REQUEST_ID, 4518),
    AdmittedRequest(100, "LL-94", REVISION, REQUEST_ID, 4518),
    AdmittedRequest(100, "LL-93", "2026-11-02T00:00:00.000Z", REQUEST_ID, 4518),
    AdmittedRequest(100, "LL-93", REVISION, "other-request", 4518),
    AdmittedRequest(100, "LL-93", REVISION, REQUEST_ID, 999),
])
def test_recheck_grant_changed_is_uncertain_exactly(h, second):
    h.grants = [h.request, second]
    _rechecking(h)
    assert h.publish() == R("uncertain", "challenge-owner-grant-changed",
                            attempts=1)
    assert len(h.calls["verify_review_comment"]) == 2
    args, kwargs = h.calls["verify_review_comment"][1]
    assert args == (h.slot, h.proposal, "github-comment:101")
    assert kwargs["decision"] == "approved"
    assert kwargs["now"].tzinfo is not None
    args, kwargs = h.calls["_owner_grant"][1]
    assert args == (h.ev,)
    assert kwargs["context"] is CONTEXT
    assert kwargs["slot"] == h.slot and kwargs["proposal"] == h.proposal
    assert kwargs["now"].tzinfo is not None


def test_recheck_happy_path_reverifies_then_publishes(h):
    h.grants = [h.request,
                AdmittedRequest(100, "LL-93", REVISION, REQUEST_ID, 4518)]
    _rechecking(h)
    assert h.publish() == R("verified-write",
                            "independent-exact-readback-confirmed",
                            attempts=1, verified=True)
    assert len(h.calls["verify_review_comment"]) == 2
    assert len(h.calls["_owner_grant"]) == 2
    assert h.journal_calls("read_lesson_challenge") == [((h.slot,), {}),
                                                        ((h.slot,), {})]


def test_recheck_verify_blocked_is_uncertain_with_that_reason(h):
    # First (pre-claim) verification passes; fail only the recheck one.
    def hook(recheck):
        h.verify_outcomes = [WriteBlocked("challenge-owner-review-unverified")]
        recheck()
        return h.receipt

    h.execute_hook = hook
    assert h.publish() == R("uncertain", "challenge-owner-review-unverified",
                            attempts=1)


def test_recheck_generic_failure_is_uncertain_unavailable(h):
    def hook(recheck):
        h.verify_outcomes = [RuntimeError("github down")]
        recheck()
        return h.receipt

    h.execute_hook = hook
    assert h.publish() == R("uncertain", "challenge-update-unavailable",
                            attempts=1)


# --------------------------------------------------------------------------
# Proven zero-write refusal: release the claim
# --------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["blocked", "conflict"])
@pytest.mark.parametrize("reason", [
    "challenge-source-revision-stale", "a", "a" * 80, "a1-b2-c3",
    "challenge-review-revoked",
])
def test_zero_write_refusal_releases_claim_exactly(h, status, reason):
    h.receipt = receipt(status=status, write_attempts=0, reason_code=reason)
    assert h.publish() == R("blocked", reason, attempts=0)
    assert h.journal_calls("release_challenge_update_claim") == [
        ((h.slot,), {"comment_id": 100, "request_id": REQUEST_ID,
                     "original_revision": REVISION, "reason": reason})]
    assert h.real_journal.read_challenge_update(h.slot)["state"] == "released"
    assert h.calls["verify_persisted_write"] == []
    assert h.journal_calls("record_challenge_update") == []


@pytest.mark.parametrize("reason", [
    None, 123, True, "", "Aabc", "1abc", "-abc", "a_b", "a b", "a" * 81,
    "abc!", "challenge update", ["x"],
])
def test_zero_write_bad_reason_sanitized_exactly(h, reason):
    h.receipt = receipt(status="blocked", write_attempts=0, reason_code=reason)
    assert h.publish() == R("blocked", "challenge-update-unavailable",
                            attempts=0)
    assert h.journal_calls("release_challenge_update_claim")[0][1][
        "reason"] == "challenge-update-unavailable"


def test_zero_write_missing_reason_sanitized_exactly(h):
    h.receipt = receipt(status="conflict", write_attempts=0)
    del h.receipt["reason_code"]
    assert h.publish() == R("blocked", "challenge-update-unavailable",
                            attempts=0)


@pytest.mark.parametrize("status,attempts", [
    ("blocked", 1), ("blocked", -1), ("blocked", True), ("blocked", "0"),
    ("blocked", 0.0), ("blocked", None), ("conflict", 2),
    ("conflict", False), ("conflict", "0"),
])
def test_refusal_without_proven_zero_attempts_stays_uncertain(
        h, status, attempts):
    h.receipt = receipt(status=status, write_attempts=attempts,
                        reason_code="challenge-source-revision-stale")
    assert h.publish() == R("uncertain", "challenge-update-writer-unconfirmed",
                            attempts=1)
    assert h.journal_calls("release_challenge_update_claim") == []
    assert h.calls["verify_persisted_write"] == []
    assert h.journal_calls("record_challenge_update") == []


def test_refusal_missing_write_attempts_stays_uncertain(h):
    h.receipt = receipt(status="blocked")
    del h.receipt["write_attempts"]
    assert h.publish() == R("uncertain", "challenge-update-writer-unconfirmed",
                            attempts=1)
    assert h.journal_calls("release_challenge_update_claim") == []


def test_release_failure_after_claim_is_uncertain_exactly(h):
    h.receipt = receipt(status="blocked", write_attempts=0,
                        reason_code="challenge-source-revision-stale")
    h.journal_overrides["release_challenge_update_claim"] = RuntimeError("io")
    assert h.publish() == R("uncertain", "challenge-update-unavailable",
                            attempts=1)


def test_release_blocked_after_claim_is_uncertain_with_reason(h):
    h.receipt = receipt(status="conflict", write_attempts=0,
                        reason_code="challenge-source-revision-stale")
    h.journal_overrides["release_challenge_update_claim"] = WriteBlocked(
        "challenge-claim-release-refused")
    assert h.publish() == R("uncertain", "challenge-claim-release-refused",
                            attempts=1)


# --------------------------------------------------------------------------
# Writer receipt validation
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad_receipt", [
    None, [], "persisted", 7, True,
    receipt(status="weird"), receipt(status=None), receipt(status="PERSISTED"),
    receipt(status="UNCHANGED"), receipt(status="blocked", write_attempts=1),
    receipt(page_id="other-page"), receipt(page_id=None),
    receipt(lesson_id="LL-94"), receipt(lesson_id=None),
    receipt(page_id="other-page", lesson_id="LL-94"),
    receipt(status="unchanged", page_id="other-page"),
    receipt(status="unchanged", lesson_id="LL-94"),
])
def test_unconfirmed_writer_receipt_is_uncertain_exactly(h, bad_receipt):
    h.receipt = bad_receipt
    assert h.publish() == R("uncertain", "challenge-update-writer-unconfirmed",
                            attempts=1)
    assert h.calls["verify_persisted_write"] == []
    assert h.journal_calls("record_challenge_update") == []
    assert h.journal_calls("release_challenge_update_claim") == []


@pytest.mark.parametrize("key", ["status", "page_id", "lesson_id"])
def test_receipt_missing_status_page_lesson_is_unconfirmed(h, key):
    h.receipt = receipt()
    del h.receipt[key]
    assert h.publish() == R(
        "uncertain", "challenge-update-writer-unconfirmed", attempts=1)


# --------------------------------------------------------------------------
# Independent readback proof matrix
# --------------------------------------------------------------------------

@pytest.mark.parametrize("proof", [
    {"read_performed": False, "status": "verified-current-state"},
    {"read_performed": 1, "status": "verified-current-state"},
    {"read_performed": "true", "status": "verified-current-state"},
    {"read_performed": None, "status": "verified-current-state"},
    {"status": "verified-current-state"},
    {"read_performed": True, "status": "no-new-write"},
    {"read_performed": True, "status": "other"},
    {"read_performed": True, "status": None},
    {"read_performed": True},
    {"read_performed": False, "status": "no-new-write"},
    {},
])
def test_persisted_bad_proof_is_readback_uncertain_exactly(h, proof):
    h.proof = proof
    assert h.publish() == R("uncertain",
                            "challenge-update-readback-unconfirmed",
                            attempts=1)
    assert h.journal_calls("record_challenge_update") == []
    assert h.journal_calls("release_challenge_update_claim") == []


@pytest.mark.parametrize("proof", [
    {"read_performed": True, "status": "verified-current-state"},
    {"read_performed": True, "status": "other"},
    {"read_performed": True, "status": None},
    {"read_performed": True},
    {"read_performed": False, "status": "no-new-write"},
    {"read_performed": 1, "status": "no-new-write"},
    {"status": "no-new-write"},
    {},
])
def test_unchanged_bad_proof_is_readback_uncertain_exactly(h, proof):
    h.receipt = receipt(status="unchanged", write_attempts=0)
    h.proof = proof
    assert h.publish() == R("uncertain",
                            "challenge-update-readback-unconfirmed",
                            attempts=1)
    assert h.journal_calls("record_challenge_update") == []


@pytest.mark.parametrize("attempts", [0, 1, 2, 7])
def test_persisted_verified_write_attempts_pass_through(h, attempts):
    h.receipt = receipt(write_attempts=attempts)
    assert h.publish() == R("verified-write",
                            "independent-exact-readback-confirmed",
                            attempts=attempts, verified=True)


@pytest.mark.parametrize("attempts", [0, 1, 3])
def test_unchanged_verified_existing_exactly(h, attempts):
    h.receipt = receipt(status="unchanged", write_attempts=attempts,
                        reason_code="already-current")
    h.proof = {"read_performed": True, "status": "no-new-write"}
    assert h.publish() == R("verified-existing",
                            "independent-exact-readback-confirmed",
                            attempts=attempts, verified=True)
    recorded = h.journal_calls("record_challenge_update")[0][1]
    assert recorded["receipt"] == h.receipt
    assert recorded["audit"] == h.expected_audit()


def test_unchanged_preauthorized_requires_dormant_proof(h):
    h.receipt = receipt(status="unchanged", write_attempts=0)
    h.proof = {"read_performed": True, "status": "no-new-write"}
    assert h.publish(policy="preauthorized")["status"] == "verified-existing"
    assert h.calls["verify_persisted_write"][0][1] == {
        "expected_request_id": REQUEST_ID, "require_independent_read": True,
        "expected_source_id": SOURCE_ID, "require_dormant": True}
    audit = h.journal_calls("record_challenge_update")[0][1]["audit"]
    assert audit == h.expected_audit(policy="preauthorized")


# --------------------------------------------------------------------------
# Exception mapping: claimed vs unclaimed, WriteBlocked vs generic
# --------------------------------------------------------------------------

@pytest.mark.parametrize("stage", [
    "verify", "grant", "entry", "independent", "source",
])
def test_writeblocked_before_claim_is_blocked_exactly(h, stage):
    exc = WriteBlocked("challenge-stage-" + stage)
    if stage == "verify":
        h.verify_outcomes = [exc]
    elif stage == "grant":
        h.grants = [exc]
    elif stage == "entry":
        h.entry = exc
    elif stage == "independent":
        h.independent_exc = exc
    else:
        h.source = exc
    assert h.publish() == R("blocked", "challenge-stage-" + stage, attempts=0)
    assert h.journal_calls("claim_challenge_update_once") == []
    assert h.calls["execute"] == []


def test_client_factory_writeblocked_before_claim(h):
    def factory(_request_id):
        raise WriteBlocked("challenge-client-unavailable")

    assert h.publish(client_factory=factory) == R(
        "blocked", "challenge-client-unavailable", attempts=0)


@pytest.mark.parametrize("stage", ["execute", "proof", "record"])
def test_writeblocked_after_claim_is_uncertain_exactly(h, stage):
    exc = WriteBlocked("challenge-stage-" + stage)
    if stage == "execute":
        h.receipt = exc
    elif stage == "proof":
        h.proof = exc
    else:
        h.journal_overrides["record_challenge_update"] = exc
    assert h.publish() == R("uncertain", "challenge-stage-" + stage,
                            attempts=1)


@pytest.mark.parametrize("stage", [
    "journal-read", "verify", "grant", "entry", "independent", "source",
    "claim",
])
def test_generic_failure_before_claim_is_blocked_unavailable(h, stage):
    exc = RuntimeError("boom-" + stage)
    if stage == "journal-read":
        h.journal_overrides["read_lesson_challenge"] = exc
    elif stage == "verify":
        h.verify_outcomes = [exc]
    elif stage == "grant":
        h.grants = [exc]
    elif stage == "entry":
        h.entry = exc
    elif stage == "independent":
        h.independent_exc = exc
    elif stage == "source":
        h.source = exc
    else:
        h.journal_overrides["claim_challenge_update_once"] = exc
    assert h.publish() == R("blocked", "challenge-update-unavailable",
                            attempts=0)
    assert h.calls["execute"] == []


def test_client_factory_generic_failure_before_claim(h):
    def factory(_request_id):
        raise RuntimeError("no token")

    assert h.publish(client_factory=factory) == R(
        "blocked", "challenge-update-unavailable", attempts=0)


@pytest.mark.parametrize("stage", ["execute", "proof", "record"])
def test_generic_failure_after_claim_is_uncertain_unavailable(h, stage):
    exc = RuntimeError("boom-" + stage)
    if stage == "execute":
        h.receipt = exc
    elif stage == "proof":
        h.proof = exc
    else:
        h.journal_overrides["record_challenge_update"] = exc
    assert h.publish() == R("uncertain", "challenge-update-unavailable",
                            attempts=1)


def test_claim_writeblocked_is_blocked_not_uncertain(h):
    """claim raising means no claim was taken: blocked, zero attempts."""
    h.journal_overrides["claim_challenge_update_once"] = WriteBlocked(
        "challenge-claim-refused")
    assert h.publish() == R("blocked", "challenge-claim-refused", attempts=0)
    assert h.calls["execute"] == []


def test_result_never_leaks_guidance_or_original(h):
    result = h.publish()
    blob = json.dumps(result)
    assert GUIDANCE not in blob and ORIGINAL not in blob
    assert set(result) == {"status", "reason_code", "write_attempts",
                           "readback_verified", "activation_authorized",
                           "usage_count_authorized"}
    assert result["activation_authorized"] is False
    assert result["usage_count_authorized"] is False


def test_publish_policy_default_is_exactly_off():
    # "XXoffXX"/"OFF" defaults also block, so pin the signature default.
    sig = inspect.signature(challenge_revision.publish_approved_challenge)
    assert sig.parameters["policy"].default == "off"
    assert sig.parameters["client_factory"].default is None
    assert sig.parameters["independent_factory"].default is None
    assert sig.parameters["now"].default is None
