"""Exact content binding, authored applicability, and real Git ancestry."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.agent_os_notion_lessons_write import auto_publish as auto, catalog
from scripts.agent_os_notion_lessons_write.admission import OWNER_ID, WriteBlocked
from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from tests.agent_os_notion_lessons_write.test_auto_publish import (
    BASE, HEAD, KEY, POLICY, REF, DraftClient, digest, manifest,
)
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import git


def context(before=BASE, head=HEAD):
    event = {"repository": {"id": auto.REPOSITORY_ID, "full_name": auto.REPOSITORY,
                            "default_branch": "main"},
             "before": before, "after": head, "ref": REF, "forced": False,
             "deleted": False, "created": False}
    env = {"GITHUB_SHA": head, "GITHUB_REPOSITORY": auto.REPOSITORY,
           "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_REF_PROTECTED": "true",
           "GITHUB_WORKFLOW_REF": auto.WORKFLOW_REF,
           "AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH": "true"}
    return event, env


def select_bytes(before, after, *, recovery=False, loader=catalog.entry_for):
    event, env = context()
    if recovery:
        env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR_ID=str(OWNER_ID))
        event.update(sender={"id": OWNER_ID}, inputs={"request_id": KEY})
    return auto.select_request(event, env, checkout_sha=HEAD, is_ancestor=lambda *_: True,
                               read_manifest={BASE: before, HEAD: after}.__getitem__, load_entry=loader)


def changed_entry():
    entry = catalog.entry_for(KEY)
    return {**entry, "properties": {**entry["properties"],
                                    catalog.SUPPORTING_CASES: "Different unrelated applicability"}}


def test_repository_manifest_pins_complete_catalog_entry():
    head = Path(auto.MANIFEST).read_bytes()
    assert select_bytes(manifest(), head) == (KEY, digest())
    with pytest.raises(WriteBlocked, match="auto-context-untrusted"):
        select_bytes(manifest(), head, recovery=True)
    assert auto.reviewed_entry_digest(changed_entry()) != digest()
    assert auto.reviewed_entry_digest({"target_lesson_id": "LL-42",
                                       "properties": catalog.lesson_for(KEY)}) != digest()
    original = catalog.entry_for(KEY)
    reordered = {**original, "properties": dict(reversed(list(original["properties"].items())))}
    assert auto.reviewed_entry_digest(reordered) == digest()


@pytest.mark.parametrize("recovery", [False, True])
def test_same_id_content_drift_and_legacy_pin_refuse(recovery):
    refusal = "auto-context-untrusted" if recovery else "auto-create-digest-unverified"
    with pytest.raises(WriteBlocked, match=refusal):
        select_bytes(manifest(), manifest(KEY), recovery=recovery, loader=lambda _: changed_entry())
    legacy = json.dumps({"version": 1, "request_ids": [KEY]}).encode()
    with pytest.raises(WriteBlocked, match=refusal):
        select_bytes(manifest(), legacy, recovery=recovery)


def test_metadata_migration_is_not_an_enrollment():
    legacy = json.dumps({"version": 1, "request_ids": [KEY]}).encode()
    with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
        select_bytes(legacy, manifest(KEY))
    with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
        select_bytes(legacy, manifest(KEY, "another-request"))
    # A newly pinned snapshot alone does not create or recover authority.
    with pytest.raises(WriteBlocked, match="auto-context-untrusted"):
        select_bytes(legacy, manifest(KEY), recovery=True)


@pytest.mark.parametrize("bad", [None, "", "g"*64, "1"*63, 42])
def test_malformed_pin_never_admits(bad):
    raw = json.loads(manifest(KEY))
    raw["entry_sha256"][KEY] = bad
    with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
        select_bytes(manifest(), json.dumps(raw).encode())


def test_pinned_update_entry_never_admits():
    with pytest.raises(WriteBlocked, match="auto-entry-not-create"):
        select_bytes(manifest(), manifest(catalog.LL93_METADATA_REQUEST_ID))


def test_drift_before_reservation_stops_writer(monkeypatch):
    actual = catalog.entry_for(KEY)
    calls = iter((actual, changed_entry()))
    monkeypatch.setattr(auto, "entry_for", lambda _: next(calls))
    client = DraftClient()
    result = auto.publish_reviewed_create(KEY, expected_digest=auto.reviewed_entry_digest(actual),
                                          head=HEAD, policy=POLICY, client=client, current_main=lambda: HEAD)
    assert result["reason_code"] == "auto-create-digest-unverified"
    assert result["write_attempts"] == 0
    assert "reserve" not in client.calls and "write" not in client.calls


def test_bad_digest_fails_before_client_access():
    client = DraftClient()
    with pytest.raises(WriteBlocked, match="auto-create-digest-unverified"):
        auto.publish_reviewed_create(KEY, expected_digest="0" * 64, head=HEAD,
                                     policy=POLICY, client=client, current_main=lambda: HEAD)
    assert not client.calls


@pytest.mark.parametrize("bad", [(), "", "Only text;" , "Do not apply to lint", "x" * 513,
                                  "one; one", "See https://github.com/Blummer92/agent-os"])
def test_malformed_cases_rejected_by_catalog(bad):
    entry = catalog.entry_for(KEY)
    with pytest.raises(ValueError, match="reviewed-field-value-invalid"):
        catalog.validate_entry({**entry, "properties": {**entry["properties"], catalog.SUPPORTING_CASES: bad}})


@pytest.mark.parametrize("fault", ["missing", "wrong-type"])
def test_schema_rejects_incompatible_cases_before_reservation(fault):
    client = DraftClient()
    fields = client.schema_value["properties"]
    if fault == "missing":
        del fields[catalog.SUPPORTING_CASES]
    else:
        fields[catalog.SUPPORTING_CASES]["type"] = "url"
    result = auto.publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD,
                                          policy=POLICY, client=client, current_main=lambda: HEAD)
    assert result["reason_code"] == "live-schema-drift"
    assert "reserve" not in client.calls and "write" not in client.calls


def test_exact_authored_cases_survive_create_and_independent_readback():
    name = catalog.SUPPORTING_CASES
    client = DraftClient()
    result = auto.publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD,
                                          policy=POLICY, client=client, current_main=lambda: HEAD)
    expected = catalog.lesson_for(KEY)[name]
    assert client.sent[0][name] == {"rich_text": [{"type": "text", "text": {"content": expected}}]}
    assert result["status"] == "persisted" and result["readback_verified"]
    assert verify_persisted_write(result, lambda _: client, expected_request_id=KEY,
                                  require_dormant=True)["status"] == "verified-current-state"
    for fault in ("omitted", "truncated", "substituted"):
        mutated = deepcopy(client.page)
        if fault == "omitted":
            del mutated["properties"][name]
        elif fault == "truncated":
            mutated["properties"][name]["has_more"] = True
        else:
            mutated["properties"][name]["rich_text"][0]["text"]["content"] = "Different applicability"
        witness = DraftClient()
        witness.page = mutated
        assert verify_persisted_write(result, lambda _: witness, expected_request_id=KEY,
                                      require_dormant=True)["status"] == "unverified"


def test_over_32_commits_uses_real_prior_manifest_without_secrets(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    monkeypatch.chdir(upstream)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Offline Test")
    git("config", "user.email", "offline@example.invalid")
    path = Path(auto.MANIFEST)
    path.parent.mkdir(parents=True)
    prior = manifest(catalog.REQUEST_ID)
    path.write_bytes(prior)
    git("add", str(path))
    git("commit", "-qm", "Exact previous enrollment")
    before = git("rev-parse", "HEAD")
    git("checkout", "-qb", "unrelated")
    git("commit", "-q", "--allow-empty", "-m", "Not ancestor")
    wrong_before = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    for i in range(35):
        git("commit", "-q", "--allow-empty", "-m", f"Intervening {i}")
    path.write_bytes(manifest(catalog.REQUEST_ID, KEY))
    git("add", str(path))
    git("commit", "-qm", "Enroll one new pinned record")
    head = git("rev-parse", "HEAD")
    for depth in ("32", "0"):
        dest = tmp_path / f"clone-{depth}"
        git("clone", "-q", *(("--depth", "32") if depth == "32" else ()), upstream.as_uri(), str(dest))
        monkeypatch.chdir(dest)
        assert git("rev-parse", "HEAD") == head
        event, env = context(before, head)
        def read(ev):
            return auto.select_request(ev, env, checkout_sha=head, read_manifest=auto._read_manifest,
                    is_ancestor=lambda a, b: auto._git("merge-base", "--is-ancestor", a, b).returncode == 0)
        if depth == "32":
            with pytest.raises(WriteBlocked, match="auto-context-untrusted"):
                read(event)
            with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
                auto._read_manifest(before)
        else:
            assert auto._read_manifest(before) == prior
            assert read(event) == (KEY, digest())
            for invalid in ({**event, "before": wrong_before}, {**event, "forced": True}):
                with pytest.raises(WriteBlocked, match="auto-context-untrusted"):
                    read(invalid)
        monkeypatch.chdir(upstream)


def test_altered_digest_for_existing_enrollment_does_not_join_later_push():
    prior = manifest(KEY)
    candidate = json.loads(manifest(catalog.REQUEST_ID, KEY))
    candidate["entry_sha256"][KEY] = "a" * 64
    with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
        select_bytes(prior, json.dumps(candidate).encode())


def test_writer_cannot_confirm_success_when_provider_omits_reviewed_cases():
    class DroppedCases(DraftClient):
        def create(self, payload):
            result = super().create(payload)
            self.page["properties"].pop(catalog.SUPPORTING_CASES, None)
            return result
    client = DroppedCases()
    result = auto.publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD,
                                          policy=POLICY, client=client, current_main=lambda: HEAD)
    assert result["status"] == "uncertain" and not result["readback_verified"]
    assert result["write_attempts"] == 1 and client.calls.count("write") == 1


def test_policy_field_allowlist_does_not_expand_protected_capabilities():
    original = catalog.entry_for(KEY)
    for forbidden in ("Status", "Surface Before Work?", "Approval", "Owner / Agent",
                      "Applied in PRs", "Readiness"):
        assert forbidden not in catalog.WRITABLE_TYPES
        with pytest.raises(ValueError):
            catalog.validate_entry({**original, "properties": {**original["properties"],
                                                              forbidden: "false"}})


@pytest.mark.parametrize(("fault", "reason"), [
    (None, "independent-active-readback-and-cases-confirmed"),
    ("dormant", "independent-active-state-invalid"),
    ("applied", "independent-active-state-invalid"),
    ("revision", "independent-revision-mismatch"),
    ("wrong-page", "independent-page-identity-invalid"),
    ("archived", "independent-page-identity-invalid"),
    ("wrong-lesson", "independent-lesson-id-mismatch"),
    ("malformed-lesson", "independent-lesson-id-invalid"),
    ("missing-trash-state", "independent-page-currentness-unverified"),
    ("malformed-archive-state", "independent-page-currentness-unverified"),
    ("wrong-source", "active-readback-source-mismatch"),
    ("case-mismatch", "independent-active-relevance-invalid"),
])
def test_exact_active_readback_reuses_reviewed_cases(fault, reason, monkeypatch):
    from scripts.agent_os_notion_lessons_write import relevance_qualification as relevance

    client = DraftClient()
    receipt = auto.publish_reviewed_create(KEY, expected_digest=digest(), head=HEAD,
                                          policy=POLICY, client=client, current_main=lambda: HEAD)
    assert receipt["status"] == "persisted"
    witness = DraftClient()
    witness.page = deepcopy(client.page)
    props = witness.page["properties"]
    # Simulate an independently issued activation receipt for a later revision.
    # The earlier publication receipt must never verify the later page.
    witness.page["last_edited_time"] = "2026-12-07T09:00:00.000Z"
    witness.page["in_trash"] = False
    assert verify_persisted_write(receipt, lambda _: witness, expected_request_id=KEY,
                                  active_source_id=witness.source_id)["reason_code"] == (
                                      "independent-revision-mismatch")
    receipt_after_transition = {**receipt, "revision": witness.page["last_edited_time"]}
    props["Surface Before Work?"]["checkbox"] = fault != "dormant"
    if fault == "applied":
        props["Status"]["select"]["name"] = "Applied"
    elif fault == "revision":
        witness.page["last_edited_time"] = "2026-12-07T10:00:00.000Z"
    elif fault == "wrong-page":
        witness.page["id"] = "f" * 32
    elif fault == "archived":
        witness.page["archived"] = True
    elif fault == "wrong-lesson":
        props["Lesson ID"]["unique_id"]["number"] += 1
    elif fault == "malformed-lesson":
        props["Lesson ID"]["unique_id"] = "not an object"
    elif fault == "missing-trash-state":
        del witness.page["in_trash"]
    elif fault == "malformed-archive-state":
        witness.page["archived"] = "false"
    elif fault == "case-mismatch":
        other = relevance._AUTOMATIC_CASES[KEY]
        monkeypatch.setitem(relevance._AUTOMATIC_CASES, KEY, (*other[:2], other[3], other[2]))

    source = "f" * 32 if fault == "wrong-source" else witness.source_id
    result = verify_persisted_write(receipt_after_transition, lambda _: witness, expected_request_id=KEY,
                                    active_source_id=source)
    assert result["reason_code"] == reason
    assert result.get("active_readback_and_cases_verified", False) is (fault is None)
    assert result.get("live_retrieval_verified", False) is False
    assert result["activation_authorized"] is False
    assert result["write_causality_established"] is False
    assert "reserve" not in witness.calls and "write" not in witness.calls


def test_active_readback_requires_independent_target_context():
    factory = lambda _: pytest.fail("unexpected provider read")
    checks = (
        {"active_source_id": "1" * 32},
        {"active_source_id": "not-a-notion-id", "expected_request_id": KEY},
        {"active_source_id": "1" * 32, "expected_request_id": KEY, "require_dormant": True},
    )
    for args in checks:
        assert verify_persisted_write({}, factory, **args)["reason_code"] == "active-readback-context-invalid"


# What CKR5 stages for a new lesson; the reviewer's metadata is never part of it.
STAGED_OUTCOME = {
    "status": "reusable-new",
    "lesson_proposal": {
        "operation": "create", "catalog_ready": True,
        "catalog_entry_draft": {"target_lesson_id": None, "properties": {}},
        "publication_review": {"verdict": "no-lexical-match"},
    },
}


def _staged_create(client, *, grant=lambda *_: True, reader_factory=None,
                   main_is_protected=lambda: True, change_entry=None, record_verified=lambda *_: True,
                   current_main=lambda: HEAD):
    """The one staged publication route, called with the reviewer's exact approved digest."""
    event_key = "ckr6-learning-v1:" + "1" * 64
    staged = {
        "repository": auto.REPOSITORY, "assignment_id": "assignment-1", "issue_number": 4254,
        "pr_number": 4268, "head_sha": BASE, "publication_authorized": False, "activation_authorized": False,
        "outcome": STAGED_OUTCOME,
    }
    draft = dict(catalog.entry_for(KEY)["properties"])
    approved = auto.reviewed_entry_digest({"target_lesson_id": None, "properties": draft})
    if change_entry is not None:
        change_entry(draft)
    return auto.publish_staged_novel_create(
        event_key, lambda _key: deepcopy(staged), request_id=auto.enrollment_request_id(event_key),
        expected_digest=approved, verified_draft=draft,
        head=HEAD, source_id=client.source_id, policy=POLICY, client=client,
        current_main=current_main, main_is_protected=main_is_protected, grant_is_current=grant,
        reader_factory=reader_factory or (lambda _key: deepcopy(client)), record_verified=record_verified,
    )


