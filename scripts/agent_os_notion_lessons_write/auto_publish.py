"""Comment-free publication and exact-revision updates of entries reviewed on protected main."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .admission import MAX_EVENT_BYTES, OWNER_ID, REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, WriteBlocked, _get, notion_id
from .catalog import entry_for
from .runner import _save_receipt

MANIFEST = "scripts/agent_os_notion_lessons_write/auto_publish_ids.json"
MAIN_REF = "refs/heads/main"
MAX_MANIFEST_BYTES = 16 * 1024
MAX_ENTRIES = 128
_SHA = re.compile(r"[0-9a-f]{40}")
_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
UPDATE_OPT_IN = "AGENT_OS_REVIEWED_LESSON_AUTO_UPDATE"
_UPDATE_POLICY_SUFFIX = ":reviewed-dormant-updates-v1"
_REVISION = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?Z")
_POLICY_SUFFIX = ":new-surface-off-v1"
_LOCAL_REASON_CODES = frozenset({
    "auto-context-untrusted", "auto-enrollment-invalid", "auto-entry-not-create",
    "auto-update-disabled", "auto-update-binding-invalid", "auto-update-destination-unverified",
    "auto-main-moved", "auto-draft-defaults-unverified", "auto-repository-unverified",
})


def _unique_manifest_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise WriteBlocked("auto-enrollment-invalid")
    return fields


@dataclass(frozen=True)
class ReviewedUpdate:
    key: str
    revision: str
    entry_sha256: str


def _valid_revision(revision):
    if type(revision) is not str or _REVISION.fullmatch(revision) is None:
        return False
    try:
        datetime.fromisoformat(revision.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _entry_sha256(entry):
    raw = json.dumps({"target_lesson_id": entry["target_lesson_id"],
                      "properties": dict(entry["properties"])},
                     sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _enrollments(raw: bytes) -> dict[str, ReviewedUpdate | None]:
    if type(raw) is not bytes or len(raw) > MAX_MANIFEST_BYTES:
        raise WriteBlocked("auto-enrollment-invalid")
    data = json.loads(raw, object_pairs_hook=_unique_manifest_fields)
    if type(data) is not dict or type(data.get("version")) is not int:
        raise WriteBlocked("auto-enrollment-invalid")
    version = data["version"]
    required = {"version", "request_ids"}
    if version == 2:
        required.add("reviewed_updates")
    if version not in (1, 2) or set(data) != required:
        raise WriteBlocked("auto-enrollment-invalid")
    ids = data["request_ids"]
    if (type(ids) is not list or len(ids) > MAX_ENTRIES
            or any(type(key) is not str or _KEY.fullmatch(key) is None for key in ids)
            or ids != sorted(set(ids))):
        raise WriteBlocked("auto-enrollment-invalid")
    records = dict.fromkeys(ids)
    updates = data.get("reviewed_updates", {})
    if type(updates) is not dict or not updates.keys() <= records.keys():
        raise WriteBlocked("auto-enrollment-invalid")
    for key, binding in updates.items():
        if (type(binding) is not dict or set(binding) != {"revision", "entry_sha256"}
                or not _valid_revision(binding["revision"])
                or type(binding["entry_sha256"]) is not str
                or re.fullmatch(r"[0-9a-f]{64}", binding["entry_sha256"]) is None):
            raise WriteBlocked("auto-update-binding-invalid")
        records[key] = ReviewedUpdate(key, binding["revision"], binding["entry_sha256"])
    return records


def _manifest(raw: bytes) -> tuple[str, ...]:
    return tuple(_enrollments(raw))


def select_request(event: dict, env, *, checkout_sha: str, read_manifest, is_ancestor,
                   load_entry=entry_for) -> str | ReviewedUpdate:
    """Use only a protected push/owner recovery and enrollment from trusted Git."""
    repository = event.get("repository")
    head = env.get("GITHUB_SHA", "")
    if (
        env.get("AGENT_OS_REVIEWED_LESSON_AUTO_PUBLISH") != "true"
        or env.get("GITHUB_REPOSITORY") != REPOSITORY
        or env.get("GITHUB_REF") != MAIN_REF or env.get("GITHUB_REF_PROTECTED") != "true"
        or env.get("GITHUB_WORKFLOW_REF") != WORKFLOW_REF
        or _SHA.fullmatch(head) is None or head == "0" * 40
        or checkout_sha != head
        or type(repository) is not dict or repository.get("id") != REPOSITORY_ID
        or repository.get("full_name") != REPOSITORY or repository.get("default_branch") != "main"
    ):
        raise WriteBlocked("auto-context-untrusted")
    event_name = env.get("GITHUB_EVENT_NAME")
    if event_name == "push":
        before = event.get("before")
        if (event.get("ref") != MAIN_REF or event.get("after") != head
                or event.get("forced") is not False or event.get("deleted") is not False
                or event.get("created") is not False or type(before) is not str
                or _SHA.fullmatch(before) is None or before in {head, "0" * 40}
                or not is_ancestor(before, head)):
            raise WriteBlocked("auto-context-untrusted")
        previous = _enrollments(read_manifest(before))
        current = _enrollments(read_manifest(head))
        if (not previous.keys() < current.keys()
                or len(current.keys() - previous.keys()) != 1
                or any(current[key] != value for key, value in previous.items())):
            raise WriteBlocked("auto-enrollment-invalid")
        key, = current.keys() - previous.keys()
    elif event_name == "workflow_dispatch":
        sender, inputs = event.get("sender"), event.get("inputs")
        if (type(sender) is not dict or sender.get("id") != OWNER_ID
                or env.get("GITHUB_ACTOR_ID") != str(OWNER_ID) or type(inputs) is not dict
                or set(inputs) != {"request_id"}):
            raise WriteBlocked("auto-context-untrusted")
        key = inputs["request_id"]
        current = _enrollments(read_manifest(head))
        if type(key) is not str or key not in current:
            raise WriteBlocked("auto-enrollment-invalid")
    else:
        raise WriteBlocked("auto-context-untrusted")
    try:
        entry = load_entry(key)
        target = entry["target_lesson_id"]
    except (KeyError, TypeError, ValueError):
        raise WriteBlocked("auto-entry-not-create") from None
    binding = current[key]
    if binding is None:
        if target is not None:
            raise WriteBlocked("auto-entry-not-create")
        return key
    if target is None or _entry_sha256(entry) != binding.entry_sha256:
        raise WriteBlocked("auto-update-binding-invalid")
    if env.get(UPDATE_OPT_IN) != "true":
        raise WriteBlocked("auto-update-disabled")
    return binding


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(("git", *args), check=False, capture_output=True, timeout=10)


def _read_manifest(sha: str) -> bytes:
    ref = f"{sha}:{MANIFEST}"
    size = _git("cat-file", "-s", ref)
    if size.returncode != 0:
        # The initial installation must have a real prior commit; only absence
        # of this fixed path on that existing tree counts as the empty seed.
        prior_tree = _git("ls-tree", sha, "--", MANIFEST)
        if prior_tree.returncode != 0 or prior_tree.stdout:
            raise WriteBlocked("auto-enrollment-invalid")
        return b'{"version":1,"request_ids":[]}'
    if not size.stdout.strip().isdigit() or int(size.stdout) > MAX_MANIFEST_BYTES:
        raise WriteBlocked("auto-enrollment-invalid")
    blob = _git("show", ref)
    if blob.returncode != 0 or len(blob.stdout) != int(size.stdout):
        raise WriteBlocked("auto-enrollment-invalid")
    return blob.stdout


def publish_reviewed_create(key, *, head, policy, client, current_main, execute_entry=None):
    """Use the existing duplicate scan, shared reservation, and strict draft readback."""
    from .writer import _execute_entry
    entry = entry_for(key)
    if entry["target_lesson_id"] is not None:
        raise WriteBlocked("auto-entry-not-create")
    # The owner-attested defaults are destination-bound and checked before any
    # mutation. Activation fields still never appear in the Notion payload.
    approved_source = notion_id(client.source_id)
    if policy != approved_source + _POLICY_SUFFIX:
        raise WriteBlocked("auto-draft-defaults-unverified")

    def reserve(source_id):
        if source_id != approved_source:
            raise WriteBlocked("auto-draft-defaults-unverified")
        if current_main() != head:
            raise WriteBlocked("auto-main-moved")
        client.reserve_create(key)
        if current_main() != head:
            raise WriteBlocked("auto-main-moved")  # permanent reservation; no post

    return (execute_entry or _execute_entry)(
        client, request_id=key, draft_lesson=dict(entry["properties"]), reserve_draft=reserve,
    )


def publish_reviewed_update(binding, *, head, policy, client, current_main):
    """A reviewed update of a dormant row, with a durable per-revision claim."""
    from .create_reservation import reserve_update_once
    from .writer import _execute_entry

    entry = entry_for(binding.key)
    lesson_id = entry["target_lesson_id"]
    if lesson_id is None or not _valid_revision(binding.revision) or _entry_sha256(entry) != binding.entry_sha256:
        raise WriteBlocked("auto-update-binding-invalid")
    approved_source = notion_id(client.source_id)
    if policy != approved_source + _UPDATE_POLICY_SUFFIX:
        raise WriteBlocked("auto-update-destination-unverified")

    def reserve(source_id):
        if source_id != approved_source:
            raise WriteBlocked("auto-update-destination-unverified")
        if current_main() != head:
            raise WriteBlocked("auto-main-moved")
        reserve_update_once(lesson_id, approved_source, binding.revision, commit_sha=head)
        if current_main() != head:
            raise WriteBlocked("auto-main-moved")

    return _execute_entry(client, request_id=binding.key, expected_lesson_id=lesson_id,
                          expected_revision=binding.revision, reserve_update=reserve)


def _main_sha() -> str | None:
    try:
        return _get("/branches/main").get("commit", {}).get("sha")
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", required=True, choices=("admit", "execute"))
    parser.add_argument("--event", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)
    # A crash during execution must leave a conservative receipt. It is local
    # to this run; workflow summary never reads admission instead.
    receipt = {"status": "blocked", "reason_code": "auto-repository-unverified", "write_attempts": 0}
    try:
        with args.event.open("rb") as stream:
            raw = stream.read(MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES:
            raise WriteBlocked("auto-context-untrusted")
        event = json.loads(raw)
        checkout = _git("rev-parse", "--verify", "HEAD")
        if type(event) is not dict or checkout.returncode != 0:
            raise WriteBlocked("auto-context-untrusted")
        selection = select_request(event, os.environ, checkout_sha=checkout.stdout.decode("ascii").strip(),
                             read_manifest=_read_manifest, is_ancestor=lambda before, after:
                             _git("merge-base", "--is-ancestor", before, after).returncode == 0)
        update = isinstance(selection, ReviewedUpdate)
        key = selection.key if update else selection
        receipt = {"status": "admitted", "reason_code": "reviewed-main-enrollment", "write_attempts": 0}
        if args.phase == "execute":
            from .live import LiveLessonsClient
            from .verify_live_write import verify_persisted_write
            head = os.environ["GITHUB_SHA"]
            if _main_sha() != head:
                raise WriteBlocked("auto-main-moved")
            client = LiveLessonsClient(key)
            if update:
                policy = os.environ.get("AGENT_OS_AUTO_UPDATE_SOURCE_POLICY", "")
                if policy != client.source_id + _UPDATE_POLICY_SUFFIX:
                    raise WriteBlocked("auto-update-destination-unverified")
            else:
                policy = os.environ.get("AGENT_OS_AUTO_DRAFT_SOURCE_POLICY", "")
                if policy != client.source_id + _POLICY_SUFFIX:
                    raise WriteBlocked("auto-draft-defaults-unverified")
            receipt = {"status": "uncertain", "reason_code": "execution-incomplete", "write_attempts": 1}
            if not _save_receipt(args.receipt, receipt):
                return 1
            if update:
                result = publish_reviewed_update(selection, head=head, policy=policy,
                                                 client=client, current_main=_main_sha)
            else:
                result = publish_reviewed_create(key, head=head, policy=policy,
                                                 client=client, current_main=_main_sha)
            verification = verify_persisted_write(
                result, LiveLessonsClient, expected_request_id=key, require_dormant=True,
            )
            receipt = {name: result.get(name) for name in ("status", "reason_code", "write_attempts", "lesson_id")}
            receipt["verification"] = verification["status"]
            if receipt["status"] == "persisted" and receipt["verification"] != "verified-current-state":
                receipt.update(status="uncertain", reason_code="independent-readback-unconfirmed")
    except Exception as exc:
        if receipt["status"] != "uncertain":
            reason = str(exc) if isinstance(exc, WriteBlocked) and str(exc) in _LOCAL_REASON_CODES else "auto-repository-unverified"
            receipt = {"status": "blocked", "reason_code": reason, "write_attempts": 0}
    if not _save_receipt(args.receipt, receipt):
        return 1
    if args.phase == "admit":
        return 0 if receipt["status"] == "admitted" else 1
    return 0 if (receipt.get("status"), receipt.get("verification")) in {
        ("persisted", "verified-current-state"), ("unchanged", "no-new-write")
    } else 1


if __name__ == "__main__":
    raise SystemExit(main())
