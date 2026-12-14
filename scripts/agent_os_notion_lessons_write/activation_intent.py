"""Content-bound handoff from a verified dormant create; not write authority."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re

from .admission import notion_id
from .catalog import LESSON_ID

_SHA256 = re.compile(r"[0-9a-f]{64}")
_REVISION = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_OPERATION = "enable-surface-before-work-on-new-v1"


@dataclass(frozen=True, slots=True)
class ActivationIntent:
    """Private handoff; never put page IDs or activation intent in public logs."""

    request_id: str
    reviewed_digest: str
    source_id: str
    page_id: str
    lesson_id: str
    revision: str

    @property
    def binding(self) -> str:
        fields = (_OPERATION, self.request_id, self.reviewed_digest, self.source_id,
                  self.page_id, self.lesson_id, self.revision)
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def prepare_activation_intent(
    *, request_id: str, reviewed_digest: str, source_id: str, receipt: Mapping,
    verification: Mapping,
) -> ActivationIntent | None:
    """Only used inside the trusted publisher after independent dormant readback.

    These inputs are in-process results, not externally supplied proofs. Neither
    a prepared intent nor equality with its binding authorizes a write.
    """
    if (
        type(request_id) is not str or not 0 < len(request_id) <= 128
        or type(reviewed_digest) is not str or _SHA256.fullmatch(reviewed_digest) is None
        or receipt.get("request_id") != request_id
        or receipt.get("status") != "persisted" or receipt.get("readback_verified") is not True
        or type(receipt.get("write_attempts")) is not int or receipt["write_attempts"] != 1
        or verification.get("status") != "verified-current-state"
        or verification.get("independent_readback_verified") is not True
        or verification.get("persisted_state_verified") is not True
        or verification.get("activation_authorized") is not False
    ):
        return None
    lesson_id, revision = receipt.get("lesson_id"), receipt.get("revision")
    if (type(lesson_id) is not str or LESSON_ID.fullmatch(lesson_id) is None
            or type(revision) is not str or _REVISION.fullmatch(revision) is None):
        return None
    try:
        datetime.fromisoformat(revision)
        source, page = notion_id(source_id), notion_id(receipt.get("page_id"))
        if verification.get("dormant_binding") != (request_id, source, page, lesson_id, revision):
            return None
        return ActivationIntent(request_id, reviewed_digest, source, page, lesson_id, revision)
    except (TypeError, ValueError):
        return None
