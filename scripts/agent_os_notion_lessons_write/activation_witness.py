"""Prove which published lesson an owner's manual activation made active.

The owner ticks ``Surface Before Work?`` in Notion by hand. Run this afterwards
as the protected publisher's user:

    python -m scripts.agent_os_notion_lessons_write.activation_witness <event key>

It reads the publisher's own receipt, the reviewed lesson and the live page, and
prints one record for the owner-installed activations file. It writes nothing,
grants nothing, and cannot tell who ticked the box.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import os
import sys

from .admission import notion_id
from .writer import _lesson_id, _page, _values


class ActivationNotWitnessed(ValueError):
    """One finite reason; provider text and page contents never leave this module."""


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise ActivationNotWitnessed(reason)


def _reviewed_draft(event_key: str, receipt: Mapping, staged: object, review: object) -> dict:
    """The exact reviewed content, tied to the published receipt by its digest."""
    from .auto_publish import enrollment_request_id, reviewed_entry_digest
    from .catalog import entry_values, validate_entry
    from .learning_connection import VerifiedNovelQualification, staged_create_entry

    entry = staged_create_entry(staged)
    _require(type(review) is VerifiedNovelQualification and review.event_key == event_key
             and review.proposal_digest == reviewed_entry_digest(entry)
             and review.source_id == receipt["source_id"]
             and receipt["request_id"] == enrollment_request_id(event_key), "activation-review-mismatch")
    draft = validate_entry({"target_lesson_id": None, "properties": entry_values(
        {**entry["properties"], **review.independent_metadata})})
    _require(reviewed_entry_digest(draft) == receipt["content_digest"], "activation-review-mismatch")
    return dict(draft["properties"])


def _is_active(page: Mapping) -> bool:
    status, surface = page["properties"]["Status"], page["properties"]["Surface Before Work?"]
    return (status["type"] == "select" and status["select"]["name"] == "New"
            and surface["type"] == "checkbox" and surface["checkbox"] is True)


def _checked(reason: str, check: Callable[[], object]) -> object:
    try:
        return check()
    except ActivationNotWitnessed:
        raise
    except Exception:
        raise ActivationNotWitnessed(reason) from None


def witness_manual_activation(
    event_key: str, *, read_receipt: Callable, read_staged: Callable, read_qualification: Callable,
    reader_factory: Callable, now: Callable[[], str] = lambda: datetime.now(timezone.utc).isoformat(),
) -> dict[str, str]:
    """Bind one dormant publication to its one active revision, or refuse."""
    from agent_os_execution_service.lesson_activation_barrier import lesson_content_sha256
    from .relevance_qualification import qualify_active_novel

    receipt = _checked("activation-receipt-missing", lambda: read_receipt(event_key))
    _require(type(receipt) is dict, "activation-receipt-missing")
    review = _checked("activation-review-mismatch", lambda: read_qualification(event_key))
    draft = _checked("activation-review-mismatch",
                     lambda: _reviewed_draft(event_key, receipt, read_staged(event_key), review))

    def read():
        reader = reader_factory(receipt["request_id"])
        return notion_id(reader.verify_binding()), reader.get_page(notion_id(receipt["page_id"]))

    source, page = _checked("activation-read-unavailable", read)
    _require(source == notion_id(receipt["source_id"]), "activation-source-mismatch")
    _checked("activation-page-not-current", lambda: _page(page, source, receipt["page_id"]))
    _require(page.get("in_trash") is False
             and all(page.get(key, False) is False for key in ("archived", "is_archived")),
             "activation-page-not-current")
    active = page.get("last_edited_time")
    _require(_checked("activation-lineage-invalid", lambda: (
        _lesson_id(page) == receipt["lesson_id"]
        and datetime.fromisoformat(receipt["revision"]) < datetime.fromisoformat(active))),
        "activation-lineage-invalid")
    _require(_checked("activation-state-invalid", lambda: _is_active(page)), "activation-state-invalid")
    _require(_checked("activation-content-changed", lambda: _values(page, tuple(draft)) == draft),
             "activation-content-changed")
    _require(_checked("activation-relevance-unverified", lambda: qualify_active_novel(
        page, review.positive_requests, review.hard_negative_requests)), "activation-relevance-unverified")
    return {
        "event_key": event_key, "source_id": receipt["source_id"], "page_id": receipt["page_id"],
        "lesson_id": receipt["lesson_id"], "content_digest": receipt["content_digest"],
        "dormant_revision": receipt["revision"], "active_revision": active,
        "content_sha256": lesson_content_sha256(page), "observed_at": now(),
    }


def _installed() -> dict[str, Callable]:
    """The protected publisher's own installed readers. No write credential is loaded."""
    from agent_os_execution_service.ckr6_actions_protected_host import load_owner_service_module
    from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
    from agent_os_notion_binding import read_adapter_factory_for_token

    from .learning_journal_ipc import JournalReader
    from .live import LessonsReadback
    from .publisher_service import PROVIDERS_FILE

    token = os.environ["AGENT_OS_LEARNING_READBACK_TOKEN"].strip()
    if not token:
        raise ValueError("activation-reader-unavailable")
    receipts = FileTaskRequestJournal(os.path.abspath(os.environ["AGENT_OS_LEARNING_RECEIPTS_DIR"]),
                                      task_id="learning-receipts")
    journal = JournalReader(os.environ["AGENT_OS_LEARNING_JOURNAL_SOCKET"],
                            journal_uid=int(os.environ["AGENT_OS_LEARNING_JOURNAL_UID"]))
    source_id = os.environ["AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID"]  # re-proved by verify_binding
    factory = read_adapter_factory_for_token(token)
    return dict(
        read_receipt=receipts.read_staged_learning, read_staged=journal.read_staged_learning,
        read_qualification=load_owner_service_module(PROVIDERS_FILE).load_publication_ports()["read_novel_qualification"],
        reader_factory=lambda _request: LessonsReadback(source_id, adapter_factory=factory))


def main(argv: list[str] | None = None) -> int:
    from .learning_connection import _EVENT

    argv = sys.argv[1:] if argv is None else argv
    try:
        _require(len(argv) == 1 and _EVENT.fullmatch(argv[0]), "activation-event-invalid")
        ports = _checked("activation-host-not-installed", _installed)
        result, code = witness_manual_activation(argv[0], **ports), 0
    except ActivationNotWitnessed as refusal:
        result, code = {"refused": str(refusal)}, 1
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
