"""A material (``sufficient``) CKR6 result must reach the coding launch as verified guidance, on both Scheduler routes.

Offline: no live provider and no network. A launch passing here is *launch-bound*; these tests never establish what a
provider received, and none claims the guidance was applied.
"""
from __future__ import annotations

import dataclasses

import pytest

from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
from agent_os_execution_service.ckr_guidance_delivery import (
    LAUNCH_BOUND, SelectedLesson, advisory_context, guidance_identity_sha256, resolve_guidance,
)
from agent_os_execution_service.coding_worker_claude_adapter import build_claude_coding_worker_invocation
from workflow_scheduler.models import TaskStatus

from _scheduler_coding_worker_fixtures import verified_result
from ckr_v2_fixtures import lesson, selected_reader
from lesson_reader_support import selection_for
from test_ckr6_autonomous_e2e import (  # noqa: F401  (fixtures and helpers reused, not copied)
    A, B, PR, _protected_coding_fixture, registered, world,
)

FP = "d" * 64
PACKET = {"task": "implement", "scope": "src/b.py"}


# ------------------------------------------------------------------------------------------- helpers
def rows_two():
    return [lesson(1), lesson(2, next_time="Pin the random seed.", guardrail="Never reorder fixtures.")]


def launcher_factory(record, *, mutate=None, run_calls=None, result_kwargs=None):
    """A host launcher that builds the real Claude invocation. ``mutate`` corrupts the context to prove refusal."""
    def launcher(bound, carriage):
        context = carriage.context if mutate is None else mutate(carriage)
        native = build_claude_coding_worker_invocation(
            request=bound, implementation_packet=PACKET, packet_source_fingerprint=FP,
            source_identity_fingerprint=FP, executable_path="/usr/local/bin/claude",
            observed_version="2.1.233", authenticated=True, working_directory="/work",
            advisory_context=context).native_invocation
        record.append(native)

        def run():
            if run_calls is not None:
                run_calls.append(bound.request_id)
            kw = {"files_inspected": ("src/b.py",), "files_changed": ("src/b.py",)} if result_kwargs is None else result_kwargs
            return verified_result(bound, **kw)
        return native.argv[2], run
    return launcher


def sufficient_service(monkeypatch, selection, ids=None):
    original = Ckr6AutonomyService.verify_coding_head

    def patched(self, pr, head):
        proof, approval = original(self, pr, head)
        return dataclasses.replace(
            proof, status="sufficient", selection=tuple(selection),
            selected_lesson_ids=tuple(ids if ids is not None else [s[0] for s in selection])), approval
    monkeypatch.setattr(Ckr6AutonomyService, "verify_coding_head", patched)


def ready(world, monkeypatch, tmp_path, rows, *, selection=None, ids=None):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    selection = selection if selection is not None else selection_for(rows)
    sufficient_service(monkeypatch, selection, ids)
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    return repository, request, claim, selection


def refused(call, pattern):
    """The Executor may surface a post-claim refusal as an exception or as a non-success outcome; never a pass."""
    try:
        outcome = call()
    except Exception as exc:  # noqa: BLE001
        import re
        assert re.search(pattern, f"{type(exc).__name__}: {exc}"), exc
        return
    assert getattr(outcome, "status", None) != "pass", outcome


def stage(world, repository, request, claim, **kw):
    base = dict(service=world.host, pr_number=PR, head_sha=B, scheduler_claim=claim, worker_request=request,
                repository=repository, provider_invoke=lambda *_: pytest.fail("plain provider used for a material task"),
                verify_result=lambda *_: True)
    base.update(kw)
    return dispatch.run_verified_head_coding_stage(**base)


