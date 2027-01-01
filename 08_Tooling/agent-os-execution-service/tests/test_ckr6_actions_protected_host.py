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
    # The protected-host job itself never gains write permission; the hosted
    # lane's write jobs are separately gated and hold no provider credential.
    protected = workflow.split("  claim-bound-coding:")[1].split("\n  hosted-")[0]
    assert "contents: write" not in protected
    assert "vars.AGENT_OS_CKR6_HOSTED_WRITER_ENABLED == 'true'" in workflow
    coding = workflow.split("  hosted-coding:")[1].split("\n  hosted-publish:")[0]
    assert "contents: write" not in coding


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


# --- F1/F2/F9/F12 remediation (independent QA 2026-12-23) ---

def _bindings_source(monkeypatch, tmp_path, text="value = 41\n"):
    """Real 0600 bindings file; ancestors synthesized trusted (tmp ancestors
    are world-writable by design and are not the production /opt chain)."""
    import os
    import stat as stat_module
    root = tmp_path / "host"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    source = root / "bindings.py"
    source.write_text(text)
    source.chmod(0o600)
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    real_lstat = os.lstat

    def lstat(path):
        if Path(path) == source:
            return real_lstat(path)
        return SimpleNamespace(st_mode=stat_module.S_IFDIR | 0o700,
                               st_uid=os.geteuid(), st_nlink=1)

    monkeypatch.setattr(host.os, "lstat", lstat)
    monkeypatch.delitem(host.sys.modules, host._BINDINGS_MODULE_NAME, raising=False)
    monkeypatch.setattr(host, "_LOADED_BINDINGS", {})
    return source


def test_owner_module_double_load_is_reentrant_and_executes_once(monkeypatch, tmp_path):
    source = _bindings_source(
        monkeypatch, tmp_path,
        "executions = globals().get('executions', 0) + 1\nvalue = 41\n")
    first = host.load_owner_installed_module(source)
    second = host.load_owner_installed_module(source)
    assert first is second
    assert first.value == 41
    assert first.executions == 1


def test_owner_module_changed_identity_between_loads_fails_closed(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path)
    assert host.load_owner_installed_module(source).value == 41
    source.write_text("value = 42\n")  # same inode, different digest
    source.chmod(0o600)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.load_owner_installed_module(source)


def test_owner_module_replaced_inode_between_loads_fails_closed(monkeypatch, tmp_path):
    import os
    source = _bindings_source(monkeypatch, tmp_path)
    assert host.load_owner_installed_module(source).value == 41
    replacement = source.parent / "replacement.py"
    replacement.write_text("value = 41\n")  # same bytes, new inode
    replacement.chmod(0o600)
    os.replace(replacement, source)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.load_owner_installed_module(source)


def test_owner_module_foreign_preregistered_module_refused(monkeypatch, tmp_path):
    from types import ModuleType
    source = _bindings_source(monkeypatch, tmp_path)
    monkeypatch.setitem(host.sys.modules, host._BINDINGS_MODULE_NAME,
                        ModuleType(host._BINDINGS_MODULE_NAME))
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.load_owner_installed_module(source)


def test_owner_module_exec_failure_clears_registration_and_allows_retry(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path, "raise RuntimeError('boom')\n")
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_installed_module(source)
    assert host._BINDINGS_MODULE_NAME not in host.sys.modules
    source.write_text("value = 7\n")
    source.chmod(0o600)
    assert host.load_owner_installed_module(source).value == 7


@pytest.mark.parametrize(("uid", "mode", "accepted"), [
    (0, 0o644, True),    # canonical root-owned, service-readable (F2)
    (0, 0o444, True),
    (0, 0o604, True),
    (0, 0o600, False),   # root-owned but non-root service cannot open it
    (0, 0o640, False),   # group-read only: service (other) cannot open
    (0, 0o664, False),   # group-writable
    (0, 0o646, False),   # other-writable
    (0, 0o755, False),   # execute bits
    (1000, 0o600, True),  # service-owned private
    (1000, 0o400, True),
    (1000, 0o644, False),  # service-owned world-readable: confidentiality
    (1000, 0o604, False),
    (1000, 0o700, False),
    (1000, 0o200, False),  # write-only: cannot open for reading
    (2000, 0o644, False),  # neither root nor service
])
def test_owner_installed_ownership_mode_matrix(monkeypatch, uid, mode, accepted):
    import stat as stat_module
    source = Path("/opt/synthetic-ckr6/host_bindings.py")
    monkeypatch.setattr(host, "_HOST_BINDINGS_FILE", source)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=(stat_module.S_IFREG | mode) if path == source
        else (stat_module.S_IFDIR | 0o755), st_uid=uid if path == source else 0,
        st_nlink=1))
    if accepted:
        assert host.require_owner_installed(source) is None
        # Accepted shapes must be openable by euid 1000: owner-read when the
        # service owns it, other-read when root owns it (oracle gap 2).
        assert mode & (0o400 if uid == 1000 else 0o004)
    else:
        with pytest.raises(host.ProtectedHostBlocked,
                           match="^ckr6-host-installation-untrusted$"):
            host.require_owner_installed(source)


