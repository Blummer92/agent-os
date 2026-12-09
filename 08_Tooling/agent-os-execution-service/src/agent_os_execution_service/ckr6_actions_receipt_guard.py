"""Independently enforce the Actions prewrite CLI's structured receipt contract.

A process returning exit status zero is NOT admission. The trusted workflow
must validate the exact owner selector and the authority-false receipt before
any subsequent step, and must not ingest caller-authored result JSON.
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from pathlib import Path

from .ckr6_actions_prewrite import PrewriteBlocked, _event_identity

_MAX_BYTES = 1024 * 1024
_ADMITTED_KEYS = frozenset({
    "admitted", "write_authorized", "worker_executed", "merge_authorized",
    "reason", "pr_number", "head_sha", "linked_issue_number",
    "request_comment_id", "selector_comment_id",
})


def receipt_is_admitted(receipt: object, event: object) -> bool:
    if type(receipt) is not dict or set(receipt) != _ADMITTED_KEYS:
        return False
    if (receipt.get("admitted") is not True
            or receipt.get("reason") != "prewrite-ckr6-admitted"
            or any(receipt.get(flag) is not False for flag in (
                "write_authorized", "worker_executed", "merge_authorized"))
            or type(receipt.get("request_comment_id")) is not int
            or receipt["request_comment_id"] < 1
            or type(receipt.get("selector_comment_id")) is not int
            or receipt["selector_comment_id"] < 1):
        return False
    try:
        pr, sha, issue = _event_identity(event)
        selector_id = event["comment"]["id"]
    except (PrewriteBlocked, TypeError, KeyError, ValueError):
        return False
    return (
        receipt["pr_number"] == pr
        and receipt["head_sha"] == sha
        and receipt["linked_issue_number"] == issue
        and receipt["selector_comment_id"] == selector_id
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args(argv)
    try:
        event_raw = Path(args.event).read_bytes()
        receipt_raw = Path(args.receipt).read_bytes()
        if not 0 < len(event_raw) <= _MAX_BYTES or not 0 < len(receipt_raw) <= _MAX_BYTES:
            return 1
        event = json.loads(event_raw)
        receipt = json.loads(receipt_raw)
        return 0 if receipt_is_admitted(receipt, event) else 1
    except (OSError, ValueError, TypeError, RecursionError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
