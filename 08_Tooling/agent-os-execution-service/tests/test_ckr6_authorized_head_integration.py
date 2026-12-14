"""Real existing host and mutation gate against the simulated GitHub API."""
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production.authorized_head_lifecycle import (
    HeadLifecycleBlocked,
)
from test_ckr6_trusted_host import HEAD_A, HEAD_B, PR, build, meta, publish_pr_head

REPO = "Blummer92/agent-os"
ISSUE = 4026
KEY = b"x" * 32


class TrustedGrant:
    """Test-only original grant port; protected storage has separate tests."""

    def __init__(self):
        self.active = True
        self.reads = 0

    def bind_current_head(self, transport, *, repository, pr_number,
                          event_head, key, clock):
        self.reads += 1
        if not self.active:
            raise ValueError("intake-revoked")
        assert repository == REPO and pr_number == PR and key == KEY
        return SimpleNamespace(
            repository=REPO, issue_number=ISSUE, pr_number=PR,
            head_sha=event_head, task_approval_id="original-authorized-task",
            issue_digest="unchanged-criteria", changed_paths=("code.py",),
        )


def test_existing_host_and_real_gate_validate_a_then_b(tmp_path):
    service, sim, clock = build(tmp_path)
    host, grant = service.host(), TrustedGrant()

    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    a = host.evaluate_authorized_pr_head(
        meta(), protected_state=grant, pr_number=PR,
        head_sha=HEAD_A, approval_key=KEY,
    )
    assert a.head_sha == HEAD_A and a.status in ("sufficient", "not-needed")
    assert a.gate_reason == "admitted" and grant.reads == 2
    assert sim.posts == 1

    publish_pr_head(sim, clock, HEAD_B)
    clock.advance(1)
    b = host.evaluate_authorized_pr_head(
        meta(), protected_state=grant, pr_number=PR,
        head_sha=HEAD_B, approval_key=KEY,
    )
    assert b.head_sha == HEAD_B and b.request_comment_id != a.request_comment_id
    assert b.task_approval_id == a.task_approval_id
    assert b.status in ("sufficient", "not-needed")
    assert b.gate_reason == "admitted" and grant.reads == 4
    assert sim.posts == 2


def test_revoked_grant_blocks_before_any_head_request(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_A)
    clock.advance(1)
    grant = TrustedGrant()
    grant.active = False
    with pytest.raises(HeadLifecycleBlocked, match="^ckr6-head-grant-unavailable$"):
        service.host().evaluate_authorized_pr_head(
            meta(), protected_state=grant, pr_number=PR,
            head_sha=HEAD_A, approval_key=KEY,
        )
    assert sim.posts == 0


def test_stale_head_refuses_before_post(tmp_path):
    service, sim, clock = build(tmp_path)
    publish_pr_head(sim, clock, HEAD_B)
    clock.advance(1)
    with pytest.raises(HeadLifecycleBlocked, match="^ckr6-head-grant-unavailable$"):
        service.host().evaluate_authorized_pr_head(
            meta(), protected_state=TrustedGrant(), pr_number=PR,
            head_sha=HEAD_A, approval_key=KEY,
        )
    assert sim.posts == 0
