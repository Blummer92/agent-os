"""Offline event-to-receipt tests with real Git and the real writer and verifier."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import subprocess
from threading import Barrier
import urllib.error

import pytest

from scripts.agent_os_notion_lessons_write.admission import OWNER_ID

from scripts.agent_os_notion_lessons_write import auto_publish as auto
from scripts.agent_os_notion_lessons_write import catalog
from scripts.agent_os_notion_lessons_write.create_reservation import reservation_ref
from scripts.agent_os_notion_lessons_write.live import LiveLessonsClient
from scripts.agent_os_notion_lessons_write.writer import (
    activation_prerequisites, properties,
)
from tests.agent_os_notion_lessons_write.test_auto_publish import (
    DraftClient, KEY, POLICY, REF, digest, manifest,
)
from tests.agent_os_notion_lessons_write.test_writer import PAGE_ID, SOURCE_ID, page


class Reply(io.BytesIO):
    status = 201


class OfflineTransport:
    """Fake external effects. SQLite's unique key arbitrates persistent refs."""

    # The one lesson this provider accepts; a subclass may expect another.
    expected_reservation = reservation_ref(KEY)
    expected_properties = staticmethod(lambda: properties(KEY))

    def __init__(self, store, head, fault, receipt):
        self.store, self.head, self.fault, self.receipt = store, head, fault, receipt
        with sqlite3.connect(store) as db:
            db.execute("CREATE TABLE IF NOT EXISTS refs (name TEXT PRIMARY KEY)")
        self.posts = []
        self.gets = []
        self.trace = []
        self.row = None
        self.scan_count = 0
        self.schema = DraftClient().schema_value

    def open(self, request, timeout):
        body = json.loads(request.data)
        if request.full_url.endswith("/git/refs"):
            assert request.full_url == "https://api.github.com/repos/Blummer92/agent-os/git/refs"
            assert request.method == "POST" and timeout == 15
            assert body == {"ref": self.expected_reservation, "sha": self.head}
            self.trace.append("reserve-ref")
            try:
                with sqlite3.connect(self.store) as db:
                    db.execute("INSERT INTO refs VALUES (?)", (body["ref"],))
            except sqlite3.IntegrityError:
                raise urllib.error.HTTPError(request.full_url, 422, "exists", {}, None) from None
            if self.fault == "reservation-interrupted":
                raise TimeoutError("synthetic ref response lost")
            sha = "b" * 40 if self.fault == "reservation-wrong-sha" else self.head
            return Reply(json.dumps({"ref": body["ref"], "object": {"sha": sha}}).encode())

        assert request.full_url == "https://api.notion.com/v1/pages"
        assert request.method == "POST" and timeout == 25
        assert body == {"parent": {"type": "data_source_id", "data_source_id": SOURCE_ID},
                        "properties": self.expected_properties()}
        assert not catalog.PROTECTED_FIELDS & body["properties"].keys()
        if self.receipt is not None:
            assert json.loads(self.receipt.read_text()) == {
                "status": "uncertain", "reason_code": "execution-incomplete", "write_attempts": 1,
            }
        self.trace.append("notion-post")
        self.posts.append(body)
        self.row = self.canonical_row()
        if self.fault == "unsafe-default":
            self.row["properties"]["Status"]["select"] = {"name": "Applied"}
        if self.fault == "notion-interrupted":
            raise TimeoutError("synthetic POST response lost")
        return Reply(json.dumps({"id": PAGE_ID}).encode())

    @classmethod
    def canonical_row(cls):
        row = page()
        for name, payload in cls.expected_properties().items():
            kind = catalog.WRITABLE_TYPES[name]
            if kind in ("title", "rich_text"):
                payload[kind] = [
                    {**item, "plain_text": item["text"]["content"]} for item in payload[kind]
                ]
            row["properties"][name] = {"type": kind, **payload}
        row["properties"]["Status"]["select"] = {"name": "New"}
        return row

    def read(self, client, action, **payload):
        if action == "get_data_source":
            schema = deepcopy(self.schema)
            if self.fault == "schema-option-missing":
                schema["properties"]["Learning Type"]["select"]["options"] = []
            return schema
        if action == "query_data_source":
            self.trace.append("title" if "filter" in payload else "scan")
            if "filter" not in payload:
                self.scan_count += 1
                if self.fault == "late-direct-duplicate" and self.scan_count == 2:
                    self.row = self.canonical_row()
                    return {"results": [deepcopy(self.row)], "has_more": False}
            incomplete = "filter" not in payload and self.fault == "incomplete-scan"
            return {"results": [], "has_more": incomplete}
        assert action == "get_page" and payload == {"page_id": PAGE_ID}
        assert self.row is not None
        self.gets.append(client)
        current = deepcopy(self.row)
        if len(self.gets) == 2:
            assert self.gets[0] is not client
            if self.fault == "independent-lesson-id":
                current["properties"]["Lesson ID"]["unique_id"]["number"] += 1
            elif self.fault == "independent-revision":
                current["last_edited_time"] = "2026-12-03T00:00:01.000Z"
            elif self.fault == "independent-content":
                current["properties"]["Guardrail"]["rich_text"] = []
            elif self.fault == "independent-surface":
                current["properties"]["Surface Before Work?"]["checkbox"] = True
            elif self.fault == "independent-parent":
                current["parent"]["data_source_id"] = PAGE_ID
            elif self.fault == "independent-timeout":
                raise TimeoutError("synthetic independent read failure")
        return current