def _service_file(tmp_path, text="value = 41\n", *, mode=0o600, parent_mode=0o755):
    folder = tmp_path / "owner"
    folder.mkdir(mode=parent_mode)
    folder.chmod(parent_mode)
    source = folder / "service_bindings.py"
    source.write_text(text)
    source.chmod(mode)
    return source


@pytest.mark.parametrize(("file_uid", "file_mode", "parent_uid", "parent_mode", "accepted"), [
    (0, 0o755, 0, 0o755, True),        # root-owned launcher executable
    (0, 0o644, 0, 0o755, True),        # root-owned publisher providers
    (1000, 0o600, 1000, 0o755, True),  # service-owned private providers
    (1000, 0o755, 1000, 0o700, True),  # service-owned launcher
    (0, 0o775, 0, 0o755, False),       # group-writable executable
    (0, 0o757, 0, 0o755, False),       # other-writable executable
    (1000, 0o620, 1000, 0o755, False), # group-writable providers
    (0, 0o755, 0, 0o777, False),       # group/other-writable parent
    (0, 0o755, 2000, 0o755, False),    # foreign parent owner
    (2000, 0o755, 0, 0o755, False),    # foreign file owner
])
def test_owner_service_file_matrix(monkeypatch, file_uid, file_mode,
                                   parent_uid, parent_mode, accepted):
    import stat as stat_module
    source = Path("/opt/synthetic-service/launcher")
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=(stat_module.S_IFREG | file_mode) if path == source
        else (stat_module.S_IFDIR | parent_mode),
        st_uid=file_uid if path == source else parent_uid, st_nlink=1))
    if accepted:
        assert host.require_owner_service_file(source) is None
    else:
        with pytest.raises(host.ProtectedHostBlocked,
                           match="^ckr6-host-installation-untrusted$"):
            host.require_owner_service_file(source)


def test_owner_service_file_refuses_symlink_missing_and_non_path(tmp_path):
    source = _service_file(tmp_path)
    link = source.parent / "link.py"
    link.symlink_to(source)
    for refused, code in [
            (link, "ckr6-host-installation-untrusted"),
            (source.parent, "ckr6-host-installation-untrusted"),
            (source.parent / "missing.py", "ckr6-host-installation-missing"),
            (str(source), "ckr6-host-installation-untrusted")]:
        with pytest.raises(host.ProtectedHostBlocked, match=f"^{code}$"):
            host.require_owner_service_file(refused)
    assert host.require_owner_service_file(source) is None


def test_owner_service_module_loads_under_its_own_identity(monkeypatch, tmp_path):
    source = _service_file(tmp_path)
    monkeypatch.delitem(host.sys.modules, host._SERVICE_MODULE_NAME, raising=False)
    module = host.load_owner_service_module(source)
    assert module.value == 41
    assert module.__name__ == "agent_os_owner_service_bindings"
    assert module.__file__ == str(source)
    assert host.sys.modules[host._SERVICE_MODULE_NAME] is module
    # The CKR6 bindings identity and cache are untouched by a service load.
    assert host._BINDINGS_MODULE_NAME not in host._LOADED_BINDINGS or \
        host._LOADED_BINDINGS[host._BINDINGS_MODULE_NAME][1] is not module