@pytest.mark.parametrize("protection,grant", [(True, False), (False, True)])
def test_staged_create_requires_live_protection_and_grant(protection, grant):
    client = DraftClient()
    assert _staged_create(client, grant=lambda *_: grant,
                                   main_is_protected=lambda: protection) == "learning-publication-blocked"
    assert client.calls == []


def test_staged_create_refuses_different_content_before_client_access():
    client = DraftClient()
    assert _staged_create(client, change_entry=lambda values: values.update({
        "Guardrail": "Not the reviewed guardrail",
    })) == "learning-publication-blocked"
    assert client.calls == []


def test_staged_create_rechecks_revocation_after_reservation():
    client = DraftClient()
    grants = iter([True, True, False])
    assert _staged_create(client, grant=lambda *_: next(grants)) == "learning-publication-blocked"
    assert client.calls.count("reserve") == 1
    assert "write" not in client.calls


def test_staged_create_checks_current_grant_last_before_provider_write():
    client = DraftClient()

    def current_main():
        client.calls.append("main")
        return HEAD

    def grant(*_):
        client.calls.append("grant")
        return True

    assert _staged_create(client, grant=grant, current_main=current_main) == "learning-publication-verified"
    assert client.calls[client.calls.index("write") - 1] == "grant"


def test_staged_create_replays_by_readback_without_another_post():
    client = DraftClient()
    assert _staged_create(client) == "learning-publication-verified"
    assert _staged_create(client) == "learning-existing-lesson-verified"
    assert client.calls.count("reserve") == client.calls.count("write") == 1


