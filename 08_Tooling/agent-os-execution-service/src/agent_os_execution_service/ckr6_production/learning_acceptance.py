"""Independent read-only proof of an exact published lesson's later launch reuse.

Never claim a new task, write, provider receipt or application from matching
unbound identities. The owner activates a page by hand, which gives it a new
revision; only the exact activation witness links that revision to the dormant
publication. All ports are installed by the separate protected
acceptance host and must be backed by independent durable readbacks.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import re

from ..ckr_guidance_delivery import guidance_identity_sha256, selection_from_verified_result
from ..lesson_reader_composition import LessonReadUnavailableError, validate_selected_lesson_rows
from ..issue_start_lesson_preflight import guidance_digest
from ..lesson_activation_barrier import WITNESS_KEYS, lesson_content_sha256

_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_EVENT = re.compile(r"ckr6-learning-v1:[a-f0-9]{64}\Z")


@dataclass(frozen=True, slots=True)
class ReuseAcceptance:
    status: str
    reason_code: str
    lesson_id: str | None = None


def _timestamp(value: object) -> datetime | None:
    if type(value) is not str:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _publication_matches(event_key: str, receipt: dict, observation: object) -> bool:
    from scripts.agent_os_notion_lessons_write.auto_publish import enrollment_request_id
    if (not isinstance(observation, Mapping)
            or observation.get("event_key") != event_key
            or observation.get("page_id") != receipt.get("page_id")
            or observation.get("lesson_id") != receipt.get("lesson_id")
            or observation.get("request_id") != receipt.get("request_id")
            or observation.get("runtime_head") != receipt.get("runtime_head")
            or observation.get("content_digest") != receipt.get("content_digest")
            or observation.get("source_id") != receipt.get("source_id")
            or observation.get("publication_disposition") != receipt.get("publication_disposition")
            or _timestamp(observation.get("observed_at")) is None):
        return False
    # A reviewed-manifest request may not use enrollment_request_id; in
    # either route, the private journal pins exact request ID.
    return (type(receipt.get("request_id")) is str and bool(receipt["request_id"])
            and type(receipt.get("source_id")) is str and bool(receipt["source_id"])
            and receipt.get("publication_disposition") in {
                "observed-persisted", "reconciled-existing",
            })


def _publication_content_matches(receipt: dict, row: Mapping, draft: object) -> bool:
    """Re-derive the exact writer's digest from independently read Notion fields."""
    from scripts.agent_os_notion_lessons_write.catalog import validate_entry
    from scripts.agent_os_notion_lessons_write.auto_publish import reviewed_entry_digest
    from scripts.agent_os_notion_lessons_write.writer import _values, _page
    from scripts.agent_os_notion_lessons_write.admission import notion_id

    if (type(draft) is not dict or set(draft) != {"target_lesson_id", "properties"}
            or draft["target_lesson_id"] is not None):
        return False
    reviewed = validate_entry(draft)
    fields = dict(reviewed["properties"])
    if _values(row, tuple(fields)) != fields:
        return False
    _page(row, notion_id(receipt["source_id"]), receipt["page_id"])
    return reviewed_entry_digest(reviewed) == receipt["content_digest"]


def _activation_matches(event_key: str, receipt: Mapping, activation: object, row: Mapping, lesson: object) -> bool:
    """The live page is exactly what this publication became when it was activated."""
    if type(activation) is not dict or set(activation) != WITNESS_KEYS:
        return False
    dormant, active = _timestamp(receipt["revision"]), _timestamp(activation["active_revision"])
    observed = _timestamp(activation["observed_at"])
    return (activation["event_key"] == event_key
            and all(activation[name] == receipt[name]
                    for name in ("source_id", "page_id", "lesson_id", "content_digest"))
            and activation["dormant_revision"] == receipt["revision"]
            and activation["active_revision"] == lesson.source_revision
            and dormant is not None and active is not None and dormant < active
            # A witness observed before the activation it claims to witness
            # is backdated and must not open the future-task window early.
            and observed is not None and active <= observed
            and lesson.surface_before_work is True
            and activation["content_sha256"] == lesson_content_sha256(row))


def _future_execution_matches(future: object, decision: Mapping, output: Mapping,
                              publication_observed: datetime) -> bool:
    if not isinstance(future, Mapping):
        return False
    keys = ("task_id", "repository", "pr_number", "head_sha",
            "issue_number", "approval_id", "workflow_id",
            "claim_id", "started_at")
    if (not all(key in future for key in keys)
            or any(type(future[k]) is not str or not future[k] for k in
                   ("task_id", "repository", "head_sha", "approval_id",
                    "workflow_id", "claim_id"))
            or _SHA.fullmatch(future["head_sha"]) is None
            or type(future["pr_number"]) is not int or future["pr_number"] < 1
            or type(future["issue_number"]) is not int or future["issue_number"] < 1
            or future.get("authorization_current") is not True
            or future.get("claim_verified") is not True):
        return False
    start = _timestamp(future["started_at"])
    if start is None or start <= publication_observed:
        return False
    for record in (decision, output):
        if any(record.get(k) != future[k] for k in keys
               if k != "started_at"):
            return False
    return (decision.get("decision_verified") is True
            and output.get("claim_verified") is True
            and output.get("authorization_current") is True)