def git(*args):
    return subprocess.check_output(("git", *args), text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Offline Test")
    git("config", "user.email", "offline@example.invalid")
    git("commit", "-q", "--allow-empty", "-m", "No previous manifest")
    base = git("rev-parse", "HEAD")
    path = Path(auto.MANIFEST)
    path.parent.mkdir(parents=True)
    path.write_bytes(manifest(KEY))
    git("add", str(path))
    git("commit", "-qm", "Enroll one reviewed record")
    return tmp_path, base, git("rev-parse", "HEAD")


def bind(monkeypatch, transport):
    """Keep real HTTP request building, one-shot client, and reservation logic."""
    def init(client, request_id):
        client.request_id, client.source_id = request_id, SOURCE_ID
        client._token = "synthetic-only"
        client._create_reserved = False
        client._reader = type("ReaderVersion", (), {"notion_version": "2025-09-03"})()
        client._opener = transport

    monkeypatch.setattr(LiveLessonsClient, "__init__", init)
    monkeypatch.setattr(LiveLessonsClient, "_read",
                        lambda client, *args, **kwargs: transport.read(client, *args, **kwargs))
    monkeypatch.setattr(LiveLessonsClient, "verify_binding", lambda client: SOURCE_ID)
    monkeypatch.setattr("urllib.request.build_opener", lambda *args: transport)


def invoke(monkeypatch, repo, fault, suffix="", phase="execute"):
    root, base, head = repo
    receipt = root / f"receipt{suffix}.json"
    store = root / "provider-refs.sqlite"
    transport = OfflineTransport(store, head, fault, receipt)
    bind(monkeypatch, transport)
    env = {"GITHUB_SHA": head, "GITHUB_REPOSITORY": auto.REPOSITORY,
           "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_REF_PROTECTED": "true",
           "GITHUB_WORKFLOW_REF": auto.WORKFLOW_REF, "GITHUB_TOKEN": "synthetic-only",
           "AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH": "true",
           "AGENT_OS_AUTO_DRAFT_SOURCE_POLICY": POLICY}
    event = {"repository": {"id": auto.REPOSITORY_ID, "full_name": auto.REPOSITORY,
                            "default_branch": "main"},
             "before": base, "after": head, "ref": REF, "forced": False,
             "deleted": False, "created": False}
    if fault == "event-unprotected":
        env["GITHUB_REF_PROTECTED"] = "false"
    elif fault == "event-stale":
        event["after"] = base
    elif fault == "policy-destination":
        env["AGENT_OS_AUTO_DRAFT_SOURCE_POLICY"] = PAGE_ID + ":new-surface-off-v1"
    elif fault == "recovery":
        env["GITHUB_RUN_ATTEMPT"] = "2"  # GitHub reuses the original push payload.
    elif fault in {"snapshot-dispatch", "recovery-unenrolled", "recovery-wrong-actor"}:
        env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR_ID=str(OWNER_ID))
        event.update(sender={"id": OWNER_ID},
                     inputs={"request_id": "not-enrolled" if fault == "recovery-unenrolled" else KEY})
        if fault == "recovery-wrong-actor":
            env["GITHUB_ACTOR_ID"] = str(OWNER_ID + 1)
    elif fault in {"manifest-duplicate-field", "catalog-update-entry"}:
        path = Path(auto.MANIFEST)
        path.write_bytes(b'{"version":1,"version":1,"request_ids":["' + KEY.encode() + b'"]}'
                         if fault == "manifest-duplicate-field" else manifest(catalog.LL93_METADATA_REQUEST_ID))
        git("add", str(path))
        git("commit", "-qm", "Exercise changed enrollment")
        head = git("rev-parse", "HEAD")
        env["GITHUB_SHA"] = event["after"] = transport.head = head

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # Return actual checked-out SHA, except for the explicit moving-main fault.
    def branch(path):
        assert path == "/branches/main"
        return {"commit": {"sha": base if fault == "main-moves" and "reserve-ref" in transport.trace else head}}
    monkeypatch.setattr(auto, "_get", branch)
    event_path = root / f"event{suffix}.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    code = auto.main(["--phase", phase, "--event", str(event_path), "--receipt", str(receipt)])
    with sqlite3.connect(store) as db:
        refs, = db.execute("SELECT COUNT(*) FROM refs").fetchone()
    return code, json.loads(receipt.read_text()), transport, refs


