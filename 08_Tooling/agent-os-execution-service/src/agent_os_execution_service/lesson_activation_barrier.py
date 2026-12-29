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
from .owner_file_inputs import require_absolute_path, unique_json_object

SCHEMA = "agent-os/lesson-activations/v1"
# Exactly what ``agent_os_notion_lessons_write.activation_witness`` prints.
WITNESS_KEYS = frozenset({"event_key", "source_id", "page_id", "lesson_id", "content_digest", "dormant_revision",
                          "active_revision", "content_sha256", "observed_at"})
_MAX_BYTES = 1024 * 1024
_NOTION_ID = re.compile(r"[0-9a-f]{32}")
_EVENT_KEY = re.compile(r"ckr6-learning-v1:[0-9a-f]{64}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_LESSON_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}-[1-9][0-9]{0,8}")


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


def _records(path: str) -> tuple[str, datetime, dict[str, dict[str, str]]]:
    from .ckr6_actions_protected_host import require_owner_service_file

    try:
        require_absolute_path(path)
        require_owner_service_file(Path(path))
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        record = json.loads(raw, object_pairs_hook=unique_json_object) if len(raw) <= _MAX_BYTES else None
        if (type(record) is not dict or record.get("schema") != SCHEMA or type(record.get("active")) is not list
                or set(record) != {"schema", "publisher_user_id", "managed_since", "active"}):
            raise ValueError("records-invalid")
        active = {}
        for item in record["active"]:
            if type(item) is not dict or set(item) != WITNESS_KEYS or any(type(v) is not str for v in item.values()):
                raise ValueError("witness-invalid")
            # Parity with acceptance: a witness it would reject must not
            # surface a lesson here either. Malformed fields block every
            # read, as an incomplete witness already does; a well-formed
            # witness that does not match this row only holds that lesson
            # (see _witnessed).
            _notion_id(item["source_id"])
            for name in ("dormant_revision", "active_revision", "observed_at"):
                _time(item[name])
            if (_EVENT_KEY.fullmatch(item["event_key"]) is None
                    or _HEX64.fullmatch(item["content_digest"]) is None
                    or _HEX64.fullmatch(item["content_sha256"]) is None
                    or _LESSON_ID.fullmatch(item["lesson_id"]) is None):
                raise ValueError("witness-invalid")
            if active.setdefault(_notion_id(item["page_id"]), item) is not item:
                raise ValueError("witness-duplicated")
        return _notion_id(record["publisher_user_id"]), _time(record["managed_since"]), active
    except Exception:
        raise ActivationRecordsUnavailable("lesson-activation-records-unavailable") from None


def _managed(row: Mapping[str, Any], publisher: str) -> bool:
    """A row whose origin cannot be read is treated as the publisher's.

    ``managed_since`` stays in the records schema as owner configuration, but
    it is not proof: a publisher-created row needs its witness however old
    it is, or a mis-set date silently exempts unwitnessed lessons.
    """
    try:
        return _notion_id(row["created_by"]["id"]) == publisher
    except (KeyError, TypeError, ValueError):
        return True


def _witnessed(row: Mapping[str, Any], active: Mapping[str, Mapping[str, str]]) -> bool:
    try:
        found = active[_notion_id(row["id"])]
        return (found["active_revision"] == row["last_edited_time"]
                and _time(found["dormant_revision"]) < _time(found["active_revision"])
                <= _time(found["observed_at"])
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
    publisher, _since, active = _records(path)
    rows = output.get("results") if isinstance(output, Mapping) else None
    if type(rows) is not list:
        # Configured but unreadable output fails closed, never passes through.
        raise ActivationRecordsUnavailable("lesson-read-output-invalid")
    return {**output, "results": [
        _held(row) if isinstance(row, Mapping) and _managed(row, publisher) and not _witnessed(row, active)
        else row for row in rows]}


__all__ = ["ACTIVATIONS_ENV", "ActivationRecordsUnavailable", "SCHEMA", "WITNESS_KEYS",
           "hold_unwitnessed_lessons", "lesson_content_sha256"]