def test_owner_service_module_swap_after_open_cannot_substitute_code(monkeypatch, tmp_path):
    import os
    source = _service_file(tmp_path, "value = 'original'\n")
    replacement = source.parent / "replacement.py"
    replacement.write_text("value = 'swapped'\n")
    replacement.chmod(0o600)
    real_open = os.open
    swapped = []

    def open_then_swap(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if Path(path) == source and not swapped:
            swapped.append(True)
            os.replace(replacement, source)
        return fd

    monkeypatch.setattr(host.os, "open", open_then_swap)
    assert host.load_owner_service_module(source).value == "original"
    assert swapped == [True]


def test_owner_service_module_refuses_untrusted_and_broken_files(tmp_path):
    group_writable = _service_file(tmp_path, mode=0o620)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.load_owner_service_module(group_writable)
    folder = tmp_path / "broken"
    folder.mkdir(mode=0o755)
    broken = folder / "service_bindings.py"
    broken.write_text("raise RuntimeError('broken')\n")
    broken.chmod(0o600)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_service_module(broken)



@pytest.mark.parametrize(("mode", "uid", "euid", "trusted"), [
    (0o644, 0, 1000, True), (0o444, 0, 1000, True), (0o604, 0, 1000, True),
    (0o600, 0, 0, True),      # root service can open root-owned private file
    (0o600, 0, 1, False),     # euid 1 is not root: no other-read, refused
    (0o640, 0, 1000, False), (0o600, 0, 1000, False),
    (0o664, 0, 1000, False), (0o646, 0, 1000, False),
    (0o755, 0, 1000, False), (0o645, 0, 1000, False),
    (0o600, 1000, 1000, True), (0o400, 1000, 1000, True),
    (0o644, 1000, 1000, False), (0o700, 1000, 1000, False),
    (0o644, 2000, 1000, False),  # foreign owner, direct predicate
    (0o600, 2000, 1000, False), (0o400, 0, 1000, False),
])
def test_bindings_file_trusted_exact_matrix(mode, uid, euid, trusted):
    import stat as stat_module
    assert host._bindings_file_trusted(
        stat_module.S_IFREG | mode, uid, euid) is trusted


@pytest.mark.parametrize(("file_uid", "file_mode", "parent_uid",
                          "parent_mode", "parent_is_dir", "accepted"), [
    (0, 0o400, 0, 0o500, True, True),
    (1000, 0o777, 1000, 0o777, True, False),
    (0, 0o755, 0, 0o775, True, False),   # parent group-writable only
    (0, 0o755, 0, 0o757, True, False),   # parent other-writable only
    (0, 0o775, 0, 0o755, True, False),   # file group-writable only
    (0, 0o757, 0, 0o755, True, False),   # file other-writable only
    (1, 0o755, 0, 0o755, True, False),   # uid 1 is not root
    (0, 0o755, 1, 0o755, True, False),
    (0, 0o755, 0, 0o755, False, False),  # parent is not a directory
])
def test_owner_service_file_exact_recheck_matrix(
        monkeypatch, file_uid, file_mode, parent_uid, parent_mode,
        parent_is_dir, accepted):
    import stat as stat_module
    source = Path("/opt/synthetic-service/launcher")
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.os, "lstat", lambda path: SimpleNamespace(
        st_mode=((stat_module.S_IFREG | file_mode) if path == source else
                 (stat_module.S_IFDIR if parent_is_dir else stat_module.S_IFREG)
                 | parent_mode),
        st_uid=file_uid if path == source else parent_uid, st_nlink=1))
    if accepted:
        assert host.require_owner_service_file(source) is None
    else:
        with pytest.raises(host.ProtectedHostBlocked,
                           match="^ckr6-host-installation-untrusted$"):
            host.require_owner_service_file(source)


def _observed_load(monkeypatch, source, **overrides):
    """Load with a faked fstat observation; returns (outcome, close_calls)."""
    import os
    import stat as stat_module
    real = os.lstat(source)
    observed = SimpleNamespace(
        st_mode=stat_module.S_IFREG | 0o600, st_ino=real.st_ino,
        st_dev=real.st_dev, st_uid=os.geteuid())
    for key, value in overrides.items():
        setattr(observed, key, value)
    real_fstat, real_close = os.fstat, os.close
    closes = []
    monkeypatch.setattr(host.os, "fstat",
                        lambda fd: observed)
    monkeypatch.setattr(host.os, "close",
                        lambda fd: closes.append(fd))
    try:
        return host.load_owner_service_module(source), closes
    except host.ProtectedHostBlocked as exc:
        return exc, closes
    finally:
        monkeypatch.setattr(host.os, "fstat", real_fstat)
        monkeypatch.setattr(host.os, "close", real_close)


