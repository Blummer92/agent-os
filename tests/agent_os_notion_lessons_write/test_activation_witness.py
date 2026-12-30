"""The owner ticks one box by hand; this proves which exact lesson that activated.

The page is the one the real staged publication route writes to an in-memory
Notion. No credential, network or activation write is involved.
"""
from copy import deepcopy
import dataclasses
import json

import pytest

from scripts.agent_os_notion_lessons_write import activation_witness as witness
from scripts.agent_os_notion_lessons_write import auto_publish as auto
from scripts.agent_os_notion_lessons_write.admission import notion_id
from tests.agent_os_notion_lessons_write.test_auto_publish import DraftClient, POLICY
from tests.agent_os_notion_lessons_write.test_learning_connection import (
    EVENT, HEAD, approved_draft, qualification, stage,
)

ACTIVE = "2026-12-28T09:00:00.000Z"
NOW = "2026-12-28T09:05:00+00:00"


class Published:
    """One lesson published dormant, then activated by hand in Notion."""

    def __init__(self):
        self.notion, self.receipts, self.staged = DraftClient(), {}, stage()
        self.qualification = qualification()
        draft, digest = approved_draft()
        assert auto.publish_staged_novel_create(
            EVENT, lambda _key: deepcopy(self.staged), request_id=auto.enrollment_request_id(EVENT),
            expected_digest=digest, verified_draft=draft, head=HEAD, source_id=self.notion.source_id,
            policy=POLICY, client=self.notion, current_main=lambda: HEAD, main_is_protected=lambda: True,
            grant_is_current=lambda *_: True, reader_factory=lambda _key: deepcopy(self.notion),
            record_verified=lambda key, receipt: not self.receipts.update({key: receipt}),
        ) == "learning-publication-verified"
        self.receipt, self.page = self.receipts[EVENT], self.notion.page
        self.page.update(last_edited_time=ACTIVE, in_trash=False)
        self.properties = self.page["properties"]
        self.properties["Surface Before Work?"]["checkbox"] = True
        self.notion.calls.clear()

    def check(self):
        return witness.witness_manual_activation(
            EVENT, read_receipt=self.receipts.get, read_staged=lambda _key: deepcopy(self.staged),
            read_qualification=lambda _key: self.qualification,
            reader_factory=lambda _request: self.notion, now=lambda: NOW)


@pytest.fixture
def published():
    return Published()


def test_a_manual_activation_is_bound_to_its_publication(published):
    from agent_os_execution_service.lesson_activation_barrier import WITNESS_KEYS, lesson_content_sha256

    dormant = published.receipt["revision"]
    record = published.check()
    assert record == {
        "event_key": EVENT, "source_id": published.receipt["source_id"], "page_id": published.receipt["page_id"],
        "lesson_id": published.receipt["lesson_id"], "content_digest": published.receipt["content_digest"],
        "dormant_revision": dormant, "active_revision": ACTIVE,
        "content_sha256": lesson_content_sha256(published.page), "observed_at": NOW}
    assert set(record) == WITNESS_KEYS and dormant < ACTIVE


def test_the_witness_only_reads(published):
    published.check()
    assert set(published.notion.calls) == {"binding", "get"}


def _review(p, **changes):
    p.qualification = dataclasses.replace(p.qualification, **changes)


def _rewrite(name):
    def change(p):
        p.properties[name]["rich_text"][0].update(text={"content": "Changed"}, plain_text="Changed")
    return change


@pytest.mark.parametrize("change, reason", [
    (lambda p: p.properties["Surface Before Work?"].update(checkbox=False), "activation-state-invalid"),
    (lambda p: p.properties["Status"]["select"].update(name="Applied"), "activation-state-invalid"),
    (lambda p: p.page.update(in_trash=True), "activation-page-not-current"),
    (lambda p: p.page.pop("in_trash"), "activation-page-not-current"),
    (lambda p: p.page.update(archived=True), "activation-page-not-current"),
    (_rewrite("Guardrail"), "activation-content-changed"),
    (_rewrite("Supporting Cases"), "activation-content-changed"),
    (lambda p: p.page.update(last_edited_time=p.receipt["revision"]), "activation-lineage-invalid"),
    (lambda p: p.page.update(last_edited_time="2020-01-01T00:00:00.000Z"), "activation-lineage-invalid"),
    (lambda p: p.properties["Lesson ID"]["unique_id"].update(number=999), "activation-lineage-invalid"),
    (lambda p: p.page.update(id="f" * 32), "activation-page-not-current"),
    (lambda p: setattr(p.notion, "source", "f" * 32), "activation-source-mismatch"),
    (lambda p: p.receipts.clear(), "activation-receipt-missing"),
    (lambda p: p.receipt.update(content_digest="0" * 64), "activation-review-mismatch"),
    (lambda p: p.receipt.update(request_id="another"), "activation-review-mismatch"),
    (lambda p: setattr(p, "qualification", None), "activation-review-mismatch"),
    (lambda p: setattr(p, "qualification", qualification("ckr6-learning-v1:" + "e" * 64)),
     "activation-review-mismatch"),
    (lambda p: _review(p, proposal_digest="0" * 64), "activation-review-mismatch"),
    (lambda p: _review(p, source_id=notion_id("f" * 32)), "activation-review-mismatch"),
], ids=["still-off", "status", "trashed", "trash-unknown", "archived", "guardrail", "cases", "same-revision",
        "older-revision", "other-lesson", "other-page", "other-source", "no-receipt", "other-digest",
        "other-request", "no-review", "other-review", "other-proposal", "review-of-other-source"])
