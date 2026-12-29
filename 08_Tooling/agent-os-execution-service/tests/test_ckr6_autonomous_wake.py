"""No PR event can grant CKR6 permission or choose the head under test."""
import hashlib
import hmac
import json

import pytest

from agent_os_execution_service.ckr6_production.autonomous_wake import (
    WakeBlocked,
    receive_pr_webhook, reconcile_known_assignments,
)
from agent_os_execution_service.ckr6_production.autonomous_service import AssignmentMetadata
from test_ckr6_autonomous_cycle import (
    env, A, B, C, PR, ISSUE, REPO, Meta, reserve_producer,
)

SECRET = b"w" * 32


def webhook(*, sha=C, action="synchronize", repo=REPO, number=PR):
    return json.dumps({
        "action": action,
        "repository": {"full_name": repo},
        "pull_request": {"number": number, "head": {"sha": sha}},
    }, sort_keys=True).encode()


def assignment_record(issue=ISSUE):
    """The record the service itself reads back from the approval store."""
    return AssignmentMetadata(
        task_id="task:1", repository=REPO, pr_number=PR,
        linked_issue_numbers=(issue,), task_reference="original assignment")


def sign(blob):
    return "sha256=" + hmac.digest(SECRET, blob, "sha256").hex()


def deliver(env, blob=None, secret=SECRET, signature=None, assignment=None):
    queue, _, transport = env
    body = blob or webhook()
    return receive_pr_webhook(
        body=body, signature=signature or sign(body), webhook_secret=secret,
        original_assignment=assignment or (lambda repo, pr: Meta()),
        dispatcher=queue, transport=transport, now=100,
    )


def test_authentic_webhook_uses_live_sha_not_event_claim(env):
    queue, _, _ = env
    assert deliver(env, webhook(sha=C)).head_sha == A
    reserve_producer(queue, A)
    assert queue.claim(repository=REPO, pr_number=PR, now=100).head_sha == A


def test_wrong_signature_blocks_before_queue(env):
    queue, _, _ = env
    with pytest.raises(WakeBlocked, match="unauthenticated"):
        deliver(env, webhook(), signature=sign(webhook(sha=B)))
    assert queue.claim(repository=REPO, pr_number=PR, now=100) is None


def test_duplicate_webhook_cannot_duplicate_attempt(env):
    queue, _, _ = env
    deliver(env)
    deliver(env)
    reserve_producer(queue, A)
    assert queue.claim(repository=REPO, pr_number=PR, now=100) is not None
    assert queue.claim(repository=REPO, pr_number=PR, now=100) is None


def test_webhook_never_trusts_event_repository_or_pr(env):
    with pytest.raises(WakeBlocked, match="target-invalid"):
        deliver(env, webhook(repo="other/repository"))
    with pytest.raises(WakeBlocked, match="target-invalid"):
        deliver(env, webhook(number=True))


def test_missing_original_assignment_cannot_enqueue(env):
    with pytest.raises(WakeBlocked, match="original-grant-unavailable"):
        deliver(env, assignment=lambda repo, pr: None)


def test_invalid_event_action_is_ignored(env):
    _, _, _ = env
    assert deliver(env, webhook(action="closed")).state == "ignored"


def test_duplicate_json_key_blocked_even_if_signed(env):
    blob = b'{"action":"synchronize","action":"opened"}'
    with pytest.raises(WakeBlocked, match="event-invalid"):
        deliver(env, blob)


def test_reconcile_recovers_missed_b_head_event(env):
    queue, _, transport = env
    deliver(env)
    transport.head = B
    assignments = lambda: [assignment_record()]
    found = reconcile_known_assignments(
        original_assignments=assignments, dispatcher=queue,
        transport=transport, now=101)
    assert len(found) == 1 and found[0].head_sha == B
    reserve_producer(queue, B, now=101)
    assert queue.claim(repository=REPO, pr_number=PR, now=101).head_sha == B


def test_reconcile_blocks_oversized_original_registry(env):
    queue, _, transport = env
    with pytest.raises(WakeBlocked, match="oversized"):
        reconcile_known_assignments(
            original_assignments=lambda: [assignment_record()] * 101,
            dispatcher=queue, transport=transport, now=100)


def test_reconcile_invalid_registry_entry_fails_closed(env):
    queue, _, transport = env
    with pytest.raises(WakeBlocked, match="reconcile-blocked"):
        reconcile_known_assignments(
            original_assignments=lambda: [assignment_record(issue=0)],
            dispatcher=queue, transport=transport, now=100)
