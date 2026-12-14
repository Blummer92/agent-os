"""Regressions for the independent exact-head publication audit."""
from copy import deepcopy
import json

import pytest

from scripts.agent_os_notion_lessons_write import auto_publish as auto, catalog, writer
from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from tests.agent_os_notion_lessons_write.test_auto_publish import DraftClient, HEAD, KEY, POLICY, manifest
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import (
    OfflineTransport, git, invoke, repo,  # noqa: F401 - existing isolated fixture
)
from tests.agent_os_notion_lessons_write.test_writer import Client, page, update_request


@pytest.mark.parametrize("change", ["two-new", "replace-pin"])
def test_rejected_transition_never_becomes_snapshot_authority(monkeypatch, repo, change):
    root, _, _ = repo
    manifest_path = root / auto.MANIFEST
    prior = catalog.REQUEST_ID if change == "two-new" else KEY
    pins = {prior: "a" * 64}
    previous = json.dumps(dict(version=2, request_ids=[prior], entry_sha256=pins))
    manifest_path.write_text(previous)
    git("add", auto.MANIFEST)
    git("commit", "-qm", "Prior enrollment")
    before = git("rev-parse", "HEAD")
    ids = (prior, KEY, catalog.CONTINUATION_CONSUMER_REQUEST_ID) if change == "two-new" else (KEY,)
    next_manifest = json.loads(manifest(*ids))
    if change == "two-new":
        next_manifest["entry_sha256"][prior] = pins[prior]
    manifest_path.write_text(json.dumps(next_manifest))
    git("add", auto.MANIFEST)
    git("commit", "-qm", "Rejected transition")
    head = git("rev-parse", "HEAD")
    for mode, reason in [(None, "auto-enrollment-invalid"), ("snapshot-dispatch", "auto-context-untrusted")]:
        code, receipt, transport, refs = invoke(monkeypatch, (root, before, head), mode, phase="admit")
        assert (code, receipt["status"], receipt["reason_code"]) == (1, "blocked", reason)
        assert refs == 0 and transport.posts == []


def _replace_entry(monkeypatch, changes=None, *, drop=(), candidate_key=KEY, keep_original=False):
    original = catalog.entry_for(KEY)
    values = {k: v for k, v in original["properties"].items() if k not in drop}
    entry = {"target_lesson_id": None, "properties": {**values, **(changes or {})}}
    monkeypatch.setattr(catalog, "LESSONS", {**catalog.LESSONS, candidate_key: entry} if keep_original
                        else {candidate_key: entry})
    return auto.reviewed_entry_digest(entry)


@pytest.mark.parametrize("changes,drop", [
    (None, ("Area",)), ({"Area": "Editorial"}, ()), (None, ("Supporting Cases",)),
])
def test_pinned_but_ckr_incompatible_draft_stops_before_io(monkeypatch, changes, drop):
    pin = _replace_entry(monkeypatch, changes, drop=drop)
    client = DraftClient()
    client.schema_value["properties"]["Area"]["select"]["options"].append({"name": "Editorial"})
    with pytest.raises(WriteBlocked, match="auto-reader-contract-invalid"):
        auto.publish_reviewed_create(KEY, expected_digest=pin, head=HEAD, policy=POLICY,
                                    client=client, current_main=lambda: HEAD)
    assert not client.calls


def test_title_only_catalog_twin_refuses_before_index_or_claim(monkeypatch):
    alternate = "offline-reviewed-distinct-title"
    pin = _replace_entry(monkeypatch, {
        "Lesson Learned": catalog.lesson_for(KEY)["Lesson Learned"] + " carefully",
    }, candidate_key=alternate, keep_original=True)
    client = DraftClient()
    with pytest.raises(WriteBlocked, match="auto-reviewed-content-duplicate"):
        auto.publish_reviewed_create(alternate, expected_digest=pin, head=HEAD, policy=POLICY,
                                    client=client, current_main=lambda: HEAD)
    assert not client.calls