def test_protected_push_runs_full_chain_and_keeps_draft_dormant(monkeypatch, repo):
    code, receipt, transport, refs = invoke(monkeypatch, repo, None)
    assert (code, refs, len(transport.posts), len(transport.gets)) == (0, 1, 1, 2)
    assert receipt == {"status": "persisted", "reason_code": "exact-canonical-readback-confirmed",
                       "write_attempts": 1, "lesson_id": "LL-93", "verification": "verified-current-state",
                       "activation_disposition": "standing-activation-authorization-required"}
    assert PAGE_ID not in json.dumps(receipt) and SOURCE_ID not in json.dumps(receipt)
    assert transport.trace == ["title", "scan", "title", "scan", "reserve-ref", "notion-post"]
    assert activation_prerequisites(transport.row) == {
        "required_fields_present": False, "missing_owner_activation": ["Surface Before Work?"],
        "missing_reviewed_metadata": [],
    }


@pytest.mark.parametrize(("fault", "reason", "status", "refs", "posts", "gets"), [
    ("event-unprotected", "auto-context-untrusted", "blocked", 0, 0, 0),
    ("event-stale", "auto-context-untrusted", "blocked", 0, 0, 0),
    ("manifest-duplicate-field", "auto-enrollment-invalid", "blocked", 0, 0, 0),
    ("catalog-update-entry", "auto-entry-not-create", "blocked", 0, 0, 0),
    ("policy-destination", "auto-draft-defaults-unverified", "blocked", 0, 0, 0),
    ("schema-option-missing", "descriptive-option-not-in-live-schema", "blocked", 0, 0, 0),
    ("incomplete-scan", "incomplete-duplicate-scan", "blocked", 0, 0, 0),
    ("reservation-interrupted", "create-reservation-unavailable", "blocked", 1, 0, 0),
    ("reservation-wrong-sha", "create-reservation-unconfirmed", "blocked", 1, 0, 0),
    ("main-moves", "auto-main-moved", "blocked", 1, 0, 0),
    ("unsafe-default", "protected-field-present-after-create", "uncertain", 1, 1, 1),
    ("notion-interrupted", "write-or-readback-unconfirmed", "uncertain", 1, 1, 0),
    ("independent-lesson-id", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("independent-revision", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("independent-content", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("independent-surface", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("independent-parent", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("independent-timeout", "independent-readback-unconfirmed", "uncertain", 1, 1, 2),
    ("snapshot-dispatch", "auto-context-untrusted", "blocked", 0, 0, 0),
    ("recovery-unenrolled", "auto-context-untrusted", "blocked", 0, 0, 0),
    ("recovery-wrong-actor", "auto-context-untrusted", "blocked", 0, 0, 0),
])
def test_boundary_faults(monkeypatch, repo, fault, reason, status, refs, posts, gets):
    code, receipt, transport, actual_refs = invoke(monkeypatch, repo, fault)
    assert (code, receipt["status"], receipt["reason_code"], receipt["write_attempts"]) == (
        1, status, reason, posts,
    )
    assert (actual_refs, len(transport.posts), len(transport.gets)) == (refs, posts, gets)
    assert receipt.get("verification") != "verified-current-state"


@pytest.mark.parametrize("first_fault", ["reservation-interrupted", "notion-interrupted", "main-moves"])
def test_owner_recovery_uses_permanent_claim_not_new_post(monkeypatch, repo, first_fault):
    _, _, first, refs = invoke(monkeypatch, repo, first_fault)
    assert refs == 1
    code, receipt, retry, refs = invoke(monkeypatch, repo, "recovery", suffix="-retry")
    assert code == 1 and receipt["reason_code"] == "create-reservation-already-exists"
    assert len(first.posts) == int(first_fault == "notion-interrupted")
    assert retry.posts == [] and refs == 1


def test_two_writers_share_one_committed_claim(monkeypatch, repo):
    root, _, head = repo
    store = OfflineTransport(root / "concurrent.sqlite", head, None, None)
    bind(monkeypatch, store)
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-only")
    monkeypatch.setenv("GITHUB_SHA", head)
    start = Barrier(2)
    def contender():
        client = LiveLessonsClient(KEY)
        start.wait(timeout=3)
        return auto.publish_reviewed_create(KEY, expected_digest=digest(), head=head, policy=POLICY,
                                            client=client, current_main=lambda: head)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: contender(), range(2)))
    assert sorted((r["reason_code"], r["write_attempts"]) for r in results) == [
        ("create-reservation-already-exists", 0), ("exact-canonical-readback-confirmed", 1),
    ]
    with sqlite3.connect(store.store) as db:
        assert db.execute("SELECT name FROM refs").fetchall() == [(reservation_ref(KEY),)]
    assert len(store.posts) == 1


def test_second_complete_scan_reuses_late_visible_canonical_duplicate(monkeypatch, repo):
    code, receipt, transport, refs = invoke(monkeypatch, repo, "late-direct-duplicate")
    assert code == 0 and receipt["status"] == "unchanged"
    assert receipt["write_attempts"] == 0 and receipt["verification"] == "no-new-write"
    assert transport.scan_count == 2 and transport.posts == [] and refs == 0


def test_replay_of_original_push_needs_no_new_comment_or_authority(monkeypatch, repo):
    code, receipt, transport, refs = invoke(monkeypatch, repo, "recovery")
    assert code == 0 and receipt["status"] == "persisted"
    assert len(transport.posts) == refs == 1


def test_failed_final_receipt_replace_keeps_conservative_provisional(monkeypatch, repo):
    import os
    original = os.replace
    replaces = []

    def replace(source, target):
        if Path(target).name == "receipt.json":
            replaces.append(target)
            if len(replaces) == 2:
                raise OSError("synthetic final receipt replacement failure")
        return original(source, target)

    monkeypatch.setattr(os, "replace", replace)
    code, receipt, transport, refs = invoke(monkeypatch, repo, None)
    assert code == 1
    assert receipt == {"status": "uncertain", "reason_code": "execution-incomplete", "write_attempts": 1}
    assert len(replaces) == 2 and len(transport.posts) == refs == 1


@pytest.mark.parametrize("active", [False, True])
def test_replay_rechecks_dormancy_at_the_independent_reader(monkeypatch, repo, active):
    class VisiblePriorCreate(OfflineTransport):
        def read(self, client, action, **payload):
            if action == "query_data_source":
                if self.row is None:
                    self.row = self.canonical_row()
                    self.row["properties"]["Surface Before Work?"] = {
                        "type": "checkbox", "checkbox": active,
                    }
                return {"results": [deepcopy(self.row)], "has_more": False}
            return super().read(client, action, **payload)

    monkeypatch.setattr(f"{__name__}.OfflineTransport", VisiblePriorCreate)
    code, receipt, transport, refs = invoke(monkeypatch, repo, None)
    assert refs == 0 and transport.posts == [] and receipt["write_attempts"] == 0
    assert (code, receipt["status"], receipt["reason_code"]) == (
        (1, "blocked", "independent-draft-state-invalid") if active else
        (0, "unchanged", "direct-duplicate-reused")
    )
    assert len({id(client) for client in transport.gets}) == 2


def test_receipt_reports_a_held_claim_when_main_changes(monkeypatch, repo):
    code, receipt, transport, refs = invoke(monkeypatch, repo, "main-moves")
    assert (code, receipt["status"], receipt["reason_code"]) == (1, "blocked", "auto-main-moved")
    assert receipt["create_reservation_acquired"] is True
    assert receipt["write_attempts"] == 0 and refs == 1 and not transport.posts


def test_receipt_distinguishes_recovered_identity_from_normal_creation(monkeypatch, repo):
    class VisibleAfterLostResponse(OfflineTransport):
        def read(self, client, action, **payload):
            if action == "query_data_source" and self.posts and "filter" in payload:
                return {"results": [deepcopy(self.row)], "has_more": False}
            return super().read(client, action, **payload)

    monkeypatch.setattr(f"{__name__}.OfflineTransport", VisibleAfterLostResponse)
    code, receipt, transport, refs = invoke(monkeypatch, repo, "notion-interrupted")
    assert (code, receipt["status"], receipt["verification"]) == (0, "persisted", "verified-current-state")
    assert receipt["create_receipt_recovered"] is True
    assert len(transport.posts) == refs == receipt["write_attempts"] == 1


def test_activation_handoff_failure_does_not_erase_dormant_write(monkeypatch, repo):
    from scripts.agent_os_notion_lessons_write import activation_intent

    def unavailable(**_):
        raise OSError("intent store unavailable")

    monkeypatch.setattr(activation_intent, "prepare_activation_intent", unavailable)
    code, receipt, transport, refs = invoke(monkeypatch, repo, None)
    assert (code, refs, len(transport.posts)) == (0, 1, 1)
    assert receipt["status"] == "persisted"
    assert receipt["verification"] == "verified-current-state"
    assert receipt["write_attempts"] == 1
    assert receipt["activation_disposition"] == "activation-intent-unverified"
