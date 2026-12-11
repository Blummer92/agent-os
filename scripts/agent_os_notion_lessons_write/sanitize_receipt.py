"""Sanitized, non-authorizing diagnostics for one bounded Notion lesson write."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

STATES = frozenset(("blocked", "admitted", "persisted", "unchanged", "uncertain", "conflict", "unverified"))
REASONS = frozenset((
    "admission-failed", "execution-incomplete", "stale-revision-refused",
    "bounded-request-unavailable", "event-unreadable", "explicit-bounded-owner-request",
    "writer-did-not-confirm-persistence", "writer-request-binding-mismatch",
    "independent-verifier-unavailable",
    "exact-canonical-readback-confirmed", "write-or-readback-unconfirmed",
    "page-changed-before-write", "duplicate-changed-before-reuse",
    "identical-canonical-content", "direct-duplicate-reused",
    "possible-semantic-duplicate", "precheck-incomplete",
    "canonical-readback-mismatch", "provider-capability-or-read-unavailable",
    "write-receipt-target-mismatch", "protected-field-present-after-create",
    "canonical-reader-contract-invalid", "non-routine-property-changed",
))

def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if type(value) is dict else {}

def _enum(value: object, allowed: frozenset[str], fallback: str) -> str:
    return value if type(value) is str and value in allowed else fallback

def sanitize(root: Path) -> dict:
    started = (root / "execution-started").exists()
    present = (root / "result.json").is_file()
    result = _read(root / "result.json" if present else root / "admission.json")
    verification = _read(root / "verification.json")
    incomplete = started and (not present or not result or result.get("status") == "admitted")
    attempts = result.get("write_attempts")
    if type(attempts) is not int or attempts not in (0, 1):
        attempts = None
    if incomplete:
        attempts = 1
    return {
        "schema_version": 1,
        "execution_started": started,
        "execution_receipt_present": present,
        "status": "uncertain" if incomplete else _enum(result.get("status"), STATES, "unavailable"),
        "reason_code": "execution-incomplete" if incomplete else _enum(result.get("reason_code"), REASONS, "other"),
        "write_attempts": attempts,
        "readback_verified": result.get("readback_verified") is True and not incomplete,
        "independent_state": _enum(verification.get("status"), frozenset(("verified-current-state", "no-new-write", "unverified")), "not-run"),
        "persisted_state_verified": verification.get("persisted_state_verified") is True,
        "write_causality_established": verification.get("write_causality_established") is True,
        "safe_to_retry": False,
    }

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sanitize(args.root), sort_keys=True, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
