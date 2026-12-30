"""Private opt-in host adapter for #4518. Not a worker or GitHub Actions tool.

The host owner installs the existing durable journal and chooses policy.
The only Notion mutation is the preexisting guarded #3305 writer invoked by
challenge_revision. No secret or private challenge text is printed.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path

from .admission import MAX_EVENT_BYTES
from .challenge_revision import (decide_from_owner_review_comment,
                                 private_review_preview, publish_approved_challenge)
from .live import LessonsReadback, DATA_SOURCE_ENV
from .runner import _save_receipt

class _PrivateChallengeReader(LessonsReadback):
    """Existing canonical read-only adapter; no PATCH, POST or NOTION_TOKEN."""

    def find_lesson(self, number: int):
        if type(number) is not int or number < 1:
            raise ValueError("invalid lesson")
        return self._read(
            "query_data_source", data_source_id=self.source_id,
            filter={"property": "Lesson ID", "unique_id": {"equals": number}},
            page_size=2, max_pages=1, max_results=2,
        )


class _RunnerBlocked(Exception):
    """Finite reason code carried into the blocked receipt."""


POLICY_ENV = "AGENT_OS_LESSON_CHALLENGE_POLICY"
JOURNAL_ENV = "AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR"


_ARGUMENTS = (
    ("--action", {"choices": ("inspect", "approve", "reject", "revoke",
                              "publish"),
                  "required": True}),
    ("--slot", {"required": True}),
    ("--owner-comment-id", {"type": int}),
    ("--owner-event", {"type": Path}),
    ("--output", {"type": Path, "required": True}),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag, options in _ARGUMENTS:
        parser.add_argument(flag, **options)
    args = parser.parse_args(argv)

    result: dict[str, object] = {"status": "blocked", "reason_code": "challenge-update-policy-off",
                                 "write_attempts": 0, "readback_verified": False}
    policy = os.environ.get(POLICY_ENV, "off")
    directory = os.environ.get(JOURNAL_ENV, "")
    # Reject/revoke are recordable while policy is off (F6): refusing or
    # withdrawing approval must never wait for publication to be enabled.
    # Publish, approve and inspect remain policy-gated.
    decide_only = args.action in ("reject", "revoke")
    if (not decide_only and policy not in ("ask-owner", "preauthorized")) \
            or not os.path.isabs(directory) or not os.path.isdir(directory):
        _save_receipt(args.output, result)
        return 1
    try:
        # The service is installed only in the owner's protected runtime.
        # This import cannot be exposed to the worker's tools or namespace.
        from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal

        journal = FileTaskRequestJournal(directory, task_id="private-lesson-challenge")
        if args.action == "inspect":
            # This action exposes the ORIGINAL + proposed private guidance.
            # Restrict its output to an existing owner-only directory, never
            # a public GitHub artifact, stdout or arbitrary shared path.
            st = os.stat(directory)
            if (args.owner_event is not None or args.owner_comment_id is not None
                    or args.output.is_symlink()
                    or args.output.parent.resolve() != Path(directory).resolve()
                    or st.st_uid != os.geteuid()
                    or stat.S_IMODE(st.st_mode) & 0o077):
                raise _RunnerBlocked("challenge-update-private-preview-location")
            preview = private_review_preview(
                journal, args.slot,
                source_reader=_PrivateChallengeReader(
                    os.environ.get(DATA_SOURCE_ENV, "")),
            )
            result = {"status": "previewed", **preview}
        elif args.action == "publish":
            if args.owner_event is None or args.owner_comment_id is not None:
                raise _RunnerBlocked("challenge-update-invalid-arguments")
            with args.owner_event.open("rb") as stream:
                raw = stream.read(MAX_EVENT_BYTES + 1)
            if len(raw) > MAX_EVENT_BYTES:
                raise _RunnerBlocked("challenge-update-oversized-owner-event")
            event = json.loads(raw)
            if type(event) is not dict:
                raise _RunnerBlocked("challenge-update-invalid-owner-event")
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
                raise _RunnerBlocked("challenge-update-invalid-arguments")
            outcome = decide_from_owner_review_comment(
                journal, args.slot, comment_id=args.owner_comment_id,
                decision={"approve": "approved", "reject": "rejected",
                          "revoke": "revoked"}[args.action],
            )
            result = {"status": outcome, "reason_code": "owner-review-verified",
                      "write_attempts": 0, "readback_verified": True}
    except _RunnerBlocked as exc:
        result = {"status": "blocked", "reason_code": str(exc),
                  "write_attempts": 0, "readback_verified": False}
    except Exception:
        result = {"status": "blocked", "reason_code": "challenge-update-unavailable",
                  "write_attempts": 0, "readback_verified": False}
    if not _save_receipt(args.output, result):
        return 1
    return 0 if result.get("status") in ("previewed", "decided", "verified-existing", "verified-write") else 1


if __name__ == "__main__":
    raise SystemExit(main())
