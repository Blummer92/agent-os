"""Conservative read-only reconciliation of provider-sourced issue commands.

Caller must acquire authoritative GitHub comments, run metadata, and run
artifact receipts through protected read-only ports. This function never
uses a token, dispatches a worker, posts a comment, or authorizes replay.

The 90-day GitHub ingress artifacts are evidence, NOT a permanent store.
Comments whose original workflow run never started will have no artifact;
such records remain explicit manual-recovery blockers.
"""
from __future__ import annotations

import hashlib
import re

REPOSITORY = "Blummer92/agent-os"
OPERATIONS = frozenset((
    "resume", "activate-first-publication", "apply-required-validation-gate",
    "dev-validate", "project-ppux-prompts", "notion-read", "diagnose",
    "ready-admit", "merge-admit", "validate-draft", "recover-ready",
    "codespace-implementation", "codespace-start", "discovery",
))
MAX_RECORDS = 500


def _positive(value: object) -> bool:
    return type(value) is int and value > 0


def _key(repository: str, issue: int, comment: int, operation: str) -> str:
    return hashlib.sha256(
        f"{repository}\0{issue}\0{comment}\0{operation}".encode("utf-8")
    ).hexdigest()


def reconcile(
    source_comments: object, observed_attempts: object,
) -> list[dict[str, object]]:
    """Classify bounded, independently retrieved commands; never retry.

    An attempt must contain its provider run metadata and an artifact receipt
    independently fetched for that exact run ID. Mere caller-supplied run
    IDs or content are insufficient to assert a terminal command outcome.
    """
    if (type(source_comments) is not list or type(observed_attempts) is not list
            or len(source_comments) > MAX_RECORDS
            or len(observed_attempts) > MAX_RECORDS * 4):
        raise ValueError("command-reconciliation-bound-exceeded")
    commands: dict[str, dict] = {}
    for entry in source_comments:
        if (type(entry) is not dict or entry.get("repository") != REPOSITORY
                or not _positive(entry.get("issue_number"))
                or not _positive(entry.get("comment_id"))
                or entry.get("actor") != "Blummer92"
                or entry.get("operation") not in OPERATIONS):
            raise ValueError("command-source-invalid")
        key = _key(REPOSITORY, entry["issue_number"], entry["comment_id"], entry["operation"])
        if key in commands:
            raise ValueError("duplicate-provider-command")
        commands[key] = entry
    attempts: dict[str, list[dict]] = {key: [] for key in commands}
    for run in observed_attempts:
        if type(run) is not dict:
            raise ValueError("run-record-invalid")
        receipt = run.get("receipt")
        if (type(receipt) is not dict or
                run.get("repository") != REPOSITORY
                or run.get("event") != "issue_comment"
                or not _positive(run.get("run_id"))
                or not _positive(run.get("run_attempt"))
                or not _positive(receipt.get("issue_number"))
                or not _positive(receipt.get("comment_id"))
                or receipt.get("repository") != REPOSITORY
                or type(run.get("operation")) is not str):
            raise ValueError("run-evidence-invalid")
        key = _key(REPOSITORY, receipt["issue_number"], receipt["comment_id"], run["operation"])
        if key not in commands:
            raise ValueError("unmatched-run-receipt")
        if (receipt.get("operation") != run["operation"]
                or receipt.get("logical_command_key") != key):
            raise ValueError("run-command-identity-mismatch")
        if (receipt.get("run_id") != run["run_id"]
                or receipt.get("run_attempt") != run["run_attempt"]):
            raise ValueError("run-receipt-mismatch")
        attempts[key].append(run)
    result = []
    for key, command in sorted(commands.items(), key=lambda p: (
        p[1]["issue_number"], p[1]["comment_id"],
    )):
        rows = attempts[key]
        seen_ids: set[tuple[int, int]] = set()
        for run in rows:
            identity = (run["run_id"], run["run_attempt"])
            if identity in seen_ids:
                raise ValueError("duplicate-run-evidence")
            seen_ids.add(identity)
        if not rows:
            status = "no-started-run-receipt"
        elif len(rows) != 1 or rows[0]["run_attempt"] != 1:
            status = "duplicate-or-replayed-attempt"
        else:
            receipt = rows[0]["receipt"]
            # The transport gate never proves completion of external effects.
            if (receipt.get("schema_version") != 1
                    or receipt.get("terminal_command_disposition") is not False
                    or receipt.get("retry_authorized") is not False
                    or receipt.get("external_effect_disposition") != "unverified"
                    or receipt.get("logical_command_key") != key
                    or receipt.get("operation") != command["operation"]):
                status = "receipt-invalid-or-incomplete"
            elif receipt.get("transport_disposition") == "transport-rejected":
                status = "transport-rejected"
            elif receipt.get("transport_disposition") == "transport-accepted":
                status = "accepted-execution-unverified"
            else:
                status = "transport-unverified"
        result.append({
            "repository": REPOSITORY,
            "issue_number": command["issue_number"],
            "comment_id": command["comment_id"],
            "operation": command["operation"],
            "command_identity": key,
            "reconciliation_status": status,
            "requires_manual_review": status != "transport-rejected",
            "terminal_command_disposition": status == "transport-rejected",
            "retry_authorized": False,
        })
    return result

def reconcile_into_journal(
    journal_path, source_comments: object, observed_attempts: object,
) -> list[dict[str, object]]:
    """Compose independent provider reconciliation with durable local evidence.

    This does not fetch untrusted input, execute a command or authorize retry.
    The caller must supply independently authenticated provider records.
    """
    from pathlib import Path
    from scripts.agent_os_command_journal import record_observations, read_journal
    if not isinstance(journal_path, Path):
        raise ValueError("command-journal-path-required")
    result = reconcile(source_comments, observed_attempts)
    record_observations(journal_path, result)
    return read_journal(journal_path)


def main() -> int:
    """Protected-host CLI for independently acquired bounded JSON evidence."""
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-comments", type=Path, required=True)
    parser.add_argument("--observed-attempts", type=Path, required=True)
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args()
    def read_array(path: Path):
        value = path.read_bytes()
        if len(value) > 2_097_152:
            raise ValueError("provider-evidence-unbounded")
        payload = json.loads(value)
        if type(payload) is not list:
            raise ValueError("provider-evidence-invalid")
        return payload
    report = reconcile_into_journal(
        args.journal, read_array(args.source_comments),
        read_array(args.observed_attempts),
    )
    # Output only finite receipt states and non-sensitive immutable identities.
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
