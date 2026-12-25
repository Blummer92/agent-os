"""Offline schedules with independent effects, ordering and receipt oracles."""
import json
import os
from pathlib import Path
import sqlite3

import pytest

from scripts.agent_os_notion_lessons_write import auto_publish as auto, catalog
from tests.agent_os_notion_lessons_write import test_auto_publish_boundaries as boundary
from tests.agent_os_notion_lessons_write.test_auto_publish import KEY, digest, manifest
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import git, repo


def emit(**record):
    if path := os.getenv("CKR_TEMPORAL_TRACE"):
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, sort_keys=True) + "\n")


@pytest.fixture
def provider(monkeypatch):
    original = boundary.OfflineTransport

    class Provider(original):
        """Keep the existing request-shape checks; persist simulated pages as well as claims."""

        fault_at = None

        def __init__(self, *args):
            super().__init__(*args)
            with sqlite3.connect(self.store) as db:
                db.execute("CREATE TABLE IF NOT EXISTS pages (payload TEXT)")
                self.prior = db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
            self.events = []
            self.bodies = []

        def open(self, request, timeout):
            reserve = request.full_url.endswith("/git/refs")
            self.events.append("reserve" if reserve else "post")
            try:
                return super().open(request, timeout)
            finally:
                if not reserve and self.posts:
                    self.bodies.append(json.loads(request.data))
                    with sqlite3.connect(self.store) as db:
                        db.execute("INSERT INTO pages VALUES (?)", (json.dumps(self.row),))

        def read(self, client, action, **payload):
            if action == "query_data_source":
                self.events.append("title" if "filter" in payload else "scan")
                # Simulate a lagging index even though the row is persisted.
                self.events.append("complete-empty-index")
            if action != "get_page":
                return super().read(client, action, **payload)
            self.events.append("get")
            row = super().read(client, action, **payload)
            if len(self.gets) != type(self).fault_at:
                return row
            name = catalog.SUPPORTING_CASES
            props = row["properties"]
            if self.fault == "partial-cases":
                props[name]["has_more"] = True
            elif self.fault == "cursor-cases":
                props[name]["next_cursor"] = "synthetic-next"
            elif self.fault == "absent-cases":
                del props[name]
            elif self.fault == "partial-narrative":
                props["Guardrail"]["has_more"] = True
            elif self.fault == "cursor-narrative":
                props["Guardrail"]["next_cursor"] = "synthetic-next"
            elif self.fault == "inconsistent-narrative":
                part = props["Guardrail"]["rich_text"][0]
                part["plain_text"] = part["text"]["content"]
                part["text"]["content"] = "Different synthetic narrative."
            elif self.fault in ("split-identical-cases", "split-identical-narrative"):
                if self.fault == "split-identical-narrative":
                    name = "Guardrail"
                part = props[name]["rich_text"][0]["text"]["content"]
                props[name]["rich_text"] = [
                    {"type": "text", "text": {"content": half}, "plain_text": half}
                    for half in (part[:17], part[17:])
                ]
            return row

    monkeypatch.setattr(boundary, "OfflineTransport", Provider)
    return Provider


def check_trace(repo, label, data):
    code, receipt, transport, refs = data
    with sqlite3.connect(transport.store) as db:
        creates = db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    event_id = f"event{transport.receipt.stem.removeprefix('receipt')}.json"
    event = json.loads((repo[0] / event_id).read_text())
    emit(case=label, checkout=git("rev-parse", "HEAD"), event_before=event["before"],
         event_after=event["after"], fixture_digest=digest(), events=transport.events,
         post_payloads=transport.bodies, observed_reads=len(transport.gets),
         prior_creates=transport.prior, total_creates=creates, durable_claims=refs,
         exit_code=code, receipt=receipt)
    return code, receipt, creates, refs, transport.events


@pytest.mark.parametrize("point", [1, 2])
@pytest.mark.parametrize("fault", ["partial-cases", "cursor-cases", "absent-cases",
                                   "partial-narrative", "cursor-narrative",
                                   "inconsistent-narrative", "split-identical-cases", "split-identical-narrative"])
def test_two_observations_of_persisted_page(monkeypatch, repo, provider, fault, point):
    provider.fault_at = point
    code, receipt, creates, refs, events = check_trace(
        repo, f"{fault}/{point}", boundary.invoke(monkeypatch, repo, fault))
    assert (creates, refs) == (1, 1)
    assert events.index("reserve") < events.index("post") < events.index("get")
    if fault.startswith("split-identical-"):
        assert (code, receipt["status"], receipt["verification"]) == (
            0, "persisted", "verified-current-state")
        assert events.count("get") == 2
    else:
        assert (code, receipt["status"], receipt["write_attempts"]) == (1, "uncertain", 1)
        assert receipt.get("verification") != "verified-current-state"
        assert events.count("get") == point


