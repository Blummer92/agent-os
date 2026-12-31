"""No duplicate launch across GitHub-hosted runner attempts."""
from __future__ import annotations

import pytest

from scripts.agent_os_actions_native_claim import (
    RefAlreadyExists, ReservationBlocked, reservation_ref, reserve_once,
)

HEAD = "a" * 40
DIGEST = "b" * 64
EVENT = {
    "action": "created",
    "repository": {"full_name": "Blummer92/agent-os"},
    "sender": {"id": 32861845},
    "issue": {"number": 4564, "pull_request": {"url": "https://api.github.com/pr"}},
    "comment": {
        "id": 900, "user": {"id": 32861845, "login": "Blummer92"},
        "body": f"/agent-os begin-coding {HEAD} issue=4563 request=700 task={DIGEST}",
        "created_at": "2026-12-31T00:00:00Z",
        "updated_at": "2026-12-31T00:00:00Z",
        "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4564",
        "html_url": "https://github.com/Blummer92/agent-os/pull/4564#issuecomment-900",
    },
}
RECEIPT = {
    "admitted": True, "write_authorized": False, "worker_executed": False,
    "merge_authorized": False, "reason": "prewrite-ckr6-admitted",
    "pr_number": 4564, "head_sha": HEAD, "linked_issue_number": 4563,
    "request_comment_id": 700, "selector_comment_id": 900,
    "task_digest": DIGEST, "producer_result_comment_id": 701,
}


def claim(**kw):
    args = dict(event=EVENT, receipt=RECEIPT, source_sha=HEAD, attempt=1)
    args.update(kw)
    return args


def test_single_winner_and_replay_remains_fenced():
    state = {}
    def create(name, sha):
        if name in state:
            raise RefAlreadyExists()
        state[name] = sha
        return name, sha
    def read(name):
        return state[name]
    one = reserve_once(**claim(create_ref=create, read_ref=read))
    two = reserve_once(**claim(create_ref=create, read_ref=read))
    assert one["status"] == "reserved"
    assert one["scheduler_claim_verified"] is False
    assert one["worker_executed"] is False
    assert two["status"] == "blocked"
    assert two["reason"] == "native-claim-already-reserved"
    assert len(state) == 1


def test_uncertain_create_does_not_retry():
    calls = []
    def create(name, sha):
        calls.append(name)
        raise TimeoutError()
    outcome = reserve_once(**claim(create_ref=create, read_ref=lambda _: HEAD))
    assert outcome["reason"] == "native-claim-outcome-uncertain"
    assert len(calls) == 1


@pytest.mark.parametrize("attempt", [0, 2, True, "1"])
def test_retries_and_noncanonical_attempts_block_before_write(attempt):
    called = []
    with pytest.raises(ReservationBlocked):
        reserve_once(**claim(attempt=attempt, create_ref=lambda *x: called.append(x),
                                  read_ref=lambda _: HEAD))
    assert not called


def test_stale_or_false_admission_blocks_before_write():
    bad = dict(RECEIPT, head_sha="c" * 40)
    with pytest.raises(ReservationBlocked):
        reservation_ref(EVENT, bad)


def test_different_task_has_different_ref():
    import copy
    altered = dict(RECEIPT, task_digest="c" * 64)
    altered_event = copy.deepcopy(EVENT)
    altered_event["comment"]["body"] = (
        f"/agent-os begin-coding {HEAD} issue=4563 request=700 task={'c' * 64}")
    assert reservation_ref(altered_event, altered) != reservation_ref(EVENT, RECEIPT)


def test_wrong_readback_is_not_reserved():
    outcome = reserve_once(**claim(
        create_ref=lambda name, sha: (name, sha), read_ref=lambda _: "c" * 40))
    assert outcome["reason"] == "native-claim-readback-mismatch"
    assert outcome["status"] == "blocked"


def test_existing_different_source_never_relaunches():
    outcome = reserve_once(**claim(
        create_ref=lambda *_: (_ for _ in ()).throw(RefAlreadyExists()),
        read_ref=lambda _: "c" * 40))
    assert outcome["reason"] == "native-claim-existing-source-mismatch"
