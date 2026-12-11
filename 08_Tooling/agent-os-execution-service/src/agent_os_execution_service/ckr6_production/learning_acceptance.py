"""Independent, write-free acceptance proof for publication and future reuse.

This evaluator only consumes protected *readback* ports. A missing receipt,
stale Notion revision, unrelated future task, or absent launch binding is a
BLOCK, not inferred proof. It neither publishes nor activates a lesson.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import re
from typing import Any

from ..ckr_guidance_delivery import guidance_identity_sha256, selection_from_verified_result, DeliveryRefused
from ..lesson_reader_composition import validate_selected_lesson_rows, LessonReadUnavailableError
from ..issue_start_lesson_preflight import guidance_digest

_HEX = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class ReuseAcceptance:
    status: str
    reason_code: str
    lesson_id: str | None = None


def verify_published_lesson_reuse(
    *,
    event_key: str,
    read_private_publication_receipt: Callable[[str], object],
    read_canonical_lesson: Callable[[str], object],
    read_verified_future_ckr6: Callable[[], object],
    read_future_scheduler_output: Callable[[], object],
) -> ReuseAcceptance:
    """Require independent publisher, Notion, CKR6 and Scheduler observations.

    Ports must be installed by the protected acceptance host and be isolated
    from the coding worker and from any untrusted PR checkout. This function
    tests consistency of their observations, not the identity of the port owner.
    """
    blocked = lambda code: ReuseAcceptance("blocked", code)
    if (type(event_key) is not str or not event_key
            or not all(callable(port) for port in (
                read_private_publication_receipt, read_canonical_lesson,
                read_verified_future_ckr6, read_future_scheduler_output))):
        return blocked("acceptance-ports-unbound")
    try:
        receipt = read_private_publication_receipt(event_key)
        if (type(receipt) is not dict
                or type(receipt.get("lesson_id")) is not str
                or type(receipt.get("page_id")) is not str
                or not receipt["page_id"]
                or type(receipt.get("revision")) is not str
                or type(receipt.get("content_digest")) is not str
                or _HEX.fullmatch(receipt["content_digest"]) is None):
            return blocked("publisher-receipt-unverified")
        lesson_id = receipt["lesson_id"]
        rows = read_canonical_lesson(lesson_id)
        lesson = validate_selected_lesson_rows(lesson_id, rows)
        if (lesson is None or lesson.source_revision != receipt["revision"]
                or not lesson.canonical_github_refs
                or len(rows) != 1 or rows[0].get("id") != receipt["page_id"]):
            return blocked("notion-current-lesson-unverified")
        # The next task's result must have been authenticated by the separate
        # CKR6 reader before this boundary is called. Never accept candidate
        # lesson IDs from its caller as a substitute for that source.
        future = read_verified_future_ckr6()
        if (not isinstance(future, Mapping) or future.get("status") != "sufficient"
                or type(future.get("selected_lessons")) is not list):
            return blocked("future-ckr6-unverified")
        selection = selection_from_verified_result(future)
        matches = [row for row in selection if row.lesson_id == lesson_id]
        if (len(matches) != 1
                or matches[0].source_revision != receipt["revision"]
                or matches[0].guidance_sha256 != guidance_digest(
                    lesson.lesson_id, lesson.source_revision,
                    lesson.what_to_do_next_time, lesson.guardrail,
                )):
            return blocked("future-lesson-not-selected")
        output = read_future_scheduler_output()
        if not isinstance(output, Mapping):
            return blocked("future-launch-unverified")
        guidance = output.get("guidance_delivery")
        selected_identity = guidance_identity_sha256([
            (row.lesson_id, row.source_revision, row.guidance_sha256)
            for row in selection
        ])
        if (not isinstance(guidance, Mapping)
                or guidance.get("classification") != "launch-bound-provider-receipt-unverified"
                or guidance.get("guidance_identity_sha256") != selected_identity
                or type(guidance.get("launch_context_sha256")) is not str
                or _HEX.fullmatch(guidance["launch_context_sha256"]) is None):
            return blocked("future-launch-unverified")
        return ReuseAcceptance("verified-launch-bound", "provider-receipt-and-application-unverified", lesson_id)
    except (Exception,):
        return blocked("acceptance-readback-unavailable")


__all__ = ["ReuseAcceptance", "verify_published_lesson_reuse"]
