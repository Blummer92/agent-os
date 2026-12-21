"""Decode one bounded Notion response without granting I/O or write authority."""
from __future__ import annotations

import json
from typing import BinaryIO


class NotionResponseError(ValueError):
    """A finite response-validation failure; never includes provider content."""


def read_notion_json_object(response: BinaryIO, *, max_bytes: int) -> dict:
    """Read at most max_bytes + 1 and accept only a complete JSON object.

    The caller owns the response lifetime, request, destination, and policy.
    Do not catch transport timeouts here: readers and writers classify those
    differently.
    """
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("invalid-response-budget")
    raw = response.read(max_bytes + 1)
    if not isinstance(raw, bytes):
        raise NotionResponseError("invalid-json")
    if len(raw) > max_bytes:
        raise NotionResponseError("body-limit-exceeded")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise NotionResponseError("invalid-json") from None
    if type(value) is not dict:
        raise NotionResponseError("non-object-json")
    return value