@pytest.mark.parametrize("overrides", [
    {"st_ino": -1},                       # inode swapped after validation
    {"st_dev": -1},                       # device swapped
    {"st_uid": 2000},                     # foreign owner on the open fd
    {"st_uid": 1},                        # uid 1 is not root
    {"st_mode": 0o100620},                # group-writable on the open fd
    {"st_mode": 0o100602},                # other-writable on the open fd
    {"st_mode": 0o040600},                # not a regular file
])
def test_owner_service_module_fstat_single_fault_refused_exactly(
        monkeypatch, tmp_path, overrides):
    source = _service_file(tmp_path)
    outcome, closes = _observed_load(monkeypatch, source, **overrides)
    assert isinstance(outcome, host.ProtectedHostBlocked)
    assert str(outcome) == "ckr6-host-installation-untrusted"
    assert len(closes) == 1 and closes[0] >= 0


def test_owner_service_module_fstat_root_owned_and_executable_admitted(
        monkeypatch, tmp_path):
    import stat as stat_module
    source = _service_file(tmp_path, mode=0o755)
    outcome, closes = _observed_load(
        monkeypatch, source, st_uid=0,
        st_mode=stat_module.S_IFREG | 0o755)
    assert outcome.value == 41
    assert closes == []  # fdopen owns the fd; no extra close on success


def test_owner_service_module_open_flags_and_fdopen_mode_exact(
        monkeypatch, tmp_path):
    import os
    source = _service_file(tmp_path)
    real_open, real_fdopen = os.open, os.fdopen
    seen = {}

    def recording_open(path, flags, *args, **kwargs):
        if Path(path) == source:
            seen["flags"] = flags
        return real_open(path, flags, *args, **kwargs)

    def recording_fdopen(fd, mode="r", *args, **kwargs):
        seen["fdopen_mode"] = mode
        return real_fdopen(fd, mode, *args, **kwargs)

    monkeypatch.setattr(host.os, "open", recording_open)
    monkeypatch.setattr(host.os, "fdopen", recording_fdopen)
    module = host.load_owner_service_module(source)
    assert module.value == 41
    assert seen == {
        "flags": os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
        "fdopen_mode": "rb",
    }
    assert module.__dict__["__builtins__"] is not None


def test_owner_service_module_code_filename_and_empty_source(
        monkeypatch, tmp_path):
    source = _service_file(tmp_path, "def probe():\n    return 1\n")
    module = host.load_owner_service_module(source)
    assert module.probe.__code__.co_filename == str(source)
    assert module.probe() == 1
    (tmp_path / "empty").mkdir()
    empty = _service_file(tmp_path / "empty", "")
    loaded = host.load_owner_service_module(empty)
    assert loaded.__name__ == "agent_os_owner_service_bindings"
    assert loaded.__file__ == str(empty)
    assert host.sys.modules[host._SERVICE_MODULE_NAME] is loaded


def test_owner_service_module_open_oserror_is_exactly_invalid(
        monkeypatch, tmp_path):
    import os
    source = _service_file(tmp_path)
    real_open = os.open

    def denied(path, flags, *args, **kwargs):
        if Path(path) == source:
            raise PermissionError("denied")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(host.os, "open", denied)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_service_module(source)


def test_owner_service_module_closes_fd_zero_on_refusal(monkeypatch, tmp_path):
    import os
    import stat as stat_module
    source = _service_file(tmp_path)
    real_open, real_fstat, real_close = os.open, os.fstat, os.close
    closes = []
    monkeypatch.setattr(
        host.os, "open",
        lambda path, flags, *a, **k: 0 if Path(path) == source
        else real_open(path, flags, *a, **k))
    monkeypatch.setattr(
        host.os, "fstat",
        lambda fd: SimpleNamespace(
            st_mode=stat_module.S_IFREG | 0o600, st_ino=-1, st_dev=-1,
            st_uid=os.geteuid()) if fd == 0 else real_fstat(fd))
    monkeypatch.setattr(
        host.os, "close",
        lambda fd: closes.append(fd) if fd == 0 else real_close(fd))
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.load_owner_service_module(source)
    assert closes == [0]


def _broken_service_file(tmp_path, text="raise RuntimeError('broken')\n"):
    folder = tmp_path / "broken"
    folder.mkdir(mode=0o755)
    broken = folder / "service_bindings.py"
    broken.write_text(text)
    broken.chmod(0o600)
    return broken


