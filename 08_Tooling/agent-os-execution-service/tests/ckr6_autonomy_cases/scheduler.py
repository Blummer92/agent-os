"""Scheduler claim and coding continuation contracts.

Imported by test_ckr6_autonomous_e2e.py so existing exact pytest/JUnit test IDs remain stable.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _CONTEXT,
    _SOURCE,
    _ts,
    _ancestors,
    _child_reserve_dispatch,
    _protected_coding_fixture,
    _completion_world,
    _states,
    _drive_to_published_b,
    _terminal_lines,
)


def test_protected_coding_continuation_uses_existing_scheduler_claim(world, tmp_path):
    from workflow_scheduler.models import TaskStatus
    from _scheduler_coding_worker_fixtures import verified_result
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    calls = []

    def invoke(bound):
        calls.append(bound.request_id)
        return verified_result(
            bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
        )

    try:
        outcome = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request,
            repository=repository, provider_invoke=invoke,
            verify_result=lambda *_: True,
        )
        assert outcome.status == "pass"
        assert calls == [request.request_id]
        assert repository.get_task(request.task_id).status is TaskStatus.COMPLETED
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request,
                repository=repository, provider_invoke=invoke,
                verify_result=lambda *_: True,
            )
        assert calls == [request.request_id]
    finally:
        repository.close()


def test_protected_coding_refuses_stale_and_revoked_heads_without_claim(world, tmp_path):
    from workflow_scheduler.models import TaskStatus
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    calls = []
    try:
        args = dict(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request,
            repository=repository, provider_invoke=lambda bound: calls.append(bound) or None,
            verify_result=lambda *_: True,
        )
        with pytest.raises(dispatch.CodingDispatchBlocked, match="head-unverified"):
            dispatch.run_verified_head_coding_stage(**args)
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT

        world.tick()
        world.cycle()
        world.authorize(approval, active=False)
        with pytest.raises(dispatch.CodingDispatchBlocked, match="head-unverified"):
            dispatch.run_verified_head_coding_stage(**args)
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
        assert calls == []
    finally:
        repository.close()


def test_protected_coding_rejects_unapproved_child_even_when_head_verified(world, tmp_path):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.models import TaskStatus

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path, approved=False)
    called = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="owner-approval-missing"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request,
                repository=repository,
                provider_invoke=lambda bound: called.append(bound) or None,
                verify_result=lambda *_: True,
            )
        assert called == []
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("phase", ("restart", "published"))
@pytest.mark.parametrize("scenario", (
    "acknowledged", "already-completed", "completion-error", "continuation-error", "launch-refused",
))
def test_post_proof_continuation_has_one_completion_and_claim_guard_path(
    monkeypatch, phase, scenario,
):
    """Restart and publish share post-proof sequencing but not success states."""
    host = object.__new__(service_mod.Ckr6AutonomyService)
    proof = object()
    seen = []
    host._on_verified_head = lambda _: True
    host._dispatcher = SimpleNamespace(due_stage=lambda **_: (
        None if phase == "restart" else (A, "publish")))
    host._transport = SimpleNamespace(read_pull=lambda _: {"head": {"sha": A}})
    host.verify_coding_head = lambda pr, sha: (proof, None)
    host._withdraw_if_revoked = lambda *_: None
    host._require_status_identity = lambda: None
    host._cycle_args = lambda pr, now: {}
    host._publish_lease = 60  # required by publish-stage run_once invocation
    host._current_binding = lambda *args: None

    def completed(pr, receipt):
        assert pr == PR and receipt is proof
        seen.append("complete")
        if scenario == "completion-error":
            raise RuntimeError("temporary completion failure")
        if scenario == "already-completed":
            return service_mod.ReconcileOutcome(PR, "qa-pending", A)
        return None

    def continue_coding(receipt):
        assert receipt is proof
        seen.append("continue")
        if scenario == "launch-refused":
            raise ValueError("ckr6-guidance-launch-refused: synthetic")
        if scenario == "continuation-error":
            raise RuntimeError("temporary callback failure")

    host._completed_coding = completed
    host._continue_coding = continue_coding
    monkeypatch.setattr(service_mod, "run_once", lambda **_: SimpleNamespace(
        state="verified-current-head", head_sha=A, reason=None))

    result = host.advance(PR, now=0)
    expected = {
        "acknowledged": "coding-continuation-reconciled"
            if phase == "restart" else "verified-current-head",
        "already-completed": "qa-pending",
        "completion-error": "completion-pending",
        "continuation-error": "coding-continuation-pending",
        "launch-refused": "coding-continuation-pending",
    }
    assert result.pr_number == PR
    assert result.state == expected[scenario]
    assert result.head_sha == A
    assert seen == (["complete"] if scenario in (
        "already-completed", "completion-error") else ["complete", "continue"])
    if scenario == "launch-refused":
        assert result.reason == "ckr6-guidance-launch-refused: synthetic"
    if scenario == "completion-error":
        assert result.reason == "ckr6-autonomy-completion-unconfirmed"
    if scenario == "continuation-error":
        assert result.reason == "ckr6-autonomy-coding-continuation-unconfirmed"


def test_host_wakes_coding_on_verified_head_and_reconciles_after_restart(world, tmp_path):
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard

    registered(world)
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    received = []

    def on_head(proof):
        received.append((proof.pr_number, proof.head_sha))
        if len(received) == 1:
            raise RuntimeError("coding service temporarily unavailable")
        return True

    world.host.install_continuation(
        on_verified_head=on_head,
        scheduler_claim_ready=scheduler_claim_guard(
            repository=repository, scheduler_claim=claim, worker_request=request,
        ),
        # Legacy coding-wake fixture; no task has completed here.
        completion=SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None),
    )
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert received == []
    world.run_producer()
    assert received == []
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "coding-continuation-pending"
    assert received == [(PR, A)]
    # Completion is still durably recorded and original worker claim has
    # not been consumed by the event; a later host tick wakes it again.
    resumed = world.host.reconcile()[0]
    assert resumed.state == "coding-continuation-reconciled"
    assert received == [(PR, A), (PR, A)]
    repository.close()


def test_host_never_wakes_coding_before_verified_ckr6_or_after_revocation(world, tmp_path):
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard

    approval = registered(world)
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    received = []
    def on_head(proof):
        received.append(proof)
        return True

    world.host.install_continuation(
        on_verified_head=on_head,
        scheduler_claim_ready=scheduler_claim_guard(
            repository=repository, scheduler_claim=claim, worker_request=request,
        ),
        # Legacy coding-wake fixture; no task has completed here.
        completion=SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None),
    )
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert received == []
    world.run_producer()
    assert received == []
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "verified-current-head"
    assert len(received) == 1
    world.authorize(approval, active=False)
    world.tick()
    world.host.reconcile()
    assert len(received) == 1
    repository.close()


# Adversarial producer recovery: a lease timeout is not a failed workflow run.


@pytest.mark.parametrize("mutation", ["new-head", "revoked-grant", "changed-criteria"])
def test_coding_launch_rechecks_currentness_after_durable_claim(
    world, tmp_path, monkeypatch, mutation
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import TaskStatus

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []
    original = Executor._execute_claimed
    def mutate_before_adapter(self, task, token):
        if mutation == "new-head":
            world.gh.head = C
        elif mutation == "revoked-grant":
            world.authorize(approval, active=False)
        else:
            world.gh.issue_body += "\n- [ ] Newly added criterion.\n"
        return original(self, task, token)
    monkeypatch.setattr(Executor, "_execute_claimed", mutate_before_adapter)
    try:
        result = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=repository,
            provider_invoke=lambda bound: launches.append(bound) or None,
            verify_result=lambda *_: True,
        )
        assert result.status != "pass"
        assert launches == []
        assert repository.get_task(request.task_id).status is not TaskStatus.COMPLETED
    finally:
        repository.close()


def test_coding_request_using_current_head_as_base_is_rejected(world, tmp_path):
    from dataclasses import replace
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.models import TaskStatus

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    called = []
    try:
        wrong_base = replace(request, base_sha=B, request_id="")
        matching_claim = {**claim, "request_id": wrong_base.request_id}
        with pytest.raises(dispatch.CodingDispatchBlocked, match="worker-binding-mismatch"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=matching_claim, worker_request=wrong_base,
                repository=repository,
                provider_invoke=lambda bound: called.append(bound),
                verify_result=lambda *_: True,
            )
        assert called == []
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("invalid_stage", ["no-guard", "missing-row", "blocked", "superseded"])
def test_completed_ckr6_cannot_wake_without_exact_scheduler_claim(
    world, tmp_path, invalid_stage,
):
    """A CKR6 receipt is evidence, never a replacement for Scheduler authority."""
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard
    from workflow_scheduler.models import TaskStatus
    from workflow_scheduler.repository import SQLiteRepository

    registered(world)
    world.cycle()
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    callback_calls = []
    world.host._on_verified_head = lambda proof: callback_calls.append(proof) or True
    try:
        if invalid_stage == "no-guard":
            world.host._scheduler_claim_ready = None
        else:
            if invalid_stage == "missing-row":
                # The protected Scheduler volume may be replaced after a crash.
                repository.close()
                lost = tmp_path / "empty-scheduler"
                lost.mkdir(mode=0o700)
                repository = SQLiteRepository(str(lost / "tasks.sqlite"))
                (lost / "tasks.sqlite").chmod(0o600)
            elif invalid_stage == "blocked":
                task = repository.get_task(request.task_id)
                task.status = TaskStatus.CANCELLED
                assert repository.update_task(task)
            else:
                claim = {**claim, "head_sha": B}
            world.host._scheduler_claim_ready = scheduler_claim_guard(
                repository=repository, scheduler_claim=claim, worker_request=request,
            )
        assert world.host.verify_coding_head(PR, A)[0].head_sha == A
        outcome = world.host.reconcile()[0]
        assert outcome.state == "coding-continuation-pending"
        assert callback_calls == []
    finally:
        repository.close()


@pytest.mark.parametrize("mutation", ["new-head", "revoked-grant", "changed-criteria"])
def test_coding_result_is_not_accepted_after_provider_mutates_binding(
    world, tmp_path, mutation,
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from workflow_scheduler.models import TaskStatus

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []

    def invoke(bound):
        launches.append(bound.request_id)
        if mutation == "new-head":
            world.gh.head = C
        elif mutation == "revoked-grant":
            world.authorize(approval, active=False)
        else:
            world.gh.issue_body += "\n- [ ] New scope requirement after provider launch."
        return verified_result(
            bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
        )

    try:
        outcome = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=repository,
            provider_invoke=invoke, verify_result=lambda *_: True,
        )
        assert outcome.status != "pass"
        assert launches == [request.request_id]
        task = repository.get_task(request.task_id)
        assert task.status is TaskStatus.RUNNING
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        # No second execution can consume the same external launch permit.
        with pytest.raises(dispatch.CodingDispatchBlocked):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request, repository=repository,
                provider_invoke=invoke, verify_result=lambda *_: True,
            )
        assert launches == [request.request_id]
    finally:
        repository.close()


def test_interrupted_coding_stage_reconciles_original_claim_without_relaunch(
    world, tmp_path,
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from workflow_scheduler.models import TaskStatus
    from workflow_scheduler.repository import SQLiteRepository

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []

    def lost_receipt(bound):
        launches.append(bound.request_id)
        raise RuntimeError("provider returned after caller lost reply")

    result = dispatch.run_verified_head_coding_stage(
        service=world.host, pr_number=PR, head_sha=B,
        scheduler_claim=claim, worker_request=request, repository=repository,
        provider_invoke=lost_receipt, verify_result=lambda *_: True,
    )
    assert result.status == "blocked"
    assert len(launches) == 1
    assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
    path = repository.db_path
    repository.close()

    resumed = SQLiteRepository(path)
    try:
        def never_launch(_):
            pytest.fail("reconciliation must not invoke coding provider")
        options = dict(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=resumed,
            provider_invoke=never_launch, verify_result=lambda *_: True,
        )
        with pytest.raises(dispatch.CodingDispatchBlocked, match="reconciliation-required"):
            dispatch.run_verified_head_coding_stage(**options)
        assert resumed.get_task(request.task_id).status is TaskStatus.RUNNING

        reads = []
        def read_only(bound):
            reads.append(bound.request_id)
            return verified_result(
                bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
            )

        assert dispatch.run_verified_head_coding_stage(
            **options, read_result=read_only,
        ) is True
        assert reads == [request.request_id]
        assert launches == [request.request_id]
        assert resumed.get_task(request.task_id).status is TaskStatus.COMPLETED
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            dispatch.run_verified_head_coding_stage(
                **options, read_result=read_only,
            )
        assert reads == [request.request_id]
    finally:
        resumed.close()


# ------------------------------------------- post-coding completion (#4254 P1)


def test_continuation_can_be_installed_only_once(world):
    completion = SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None)
    world.host.install_continuation(
        on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: False,
        completion=completion)
    with pytest.raises(ValueError, match="already-installed"):
        world.host.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError):
        type(world.host).install_continuation(
            world.producer, on_verified_head=None, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError, match="completion-invalid"):
        world.producer.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError, match="completion-invalid"):
        world.producer.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True,
            completion=object())


def test_sweep_pages_past_one_hundred_targets_without_global_failure(world, monkeypatch):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedApprovalState

    registered(world)
    permissive = ProtectedApprovalState(world.state / "approvals.db", original_is_active=lambda _r: True)
    for number in range(10000, 10150):
        permissive.publish_active(REPO, number, b"unrelated-installed-record")
    seen = []
    monkeypatch.setattr(world.host, "_reconcile_target",
                        lambda repository, pr, now: seen.append(pr) or service_mod.ReconcileOutcome(pr, "idle"))
    outcomes = world.host.reconcile()
    assert len(outcomes) == 151 and sorted(seen) == sorted({PR, *range(10000, 10150)})


@pytest.mark.parametrize("flag, error", [
    ("", None), ("disabled", None), ("on", "continuation-invalid"),
])
def test_continuation_loader_is_default_off(flag, error):
    from agent_os_execution_service.ckr6_production import autonomous_cli

    calls = []
    service = SimpleNamespace(_on_verified_head=None, _scheduler_claim_ready=None)
    env = {"AGENT_OS_CKR6_CONTINUATION": flag} if flag else {}
    if error is None:
        autonomous_cli._install_continuation(env, service)
        assert calls == []
    else:
        with pytest.raises(autonomous_cli.ConfigError, match=error):
            autonomous_cli._install_continuation(env, service)


@pytest.mark.parametrize("bindings, error", [
    ("missing-installation", "continuation-unavailable"),
    ("no-loader", "continuation-bindings-missing"),
    ("loader-installs-nothing", "continuation-not-installed"),
    ("installs-without-completion", "continuation-not-installed"),
    ("installs", None),
])
def test_enabled_continuation_requires_owner_installed_bindings(monkeypatch, bindings, error):
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    from agent_os_execution_service.ckr6_production import autonomous_cli

    service = SimpleNamespace(_on_verified_head=None, _scheduler_claim_ready=None,
                              _completion=None)

    def install(target):
        target._on_verified_head = target._scheduler_claim_ready = lambda _p: True
        if bindings == "installs":
            target._completion = SimpleNamespace(
                after_coding=lambda *_: None, terminal=lambda *_: None)

    def load():
        if bindings == "missing-installation":
            raise protected.ProtectedHostBlocked("ckr6-host-installation-missing")
        if bindings == "no-loader":
            return SimpleNamespace()
        if bindings == "loader-installs-nothing":
            return SimpleNamespace(load_autonomous_continuation=lambda _s: None)
        return SimpleNamespace(load_autonomous_continuation=install)

    monkeypatch.setattr(protected, "_load_protected_host", load)
    env = {"AGENT_OS_CKR6_CONTINUATION": "enabled"}
    if error is None:
        autonomous_cli._install_continuation(env, service)
        assert callable(service._on_verified_head)
    else:
        with pytest.raises(autonomous_cli.ConfigError, match=error):
            autonomous_cli._install_continuation(env, service)


@pytest.mark.parametrize("stage", ["restart", "publish"])
@pytest.mark.parametrize("revoked", [True, False])
def test_reverification_failure_preserves_head_and_withdrawal_scope(monkeypatch, stage, revoked):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    due = Mock(return_value=None if stage == "restart" else (A, "publish"))
    host._dispatcher = SimpleNamespace(due_stage=due)
    host._transport = Mock()
    host._transport.read_pull.return_value = {"head": {"sha": B}}
    host._on_verified_head = Mock()
    host.verify_coding_head = Mock(side_effect=ValueError("unverified"))
    withdrawn = service_mod.ReconcileOutcome(PR, "withdrawn", B)
    host._withdraw_if_revoked = Mock(return_value=withdrawn if revoked else None)
    host._require_status_identity = Mock()
    host._cycle_args = Mock(return_value={"clock": 3})
    host._publish_lease = 71
    host._current_binding = Mock()
    run = Mock(return_value=service_mod.ReconcileOutcome(PR, "verified-current-head", C))
    monkeypatch.setattr(service_mod, "run_once", run)

    result = host.advance(PR, now=17)
    due.assert_called_once_with(repository=service_mod.GITHUB_REPOSITORY, pr_number=PR, now=17)
    host._on_verified_head.assert_not_called()
    if stage == "restart":
        host._transport.read_pull.assert_called_once_with(PR)
        host.verify_coding_head.assert_called_once_with(PR, B)
        host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)
        assert result == (withdrawn if revoked else service_mod.ReconcileOutcome(PR, "idle"))
        run.assert_not_called()
    else:
        host._cycle_args.assert_called_once_with(PR, 17)
        callback = run.call_args.kwargs["after_publish"]
        run.assert_called_once_with(clock=3, stage="publish", trusted_run_id="0",
                                    lease_seconds=71, after_publish=callback)
        callback(B)
        host._current_binding.assert_called_once_with(PR, B)
        host.verify_coding_head.assert_called_once_with(PR, C)
        host._withdraw_if_revoked.assert_not_called()
        assert result == service_mod.ReconcileOutcome(
            PR, "coding-continuation-pending", C, "ckr6-autonomy-coding-continuation-unconfirmed")


@pytest.mark.parametrize("state", ["blocked", "retry-pending", "verified-current-head"])
def test_publish_without_continuation_only_checks_withdrawal_for_failed_states(monkeypatch, state):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    host._dispatcher = SimpleNamespace(due_stage=lambda **kw: (A, "publish"))
    host._require_status_identity = Mock()
    host._cycle_args = Mock(return_value={})
    host._publish_lease = 60
    host._on_verified_head = None
    host._withdraw_if_revoked = Mock(return_value=None)
    outcome = service_mod.ReconcileOutcome(PR, state, B, "specific-reason")
    monkeypatch.setattr(service_mod, "run_once", lambda **kw: outcome)
    assert host.advance(PR, now=3) == outcome
    if state == "verified-current-head":
        host._withdraw_if_revoked.assert_not_called()
    else:
        host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)


@pytest.mark.parametrize("error", [service_mod.ProtectedStateBlocked, service_mod.TaskApprovalBlocked,
                                   service_mod.DispatchBlocked])
def test_advance_blocked_preserves_reason_and_withdrawal_target(error):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    reason = "ckr6-policy-blocked"
    host._dispatcher = SimpleNamespace(due_stage=Mock(side_effect=error(reason)))
    host._withdraw_if_revoked = Mock(return_value=None)
    assert host.advance(PR, now=1) == service_mod.ReconcileOutcome(PR, "blocked", None, reason)
    host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)


@pytest.mark.parametrize("pr_number", [PR, PR + 1])
@pytest.mark.parametrize("idle_path", ["no-continuation", "already-dispatched"])
def test_advance_idle_preserves_exact_pr_identity_without_widening_authority(
    pr_number, idle_path,
):
    """A no-op is scoped to its original PR, not an unidentified global idle."""
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    if idle_path == "no-continuation":
        host._dispatcher = SimpleNamespace(due_stage=Mock(return_value=None))
        host._on_verified_head = None
    else:
        host._dispatcher = SimpleNamespace(
            due_stage=Mock(
                side_effect=service_mod.DispatchBlocked(
                    "ckr6-dispatch-already-dispatched"
                )
            )
        )
        host._withdraw_if_revoked = Mock()

    result = host.advance(pr_number, now=29)

    host._dispatcher.due_stage.assert_called_once_with(
        repository=service_mod.GITHUB_REPOSITORY, pr_number=pr_number, now=29
    )
    assert result == service_mod.ReconcileOutcome(pr_number, "idle")
    assert result.pr_number == pr_number
    assert result.head_sha is None
    assert result.reason is None
    if idle_path == "already-dispatched":
        host._withdraw_if_revoked.assert_not_called()


__all__ = [
    "test_protected_coding_continuation_uses_existing_scheduler_claim",
    "test_protected_coding_refuses_stale_and_revoked_heads_without_claim",
    "test_protected_coding_rejects_unapproved_child_even_when_head_verified",
    "test_post_proof_continuation_has_one_completion_and_claim_guard_path",
    "test_host_wakes_coding_on_verified_head_and_reconciles_after_restart",
    "test_host_never_wakes_coding_before_verified_ckr6_or_after_revocation",
    "test_coding_launch_rechecks_currentness_after_durable_claim",
    "test_coding_request_using_current_head_as_base_is_rejected",
    "test_completed_ckr6_cannot_wake_without_exact_scheduler_claim",
    "test_coding_result_is_not_accepted_after_provider_mutates_binding",
    "test_interrupted_coding_stage_reconciles_original_claim_without_relaunch",
    "test_continuation_can_be_installed_only_once",
    "test_sweep_pages_past_one_hundred_targets_without_global_failure",
    "test_continuation_loader_is_default_off",
    "test_enabled_continuation_requires_owner_installed_bindings",
    "test_reverification_failure_preserves_head_and_withdrawal_scope",
    "test_publish_without_continuation_only_checks_withdrawal_for_failed_states",
    "test_advance_blocked_preserves_reason_and_withdrawal_target",
    "test_advance_idle_preserves_exact_pr_identity_without_widening_authority",
]
