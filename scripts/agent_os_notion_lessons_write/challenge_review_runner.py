"""Private opt-in host adapter for #4518. Not a worker or GitHub Actions tool.

The host owner installs the existing durable journal and chooses policy.
The only Notion mutation is the preexisting guarded #3305 writer invoked by
challenge_revision. No secret or private challenge text is printed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .admission import MAX_EVENT_BYTES
from .challenge_revision import decide_from_owner_review_comment, publish_approved_challenge
from .runner import _save_receipt

POLICY_ENV = "AGENT_OS_LESSON_CHALLENGE_POLICY"
JOURNAL_ENV = "AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("approve", "reject", "revoke", "publish"), required=True)
    parser.add_argument("--slot", required=True)
    parser.add_argument("--owner-comment-id", type=int)
    parser.add_argument("--owner-event", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    result: dict[str, object] = {"status": "blocked", "reason_code": "challenge-update-policy-off",
                                 "write_attempts": 0, "readback_verified": False}
    policy = os.environ.get(POLICY_ENV, "off")
    directory = os.environ.get(JOURNAL_ENV, "")
    if policy not in ("ask-owner", "preauthorized") or not os.path.isabs(directory) or not os.path.isdir(directory):
        return 1 if not _save_receipt(args.output, result) else 1
    try:
        # The service is installed only in the owner's protected runtime.
        # This import cannot be exposed to the worker's tools or namespace.
        from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

        journal = FileTaskRequestJournal(directory, task_id="private-lesson-challenge")
        if args.action == "publish":
            if args.owner_event is None or args.owner_comment_id is not None:
                raise ValueError("invalid arguments")
            with args.owner_event.open("rb") as stream:
                raw = stream.read(MAX_EVENT_BYTES + 1)
            if len(raw) > MAX_EVENT_BYTES:
                raise ValueError("oversized owner event")
            event = json.loads(raw)
            if type(event) is not dict:
                raise ValueError("invalid owner event")
            context = {
                "event_name": os.environ.get("GITHUB_EVENT_NAME", ""),
                "ref": os.environ.get("GITHUB_REF", ""),
                "workflow_ref": os.environ.get("GITHUB_WORKFLOW_REF", ""),
                "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", ""),
            }
            result = publish_approved_challenge(
                journal, args.slot, event, context=context, policy=policy,
            )
        else:
            if args.owner_event is not None or type(args.owner_comment_id) is not int:
                raise ValueError("invalid arguments")
            outcome = decide_from_owner_review_comment(
                journal, args.slot, comment_id=args.owner_comment_id,
                decision={"approve": "approved", "reject": "rejected",
                          "revoke": "revoked"}[args.action],
            )
            result = {"status": outcome, "reason_code": "owner-review-verified",
                      "write_attempts": 0, "readback_verified": True}
    except Exception:
        result = {"status": "blocked", "reason_code": "challenge-update-unavailable",
                  "write_attempts": 0, "readback_verified": False}
    if not _save_receipt(args.output, result):
        return 1
    return 0 if result.get("status") in ("decided", "verified-existing", "verified-write") else 1


if __name__ == "__main__":
    raise SystemExit(main())