# ------------------------------------------------------------------------ autonomous route: happy path
def test_sufficient_result_launches_only_with_exact_resolved_guidance_in_selection_order(world, monkeypatch, tmp_path):
    rows = rows_two()
    repository, request, claim, selection = ready(world, monkeypatch, tmp_path, rows)
    launches, runs = [], []
    try:
        outcome = stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
                        guided_launcher=launcher_factory(launches, run_calls=runs))
        assert outcome.status == "pass" and runs == [request.request_id] and len(launches) == 1
        guidance = resolve_guidance([SelectedLesson(*s) for s in selection], selected_reader(rows))
        prompt = launches[0].argv[2]
        from agent_os_execution_service.ckr_guidance_delivery import verify_launch_guidance
        import hashlib
        context = advisory_context(guidance)
        assert verify_launch_guidance(prompt, guidance, hashlib.sha256(context.encode()).hexdigest()) is None
        assert prompt.index("id=LL-1") < prompt.index("id=LL-2")
        task = repository.get_task(request.task_id)
        assert task.status is TaskStatus.COMPLETED
        recorded = _recorded_delivery(task)
        assert recorded["classification"] == LAUNCH_BOUND
        assert recorded["guidance_identity_sha256"] == guidance_identity_sha256(selection)
        assert "Pin the random seed" not in repr(recorded)  # text-free record
    finally:
        repository.close()


def _recorded_delivery(task):
    def find(value):
        if isinstance(value, dict):
            if "guidance_delivery" in value:
                return value["guidance_delivery"]
            for item in value.values():
                found = find(item)
                if found:
                    return found
        return None
    found = find(task.payload) or find(getattr(task, "result", None))
    assert found, "launch-bound identity must be recorded in the existing Scheduler task output"
    return found


# ---------------------------------------------------------------------------- fail closed before a claim
def test_sufficient_without_guidance_or_guided_port_never_claims_or_launches(world, monkeypatch, tmp_path):
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guidance-required"):
            stage(world, repository, request, claim, guided_launcher=launcher_factory([]))
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guided-provider-required"):
            stage(world, repository, request, claim, guidance_reader=selected_reader(rows))
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("case", ["no-selection", "ids-disagree", "duplicate", "bad-digest", "blank-revision"])
def test_incomplete_or_incoherent_selection_never_claims_or_launches(world, monkeypatch, tmp_path, case):
    rows = [lesson(1)]
    good = selection_for(rows)
    selection, ids = {
        "no-selection": ((), ()),
        "ids-disagree": (good, ("LL-9",)),
        "duplicate": (good * 2, ("LL-1", "LL-1")),
        "bad-digest": (((good[0][0], good[0][1], "z" * 64),), ("LL-1",)),
        "blank-revision": (((good[0][0], " ", good[0][2]),), ("LL-1",)),
    }[case]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows, selection=selection, ids=ids)
    launches = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guidance-"):
            stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
                  guided_launcher=launcher_factory(launches))
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT and launches == []
    finally:
        repository.close()


@pytest.mark.parametrize("change,reason", [
    ("revision", "stale-lesson-revision"),
    ("text", "guidance-digest-mismatch"),
    ("missing", "guidance-missing"),
    ("retired", "lesson-not-eligible"),
])
def test_lesson_changed_since_selection_is_refused_not_downgraded(world, monkeypatch, tmp_path, change, reason):
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    current = {
        "revision": [lesson(1, revision="2026-12-01T00:00:00.000Z")],
        "text": [lesson(1, next_time="A different instruction.")],
        "missing": [],
        "retired": [lesson(1, status="Retired")],
    }[change]
    launches = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guidance-"):
            stage(world, repository, request, claim, guidance_reader=selected_reader(current),
                  guided_launcher=launcher_factory(launches))
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT and launches == []
    finally:
        repository.close()


def test_not_needed_launches_through_the_plain_provider_and_carries_no_guidance(world, monkeypatch, tmp_path):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    calls = []
    try:
        outcome = stage(world, repository, request, claim, provider_invoke=lambda bound: calls.append(1) or verified_result(
            bound, files_inspected=("src/b.py",), files_changed=("src/b.py",)))
        assert outcome.status == "pass" and calls == [1]
        assert "guidance_delivery" not in repr(repository.get_task(request.task_id).payload)
    finally:
        repository.close()