def test_staged_create_requires_independent_readback_even_after_post():
    client = DraftClient()
    def read_unavailable(_key):
        raise OSError("not available")
    receipts = []
    def record(key, receipt):
        receipts.append((key, receipt))
        return True
    assert _staged_create(client, reader_factory=read_unavailable,
                                   record_verified=record) == "learning-publication-unconfirmed"
    assert receipts == []
    assert client.calls.count("write") == 1
    assert _staged_create(client, record_verified=record) == "learning-existing-lesson-verified"
    assert len(receipts) == 1 and receipts[0][1]["existing"] is True
    assert receipts[0][1]["page_id"] == client.page["id"]
    assert client.calls.count("write") == 1



def test_staged_create_without_durable_success_record_is_unconfirmed():
    client = DraftClient()
    assert _staged_create(client, record_verified=lambda *_: False) == "learning-publication-unconfirmed"
    assert _staged_create(client) == "learning-existing-lesson-verified"
    assert client.calls.count("write") == 1



@pytest.mark.parametrize(("fault", "reason"), [
    ("none", None),
    ("wrong-digest", "novel-create-digest-mismatch"),
    ("activation-property", "novel-create-content-invalid"),
    ("missing-metadata", "writer-relevance-metadata-incomplete"),
    ("missing-applicability", "lesson-applicability-incomplete"),
    ("known-id", "novel-create-known-id-refused"),
    ("positive-as-negative", "unrelated-task-false-positive"),
    ("not-a-dict", "novel-create-content-invalid"),
    ("read-only-mapping", "novel-create-content-invalid"),
])
def test_novel_create_qualification_is_digest_bound_and_non_authorizing(fault, reason):
    from dataclasses import replace
    from types import MappingProxyType

    from scripts.agent_os_notion_lessons_write.relevance_qualification import (
        RelevanceReview, _automatic_requests, qualify_unenrolled_create,
    )

    # Fictional novel content, never accessed by catalog ID. Use the existing
    # fixture scenarios to exercise the actual CKR11 normalizer and CKR2 selector.
    reviewed = catalog.entry_for(KEY)
    novel = {"target_lesson_id": None, "properties": dict(reviewed["properties"])}
    novel["properties"]["Lesson Learned"] = "Keep Git copy sources unchanged when projecting changed paths"
    positive, negative = _automatic_requests(KEY)

    if fault == "activation-property":
        novel["properties"]["Surface Before Work?"] = True
    elif fault == "missing-metadata":
        del novel["properties"]["Area"]
    elif fault == "missing-applicability":
        del novel["properties"][catalog.SUPPORTING_CASES]
    elif fault == "known-id":
        positive = (replace(positive[0], known_knowledge_refs=("LL-93",)),)
    elif fault == "positive-as-negative":
        negative = (positive[0],)
    expected = "0" * 64 if fault == "wrong-digest" else auto.reviewed_entry_digest(novel)
    entry = json.loads(json.dumps(novel))
    if fault == "not-a-dict":
        entry = [entry]
    elif fault == "read-only-mapping":
        # Only plain journal JSON is accepted, never another mapping type.
        entry = MappingProxyType(entry)
    result = qualify_unenrolled_create(
        entry, expected_entry_digest=expected,
        positive_requests=positive, hard_negative_requests=negative,
    )
    if reason is None:
        assert result.qualified is True
    elif reason == "unrelated-task-false-positive":
        assert result.qualified is False
        assert reason in result.reason_codes
    else:
        # A refusal before selection carries no selector counts.
        assert result == RelevanceReview(False, (reason,), 0, 0, 0, 0)


