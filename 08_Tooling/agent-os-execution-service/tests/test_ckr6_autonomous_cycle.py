"""Trusted CKR6 direct producer, receipt, aggregate and crash recovery contracts.

All provider, signing and original-intake inputs are synthetic and local.
Passing these tests does NOT qualify the hosted workflow or grant provenance.
"""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_context_manager.lesson_retrieval_orchestrator import COMPLETE_ASSESSMENT_NOT_NEEDED_REASON
from agent_os_execution_service.ckr6_production import autonomous_producer as producer
from agent_os_execution_service.ckr6_production import autonomous_aggregate as aggregate
from agent_os_execution_service.ckr6_production.autonomous_dispatch import (
    DispatchBlocked, DurableHeadDispatcher,
)
from agent_os_execution_service.ckr6_production.autonomous_runner import (
    enqueue_live_pr, run_once,
)
from agent_os_execution_service.ckr6_production.task_approval import ScopedTaskApproval

REPO, ISSUE, PR = "Blummer92/agent-os", 4254, 4255
A, B, C = ("a" * 40, "b" * 40, "c" * 40)
APPROVAL_KEY, RECEIPT_KEY = b"a" * 32, b"r" * 32
NOW = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)
RUN = "47901234567"


class Meta:
    repository = REPO
    linked_issue_numbers = (ISSUE,)
    task_reference = "Complete the original approved engineering assignment"
    hints = {"ecosystem_hints": ("agent-os",)}

    def validate(self):
        return None


class Transport:
    def __init__(self):
        self.head = A
        self.unavailable = False

    def read_pull(self, number):
        assert number == PR
        if self.unavailable:
            raise RuntimeError("private connection error")
        side = {"repo": {"full_name": REPO}}
        return {
            "number": PR, "state": "open", "body": f"Part of #{ISSUE}",
            "head": {**side, "ref": "ckr6-test", "sha": self.head},
            "base": {**side, "ref": "main", "sha": C},
        }

    def read_base_comparison(self, base, head):
        ok = (base, head) == (A, B)
        return {
            "status": "ahead" if ok else "behind",
            "base_commit": {"sha": base},
            "merge_base_commit": {"sha": base if ok else A},
        }


class Store:
    def __init__(self, transport):
        self.transport = transport
        self.active = True
        self.cursor = None
        self.changed = False
        self.record = b"original-grant"

    def bind_current_head(self, transport, *, repository, pr_number,
                          event_head, key, clock):
        if not self.active or event_head != transport.head:
            raise RuntimeError("revoked or stale")
        return SimpleNamespace(
            repository=repository, issue_number=ISSUE, pr_number=pr_number,
            head_sha=event_head, task_approval_id="original-intake:1",
            issue_digest=("b" if self.changed else "a") * 64,
            changed_paths=("code.py",),
            criteria=(SimpleNamespace(text="Keep the scheduler lease check."),),
            approval=ScopedTaskApproval(
                decision_id="original-intake:1", task_id="task-1", repository=repository,
                issue_number=ISSUE, issue_digest="a" * 64, pr_number=pr_number,
                head_ref="ckr6-test", base_ref="main", base_sha=C, first_head_sha=A,
                allowed_paths=("code.py",), approved_at="2026-12-07T18:00:00Z",
                expires_at="2026-12-08T18:00:00Z"),
        )

    def snapshot(self, repository, number):
        if not self.active:
            return None
        return SimpleNamespace(record=self.record, latest_accepted_head=self.cursor)

    def record_published_head(self, repository, number, head, *,
                              expected_record, compare,
                              verify_published, reverify_current, commit_fence):
        assert expected_record == self.record
        if (self.cursor is not None and self.cursor != head and
                compare(self.cursor, head)["status"] != "ahead"):
            raise RuntimeError("reversed head")
        if not verify_published() or not reverify_current() or not self.active:
            raise RuntimeError("stale status")
        with commit_fence():
            self.cursor = head


