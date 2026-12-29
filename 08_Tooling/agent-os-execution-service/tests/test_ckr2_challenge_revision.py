"""#4518: owner-gated CKR2 review -> existing Notion PATCH and exact readbacks."""
from __future__ import annotations

from datetime import datetime, timezone
from types import MappingProxyType, SimpleNamespace
from copy import deepcopy
import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from scripts.agent_os_notion_lessons_write import admission, catalog, challenge_revision
from tests.agent_os_notion_lessons_write.test_writer import (
    CONTEXT, Client, PAGE_ID, REVISION, SOURCE_ID, _prop, event, page,
)

REPO = "Blummer92/agent-os"
REF = "https://github.com/Blummer92/agent-os/issues/4518"
REQUEST_ID = "ckr2-reviewed-guidance-test-4518"
GUIDANCE = "Verify the exact canonical record after replay."
NOW = datetime.now(timezone.utc)


def prepare(tmp_path, monkeypatch, *, review="approved", guidance=GUIDANCE,
            source=REF, lesson="LL-93"):
    journal = FileTaskRequestJournal(str(tmp_path / "private"), task_id="challenge-review")
    proposal = {
        "repository": REPO, "issue_number": 4518, "packet_id": "packet-1",
        "lesson_id": lesson, "source_revision": REVISION, "attempt_binding": "attempt-1",
        "source_authority": "advisory-only", "currentness": "current",
        "source_preview_digest": "a" * 64,
        "execution_authorized": False, "github_writes_authorized": False,
        "canonical_github_refs": [REF],
        "concern": "Prior instructions miss replay", "proposed_guidance": GUIDANCE,
        "review_required": True, "notion_write_authorized": False,
        "activation_authorized": False,
    }
    journal.stage_lesson_challenges(SimpleNamespace(repository=REPO), (proposal,))
    (slot,), _ = journal.lesson_challenge_page()
    digest = hashlib.sha256(json.dumps(
        proposal, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    binding = MappingProxyType({
        "target_lesson_id": "LL-93",
        "properties": MappingProxyType({"What To Do Next Time": guidance}),
    })
    monkeypatch.setattr(catalog, "LESSONS", MappingProxyType({
        **catalog.LESSONS, REQUEST_ID: binding,
    }))
    ev = event(
        f"/agent-os lesson-challenge-write {slot} {digest} {REQUEST_ID} LL-93 {REVISION}",
        number=4518,
    )
    ev["comment"]["created_at"] = NOW.isoformat().replace("+00:00", "Z")
    ev["comment"]["updated_at"] = ev["comment"]["created_at"]
    original = deepcopy(ev)
    review_comment = {
        **original["comment"], "id": 101,
        "body": f"/agent-os lesson-review {slot} {digest} {review}",
    }
    def get(path):
        if path == "/issues/4518":
            return dict(original["issue"])
        if path == "/issues/comments/100":
            return {**original["comment"],
                    "issue_url": "https://api.github.com/repos/" + REPO + "/issues/4518"}
        if path == "/issues/comments/101":
            return {**review_comment,
                    "issue_url": "https://api.github.com/repos/" + REPO + "/issues/4518"}
        raise AssertionError("unexpected GitHub URL")
    monkeypatch.setattr(admission, "_get", get)
    monkeypatch.setattr(challenge_revision, "_get", get)
    if review != "pending":
        assert challenge_revision.decide_from_owner_review_comment(
            journal, slot, comment_id=101, decision=review, now=NOW
        ) == "decided"
    existing = page(metadata={"Source Link": source})
    existing["properties"]["Supporting Source Links"] = {
        "type": "rich_text", "rich_text": []
    }
    client = Client(existing)
    return journal, slot, ev, client


def run(journal, slot, ev, client, *, policy="ask-owner"):
    return challenge_revision.publish_approved_challenge(
        journal, slot, ev, context=CONTEXT, policy=policy,
        client_factory=lambda _id: client, independent_factory=lambda _id: client,
        now=NOW,
    )


def test_real_bounded_writer_one_patch_and_two_reads(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    result = run(j, slot, ev, client)
    assert result["status"] == "verified-write", result
    assert result["readback_verified"] is True
    assert client.calls.count("write") == 1
    assert client.calls.count("get") >= 5  # preflight, writer, two post-write reads
    assert j.read_challenge_update(slot)["state"] == "recorded"
    audit = j.read_challenge_update(slot)["audit"]
    assert audit["source_id"] == SOURCE_ID and audit["page_id"] == PAGE_ID
    assert audit["before"]["What To Do Next Time"] != GUIDANCE
    assert audit["after"]["What To Do Next Time"] == GUIDANCE
    assert GUIDANCE not in json.dumps(result)


def test_exact_replay_is_read_only_and_rechecks_canonical_page(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    assert run(j, slot, ev, client)["status"] == "verified-write"
    assert run(j, slot, ev, client)["status"] == "verified-existing"
    assert client.calls.count("write") == 1
    client.page["properties"]["What To Do Next Time"] = _prop(
        "What To Do Next Time", "An unauthorized later edit"
    )
    replay = run(j, slot, ev, client)
    assert replay["status"] == "blocked"
    assert replay["reason_code"] == "challenge-update-replay-readback-unconfirmed"
    assert client.calls.count("write") == 1


@pytest.mark.parametrize("variation", [
    "off", "pending", "rejected", "stale", "wrong-source",
    "wrong-owner", "changed-comment", "scope-mismatch", "protected-field",
])
def test_denials_never_patch(tmp_path, monkeypatch, variation):
    j, slot, ev, client = prepare(
        tmp_path, monkeypatch, review=variation if variation in ("pending", "rejected") else "approved",
        source="https://github.com/Blummer92/agent-os/issues/999" if variation == "wrong-source" else REF,
    )
    if variation == "stale":
        client.page["last_edited_time"] = "2026-11-01T00:00:00.000Z"
    elif variation == "wrong-owner":
        ev["comment"]["user"]["id"] = 123
    elif variation == "changed-comment":
        ev["comment"]["body"] += " "
    elif variation == "scope-mismatch":
        monkeypatch.setattr(challenge_revision, "entry_for", lambda _: {
            "target_lesson_id": "LL-93",
            "properties": {"What To Do Next Time": "Unapproved substitute"},
        })
    elif variation == "protected-field":
        monkeypatch.setattr(challenge_revision, "entry_for", lambda _: {
            "target_lesson_id": "LL-93",
            "properties": {"What To Do Next Time": GUIDANCE, "Status": "New"},
        })
    result = run(j, slot, ev, client, policy="off" if variation == "off" else "ask-owner")
    assert result["status"] == "blocked", (variation, result)
    assert client.calls.count("write") == 0


def test_deleted_owner_comment_before_patch_is_not_a_write(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    original = challenge_revision._get
    calls = [0]
    def sometimes_missing(path):
        if path == "/issues/comments/100":
            calls[0] += 1
            if calls[0] > 1:
                raise RuntimeError("owner revoked")
        return original(path)
    monkeypatch.setattr(challenge_revision, "_get", sometimes_missing)
    result = run(j, slot, ev, client)
    assert result["status"] == "uncertain" and result["write_attempts"] == 1
    assert client.calls.count("write") == 0
    assert run(j, slot, ev, client)["status"] in ("blocked", "uncertain")
    assert client.calls.count("write") == 0


def test_lost_patch_acknowledgement_reconciles_without_second_patch(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    client.raise_mutation = True
    result = run(j, slot, ev, client)
    assert client.calls.count("write") == 1
    assert result["status"] in ("verified-write", "uncertain"), result
    assert run(j, slot, ev, client)["status"] in ("verified-existing", "uncertain")
    assert client.calls.count("write") == 1


def test_revoking_local_review_blocks_new_claim(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    p = j.read_lesson_challenge(slot)["proposal"]
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest, decision="approved", reviewer="owner")
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest, decision="revoked", reviewer="owner")
    assert run(j, slot, ev, client)["status"] == "blocked"
    assert client.calls.count("write") == 0


def test_two_publisher_races_share_one_permanent_claim(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(j, slot, ev, client), range(2)))
    assert client.calls.count("write") <= 1, results
    assert any(result["status"] in ("verified-write", "verified-existing", "uncertain")
               for result in results)

def test_unverified_reviewer_string_cannot_grant_write(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    p = j.read_lesson_challenge(slot)["proposal"]
    digest = hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    j.decide_lesson_challenge(slot, expected_proposal_sha256=digest,
                              decision="approved", reviewer="model-says-owner")
    assert run(j, slot, ev, client)["status"] == "blocked"
    assert client.calls.count("write") == 0

def test_approval_comment_deleted_before_publication(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    original = challenge_revision._get
    def gone(path):
        if path == "/issues/comments/101":
            raise FileNotFoundError("deleted")
        return original(path)
    monkeypatch.setattr(challenge_revision, "_get", gone)
    result = run(j, slot, ev, client)
    assert result["status"] == "blocked"
    assert client.calls.count("write") == 0

def test_preauthorized_mode_refuses_activated_source_and_preserves_dormancy(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    result = run(j, slot, ev, client, policy="preauthorized")
    assert result["status"] == "blocked"
    assert result["reason_code"] == "challenge-dormant-state-required"
    assert client.calls.count("write") == 0
    client.page["properties"]["Status"] = {"type": "select", "select": {"name": "New"}}
    client.rows[0]["properties"]["Status"] = {"type": "select", "select": {"name": "New"}}
    approved = run(j, slot, ev, client, policy="preauthorized")
    assert approved["status"] == "verified-write", approved
    assert client.calls.count("write") == 1
    assert j.read_challenge_update(slot)["audit"]["dormant_required"] is True
    client.page["properties"]["Surface Before Work?"]["checkbox"] = True
    after_activation = run(j, slot, ev, client, policy="preauthorized")
    assert after_activation["status"] == "blocked"
    assert client.calls.count("write") == 1


def test_approval_does_not_authorize_unrelated_field_or_usage_counter(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    original = challenge_revision.entry_for
    monkeypatch.setattr(challenge_revision, "entry_for", lambda _id: {
        "target_lesson_id": "LL-93",
        "properties": {
            "What To Do Next Time": GUIDANCE,
            "Usage Count": 25,
        },
    })
    result = run(j, slot, ev, client)
    assert result["status"] == "blocked"
    assert client.calls.count("write") == 0
    assert j.read_challenge_update(slot) is None

def test_owner_private_preview_shows_exact_diff_with_zero_writes(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    preview = challenge_revision.private_review_preview(j, slot, source_reader=client)
    assert preview["private_only"] is True
    assert preview["review_status"] == "pending"
    assert preview["lesson_id"] == "LL-93"
    assert preview["source_revision"] == REVISION
    assert preview["page_id"] == PAGE_ID
    assert preview["before"]["What To Do Next Time"] != GUIDANCE
    assert preview["after"]["What To Do Next Time"] == GUIDANCE
    assert preview["changed"] is True
    assert client.calls.count("write") == 0


def test_owner_preview_refuses_stale_canonical_source(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    client.page["last_edited_time"] = "2026-11-01T00:00:00.000Z"
    with pytest.raises(admission.WriteBlocked, match="challenge-source-revision-stale"):
        challenge_revision.private_review_preview(j, slot, source_reader=client)
    assert client.calls.count("write") == 0

def test_replay_denies_approved_guidance_on_wrong_source_provenance(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    assert run(j, slot, ev, client)["status"] == "verified-write"
    client.page["properties"]["Source Link"] = _prop(
        "Source Link", "https://github.com/Blummer92/agent-os/issues/999"
    )
    result = run(j, slot, ev, client)
    assert result["status"] == "blocked"
    assert result["readback_verified"] is False
    assert client.calls.count("write") == 1