@pytest.mark.parametrize("fault, expected_first, expected_creates", [
    ("reservation-interrupted", "blocked", 0),
    ("notion-interrupted", "uncertain", 1),
    ("independent-timeout", "uncertain", 1),
    ("main-moves", "blocked", 0),
    (None, "persisted", 1),
])
def test_restart_schedule_does_not_duplicate_a_durable_effect(
        monkeypatch, repo, provider, fault, expected_first, expected_creates):
    first = check_trace(repo, f"{fault}/initial", boundary.invoke(monkeypatch, repo, fault))
    assert (first[1]["status"], first[2], first[3]) == (expected_first, expected_creates, 1)
    for i in range(2):
        retry = check_trace(repo, f"{fault}/recovery-{i}", boundary.invoke(
            monkeypatch, repo, "recovery", suffix=f"-retry-{i}"))
        assert retry[0] == 1
        assert retry[1]["reason_code"] == "create-reservation-already-exists"
        assert (retry[2], retry[3]) == (expected_creates, 1)
        assert "post" not in retry[4]


@pytest.mark.parametrize("stage", ["before-reserve", "after-reserve", "before-verification"])
def test_observed_catalog_change_cannot_change_posted_payload(monkeypatch, repo, provider, stage):
    real = auto.entry_for
    seen = 0
    threshold = {"before-reserve": 2, "after-reserve": 3, "before-verification": 4}[stage]

    def load(key):
        nonlocal seen
        seen += 1
        entry = real(key)
        if seen >= threshold:
            return {**entry, "properties": {**entry["properties"],
                                            catalog.SUPPORTING_CASES: "Unreviewed fixture text"}}
        return entry

    monkeypatch.setattr(auto, "entry_for", load)
    data = boundary.invoke(monkeypatch, repo, None)
    code, receipt, creates, refs, events = check_trace(repo, stage, data)
    assert code == 1 and receipt["status"] in {"blocked", "uncertain"}
    assert receipt.get("verification") != "verified-current-state"
    assert refs == int(stage != "before-reserve")
    assert creates == int(stage == "before-verification")
    if creates:
        actual = data[2].bodies[0]["properties"][catalog.SUPPORTING_CASES]["rich_text"][0]
        assert actual["text"]["content"] == catalog.lesson_for(KEY)[catalog.SUPPORTING_CASES]


@pytest.mark.parametrize("transition", ["extend", "replace", "alter-old-pin", "two-new", "migrate"])
def test_real_git_enrollment_transition(monkeypatch, repo, provider, transition):
    root, _, _ = repo
    path = Path(auto.MANIFEST)
    old = catalog.REQUEST_ID
    before = manifest(old)
    after = manifest(old, KEY)
    if transition == "replace":
        after = manifest(KEY)
    elif transition == "alter-old-pin":
        changed = json.loads(after)
        changed["entry_sha256"][old] = "2" * 64
        after = json.dumps(changed).encode()
    elif transition == "two-new":
        after = manifest(old, KEY, catalog.CONTINUATION_CONSUMER_REQUEST_ID)
    elif transition == "migrate":
        before = json.dumps({"version": 1, "request_ids": [old]}).encode()
        after = manifest(old)

    commits = []
    for title, body in [("Existing enrollment", before), ("Candidate transition", after)]:
        path.write_bytes(body)
        git("add", str(path))
        git("commit", "-qm", title)
        commits.append(git("rev-parse", "HEAD"))

    new_repo = root, *commits
    code, receipt, creates, refs, events = check_trace(
        new_repo, transition, boundary.invoke(monkeypatch, new_repo, None, phase="admit"))
    assert (creates, refs, events) == (0, 0, [])
    assert (code, receipt["status"]) == ((0, "admitted") if transition == "extend" else (1, "blocked"))


def test_recovery_after_final_receipt_write_failure(monkeypatch, repo, provider):
    import os
    replace = os.replace
    calls = 0

    def fail_final(source, target):
        nonlocal calls
        if Path(target).name == "receipt.json":
            calls += 1
            if calls == 2:
                raise OSError("synthetic receipt storage failure")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail_final)
    code, receipt, creates, refs, events = check_trace(
        repo, "receipt-replace-failed", boundary.invoke(monkeypatch, repo, None))
    assert (code, receipt["status"], creates, refs) == (1, "uncertain", 1, 1)
    assert events.count("get") == 2
    retry = check_trace(repo, "receipt-replace-recovery", boundary.invoke(
        monkeypatch, repo, "recovery", suffix="-recovery"))
    assert (retry[0], retry[1]["reason_code"], retry[2], retry[3]) == (
        1, "create-reservation-already-exists", 1, 1)
    assert "post" not in retry[4]


def test_abort_before_write_if_provisional_receipt_cannot_be_saved(monkeypatch, repo, provider):
    save = auto._save_receipt
    main = auto.main
    codes = []

    def capture_exit(argv):
        code = main(argv)
        codes.append(code)
        return code

    def unavailable(path, payload):
        if payload["status"] == "uncertain":
            return False
        return save(path, payload)

    monkeypatch.setattr(auto, "_save_receipt", unavailable)
    monkeypatch.setattr(auto, "main", capture_exit)
    root, _, _ = repo
    # Existing invoke tries to read the absent result; a true pre-effect failure
    # must leave neither a file nor any durable provider operation to claim.
    with pytest.raises(FileNotFoundError, match="receipt.json"):
        boundary.invoke(monkeypatch, repo, None)
    with sqlite3.connect(root / "provider-refs.sqlite") as db:
        refs = db.execute("SELECT COUNT(*) FROM refs").fetchone()[0]
        creates = db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    emit(case="provisional-receipt-unavailable", durable_claims=refs, total_creates=creates,
         receipt=None, exit_codes=codes)
    assert (codes, refs, creates) == ([1], 0, 0)