def test_novel_lost_receipt_reconciles_existing_page_without_second_post(monkeypatch):
    from scripts.agent_os_notion_lessons_write import auto_publish
    from scripts.agent_os_notion_lessons_write.relevance_qualification import reviewed_reader_contract

    item = catalog.entry_for(KEY)
    draft = dict(item["properties"])
    assert reviewed_reader_contract(draft)
    source = "00000000-0000-4000-8000-000000000001"
    key = "ckr6-learning-v1:" + "c" * 64
    request_id = auto.enrollment_request_id(key)
    head = "a" * 40
    stage = {
        "repository": "Blummer92/agent-os", "assignment_id": "task-1",
        "issue_number": 4269, "pr_number": 4292, "head_sha": head,
        "publication_authorized": False, "activation_authorized": False,
        "outcome": STAGED_OUTCOME,
    }
    calls, verification, receipts = [], [], []

    def execute(*_args, **_kwargs):
        calls.append("read-only-existing")
        return {
            "status": "unchanged", "request_id": request_id,
            "write_attempts": 0, "readback_verified": True,
            "page_id": source, "lesson_id": "LL-142",
            "revision": "2026-12-10T00:00:00.000Z",
        }

    def verify(*_args, **kwargs):
        verification.append(kwargs)
        return {"independent_existing_state_verified": True}

    monkeypatch.setattr(
        "scripts.agent_os_notion_lessons_write.writer._execute_entry", execute,
    )
    monkeypatch.setattr(
        "scripts.agent_os_notion_lessons_write.verify_live_write.verify_persisted_write",
        verify,
    )
    result = auto_publish.publish_staged_novel_create(
        key, lambda _: stage, request_id=request_id,
        expected_digest=auto_publish.reviewed_entry_digest(item),
        verified_draft=draft, head=head, source_id=source,
        policy=source + ":new-surface-off-v1",
        client=type("NovelClient", (), {"source_id": source})(),
        current_main=lambda: head, main_is_protected=lambda: True,
        grant_is_current=lambda *_: True,
        reader_factory=lambda *_: object(),
        record_verified=lambda _key, payload: receipts.append(payload) or True,
    )
    assert result == "learning-existing-lesson-verified"
    assert calls == ["read-only-existing"]
    assert len(verification) == len(receipts) == 1
    assert verification[0]["verified_novel_draft"] == draft
    assert receipts[0]["existing"] is True
    assert receipts[0]["write_attempts"] == 0
    assert receipts[0]["write_causality_established"] is False


