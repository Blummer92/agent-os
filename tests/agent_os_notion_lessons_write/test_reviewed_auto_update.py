"""Comment-free reviewed updates: real writer, bounded offline transports."""
from copy import deepcopy
import io
import json
import urllib.error

import pytest

from scripts.agent_os_notion_lessons_write import auto_publish as auto
from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
from scripts.agent_os_notion_lessons_write.catalog import LL93_METADATA_REQUEST_ID as KEY, entry_for
from scripts.agent_os_notion_lessons_write.verify_live_write import verify_persisted_write
from tests.agent_os_notion_lessons_write.test_auto_publish import HEAD, BASE, select, manifest
from tests.agent_os_notion_lessons_write.test_writer import Client, SOURCE_ID, REVISION, page

POLICY = SOURCE_ID + ":reviewed-dormant-updates-v1"


def binding(*, revision=REVISION, digest=None):
    return auto.ReviewedUpdate(KEY, revision, digest or auto._entry_sha256(entry_for(KEY)))


def encode(*bindings, creates=()):
    return json.dumps({"version": 2, "request_ids": sorted([*creates, *(b.key for b in bindings)]),
                       "reviewed_updates": {b.key: {"revision": b.revision, "entry_sha256": b.entry_sha256}
                                            for b in bindings}}).encode()


def discover(monkeypatch, manifest_bytes, *, previous=None, enabled=True):
    rows = {BASE: previous if previous is not None else manifest(), HEAD: manifest_bytes}
    monkeypatch.setattr(auto, "_read_manifest", rows.__getitem__)
    event = {"repository": {"id": auto.REPOSITORY_ID, "full_name": auto.REPOSITORY,
                            "default_branch": "main"},
             "before": BASE, "after": HEAD, "ref": auto.MAIN_REF, "forced": False,
             "deleted": False, "created": False}
    env = {"GITHUB_SHA": HEAD, "GITHUB_REPOSITORY": auto.REPOSITORY,
           "GITHUB_EVENT_NAME": "push", "GITHUB_REF": auto.MAIN_REF,
           "GITHUB_REF_PROTECTED": "true", "GITHUB_WORKFLOW_REF": auto.WORKFLOW_REF,
           "AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH": "true",
           auto.UPDATE_OPT_IN: str(enabled).lower()}
    return auto.select_request(event, env, checkout_sha=HEAD, read_manifest=auto._read_manifest,
                               is_ancestor=lambda *_: True)


def test_reviewed_opt_in_and_exact_binding(monkeypatch):
    want = binding()
    assert discover(monkeypatch, encode(want)) == want
    with pytest.raises(WriteBlocked, match="auto-update-disabled"):
        discover(monkeypatch, encode(want), enabled=False)
    with pytest.raises(WriteBlocked, match="auto-update-binding-invalid"):
        discover(monkeypatch, encode(binding(digest="1" * 64)))
    with pytest.raises(WriteBlocked, match="auto-update-binding-invalid"):
        discover(monkeypatch, encode(binding(revision="2026-02-30T00:00:00Z")))
    with pytest.raises(WriteBlocked, match="auto-enrollment-invalid"):
        discover(monkeypatch, encode(binding(revision="2026-12-04T00:00:00Z"),
                                    creates=("another-request",)), previous=encode(want))
    with pytest.raises(WriteBlocked, match="auto-entry-not-create"):
        select(current=(KEY,))


class RefReply(io.BytesIO):
    status = 201


class Claims:
    def __init__(self):
        self.refs = set()
        self.uncertain = False

    def open(self, req, timeout):
        assert req.method == "POST" and timeout == 15
        requested = json.loads(req.data)
        assert requested["ref"].startswith("refs/tags/agent-os-notion-update-once-v1/")
        assert requested["sha"] == HEAD
        ref = requested["ref"]
        if ref in self.refs:
            raise urllib.error.HTTPError(req.full_url, 422, "exists", {}, None)
        self.refs.add(ref)
        if self.uncertain:
            raise TimeoutError("synthetic response lost")
        return RefReply(json.dumps({"ref": ref, "object": {"sha": HEAD}}).encode())


@pytest.fixture
def claims(monkeypatch):
    store = Claims()
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic")
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: store)
    return store


def existing():
    value = page()
    value["properties"]["Status"]["select"] = {"name": "New"}
    return value


def attempt(client, *, permit=POLICY, head=lambda: HEAD, enrollment=None):
    client.source_id = SOURCE_ID
    return auto.publish_reviewed_update(enrollment or binding(), head=HEAD, policy=permit,
                                        client=client, current_main=head)


