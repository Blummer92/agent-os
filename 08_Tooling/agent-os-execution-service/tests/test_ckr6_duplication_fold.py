"""Pinning tests for the duplication-gate folds (PR #4564).

Each clone the gate flagged now has one canonical implementation; these
tests pin the exact shared shape/behaviour so the copies cannot drift back:
the Scheduler claim key set, the dispatch guard pair, and the hosted
lesson-challenge sink.
"""
from __future__ import annotations

from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service import ckr6_scoped_publisher as publisher
from agent_os_execution_service.ckr6_production import assignment_completion


def test_scheduler_claim_keys_are_the_one_canonical_set():
    assert dispatch.SCHEDULER_CLAIM_KEYS == frozenset({
        "workflow_id", "task_id", "owner", "request_id", "repository",
        "pr_number", "head_sha", "issue_number", "assignment_id",
    })
    # Assignment completion binds against the identical object, not a copy.
    assert assignment_completion.SCHEDULER_CLAIM_KEYS is dispatch.SCHEDULER_CLAIM_KEYS
    # The prewrite publication claim is that set minus the assignment binding.
    assert publisher._CLAIM_KEYS == dispatch.SCHEDULER_CLAIM_KEYS - {"assignment_id"}
    assert "assignment_id" not in publisher._CLAIM_KEYS
    assert len(publisher._CLAIM_KEYS) == 8


def test_dispatch_guards_bind_currentness_then_authorization(monkeypatch):
    calls = []
    monkeypatch.setattr(dispatch, "_require_current_bound",
                        lambda *args: calls.append(("current", args)) or "current-ok")
    monkeypatch.setattr(dispatch, "_authorize_dispatch",
                        lambda *args: calls.append(("authorize", args)) or "authorize-ok")
    repository, claim, bound = object(), {"task_id": "t"}, object()
    require_current = lambda: None  # noqa: E731 - identity is what is pinned
    before_provider, authorize_dispatch = dispatch._dispatch_guards(
        repository, claim, require_current)
    assert before_provider(bound) == "current-ok"
    assert authorize_dispatch(bound) == "authorize-ok"
    assert calls == [
        ("current", (repository, claim, require_current, bound)),
        ("authorize", (repository, claim, bound)),
    ]


def test_lesson_challenge_sink_stages_copies_and_accumulates():
    staged, sink = hosted._lesson_challenge_sink()
    assert staged == []
    first = {"lesson_id": "LL-1", "concern": "stale"}
    sink(object(), (first,))
    sink(object(), ())
    sink(object(), ({"lesson_id": "LL-2"}, {"lesson_id": "LL-3"}))
    first["concern"] = "mutated after staging"
    assert staged == [
        {"lesson_id": "LL-1", "concern": "stale"},
        {"lesson_id": "LL-2"},
        {"lesson_id": "LL-3"},
    ]
    # A second sink stages into its own list, never the first one's.
    other, other_sink = hosted._lesson_challenge_sink()
    other_sink(object(), ({"lesson_id": "LL-4"},))
    assert other == [{"lesson_id": "LL-4"}]
    assert len(staged) == 3


def test_assignment_completion_binds_exactly_the_canonical_claim():
    from types import SimpleNamespace

    import pytest

    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    claim = {
        "workflow_id": "wf-1", "task_id": "stage-b-1", "owner": "system",
        "request_id": "req-1", "repository": "Blummer92/agent-os",
        "pr_number": 4564, "head_sha": "a" * 40, "issue_number": 4563,
        "assignment_id": "task-4563-direct",
    }

    def build(candidate):
        return assignment_completion.AssignmentCompletion(
            scheduler_repository=object(), scheduler_claim=candidate,
            task_metadata=TrustedTaskMetadata(
                task_id="stage-b-1", repository="Blummer92/agent-os",
                linked_issue_numbers=(4563,), task_reference="stage"),
            trusted_coder_host=SimpleNamespace(
                after_verified_qa=lambda *_a, **_k: None),
            read_verified_qa=lambda _t: None, transport=object(),
            audit_log=SimpleNamespace(write=lambda _r: None))

    assert build(dict(claim)) is not None
    for broken in ({k: v for k, v in claim.items() if k != "assignment_id"},
                   {**claim, "extra": 1}):
        with pytest.raises(ValueError, match="^ckr6-completion-bindings-invalid$"):
            build(broken)
