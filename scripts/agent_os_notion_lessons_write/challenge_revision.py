"""Trusted bridge: CKR2 private review -> existing #3305 owner-command update.

This module does not accept a model-owned approval or Notion credential.
A canonical GitHub owner comment authorizes the exact reviewed catalog entry;
an independently reread private challenge binds the original lesson/revision.
The existing guarded writer performs the only possible Notion PATCH, followed
by its immediate GET and the existing independent verifier's separate GET.
An atomic permanent journal claim forbids replaying an ambiguous PATCH.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from typing import Any
import re

from .admission import (AdmittedRequest, WriteBlocked, is_owner, _get,
                        REPOSITORY, REPOSITORY_ID, WORKFLOW_REF)
from .catalog import LESSON_ID, entry_for
from .live import DATA_SOURCE_ENV, LessonsReadback, LiveLessonsClient
from .verify_live_write import verify_persisted_write
from .writer import (_create_protected_fields_safe, _duplicate_sources,
                     _find_lesson_id, _lesson_id, _page, _values, execute)

# Owner can delete/edit the source comment to revoke before the PATCH.
# No indefinitely valid "autowrite" switch is accepted.
GRANT_LIFETIME = timedelta(hours=24)
_GUIDANCE_FIELD = "What To Do Next Time"


def _result(status: str, reason: str, *, attempts: int = 0,
            verified: bool = False) -> dict[str, object]:
    # Safe to include in a public aggregate. NEVER include private lesson text.
    return {"status": status, "reason_code": reason,
            "write_attempts": attempts, "readback_verified": verified,
            "activation_authorized": False, "usage_count_authorized": False}


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")).hexdigest()


CHALLENGE_WRITE_COMMAND = "/agent-os lesson-challenge-write "


def _owner_grant(event: dict, *, context: dict, now: datetime,
                 slot: str, proposal: dict) -> AdmittedRequest:
    """Live authenticated owner comment, distinct from the #3305 workflow trigger.

    This special command is NOT accepted by the existing 'notion-write'
    Actions job. It authorizes only the private-host bridge, with a complete
    source-owned catalog entry and the same guarded writer underneath.
    """
    try:
        if (type(event) is not dict or event.get("action") != "created"
                or context.get("event_name") != "issue_comment"
                or context.get("ref") != "refs/heads/main"
                # Private-host bridge: no Actions context is required, but a
                # supplied workflow/run context must be the canonical one
                # (admission.py equivalence; a rerun never re-arms a grant).
                or context.get("workflow_ref") not in (None, "", WORKFLOW_REF)
                or context.get("run_attempt") not in (None, "", "1")
                or (event.get("repository", {}).get("full_name"),
                    event.get("repository", {}).get("id")) != (REPOSITORY, REPOSITORY_ID)):
            raise WriteBlocked("challenge-grant-invalid-transport")
        issue = event["issue"]
        comment = event["comment"]
        if (type(issue.get("number")) is not int or issue["number"] < 1
                or issue["number"] != proposal.get("issue_number")
                or "pull_request" in issue
                or type(comment.get("id")) is not int or comment["id"] < 1
                or not is_owner(comment.get("user", {}))
                or comment.get("created_at") != comment.get("updated_at")):
            raise WriteBlocked("challenge-grant-invalid-owner-comment")
        body = comment.get("body")
        if type(body) is not str or not body.startswith(CHALLENGE_WRITE_COMMAND) or len(body) > 512:
            raise WriteBlocked("challenge-grant-invalid-owner-command")
        parts = body[len(CHALLENGE_WRITE_COMMAND):].split(" ")
        if len(parts) != 5 or parts[0] != slot or parts[1] != _digest(proposal):
            raise WriteBlocked("challenge-grant-binding-invalid")
        request_id, lesson_id, revision = parts[2:]
        if (re.fullmatch("[a-z0-9][a-z0-9-]{0,79}", request_id) is None
                or LESSON_ID.fullmatch(lesson_id) is None
                or revision != proposal.get("source_revision")):
            raise WriteBlocked("challenge-grant-scope-invalid")
        # Use the canonical GitHub account and exact immutable comment, not an
        # actor, body, source URL or approval asserted by the model.
        canonical_issue = _get("/issues/" + str(issue["number"]))
        canonical = _get("/issues/comments/" + str(comment["id"]))
        if (canonical_issue.get("number") != issue["number"]
                or "pull_request" in canonical_issue
                or canonical.get("issue_url") != (
                    "https://api.github.com/repos/" + REPOSITORY
                    + "/issues/" + str(issue["number"]))
                or canonical.get("body") != body
                or canonical.get("id") != comment["id"]
                or canonical.get("created_at") != comment["created_at"]
                or canonical.get("updated_at") != comment["updated_at"]
                or not is_owner(canonical.get("user", {}))):
            raise WriteBlocked("challenge-grant-owner-comment-changed")
        created = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00"))
        if (created.tzinfo is None or now.tzinfo is None
                or created > now + timedelta(minutes=1)
                or now > created + GRANT_LIFETIME):
            raise WriteBlocked("challenge-grant-expired")
    except WriteBlocked:
        raise
    except Exception:
        raise WriteBlocked("challenge-owner-grant-unverified") from None
    return AdmittedRequest(comment["id"], lesson_id, revision,
                           request_id, issue["number"])


def _source(client: Any, *, lesson_id: str, source_revision: str | None,
            source_refs: tuple[str, ...], require_dormant: bool) -> tuple[str, str, str, str]:
    """Read the unique canonical Notion source record and original text."""
    source_id = client.verify_binding()
    match = LESSON_ID.fullmatch(lesson_id)
    if match is None:
        raise WriteBlocked("challenge-lesson-identity-invalid")
    row = _find_lesson_id(client, source_id, lesson_id)
    if row is None:
        raise WriteBlocked("challenge-lesson-missing")
    page_id = _page(row, source_id)
    current = client.get_page(page_id)
    _page(current, source_id, page_id)
    if _lesson_id(current) != lesson_id:
        raise WriteBlocked("challenge-lesson-identity-invalid")
    if source_revision is not None and current["last_edited_time"] != source_revision:
        raise WriteBlocked("challenge-source-revision-stale")
    if require_dormant and not _create_protected_fields_safe(current, require_new=True):
        raise WriteBlocked("challenge-dormant-state-required")
    primary, supporting = _duplicate_sources(current)
    if (not source_refs or
            not set(source_refs).issubset({primary} | set(supporting))):
        raise WriteBlocked("challenge-source-provenance-mismatch")
    original = _values(current, (_GUIDANCE_FIELD,))[_GUIDANCE_FIELD]
    return page_id, source_id, original, current["last_edited_time"]


def private_review_preview(journal, slot: str, *, source_reader) -> dict:
    """Owner-private exact before/after diff; never a public worker receipt.

    The source_reader has only canonical Notion read methods. If the original
    revision changed, refuse to display it as an approvable current diff.
    """
    review = journal.read_lesson_challenge(slot)
    if review is None:
        raise WriteBlocked("challenge-review-missing")
    proposal = review["proposal"]
    refs = proposal.get("canonical_github_refs")
    if (proposal.get("currentness") != "current"
            or type(refs) is not list or not refs
            or type(proposal.get("proposed_guidance")) is not str
            or not proposal["proposed_guidance"].strip()):
        raise WriteBlocked("challenge-preview-not-current")
    page_id, source_id, original, _revision = _source(
        source_reader, lesson_id=proposal["lesson_id"],
        source_revision=proposal["source_revision"],
        source_refs=tuple(refs), require_dormant=False,
    )
    # The private host retains the text; it must not be added to public CI
    # diagnostics, GitHub approval comments or model-delivery receipts.
    return {
        "private_only": True, "challenge_slot": slot,
        "proposal_sha256": _digest(proposal),
        "lesson_id": proposal["lesson_id"], "source_revision": proposal["source_revision"],
        "source_preview_digest": proposal.get("source_preview_digest"),
        "source_id": source_id, "page_id": page_id,
        "review_status": review["review_status"],
        "source_refs": refs,
        "before": {_GUIDANCE_FIELD: original},
        "after": {_GUIDANCE_FIELD: proposal["proposed_guidance"]},
        "changed": original != proposal["proposed_guidance"],
    }


def verify_review_comment(slot: str, proposal: dict, reviewer: str, *,
                          decision: str, now: datetime) -> str:
    # The review comment must sit on the proposal's own issue (F6).
    """Live GitHub owner attestation for the exact private challenge digest."""
    match = re.fullmatch("github-comment:([1-9][0-9]*)", reviewer) if type(reviewer) is str else None
    if match is None:
        raise WriteBlocked("challenge-owner-review-unverified")
    comment_id = int(match.group(1))
    body = ("/agent-os lesson-review " + slot + " " + _digest(proposal)
            + " " + decision)
    try:
        comment = _get("/issues/comments/" + str(comment_id))
        issue_url = comment.get("issue_url")
        if (type(issue_url) is not str
                or not issue_url.startswith("https://api.github.com/repos/" + REPOSITORY + "/issues/")):
            raise WriteBlocked("challenge-review-wrong-issue")
        issue_number = issue_url.rsplit("/", 1)[1]
        if (re.fullmatch("[1-9][0-9]*", issue_number) is None
                or int(issue_number) != proposal.get("issue_number")):
            raise WriteBlocked("challenge-review-bad-issue-identity")
        issue = _get("/issues/" + issue_number)
        created = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00"))
        valid = (comment.get("id") == comment_id
                 and comment.get("body") == body
                 and is_owner(comment.get("user", {}))
                 and comment.get("created_at") == comment.get("updated_at")
                 and issue.get("number") == int(issue_number)
                 and "pull_request" not in issue
                 and created.tzinfo is not None
                 and created <= now + timedelta(minutes=1)
                 and now <= created + GRANT_LIFETIME)
    except WriteBlocked:
        raise
    except Exception:
        raise WriteBlocked("challenge-owner-review-unverified") from None
    if not valid:
        raise WriteBlocked("challenge-owner-review-unverified")
    return reviewer


def decide_from_owner_review_comment(
    journal, slot: str, *, comment_id: int, decision: str,
    now: datetime | None = None,
) -> str:
    """Authenticated, revocable review-only approval/rejection.

    Owner comments are private *references*: never copy the challenge text to
    public GitHub. This function is called only by a protected review consumer.
    """
    if decision not in ("approved", "rejected", "revoked"):
        raise WriteBlocked("challenge-review-command-invalid")
    review = journal.read_lesson_challenge(slot)
    if review is None:
        raise WriteBlocked("challenge-review-missing")
    reviewer = "github-comment:" + str(comment_id)
    now = datetime.now(timezone.utc) if now is None else now
    verify_review_comment(slot, review["proposal"], reviewer,
                          decision=decision, now=now)
    try:
        return journal.decide_lesson_challenge(
            slot, expected_proposal_sha256=_digest(review["proposal"]),
            decision=decision, reviewer=reviewer,
        )
    except Exception:
        raise WriteBlocked("challenge-review-write-unconfirmed") from None


def _proposal_valid(proposal: object) -> bool:
    return (type(proposal) is dict
            and proposal.get("review_required") is True
            and proposal.get("notion_write_authorized") is False
            and proposal.get("activation_authorized") is False
            and proposal.get("repository") == REPOSITORY
            and type(proposal.get("issue_number")) is int
            and proposal["issue_number"] >= 1
            and type(proposal.get("lesson_id")) is str
            and LESSON_ID.fullmatch(proposal["lesson_id"]) is not None
            and proposal.get("source_authority") == "advisory-only"
            and proposal.get("currentness") == "current"
            and type(proposal.get("source_preview_digest")) is str
            and re.fullmatch("[0-9a-f]{64}", proposal["source_preview_digest"]) is not None
            and proposal.get("execution_authorized") is False
            and proposal.get("github_writes_authorized") is False
            and type(proposal.get("canonical_github_refs")) is list
            and bool(proposal["canonical_github_refs"])
            and all(type(ref) is str for ref in proposal["canonical_github_refs"])
            and type(proposal.get("proposed_guidance")) is str
            and bool(proposal["proposed_guidance"].strip()))


def _independent_client(independent_factory, request_id: str, writer_client=None):
    """Distinct read-only reader; never the writer object/credential (F7).

    The default is the canonical read adapter (``LessonsReadback``), which
    holds no Notion mutation token, not a second ``LiveLessonsClient``.
    """
    factory = independent_factory or (
        lambda _request_id: LessonsReadback(os.environ.get(DATA_SOURCE_ENV, "")))
    reader = factory(request_id)
    writer_token = getattr(writer_client, "_token", None)
    if reader is writer_client or (
            writer_token and getattr(reader, "_token", None) == writer_token):
        raise WriteBlocked("challenge-independent-reader-not-distinct")
    return reader


def _audit(proposal: dict, *, page_id: str, source_id: str, refs: tuple,
           original: str | None, proposed: str, comment_id: int,
           policy: str, reconciled: bool = False) -> dict:
    # source_preview_digest is bound into the audit and checked for
    # consistency on replay/reconciliation. It cannot be recomputed at
    # publish time: the preview digest covers packet fields (title,
    # ecosystem, applicability) that the publish interface does not carry.
    return {
        "proposal_sha256": _digest(proposal), "lesson_id": proposal["lesson_id"],
        "original_revision": proposal["source_revision"],
        "source_preview_digest": proposal["source_preview_digest"],
        "page_id": page_id, "source_id": source_id,
        "source_refs": list(refs),
        "before": {_GUIDANCE_FIELD: original},
        "after": {_GUIDANCE_FIELD: proposed},
        "owner_comment_id": comment_id,
        "dormant_required": policy == "preauthorized",
        "reconciled": reconciled,
    }


def _recorded_replay(journal, slot: str, proposal: dict, prior: dict, *,
                     policy: str, independent_factory) -> dict[str, object]:
    """Read-only replay of a recorded update; authorizes no write (F5).

    No fresh 24h review/grant is required: the recorded audit plus an
    independent exact-page readback are the evidence. First publish still
    requires a fresh review and grant.
    """
    receipt, audit = prior.get("receipt"), prior.get("audit")
    refs = tuple(proposal["canonical_github_refs"])
    if (type(receipt) is not dict or type(audit) is not dict
            or audit.get("proposal_sha256") != _digest(proposal)
            or audit.get("lesson_id") != proposal["lesson_id"]
            or audit.get("original_revision") != proposal["source_revision"]
            or audit.get("source_preview_digest", proposal["source_preview_digest"])
                != proposal["source_preview_digest"]
            or audit.get("page_id") != receipt.get("page_id")
            or type(audit.get("source_id")) is not str
            or audit.get("source_refs") != list(refs)
            or audit.get("after") != {_GUIDANCE_FIELD: proposal["proposed_guidance"]}):
        raise WriteBlocked("challenge-update-replay-conflict")
    reader = _independent_client(independent_factory, prior["request_id"])
    proof = verify_persisted_write(
        receipt, lambda _request_id: reader,
        expected_request_id=prior["request_id"],
        require_independent_read=True, expected_source_id=audit["source_id"],
        require_dormant=(policy == "preauthorized"),
    )
    if (proof.get("read_performed") is not True
            or (receipt.get("status") == "persisted"
                and proof.get("status") != "verified-current-state")
            or (receipt.get("status") == "unchanged"
                and proof.get("status") != "no-new-write")):
        raise WriteBlocked("challenge-update-replay-readback-unconfirmed")
    page_id, source_id, guidance, _revision = _source(
        reader, lesson_id=proposal["lesson_id"],
        source_revision=receipt.get("revision"), source_refs=refs,
        require_dormant=(policy == "preauthorized"),
    )
    if (page_id != audit["page_id"] or source_id != audit["source_id"]
            or guidance != proposal["proposed_guidance"]):
        raise WriteBlocked("challenge-update-replay-readback-unconfirmed")
    return _result("verified-existing", "verified-existing", verified=True)


def _reconcile_claimed(journal, slot: str, proposal: dict, prior: dict, *,
                       policy: str, independent_factory) -> dict[str, object] | None:
    """Record a claimed-but-unrecorded update iff the exact page already
    carries the approved text/provenance at a new revision (F4).

    Read-only: never PATCHes. Any mismatch or unreadable page returns
    ``None`` and the claim stays uncertain, fail-closed.
    """
    try:
        entry = entry_for(prior["request_id"])
        proposed = entry["properties"]
        if (entry["target_lesson_id"] != proposal["lesson_id"]
                or set(proposed) != {_GUIDANCE_FIELD}
                or proposed[_GUIDANCE_FIELD] != proposal["proposed_guidance"]):
            return None
        refs = tuple(proposal["canonical_github_refs"])
        reader = _independent_client(independent_factory, prior["request_id"])
        page_id, source_id, guidance, revision = _source(
            reader, lesson_id=proposal["lesson_id"], source_revision=None,
            source_refs=refs, require_dormant=(policy == "preauthorized"),
        )
        if guidance != proposed[_GUIDANCE_FIELD] or revision == prior["original_revision"]:
            return None
        receipt = {
            "request_id": prior["request_id"], "status": "persisted",
            "write_attempts": 1, "readback_verified": True,
            "reason_code": "challenge-update-reconciled",
            "page_id": page_id, "lesson_id": proposal["lesson_id"],
            "revision": revision,
        }
        proof = verify_persisted_write(
            receipt, lambda _request_id: reader,
            expected_request_id=prior["request_id"],
            require_independent_read=True, expected_source_id=source_id,
            require_dormant=(policy == "preauthorized"),
        )
        if (proof.get("read_performed") is not True
                or proof.get("status") != "verified-current-state"):
            return None
        journal.record_challenge_update(
            slot, receipt=receipt,
            audit=_audit(proposal, page_id=page_id, source_id=source_id,
                         refs=refs, original=None,
                         proposed=proposed[_GUIDANCE_FIELD],
                         comment_id=prior["comment_id"], policy=policy,
                         reconciled=True),
        )
        return _result("verified-existing", "challenge-update-reconciled",
                       attempts=1, verified=True)
    except Exception:
        return None


def publish_approved_challenge(
    journal, slot: str, event: dict, *, context: dict,
    policy: str = "off", client_factory=None, independent_factory=None,
    now: datetime | None = None,
) -> dict[str, object]:
    """One explicit, externally authorized update; retry is read-only.

    The trusted publisher owns these ports. A model, worker or public webhook
    must not be able to supply client factories, the private journal or policy.
    An owner-authenticated GitHub comment is checked again at the PATCH
    boundary, so local review_status alone never grants authority.

    Claim lifecycle (F4): a proven zero-write refusal releases the claim
    for a fresh grant; an ambiguous outcome (a PATCH may have committed)
    keeps the claim permanently and is resolved only by read-only
    reconciliation or recorded replay, never by a second PATCH.
    """
    if policy not in ("ask-owner", "preauthorized"):
        return _result("blocked", "challenge-update-policy-off")
    now = datetime.now(timezone.utc) if now is None else now
    claimed = False
    expected: dict = {}
    try:
        review = journal.read_lesson_challenge(slot)
        if review is None or review.get("review_status") != "approved":
            raise WriteBlocked("challenge-review-not-approved")
        proposal = review["proposal"]
        if not _proposal_valid(proposal):
            raise WriteBlocked("challenge-source-unverified")
        prior = journal.read_challenge_update(slot)
        if prior is not None and prior.get("state") == "recorded":
            return _recorded_replay(journal, slot, proposal, prior,
                                    policy=policy,
                                    independent_factory=independent_factory)
        if prior is not None and prior.get("state") == "claimed":
            reconciled = _reconcile_claimed(
                journal, slot, proposal, prior, policy=policy,
                independent_factory=independent_factory)
            if reconciled is not None:
                return reconciled
            return _result("uncertain", "challenge-update-claim-uncertain",
                           attempts=1)
        verify_review_comment(slot, proposal, review.get("reviewer"),
                              decision="approved", now=now)
        refs = tuple(proposal["canonical_github_refs"])
        request = _owner_grant(event, context=context, now=now,
                               slot=slot, proposal=proposal)
        entry = entry_for(request.request_id)
        proposed = entry["properties"]
        if (entry["target_lesson_id"] != proposal["lesson_id"]
                or request.expected_lesson_id != proposal["lesson_id"]
                or request.expected_revision != proposal["source_revision"]
                or set(proposed) != {_GUIDANCE_FIELD}
                or proposed[_GUIDANCE_FIELD] != proposal["proposed_guidance"]):
            raise WriteBlocked("challenge-grant-scope-mismatch")
        expected = {"comment_id": request.comment_id,
                    "request_id": request.request_id,
                    "original_revision": request.expected_revision}
        client = (client_factory or LiveLessonsClient)(request.request_id)
        reader = _independent_client(independent_factory, request.request_id,
                                     writer_client=client)
        page_id, source_id, original, _revision = _source(
            client, lesson_id=proposal["lesson_id"],
            source_revision=proposal["source_revision"], source_refs=refs,
            require_dormant=(policy == "preauthorized"),
        )
        if original == proposed[_GUIDANCE_FIELD]:
            raise WriteBlocked("challenge-no-diff-to-publish")

        # This is the durable one-use claim, BEFORE the possible external PATCH.
        state = journal.claim_challenge_update_once(slot, **expected)
        if state != "claimed":
            return _result("uncertain", "challenge-update-claim-uncertain", attempts=1)
        claimed = True

        def recheck() -> None:
            updated = journal.read_lesson_challenge(slot)
            if (updated is None or updated.get("review_status") != "approved"
                    or _digest(updated.get("proposal")) != _digest(proposal)):
                raise WriteBlocked("challenge-review-revoked")
            verify_review_comment(slot, proposal, updated.get("reviewer"),
                                  decision="approved", now=datetime.now(timezone.utc))
            current_grant = _owner_grant(
                event, context=context, now=datetime.now(timezone.utc),
                slot=slot, proposal=proposal,
            )
            if current_grant != request:
                raise WriteBlocked("challenge-owner-grant-changed")

        # The sole PATCH implementation and its in-process page GET remain
        # in the existing bounded #3305 writer.
        receipt = execute(request, client, recheck_update_approval=recheck)
        if (type(receipt) is dict
                and receipt.get("status") in ("blocked", "conflict")
                and type(receipt.get("write_attempts")) is int
                and receipt["write_attempts"] == 0):
            # Proven zero-write refusal (revoked/stale/page-changed/schema):
            # release the claim so a fresh grant can retry exactly once.
            reason = receipt.get("reason_code")
            if type(reason) is not str or re.fullmatch(
                    "[a-z][a-z0-9-]{0,79}", reason) is None:
                reason = "challenge-update-unavailable"
            journal.release_challenge_update_claim(slot, **expected, reason=reason)
            claimed = False
            return _result("blocked", reason, attempts=0)
        if (type(receipt) is not dict
                or receipt.get("status") not in ("persisted", "unchanged")
                or receipt.get("page_id") != page_id
                or receipt.get("lesson_id") != proposal["lesson_id"]):
            return _result("uncertain", "challenge-update-writer-unconfirmed", attempts=1)

        proof = verify_persisted_write(
            receipt, lambda _request_id: reader,
            expected_request_id=request.request_id,
            require_independent_read=True, expected_source_id=source_id,
            require_dormant=(policy == "preauthorized"),
        )
        if (proof.get("read_performed") is not True
                or (receipt["status"] == "persisted" and proof.get("status") != "verified-current-state")
                or (receipt["status"] == "unchanged" and proof.get("status") != "no-new-write")):
            return _result("uncertain", "challenge-update-readback-unconfirmed", attempts=1)
        journal.record_challenge_update(
            slot, receipt={
                key: receipt.get(key) for key in (
                    "request_id", "status", "write_attempts", "readback_verified",
                    "reason_code", "page_id", "lesson_id", "revision")
            }, audit=_audit(proposal, page_id=page_id, source_id=source_id,
                            refs=refs, original=original,
                            proposed=proposed[_GUIDANCE_FIELD],
                            comment_id=request.comment_id, policy=policy),
        )
        return _result("verified-write" if receipt["status"] == "persisted"
                       else "verified-existing",
                       "independent-exact-readback-confirmed", attempts=receipt["write_attempts"],
                       verified=True)
    except WriteBlocked as exc:
        return _result("uncertain" if claimed else "blocked", str(exc),
                       attempts=1 if claimed else 0)
    except Exception:
        return _result("uncertain" if claimed else "blocked",
                       "challenge-update-unavailable", attempts=1 if claimed else 0)
