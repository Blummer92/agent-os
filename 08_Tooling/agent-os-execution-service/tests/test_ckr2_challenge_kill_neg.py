"""Round-6 NEGATIVE-shard survivor killers for PR #4519 (#4518).

Targets exactly the 40 survivors in shards neg0/neg2/neg3/neg5:
``_challenge_entry`` (5), ``challenge_review_runner.main`` (12),
``_owner_grant`` (21) and ``verify_review_comment`` (2). Exact reason
codes (``exc.args``), boundary values (id == 1, len(body) == 512,
created == now + 1 minute, entry == _MAX_ENTRY_BYTES), ``split(" ")``
double-space cases, and exact env-default / fake-forwarding assertions
where the mutated value is otherwise unobservable (env defaults, the
bounded event read size, and the ``{}`` default handed to ``is_owner``
when the canonical comment has no ``user`` key -- there the generic
handler would mask the difference behind the same reason code).
CI mutmut is the oracle; mutmut is never run locally.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ckr2_challenge_journal import proposal  # noqa: E402

from agent_os_execution_service.ckr6_production import journal as journal_module  # noqa: E402
from agent_os_execution_service.ckr6_production.journal import (  # noqa: E402
    FileTaskRequestJournal, JournalUnavailable,
)
from scripts.agent_os_notion_lessons_write import (  # noqa: E402
    admission, challenge_revision,
)
from scripts.agent_os_notion_lessons_write import (  # noqa: E402
    challenge_review_runner as runner,
)

NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)
REVISION = "2026-12-29T00:00:00.000Z"
OWNER = {"id": admission.OWNER_ID, "login": "Blummer92", "type": "User"}
CONTEXT = {"event_name": "issue_comment", "ref": "refs/heads/main",
           "workflow_ref": admission.WORKFLOW_REF, "run_attempt": "1"}
POLICY_OFF = {"status": "blocked", "reason_code": "challenge-update-policy-off",
              "write_attempts": 0, "readback_verified": False}
SLOT = "lesson-challenge-" + "0" * 64


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


# --- _challenge_entry (neg0: 35, 349, 354, 355, 356) ------------------------

@pytest.mark.parametrize("bad", ["lesson-id-int", "lesson-id-missing",
                                 "not-a-dict-list", "not-a-dict-none"])
def test_challenge_entry_non_dict_or_non_str_lesson_exact_code(bad):
    # neg0/35: `type is not dict or type(lesson_id) is not str` -> `and`
    # would fall through to re.fullmatch/KeyError/AttributeError instead
    # of the finite invalid code.
    if bad == "lesson-id-int":
        value = proposal(lesson_id=132)
    elif bad == "lesson-id-missing":
        value = proposal()
        del value["lesson_id"]
    elif bad == "not-a-dict-list":
        value = ["lesson_id", "LL-132"]
    else:
        value = None
    with pytest.raises(JournalUnavailable) as excinfo:
        FileTaskRequestJournal._challenge_entry(SLOT, value)
    assert excinfo.value.args == ("lesson-challenge-invalid",)


def test_challenge_entry_exact_max_bytes_accepted_one_over_oversized():
    # neg0/349: `len(raw) > _MAX_ENTRY_BYTES` -> `>=` refuses an entry
    # that is exactly at the bound. packet_id is an allowed key whose
    # value _challenge_entry does not otherwise constrain, so it pads
    # the canonical JSON to the exact byte boundary.
    limit = journal_module._MAX_ENTRY_BYTES
    assert limit == 64 * 1024
    base = proposal(packet_id="")
    entry = {"version": 1, "key": SLOT, "state": "pending",
             "proposal": base, "review_status": "pending"}
    raw_len = len(json.dumps(entry, sort_keys=True,
                             separators=(",", ":")).encode())
    padded = proposal(packet_id="p" * (limit - raw_len))
    expected = {**entry, "proposal": padded}
    assert len(json.dumps(expected, sort_keys=True,
                          separators=(",", ":")).encode()) == limit
    assert FileTaskRequestJournal._challenge_entry(SLOT, padded) == expected
    over = proposal(packet_id="p" * (limit - raw_len + 1))
    with pytest.raises(JournalUnavailable) as excinfo:
        FileTaskRequestJournal._challenge_entry(SLOT, over)
    assert excinfo.value.args == ("lesson-challenge-oversized",)


@pytest.mark.parametrize("packet_id", [object(), float("nan")],
                         ids=["unserializable", "nan"])
def test_challenge_entry_unserializable_exact_invalid_code(packet_id):
    # neg0/354-356: the except-handler reason string mutated to
    # None / XX-wrapped / upper-case. Validation passes; _json_bytes
    # raises TypeError (object) or ValueError (NaN, allow_nan=False).
    with pytest.raises(JournalUnavailable) as excinfo:
        FileTaskRequestJournal._challenge_entry(
            SLOT, proposal(packet_id=packet_id))
    assert excinfo.value.args == ("lesson-challenge-invalid",)


# --- challenge_review_runner.main (neg2) ------------------------------------

class _RecordingEnviron(dict):
    """Records every get() call with its exact argument tuple."""

    def __init__(self, values=()):
        super().__init__(values)
        self.calls = []

    def get(self, key, *args):
        self.calls.append((key, args))
        return super().get(key, args[0] if args else None)


def _saved_receipts(monkeypatch):
    saved = []
    monkeypatch.setattr(runner, "_save_receipt",
                        lambda path, result: saved.append((path, result)) or True)
    return saved


def _fake_journal(monkeypatch):
    sentinel = object()
    calls = []

    def construct(directory, **kwargs):
        calls.append(((directory,), kwargs))
        return sentinel

    monkeypatch.setattr(journal_module, "FileTaskRequestJournal", construct)
    return sentinel, calls


def test_runner_env_defaults_exact_calls(tmp_path, monkeypatch):
    # neg2/69,71,72,73 (policy default "off") and 76,78,79 (journal
    # default ""): every mutated default still blocks publish, so the
    # exact default is pinned at the environ.get boundary.
    saved = _saved_receipts(monkeypatch)
    out = tmp_path / "out.json"
    for values in ((), ((runner.JOURNAL_ENV, str(tmp_path)),)):
        environ = _RecordingEnviron(values)
        monkeypatch.setattr(os, "environ", environ)
        assert runner.main(["--action", "publish", "--slot", "slot-1",
                            "--output", str(out)]) == 1
        # argparse/gettext also reads LANGUAGE/LC_* via os.environ.get;
        # pin exactly the runner's own two lookups, in order.
        assert [call for call in environ.calls
                if call[0] in (runner.POLICY_ENV, runner.JOURNAL_ENV)] == [
            (runner.POLICY_ENV, ("off",)), (runner.JOURNAL_ENV, ("",))]
        assert saved[-1] == (out, POLICY_OFF)


def test_runner_directory_gate_relative_and_abs_non_dir(tmp_path, monkeypatch):
    # neg2/86: `not isabs(directory) or not isdir(directory)` -> `and`
    # lets a relative-but-existing or absolute-but-missing directory
    # through the gate.
    saved = _saved_receipts(monkeypatch)
    monkeypatch.setenv(runner.POLICY_ENV, "ask-owner")
    out = tmp_path / "out.json"
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    decided = []
    monkeypatch.setattr(runner, "decide_from_owner_review_comment",
                        lambda *a, **k: decided.append((a, k)) or "decided")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(runner.JOURNAL_ENV, "private")
    assert runner.main(["--action", "reject", "--slot", "slot-1",
                        "--owner-comment-id", "5",
                        "--output", str(out)]) == 1
    assert saved[-1] == (out, POLICY_OFF)
    assert decided == []
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path / "missing-dir"))
    assert runner.main(["--action", "publish", "--slot", "slot-1",
                        "--output", str(out)]) == 1
    assert saved[-1] == (out, POLICY_OFF)
    assert not (tmp_path / "missing-dir").exists()


def test_runner_inspect_guard_loose_mode_and_wrong_uid(tmp_path, monkeypatch):
    # neg2/116: `st_uid != geteuid() or mode & 0o077` -> `and`. The
    # journal constructor is faked because the real one refuses a
    # loose-mode directory before the inspect guard is reached.
    saved = _saved_receipts(monkeypatch)
    _fake_journal(monkeypatch)
    monkeypatch.setenv(runner.POLICY_ENV, "ask-owner")
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path))
    previewed = []
    monkeypatch.setattr(runner, "private_review_preview",
                        lambda *a, **k: previewed.append((a, k)) or {"slot": a[1]})
    monkeypatch.setattr(runner, "_PrivateChallengeReader",
                        lambda source: "reader")
    out = tmp_path / "out.json"
    blocked = {"status": "blocked",
               "reason_code": "challenge-update-private-preview-location",
               "write_attempts": 0, "readback_verified": False}
    os.chmod(tmp_path, 0o755)  # owner is us, mode is loose
    try:
        assert runner.main(["--action", "inspect", "--slot", "slot-2",
                            "--output", str(out)]) == 1
        assert saved[-1] == (out, blocked)
        os.chmod(tmp_path, 0o700)  # mode tight, uid wrong
        monkeypatch.setattr(os, "geteuid",
                            lambda: os.stat(tmp_path).st_uid + 1)
        assert runner.main(["--action", "inspect", "--slot", "slot-2",
                            "--output", str(out)]) == 1
        assert saved[-1] == (out, blocked)
    finally:
        os.chmod(tmp_path, 0o700)
    assert previewed == []


def test_runner_inspect_forwards_exact_journal_slot_reader(tmp_path, monkeypatch):
    # neg2/133: private_review_preview(None, ...) instead of the
    # constructed journal.
    saved = _saved_receipts(monkeypatch)
    journal, journal_calls = _fake_journal(monkeypatch)
    os.chmod(tmp_path, 0o700)
    monkeypatch.setenv(runner.POLICY_ENV, "ask-owner")
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path))
    monkeypatch.setenv(runner.DATA_SOURCE_ENV, "source-9")
    reader = object()
    reader_calls, preview_calls = [], []
    monkeypatch.setattr(runner, "_PrivateChallengeReader",
                        lambda source: reader_calls.append(source) or reader)
    monkeypatch.setattr(
        runner, "private_review_preview",
        lambda *a, **k: preview_calls.append((a, k)) or {"slot": a[1]})
    out = tmp_path / "out.json"
    assert runner.main(["--action", "inspect", "--slot", "slot-2",
                        "--output", str(out)]) == 0
    assert journal_calls == [((str(tmp_path),),
                              {"task_id": "private-lesson-challenge"})]
    assert reader_calls == ["source-9"]
    assert preview_calls == [((journal, "slot-2"),
                              {"source_reader": reader})]
    assert saved == [(out, {"status": "previewed", "slot": "slot-2"})]


def test_runner_publish_reads_exact_event_byte_bound(tmp_path, monkeypatch):
    # neg2/163,165: stream.read(MAX_EVENT_BYTES + 1) -> read(None) /
    # read(MAX_EVENT_BYTES + 2). The oversized verdict is identical
    # for a regular file, so the exact read size is pinned at the
    # stream boundary; the oversized boundary itself is also checked.
    saved = _saved_receipts(monkeypatch)
    journal, _journal_calls = _fake_journal(monkeypatch)
    monkeypatch.setenv(runner.POLICY_ENV, "preauthorized")
    monkeypatch.setenv(runner.JOURNAL_ENV, str(tmp_path))
    for key, value in (("GITHUB_EVENT_NAME", "issue_comment"),
                       ("GITHUB_REF", "refs/heads/main"),
                       ("GITHUB_WORKFLOW_REF", "wf@refs/heads/main"),
                       ("GITHUB_RUN_ATTEMPT", "1")):
        monkeypatch.setenv(key, value)
    publish_calls = []
    monkeypatch.setattr(
        runner, "publish_approved_challenge",
        lambda *a, **k: publish_calls.append((a, k)) or {
            "status": "verified-write", "reason_code": "verified-write",
            "write_attempts": 1, "readback_verified": True})
    payload = [b'{"action": "created"}']
    open_calls, read_calls = [], []

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, *args):
            read_calls.append(args)
            return payload[0]

    def fake_open(path, mode="r", *args, **kwargs):
        open_calls.append((path, mode, args, kwargs))
        return _Stream()

    monkeypatch.setattr(Path, "open", fake_open)
    event_file = tmp_path / "event.json"
    out = tmp_path / "out.json"
    argv = ["--action", "publish", "--slot", "slot-9",
            "--owner-event", str(event_file), "--output", str(out)]
    assert runner.main(argv) == 0
    assert open_calls == [(event_file, "rb", (), {})]
    assert read_calls == [(runner.MAX_EVENT_BYTES + 1,)]
    assert publish_calls == [(
        (journal, "slot-9", {"action": "created"}),
        {"context": {"event_name": "issue_comment", "ref": "refs/heads/main",
                     "workflow_ref": "wf@refs/heads/main",
                     "run_attempt": "1"},
         "policy": "preauthorized"})]
    assert saved[-1][1]["status"] == "verified-write"
    payload[0] = b"x" * (runner.MAX_EVENT_BYTES + 1)
    assert runner.main(argv) == 1
    assert read_calls == [(runner.MAX_EVENT_BYTES + 1,)] * 2
    assert saved[-1][1] == {
        "status": "blocked",
        "reason_code": "challenge-update-oversized-owner-event",
        "write_attempts": 0, "readback_verified": False}
    assert len(publish_calls) == 1


# --- _owner_grant (neg3) -----------------------------------------------------

def _grant(monkeypatch, *, issue_number=1, comment_id=1, slot="slot-1",
           body=None, body_slot=None, body_digest=None, created=None,
           proposal_issue_number=None, canonical_user="owner",
           get_raises=False, now=NOW):
    """Call _owner_grant against a canonical fake mirroring the event.

    The canonical comment/issue echo the event exactly (body, ids,
    timestamps, issue URL), so a mutant that wrongly admits the event
    past an early check succeeds outright instead of failing later.
    Returns (result_or_None, get_paths); WriteBlocked propagates.
    """
    grant_proposal = {
        "issue_number": (issue_number if proposal_issue_number is None
                         else proposal_issue_number),
        "source_revision": REVISION,
    }
    if body is None:
        body = (challenge_revision.CHALLENGE_WRITE_COMMAND
                + (slot if body_slot is None else body_slot) + " "
                + (_digest(grant_proposal) if body_digest is None
                   else body_digest)
                + " req-1 LL-93 " + REVISION)
    created = _iso(NOW) if created is None else created
    event = {
        "action": "created",
        "repository": {"full_name": admission.REPOSITORY,
                       "id": admission.REPOSITORY_ID},
        "issue": {"number": issue_number},
        "comment": {"id": comment_id, "body": body,
                    "created_at": created, "updated_at": created,
                    "user": deepcopy(OWNER)},
    }
    canonical_comment = {
        "id": comment_id, "body": body, "created_at": created,
        "updated_at": created,
        "issue_url": ("https://api.github.com/repos/" + admission.REPOSITORY
                      + "/issues/" + str(issue_number)),
    }
    if canonical_user == "owner":
        canonical_comment["user"] = deepcopy(OWNER)
    elif canonical_user != "missing":
        canonical_comment["user"] = canonical_user
    paths = []

    def get(path):
        paths.append(path)
        if get_raises:
            raise RuntimeError("canonical read failed")
        if path.startswith("/issues/comments/"):
            return deepcopy(canonical_comment)
        return {"number": issue_number}

    monkeypatch.setattr(challenge_revision, "_get", get)
    result = challenge_revision._owner_grant(
        event, context=dict(CONTEXT), now=now, slot=slot,
        proposal=grant_proposal)
    return result, paths


def _grant_blocked(monkeypatch, code, **kwargs):
    with pytest.raises(admission.WriteBlocked) as excinfo:
        _grant(monkeypatch, **kwargs)
    assert excinfo.value.args == (code,)


def test_owner_grant_boundary_ids_exact_admitted_request(monkeypatch):
    # neg3/80,81 (issue number <= 1 / < 2), 98,99 (comment id <= 1 /
    # < 2): id == 1 is valid. neg3/272,277: AdmittedRequest
    # issue_number replaced by None / omitted (default 0).
    result, paths = _grant(monkeypatch, issue_number=1, comment_id=1)
    assert result == admission.AdmittedRequest(
        comment_id=1, expected_lesson_id="LL-93",
        expected_revision=REVISION, request_id="req-1", issue_number=1)
    assert paths == ["/issues/1", "/issues/comments/1"]


def test_owner_grant_issue_number_zero_and_non_int_exact_code(monkeypatch):
    # neg3/72: `type(number) is not int or number < 1` -> `and` admits
    # 0 (canonical fake mirrors it) and turns "1" into a TypeError
    # masked as challenge-owner-grant-unverified.
    _grant_blocked(monkeypatch, "challenge-grant-invalid-owner-comment",
                   issue_number=0)
    _grant_blocked(monkeypatch, "challenge-grant-invalid-owner-comment",
                   issue_number="1")


def test_owner_grant_body_prefix_and_length_boundaries(monkeypatch):
    # neg3/122: `not startswith(...) or len(body) > 512` -> `and`
    # admits a same-length wrong-prefix body (the split suffix is
    # unchanged, so the grant would succeed).
    grant_proposal = {"issue_number": 1, "source_revision": REVISION}
    valid_body = (challenge_revision.CHALLENGE_WRITE_COMMAND
                  + "slot-1 " + _digest(grant_proposal)
                  + " req-1 LL-93 " + REVISION)
    _grant_blocked(monkeypatch, "challenge-grant-invalid-owner-command",
                   body="X" + valid_body[1:])
    # neg3/128 (len >= 512) and 129 (len > 513): pad the slot so the
    # whole command is exactly 512 (valid) / 513 (refused) chars.
    fixed = (len(challenge_revision.CHALLENGE_WRITE_COMMAND) + 1 + 64
             + len(" req-1 LL-93 ") + len(REVISION))
    for total, admitted in ((512, True), (513, False)):
        slot = "s" * (total - fixed)
        body = (challenge_revision.CHALLENGE_WRITE_COMMAND + slot + " "
                + _digest(grant_proposal) + " req-1 LL-93 " + REVISION)
        assert len(body) == total
        if admitted:
            result, _paths = _grant(monkeypatch, slot=slot, body=body)
            assert result.issue_number == 1
            assert result.request_id == "req-1"
        else:
            _grant_blocked(monkeypatch,
                           "challenge-grant-invalid-owner-command",
                           slot=slot, body=body)


def test_owner_grant_split_and_binding_exact(monkeypatch):
    # neg3/134: split(" ") -> split(None) collapses a double space
    # into a valid 5-part command; split(" ") yields an empty part.
    grant_proposal = {"issue_number": 1, "source_revision": REVISION}
    double_spaced = (challenge_revision.CHALLENGE_WRITE_COMMAND
                     + "slot-1  " + _digest(grant_proposal)
                     + " req-1 LL-93 " + REVISION)
    _grant_blocked(monkeypatch, "challenge-grant-binding-invalid",
                   body=double_spaced)
    tabbed = (challenge_revision.CHALLENGE_WRITE_COMMAND
              + "slot-1\t" + _digest(grant_proposal)
              + " req-1 LL-93 " + REVISION)
    _grant_blocked(monkeypatch, "challenge-grant-binding-invalid",
                   body=tabbed)
    # neg3/136: `parts[0] != slot or parts[1] != digest` -> `and`
    # admits either mismatch alone.
    _grant_blocked(monkeypatch, "challenge-grant-binding-invalid",
                   body_slot="wrong-slot")
    _grant_blocked(monkeypatch, "challenge-grant-binding-invalid",
                   body_digest="0" * 64)


def test_owner_grant_canonical_missing_user_exact_code(monkeypatch):
    # neg3/239,241: canonical.get("user", {}) -> get("user", None) /
    # get("user"): is_owner(None) raises AttributeError, masked as
    # challenge-owner-grant-unverified instead of the changed code.
    _grant_blocked(monkeypatch, "challenge-grant-owner-comment-changed",
                   canonical_user="missing")


def test_owner_grant_timestamp_tz_and_future_boundaries(monkeypatch):
    # neg3/252,253: tzinfo-None checks joined by `and` fall through
    # to a naive/aware comparison (TypeError -> unverified code).
    naive_now = NOW.replace(tzinfo=None)
    _grant_blocked(monkeypatch, "challenge-grant-expired", now=naive_now)
    _grant_blocked(monkeypatch, "challenge-grant-expired",
                   created=naive_now.isoformat())
    # neg3/256: created >= now + 1 minute refuses the exact boundary;
    # created == now + 60s is valid.
    result, _paths = _grant(monkeypatch,
                            created=_iso(NOW + timedelta(minutes=1)))
    assert result.issue_number == 1
    # neg3/259: timedelta(minutes=2) admits a comment 90s in the
    # future; the bound is 1 minute.
    _grant_blocked(monkeypatch, "challenge-grant-expired",
                   created=_iso(NOW + timedelta(seconds=90)))


def test_owner_grant_unverified_exact_code_on_canonical_failure(monkeypatch):
    # neg3/265,266,267: generic-handler reason mutated to None /
    # XX-wrapped / upper-case.
    _grant_blocked(monkeypatch, "challenge-owner-grant-unverified",
                   get_raises=True)


# --- verify_review_comment (neg5: 107, 109) ---------------------------------

def test_verify_review_comment_missing_user_passes_empty_dict(monkeypatch):
    # neg5/107,109: comment.get("user", {}) -> get("user", None) /
    # get("user"). is_owner(None) would raise, but the generic handler
    # re-raises the same challenge-owner-review-unverified code, so
    # the exact {} default is pinned at the is_owner boundary.
    review_proposal = {"issue_number": 4518}
    body = ("/agent-os lesson-review slot-1 "
            + _digest(review_proposal) + " approved")
    comment = {"id": 101, "body": body, "created_at": _iso(NOW),
               "updated_at": _iso(NOW),
               "issue_url": ("https://api.github.com/repos/"
                             + admission.REPOSITORY + "/issues/4518")}
    paths = []

    def get(path):
        paths.append(path)
        if path == "/issues/comments/101":
            return deepcopy(comment)
        return {"number": 4518}

    monkeypatch.setattr(challenge_revision, "_get", get)
    seen = []
    monkeypatch.setattr(challenge_revision, "is_owner",
                        lambda user: seen.append(user) or user == OWNER)
    with pytest.raises(admission.WriteBlocked) as excinfo:
        challenge_revision.verify_review_comment(
            "slot-1", review_proposal, "github-comment:101",
            decision="approved", now=NOW)
    assert excinfo.value.args == ("challenge-owner-review-unverified",)
    assert seen == [{}]
    assert paths == ["/issues/comments/101", "/issues/4518"]
    comment["user"] = deepcopy(OWNER)
    assert challenge_revision.verify_review_comment(
        "slot-1", review_proposal, "github-comment:101",
        decision="approved", now=NOW) == "github-comment:101"
    assert seen == [{}, OWNER]
