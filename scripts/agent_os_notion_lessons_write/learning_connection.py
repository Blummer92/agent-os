"""Compose verified CKR6 learning with the existing governed Notion writer.

This module does not grant permission, create a new writer or activate a lesson.
Only a protected publisher may hold the Notion write credential.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Callable, Mapping

from .admission import REPOSITORY, WriteBlocked, notion_id

_EVENT = re.compile(r"ckr6-learning-v1:[a-f0-9]{64}\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_POLICY = re.compile(r"[A-Za-z0-9_.:-]{8,128}\Z")
_BLOCKED = "learning-publication-blocked"
_UNCONFIRMED = "learning-publication-unconfirmed"
_DISPOSITIONS = frozenset({
    _BLOCKED, _UNCONFIRMED, "learning-publication-verified", "learning-existing-lesson-verified",
})


def _commit_id(value):
    return type(value) is str and _SHA.fullmatch(value) is not None and value != "0" * 40


@dataclass(frozen=True, slots=True)
class ProtectedPublicationConfig:
    main_sha: str
    source_id: str
    draft_defaults_policy: str
    policy_revision: str
    enabled: bool = False

    def __post_init__(self) -> None:
        if (not _commit_id(self.main_sha) or type(self.draft_defaults_policy) is not str
                or type(self.policy_revision) is not str or not _POLICY.fullmatch(self.policy_revision)
                or type(self.enabled) is not bool):
            raise ValueError("learning-publication-config-invalid")
        try:
            normalized = notion_id(self.source_id)
        except WriteBlocked:
            raise ValueError("learning-publication-source-invalid") from None
        if self.source_id != normalized:
            raise ValueError("learning-publication-source-invalid")
        if self.draft_defaults_policy != normalized + ":new-surface-off-v1":
            raise ValueError("learning-publication-defaults-unverified")


def load_protected_publication_config(env: Mapping[str, str]) -> ProtectedPublicationConfig:
    """Read protected values. Environment values are not write authorization."""
    state = env.get("AGENT_OS_LEARNING_PUBLISH_ENABLED", "false")
    if type(state) is not str or state not in ("true", "false"):
        raise ValueError("learning-publication-switch-invalid")
    return ProtectedPublicationConfig(
        main_sha=env.get("AGENT_OS_LEARNING_MAIN_SHA", ""),
        source_id=env.get("AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID", ""),
        draft_defaults_policy=env.get("AGENT_OS_AUTO_DRAFT_SOURCE_POLICY", ""),
        policy_revision=env.get("AGENT_OS_LEARNING_POLICY_REVISION", ""),
        enabled=state == "true",
    )


def _event_key(key):
    return type(key) is str and _EVENT.fullmatch(key) is not None


def _valid_stage(stage):
    return (type(stage) is dict
            and stage.get("publication_authorized") is False
            and stage.get("activation_authorized") is False
            and type(stage.get("repository")) is str and stage["repository"] == REPOSITORY
            and type(stage.get("assignment_id")) is str and bool(stage["assignment_id"].strip())
            and type(stage.get("issue_number")) is int and stage["issue_number"] > 0
            and type(stage.get("pr_number")) is int and stage["pr_number"] > 0
            and _commit_id(stage.get("head_sha"))
            and type(stage.get("outcome")) is dict
            and type(stage["outcome"].get("status")) is str
            and bool(stage["outcome"]["status"]))


def _create_proposal(stage):
    if not _valid_stage(stage):
        raise WriteBlocked("learning-stage-invalid")
    outcome = stage["outcome"]
    proposal = outcome.get("lesson_proposal")
    if (outcome.get("status") != "reusable-new" or type(proposal) is not dict
            or proposal.get("operation") != "create" or proposal.get("catalog_ready") is not True
            or type(proposal.get("catalog_entry_draft")) is not dict):
        raise WriteBlocked("learning-proposal-invalid")
    entry = proposal["catalog_entry_draft"]
    if (set(entry) != {"target_lesson_id", "properties"} or entry["target_lesson_id"] is not None
            or type(entry["properties"]) is not dict):
        raise WriteBlocked("learning-proposal-invalid")
    return entry


def bind_private_journal_wake(journal):
    """Acknowledge only an existing private durable staging record, never a write."""
    read = getattr(journal, "read_staged_learning", None)
    if not callable(read):
        raise ValueError("learning-journal-port-unbound")

    def acknowledge(event_key):
        try:
            return _event_key(event_key) and _valid_stage(read(event_key))
        except Exception:
            return False
    return acknowledge


def connect_trusted_host(service, *, read_verified_outcome: Callable, enqueue_durable: Callable,
                         read_existing_lessons: Callable | None = None):
    """Bind the host's existing private staged reader and opaque-key wake ports."""
    host = getattr(service, "host", None)
    if not all(callable(port) for port in (host, read_verified_outcome, enqueue_durable)):
        raise ValueError("learning-connection-port-unbound")

    def wake(event_key, host_staged_reader=None):
        try:
            if (not _event_key(event_key) or not callable(host_staged_reader)
                    or not _valid_stage(host_staged_reader(event_key))):
                return _BLOCKED
        except Exception:
            return _BLOCKED
        try:
            if enqueue_durable(event_key) is True:
                return "learning-publication-queued"
        except Exception:
            pass
        return _UNCONFIRMED

    try:
        return host(read_verified_learning_outcome=read_verified_outcome, publish_learning_event=wake,
                    **({} if read_existing_lessons is None else {"read_existing_lessons": read_existing_lessons}))
    except Exception:
        raise ValueError("learning-host-bind-unavailable") from None