def test_anything_but_the_reviewed_lesson_is_refused(published, change, reason):
    change(published)
    with pytest.raises(witness.ActivationNotWitnessed, match="^" + reason + "$"):
        published.check()


def test_the_active_page_must_still_pass_the_positive_and_hard_negative_checks(published):
    published.qualification = dataclasses.replace(
        published.qualification, positive_requests=published.qualification.hard_negative_requests,
        hard_negative_requests=published.qualification.positive_requests)
    with pytest.raises(witness.ActivationNotWitnessed, match="^activation-relevance-unverified$"):
        published.check()


def test_a_provider_failure_never_yields_a_witness_or_its_text(published):
    published.notion.get_page = lambda _page: (_ for _ in ()).throw(TimeoutError("private provider text"))
    with pytest.raises(witness.ActivationNotWitnessed, match="^activation-read-unavailable$"):
        published.check()


def test_the_command_prints_one_record_or_one_reason(published, monkeypatch, capsys):
    monkeypatch.setattr(witness, "_installed", lambda: dict(
        read_receipt=published.receipts.get, read_staged=lambda _key: deepcopy(published.staged),
        read_qualification=lambda _key: published.qualification,
        reader_factory=lambda _request: published.notion))
    assert witness.main([EVENT]) == 0
    assert json.loads(capsys.readouterr().out)["active_revision"] == ACTIVE
    published.receipts.clear()
    assert witness.main([EVENT]) == 1
    assert json.loads(capsys.readouterr().out) == {"refused": "activation-receipt-missing"}
    assert witness.main(["not-an-event"]) == 1 and witness.main([]) == 1


def test_an_uninstalled_host_refuses(monkeypatch, capsys):
    for name in ("AGENT_OS_LEARNING_READBACK_TOKEN", "AGENT_OS_LEARNING_RECEIPTS_DIR",
                 "AGENT_OS_LEARNING_JOURNAL_SOCKET", "AGENT_OS_LEARNING_JOURNAL_UID"):
        monkeypatch.delenv(name, raising=False)
    assert witness.main([EVENT]) == 1
    assert json.loads(capsys.readouterr().out) == {"refused": "activation-host-not-installed"}


def test_the_installed_command_uses_the_publishers_own_readers(published, monkeypatch, tmp_path, capsys):
    """Only the two seams that need another Linux user or the network are replaced."""
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
    from scripts.agent_os_notion_lessons_write import learning_journal_ipc, live, publisher_service
    from scripts.agent_os_notion_lessons_write.protected_publisher import _receipt_writer

    folder = tmp_path / "receipts"
    folder.mkdir(mode=0o700)
    _receipt_writer(FileTaskRequestJournal(str(folder), task_id="learning-receipts"))(EVENT, published.receipt)
    providers = tmp_path / "providers.py"
    providers.write_text("from tests.agent_os_notion_lessons_write.test_learning_connection import qualification\n"
                         "def load_publication_ports():\n"
                         "    return {'read_novel_qualification': lambda key: qualification(key)}\n")
    providers.chmod(0o600)
    monkeypatch.setattr(publisher_service, "PROVIDERS_FILE", providers)
    monkeypatch.setattr(learning_journal_ipc, "JournalReader", lambda path, *, journal_uid: type(
        "Journal", (), {"read_staged_learning": staticmethod(lambda _key: deepcopy(published.staged))}))
    monkeypatch.setattr(live, "LessonsReadback", lambda source, *, adapter_factory: published.notion)
    for name, value in {"READBACK_TOKEN": "read-only", "RECEIPTS_DIR": str(folder),
                        "JOURNAL_SOCKET": "/run/journal", "JOURNAL_UID": "1234"}.items():
        monkeypatch.setenv("AGENT_OS_LEARNING_" + name, value)
    monkeypatch.setenv("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", published.receipt["source_id"])
    assert witness.main([EVENT]) == 0
    assert json.loads(capsys.readouterr().out)["page_id"] == published.receipt["page_id"]