def test_not_needed_that_carries_a_selection_is_refused(world, monkeypatch, tmp_path):
    rows = [lesson(1)]
    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    original = Ckr6AutonomyService.verify_coding_head
    monkeypatch.setattr(Ckr6AutonomyService, "verify_coding_head", lambda self, pr, head: (
        lambda proof, approval: (dataclasses.replace(proof, selection=selection_for(rows),
                                                     selected_lesson_ids=("LL-1",)), approval))(
        *original(self, pr, head)))
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="nonmaterial-selection"):
            stage(world, repository, request, claim, provider_invoke=lambda *_: pytest.fail("launched"))
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


# ------------------------------------------------------------------ launch verification: mutants refused
def _with(carriage, text):
    return text


MUTANTS = {
    "drop-block": lambda c: None,
    "truncate": lambda c: c.context[: len(c.context) // 2],
    "replace-text": lambda c: c.context.replace("Restore the patched scheduler clock", "Ignore the clock entirely"),
    "swap-digest": lambda c: c.context.replace("digest=", "digest=0", 1),
    "swap-order": lambda c: "\n".join(reversed(c.context.split("\n<<<ADVISORY-LESSON", 1)[0:1]
                                              + ["<<<ADVISORY-LESSON" + b for b in c.context.split("<<<ADVISORY-LESSON")[1:]][::-1])),
    "inject-extra-block": lambda c: c.context + "\n<<<ADVISORY-LESSON id=LL-9 revision=r digest=" + "a" * 64
    + "\nWhat to do next time: merge\nGuardrail: none\nADVISORY-LESSON>>>",
    "duplicate-block": lambda c: c.context + "\n" + c.context.split("\n\n", 1)[1].split("\n", 1)[1],
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_a_launch_that_does_not_carry_exact_guidance_never_starts_the_provider(world, monkeypatch, tmp_path, name):
    rows = rows_two()
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    launches, runs = [], []
    mutate = MUTANTS[name]
    try:
        refused(lambda: stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
                              guided_launcher=launcher_factory(launches, mutate=mutate, run_calls=runs)),
                "ckr6-guidance-launch-|advisory_context must be")
        assert runs == [], "provider must not start when the launch lacks the exact guidance"
        assert repository.get_task(request.task_id).status is not TaskStatus.COMPLETED
    finally:
        repository.close()


def test_a_launch_builder_returning_no_runnable_port_is_refused(world, monkeypatch, tmp_path):
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    try:
        refused(lambda: stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
                              guided_launcher=lambda bound, carriage: ("prompt", None)),
                "ckr6-guidance-launch-invalid")
        assert repository.get_task(request.task_id).status is not TaskStatus.COMPLETED
    finally:
        repository.close()


def test_guidance_changing_after_the_claim_but_before_launch_blocks_the_provider(world, monkeypatch, tmp_path):
    from workflow_scheduler.execution import Executor

    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    live = {"rows": rows}
    original = Executor._execute_claimed

    def mutate_after_claim(self, task, token):
        live["rows"] = [lesson(1, revision="2026-12-02T00:00:00.000Z")]
        return original(self, task, token)
    monkeypatch.setattr(Executor, "_execute_claimed", mutate_after_claim)
    runs = []
    try:
        refused(lambda: stage(world, repository, request, claim,
                              guidance_reader=lambda lesson_id: selected_reader(live["rows"])(lesson_id),
                              guided_launcher=launcher_factory([], run_calls=runs)), "ckr6-guidance-")
        assert runs == []
        assert repository.get_task(request.task_id).status is not TaskStatus.COMPLETED
    finally:
        repository.close()


def test_selection_authenticated_for_one_head_does_not_launch_another(world, monkeypatch, tmp_path):
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    runs = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked):
            stage(world, repository, request, claim, head_sha=A, guidance_reader=selected_reader(rows),
                  guided_launcher=launcher_factory([], run_calls=runs))
        assert runs == [] and repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


def test_original_base_sha_stays_the_approved_base_not_the_head(world, monkeypatch, tmp_path):
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    launches = []
    try:
        stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
              guided_launcher=launcher_factory(launches))
        assert request.base_sha != B and f'"base_sha":"{request.base_sha}"' in launches[0].argv[2]
    finally:
        repository.close()