@pytest.mark.parametrize("different_request", [False, True])
def test_novel_replay_requires_event_bound_request_and_verified_content(monkeypatch, different_request):
    from scripts.agent_os_notion_lessons_write import auto_publish
    item = catalog.entry_for(KEY)
    draft = dict(item["properties"])
    source = "00000000-0000-4000-8000-000000000001"
    head = "a" * 40
    receipts, reads = [], []
    monkeypatch.setattr(
        "scripts.agent_os_notion_lessons_write.writer._execute_entry",
        lambda *_a, **_kw: {
            "status": "unchanged", "request_id": auto.enrollment_request_id("ckr6-learning-v1:" + "c" * 64),
            "write_attempts": 0, "readback_verified": True, "page_id": source,
            "lesson_id": "LL-142", "revision": "2026-12-10T00:00:00.000Z",
        },
    )
    monkeypatch.setattr(
        "scripts.agent_os_notion_lessons_write.verify_live_write.verify_persisted_write",
        lambda *_a, **_kw: reads.append("checked") or {"independent_existing_state_verified": False},
    )
    status = auto_publish.publish_staged_novel_create(
        "ckr6-learning-v1:" + "c" * 64,
        lambda _: {
            "repository": "Blummer92/agent-os",
            "assignment_id": "task-1", "issue_number": 4269,
            "pr_number": 4292, "head_sha": head,
            "publication_authorized": False, "activation_authorized": False,
            "outcome": STAGED_OUTCOME,
        },
        request_id=auto.enrollment_request_id("ckr6-learning-v1:" + ("e" if different_request else "c") * 64),
        expected_digest=auto_publish.reviewed_entry_digest(item),
        verified_draft=draft, head=head, source_id=source,
        policy=source + ":new-surface-off-v1",
        client=type("NovelClient", (), {"source_id": source})(),
        current_main=lambda: head, main_is_protected=lambda: True,
        grant_is_current=lambda *_: True,
        reader_factory=lambda *_: object(),
        record_verified=lambda _key, payload: receipts.append(payload) or True,
    )
    assert status == ("learning-publication-blocked" if different_request
                      else "learning-publication-unconfirmed")
    assert reads == ([] if different_request else ["checked"])
    assert receipts == []