def test_owner_service_module_failure_restores_previous_registration(
        monkeypatch, tmp_path):
    sentinel = object()
    monkeypatch.setitem(host.sys.modules, host._SERVICE_MODULE_NAME, sentinel)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_service_module(_broken_service_file(tmp_path))
    assert host.sys.modules[host._SERVICE_MODULE_NAME] is sentinel


def test_owner_service_module_failure_clears_registration_without_previous(
        monkeypatch, tmp_path):
    monkeypatch.delitem(host.sys.modules, host._SERVICE_MODULE_NAME,
                        raising=False)
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_service_module(_broken_service_file(tmp_path))
    assert host._SERVICE_MODULE_NAME not in host.sys.modules


def test_owner_service_module_self_deleting_failure_still_exact(
        monkeypatch, tmp_path):
    monkeypatch.delitem(host.sys.modules, host._SERVICE_MODULE_NAME,
                        raising=False)
    broken = _broken_service_file(
        tmp_path,
        "import sys\ndel sys.modules[__name__]\nraise RuntimeError('x')\n")
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-invalid$"):
        host.load_owner_service_module(broken)
    assert host._SERVICE_MODULE_NAME not in host.sys.modules


def test_owner_installed_rejects_path_subclass_with_lying_ne(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path)

    # Subclass the concrete Path type: subclassing Path itself cannot
    # be instantiated on Python 3.11 (no _flavour).
    class LyingPath(type(Path())):
        def __ne__(self, _other):
            return False

        def __eq__(self, _other):
            return True

        __hash__ = Path.__hash__

    assert host.require_owner_installed(source) is None
    with pytest.raises(host.ProtectedHostBlocked,
                       match="^ckr6-host-installation-untrusted$"):
        host.require_owner_installed(LyingPath(source))


def test_strict_input_json_rejects_duplicates_and_nonfinite():
    assert host._strict_input_json(b'{"a": 1}') == {"a": 1}
    for raw in (b'{"a": 1, "a": 2}', b'{"a": NaN}', b'{"a": Infinity}',
                b'not json', b''):
        with pytest.raises(host.ProtectedHostBlocked,
                           match="^ckr6-host-input-json-invalid$"):
            host._strict_input_json(raw)


def test_host_main_untrusted_environment_blocks_before_any_load(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    outcome = json.loads(capsys.readouterr().out)
    assert outcome == {"status": "blocked", "worker_executed": False,
                       "github_write_authorized": False}


def test_host_main_pops_github_token_before_loading_owner_module(monkeypatch, capsys):
    # F12: pop must precede owner-module load / child inheritance. (The
    # initial /proc/<pid>/environ snapshot cannot be erased in-process;
    # same-uid isolation remains a deployment requirement.)
    import os
    monkeypatch.setenv("GITHUB_REPOSITORY", host.GITHUB_REPOSITORY)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-token-value")
    monkeypatch.setattr(host, "_read_bounded_json", lambda _path: {})
    monkeypatch.setattr(host, "receipt_is_admitted", lambda *_a: True)
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_k: {})
    seen = {}

    def load():
        seen["token_in_environ"] = "GITHUB_TOKEN" in os.environ
        return SimpleNamespace()

    monkeypatch.setattr(host, "_load_protected_host", load)
    monkeypatch.setattr(host, "run_guarded_host",
                        lambda *_a, **_k: SimpleNamespace(status="pass"))
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 0
    assert seen == {"token_in_environ": False}
    assert json.loads(capsys.readouterr().out)["worker_executed"] is True


def test_load_protected_host_delegates_to_fixed_bindings_file(monkeypatch):
    seen = []
    sentinel = object()
    monkeypatch.setattr(host, "load_owner_installed_module",
                        lambda path: seen.append(path) or sentinel)
    assert host._load_protected_host() is sentinel
    assert seen == [host._HOST_BINDINGS_FILE]


# --- PR4467 negative-lane survivors: load_owner_installed_module / main ---

