"""Behavior tests using synthetic results from trusted-reader seams only."""
from dataclasses import replace

import pytest
from agent_os_execution_service.lesson_use_observation import (
    ActionEvidence,
    DeliveryEvidence,
    LessonUseKey,
    LessonUseObservation,
    PredicateSnapshot,
    observe_lesson_use,
)

KEY = LessonUseKey(
    repository="Blummer92/agent-os",
    pull_request=42,
    head_sha="a" * 40,
    run_id=12,
    run_attempt=1,
    invocation_sha256="b" * 64,
    ckr6_result_comment_id=83,
    lesson_id="LL-42",
    source_revision="2026-12-04T14:00:00.000Z",
    guidance_sha256="c" * 64,
    action_sha256="d" * 64,
)
DELIVERY = DeliveryEvidence(KEY, "provider-receipts", "e" * 64, sequence=20)
BEFORE = PredicateSnapshot("4" * 64, sequence=10, action_present=False)
AFTER = PredicateSnapshot("5" * 64, sequence=30, action_present=True)
ACTION = ActionEvidence(KEY, "qa-custody", "f" * 64, DELIVERY.artifact_sha256, BEFORE, AFTER)


def observe(delivery=DELIVERY, action=ACTION, **overrides):
    return observe_lesson_use(KEY, **{
        "delivery_issuer": DELIVERY.issuer,
        "action_issuer": ACTION.issuer,
        "read_verified_delivery": lambda _: delivery,
        "read_verified_action": lambda _: action,
        **overrides,
    })


def test_independently_witnessed_action_is_bound_to_provider_delivery():
    assert observe() == LessonUseObservation("observed-use", "e" * 64, "f" * 64)


def test_no_readers_are_registered_by_default():
    assert observe_lesson_use(
        KEY, delivery_issuer=DELIVERY.issuer, action_issuer=ACTION.issuer,
    ) == LessonUseObservation("unavailable")


def test_delivery_without_action_is_not_use():
    assert observe(action=None) == LessonUseObservation("delivery-only", "e" * 64)


def test_action_without_delivery_is_not_use():
    assert observe(delivery=None) == LessonUseObservation("unavailable")


@pytest.mark.parametrize(("field", "other"), (
    ("repository", "Other/repo"),
    ("pull_request", 43),
    ("head_sha", "0" * 40),
    ("run_id", 13),
    ("run_attempt", 2),
    ("invocation_sha256", "1" * 64),
    ("ckr6_result_comment_id", 84),
    ("lesson_id", "LL-43"),
    ("source_revision", "2026-12-04T14:00:01.000Z"),
    ("guidance_sha256", "2" * 64),
    ("action_sha256", "3" * 64),
))
def test_both_readers_must_match_every_key_field(field, other):
    mismatch = replace(KEY, **{field: other})
    assert observe(delivery=replace(DELIVERY, key=mismatch)).status == "invalid-evidence"
    assert observe(action=replace(ACTION, key=mismatch)).status == "invalid-evidence"


@pytest.mark.parametrize("invalid_action", (
    replace(ACTION, issuer=DELIVERY.issuer),
    replace(ACTION, issuer="outside-recorder"),
    replace(ACTION, artifact_sha256=DELIVERY.artifact_sha256),
    replace(ACTION, delivery_artifact_sha256="0" * 64),
    replace(ACTION, delivery_artifact_sha256=[]),
    replace(ACTION, artifact_sha256="F" * 64),
    {"disposition": "applied", "reason_code": "guided-decision", "trusted": True},
))
def test_untrusted_or_mismatched_action_is_refused(invalid_action):
    assert observe(action=invalid_action) == LessonUseObservation("invalid-evidence")


@pytest.mark.parametrize("invalid_delivery", (
    replace(DELIVERY, issuer=ACTION.issuer),
    replace(DELIVERY, artifact_sha256="not-a-digest"),
    {"status": "sufficient", "selected_lesson_ids": [KEY.lesson_id], "trusted": True},
))
def test_selected_or_unbound_delivery_is_refused(invalid_delivery):
    assert observe(delivery=invalid_delivery) == LessonUseObservation("invalid-evidence")


def test_same_configured_issuer_cannot_assess_both_roles():
    assert observe(
        action=replace(ACTION, issuer=DELIVERY.issuer),
        action_issuer=DELIVERY.issuer,
    ).status == "invalid-evidence"