def test_semantic_duplicate_with_different_title_never_reaches_create():
    """A new title over an existing lesson's guidance is a duplicate, not a create."""
    client = DraftClient()
    assert _staged_create(client) == "learning-publication-verified"
    renamed = deepcopy(client.page)
    renamed["properties"]["Lesson Learned"]["title"][0]["text"]["content"] += " today"
    client.page, client.rows = renamed, [renamed]
    client.find_exact = lambda _title: {"results": [], "has_more": False}
    client.calls.clear()
    assert _staged_create(client) == "learning-publication-blocked"
    assert "reserve" not in client.calls and "write" not in client.calls


@pytest.mark.parametrize("terminal", [True, False], ids=["later-duplicate", "scan-not-terminal"])
def test_dormant_create_never_trusts_only_the_first_catalog_page(terminal):
    """LL-18: prove the bounded scan reached the end before reserving or creating."""
    from scripts.agent_os_notion_lessons_write.live import LiveLessonsClient
    from tests.agent_os_notion_lessons_write.test_semantic_snapshot import OTHER, row
    from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID
    from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

    cursors = []
    duplicate = row(222, catalog.lesson_for(KEY)["Lesson Learned"] + " today", 222)
    first_page = [row(i, OTHER, i) for i in range(1, 101)]

    def query(url, _headers, body, _timeout):
        assert url.endswith(f"/data_sources/{SOURCE_ID}/query") and body["page_size"] == 100
        cursors.append(body.get("start_cursor"))
        if len(cursors) == 1:
            return {"results": first_page, "has_more": True, "next_cursor": "page-two"}
        if terminal:
            return {"results": [duplicate], "has_more": False, "next_cursor": None}
        return {"results": [], "has_more": True, "next_cursor": "page-three"}

    class PaginatedClient(DraftClient):
        request_id = KEY  # Only selects the existing create-only scan contract.
        source_id = SOURCE_ID
        find_create_candidates = LiveLessonsClient.find_create_candidates
        _read = LiveLessonsClient._read

        def __init__(self):
            super().__init__()
            self._reader = NotionReadOnlyAdapter(token="", http_post_query_data_source=query)

    client = PaginatedClient()
    assert _staged_create(client) == "learning-publication-blocked"
    assert cursors == [None, "page-two"]
    assert "reserve" not in client.calls and "write" not in client.calls