@pytest.mark.parametrize("point", [1, 2])
def test_reader_chunk_bound_is_enforced_on_every_canonical_observation(monkeypatch, repo, point):
    class SplitGuardrail(OfflineTransport):
        def read(self, client, action, **kwargs):
            row = super().read(client, action, **kwargs)
            if action == "get_page" and len(self.gets) == point:
                raw = row["properties"]["Guardrail"]["rich_text"]
                text = raw[0]["text"]["content"]
                chunks = (*text[:20], text[20:])
                raw[:] = [{"type": "text", "text": {"content": item}, "plain_text": item}
                          for item in chunks]
            return row
    monkeypatch.setattr("tests.agent_os_notion_lessons_write.test_auto_publish_boundaries.OfflineTransport",
                        SplitGuardrail)
    rc, receipt, transport, refs = invoke(monkeypatch, repo, None)
    assert rc == 1 and receipt["status"] == "uncertain" and receipt["write_attempts"] == 1
    assert len(transport.posts) == refs == 1 and len(transport.gets) == point


@pytest.mark.parametrize("malformed", ["not-an-option", {"name": []}, {"name": " Notion "}, {"name": "Notion"}])
def test_independent_readback_rejects_bad_or_duplicate_option(monkeypatch, malformed):
    pin = _replace_entry(monkeypatch, {"Applies To": ("Notion",)})
    winner = DraftClient()
    receipt = auto.publish_reviewed_create(KEY, expected_digest=pin, head=HEAD, policy=POLICY,
                                           client=winner, current_main=lambda: HEAD)
    assert receipt["status"] == "persisted"
    observer = DraftClient()
    observer.page = deepcopy(winner.page)
    observer.page["properties"]["Applies To"]["multi_select"].append(malformed)
    verification = verify_persisted_write(receipt, lambda _: observer, expected_request_id=KEY,
                                          require_dormant=True)
    assert verification["reason_code"] == "independent-content-invalid"
    assert "write" not in observer.calls


def test_first_manual_cases_backfill_accepts_only_complete_empty_old_value(monkeypatch):
    cases = catalog.lesson_for(KEY)["Supporting Cases"]
    key = catalog.LL93_METADATA_REQUEST_ID
    monkeypatch.setattr(catalog, "LESSONS", {
        key: {"target_lesson_id": "LL-93", "properties": {"Supporting Cases": cases}},
    })
    original = page()
    original["properties"]["Supporting Cases"] = {"type": "rich_text", "rich_text": []}
    client = Client(existing=original)
    assert writer.execute(update_request(revision="2026-01-01T00:00:00.000Z"), client)["reason_code"] == "stale-revision-refused"
    assert not client.sent
    outcome = writer.execute(update_request(), client)
    assert outcome["status"] == "persisted" and outcome["readback_verified"]
    assert list(client.sent[0]) == ["Supporting Cases"]
    assert client.page["properties"]["Surface Before Work?"]["checkbox"] is False
    original["properties"]["Supporting Cases"]["has_more"] = True
    partial = Client(existing=original)
    assert writer.execute(update_request(), partial)["reason_code"] == "incomplete-page-property"
    assert not partial.sent


def test_real_reviewed_applicability_pair_qualifies_but_does_not_authorize():
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
    from scripts.agent_os_notion_lessons_write.relevance_qualification import qualify_reviewed_create

    def request(description, hint):
        return CodingKnowledgeRequest(
            task_reference=description,
            ecosystem_hints=("python",),
            capability_keywords=("qa feedback", hint),
            canonical_rule_refs=("https://github.com/Blummer92/agent-os/pull/4202",),
            specialized_knowledge_required=True,
        )
    review = qualify_reviewed_create(
        KEY,
        positive_requests=(request("Review changed-file projection in Git",
                                   "compare the Git changed paths to provider copy and rename rows"),),
        hard_negative_requests=(request("Review read-only file history", "display-only file history"),),
    )
    assert review.qualified and review.positive_hits == 1 and review.hard_negative_false_positives == 0
    assert not review.publication_authorized and not review.activation_authorized