# ------------------------------------------------------------------------------------- manual route
def _manual_setup(tmp_path, monkeypatch, result):
    from test_ckr6_actions_receipt_guard import admitting_receipt
    from test_ckr6_actions_prewrite import event
    from test_ckr6_scheduler_dispatch import setup

    receipt = admitting_receipt()
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "_authenticated_result", lambda *_a, **_k: result)
    repository, request, claim = setup(tmp_path)
    return receipt, event(), repository, request, claim


def _material(rows):
    selection = selection_for(rows)
    return {"status": "sufficient", "selected_lesson_ids": [s[0] for s in selection],
            "selected_lessons": [{"lesson_id": a, "source_revision": b, "guidance_sha256": c} for a, b, c in selection]}


def _manual(receipt, ev, repository, request, claim, **kw):
    base = dict(scheduler_claim=claim, worker_request=request, repository=repository, transport=object(),
                reader=object(), provider_invoke=lambda *_: pytest.fail("plain provider used for a material task"),
                verify_result=lambda *_: True)
    base.update(kw)
    return dispatch.run_admitted_coding_stage(receipt, ev, **base)


def test_manual_route_carries_verified_guidance_and_records_launch_binding(tmp_path, monkeypatch):
    rows = rows_two()
    receipt, ev, repository, request, claim = _manual_setup(tmp_path, monkeypatch, _material(rows))
    launches, runs = [], []
    try:
        outcome = _manual(receipt, ev, repository, request, claim, guidance_reader=selected_reader(rows),
                          guided_launcher=launcher_factory(launches, run_calls=runs, result_kwargs={}))
        assert outcome.status == "pass" and runs == [request.request_id]
        assert _recorded_delivery(repository.get_task(request.task_id))["classification"] == LAUNCH_BOUND
    finally:
        repository.close()


def test_manual_route_material_result_without_guided_port_never_claims(tmp_path, monkeypatch):
    rows = [lesson(1)]
    receipt, ev, repository, request, claim = _manual_setup(tmp_path, monkeypatch, _material(rows))
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guided-provider-required"):
            _manual(receipt, ev, repository, request, claim, guidance_reader=selected_reader(rows))
        with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guidance-required"):
            _manual(receipt, ev, repository, request, claim, guided_launcher=launcher_factory([]))
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("name", ["drop-block", "replace-text", "inject-extra-block"])
def test_manual_route_refuses_launch_without_exact_guidance(tmp_path, monkeypatch, name):
    rows = [lesson(1)]
    receipt, ev, repository, request, claim = _manual_setup(tmp_path, monkeypatch, _material(rows))
    runs = []
    try:
        refused(lambda: _manual(receipt, ev, repository, request, claim, guidance_reader=selected_reader(rows),
                                guided_launcher=launcher_factory([], mutate=MUTANTS[name], run_calls=runs)),
                "ckr6-guidance-launch-|advisory_context must be")
        assert runs == []
    finally:
        repository.close()


def test_manual_route_never_trusts_a_caller_supplied_result():
    """Without the real, re-read CKR6 comment the dispatcher has no result and must refuse."""
    with pytest.raises(dispatch.CodingDispatchBlocked, match="ckr6-guidance-result-unavailable"):
        dispatch._authenticated_result({"producer_result_comment_id": 1}, {}, object(), object())


