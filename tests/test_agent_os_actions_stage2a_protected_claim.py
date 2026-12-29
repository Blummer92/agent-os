"""Adversarial protected-host claim qualification against canonical SQLite."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from scripts.agent_os_actions_stage2a_protected_claim import (
    QualificationBlocked, RunIdentity, fixture_task_payload,
    reserve_qualification_only,
)
from workflow_scheduler.models import Task, TaskMode, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

RUN = RunIdentity(repository="Blummer92/agent-os", head_sha="a" * 40,
                  run_id=9001, run_attempt=1)


def db(tmp_path, *, task=None, path="host.sqlite"):
    repo = SQLiteRepository(str(tmp_path / path))
    repo.create_task(task or Task(
        id="qa-task", workflow_id="qual-workflow", type="test",
        owner="agent-os-stage2a-qualification",
        action="read:actions-stage2a-qualification",
        idempotency_key="one-approved-qualification",
        mode=TaskMode.GATE, status=TaskStatus.APPROVED,
        payload=fixture_task_payload(RUN),
    ))
    return repo


def reserve(repository, *, run=RUN, reader=None, grant=None, task_id="qa-task"):
    return reserve_qualification_only(
        scheduler=repository, task_id=task_id, requested_run=run,
        read_authenticated_run=(lambda: run) if reader is None else reader,
        verify_original_grant=(lambda: True) if grant is None else grant,
    )


def test_shared_store_one_claim_no_token_returned_and_restart_fenced(tmp_path):
    first = db(tmp_path)
    second = SQLiteRepository(first.db_path)
    result = reserve(first).public()
    assert result["state"] == "qualification-claim-held"
    assert result["reason"] == "synthetic-gate-task-only"
    assert not any("token" in key for key in result)
    assert "claim_token" not in str(result)
    for key in ("execution_authorized", "redispatch_authorized",
                "settlement_authorized", "publication_authorized"):
        assert result[key] is False
    with pytest.raises(QualificationBlocked, match="scheduler-task-not-claimable"):
        reserve(second)
    assert SQLiteRepository(first.db_path).get_task("qa-task").status is TaskStatus.RUNNING


def test_two_independent_clients_share_only_original_claim(tmp_path):
    first = db(tmp_path)
    another = SQLiteRepository(first.db_path)
    gate = Barrier(2)

    def one(repo):
        def read():
            gate.wait(timeout=10)
            return RUN
        # Only the FIRST run reader is synchronized. The second read is the
        # exact pre-claim recheck; the real SQLite store arbitrates the winner.
        counter = iter((read, lambda: RUN))
        def bounded():
            return next(counter)()
        try:
            return reserve(repo, reader=bounded).state
        except QualificationBlocked as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = list(pool.map(one, (first, another)))
    assert sorted((left, right)).count("qualification-claim-held") == 1
    assert SQLiteRepository(first.db_path).try_claim_execution("qa-task") is None


def test_revoked_grant_never_claims(tmp_path):
    repo = db(tmp_path)
    with pytest.raises(QualificationBlocked, match="original-grant-not-confirmed"):
        reserve(repo, grant=lambda: False)
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


def test_unauthenticated_or_stale_run_never_claims(tmp_path):
    repo = db(tmp_path)
    wrong = RunIdentity(repository=RUN.repository, head_sha="b" * 40,
                        run_id=RUN.run_id, run_attempt=RUN.run_attempt)
    with pytest.raises(QualificationBlocked, match="provider-run-identity-mismatch"):
        reserve(repo, reader=lambda: wrong)
    with pytest.raises(QualificationBlocked, match="scheduler-run-binding-mismatch"):
        reserve(repo, run=wrong)
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


def test_rerun_attempt_cannot_rebind_original_task(tmp_path):
    repo = db(tmp_path)
    newer = RunIdentity(repository=RUN.repository, head_sha=RUN.head_sha,
                        run_id=RUN.run_id, run_attempt=2)
    with pytest.raises(QualificationBlocked, match="scheduler-run-binding-mismatch"):
        reserve(repo, run=newer)
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


def test_provider_drift_before_atomic_claim_refuses(tmp_path):
    repo = db(tmp_path)
    reads = iter((RUN, RunIdentity(repository=RUN.repository,
                                  head_sha="b" * 40, run_id=RUN.run_id,
                                  run_attempt=RUN.run_attempt)))
    with pytest.raises(QualificationBlocked, match="provider-run-identity-changed"):
        reserve(repo, reader=lambda: next(reads))
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


def test_uncertain_provider_reader_fails_without_claim(tmp_path):
    repo = db(tmp_path)
    def unavailable():
        raise OSError("network failure")
    with pytest.raises(QualificationBlocked, match="independent-host-verification-unavailable"):
        reserve(repo, reader=unavailable)
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


def test_uncertain_claim_is_never_recovered_by_rerun(tmp_path):
    repo = db(tmp_path)
    assert reserve(repo).state == "qualification-claim-held"
    with pytest.raises(QualificationBlocked, match="scheduler-task-not-claimable"):
        reserve(repo)
    assert repo.try_claim_execution("qa-task", prearm_external_reconciliation=True) is None


@pytest.mark.parametrize("changes", [
    {"owner": "other"},
    {"action": "coding-worker:implement"},
    {"mode": TaskMode.PRODUCTION},
    {"production_ready": True},
    {"approval_required": True},
    {"status": TaskStatus.PENDING},
    {"payload": {"marker": "untrusted", "run": RUN.payload()}},
    {"payload": fixture_task_payload(
        RunIdentity(repository=RUN.repository, head_sha=RUN.head_sha,
                    run_id=RUN.run_id, run_attempt=2))},
])
def test_nonqualifying_task_never_claimed(tmp_path, changes):
    values = dict(
        id="qa-task", workflow_id="qual-workflow", type="test",
        owner="agent-os-stage2a-qualification",
        action="read:actions-stage2a-qualification",
        idempotency_key="one-approved-qualification",
        mode=TaskMode.GATE,
        status=TaskStatus.APPROVED,
        payload=fixture_task_payload(RUN),
    )
    values.update(changes)
    repository = db(tmp_path, task=Task(**values))
    with pytest.raises(QualificationBlocked):
        reserve(repository)
    assert repository.get_task("qa-task").status is not TaskStatus.RUNNING


def test_lost_confirmation_after_claim_keeps_original_fence(tmp_path, monkeypatch):
    repo = db(tmp_path)
    real_get = repo.get_task
    counter = {"reads": 0}

    def lost_readback(task_id):
        counter["reads"] += 1
        if counter["reads"] == 2:
            raise OSError("acknowledgement lost")
        return real_get(task_id)

    monkeypatch.setattr(repo, "get_task", lost_readback)
    with pytest.raises(QualificationBlocked, match="scheduler-claim-readback-uncertain"):
        reserve(repo)
    # An ambiguous response is NOT a reason to release or repeat the claim.
    restart = SQLiteRepository(repo.db_path)
    assert restart.get_task("qa-task").status is TaskStatus.RUNNING
    assert restart.try_claim_execution("qa-task") is None


def test_unexpected_payload_state_after_claim_refuses_and_remains_fenced(tmp_path, monkeypatch):
    repo = db(tmp_path)
    real_get = repo.get_task
    reads = {"count": 0}

    def unexpected_marker(task_id):
        reads["count"] += 1
        task = real_get(task_id)
        if reads["count"] == 2:
            task.payload["external_execution_state"] = "confirmed"
        return task

    monkeypatch.setattr(repo, "get_task", unexpected_marker)
    with pytest.raises(QualificationBlocked, match="scheduler-claim-readback-uncertain"):
        reserve(repo)
    restarted = SQLiteRepository(repo.db_path)
    assert restarted.get_task("qa-task").status is TaskStatus.RUNNING
    assert restarted.try_claim_execution("qa-task") is None


def test_bad_host_ports_fail_closed_without_claim(tmp_path):
    repo = db(tmp_path)
    with pytest.raises(QualificationBlocked, match="trusted-host-ports-unavailable"):
        reserve_qualification_only(scheduler=repo, task_id="qa-task",
                                   requested_run=RUN,
                                   read_authenticated_run=None,
                                   verify_original_grant=lambda: True)
    assert repo.get_task("qa-task").status is TaskStatus.APPROVED


@pytest.mark.parametrize("name", ["", "something/else"])
def test_bad_repo_and_sha_blocked(name):
    with pytest.raises(QualificationBlocked):
        RunIdentity(repository=name, head_sha="a" * 40, run_id=1,
                    run_attempt=1)
