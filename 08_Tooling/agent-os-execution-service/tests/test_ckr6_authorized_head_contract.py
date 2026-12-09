"""Fail-closed contract tests for the trusted CKR6 per-head connector."""
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import authorized_head_lifecycle as lifecycle

REPO, ISSUE, PR = "Blummer92/agent-os", 4254, 4255
A, B = "a" * 40, "b" * 40


class Metadata:
    repository = REPO
    linked_issue_numbers = (ISSUE,)

    def validate(self):
        return None


class FakeTransport:
    def __init__(self):
        self.head = A
        self.observed = "2026-12-07T19:00:00Z"
        self.on_comments = None

    def read_pull(self, pr):
        assert pr == PR
        side = {"repo": {"full_name": REPO}}
        return {
            "number": PR, "state": "open", "body": f"Part of #{ISSUE}",
            "head": {**side, "sha": self.head, "ref": "topic"},
            "base": {**side, "sha": "c" * 40, "ref": "main"},
        }

    def read_pr_head_observed_at(self, pr, ref, sha):
        return self.observed

    def read_comment_page(self, issue, page):
        if self.on_comments:
            self.on_comments()
        return []


class FakeStore:
    def __init__(self):
        self.active = True
        self.digest = "original"
        self.calls = 0

    def bind_current_head(self, transport, *, repository, pr_number,
                          event_head, key, clock):
        self.calls += 1
        if not self.active:
            raise ValueError("private-revocation-details")
        return SimpleNamespace(
            repository=REPO, issue_number=ISSUE, pr_number=PR,
            head_sha=event_head, task_approval_id="original-grant",
            issue_digest=self.digest, changed_paths=("code.py",),
        )


class FakeHost:
    def __init__(self):
        self.requests = []
        self.on_refresh = None
        self.status = "not-needed"
        self.reason = "result-consumed"

    def refresh_pr_request(self, metadata, *, pr_number, event_head_sha):
        self.requests.append(event_head_sha)
        if self.on_refresh:
            self.on_refresh()
        return SimpleNamespace(
            reason=self.reason, request_comment_id=17,
            result={
                "request_comment_id": 17, "repository": REPO,
                "issue_number": ISSUE, "operation": "issue-start",
                "status": self.status,
            },
        )


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(
        lifecycle.gate, "evaluate_mutation_boundary",
        lambda **_: SimpleNamespace(
            admitted=True, reason_code=lifecycle.gate.ADMITTED,
            operation="issue-start", status="not-needed",
            request_comment_id=17,
        ),
    )
    return FakeHost(), FakeStore(), FakeTransport()


def run(case):
    host, store, transport = case
    return lifecycle.evaluate_authorized_head(
        host=host, metadata=Metadata(), store=store, transport=transport,
        key=b"x" * 32, clock=lambda: None, pr_number=PR, head_sha=A,
    )


def test_no_request_before_active_original_grant(case):
    host, store, _ = case
    store.active = False
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-grant-unavailable"):
        run(case)
    assert host.requests == []


def test_revocation_during_evaluation_blocks_result(case):
    host, store, _ = case
    host.on_refresh = lambda: setattr(store, "active", False)
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-grant-unavailable"):
        run(case)


def test_same_grant_id_with_changed_issue_digest_blocks(case):
    host, store, _ = case
    host.on_refresh = lambda: setattr(store, "digest", "new-criteria")
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-grant-changed"):
        run(case)


def test_new_pr_head_during_provider_read_blocks(case):
    _, _, transport = case
    transport.on_comments = lambda: setattr(transport, "head", B)
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-superseded"):
        run(case)


def test_missing_actions_head_observation_is_not_event_proof(case):
    _, _, transport = case
    transport.observed = None
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-proposal-unverified"):
        run(case)


def test_independent_gate_rejection_blocks(case, monkeypatch):
    monkeypatch.setattr(
        lifecycle.gate, "evaluate_mutation_boundary",
        lambda **_: SimpleNamespace(
            admitted=False, reason_code="ckr6-result-ambiguous",
            operation="issue-start", status=None, request_comment_id=17,
        ),
    )
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-result-ambiguous"):
        run(case)


def test_legacy_admitted_infrastructure_fallback_is_not_complete(case, monkeypatch):
    host, _, _ = case
    host.status = "unavailable-safe-fallback"
    monkeypatch.setattr(
        lifecycle.gate, "evaluate_mutation_boundary",
        lambda **_: SimpleNamespace(
            admitted=True, reason_code="admitted", operation="issue-start",
            status="unavailable-safe-fallback", request_comment_id=17,
        ),
    )
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="ckr6-head-evaluation-incomplete"):
        run(case)


def test_provider_failure_is_finite_without_private_details(case):
    _, _, transport = case

    def unavailable(*_):
        raise OSError("private-credential-material")
    transport.read_comment_page = unavailable
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="^ckr6-head-verification-unavailable$") as e:
        run(case)
    assert "private" not in str(e.value)


def test_success_returns_evidence_not_merge_authority(case):
    admission = run(case)
    assert admission.head_sha == A and admission.status == "not-needed"
    assert admission.request_comment_id == 17
    assert not hasattr(admission, "merge_authorized")
    assert not hasattr(admission, "github_writes_authorized")


@pytest.mark.parametrize("after_refresh", [False, True])
def test_keeps_typed_protected_source_stop_reason(case, after_refresh):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked

    host, store, _ = case
    original = store.bind_current_head

    def unavailable(*args, **kwargs):
        if not after_refresh or host.requests:
            raise ProtectedStateBlocked("ckr6-owner-authorization-source-unavailable")
        return original(*args, **kwargs)

    store.bind_current_head = unavailable
    with pytest.raises(lifecycle.HeadLifecycleBlocked, match="^ckr6-owner-authorization-source-unavailable$"):
        run(case)
    assert host.requests == ([A] if after_refresh else [])


@pytest.mark.parametrize("reason,expected", [
    ("coding-knowledge-selection-basis:no-relevant-signal", "coding-knowledge-selection-basis:no-relevant-signal"),
    ("a:" + "b" * 83, "a:" + "b" * 83),
    ("a:" + "b" * 84, "ckr6-head-evaluation-unavailable"),
    ("provider: https://private.example/details", "ckr6-head-evaluation-unavailable"),
    ("provider:private\n", "ckr6-head-evaluation-unavailable"),
    ("provider::private", "ckr6-head-evaluation-unavailable"),
])
def test_preserves_only_bounded_reason_tokens(case, reason, expected):
    host, _, _ = case
    host.reason = reason
    with pytest.raises(lifecycle.HeadLifecycleBlocked) as stopped:
        run(case)
    assert str(stopped.value) == expected