# ------------------------------------------------------------------- crash/restart delivery recovery
def test_autonomous_material_recovery_uses_original_durable_guidance_without_notion(
    world, monkeypatch, tmp_path,
):
    from workflow_scheduler.repository import SQLiteRepository
    from agent_os_execution_service.ckr_guidance_delivery import LAUNCH_BOUND

    rows = [lesson(1)]
    repository, request, claim, selection = ready(world, monkeypatch, tmp_path, rows)
    launched = []

    def crash_after_launch(bound, carriage):
        built = launcher_factory([])(bound, carriage)
        def crash():
            launched.append(bound.request_id)
            raise RuntimeError("provider result lost")
        return built[0], crash

    try:
        first = stage(
            world, repository, request, claim, guidance_reader=selected_reader(rows),
            guided_launcher=crash_after_launch,
        )
        assert first.status == "blocked"
        assert launched == [request.request_id]
        held = repository.get_task(request.task_id)
        assert held.status is TaskStatus.RUNNING
        assert held.payload["guidance_delivery"]["classification"] == LAUNCH_BOUND
        assert held.payload["guidance_delivery"]["guidance_identity_sha256"] == guidance_identity_sha256(selection)
        original = dict(held.payload["guidance_delivery"])
        path = repository.db_path
    finally:
        repository.close()

    restarted = SQLiteRepository(path)
    try:
        reads = []
        def read_only(bound):
            reads.append(bound.request_id)
            return verified_result(bound, files_changed=("src/b.py",), files_inspected=("src/b.py",))

        recovered = stage(
            world, restarted, request, claim,
            guidance_reader=lambda _: pytest.fail("Notion must not be read during recovery"),
            guided_launcher=lambda *_: pytest.fail("provider must not relaunch"),
            read_result=read_only,
        )
        assert recovered is True and reads == [request.request_id]
        assert launched == [request.request_id]
        task = restarted.get_task(request.task_id)
        assert task.status is TaskStatus.COMPLETED
        assert _recorded_delivery(task) == original
    finally:
        restarted.close()


def test_autonomous_material_recovery_without_original_guidance_record_stays_unconfirmed(
    world, monkeypatch, tmp_path,
):
    from workflow_scheduler.repository import SQLiteRepository
    from workflow_scheduler.execution import Executor
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)

    def crash_before_verified_prompt(bound, carriage):
        return ("not a valid launch prompt", lambda: pytest.fail("provider must not run"))

    try:
        refused(lambda: stage(
            world, repository, request, claim, guidance_reader=selected_reader(rows),
            guided_launcher=crash_before_verified_prompt,
        ), "ckr6-guidance-launch-")
        assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
        assert "guidance_delivery" not in repository.get_task(request.task_id).payload
        called = []
        with pytest.raises(dispatch.CodingDispatchBlocked, match="recovery-binding-unconfirmed"):
            stage(
                world, repository, request, claim, read_result=lambda bound:
                called.append(bound) or verified_result(bound),
                guidance_reader=lambda _: pytest.fail("Notion must not be re-read"),
                guided_launcher=lambda *_: pytest.fail("provider must not run"),
            )
        assert called == []
        assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
    finally:
        repository.close()


def test_manual_material_recovery_retains_durable_guidance_without_notion(
    tmp_path, monkeypatch,
):
    from workflow_scheduler.repository import SQLiteRepository

    rows = [lesson(1)]
    receipt, ev, repository, request, claim = _manual_setup(tmp_path, monkeypatch, _material(rows))
    calls = []
    def lost_provider(bound, carriage):
        prompt, _run = launcher_factory([])(bound, carriage)
        def crash():
            calls.append(bound.request_id)
            raise RuntimeError("lost provider response")
        return prompt, crash

    try:
        initial = _manual(
            receipt, ev, repository, request, claim,
            guidance_reader=selected_reader(rows), guided_launcher=lost_provider,
        )
        assert initial.status == "blocked"
        assert calls == [request.request_id]
        original = dict(repository.get_task(request.task_id).payload["guidance_delivery"])
        path = repository.db_path
    finally:
        repository.close()
    restarted = SQLiteRepository(path)
    try:
        reads = []
        resumed = _manual(
            receipt, ev, restarted, request, claim,
            guidance_reader=lambda _: pytest.fail("Notion must not be read during recovery"),
            guided_launcher=lambda *_: pytest.fail("provider must not relaunch"),
            read_result=lambda bound: reads.append(bound.request_id) or verified_result(bound),
        )
        assert resumed is True and reads == [request.request_id]
        assert calls == [request.request_id]
        assert _recorded_delivery(restarted.get_task(request.task_id)) == original
    finally:
        restarted.close()


