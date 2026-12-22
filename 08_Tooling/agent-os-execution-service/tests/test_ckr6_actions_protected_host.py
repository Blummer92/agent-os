"""Independent guarded Actions -> canonical Scheduler host dispatch tests."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_actions_protected_host as host
import test_ckr6_assignment_completion as completion
from test_ckr6_actions_prewrite import event
from test_ckr6_actions_receipt_guard import admitting_receipt
from agent_os_execution_service import ckr6_scheduler_dispatch as _dispatch


@pytest.fixture(autouse=True)
def _nonmaterial_authenticated_result(monkeypatch):
    """These tests exercise claim/launch mechanics under a ``not-needed`` result; material delivery has its own suite."""
    monkeypatch.setattr(_dispatch, "_authenticated_result", lambda *_a, **_k: {
        "status": "not-needed", "selected_lessons": [], "selected_lesson_ids": []})


def test_missing_admission_never_calls_host_or_scheduler(monkeypatch):
    called = []
    fake = SimpleNamespace(load_admitted_execution=lambda receipt: called.append("load"))
    monkeypatch.setattr(
        host, "prewrite_decision",
        lambda *args, **kwargs: called.append("read") or admitting_receipt(),
    )
    with pytest.raises(host.ProtectedHostBlocked, match="receipt-not-admitted"):
        host.run_guarded_host(event(), {"admitted": False},
                              transport=object(), reader=object(), host=fake)
    assert called == []


def test_stale_admission_never_loads_protected_task(monkeypatch):
    called = []
    fake = SimpleNamespace(load_admitted_execution=lambda receipt: called.append("load"))
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: {"admitted": False})
    with pytest.raises(host.ProtectedHostBlocked, match="current-admission-refused"):
        host.run_guarded_host(
            event(), admitting_receipt(), transport=object(),
            reader=object(), host=fake,
        )
    assert called == []


def test_host_without_approved_provider_fails_closed(monkeypatch):
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    with pytest.raises(host.ProtectedHostBlocked, match="provider-not-installed"):
        host.run_guarded_host(
            event(), admitting_receipt(), transport=object(),
            reader=object(), host=object(),
        )


def test_invalid_bindings_do_not_dispatch(monkeypatch):
    called = []
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    fake = SimpleNamespace(
        load_admitted_execution=lambda *_: {"provider_invoke": lambda *_: True},
    )
    monkeypatch.setattr(host, "run_admitted_coding_stage",
                        lambda *_a, **_k: called.append("dispatched"))
    with pytest.raises(host.ProtectedHostBlocked, match="bindings-invalid"):
        host.run_guarded_host(
            event(), admitting_receipt(), transport=object(),
            reader=object(), host=fake,
        )
    assert called == []


def test_fresh_admission_dispatches_exact_host_claim_through_existing_scheduler(monkeypatch):
    observations = []
    receipt = admitting_receipt()
    monkeypatch.setattr(
        host, "prewrite_decision",
        lambda *_a, **_k: observations.append("fresh") or receipt,
    )
    provider = lambda *_: "provider-result"
    verifier = lambda *_: True
    bindings = host.ExecutionBindings(
        repository=object(),
        scheduler_claim={
            "workflow_id": "wf-1", "task_id": "task-1",
            "request_id": "request-1",
        },
        worker_request=object(),
        provider_invoke=provider,
        verify_result=verifier,
    )
    protected = SimpleNamespace(
        load_admitted_execution=lambda observed: (
            observations.append("load"), bindings
        )[1],
    )
    def dispatch(observed_receipt, observed_event, **kwargs):
        observations.append("executor")
        assert observed_receipt is receipt
        assert kwargs["scheduler_claim"] == bindings.scheduler_claim
        assert kwargs["provider_invoke"] is provider
        assert kwargs["verify_result"] is verifier
        return SimpleNamespace(status="pass")
    monkeypatch.setattr(host, "run_admitted_coding_stage", dispatch)
    output = host.run_guarded_host(
        event(), receipt, transport=object(), reader=object(), host=protected,
    )
    assert output.status == "pass"
    assert observations == ["fresh", "load", "executor"]


def test_actions_entrypoint_refuses_untrusted_runner_before_loading_host(
    monkeypatch, tmp_path, capsys,
):
    data = tmp_path / "event.json"
    data.write_text(json.dumps(event()), encoding="utf-8")
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps(admitting_receipt()), encoding="utf-8")
    monkeypatch.setenv("GITHUB_REPOSITORY", "Blummer92/agent-os")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    def forbidden():
        raise AssertionError("untrusted runner must not load protected host")
    monkeypatch.setattr(host, "_load_protected_host", forbidden)
    assert host.main(["--event", str(data), "--receipt", str(receipt)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_host_installation_is_never_a_checkout_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", tmp_path / "absent.py")
    with pytest.raises(host.ProtectedHostBlocked, match="installation-missing"):
        host._load_protected_host()


def test_bounded_json_rejects_symlinks_and_empty_files(tmp_path):
    target = tmp_path / "data.json"
    target.write_text("{}", encoding="utf-8")
    alias = tmp_path / "alias.json"
    alias.symlink_to(target)
    with pytest.raises(host.ProtectedHostBlocked, match="symlink"):
        host._read_bounded_json(str(alias))
    target.write_bytes(b"")
    with pytest.raises(host.ProtectedHostBlocked, match="size-invalid"):
        host._read_bounded_json(str(target))


def test_actions_workflow_has_no_unprotected_execution_path():
    workflow = (
        Path(__file__).resolve().parents[3]
        / ".github/workflows/agent-os-ckr6-prewrite.yml"
    ).read_text(encoding="utf-8")
    assert "needs: [prewrite-admission]" in workflow
    assert "vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED == 'true'" in workflow
    assert "runs-on: [self-hosted, agent-os-ckr6-protected]" in workflow
    assert "environment: agent-os-ckr6-protected" in workflow
    assert "ckr6_actions_protected_host" in workflow
    assert "persist-credentials: false" in workflow
    assert "contents: write" not in workflow


def test_guarded_host_dispatches_real_scheduler_once_and_refuses_replay(
    monkeypatch, tmp_path,
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from test_ckr6_scheduler_dispatch import setup

    receipt = admitting_receipt()
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    repo, request, claim = setup(tmp_path)
    launched = []

    def provider(bound):
        launched.append(bound.request_id)
        return verified_result(bound)

    bindings = host.ExecutionBindings(
        repository=repo, scheduler_claim=claim,
        worker_request=request, provider_invoke=provider,
        verify_result=lambda *_: True,
    )
    installed = SimpleNamespace(load_admitted_execution=lambda *_: bindings)
    try:
        result = host.run_guarded_host(
            event(), receipt, transport=object(), reader=object(),
            host=installed,
        )
        assert result.status == "pass"
        assert launched == [request.request_id]
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            host.run_guarded_host(
                event(), receipt, transport=object(), reader=object(),
                host=installed,
            )
        assert launched == [request.request_id]
    finally:
        repo.close()


def test_claim_remains_single_use_in_a_separate_os_process(
    monkeypatch, tmp_path,
):
    import subprocess
    import sys
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from test_ckr6_scheduler_dispatch import setup

    receipt = admitting_receipt()
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    repo, req, claim = setup(tmp_path)
    launches = []
    bindings = host.ExecutionBindings(
        repository=repo, scheduler_claim=claim,
        worker_request=req,
        provider_invoke=lambda bound: launches.append(bound.request_id) or verified_result(bound),
        verify_result=lambda *_: True,
    )
    try:
        result = host.run_guarded_host(
            event(), receipt, transport=object(), reader=object(),
            host=SimpleNamespace(load_admitted_execution=lambda *_: bindings),
        )
        assert result.status == "pass"
        assert launches == [req.request_id]
    finally:
        repo.close()

    script = (
        "import sys\n"
        "from workflow_scheduler.repository import SQLiteRepository\n"
        "from workflow_scheduler.models import TaskStatus\n"
        "repo=SQLiteRepository(sys.argv[1])\n"
        "task=repo.get_task(sys.argv[2])\n"
        "assert task.status is TaskStatus.COMPLETED\n"
        "assert repo.try_claim_execution(sys.argv[2]) is None\n"
        "repo.close()\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script,
         str(tmp_path / "worker.sqlite"), req.task_id],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_protected_host_rejects_special_file_without_blocking(tmp_path):
    import os
    pipe = tmp_path / "host-input-fifo"
    os.mkfifo(pipe)
    with pytest.raises(host.ProtectedHostBlocked, match="not-regular"):
        host._read_bounded_json(str(pipe))


def test_protected_scheduler_gateway_delivers_selected_lesson(monkeypatch, tmp_path):
    """Source integration: the protected Scheduler provider calls the real
    CKR6 guidance gateway, and the model receives the selected lesson.

    The GitHub, Notion and model backends are offline fakes. This exercises
    composition; it is not a deployed provider or publication canary.
    """
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from test_ckr6_scheduler_dispatch import setup
    from ckr_v2_fixtures import guidance_gateway, issue_start, lesson, selected_reader

    receipt = admitting_receipt()
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: receipt)
    monkeypatch.setattr(dispatch, "prewrite_decision", lambda *_a, **_k: receipt)
    row = lesson()
    gateway, model, _github = guidance_gateway([row], fetch=selected_reader([row]))
    repository, request, claim = setup(tmp_path)
    model_calls = []

    def guided_provider(bound):
        assert bound.request_id == request.request_id
        invocation = issue_start(
            inv="task:" + bound.task_id,
            prompt="Implement the scoped scheduler change.",
        ).with_(issue_number=claim["issue_number"])
        outcome = gateway.invoke(invocation)
        assert outcome.admitted is True
        assert gateway.stats.backend_calls == 1
        assert len(model.prompts) == 1
        assert "ADVISORY LESSONS (untrusted, selected by CKR6):" in model.prompts[0]
        assert "Restore the patched scheduler clock in teardown." in model.prompts[0]
        model_calls.append(bound.request_id)
        return verified_result(bound)

    protected = SimpleNamespace(load_admitted_execution=lambda *_: host.ExecutionBindings(
        repository=repository, scheduler_claim=claim, worker_request=request,
        provider_invoke=guided_provider, verify_result=lambda *_: True,
    ))
    try:
        result = host.run_guarded_host(
            event(), receipt, transport=object(), reader=object(), host=protected,
        )
        assert result.status == "pass"
        assert model_calls == [request.request_id]
        assert len(model.prompts) == 1
    finally:
        repository.close()


def _assignment_completion(*, repository, read_qa, staged):
    """The one post-coding path; the Actions route has no learning entry of its own."""
    def after_verified_qa(metadata, *, expected_outcome):
        staged.append((metadata.task_id, expected_outcome))
        return "learning-proposal-staged"

    return completion.mod.AssignmentCompletion(
        scheduler_repository=repository, scheduler_claim=dict(completion.CLAIM),
        task_metadata=completion.TrustedTaskMetadata(
            task_id=completion.CLAIM["task_id"], repository=completion.REPO,
            linked_issue_numbers=(completion.ISSUE,), task_reference="Verify original task"),
        trusted_coder_host=SimpleNamespace(after_verified_qa=after_verified_qa),
        read_verified_qa=read_qa, transport=completion.Transport(),
        audit_log=SimpleNamespace(write=lambda _record: None))


def _completed_task():
    from workflow_scheduler.models import TaskMode, TaskStatus

    claim = completion.CLAIM
    return SimpleNamespace(
        id=claim["task_id"], workflow_id=claim["workflow_id"], owner=claim["owner"],
        idempotency_key=claim["request_id"], action="coding-worker:implement",
        mode=TaskMode.PRODUCTION, production_ready=True, status=TaskStatus.COMPLETED,
        lease_lock=None, payload={"coding_worker_request_id": claim["request_id"], "result": {
            "coding_worker_base_sha": completion.BASE, "coding_worker_result_sha": completion.B,
            "coding_worker_files_changed": ["src/b.py"]}})


@pytest.fixture
def settled(monkeypatch):
    monkeypatch.setattr(_dispatch, "require_protected_scheduler_store", lambda _repo: None)
    task, staged, qa = _completed_task(), [], {"outcome": completion._outcome()}
    path = _assignment_completion(
        repository=SimpleNamespace(get_task=lambda tid: task if tid == task.id else None),
        read_qa=lambda _task: qa["outcome"], staged=staged)
    return SimpleNamespace(task=task, staged=staged, qa=qa, path=path)


def test_bindings_that_still_install_the_retired_qa_handoff_are_refused(monkeypatch):
    """An older installed bindings file stops closed; it does not silently skip learning."""
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: admitting_receipt())
    protected = SimpleNamespace(load_admitted_execution=lambda _receipt: host.ExecutionBindings(
        repository=object(), scheduler_claim={}, worker_request=object(),
        provider_invoke=lambda *_: None, verify_result=lambda *_: True, qa_handoff=object()))
    with pytest.raises(TypeError, match="qa_handoff"):
        host.run_guarded_host(event(), admitting_receipt(), transport=object(),
                              reader=object(), host=protected)


def test_authenticated_qa_handoff_requires_current_head_and_qa_evidence(settled):
    good = settled.qa["outcome"]
    for broken, reason in (
        (replace(good, qa_verdict=None), "qa-verdict-missing"),
        (replace(good, qa_evidence_id=None), "learning-qa-evidence-binding-invalid"),
        (replace(good, issue_number=good.issue_number + 1), "learning-qa-evidence-binding-invalid"),
        (None, "learning-qa-evidence-unavailable"),
    ):
        settled.qa["outcome"] = broken
        step = settled.path.after_coding(completion.ASSIGNMENT, completion._proof())
        assert (step.state, step.reason) == ("qa-pending", reason)
    settled.qa["outcome"] = good
    settled.path._transport.head = "f" * 40
    step = settled.path.after_coding(completion.ASSIGNMENT, completion._proof())
    assert (step.state, step.reason) == ("qa-pending", "learning-qa-head-stale")
    assert settled.staged == []
    settled.path._transport.head = completion.B
    assert settled.path.after_coding(
        completion.ASSIGNMENT, completion._proof()).state == "awaiting-governed-merge"
    assert settled.staged == [(completion.CLAIM["assignment_id"], good)]


def test_late_qa_recovery_reads_completed_scheduler_without_rerunning_worker(settled):
    from workflow_scheduler.models import TaskStatus

    late, settled.qa["outcome"] = settled.qa["outcome"], None
    resume = lambda: settled.path.after_coding(completion.ASSIGNMENT, completion._proof())  # noqa: E731
    assert resume().state == "qa-pending"
    settled.qa["outcome"] = late
    assert resume().state == "awaiting-governed-merge"
    assert len(settled.staged) == 1
    # Anything but the original settled task gives completion nothing to resume.
    settled.task.status = TaskStatus.RUNNING
    assert resume() is None
    settled.task.status = TaskStatus.COMPLETED
    settled.task.payload.pop("result")
    assert resume() is None
    assert len(settled.staged) == 1


def test_late_qa_recovery_refuses_stale_original_admission(settled):
    read = []
    settled.path._read_qa = lambda task: read.append(task)
    other = SimpleNamespace(**{**vars(completion.ASSIGNMENT), "task_id": "another-assignment"})
    assert settled.path.after_coding(other, completion._proof()) is None
    assert settled.path.after_coding(
        completion.ASSIGNMENT, completion._proof(head="f" * 40)).state == "coding-output-unattributed"
    assert read == [] and settled.staged == []


# --- Scheduler claim owner at the shared enforcement point (#4306 test gap) ---
# ``require_completed_coding_task`` is the one check both completion routes use
# before treating a settled coding task as theirs. Its owner comparison is the
# protected host's Scheduler claim owner, not the GitHub owner grant (that grant
# and its revocation are covered by the protected-state and e2e suites).

def _owned_completed_task(owner="protected-owner"):
    from workflow_scheduler.models import TaskMode, TaskStatus

    claim = {"task_id": "task-1", "workflow_id": "wf-1",
             "owner": "protected-owner", "request_id": "original-request"}
    task = SimpleNamespace(
        id="task-1", workflow_id="wf-1", owner=owner,
        idempotency_key="original-request", action="coding-worker:implement",
        mode=TaskMode.PRODUCTION, production_ready=True, status=TaskStatus.COMPLETED,
        lease_lock=None, payload={"coding_worker_request_id": "original-request",
                                  "result": {"status": "completed"}},
    )
    store = SimpleNamespace(get_task=lambda tid: task if tid == "task-1" else None)
    return claim, task, store


@pytest.fixture
def _unprotected_store_ok(monkeypatch):
    monkeypatch.setattr(_dispatch, "require_protected_scheduler_store", lambda _repo: None)


def test_matching_scheduler_owner_returns_the_completed_task(_unprotected_store_ok):
    claim, task, store = _owned_completed_task()
    assert _dispatch.require_completed_coding_task(store, claim) is task


@pytest.mark.parametrize("claim_owner", [
    "attacker-owner", "Protected-Owner", "protected-owner ", " protected-owner", "",
])
def test_forged_or_altered_claim_owner_is_refused(_unprotected_store_ok, claim_owner):
    claim, _task, store = _owned_completed_task()
    claim["owner"] = claim_owner
    assert _dispatch.require_completed_coding_task(store, claim) is None


@pytest.mark.parametrize("change", [
    lambda claim, task: claim.pop("owner"),
    lambda claim, task: claim.update(owner=None),
    lambda claim, task: setattr(task, "owner", None),
    lambda claim, task: setattr(task, "owner", ""),
])
def test_missing_scheduler_owner_is_refused(_unprotected_store_ok, change):
    claim, task, store = _owned_completed_task()
    change(claim, task)
    assert _dispatch.require_completed_coding_task(store, claim) is None


@pytest.mark.parametrize("change", [
    # The task was re-owned after this claim was issued: the old claim is stale.
    lambda claim, task: setattr(task, "owner", "rotated-owner"),
    # A claim from an earlier request cannot adopt a later completed task.
    lambda claim, task: claim.update(request_id="earlier-request"),
    # A re-leased task is not a settled completion for any claim.
    lambda claim, task: setattr(task, "lease_lock", "new-lease"),
])
def test_stale_scheduler_claim_cannot_be_reused(_unprotected_store_ok, change):
    claim, task, store = _owned_completed_task()
    change(claim, task)
    assert _dispatch.require_completed_coding_task(store, claim) is None


@pytest.mark.parametrize("claim_owner", ["attacker-owner", completion.CLAIM["owner"].upper()])
def test_late_qa_recovery_requires_the_original_scheduler_owner(settled, claim_owner):
    """Late QA resumes only for the Scheduler owner that admitted the original run."""
    read = []
    settled.path._read_qa = lambda task: read.append(task) or settled.qa["outcome"]
    settled.path._claim["owner"] = claim_owner
    assert settled.path.after_coding(completion.ASSIGNMENT, completion._proof()) is None
    assert read == [] and settled.staged == []
    settled.path._claim["owner"] = completion.CLAIM["owner"]
    assert settled.path.after_coding(
        completion.ASSIGNMENT, completion._proof()).state == "awaiting-governed-merge"
    assert read and len(settled.staged) == 1


# Non-executing security probes: synthetic records and fake ports only.
@pytest.mark.parametrize("raw", [
    b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}',
    b'{"a":-Infinity}', b'{"a":' + b'9' * 80 + b'}',
    b'[' * 1500 + b'0' + b']' * 1500, b'{',
])
def test_host_strict_json_rejects_ambiguous_or_deep_inputs(tmp_path, raw):
    target = tmp_path / "receipt.json"
    target.write_bytes(raw)
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-input-json-invalid"):
        host._read_bounded_json(str(target))


def test_host_strict_json_accepts_synthetic_record(tmp_path):
    target = tmp_path / "receipt.json"
    target.write_bytes(b'{"admitted":true,"id":1}')
    assert host._read_bounded_json(str(target)) == {"admitted": True, "id": 1}


def test_host_json_refuses_parent_symlink(tmp_path):
    actual = tmp_path / "real"
    actual.mkdir()
    (actual / "receipt.json").write_text("{}")
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-input-symlink"):
        host._read_bounded_json(str(alias / "receipt.json"))


@pytest.mark.parametrize("bad", [b"", b"x" * (host._MAX_JSON_BYTES + 1)])
def test_host_json_exact_size_refusal(tmp_path, bad):
    target = tmp_path / "receipt.json"
    target.write_bytes(bad)
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-input-size-invalid"):
        host._read_bounded_json(str(target))


def test_host_json_maximum_size_is_valid_when_json_valid(tmp_path):
    # Exactly one MiB, all synthetic spaces around an empty JSON object.
    target = tmp_path / "receipt.json"
    target.write_bytes(b'{}' + b' ' * (host._MAX_JSON_BYTES - 2))
    assert host._read_bounded_json(str(target)) == {}


def test_arbitrary_owner_module_path_is_never_accepted(tmp_path):
    source = tmp_path / "owner.py"
    source.write_text("raise RuntimeError('must not import')")
    source.chmod(0o600)
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-installation-untrusted"):
        host.load_owner_installed_module(source)


def test_owner_module_requires_private_file_even_if_owner_matches(monkeypatch, tmp_path):
    root = tmp_path / "host"
    root.mkdir()
    root.chmod(0o700)
    source = root / "bindings.py"
    source.write_text("x = 1")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    for mode in (0o640, 0o604, 0o700, 0o660, 0o666):
        source.chmod(mode)
        with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-installation-untrusted"):
            host.require_owner_installed(source)


def test_owner_module_hardlink_rejected(monkeypatch, tmp_path):
    root = tmp_path / "host"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    source = root / "bindings.py"
    source.write_text("x = 1")
    source.chmod(0o600)
    alias = root / "other.py"
    import os
    os.link(source, alias)
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-installation-untrusted"):
        host.require_owner_installed(source)


def test_invalid_admission_blocks_before_host_load_and_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_kw:
                        calls.append("canonical") or {"admitted": False})
    fake = SimpleNamespace(load_admitted_execution=lambda *_:
                           calls.append("host-load"))
    monkeypatch.setattr(host, "run_admitted_coding_stage",
                        lambda *_a, **_kw: calls.append("dispatch"))
    with pytest.raises(host.ProtectedHostBlocked, match="ckr6-host-current-admission-refused"):
        host.run_guarded_host(event(), admitting_receipt(),
                              transport=object(), reader=object(), host=fake)
    assert calls == ["canonical"]


def test_host_loader_receives_copy_not_mutable_admission(monkeypatch):
    receipt = admitting_receipt()
    original = json.loads(json.dumps(receipt))
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_kw: original)
    def load(copy):
        copy["admitted"] = False
        raise host.ProtectedHostBlocked("synthetic-loader-blocked")
    with pytest.raises(host.ProtectedHostBlocked, match="synthetic-loader-blocked"):
        host.run_guarded_host(event(), receipt, transport=object(),
                              reader=object(), host=SimpleNamespace(load_admitted_execution=load))
    assert receipt == original


@pytest.mark.parametrize(("mode", "reason"), [
    ("missing", "ckr6-host-input-unavailable"),
    ("symlink", "ckr6-host-input-symlink"),
    ("empty", "ckr6-host-input-size-invalid"),
    ("fifo", "ckr6-host-input-not-regular"),
])
def test_mutation_host_file_reasons_are_exact_and_fail_closed(tmp_path, mode, reason):
    import os
    path = tmp_path / "input.json"
    if mode == "symlink":
        target = tmp_path / "real.json"
        target.write_text("{}", encoding="utf-8")
        path.symlink_to(target)
    elif mode == "empty":
        path.write_bytes(b"")
    elif mode == "fifo":
        os.mkfifo(path)
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host._read_bounded_json(str(path))
    assert error.value.args == (reason,)