@pytest.mark.parametrize("key", (
    replace(KEY, repository="invalid/.."),
    replace(KEY, pull_request=True),
    replace(KEY, head_sha="not-a-sha"),
    replace(KEY, run_id=2**63),
    replace(KEY, run_attempt=0),
    replace(KEY, guidance_sha256="a" * 65),
    replace(KEY, source_revision="2026-12-40T14:00:00.000Z"),
))
def test_invalid_key_is_rejected_without_consulting_readers(key):
    def unexpected(_):
        raise AssertionError("invalid key should never reach this reader")
    assert observe_lesson_use(
        key, delivery_issuer=DELIVERY.issuer, action_issuer=ACTION.issuer,
        read_verified_delivery=unexpected, read_verified_action=unexpected,
    ).status == "invalid-evidence"


def test_reader_errors_remain_bounded_without_exposing_private_data():
    def unavailable(_):
        raise RuntimeError("PRIVATE_EVIDENCE_MUST_NOT_LEAK")
    assert observe(read_verified_delivery=unavailable) == LessonUseObservation("unavailable")
    assert observe(read_verified_action=unavailable) == LessonUseObservation("delivery-only", "e" * 64)


class StringSubclass(str):
    pass


@pytest.mark.parametrize("field", ("delivery_issuer", "action_issuer"))
def test_invalid_configured_issuer_fails_even_without_evidence(field):
    assert observe(delivery=None, **{field: "!not-a-canonical-issuer"}).status == "invalid-evidence"


@pytest.mark.parametrize("field, bad", (
    ("run_attempt", True),
    ("head_sha", StringSubclass(KEY.head_sha)),
))
def test_each_externally_retrieved_key_is_type_checked_not_just_compared(field, bad):
    forged = replace(KEY, **{field: bad})
    assert forged == KEY  # explicit control: Python's ordinary equality masks the difference.
    assert observe(delivery=replace(DELIVERY, key=forged)).status == "invalid-evidence"
    assert observe(action=replace(ACTION, key=forged)).status == "invalid-evidence"


def test_unbound_delivery_digest_even_when_no_action_witness_exists():
    assert observe(delivery=replace(DELIVERY, artifact_sha256="bad"), action=None).status == "invalid-evidence"


def test_delivery_pointer_requires_an_exact_digest_type():
    pointer = StringSubclass(DELIVERY.artifact_sha256)
    assert pointer == DELIVERY.artifact_sha256
    assert observe(action=replace(ACTION, delivery_artifact_sha256=pointer)).status == "invalid-evidence"


def test_before_snapshot_already_containing_action_does_not_count_as_use():
    action = replace(ACTION, before=replace(BEFORE, action_present=True))
    assert observe(action=action) == LessonUseObservation("delivery-only", DELIVERY.artifact_sha256)


def test_after_snapshot_with_no_action_does_not_count_even_after_delivery():
    action = replace(ACTION, after=replace(AFTER, action_present=False))
    assert observe(action=action) == LessonUseObservation("delivery-only", DELIVERY.artifact_sha256)


@pytest.mark.parametrize("delivery, action", (
    (replace(DELIVERY, sequence=True), ACTION),
    (replace(DELIVERY, sequence=20.0), ACTION),
    (replace(DELIVERY, sequence=0), ACTION),
    (DELIVERY, replace(ACTION, before=replace(BEFORE, sequence=20))),
    (DELIVERY, replace(ACTION, before=replace(BEFORE, sequence=21))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, sequence=20))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, sequence=19))),
    (DELIVERY, replace(ACTION, before=replace(BEFORE, sequence=0))),
    (DELIVERY, replace(ACTION, before=replace(BEFORE, action_present=0))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, action_present=1))),
    (DELIVERY, replace(ACTION, before=replace(BEFORE, artifact_sha256="garbage"))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, artifact_sha256=BEFORE.artifact_sha256))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, artifact_sha256=DELIVERY.artifact_sha256))),
    (DELIVERY, replace(ACTION, after=replace(AFTER, artifact_sha256=ACTION.artifact_sha256))),
    (DELIVERY, replace(ACTION, before=None)),
))
def test_replayed_or_noncausally_ordered_snapshot_metadata_is_refused(delivery, action):
    assert observe(delivery=delivery, action=action).status == "invalid-evidence"