# PR #4189 reviewed-catalog drafts: no-id CKR2 positive/hard-negative
# qualification evidence. This test is in the hosted Notion-publisher
# focused suite; it does not grant publication or mutate Notion.
_PR4189_REQUESTS = (
    "ckr4189-workflow-owner-20261217",
    "ckr4189-ca-by-descriptor-20261217",
    "ckr4189-default-off-complete-20261217",
    "ckr4189-journal-time-20261217",
    "ckr4189-journal-write-all-20261217",
    "ckr4189-fifo-before-check-20261217",
    "ckr4189-observer-nonblocking-20261217",
    "ckr4189-rpc-frame-size-20261217",
    "ckr4189-real-isolated-worker-20261217",
    "ckr4189-recursive-input-20261217",
)


@pytest.mark.parametrize("request_id", _PR4189_REQUESTS)
def test_4189_qualified_reader_metadata_and_no_id_scenarios(request_id):
    from scripts.agent_os_notion_lessons_write import relevance_qualification as relevance

    entry = catalog.entry_for(request_id)
    fields = entry["properties"]
    assert entry["target_lesson_id"] is None
    assert {"Area", "Learning Type", "Source Link", "Supporting Cases"} <= set(fields)
    assert fields["Source Link"] == "https://github.com/Blummer92/agent-os/pull/4189"
    assert relevance.reviewed_reader_contract(fields), request_id

    positive, negative = relevance._automatic_requests(request_id)
    assert len(positive) == len(negative) == 2
    assert all(not req.known_knowledge_refs for req in (*positive, *negative))
    result = relevance.qualify_reviewed_create(
        request_id, positive_requests=positive, hard_negative_requests=negative,
    )
    assert result.qualified, (request_id, result.reason_codes)
    assert (result.positive_hits, result.positive_total) == (2, 2)
    assert (result.hard_negative_false_positives, result.hard_negative_total) == (0, 2)
    assert result.publication_authorized is False
    assert result.activation_authorized is False


def test_4189_proposals_are_not_auto_enrolled():
    metadata = json.loads(Path(auto.MANIFEST).read_text(encoding="utf-8"))
    assert set(metadata["request_ids"]).isdisjoint(_PR4189_REQUESTS)
    assert set(metadata["entry_sha256"]).isdisjoint(_PR4189_REQUESTS)
