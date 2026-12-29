"""LL-132: private challenge journal replay and exact-readback contract."""
import json
import hashlib
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal, JournalUnavailable

REPO = "Blummer92/agent-os"
REQUEST = SimpleNamespace(repository=REPO, issue_number=4518)

def proposal(**changes):
    value = dict(
        repository=REPO, issue_number=4518, packet_id="packet-1",
        lesson_id="LL-132", source_revision="2026-12-28T01:02:03Z",
        attempt_binding="attempt-1", source_authority="advisory-only",
        currentness="current", source_preview_digest="a" * 64,
        execution_authorized=False, github_writes_authorized=False,
        canonical_github_refs=["https://github.com/Blummer92/agent-os/issues/4518"],
        concern="Review prior behavior", proposed_guidance="Confirm exact page",
        review_required=True, notion_write_authorized=False, activation_authorized=False,
    )
    value.update(changes)
    return value

def journal(tmp_path):
    return FileTaskRequestJournal(str(tmp_path / "private"), task_id="owner-review")

def test_first_stage_and_verified_replay_have_one_write(tmp_path, monkeypatch):
    j = journal(tmp_path)
    writes = []
    original = j._write
    def counted(*args):
        writes.append(args)
        return original(*args)
    monkeypatch.setattr(j, "_write", counted)
    p = proposal()
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("staged",)
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("verified-existing",)
    assert len(writes) == 1
    (keys, more) = j.lesson_challenge_page()
    assert len(keys) == 1 and not more
    assert j.read_lesson_challenge(keys[0])["proposal"] == p

def test_conflicting_replay_is_not_a_new_write(tmp_path, monkeypatch):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    writes = []
    monkeypatch.setattr(j, "_write", lambda *a: writes.append(a))
    with pytest.raises(JournalUnavailable, match="lesson-challenge-conflict"):
        j.stage_lesson_challenges(REQUEST, (proposal(proposed_guidance="Different"),))
    assert writes == []

@pytest.mark.parametrize("change", [
    {"review_required": False}, {"notion_write_authorized": True},
    {"activation_authorized": True}, {"canonical_github_refs": None},
    {"source_authority": None}, {"currentness": "made-up"},
    {"source_preview_digest": "wrong"}, {"execution_authorized": True},
    {"github_writes_authorized": True}, {"repository": "wrong/repo"},
])
def test_invalid_challenge_never_writes(tmp_path, change):
    j = journal(tmp_path)
    with pytest.raises(JournalUnavailable):
        j.stage_lesson_challenges(REQUEST, (proposal(**change),))
    assert j.lesson_challenge_page() == ((), False)

def test_corrupt_existing_record_cannot_verify_replay(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    path, = (tmp_path / "private").glob("lesson-challenge-*.json")
    entry = json.loads(path.read_text())
    entry["review_status"] = "approved"
    path.write_text(json.dumps(entry))
    with pytest.raises(JournalUnavailable):
        j.stage_lesson_challenges(REQUEST, (p,))

def test_readback_failure_cannot_claim_success(tmp_path, monkeypatch):
    j = journal(tmp_path)
    original = j._read_challenge_locked
    calls = [0]
    def failing_readback(slot):
        calls[0] += 1
        return original(slot) if calls[0] == 1 else None
    monkeypatch.setattr(j, "_read_challenge_locked", failing_readback)
    with pytest.raises(JournalUnavailable, match="lesson-challenge-readback-unconfirmed"):
        j.stage_lesson_challenges(REQUEST, (proposal(),))

def test_restarted_host_and_concurrent_identical_replays(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: j.stage_lesson_challenges(REQUEST, (p,)), range(20)))
    assert results.count(("staged",)) == 1
    assert results.count(("verified-existing",)) == 19
    assert journal(tmp_path).stage_lesson_challenges(REQUEST, (p,)) == ("verified-existing",)

def test_different_issue_is_a_different_challenge_identity(tmp_path):
    j = journal(tmp_path)
    assert j.stage_lesson_challenges(REQUEST, (proposal(),)) == ("staged",)
    assert j.stage_lesson_challenges(REQUEST, (proposal(issue_number=2),)) == ("staged",)
    assert len(j.lesson_challenge_page()[0]) == 2

def test_private_permissions(tmp_path):
    j = journal(tmp_path)
    j.stage_lesson_challenges(REQUEST, (proposal(),))
    path, = (tmp_path / "private").glob("lesson-challenge-*.json")
    assert path.stat().st_mode & 0o077 == 0

def test_owner_review_decision_exact_digest_and_replay(tmp_path, monkeypatch):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    writes = []
    original = j._write
    def counted(*args):
        writes.append(args)
        return original(*args)
    monkeypatch.setattr(j, "_write", counted)
    assert j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                                     decision="approved", reviewer="owner") == "decided"
    assert j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                                     decision="approved", reviewer="owner") == "verified-existing"
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("verified-existing",)
    assert j.read_lesson_challenge(slot)["review_status"] == "approved"
    assert len(writes) == 1