def test_updates_only_dormant_exact_revision_and_preserves_protected_fields(claims):
    row = existing()
    client = Client(row)
    result = attempt(client)
    assert result["status"] == "persisted" and result["write_attempts"] == 1
    assert result["lesson_id"] == "LL-93"
    assert len(claims.refs) == 1
    for name in ("Status", "Surface Before Work?", "Owner / Agent"):
        assert row["properties"][name] == client.page["properties"][name]
        assert name not in client.sent[0]
    assert verify_persisted_write(result, lambda _: client, expected_request_id=KEY,
                                  require_dormant=True)["status"] == "verified-current-state"
    fresh = Client(client.page)
    assert attempt(fresh)["status"] == "unchanged"
    assert fresh.sent == [] and len(claims.refs) == 1


@pytest.mark.parametrize(("fault", "reason"), [
    ("revision", "stale-revision-refused"),
    ("active", "auto-update-non-dormant"),
    ("identity", "query-identity-mismatch"),
])
def test_stale_active_and_wrong_rows_refuse_before_claim(claims, fault, reason):
    row = existing()
    if fault == "revision":
        row["last_edited_time"] = "2026-12-04T00:00:00Z"
    if fault == "active":
        row["properties"]["Surface Before Work?"]["checkbox"] = True
    if fault == "identity":
        row["properties"]["Lesson ID"]["unique_id"]["number"] += 1
    client = Client(row)
    result = attempt(client)
    assert result["reason_code"] == reason and result["write_attempts"] == 0
    assert client.sent == [] and not claims.refs


def test_source_mismatch_does_not_touch_row(claims):
    client = Client(existing())
    with pytest.raises(WriteBlocked, match="auto-update-destination-unverified"):
        attempt(client, permit="wrong")
    assert not claims.refs and not client.calls


def test_ref_survives_lost_response_and_prevents_retry(claims):
    claims.uncertain = True
    client = Client(existing())
    assert attempt(client)["reason_code"] == "create-reservation-unavailable"
    claims.uncertain = False
    retry = Client(existing())
    assert attempt(retry)["reason_code"] == "create-reservation-already-exists"
    assert retry.sent == client.sent == [] and len(claims.refs) == 1


def test_head_move_or_edit_after_claim_keeps_patch_offline(claims):
    client = Client(existing())
    heads = iter((HEAD, BASE))
    assert attempt(client, head=lambda: next(heads))["reason_code"] == "auto-main-moved"
    assert not client.sent and len(claims.refs) == 1
    claims.refs.clear()  # isolated second scenario, never release a real ref
    client = Client(existing())
    client.stale = True
    assert attempt(client)["reason_code"] == "page-changed-before-write"
    assert not client.sent and len(claims.refs) == 1


def test_readback_must_not_accept_changed_status_or_identity(claims):
    client = Client(existing())
    client.change_protected = True
    result = attempt(client)
    assert result["status"] == "uncertain" and result["reason_code"] == "auto-update-readback-mismatch"
    assert result["write_attempts"] == 1 and len(claims.refs) == 1


@pytest.mark.parametrize("readback_changes", [False, True])
def test_execute_cli_binds_update_to_independent_readback(monkeypatch, claims, tmp_path, readback_changes):
    from types import SimpleNamespace
    from scripts.agent_os_notion_lessons_write import live

    writer_client = Client(existing())
    writer_client.source_id = SOURCE_ID
    reads = []

    def client_factory(request_id):
        assert request_id == KEY
        if not reads:
            reads.append(writer_client)
            return writer_client
        second = Client(deepcopy(writer_client.page))
        if readback_changes:
            second.page["last_edited_time"] = "2026-12-04T00:00:00Z"
        reads.append(second)
        return second

    monkeypatch.setenv("GITHUB_SHA", HEAD)
    monkeypatch.setenv("AGENT_OS_AUTO_UPDATE_SOURCE_POLICY", POLICY)
    monkeypatch.setattr(auto, "_git", lambda *_: SimpleNamespace(returncode=0, stdout=HEAD.encode()))
    monkeypatch.setattr(auto, "select_request", lambda *_, **__: binding())
    monkeypatch.setattr(auto, "_main_sha", lambda: HEAD)
    monkeypatch.setattr(live, "LiveLessonsClient", client_factory)
    event_path = tmp_path / "event.json"
    output = tmp_path / "receipt.json"
    event_path.write_text("{}")
    exit_code = auto.main(["--phase", "execute", "--event", str(event_path), "--receipt", str(output)])
    receipt = json.loads(output.read_text())
    assert len(reads) == 2 and reads[0] is not reads[1]
    assert len(writer_client.sent) == 1 and len(claims.refs) == 1
    assert receipt["write_attempts"] == 1
    if readback_changes:
        assert exit_code == 1 and receipt["status"] == "uncertain"
        assert receipt["reason_code"] == "independent-readback-unconfirmed"
    else:
        assert exit_code == 0 and receipt["status"] == "persisted"
        assert receipt["verification"] == "verified-current-state"