def _begin(config, key, read_staged, current_main, main_is_protected, policy_is_current, *ports):
    if (type(config) is not ProtectedPublicationConfig or not config.enabled or not _event_key(key)
            or not all(callable(p) for p in
                       (read_staged, current_main, main_is_protected, policy_is_current, *ports))
            or current_main() != config.main_sha or main_is_protected() is not True
            or policy_is_current(config.policy_revision, config.source_id) is not True):
        raise WriteBlocked("learning-publication-not-admitted")
    stage = deepcopy(read_staged(key))

    def read_bound(requested_key):
        # Re-read private state, but never expose or compare a shared mutable
        # object as the original baseline; even the grant gets its own copy.
        if requested_key == key:
            latest = deepcopy(read_staged(key))
            if latest == stage:
                return latest
        return None

    return stage, read_bound


def _checked_grant(config, key, stage, digest, read_bound, current_main,
                   policy_is_current, grant_is_current, novel_policy_is_current=None):
    def checked(candidate_key, candidate, head, source, expected_digest):
        if (type(candidate) is not dict or candidate != stage
                or any(type(value) is not str for value in (candidate_key, head, source, expected_digest))
                or (candidate_key, head, source, expected_digest) != (key, config.main_sha, config.source_id, digest)
                or read_bound(key) is None or current_main() != config.main_sha
                or policy_is_current(config.policy_revision, source) is not True
                or (novel_policy_is_current is not None
                    and novel_policy_is_current(config.policy_revision, source, digest) is not True)):
            return False
        return grant_is_current(key, deepcopy(stage), head, source, digest, config.policy_revision) is True

    if not checked(key, stage, config.main_sha, config.source_id, digest):
        raise WriteBlocked("learning-grant-unverified")
    return checked


def _client(client_factory, request_id, draft, source_id):
    """Both factories accept (reviewed request ID, novel properties or None)."""
    client = client_factory(request_id, deepcopy(draft))
    if notion_id(client.source_id) != source_id:
        raise WriteBlocked("learning-publication-source-mismatch")
    return client


def _disposition(value):
    return value if type(value) is str and value in _DISPOSITIONS else _UNCONFIRMED


def consume_protected_event(
    config: ProtectedPublicationConfig, event_key: str, *,
    read_staged: Callable, current_main: Callable, main_is_protected: Callable,
    policy_is_current: Callable, grant_is_current: Callable,
    read_reviewed_manifest: Callable, client_factory: Callable,
    reader_factory: Callable, record_verified: Callable,
) -> str:
    """Use the existing reviewed single-create publisher, with no worker credential."""
    dispatched = False
    try:
        stage, read_bound = _begin(
            config, event_key, read_staged, current_main, main_is_protected, policy_is_current,
            grant_is_current, read_reviewed_manifest, client_factory, reader_factory, record_verified,
        )
        entry = _create_proposal(stage)
        from .auto_publish import reviewed_entry_digest, _manifest, publish_staged_reviewed_create

        digest = reviewed_entry_digest(entry)
        manifest_raw = read_reviewed_manifest(config.main_sha)
        matches = [key for key, pinned in _manifest(manifest_raw).items() if pinned == digest]
        if len(matches) != 1:
            return _BLOCKED
        request_id, = matches

        def read_pinned_manifest(head):
            if head != config.main_sha:
                raise WriteBlocked("learning-reviewed-manifest-changed")
            latest = read_reviewed_manifest(head)
            if type(latest) is not bytes or latest != manifest_raw:
                raise WriteBlocked("learning-reviewed-manifest-changed")
            return manifest_raw

        checked = _checked_grant(config, event_key, stage, digest, read_bound, current_main,
                                 policy_is_current, grant_is_current)
        client = _client(client_factory, request_id, None, config.source_id)
        dispatched = True
        return _disposition(publish_staged_reviewed_create(
            event_key, read_bound, head=config.main_sha, source_id=config.source_id,
            policy=config.draft_defaults_policy, client=client,
            read_reviewed_manifest=read_pinned_manifest, current_main=current_main,
            main_is_protected=main_is_protected, grant_is_current=checked,
            reader_factory=reader_factory, record_verified=record_verified,
        ))
    except Exception:
        return _UNCONFIRMED if dispatched else _BLOCKED


