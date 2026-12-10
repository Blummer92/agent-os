"""Comment-free create-only publication of entries reviewed on protected main."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .admission import MAX_EVENT_BYTES, REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, WriteBlocked, _get, notion_id
from . import catalog
from .catalog import entry_for
from .relevance_qualification import qualify_automatic_enrollment, reviewed_reader_contract
from .runner import _save_receipt

MANIFEST = "scripts/agent_os_notion_lessons_write/auto_publish_ids.json"
MAIN_REF = "refs/heads/main"
MAX_MANIFEST_BYTES = 16 * 1024
MAX_ENTRIES = 128
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
_POLICY_SUFFIX = ":new-surface-off-v1"
_LOCAL_REASON_CODES = frozenset({
    "auto-context-untrusted", "auto-enrollment-invalid", "auto-entry-not-create",
    "auto-create-digest-unverified", "auto-reader-contract-invalid", "auto-reviewed-content-duplicate",
    "auto-main-moved", "auto-draft-defaults-unverified", "auto-repository-unverified",
})


def _unique_manifest_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise WriteBlocked("auto-enrollment-invalid")
    return fields


def _manifest(raw: bytes) -> dict[str, str | None]:
    if type(raw) is not bytes or len(raw) > MAX_MANIFEST_BYTES:
        raise WriteBlocked("auto-enrollment-invalid")
    data = json.loads(raw, object_pairs_hook=_unique_manifest_fields)
    if type(data) is not dict or type(data.get("version")) is not int:
        raise WriteBlocked("auto-enrollment-invalid")
    version = data["version"]
    fields = {"version", "request_ids"}
    if version == 2:
        fields.add("entry_sha256")
    if version not in (1, 2) or set(data) != fields:
        raise WriteBlocked("auto-enrollment-invalid")
    ids = data["request_ids"]
    if (type(ids) is not list or len(ids) > MAX_ENTRIES
            or any(type(key) is not str or _KEY.fullmatch(key) is None for key in ids)
            or ids != sorted(set(ids))):
        raise WriteBlocked("auto-enrollment-invalid")
    if version == 1:
        return dict.fromkeys(ids)  # legacy history only, never permission to write
    digest_map = data["entry_sha256"]
    if (type(digest_map) is not dict or digest_map.keys() != set(ids)
            or any(type(value) is not str or _DIGEST.fullmatch(value) is None
                   for value in digest_map.values())):
        raise WriteBlocked("auto-enrollment-invalid")
    return digest_map


def enrollment_request_id(event_key: str) -> str:
    """Derive the one novel enrollment identity for a staged event."""
    return "verified-learning-" + hashlib.sha256(event_key.encode("ascii")).hexdigest()[:32]


def reviewed_entry_digest(entry) -> str:
    raw = json.dumps({"target_lesson_id": entry["target_lesson_id"],
                      "properties": dict(entry["properties"])}, ensure_ascii=True,
                     sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _verify_create_entry(entry, expected_digest):
    if entry["target_lesson_id"] is not None:
        raise WriteBlocked("auto-entry-not-create")
    if (type(expected_digest) is not str or _DIGEST.fullmatch(expected_digest) is None
            or reviewed_entry_digest(entry) != expected_digest):
        raise WriteBlocked("auto-create-digest-unverified")
    return entry


def select_request(event: dict, env, *, checkout_sha: str, read_manifest, is_ancestor,
                   load_entry=entry_for) -> tuple[str, str]:
    """Admit only the original trusted push event (including an exact replay)."""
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
    if env.get("GITHUB_EVENT_NAME") != "push":
        raise WriteBlocked("auto-context-untrusted")
    before = event.get("before")
    if (event.get("ref") != MAIN_REF or event.get("after") != head
            or event.get("forced") is not False or event.get("deleted") is not False
            or event.get("created") is not False or type(before) is not str
            or _SHA.fullmatch(before) is None or before in {head, "0" * 40}
            or not is_ancestor(before, head)):
        raise WriteBlocked("auto-context-untrusted")
    previous = _manifest(read_manifest(before))
    current = _manifest(read_manifest(head))
    if (not previous.keys() < current.keys()
            or len(current.keys() - previous.keys()) != 1
            or any(current[key] != digest for key, digest in previous.items())):
        raise WriteBlocked("auto-enrollment-invalid")
    key, = current.keys() - previous.keys()
    try:
        entry = load_entry(key)
    except (KeyError, TypeError, ValueError):
        raise WriteBlocked("auto-entry-not-create") from None
    digest = current[key]
    _verify_create_entry(entry, digest)
    return key, digest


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


def _verify_publishable_create(key, expected_digest):
    entry = _verify_create_entry(entry_for(key), expected_digest)
    values = entry["properties"]
    if not reviewed_reader_contract(values):
        raise WriteBlocked("auto-reader-contract-invalid")
    # The permanent claim covers a title. Refuse title-only duplicates in the
    # reviewed catalog before trusting an external index to see the first row.
    authored = {k: v for k, v in values.items() if k != "Lesson Learned"}
    if any(other_key != key and other["target_lesson_id"] is None
           and other["properties"].get("Lesson Learned") != values["Lesson Learned"]
           and {k: v for k, v in other["properties"].items() if k != "Lesson Learned"} == authored
           for other_key, other in catalog.LESSONS.items()):
        raise WriteBlocked("auto-reviewed-content-duplicate")
    if not qualify_automatic_enrollment(key):
        raise WriteBlocked("auto-reader-contract-invalid")
    return entry


def publish_reviewed_create(key, *, expected_digest, head, policy, client, current_main,
                            _check_staged_admission=None):
    """Use the existing duplicate scan, shared reservation, and strict draft readback."""
    from .writer import _execute_entry
    entry = _verify_publishable_create(key, expected_digest)
    draft = dict(entry["properties"])
    # The owner-attested defaults are destination-bound and checked before any
    # mutation. Activation fields still never appear in the Notion payload.
    approved_source = notion_id(client.source_id)
    if policy != approved_source + _POLICY_SUFFIX:
        raise WriteBlocked("auto-draft-defaults-unverified")

    reservation_acquired = False

    def check_create(source_id):
        if source_id != approved_source:
            raise WriteBlocked("auto-draft-defaults-unverified")
        if current_main() != head:
            raise WriteBlocked("auto-main-moved")
        _verify_create_entry(entry_for(key), expected_digest)
        if _check_staged_admission is not None:
            _check_staged_admission(source_id)

    def reserve(source_id):
        nonlocal reservation_acquired
        check_create(source_id)
        client.reserve_create(key)
        reservation_acquired = True

    result = _execute_entry(client, request_id=key, draft_lesson=draft, reserve_draft=reserve,
                            require_reader_contract=True, before_draft_create=check_create)
    if reservation_acquired:
        # The permanent claim outlives a post-reservation refusal; report it.
        result["create_reservation_acquired"] = True
    return result


def publish_staged_reviewed_create(
    event_key, read_staged, *, head, source_id, policy, client, read_reviewed_manifest,
    current_main, main_is_protected, grant_is_current, reader_factory, record_verified,
):
    """Consume only an exact reviewed create from the protected learning journal.

    The protected publisher supplies the pinned configuration and an authenticated
    grant reader. Journal data supplies neither credentials nor authority. The
    manifest is read from that exact main commit, not from a PR. The grant
    reader must also independently verify that the exact assignment and outcome
    are still eligible; every mutation-boundary check repeats that read.
    record_verified durably saves the private readback receipt before success.
    """
    from .verify_live_write import verify_persisted_write

    dispatched = False
    try:
        if (type(event_key) is not str or re.fullmatch(r"ckr6-learning-v1:[a-f0-9]{64}", event_key) is None
                or type(head) is not str or _SHA.fullmatch(head) is None
                or current_main() != head):
            return "learning-publication-blocked"
        source_id = notion_id(source_id)
        if source_id != notion_id(client.source_id):
            return "learning-publication-blocked"
        stage = read_staged(event_key)
        if (type(stage) is not dict or stage.get("repository") != REPOSITORY
                or type(stage.get("assignment_id")) is not str or not stage["assignment_id"]
                or type(stage.get("issue_number")) is not int or stage["issue_number"] < 1
                or type(stage.get("pr_number")) is not int or stage["pr_number"] < 1
                or type(stage.get("head_sha")) is not str or _SHA.fullmatch(stage["head_sha"]) is None
                or stage.get("publication_authorized") is not False
                or stage.get("activation_authorized") is not False):
            return "learning-publication-blocked"
        outcome = stage["outcome"]
        proposal = outcome["lesson_proposal"]
        if (outcome.get("status") != "reusable-new" or proposal.get("operation") != "create"
                or proposal.get("catalog_ready") is not True):
            return "learning-publication-blocked"
        digest = reviewed_entry_digest(proposal["catalog_entry_draft"])
        manifest_raw = read_reviewed_manifest(head)
        reviewed = _manifest(manifest_raw)
        matches = [key for key, reviewed_digest in reviewed.items() if reviewed_digest == digest]
        if len(matches) != 1:
            return "learning-publication-blocked"
        request_id = matches[0]
        _verify_create_entry(entry_for(request_id), digest)

        def recheck(actual_source):
            if actual_source != source_id or current_main() != head or main_is_protected() is not True:
                raise WriteBlocked("auto-staged-create-not-admitted")
            latest = read_reviewed_manifest(head)
            if (type(latest) is not bytes or latest != manifest_raw or read_staged(event_key) != stage
                    or grant_is_current(event_key, stage, head, source_id, digest) is not True):
                raise WriteBlocked("auto-staged-create-not-admitted")

        recheck(source_id)
        dispatched = True
        result = publish_reviewed_create(
            request_id, expected_digest=digest, head=head, policy=policy, client=client,
            current_main=current_main, _check_staged_admission=recheck,
        )

        # A recovered identity is not a confirmed write response. Leave this
        # attempt unconfirmed; a later read-only pass may settle existing state.
        if result.get("create_receipt_recovered") is True:
            return "learning-publication-unconfirmed"
        check = verify_persisted_write(
            result, reader_factory, expected_request_id=request_id, expected_source_id=source_id,
            require_dormant=True, require_reader_compatible=True,
        )
        reused = check.get("independent_existing_state_verified") is True
        if reused or check["independent_readback_verified"] is True:
            receipt = {field: result[field] for field in ("page_id", "lesson_id", "revision")}
            receipt.update(source_id=source_id, request_id=request_id, content_digest=digest,
                           runtime_head=head, existing=reused,
                           write_attempts=result["write_attempts"],
                           recovered_identity=result.get("create_receipt_recovered") is True,
                           write_causality_established=False)
            if record_verified(event_key, receipt) is not True:
                return "learning-publication-unconfirmed"
            return "learning-existing-lesson-verified" if reused else "learning-publication-verified"
        return ("learning-publication-blocked" if result["status"] in ("blocked", "conflict")
                else "learning-publication-unconfirmed")
    except Exception:
        return "learning-publication-unconfirmed" if dispatched else "learning-publication-blocked"


def publish_staged_novel_create(
    event_key, read_staged, *, request_id, expected_digest, verified_draft,
    head, source_id, policy, client, current_main, main_is_protected,
    grant_is_current, reader_factory, record_verified,
) -> str:
    """Optional standing-policy create; reuse the canonical guarded writer.

    This is NOT the ordinary catalog writer's authority. A separately trusted
    caller must have independently verified CKR5, CKR11/CKR2 scenarios, no
    semantic match, exact-head QA and standing policy. No update/activation,
    no retries and no creation without a permanent title reservation.
    """
    from .writer import _execute_entry
    from .catalog import validate_entry
    from .verify_live_write import verify_persisted_write

    dispatched = False
    try:
        if (type(event_key) is not str
                or re.fullmatch(r"ckr6-learning-v1:[a-f0-9]{64}", event_key) is None
                or type(request_id) is not str
                or request_id != enrollment_request_id(event_key)
                or type(expected_digest) is not str or _DIGEST.fullmatch(expected_digest) is None
                or type(verified_draft) is not dict or type(head) is not str
                or _SHA.fullmatch(head) is None or current_main() != head):
            return "learning-publication-blocked"
        canonical_source = notion_id(source_id)
        if canonical_source != notion_id(client.source_id):
            return "learning-publication-blocked"
        validated = validate_entry({"target_lesson_id": None, "properties": verified_draft})
        if reviewed_entry_digest(validated) != expected_digest:
            return "learning-publication-blocked"
        from .relevance_qualification import reviewed_reader_contract
        if not reviewed_reader_contract(verified_draft):
            return "learning-publication-blocked"
        if policy != canonical_source + _POLICY_SUFFIX:
            return "learning-publication-blocked"
        staged = read_staged(event_key)
        if (type(staged) is not dict or staged.get("repository") != REPOSITORY
                or staged.get("publication_authorized") is not False
                or staged.get("activation_authorized") is not False
                or type(staged.get("assignment_id")) is not str
                or type(staged.get("issue_number")) is not int
                or type(staged.get("pr_number")) is not int
                or type(staged.get("head_sha")) is not str
                or staged.get("outcome", {}).get("status") != "reusable-new"):
            return "learning-publication-blocked"

        def recheck(source):
            if (source != canonical_source or current_main() != head
                    or main_is_protected() is not True
                    or read_staged(event_key) != staged
                    or grant_is_current(event_key, staged, head, canonical_source,
                                        expected_digest) is not True):
                raise WriteBlocked("auto-staged-create-not-admitted")

        recheck(canonical_source)
        dispatched = True
        result = _execute_entry(
            client, request_id=request_id, draft_lesson=verified_draft,
            reserve_draft=lambda source: (recheck(source), client.reserve_create(request_id)),
            require_reader_contract=True, before_draft_create=recheck,
        )
        if result.get("create_receipt_recovered") is True:
            return "learning-publication-unconfirmed"
        status = result.get("status")
        if status not in ("persisted", "unchanged"):
            return ("learning-publication-blocked"
                    if status in ("blocked", "conflict")
                    else "learning-publication-unconfirmed")
        # An unchanged result can only settle a lost receipt after a separate
        # exact-page read confirms the full original protected draft. It is not
        # a claim that this invocation caused the original Notion write.
        check = verify_persisted_write(
            result, reader_factory, expected_request_id=request_id,
            expected_source_id=canonical_source, require_dormant=True,
            require_reader_compatible=True, verified_novel_draft=verified_draft,
        )
        reused = status == "unchanged"
        if reused:
            if check.get("independent_existing_state_verified") is not True:
                return "learning-publication-unconfirmed"
        elif check.get("independent_readback_verified") is not True:
            return "learning-publication-unconfirmed"
        receipt = {field: result[field] for field in ("page_id", "lesson_id", "revision")}
        receipt.update(source_id=canonical_source, request_id=request_id,
                       content_digest=expected_digest, runtime_head=head,
                       existing=reused, write_attempts=result["write_attempts"],
                       recovered_identity=result.get("create_receipt_recovered") is True,
                       write_causality_established=False)
        if record_verified(event_key, receipt) is not True:
            return "learning-publication-unconfirmed"
        return "learning-existing-lesson-verified" if reused else "learning-publication-verified"
    except Exception:
        return "learning-publication-unconfirmed" if dispatched else "learning-publication-blocked"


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
        event = json.loads(raw, object_pairs_hook=_unique_manifest_fields)
        checkout = _git("rev-parse", "--verify", "HEAD")
        if type(event) is not dict or checkout.returncode != 0:
            raise WriteBlocked("auto-context-untrusted")
        key, digest = select_request(event, os.environ, checkout_sha=checkout.stdout.decode("ascii").strip(),
                             read_manifest=_read_manifest, is_ancestor=lambda before, after:
                             _git("merge-base", "--is-ancestor", before, after).returncode == 0)
        if args.phase == "admit":
            _verify_publishable_create(key, digest)
        receipt = {"status": "admitted", "reason_code": "reviewed-main-enrollment", "write_attempts": 0}
        if args.phase == "execute":
            from .live import LiveLessonsClient
            from .verify_live_write import verify_persisted_write
            head = os.environ["GITHUB_SHA"]
            if _main_sha() != head:
                raise WriteBlocked("auto-main-moved")
            client = LiveLessonsClient(key)
            policy = os.environ.get("AGENT_OS_AUTO_DRAFT_SOURCE_POLICY", "")
            if policy != client.source_id + _POLICY_SUFFIX:
                raise WriteBlocked("auto-draft-defaults-unverified")
            receipt = {"status": "uncertain", "reason_code": "execution-incomplete", "write_attempts": 1}
            if not _save_receipt(args.receipt, receipt):
                return 1
            result = publish_reviewed_create(key, expected_digest=digest, head=head,
                                             policy=policy, client=client, current_main=_main_sha)
            _verify_create_entry(entry_for(key), digest)
            verification = verify_persisted_write(
                result, LiveLessonsClient, expected_request_id=key, require_dormant=True,
                require_reader_compatible=True, include_dormant_binding=True,
            )
            receipt = {name: result.get(name) for name in ("status", "reason_code", "write_attempts", "lesson_id")}
            receipt["verification"] = verification["status"]
            if receipt["status"] == "persisted" and receipt["verification"] == "verified-current-state":
                try:
                    from .activation_intent import prepare_activation_intent

                    intent = prepare_activation_intent(
                        request_id=key, reviewed_digest=digest, source_id=client.source_id,
                        receipt=result, verification=verification,
                    )
                except Exception:
                    # An advisory handoff failure cannot erase durable write evidence.
                    intent = None
                # The run receipt may be uploaded publicly. Only a bounded
                # disposition leaves this process, never a targeting token.
                receipt["activation_disposition"] = (
                    "standing-activation-authorization-required" if intent is not None
                    else "activation-intent-unverified"
                )
            if receipt["status"] == "persisted" and receipt["verification"] != "verified-current-state":
                receipt.update(status="uncertain", reason_code="independent-readback-unconfirmed")
            elif receipt["status"] == "unchanged" and receipt["verification"] != "no-new-write":
                # A replay cannot certify a row this route may not report as a draft.
                receipt.update(status="blocked", reason_code=verification["reason_code"])
            if result.get("create_receipt_recovered") is True:
                receipt["create_receipt_recovered"] = True
            if result.get("create_reservation_acquired") is True and receipt["status"] != "persisted":
                receipt["create_reservation_acquired"] = True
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