def test_review_conflict_and_wrong_digest_never_write(tmp_path, monkeypatch):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    writes = []
    monkeypatch.setattr(j, "_write", lambda *args: writes.append(args))
    with pytest.raises(JournalUnavailable, match="lesson-challenge-decision-conflict"):
        j.decide_lesson_challenge(slot, expected_proposal_sha256="0" * 64,
                                  decision="approved", reviewer="owner")
    with pytest.raises(JournalUnavailable, match="lesson-challenge-conflict"):
        j.stage_lesson_challenges(REQUEST, (proposal(concern="Changed"),))
    assert writes == []

def test_revocation_is_terminal_and_exact_replay_still_readable(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert j.decide_lesson_challenge(
        slot, expected_proposal_sha256=digest,
        decision="approved", reviewer="owner",
    ) == "decided"
    assert j.decide_lesson_challenge(
        slot, expected_proposal_sha256=digest,
        decision="revoked", reviewer="owner",
    ) == "decided"
    assert j.read_lesson_challenge(slot)["review_status"] == "revoked"
    assert j.stage_lesson_challenges(REQUEST, (p,)) == ("verified-existing",)
    with pytest.raises(JournalUnavailable, match="lesson-challenge-decision-conflict"):
        j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                                  decision="approved", reviewer="owner")

def test_claim_stays_uncertain_after_acknowledgement_loss(tmp_path):
    j = journal(tmp_path)
    p = proposal()
    j.stage_lesson_challenges(REQUEST, (p,))
    (slot,), _ = j.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                              decision="approved", reviewer="owner")
    args = dict(comment_id=123, request_id="test-scope", original_revision=p["source_revision"])
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    assert j.claim_challenge_update_once(slot, **args) == "uncertain"
    with pytest.raises(JournalUnavailable, match="challenge-update-conflict"):
        j.claim_challenge_update_once(slot, **{**args, "comment_id": 124})
    assert j.read_challenge_update(slot)["state"] == "claimed"

def test_outdated_critique_can_be_queued_for_review_without_write_permission(tmp_path):
    j = journal(tmp_path)
    stale = proposal(currentness="stale")
    assert j.stage_lesson_challenges(REQUEST, (stale,)) == ("staged",)
    (slot,), _ = j.lesson_challenge_page()
    assert j.read_lesson_challenge(slot)["proposal"]["currentness"] == "stale"


def test_unknown_proposal_keys_and_malformed_lesson_id_refused(tmp_path):
    j = journal(tmp_path)
    for change in ({"surprise_authority": True}, {"lesson_id": "LL-0"},
                   {"lesson_id": "lesson-1"}, {"agent_id": 7},
                   {"source_head_sha": "xyz"}, {"coverage_truncated": "no"}):
        with pytest.raises(JournalUnavailable):
            j.stage_lesson_challenges(REQUEST, (proposal(**change),))
    assert j.lesson_challenge_page() == ((), False)
    # Bound identity fields from the verified packet projection are kept.
    bound = proposal(agent_id="agent-1", source_head_sha="b" * 40,
                     task_evidence_refs=["task_reference"],
                     lesson_evidence_refs=["title"], coverage_truncated=False,
                     required_by_host=True, reason_code="outdated",
                     alternative_lesson_id=None, alternative_source=None)
    assert j.stage_lesson_challenges(REQUEST, (bound,)) == ("staged",)


def test_tuple_staging_is_atomic_on_conflict(tmp_path):
    j = journal(tmp_path)
    first = proposal()
    j.stage_lesson_challenges(REQUEST, (first,))
    newcomer = proposal(packet_id="packet-2")
    with pytest.raises(JournalUnavailable, match="lesson-challenge-conflict"):
        j.stage_lesson_challenges(
            REQUEST, (newcomer, proposal(proposed_guidance="Different")))
    slots, _ = j.lesson_challenge_page()
    assert len(slots) == 1  # newcomer was not staged


def test_discovery_cursor_enumerates_beyond_one_page(tmp_path):
    j = journal(tmp_path)
    for index in range(130):
        j.stage_lesson_challenges(
            REQUEST, (proposal(packet_id=f"packet-{index}"),))
    seen, after = [], None
    while True:
        page_slots, more = j.lesson_challenge_page(limit=128, after=after)
        seen.extend(page_slots)
        if not more:
            break
        after = page_slots[-1]
    assert len(seen) == 130 and len(set(seen)) == 130
    with pytest.raises(JournalUnavailable):
        j.lesson_challenge_page(after="not-a-slot")


def test_released_claim_can_be_reclaimed_recorded_cannot(tmp_path):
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
    assert j.claim_challenge_update_once(slot, **args) == "claimed"
    assert j.release_challenge_update_claim(
        slot, **args, reason="challenge-review-revoked") == "released"
    assert j.release_challenge_update_claim(
        slot, **args, reason="challenge-review-revoked") == "verified-existing"
    assert j.claim_challenge_update_once(
        slot, **{**args, "comment_id": 124}) == "claimed"