@dataclass(frozen=True, slots=True)
class VerifiedNovelQualification:
    """Protected QA proof, not a publication grant; detach mutable metadata."""

    event_key: str
    assignment_id: str
    repository: str
    issue_number: int
    pr_number: int
    head_sha: str
    proposal_digest: str
    source_id: str
    independent_metadata: Mapping[str, object]
    positive_requests: tuple
    hard_negative_requests: tuple
    existing_set_complete: bool

    def __post_init__(self):
        if (not _event_key(self.event_key) or type(self.assignment_id) is not str
                or not self.assignment_id.strip() or type(self.repository) is not str
                or self.repository != REPOSITORY or type(self.issue_number) is not int
                or self.issue_number < 1 or type(self.pr_number) is not int or self.pr_number < 1
                or not _commit_id(self.head_sha) or type(self.proposal_digest) is not str
                or re.fullmatch(r"[a-f0-9]{64}", self.proposal_digest) is None
                or notion_id(self.source_id) != self.source_id or type(self.existing_set_complete) is not bool
                or type(self.independent_metadata) not in (dict, MappingProxyType)
                or type(self.positive_requests) is not tuple
                or type(self.hard_negative_requests) is not tuple):
            raise ValueError("learning-qualification-shape-invalid")
        fields = {}
        for key, value in self.independent_metadata.items():
            if type(value) in (tuple, list):
                value = tuple(value)
            if (type(key) is not str or not (type(value) is str
                    or (type(value) is tuple and all(type(item) is str for item in value)))):
                raise ValueError("learning-qualification-metadata-invalid")
            fields[key] = value
        object.__setattr__(self, "independent_metadata", MappingProxyType(fields))


def consume_protected_novel_event(
    config: ProtectedPublicationConfig, event_key: str, *,
    read_staged: Callable, read_qualification: Callable,
    read_protected_sources: Callable, current_main: Callable,
    main_is_protected: Callable, policy_is_current: Callable,
    novel_policy_is_current: Callable, novel_grant_is_current: Callable,
    client_factory: Callable, reader_factory: Callable,
    record_verified: Callable,
) -> str:
    """Use the existing novel single-create publisher with independent exact-content approval."""
    dispatched = False
    try:
        stage, read_bound = _begin(
            config, event_key, read_staged, current_main, main_is_protected, policy_is_current,
            read_qualification, read_protected_sources, novel_policy_is_current,
            novel_grant_is_current, client_factory, reader_factory, record_verified,
        )
        entry = _create_proposal(stage)
        from .auto_publish import (_verify_create_entry, enrollment_request_id,
                                   publish_staged_novel_create, reviewed_entry_digest)
        from .catalog import validate_entry
        from .reviewed_enrollment import EnrollmentPatch, prepare_reviewed_enrollment

        verified = read_qualification(event_key)
        if (type(verified) is not VerifiedNovelQualification or verified.event_key != event_key
                or any(getattr(verified, field) != stage[field] for field in
                       ("assignment_id", "repository", "issue_number", "pr_number", "head_sha"))
                or verified.proposal_digest != reviewed_entry_digest(entry)
                or verified.source_id != config.source_id or verified.existing_set_complete is not True):
            return _BLOCKED
        files = read_protected_sources(config.main_sha)
        if (type(files) is not dict or set(files) != {"catalog_source", "relevance_source", "manifest_bytes"}
                or type(files["catalog_source"]) is not str or type(files["relevance_source"]) is not str
                or type(files["manifest_bytes"]) is not bytes):
            return _BLOCKED
        enrollment_input = deepcopy(stage)
        patch = prepare_reviewed_enrollment(
            event_key, enrollment_input, independent_metadata=dict(verified.independent_metadata),
            positive_requests=verified.positive_requests, hard_negative_requests=verified.hard_negative_requests,
            **files,
        )
        if (enrollment_input != stage or type(patch) is not EnrollmentPatch
                or patch.request_id != enrollment_request_id(event_key)
                or patch.publication_authorized is not False or patch.activation_authorized is not False
                or type(patch.reviewed_draft) is not dict):
            return _BLOCKED
        draft = deepcopy(patch.reviewed_draft)
        _verify_create_entry(validate_entry({"target_lesson_id": None, "properties": draft}), patch.digest)
        checked = _checked_grant(config, event_key, stage, patch.digest, read_bound, current_main,
                                 policy_is_current, novel_grant_is_current, novel_policy_is_current)
        client = _client(client_factory, patch.request_id, draft, config.source_id)
        dispatched = True
        return _disposition(publish_staged_novel_create(
            event_key, read_bound, request_id=patch.request_id, expected_digest=patch.digest,
            verified_draft=draft, head=config.main_sha, source_id=config.source_id,
            policy=config.draft_defaults_policy, client=client, current_main=current_main,
            main_is_protected=main_is_protected, grant_is_current=checked, reader_factory=reader_factory,
            record_verified=record_verified,
        ))
    except Exception:
        return _UNCONFIRMED if dispatched else _BLOCKED