def _fstat_variant(source, **overrides):
    import os
    real = os.stat(source)
    fields = {name: getattr(real, name) for name in
              ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_size")}
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_owner_module_open_flags_and_read_bound_are_exact(monkeypatch, tmp_path):
    import os
    source = _bindings_source(monkeypatch, tmp_path)
    opened = []
    real_open, real_fdopen = os.open, os.fdopen
    reads = []

    def recording_open(path, flags, *args):
        opened.append((path, flags))
        return real_open(path, flags, *args)

    def recording_fdopen(fd, mode):
        handle = real_fdopen(fd, mode)
        real_read = handle.read
        handle.read = lambda n=-1: reads.append(n) or real_read(n)
        return handle

    monkeypatch.setattr(host.os, "open", recording_open)
    monkeypatch.setattr(host.os, "fdopen", recording_fdopen)
    module = host.load_owner_installed_module(source)
    assert opened == [(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)]
    assert reads == [host._MAX_HOST_SOURCE_BYTES + 1]
    assert module.__name__ == host._BINDINGS_MODULE_NAME
    assert module.__file__ == str(source)
    assert module.value == 41


@pytest.mark.parametrize("overrides", [
    {"st_mode": 0o600},  # not a regular file (no S_IFREG)
    {"st_ino": -1},
    {"st_dev": -1},
    {"st_nlink": 2},
    {"st_uid": 424242},
    {"st_size": 0},
    {"st_size": host._MAX_HOST_SOURCE_BYTES + 1},
])
def test_owner_module_fstat_single_fault_refused_exactly(
        monkeypatch, tmp_path, overrides):
    import os
    import stat as stat_module
    source = _bindings_source(monkeypatch, tmp_path)
    if "st_mode" in overrides:
        overrides = {"st_mode": overrides["st_mode"]}  # bare perms, not regular
    else:
        overrides = dict(overrides)
    if overrides.get("st_uid") == 424242:
        overrides["st_mode"] = stat_module.S_IFREG | 0o644
    observed = _fstat_variant(source, **overrides)
    closed = []
    real_close = os.close
    monkeypatch.setattr(host.os, "fstat", lambda fd: observed)
    monkeypatch.setattr(host.os, "close",
                        lambda fd: closed.append(fd) or real_close(fd))
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-untrusted",)
    assert len(closed) == 1 and closed[0] >= 0
    assert host._BINDINGS_MODULE_NAME not in host.sys.modules


def test_owner_module_untrusted_mode_single_fault_refused(monkeypatch, tmp_path):
    import os
    import stat as stat_module
    source = _bindings_source(monkeypatch, tmp_path)
    observed = _fstat_variant(
        source, st_mode=stat_module.S_IFREG | 0o666, st_uid=os.geteuid())
    monkeypatch.setattr(host.os, "fstat", lambda fd: observed)
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-untrusted",)


def test_owner_module_root_owned_readable_shape_loads(monkeypatch, tmp_path):
    import os
    import stat as stat_module
    source = _bindings_source(monkeypatch, tmp_path)
    real = os.stat(source)
    file_stat = SimpleNamespace(
        st_mode=stat_module.S_IFREG | 0o644, st_uid=0, st_nlink=1,
        st_ino=real.st_ino, st_dev=real.st_dev, st_size=real.st_size)
    monkeypatch.setattr(host.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(host.os, "lstat", lambda path: (
        file_stat if Path(path) == source else SimpleNamespace(
            st_mode=stat_module.S_IFDIR | 0o755, st_uid=0, st_nlink=1)))
    monkeypatch.setattr(host.os, "fstat", lambda fd: file_stat)
    assert host.load_owner_installed_module(source).value == 41


def test_owner_module_size_boundaries_exact(monkeypatch, tmp_path):
    one = _bindings_source(monkeypatch, tmp_path, "1")
    assert host.load_owner_installed_module(one).__file__ == str(one)


def test_owner_module_maximum_size_loads_and_executes_tail(monkeypatch, tmp_path):
    tail = "\nvalue = 41\n"
    text = "#" + "x" * (host._MAX_HOST_SOURCE_BYTES - len(tail) - 1) + tail
    assert len(text.encode()) == host._MAX_HOST_SOURCE_BYTES
    source = _bindings_source(monkeypatch, tmp_path, text)
    assert host.load_owner_installed_module(source).value == 41


def test_owner_module_empty_source_is_invalid_exactly(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path, "")
    # fstat claims a valid size; the bytes actually read are empty.
    monkeypatch.setattr(host.os, "fstat",
                        lambda fd: _fstat_variant(source, st_size=10))
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-invalid",)


def test_owner_module_open_oserror_is_invalid_exactly(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path)

    def denied(path, flags):
        raise PermissionError("synthetic")

    monkeypatch.setattr(host.os, "open", denied)
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-invalid",)


def test_owner_module_fd_zero_is_closed_on_refusal(monkeypatch, tmp_path):
    source = _bindings_source(monkeypatch, tmp_path)
    observed = _fstat_variant(source, st_nlink=2)
    closed = []
    monkeypatch.setattr(host.os, "open", lambda path, flags: 0)
    monkeypatch.setattr(host.os, "fstat", lambda fd: observed)
    monkeypatch.setattr(host.os, "close", lambda fd: closed.append(fd))
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-untrusted",)
    assert closed == [0]


def test_owner_module_code_filename_is_exact_path(monkeypatch, tmp_path):
    source = _bindings_source(
        monkeypatch, tmp_path,
        "def where():\n    return where.__code__.co_filename\n"
        "seen_file = __file__\n")
    module = host.load_owner_installed_module(source)
    assert module.where() == str(source)
    assert module.seen_file == str(source)


def test_owner_module_self_deleting_exec_failure_is_invalid(monkeypatch, tmp_path):
    source = _bindings_source(
        monkeypatch, tmp_path,
        "import sys\nsys.modules.pop(__name__)\nraise RuntimeError('boom')\n")
    with pytest.raises(host.ProtectedHostBlocked) as error:
        host.load_owner_installed_module(source)
    assert error.value.args == ("ckr6-host-installation-invalid",)
    assert host._BINDINGS_MODULE_NAME not in host.sys.modules


def _main_harness(monkeypatch):
    import os
    calls = {"read": [], "admitted": [], "prewrite": [], "guarded": [],
             "client": [], "transport": [], "provider": [], "reader": [],
             "load": 0}
    event = {"kind": "event", "nested": {"n": 1}}
    receipt = {"kind": "receipt", "nested": {"n": 2}}
    monkeypatch.setenv("GITHUB_REPOSITORY", host.GITHUB_REPOSITORY)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-token-value")

    def read(path):
        calls["read"].append(path)
        return event if path == "e.json" else receipt

    monkeypatch.setattr(host, "_read_bounded_json", read)
    monkeypatch.setattr(host, "receipt_is_admitted", lambda r, e: (
        calls["admitted"].append((r, e)) or True))
    monkeypatch.setattr(host, "prewrite_decision", lambda e, **kw: (
        calls["prewrite"].append((e, kw)) or receipt))

    def client(**kwargs):
        calls["client"].append(kwargs)
        return SimpleNamespace(kind="client")

    def transport(client_obj, **kwargs):
        calls["transport"].append((client_obj, kwargs))
        return SimpleNamespace(kind="transport")

    def provider(env):
        calls["provider"].append(env)
        return SimpleNamespace(kind="provider")

    def reader(**kwargs):
        calls["reader"].append(kwargs)
        return SimpleNamespace(kind="reader")

    monkeypatch.setattr(host, "UrllibHttpClient", client)
    monkeypatch.setattr(host, "GitHubRestTransport", transport)
    monkeypatch.setattr(host, "_EnvTokenProvider", provider)
    monkeypatch.setattr(host, "PaginatedIssueCommentReader", reader)

    def load():
        calls["load"] += 1
        calls["token_at_load"] = os.environ.get("GITHUB_TOKEN")
        return SimpleNamespace(kind="host")

    monkeypatch.setattr(host, "_load_protected_host", load)
    monkeypatch.setattr(host, "run_guarded_host", lambda e, r, **kw: (
        calls["guarded"].append((e, r, kw)) or SimpleNamespace(status="pass")))
    calls["event"], calls["receipt"] = event, receipt
    return calls


_BLOCKED_FALSE = ('{"github_write_authorized": false, "status": "blocked", '
                  '"worker_executed": false}\n')
_BLOCKED_NULL = ('{"github_write_authorized": false, "status": "blocked", '
                 '"worker_executed": null}\n')
_PASS = ('{"github_write_authorized": false, "status": "pass", '
         '"worker_executed": true}\n')


@pytest.mark.parametrize("argv", [[], ["--receipt", "r.json"],
                                  ["--event", "e.json"]])
def test_host_main_event_and_receipt_are_required(argv, capsys):
    with pytest.raises(SystemExit) as error:
        host.main(argv)
    assert error.value.code == 2
    assert "required" in capsys.readouterr().err


@pytest.mark.parametrize(("name", "value"), [
    ("GITHUB_REPOSITORY", "other/repo"),
    ("GITHUB_EVENT_NAME", "push"),
    ("GITHUB_REF", "refs/heads/feature"),
    ("RUNNER_ENVIRONMENT", "github-hosted"),
])
def test_host_main_each_untrusted_env_value_blocks_alone(
        monkeypatch, capsys, name, value):
    calls = _main_harness(monkeypatch)
    monkeypatch.setenv(name, value)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_FALSE
    assert calls["read"] == [] and calls["load"] == 0


def test_host_main_success_exact_wiring_and_stdout(monkeypatch, capsys):
    import os
    calls = _main_harness(monkeypatch)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 0
    assert capsys.readouterr().out == _PASS
    assert calls["read"] == ["e.json", "r.json"]
    assert calls["admitted"] == [(calls["receipt"], calls["event"])]
    assert calls["client"] == [{"timeout": 15,
                                "max_response_bytes": 4 * 1024 * 1024}]
    (client_obj, transport_kw), = calls["transport"]
    assert client_obj.kind == "client"
    assert transport_kw["repository"] == host.GITHUB_REPOSITORY
    assert transport_kw["token_source"]() == "synthetic-token-value"
    assert calls["provider"] == [{"GITHUB_TOKEN": "synthetic-token-value"}]
    reader_kw, = calls["reader"]
    assert reader_kw["token_provider"].kind == "provider"
    (pre_event, pre_kw), = calls["prewrite"]
    assert pre_event is calls["event"]
    assert pre_kw["transport"].kind == "transport"
    assert pre_kw["reader"].kind == "reader"
    assert calls["load"] == 1 and calls["token_at_load"] is None
    assert "GITHUB_TOKEN" not in os.environ
    (guarded_event, guarded_receipt, guarded_kw), = calls["guarded"]
    assert guarded_event == calls["event"]
    assert guarded_event is not calls["event"]
    assert guarded_event["nested"] is not calls["event"]["nested"]
    assert guarded_receipt == calls["receipt"]
    assert guarded_receipt is not calls["receipt"]
    assert guarded_kw["transport"].kind == "transport"
    assert guarded_kw["reader"].kind == "reader"
    assert guarded_kw["host"].kind == "host"


def test_host_main_missing_token_blocks_before_transport(monkeypatch, capsys):
    calls = _main_harness(monkeypatch)
    monkeypatch.delenv("GITHUB_TOKEN")
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_FALSE
    assert calls["read"] == ["e.json", "r.json"]
    assert calls["client"] == [] and calls["transport"] == []
    assert calls["load"] == 0


def test_host_main_unadmitted_receipt_blocks_before_prewrite(monkeypatch, capsys):
    calls = _main_harness(monkeypatch)
    monkeypatch.setattr(host, "receipt_is_admitted", lambda r, e: False)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_FALSE
    assert calls["prewrite"] == [] and calls["load"] == 0


def test_host_main_stale_prewrite_blocks_before_load(monkeypatch, capsys):
    calls = _main_harness(monkeypatch)
    monkeypatch.setattr(host, "prewrite_decision",
                        lambda e, **kw: {"kind": "other"})
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_FALSE
    assert calls["load"] == 0 and calls["guarded"] == []


def test_host_main_token_already_popped_still_proceeds(monkeypatch, capsys):
    import os
    calls = _main_harness(monkeypatch)
    receipt = calls["receipt"]

    def prewrite(e, **kw):
        os.environ.pop("GITHUB_TOKEN", None)
        return receipt

    monkeypatch.setattr(host, "prewrite_decision", prewrite)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 0
    assert capsys.readouterr().out == _PASS


def test_host_main_load_failure_reports_worker_unknown(monkeypatch, capsys):
    _main_harness(monkeypatch)

    def load():
        raise RuntimeError("synthetic load failure")

    monkeypatch.setattr(host, "_load_protected_host", load)
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_NULL


@pytest.mark.parametrize("status", ["fail", 123, None])
def test_host_main_non_pass_status_blocks_unknown(monkeypatch, capsys, status):
    _main_harness(monkeypatch)
    monkeypatch.setattr(host, "run_guarded_host",
                        lambda e, r, **kw: SimpleNamespace(status=status))
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_NULL


def test_host_main_pass_status_subclass_is_not_exact_pass(monkeypatch, capsys):
    _main_harness(monkeypatch)

    class Pass(str):
        pass

    monkeypatch.setattr(host, "run_guarded_host",
                        lambda e, r, **kw: SimpleNamespace(status=Pass("pass")))
    assert host.main(["--event", "e.json", "--receipt", "r.json"]) == 1
    assert capsys.readouterr().out == _BLOCKED_NULL