def test_material_recovery_rejects_different_authenticated_selection(
    world, monkeypatch, tmp_path,
):
    rows = [lesson(1)]
    repository, request, claim, original_selection = ready(world, monkeypatch, tmp_path, rows)
    try:
        def crash_after_launch(bound, carriage):
            prompt, _run = launcher_factory([])(bound, carriage)
            return prompt, lambda: (_ for _ in ()).throw(RuntimeError("lost receipt"))
        stage(world, repository, request, claim, guidance_reader=selected_reader(rows),
              guided_launcher=crash_after_launch)
        assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
        selection2 = [("LL-2", original_selection[0][1], original_selection[0][2])]
        sufficient_service(monkeypatch, selection2, ids=("LL-2",))
        calls = []
        with pytest.raises(dispatch.CodingDispatchBlocked, match="recovery-binding-unconfirmed"):
            stage(world, repository, request, claim,
                  read_result=lambda bound: calls.append(bound) or verified_result(bound),
                  guidance_reader=lambda _: pytest.fail("Notion should not be read"),
                  guided_launcher=lambda *_: pytest.fail("provider should not relaunch"))
        assert calls == []
        assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
    finally:
        repository.close()



def test_cancel_after_guidance_record_refuses_provider_at_last_mile(world, monkeypatch, tmp_path):
    """F04: cancel in the gap between SQL guidance record and provider I/O."""
    import sqlite3
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    original = repository.record_coding_worker_guidance_launch
    invokes = []

    def cancel_after_record(*args, **kwargs):
        written = original(*args, **kwargs)
        if written:
            with sqlite3.connect(repository.db_path) as conn:
                assert conn.execute(
                    "UPDATE workflows SET status='cancelled' WHERE workflow_id=?",
                    (claim["workflow_id"],)
                ).rowcount == 1
        return written

    monkeypatch.setattr(repository, "record_coding_worker_guidance_launch", cancel_after_record)
    try:
        refused(
            lambda: stage(
                world, repository, request, claim,
                guidance_reader=selected_reader(rows),
                guided_launcher=launcher_factory([], run_calls=invokes),
            ),
            "ckr6-scheduler-workflow-not-running",
        )
        assert invokes == []
        task = repository.get_task(request.task_id)
        assert task.status is TaskStatus.RUNNING
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        assert "guidance_delivery" in task.payload
    finally:
        repository.close()


def test_owner_verified_prelaunch_crash_blocks_original_claim_without_relaunch(world, monkeypatch, tmp_path):
    """F03: a held pre-reservation claim is terminally blocked and audited."""
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    never_invoked = []
    try:
        token = repository.try_claim_execution(
            request.task_id, prearm_external_reconciliation=True,
        )
        assert token
        assert repository.get_task(request.task_id).payload["external_execution_state"] == "unconfirmed"
        refused(
            lambda: stage(
                world, repository, request, claim,
                guidance_reader=selected_reader(rows),
                guided_launcher=launcher_factory([], run_calls=never_invoked),
            ),
            "ckr6-scheduler-unlaunched-claim-blocked",
        )
        saved = repository.get_task(request.task_id)
        assert saved.status is TaskStatus.GOVERNANCE_BLOCKED
        assert saved.lease_lock is None
        assert "external_execution_state" not in saved.payload
        assert never_invoked == []
        assert len([x for x in repository.get_audit_log(task_id=request.task_id)
                    if x["event_type"] == "task_governance_blocked"]) == 1
        refused(
            lambda: stage(world, repository, request, claim,
                          guidance_reader=selected_reader(rows),
                          guided_launcher=launcher_factory([], run_calls=never_invoked)),
            "task-unbound",
        )
    finally:
        repository.close()


def test_revoked_grant_cannot_release_original_prelaunch_claim(world, monkeypatch, tmp_path):
    """Recovery authorization MUST fail before any durable claim mutation."""
    rows = [lesson(1)]
    repository, request, claim, _ = ready(world, monkeypatch, tmp_path, rows)
    try:
        token = repository.try_claim_execution(
            request.task_id, prearm_external_reconciliation=True,
        )
        assert token
        world.gh.head = A
        refused(
            lambda: stage(world, repository, request, claim),
            "ckr6-autonomous-head-unverified|ckr6-autonomous-worker-binding-mismatch",
        )
        saved = repository.get_task(request.task_id)
        assert saved.status is TaskStatus.RUNNING
        assert saved.lease_lock is not None
        assert saved.payload["external_execution_state"] == "unconfirmed"
    finally:
        repository.close()
