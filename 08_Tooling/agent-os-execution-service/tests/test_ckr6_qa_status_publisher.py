"""Adversarial tests for the report-only independent-QA status publisher.

F-01 slice 1: the signed QA-v2 verdict is projected onto the exact PR head
as ``agent-os/independent-qa-v2``. These tests are synthetic and offline;
they prove the decision table and refusal paths, never hosted enforcement.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production.qa_status_publisher import (
    QA_STATUS_CONTEXT, IndependentQAStatusPublisher,
)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
PR = 4267
TASK = "task-qa-1"


def outcome(verdict="pass", **overrides):
    fields = {
        "assignment_id": TASK, "pr_number": PR, "head_sha": HEAD,
        "qa_verdict": verdict, "qa_evidence_id": "qa-run:456.1:789",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class FakePorts:
    """In-memory host ports; ``posted`` records every status POST."""

    def __init__(self, *, assignment=TASK, verdict=outcome(), head=HEAD,
                 existing=(), post_error=None, heads=None):
        self.assignment = assignment
        self.verdict = verdict
        self.head = head
        self.heads = list(heads) if heads is not None else None
        self.existing = list(existing)
        self.post_error = post_error
        self.posted = []

    def publisher(self):
        return IndependentQAStatusPublisher(
            resolve_assignment=lambda pr: self.assignment,
            read_outcome=lambda task: self.verdict,
            read_live_head=self._live_head,
            post_status=self._post,
            list_statuses=lambda head: list(self.existing))

    def _live_head(self, pr):
        if self.heads is not None:
            return self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
        return self.head

    def _post(self, head, state, context, description):
        if self.post_error is not None:
            raise self.post_error
        self.posted.append((head, state, context, description))
        self.existing.append({
            "id": 100 + len(self.posted), "context": context,
            "state": state, "description": description})


def publish(ports, **kwargs):
    return ports.publisher().publish(PR, **kwargs)


# ------------------------------------------------------------- verdict table

def test_signed_pass_posts_success_on_exact_head():
    ports = FakePorts()
    result = publish(ports)
    expected = (HEAD, "success", QA_STATUS_CONTEXT)
    actual = ports.posted[0][:3]
    assert actual == expected, f"expected {expected}, got {actual}"
    assert result.posted and result.state == "success", result


def test_signed_fail_posts_failure_never_success():
    ports = FakePorts(verdict=outcome("fail"))
    result = publish(ports)
    assert ports.posted[0][1] == "failure", ports.posted
    assert result.state == "failure", result


@pytest.mark.parametrize("label", [
    "absent", "refused-tampered", "stale", "cancelled-run", "revoked",
])
def test_absent_or_refused_evidence_posts_failure(label):
    # The reader collapses absent/refused/stale/cancelled/revoked to None;
    # every one of them must be visible failure, never success or silence.
    ports = FakePorts(verdict=None)
    result = publish(ports)
    assert ports.posted[0][1] == "failure", (label, ports.posted)
    assert result.reason == "QA verdict absent or refused", (label, result)


def test_no_assignment_posts_explicit_pending():
    ports = FakePorts(assignment=None)
    result = publish(ports)
    assert ports.posted[0][1] == "pending", ports.posted
    assert result.reason == "no QA assignment", result


@pytest.mark.parametrize("overrides", [
    {"head_sha": OTHER_HEAD},          # wrong/stale head
    {"pr_number": PR + 1},             # another PR's verdict
    {"assignment_id": "task-other"},   # another assignment's verdict
    {"qa_verdict": "approved"},        # forged verdict vocabulary
    {"qa_verdict": None},
])
def test_binding_mismatch_posts_failure(overrides):
    ports = FakePorts(verdict=outcome(**overrides))
    result = publish(ports)
    assert ports.posted[0][1] == "failure", (overrides, ports.posted)
    assert result.reason == "QA verdict binding mismatch", (overrides, result)


def test_reader_exception_posts_error_not_success():
    def boom(task):
        raise RuntimeError("store unavailable")

    ports = FakePorts()
    publisher = IndependentQAStatusPublisher(
        resolve_assignment=lambda pr: TASK, read_outcome=boom,
        read_live_head=lambda pr: HEAD, post_status=ports._post,
        list_statuses=lambda head: [])
    result = publisher.publish(PR)
    assert ports.posted[0][1] == "error", ports.posted
    assert result.state == "error", result


def test_live_head_unavailable_posts_nothing():
    def boom(pr):
        raise RuntimeError("github down")

    ports = FakePorts()
    publisher = IndependentQAStatusPublisher(
        resolve_assignment=lambda pr: TASK, read_outcome=lambda task: outcome(),
        read_live_head=boom, post_status=ports._post,
        list_statuses=lambda head: [])
    result = publisher.publish(PR)
    assert ports.posted == [], "no head, no status: nothing may be certified"
    assert result.reason == "live-head-unavailable", result


def test_malformed_live_head_posts_nothing():
    ports = FakePorts(head="not-a-sha")
    result = publish(ports)
    assert ports.posted == [], ports.posted
    assert result.reason == "live-head-malformed", result


# ------------------------------------------------------------- head movement

def test_head_moved_before_post_refuses_to_certify_old_head():
    ports = FakePorts(heads=[HEAD, OTHER_HEAD])
    result = publish(ports)
    assert ports.posted == [], "moved head must not receive the old verdict"
    assert result.reason == "head-moved", result


# ------------------------------------------------- idempotency and conflict

def test_identical_repost_is_noop():
    ports = FakePorts()
    first = publish(ports)
    second = publish(ports)
    assert first.posted and not second.posted, (first, second)
    assert second.reason == "already-published", second
    assert len(ports.posted) == 1, ports.posted


def test_conflicting_verdict_never_leaves_stale_success():
    ports = FakePorts()
    publish(ports)  # signed pass -> success
    ports.verdict = outcome("fail")
    result = publish(ports)
    states = [posted[1] for posted in ports.posted]
    assert states == ["success", "failure"], states
    assert "conflicting QA verdicts" in ports.posted[-1][3], ports.posted
    assert result.state == "failure", result


def test_foreign_same_context_status_is_ignored_for_idempotency():
    # Candidate-forgery shape: a same-context success we did not post must
    # not suppress or satisfy our publication.
    foreign = [{"id": 7, "context": QA_STATUS_CONTEXT, "state": "success",
                "description": "trust me"}]
    ports = FakePorts(verdict=outcome("fail"), existing=foreign)
    result = publish(ports)
    assert ports.posted[0][1] == "failure", ports.posted
    assert result.posted, result


# ------------------------------------------------------- unknown POST outcome

def test_unknown_post_outcome_reconciled_by_readback():
    clean = FakePorts()
    publish(clean)
    landed_description = clean.posted[0][3]
    ports = FakePorts(post_error=RuntimeError("timeout"))

    reads = []

    def landed(head):
        # Absent before the POST; the POST actually landed despite the
        # client-side error, so the reconcile readback sees it.
        reads.append(head)
        if len(reads) == 1:
            return []
        return [{"id": 9, "context": QA_STATUS_CONTEXT, "state": "success",
                 "description": landed_description}]

    publisher = IndependentQAStatusPublisher(
        resolve_assignment=lambda pr: TASK, read_outcome=lambda task: outcome(),
        read_live_head=lambda pr: HEAD, post_status=ports._post,
        list_statuses=landed)
    result = publisher.publish(PR)
    assert result.reason == "post-reconciled-by-readback", result
    assert result.posted, result


def test_unknown_post_outcome_without_readback_never_retries():
    calls = []

    def post(*args):
        calls.append(args)
        raise RuntimeError("timeout")

    publisher = IndependentQAStatusPublisher(
        resolve_assignment=lambda pr: TASK, read_outcome=lambda task: outcome(),
        read_live_head=lambda pr: HEAD, post_status=post,
        list_statuses=lambda head: [])
    result = publisher.publish(PR)
    assert len(calls) == 1, f"expected exactly one POST attempt, got {len(calls)}"
    assert result.reason == "post-outcome-unknown", result
    assert not result.posted, result


# ------------------------------------------------------------------ dry run

def test_dry_run_decides_but_posts_nothing():
    ports = FakePorts()
    result = publish(ports, dry_run=True)
    assert ports.posted == [], "dry-run must post nothing"
    assert result.state == "success" and result.dry_run, result


def test_description_carries_no_assignment_internals():
    ports = FakePorts()
    publish(ports)
    description = ports.posted[0][3]
    assert TASK not in description, description
    assert len(description) <= 140, description


def test_invalid_pr_posts_nothing():
    ports = FakePorts()
    result = ports.publisher().publish(0)
    assert ports.posted == [] and result.reason == "pr-invalid", result