def verify_published_lesson_reuse(
    *,
    event_key: str,
    read_private_publication_receipt: Callable[[str], object],
    read_publication_observation: Callable[[str], object],
    read_reviewed_publication_entry: Callable[[str], object],
    read_canonical_lesson: Callable[[str], object],
    read_verified_future_ckr6: Callable[[], object],
    read_future_scheduler_output: Callable[[], object],
    read_future_execution: Callable[[], object],
    read_activation_witness: Callable[[str], object] | None = None,
) -> ReuseAcceptance:
    blocked = lambda code: ReuseAcceptance("blocked", code)
    if (type(event_key) is not str or _EVENT.fullmatch(event_key) is None
            or not all(callable(p) for p in (
                read_private_publication_receipt, read_publication_observation,
                read_reviewed_publication_entry, read_canonical_lesson,
                read_verified_future_ckr6, read_future_scheduler_output,
                read_future_execution, *(() if read_activation_witness is None else (read_activation_witness,)),
            ))):
        return blocked("acceptance-ports-unbound")
    try:
        receipt = read_private_publication_receipt(event_key)
        if (type(receipt) is not dict
                or type(receipt.get("lesson_id")) is not str
                or type(receipt.get("page_id")) is not str or not receipt["page_id"]
                or type(receipt.get("revision")) is not str
                or type(receipt.get("content_digest")) is not str
                or _HEX.fullmatch(receipt["content_digest"]) is None
                or type(receipt.get("runtime_head")) is not str
                or _SHA.fullmatch(receipt["runtime_head"]) is None):
            return blocked("publisher-receipt-unverified")
        observation = read_publication_observation(event_key)
        if not _publication_matches(event_key, receipt, observation):
            return blocked("publisher-provenance-unverified")
        lesson_id = receipt["lesson_id"]
        rows = read_canonical_lesson(lesson_id)
        try:
            lesson = validate_selected_lesson_rows(lesson_id, rows)
        except LessonReadUnavailableError as exc:
            # Nonunique/invalid canonical evidence is unverified, not a
            # transient readback failure; transient reader codes (raised by
            # the port above, e.g. notion-timeout) stay unavailable.
            if str(exc).startswith("selected-lesson-"):
                return blocked("notion-current-lesson-unverified")
            raise
        if (lesson is None
                or read_activation_witness is None and lesson.source_revision != receipt["revision"]
                or not lesson.canonical_github_refs
                or len(rows) != 1 or rows[0].get("id") != receipt["page_id"]):
            return blocked("notion-current-lesson-unverified")
        activation = None
        usable_since = _timestamp(observation["observed_at"])
        if read_activation_witness is not None:
            activation = read_activation_witness(event_key)
            if not _activation_matches(event_key, receipt, activation, rows[0], lesson):
                return blocked("activation-witness-unverified")
            usable_since = max(usable_since, _timestamp(activation["observed_at"]))
        reviewed = read_reviewed_publication_entry(receipt["request_id"])
        if not _publication_content_matches(receipt, rows[0], reviewed):
            return blocked("publication-content-digest-unverified")
        decision = read_verified_future_ckr6()
        if (not isinstance(decision, Mapping) or decision.get("status") != "sufficient"
                or type(decision.get("selected_lessons")) is not list):
            return blocked("future-ckr6-unverified")
        selection = selection_from_verified_result(decision)
        matches = [row for row in selection if row.lesson_id == lesson_id]
        if (len(matches) != 1
                or matches[0].source_revision != lesson.source_revision
                or matches[0].guidance_sha256 != guidance_digest(
                    lesson.lesson_id, lesson.source_revision,
                    lesson.what_to_do_next_time, lesson.guardrail,
                )):
            return blocked("future-lesson-not-selected")
        output = read_future_scheduler_output()
        task = read_future_execution()
        if (not isinstance(output, Mapping)
                or not _future_execution_matches(task, decision, output, usable_since)):
            return blocked("future-task-identity-unverified")
        if (task["repository"] != "Blummer92/agent-os"
                or task.get("source_event_key") == event_key
                or task.get("source_assignment_id") == task["task_id"]):
            return blocked("future-task-identity-unverified")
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
        # Repeat every independent read so a moving receipt/head, a revoked
        # canonical lesson, or a changed reviewed entry/decision/output
        # mid-verification cannot be accepted.
        if (read_private_publication_receipt(event_key) != receipt
                or read_publication_observation(event_key) != observation
                or read_canonical_lesson(lesson_id) != rows
                or read_reviewed_publication_entry(receipt["request_id"]) != reviewed
                or read_verified_future_ckr6() != decision
                or read_future_scheduler_output() != output
                or read_future_execution() != task
                or read_activation_witness is not None and read_activation_witness(event_key) != activation):
            return blocked("acceptance-evidence-changed")
        return ReuseAcceptance(
            "verified-launch-bound", "provider-receipt-and-application-unverified", lesson_id,
        )
    except Exception:
        return blocked("acceptance-readback-unavailable")


__all__ = ["ReuseAcceptance", "verify_published_lesson_reuse"]
