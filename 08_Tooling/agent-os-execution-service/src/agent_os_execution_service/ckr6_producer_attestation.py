"""Bounded, run-bound CKR6 producer attestation for GitHub Actions.

Only the trusted default-branch CKR6 execute job creates this artifact.
Downstream verifiers fetch it from the named run through authenticated GitHub
API reads, not from a caller-supplied file or comment body.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Mapping

REPOSITORY = "Blummer92/agent-os"
WORKFLOW_FILE = ".github/workflows/agent-os-ckr6.yml"
MAX_EVENT_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 65536


def build_attestation(event: object, result_bytes: bytes, *, env: Mapping[str, str]) -> dict[str, object]:
    if not isinstance(event, dict) or not isinstance(event.get("issue"), dict) or not isinstance(event.get("comment"), dict):
        raise ValueError("ckr6-attestation-event-invalid")
    comment = event["comment"]
    number = event["issue"].get("number")
    comment_id = comment.get("id")
    if (event.get("action") != "created"
            or not isinstance(event.get("repository"), dict)
            or event["repository"].get("full_name") != REPOSITORY
            or type(number) is not int or number < 1
            or type(comment_id) is not int or comment_id < 1
            or type(comment.get("created_at")) is not str
            or comment.get("updated_at") != comment["created_at"]
            or env.get("GITHUB_REPOSITORY") != REPOSITORY
            or env.get("GITHUB_EVENT_NAME") != "issue_comment"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or not env.get("GITHUB_WORKFLOW_REF", "").startswith(
                f"{REPOSITORY}/{WORKFLOW_FILE}@refs/heads/main")):
        raise ValueError("ckr6-attestation-untrusted")
    try:
        run_id = int(env.get("GITHUB_RUN_ID", ""))
        attempt = int(env.get("GITHUB_RUN_ATTEMPT", ""))
    except ValueError:
        raise ValueError("ckr6-attestation-run-invalid") from None
    if run_id < 1 or attempt < 1 or not 0 < len(result_bytes) <= MAX_RESULT_BYTES:
        raise ValueError("ckr6-attestation-run-invalid")
    try:
        result = json.loads(result_bytes)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("ckr6-attestation-result-invalid") from None
    if (type(result) is not dict or result.get("repository") != REPOSITORY
            or result.get("issue_number") != number):
        raise ValueError("ckr6-attestation-result-mismatch")
    return {
        "schema": "agent-os-ckr6-producer-v1",
        "repository": REPOSITORY,
        "workflow": WORKFLOW_FILE,
        "run_id": run_id,
        "run_attempt": attempt,
        "request_comment_id": comment_id,
        "request_created_at": comment["created_at"],
        "thread_number": number,
        "result_sha256": hashlib.sha256(result_bytes).hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    event_path, result_path = Path(args.event), Path(args.result)
    if event_path.stat().st_size > MAX_EVENT_BYTES or result_path.stat().st_size > MAX_RESULT_BYTES:
        raise ValueError("ckr6-attestation-oversized")
    attestation = build_attestation(
        json.loads(event_path.read_text(encoding="utf-8")),
        result_path.read_bytes(), env=os.environ,
    )
    Path(args.output).write_text(
        json.dumps(attestation, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