def valid_result():
    return {
        "operation": "issue-start", "repository": REPO,
        "issue_number": ISSUE, "status": "not-needed",
        # #4254: the canonical engine's only not-needed is a completed
        # independent assessment that found no applicable lesson.
        "reason_codes": [COMPLETE_ASSESSMENT_NOT_NEEDED_REASON],
        "materiality_source": "independent-assessment-required",
        "substantial_hypothesis_admissible": True,
        "mutation_admissible": False, "execution_authorized": False,
        "github_writes_authorized": False, "merge_authorized": False,
        "closure_authorized": False, "side_effects_performed": False,
        "selected_lesson_ids": [],
        "selected_lessons": [],
        "reason_codes": ["no-applicable-lesson-after-complete-snapshot"],
        "materiality_source": "independent-assessment-required",
        "retrieval_required": True,
        "notion_read_performed": True,
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    directory = tmp_path / "trusted"
    directory.mkdir(mode=0o700)
    queue = DurableHeadDispatcher(directory / "heads.db")
    queue.bootstrap()
    transport = Transport()
    store = Store(transport)
    monkeypatch.setattr(producer.bridge, "classify_envelope",
                        lambda envelope: {"retrieval_required": True})
    monkeypatch.setattr(producer.bridge, "execute_envelope",
                        lambda *args, **kw: valid_result())
    return queue, store, transport


def reserve_producer(queue, head, *, now=100):
    """Model the host-owned producer intent before a worker claims a head."""
    return queue.record_dispatch(repository=REPO, pr_number=PR, head_sha=head,
                                 now=now, until=now + 1800, max_dispatches=6)


def make_receipt(store, transport):
    return producer.produce_direct_head(
        store=store, transport=transport,
        approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY,
        original_metadata=Meta(), pr_number=PR, event_head=transport.head,
        run_id=RUN, issued_at=NOW, clock=lambda: NOW,
    )


def verified_run(receipt):
    p = receipt.payload
    return {
        "id": RUN, "repository": REPO,
        "workflow_path": aggregate._SOURCE,
        "source_ref": "refs/heads/main", "conclusion": "success",
        "candidate_sha": p["head_sha"], "result_digest": p["result_digest"],
        "receipt_digest": hashlib.sha256(producer._canonical(p)).hexdigest(),
    }


def attest(receipt, store, transport, *, read_run=None, head_sha=None):
    # The aggregate verifies a receipt for the head it was produced for; the
    # live PR head is read independently through ``transport``.
    return aggregate.verify_aggregate_receipt(
        receipt=receipt, receipt_key=RECEIPT_KEY,
        approval_key=APPROVAL_KEY, store=store, transport=transport,
        read_trusted_run=read_run or (lambda _: verified_run(receipt)),
        pr_number=PR, head_sha=head_sha or receipt.payload["head_sha"],
        clock=lambda: NOW,
    )


def test_direct_evaluator_reuses_existing_engine_without_comment(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    p = producer.verify_direct_receipt(receipt, receipt_key=RECEIPT_KEY)
    assert p["status"] == "not-needed"
    assert p["head_sha"] == A and p["issue_digest"] == "a" * 64
    assert not p["result"]["merge_authorized"]


@pytest.mark.parametrize("claim", [
    "merge_authorized", "github_writes_authorized", "closure_authorized",
    "execution_authorized", "side_effects_performed"])
@pytest.mark.parametrize("value", [True, None], ids=["granted", "unstated"])
def test_a_result_that_claims_or_omits_authority_is_never_sealed(env, monkeypatch, claim, value):
    _, store, transport = env
    monkeypatch.setattr(producer.bridge, "execute_envelope",
                        lambda *a, **kw: {**valid_result(), claim: value})
    with pytest.raises(producer.DirectCkr6Blocked, match="evaluation-incomplete"):
        make_receipt(store, transport)


def test_forged_receipt_mac_refused(env):
    _, store, transport = env
    r = make_receipt(store, transport)
    forged = producer.DirectCkr6Receipt({**r.payload, "head_sha": B}, r.mac)
    with pytest.raises(producer.DirectCkr6Blocked, match="unauthenticated"):
        producer.verify_direct_receipt(forged, receipt_key=RECEIPT_KEY)


def test_changed_lesson_result_blocked(env, monkeypatch):
    _, store, transport = env
    monkeypatch.setattr(producer.bridge, "execute_envelope",
                        lambda *a, **kw: {**valid_result(), "status": "manual-review"})
    with pytest.raises(producer.DirectCkr6Blocked, match="evaluation-incomplete"):
        make_receipt(store, transport)


def test_pre_retrieval_revocation_blocks_execution(env):
    _, store, transport = env
    store.active = False
    with pytest.raises(producer.DirectCkr6Blocked, match="approval-unavailable"):
        make_receipt(store, transport)


def test_infrastructure_fallback_is_never_sealed_as_a_completed_evaluation(env, monkeypatch):
    _, store, transport = env
    monkeypatch.setattr(producer.bridge, "execute_envelope",
                        lambda *a, **kw: {**valid_result(), "status": "unavailable-safe-fallback"})
    with pytest.raises(producer.DirectCkr6Blocked, match="^ckr6-direct-evaluation-incomplete$"):
        make_receipt(store, transport)


@pytest.mark.parametrize("change", [
    lambda store, transport: setattr(store, "active", False),
    lambda store, transport: setattr(store, "changed", True),
    lambda store, transport: setattr(transport, "head", B),
], ids=["grant-revoked", "criteria-changed", "head-superseded"])
def test_grant_or_head_change_during_evaluation_seals_nothing(env, monkeypatch, change):
    _, store, transport = env
    evaluated = []

    def evaluate(*args, **kwargs):
        evaluated.append(True)
        change(store, transport)
        return valid_result()

    monkeypatch.setattr(producer.bridge, "execute_envelope", evaluate)
    with pytest.raises(producer.DirectCkr6Blocked, match="^ckr6-direct-head-or-grant-changed$"):
        make_receipt(store, transport)
    assert evaluated == [True]


@pytest.mark.parametrize("after_evaluation", [False, True])
def test_provider_failure_never_exposes_private_details(env, monkeypatch, after_evaluation):
    _, store, transport = env

    def evaluate(*args, **kwargs):
        transport.unavailable = True
        return valid_result()

    if after_evaluation:
        monkeypatch.setattr(producer.bridge, "execute_envelope", evaluate)
    else:
        transport.unavailable = True
    with pytest.raises(producer.DirectCkr6Blocked) as stopped:
        make_receipt(store, transport)
    assert str(stopped.value) == (
        "ckr6-direct-head-or-grant-changed" if after_evaluation
        else "ckr6-direct-approval-unavailable")


def test_aggregate_requires_independently_verified_run(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    with pytest.raises(aggregate.AggregateBlocked, match="run-untrusted"):
        attest(receipt, store, transport,
               read_run=lambda _: {**verified_run(receipt), "candidate_sha": B})


def test_aggregate_refuses_wrong_run_artifact_digest(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    with pytest.raises(aggregate.AggregateBlocked, match="run-untrusted"):
        attest(receipt, store, transport,
               read_run=lambda _: {**verified_run(receipt), "result_digest": "0" * 64})


def test_aggregate_rechecks_revoked_original_grant(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    store.active = False
    with pytest.raises(aggregate.AggregateBlocked, match="approval-or-head-changed"):
        attest(receipt, store, transport)


def test_aggregate_refuses_superseded_head(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    transport.head = B
    # Receipt and requested head are A; the live PR head is now B.
    with pytest.raises(aggregate.AggregateBlocked, match="approval-or-head-changed"):
        attest(receipt, store, transport)


def test_aggregate_refuses_receipt_for_a_different_requested_head(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    transport.head = B
    with pytest.raises(aggregate.AggregateBlocked, match="head-mismatch"):
        attest(receipt, store, transport, head_sha=B)


def test_dispatch_enqueue_is_idempotent(env):
    queue, _, transport = env
    for _ in range(2):
        assert queue.enqueue_current(
            transport=transport, repository=REPO, pr_number=PR,
            issue_number=ISSUE, now=100) == A
    reserve_producer(queue, A)
    assert queue.claim(repository=REPO, pr_number=PR, now=100).head_sha == A
    assert queue.claim(repository=REPO, pr_number=PR, now=100) is None


def test_dispatch_restart_reclaims_lease_and_fences_old_worker(env):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO,
                          pr_number=PR, issue_number=ISSUE, now=100)
    reserve_producer(queue, A)
    producer = queue.claim(repository=REPO, pr_number=PR, now=100, stage="produce")
    reopened = DurableHeadDispatcher(queue._file)
    assert reopened.claim(repository=REPO, pr_number=PR, now=120, stage="produce") is None
    with pytest.raises(DispatchBlocked, match="producer-attempt-unconfirmed"):
        reopened.claim(repository=REPO, pr_number=PR, now=230, stage="produce")
    reopened.produced(producer, b"signed-record")
    first = reopened.claim(repository=REPO, pr_number=PR, now=231, stage="publish")
    recovered = queue.claim(repository=REPO, pr_number=PR, now=352, stage="publish")
    assert recovered.generation > first.generation
    with pytest.raises(DispatchBlocked, match="claim-stale"):
        reopened.completed(first, verify_published=lambda: True)
    queue.completed(recovered, verify_published=lambda: True)


def test_dispatch_failure_retries_with_bounded_backoff(env):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO,
                          pr_number=PR, issue_number=ISSUE, now=100)
    reserve_producer(queue, A)
    first = queue.claim(repository=REPO, pr_number=PR, now=100)
    queue.produced(first, b"signed-record")
    publisher = queue.claim(repository=REPO, pr_number=PR, now=100, stage="publish")
    queue.failed(publisher, now=100, retryable=True)
    assert queue.claim(repository=REPO, pr_number=PR, now=219) is None
    assert queue.claim(repository=REPO, pr_number=PR, now=220).stage == "publish"


def test_dispatch_new_head_supersedes_stale_worker(env):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO,
                          pr_number=PR, issue_number=ISSUE, now=100)
    reserve_producer(queue, A)
    a = queue.claim(repository=REPO, pr_number=PR, now=100)
    transport.head = B
    queue.enqueue_current(transport=transport, repository=REPO,
                          pr_number=PR, issue_number=ISSUE, now=101)
    with pytest.raises(DispatchBlocked, match="claim-stale"):
        queue.produced(a, b"old")
    reserve_producer(queue, B, now=101)
    b = queue.claim(repository=REPO, pr_number=PR, now=101)
    assert b.head_sha == B


@pytest.mark.parametrize(("observations", "reason"), [
    ((False,), "publication-unverified"),
    ((True, False), "publication-unverified"),
    ((True, None), "publication-unavailable"),
])
def test_dispatch_requires_readback_before_completion(env, observations, reason):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO,
                          pr_number=PR, issue_number=ISSUE, now=100)
    reserve_producer(queue, A)
    a = queue.claim(repository=REPO, pr_number=PR, now=100)
    queue.produced(a, b"signed-receipt")
    b = queue.claim(repository=REPO, pr_number=PR, now=101)
    reads = []

    def verify():
        result = observations[len(reads)]
        reads.append(result)
        if result is None:
            raise OSError("fixture provider unavailable")
        return result

    with pytest.raises(DispatchBlocked, match=reason):
        queue.completed(b, verify_published=verify)
    assert reads == list(observations)
    queue.completed(b, verify_published=lambda: True)
    assert queue.claim(repository=REPO, pr_number=PR, now=102) is None


def test_queue_provider_unavailable_fails_without_enqueue(env):
    queue, _, transport = env
    transport.unavailable = True
    with pytest.raises(DispatchBlocked, match="head-unavailable"):
        queue.enqueue_current(transport=transport, repository=REPO,
                              pr_number=PR, issue_number=ISSUE, now=100)


def test_aggregate_reconcile_never_downgrades_success_on_retry(env):
    _, store, transport = env
    receipt = make_receipt(store, transport)
    verified = attest(receipt, store, transport)
    statuses = {}
    interrupted = True

    def publish(head, context, state, digest):
        if state == "success" and interrupted:
            raise OSError("no provider confirmation")
        statuses[(head, context, digest)] = state

    def read_status(head, context, state, digest):
        return statuses.get((head, context, digest)) == state

    kwargs = dict(
        verified=verified, receipt=receipt, receipt_key=RECEIPT_KEY,
        approval_key=APPROVAL_KEY, store=store, transport=transport,
        read_trusted_run=lambda _: verified_run(receipt), clock=lambda: NOW,
        publish_status=publish, read_status=read_status, cursor_fence=nullcontext,
    )
    with pytest.raises(aggregate.AggregateBlocked, match="publication-unconfirmed"):
        aggregate.reconcile_aggregate_status(**kwargs)
    assert list(statuses.values()) == ["pending"]
    assert store.cursor is None
    interrupted = False
    aggregate.reconcile_aggregate_status(**kwargs)
    assert store.cursor == A
    assert list(statuses.values()) == ["success"]
    aggregate.reconcile_aggregate_status(**kwargs)
    assert list(statuses.values()) == ["success"]


def test_two_stage_runner_persists_receipt_then_confirms_success(env):
    queue, store, transport = env
    enqueue_live_pr(queue, transport=transport, repository=REPO,
                    pr_number=PR, issue_number=ISSUE, now=100)
    reserve_producer(queue, A)
    statuses = {}
    receipt_holder = {}

    def read_run(_):
        # The independent provider must verify a completed producer run and
        # attached artifact; this fake uses the persisted receipt for testing.
        with queue._connect() as con:
            bytes_ = con.execute(
                "SELECT receipt FROM head_attempts WHERE head_sha=?", (A,)).fetchone()[0]
        obj = json.loads(bytes_)
        receipt = producer.DirectCkr6Receipt(obj["payload"], obj["mac"])
        receipt_holder["receipt"] = receipt
        return verified_run(receipt)

    def publish(head, context, state, digest):
        statuses[(head, context, digest)] = state

    def status(head, context, state, digest):
        return statuses.get((head, context, digest)) == state

    common = dict(
        dispatcher=queue, store=store, transport=transport,
        repository=REPO, pr_number=PR, original_metadata=lambda r, n: Meta(),
        approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY,
        trusted_run_id=RUN, clock=lambda: NOW,
        read_trusted_run=read_run, publish_status=publish, read_status=status,
    )
    assert run_once(now=100, **common).state == "awaiting-independent-aggregate"
    restarted = DurableHeadDispatcher(queue._file)
    assert run_once(now=101, **{**common, "dispatcher": restarted}).state == "verified-current-head"
    assert store.cursor == A
    assert run_once(now=102, **{**common, "dispatcher": restarted}).state == "idle"


def test_enqueue_rejects_rewind_after_newer_head(env):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO, pr_number=PR,
                          issue_number=ISSUE, now=100)
    transport.head = B
    queue.enqueue_current(transport=transport, repository=REPO, pr_number=PR,
                          issue_number=ISSUE, now=101)
    transport.head = A
    with pytest.raises(DispatchBlocked, match="head-not-forward"):
        queue.enqueue_current(transport=transport, repository=REPO, pr_number=PR,
                              issue_number=ISSUE, now=102)


def test_enqueue_cas_refuses_stale_b_when_c_wins(env):
    queue, _, transport = env
    queue.enqueue_current(transport=transport, repository=REPO, pr_number=PR,
                          issue_number=ISSUE, now=100)
    transport.head = B
    original_compare = transport.read_base_comparison
    state = {"once": False}

    def race(base, head):
        if base == A and head == B and not state["once"]:
            state["once"] = True
            transport.head = C
            # Simulate a legitimate C descendant accepted by a concurrent
            # worker while this B worker was waiting for its own Git compare.
            transport.read_base_comparison = lambda old, new: {
                "status": "ahead", "base_commit": {"sha": old},
                "merge_base_commit": {"sha": old},
            }
            queue.enqueue_current(transport=transport, repository=REPO,
                                  pr_number=PR, issue_number=ISSUE, now=101)
            transport.read_base_comparison = race
        return original_compare(base, head)

    transport.read_base_comparison = race
    with pytest.raises(DispatchBlocked, match="state-changed"):
        queue.enqueue_current(transport=transport, repository=REPO,
                              pr_number=PR, issue_number=ISSUE, now=101)
    reserve_producer(queue, C, now=101)
    assert queue.claim(repository=REPO, pr_number=PR, now=101).head_sha == C


def test_protected_cursor_refuses_reclaimed_publication_generation(env):
    queue, store, transport = env
    queue.enqueue_current(transport=transport, repository=REPO, pr_number=PR,
                          issue_number=ISSUE, now=100)
    receipt = make_receipt(store, transport)
    reserve_producer(queue, A)
    producer_claim = queue.claim(repository=REPO, pr_number=PR, now=100)
    queue.produced(producer_claim, b"record")
    stale = queue.claim(repository=REPO, pr_number=PR, now=101, lease_seconds=30)
    recovered = DurableHeadDispatcher(queue._file).claim(repository=REPO, pr_number=PR,
                                                        now=132, stage="publish")
    assert recovered.generation > stale.generation
    verified = attest(receipt, store, transport)
    kwargs = dict(
        verified=verified, receipt=receipt, receipt_key=RECEIPT_KEY,
        approval_key=APPROVAL_KEY, store=store, transport=transport,
        read_trusted_run=lambda _: verified_run(receipt), clock=lambda: NOW,
        publish_status=lambda *args: pytest.fail("an advisory success already exists"),
        read_status=lambda *args: True,
    )
    with pytest.raises(aggregate.AggregateBlocked, match="publication-unconfirmed"):
        aggregate.reconcile_aggregate_status(**kwargs, cursor_fence=lambda: queue.cursor_fence(stale))
    assert store.cursor is None
    aggregate.reconcile_aggregate_status(**kwargs, cursor_fence=lambda: queue.cursor_fence(recovered))
    assert store.cursor == A
