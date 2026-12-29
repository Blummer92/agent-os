"""Hold a published lesson as dormant until its exact activation is witnessed.

The owner ticks ``Surface Before Work?`` by hand, and Notion's page update has
no revision precondition. So a ticked box alone proves nothing about the text
behind it. One owner-installed file names the publisher's Notion identity and
each independently verified activation. It grants no write, and it is read
again on every query, so removing an entry withdraws that lesson at once.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from agent_memory_context_manager.lesson_activation_bridge import normalize_lesson_row
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence

from .lesson_reader_composition import LESSON_ACTIVATIONS_ENV as ACTIVATIONS_ENV

SCHEMA = "agent-os/lesson-activations/v1"
# Exactly what ``agent_os_notion_lessons_write.activation_witness`` prints.
WITNESS_KEYS = frozenset({"event_key", "source_id", "page_id", "lesson_id", "content_digest", "dormant_revision",
                          "active_revision", "content_sha256", "observed_at"})
_MAX_BYTES = 1024 * 1024
_NOTION_ID = re.compile(r"[0-9a-f]{32}")


class ActivationRecordsUnavailable(RuntimeError):
    """The configured owner records cannot be trusted, so no lesson can be."""


def _notion_id(value: object) -> str:
    text = value.replace("-", "").lower() if type(value) is str else ""
    if _NOTION_ID.fullmatch(text) is None:
        raise ValueError("notion-id-invalid")
    return text


def _time(value: object) -> datetime:
    parsed = datetime.fromisoformat(value) if type(value) is str else None
    if parsed is None or parsed.tzinfo is None:
        raise ValueError("timestamp-invalid")
    return parsed


def lesson_content_sha256(row: Mapping[str, Any]) -> str:
    """Digest of everything a lesson reader uses from this row, its revision included.

    Notion rounds edit times to the minute, so an equal revision alone does
    not prove equal text.
    """
    lesson = normalize_lesson_row(row)
    if not isinstance(lesson, LessonRecordEvidence):
        raise ValueError("lesson-row-unusable")
    return hashlib.sha256(json.dumps(asdict(lesson), sort_keys=True, default=str).encode()).hexdigest()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate-field")
    return dict(pairs)


def _records(path: str) -> tuple[str, datetime, dict[str, dict[str, str]]]:
    from .ckr6_actions_protected_host import require_owner_service_file

    try:
        if not os.path.isabs(path):
            raise ValueError("path-not-absolute")
        require_owner_service_file(Path(path))
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        record = json.loads(raw, object_pairs_hook=_unique) if len(raw) <= _MAX_BYTES else None
        if (type(record) is not dict or record.get("schema") != SCHEMA or type(record.get("active")) is not list
                or set(record) != {"schema", "publisher_user_id", "managed_since", "active"}):
            raise ValueError("records-invalid")
        active = {}
        for item in record["active"]:
            if type(item) is not dict or set(item) != WITNESS_KEYS or any(type(v) is not str for v in item.values()):
                raise ValueError("witness-invalid")
            if active.setdefault(_notion_id(item["page_id"]), item) is not item:
                raise ValueError("witness-duplicated")
        return _notion_id(record["publisher_user_id"]), _time(record["managed_since"]), active
    except Exception:
        raise ActivationRecordsUnavailable("lesson-activation-records-unavailable") from None


def _managed(row: Mapping[str, Any], publisher: str, since: datetime) -> bool:
    """A row whose origin cannot be read is treated as the publisher's."""
    try:
        return _notion_id(row["created_by"]["id"]) == publisher and _time(row["created_time"]) >= since
    except (KeyError, TypeError, ValueError):
        return True


def _witnessed(row: Mapping[str, Any], active: Mapping[str, Mapping[str, str]]) -> bool:
    try:
        found = active[_notion_id(row["id"])]
        return (found["active_revision"] == row["last_edited_time"]
                and _time(found["dormant_revision"]) < _time(found["active_revision"])
                and found["content_sha256"] == lesson_content_sha256(row)
                and found["lesson_id"] == normalize_lesson_row(row).lesson_id)
    except (KeyError, TypeError, ValueError):
        return False


def _held(row: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = row.get("properties")
    if not isinstance(properties, Mapping):
        return row  # already unusable to every reader
    return {**row, "properties": {**properties, "Surface Before Work?": {"type": "checkbox", "checkbox": False}}}


def hold_unwitnessed_lessons(output: Mapping[str, Any]) -> Mapping[str, Any]:
    """The same read, with every unwitnessed row of the publisher shown as dormant.

    The row stays in the result: duplicate review must still see it.
    """
    path = os.environ.get(ACTIVATIONS_ENV)
    if path is None:
        return output
    publisher, since, active = _records(path)
    rows = output.get("results")
    if type(rows) is not list:
        return output
    return {**output, "results": [
        _held(row) if isinstance(row, Mapping) and _managed(row, publisher, since) and not _witnessed(row, active)
        else row for row in rows]}


__all__ = ["ACTIVATIONS_ENV", "ActivationRecordsUnavailable", "SCHEMA", "WITNESS_KEYS",
           "hold_unwitnessed_lessons", "lesson_content_sha256"]
