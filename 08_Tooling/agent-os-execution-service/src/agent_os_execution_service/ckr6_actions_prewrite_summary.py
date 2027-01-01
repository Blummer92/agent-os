"""Bounded, non-authorizing Actions summary of one CKR6 prewrite receipt.

The prewrite admission step runs this after ``ckr6_actions_prewrite`` and
before the independent receipt guard. It shows a reason code only when
``ckr6_actions_prewrite`` can emit it; any other code is shown as
``prewrite-reason-unlisted``. It never prints the receipt, request, token or
provider text, and it decides nothing: the receipt guard still does.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

# Exact refusal/admission codes ckr6_actions_prewrite can emit. Keep in sync
# with that module; the diagnostics regression test compares both sets.
ALLOWED_REASONS = frozenset({
    "prewrite-ckr6-admitted",
    "prewrite-ckr6-changed",
    "prewrite-command-invalid",
    "prewrite-comment-changed",
    "prewrite-comment-readback-mismatch",
    "prewrite-cross-repository",
    "prewrite-event-invalid",
    "prewrite-event-not-trusted",
    "prewrite-event-oversized",
    "prewrite-event-untrusted",
    "prewrite-head-not-current",
    "prewrite-linked-issue-invalid",
    "prewrite-linked-issue-mismatch",
    "prewrite-pr-changed",
    "prewrite-pr-unavailable",
    "prewrite-repair-attempt-unverified",
    "prewrite-request-changed",
    "prewrite-request-invalid",
    "prewrite-request-untrusted",
    "prewrite-selector-invalid",
    "prewrite-selector-stale",
    "prewrite-source-unavailable",
    "prewrite-task-mismatch",
})
UNLISTED = "prewrite-reason-unlisted"
UNAVAILABLE = "prewrite-receipt-unavailable"
RECEIPT_NAME = "ckr6-prewrite-receipt.json"
MAX_RECEIPT_BYTES = 4096


def read_receipt(path: Path) -> tuple[bool, str]:
    """Return (admitted claim, displayable reason) from one bounded receipt."""
    admitted, reason = False, UNAVAILABLE
    try:
        # An empty file fails JSON parsing, so only the upper bound is needed.
        if path.stat().st_size <= MAX_RECEIPT_BYTES:
            record = json.loads(path.read_bytes())
            if type(record) is dict:
                candidate = record.get("reason")
                if type(candidate) is str and candidate in ALLOWED_REASONS:
                    reason = candidate
                elif candidate is not None:
                    reason = UNLISTED
                admitted = record.get("admitted") is True
    except (OSError, ValueError):
        pass
    return admitted, reason


def render(admitted: bool, reason: str) -> str:
    claim = "admitted" if admitted else "refused"
    return (
        "### CKR6 prewrite admission (non-authorizing)\n\n"
        f"- Receipt claim: {claim}\n"
        f"- Finite reason: `{reason}`\n"
        "- A claim is not coding or provider authority.\n"
    )


def main(env: Mapping[str, str] | None = None) -> int:
    """Best-effort diagnostic: never raise, never decide admission.

    A missing runner temp, missing step-summary path, or unwritable summary
    file loses only this diagnostic. The workflow's admission exit-code test
    and the independent receipt guard still decide the step outcome.
    """
    env = os.environ if env is None else env
    runner_temp = env.get("RUNNER_TEMP")
    if runner_temp:
        admitted, reason = read_receipt(Path(runner_temp) / RECEIPT_NAME)
    else:
        admitted, reason = False, UNAVAILABLE
    summary_path = env.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "ab") as out:
                out.write(render(admitted, reason).encode())
        except OSError:
            pass
    print(f"CKR6 prewrite finite reason: {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
