"""Compose verified CKR6 learning with the existing governed Notion writer.

This module does not grant permission, create a new writer or activate a lesson.
Only a protected publisher may hold the Notion write credential.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable, Mapping

_EVENT = re.compile(r"ckr6-learning-v1:[a-f0-9]{64}\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_POLICY = re.compile(r"[A-Za-z0-9_.:-]{8,128}\Z")


@dataclass(frozen=True, slots=True)
class ProtectedPublicationConfig:
    main_sha: str
    source_id: str
    draft_defaults_policy: str
    policy_revision: str
    enabled: bool = False

    def __post_init__(self) -> None:
        if (type(self.main_sha) is not str or not _SHA.fullmatch(self.main_sha)
                or type(self.source_id) is not str
                or type(self.draft_defaults_policy) is not str
                or type(self.policy_revision) is not str
                or not _POLICY.fullmatch(self.policy_revision)
                or type(self.enabled) is not bool):
            raise ValueError("learning-publication-config-invalid")
        compact = self.source_id.replace("-", "")
        if len(compact) != 32 or not re.fullmatch(r"[a-fA-F0-9]{32}", compact):
            raise ValueError("learning-publication-source-invalid")
        normalized = (f"{compact[:8]}-{compact[8:12]}-{compact[12:16]}-"
                      f"{compact[16:20]}-{compact[20:]}").lower()
        if (self.source_id.lower() != normalized
                or self.draft_defaults_policy != normalized + ":new-surface-off-v1"):
            raise ValueError("learning-publication-defaults-unverified")


def load_protected_publication_config(env: Mapping[str, str]) -> ProtectedPublicationConfig:
    """Read protected values. Environment values are not write authorization."""
    state = env.get("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    if state not in ("true", "false"):
        raise ValueError("learning-publication-switch-invalid")
    return ProtectedPublicationConfig(
        main_sha=env.get("AGENT_OS_LEARNING_MAIN_SHA", ""),
        source_id=env.get("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", ""),
        draft_defaults_policy=env.get("AGENT_OS_AUTO_DRAFT_SOURCE_POLICY", ""),
        policy_revision=env.get("AGENT_OS_LEARNING_POLICY_REVISION", ""),
        enabled=state == "true",
    )


def bind_private_journal_wake(journal):
    """Acknowledge only an existing private durable staging record, never a write."""
    read = getattr(journal, "read_staged_learning", None)
    if not callable(read):
        raise ValueError("learning-journal-port-unbound")

    def acknowledge(event_key):
        if type(event_key) is not str or _EVENT.fullmatch(event_key) is None:
            return False
        try:
            staged = read(event_key)
            return (type(staged) is dict
                    and staged.get("publication_authorized") is False
                    and staged.get("activation_authorized") is False)
        except Exception:
            return False
    return acknowledge


def connect_trusted_host(service, *, read_verified_outcome: Callable,
                         enqueue_durable: Callable):
    """Wire existing protected host post-task learning hook; worker has no token.

    The enqueue callback accepts an opaque event key and must acknowledge only
    after durable staging. Recovery scans the existing private journal.
    """
    if not callable(read_verified_outcome) or not callable(enqueue_durable):
        raise ValueError("learning-connection-port-unbound")

    def wake(event_key, _host_staged_reader):
        if type(event_key) is not str or _EVENT.fullmatch(event_key) is None:
            return "learning-publication-blocked"
        try:
            if enqueue_durable(event_key) is True:
                return "learning-publication-queued"
        except Exception:
            pass
        return "learning-publication-unconfirmed"

    return service.host(read_verified_learning_outcome=read_verified_outcome,
                        publish_learning_event=wake)


def consume_protected_event(
    config: ProtectedPublicationConfig, event_key: str, *,
    read_staged: Callable, current_main: Callable, main_is_protected: Callable,
    policy_is_current: Callable, grant_is_current: Callable,
    read_reviewed_manifest: Callable, client_factory: Callable,
    reader_factory: Callable, record_verified: Callable,
) -> str:
    """Bridge to the EXISTING single-create publisher, only after protected reads.

    policy_is_current is an independent revocation check; grant_is_current
    authenticates the exact assignment/head/evidence. Both are rechecked by
    the existing publisher at the Notion mutation boundary.
    """
    if type(event_key) is not str or _EVENT.fullmatch(event_key) is None:
        return "learning-publication-blocked"
    if type(config) is not ProtectedPublicationConfig or not config.enabled:
        return "learning-publication-blocked"
    ports = (read_staged, current_main, main_is_protected, policy_is_current,
             grant_is_current, read_reviewed_manifest, client_factory,
             reader_factory, record_verified)
    if any(not callable(port) for port in ports):
        return "learning-publication-blocked"
    try:
        if (current_main() != config.main_sha or main_is_protected() is not True
                or policy_is_current(config.policy_revision, config.source_id) is not True):
            return "learning-publication-blocked"
        stage = read_staged(event_key)
        if (type(stage) is not dict or stage.get("publication_authorized") is not False
                or stage.get("activation_authorized") is not False
                or stage.get("repository") != "Blummer92/agent-os"
                or type(stage.get("assignment_id")) is not str or not stage["assignment_id"]
                or type(stage.get("issue_number")) is not int or stage["issue_number"] < 1
                or type(stage.get("pr_number")) is not int or stage["pr_number"] < 1
                or type(stage.get("head_sha")) is not str or _SHA.fullmatch(stage["head_sha"]) is None
                or type(stage.get("outcome")) is not dict):
            return "learning-publication-blocked"
        proposal = stage["outcome"].get("lesson_proposal")
        if (stage["outcome"].get("status") != "reusable-new"
                or type(proposal) is not dict or proposal.get("operation") != "create"
                or proposal.get("catalog_ready") is not True
                or type(proposal.get("catalog_entry_draft")) is not dict):
            return "learning-publication-blocked"
        from .auto_publish import reviewed_entry_digest, _manifest, publish_staged_reviewed_create
        digest = reviewed_entry_digest(proposal["catalog_entry_draft"])
        reviewed = _manifest(read_reviewed_manifest(config.main_sha))
        if sum(1 for pinned in reviewed.values() if pinned == digest) != 1:
            return "learning-publication-blocked"
        if read_staged(event_key) != stage:
            return "learning-publication-blocked"

        def checked_grant(key, candidate, head, source, checked_digest):
            return (policy_is_current(config.policy_revision, config.source_id) is True
                    and grant_is_current(key, candidate, head, source, checked_digest,
                                         config.policy_revision) is True)

        if checked_grant(event_key, stage, config.main_sha, config.source_id, digest) is not True:
            return "learning-publication-blocked"
        request_id = next(key for key, value in reviewed.items() if value == digest)
        client = client_factory(request_id)
        return publish_staged_reviewed_create(
            event_key, read_staged, head=config.main_sha, source_id=config.source_id,
            policy=config.draft_defaults_policy, client=client,
            read_reviewed_manifest=read_reviewed_manifest, current_main=current_main,
            main_is_protected=main_is_protected, grant_is_current=checked_grant,
            reader_factory=reader_factory, record_verified=record_verified,
        )
    except Exception:
        # A timed-out or uncertain provider write must never become PASS/retry.
        return "learning-publication-unconfirmed"


@dataclass(frozen=True, slots=True)
class VerifiedNovelQualification:
    """Protected QA-reader result; never sourced from a worker or journal dict.

    The producer must independently authenticate QA provenance, a *complete*
    existing-lesson set, original task/CKR6 receipt and exact current head.
    This typed value is not a publication grant.
    """

    event_key: str
    assignment_id: str
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    proposal_digest: str
    source_id: str
    independent_metadata: dict
    positive_requests: tuple
    hard_negative_requests: tuple
    existing_set_complete: bool


def consume_protected_novel_event(
    config: ProtectedPublicationConfig, event_key: str, *,
    read_staged: Callable, read_qualification: Callable,
    read_protected_sources: Callable, current_main: Callable,
    main_is_protected: Callable, policy_is_current: Callable,
    novel_policy_is_current: Callable, novel_grant_is_current: Callable,
    client_factory: Callable, reader_factory: Callable,
    record_verified: Callable,
) -> str:
    """Use one existing protected publisher for a qualified novel create.

    The standing *novel create* capability is separately revocable. Exact
    independent cases and a full previous-lesson read are mandatory. A missing
    existing catalog entry is NOT itself authorization for a new page.
    """
    if (type(config) is not ProtectedPublicationConfig or not config.enabled
            or type(event_key) is not str or _EVENT.fullmatch(event_key) is None):
        return "learning-publication-blocked"
    ports = (read_staged, read_qualification, read_protected_sources,
             current_main, main_is_protected, policy_is_current,
             novel_policy_is_current, novel_grant_is_current,
             client_factory, reader_factory, record_verified)
    if any(not callable(p) for p in ports):
        return "learning-publication-blocked"
    try:
        if (current_main() != config.main_sha or main_is_protected() is not True
                or policy_is_current(config.policy_revision, config.source_id) is not True):
            return "learning-publication-blocked"
        stage = read_staged(event_key)
        if (type(stage) is not dict or stage.get("publication_authorized") is not False
                or stage.get("activation_authorized") is not False
                or type(stage.get("outcome")) is not dict):
            return "learning-publication-blocked"
        proposal = stage["outcome"].get("lesson_proposal")
        if (type(proposal) is not dict
                or type(proposal.get("catalog_entry_draft")) is not dict):
            return "learning-publication-blocked"
        from .auto_publish import reviewed_entry_digest, publish_staged_novel_create
        # The independently verified digest binds to the original QA proposal,
        # before adding independently authored metadata and applicability.
        original_digest = reviewed_entry_digest(proposal["catalog_entry_draft"])
        verified = read_qualification(event_key)
        if (type(verified) is not VerifiedNovelQualification
                or verified.event_key != event_key
                or verified.assignment_id != stage.get("assignment_id")
                or verified.repository != stage.get("repository")
                or type(verified.issue_number) is not int
                or verified.issue_number != stage.get("issue_number")
                or type(verified.pr_number) is not int
                or verified.pr_number != stage.get("pr_number")
                or verified.head_sha != stage.get("head_sha")
                or verified.proposal_digest != original_digest
                or verified.source_id != config.source_id
                or verified.existing_set_complete is not True):
            return "learning-publication-blocked"
        files = read_protected_sources(config.main_sha)
        if (type(files) is not dict or set(files) !=
                {"catalog_source", "relevance_source", "manifest_bytes"}):
            return "learning-publication-blocked"
        from .reviewed_enrollment import prepare_reviewed_enrollment
        patch = prepare_reviewed_enrollment(
            event_key, stage, independent_metadata=verified.independent_metadata,
            positive_requests=verified.positive_requests,
            hard_negative_requests=verified.hard_negative_requests,
            **files,
        )
        # A novel proposal must have an independent standing create-only policy
        # for the exact final content, not simply a generic publication switch.
        if (novel_policy_is_current(config.policy_revision, config.source_id,
                                    patch.digest) is not True
                or read_staged(event_key) != stage
                or current_main() != config.main_sha):
            return "learning-publication-blocked"

        def checked_grant(key, candidate, head, source, digest):
            return (read_staged(event_key) == stage
                    and current_main() == config.main_sha
                    and policy_is_current(config.policy_revision, config.source_id) is True
                    and novel_policy_is_current(config.policy_revision, config.source_id,
                                                digest) is True
                    and novel_grant_is_current(key, candidate, head, source, digest,
                                               config.policy_revision) is True)

        if checked_grant(event_key, stage, config.main_sha, config.source_id,
                         patch.digest) is not True:
            return "learning-publication-blocked"
        client = client_factory(patch.request_id, patch.reviewed_draft)
        return publish_staged_novel_create(
            event_key, read_staged, request_id=patch.request_id,
            expected_digest=patch.digest, verified_draft=patch.reviewed_draft,
            head=config.main_sha, source_id=config.source_id,
            policy=config.draft_defaults_policy, client=client,
            current_main=current_main, main_is_protected=main_is_protected,
            grant_is_current=checked_grant, reader_factory=reader_factory,
            record_verified=record_verified,
        )
    except Exception:
        return "learning-publication-unconfirmed"
