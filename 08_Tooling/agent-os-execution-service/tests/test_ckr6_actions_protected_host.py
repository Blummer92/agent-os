"""Independent guarded Actions -> canonical Scheduler host dispatch tests."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_actions_protected_host as host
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


def test_authenticated_qa_handoff_requires_current_head_and_qa_evidence():
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
    from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome

    receipt = admitting_receipt()
    metadata = TrustedTaskMetadata(
        task_id="qa-task", repository="Blummer92/agent-os",
        linked_issue_numbers=(receipt["linked_issue_number"],), task_reference="Verify original task",
    )
    exact_ref = ("https://github.com/Blummer92/agent-os/pull/"
                 + str(receipt["pr_number"]) + "/commits/" + receipt["head_sha"])
    evidence = VerifiedEngineeringOutcome(
        assignment_id="qa-task", repository="Blummer92/agent-os",
        issue_number=receipt["linked_issue_number"],
        pr_number=receipt["pr_number"], head_sha=receipt["head_sha"],
        event_id="qa-completed-1", candidate={"evidence_refs": [exact_ref]},
        qa_verdict="pass", qa_evidence_id="qa-run:987.1:123",
    )
    current = {"head": receipt["head_sha"], "qa": evidence}
    staged = []
    ports = host.VerifiedQAHandoffPorts(
        metadata=metadata,
        trusted_coder_host=SimpleNamespace(
            after_verified_qa=lambda bound, *, expected_outcome=None: staged.append((bound, expected_outcome)) or "learning-publication-queued",
        ),
        read_verified_qa=lambda task: current["qa"] if task == "qa-task" else None,
        read_current_pr_head=lambda pr: current["head"] if pr == receipt["pr_number"] else None,
    )
    def run(stage="pass"):
        return host.run_verified_qa_handoff(
            event(), receipt, task_id="qa-task", stage_result=SimpleNamespace(status=stage),
            ports=ports,
        )
    assert run() == "learning-publication-queued"
    assert staged == [(metadata, evidence)]
    staged.clear()
    for broken, expected in (
        (replace(evidence, qa_verdict=None), "qa-verdict-missing"),
        (replace(evidence, qa_evidence_id=None), "learning-qa-evidence-binding-invalid"),
    ):
        current["qa"] = broken
        assert run() == expected
        assert staged == []
    current["qa"] = evidence
    current["head"] = "f" * 40
    assert run() == "learning-qa-head-stale"
    current["head"] = receipt["head_sha"]
    current["qa"] = replace(evidence, issue_number=evidence.issue_number + 1)
    assert run() == "learning-qa-evidence-binding-invalid"
    current["qa"] = None
    assert run() == "learning-qa-evidence-unavailable"
    assert run("failed") == "learning-qa-handoff-blocked"
    assert staged == []


def test_late_qa_recovery_reads_completed_scheduler_without_rerunning_worker(monkeypatch):
    from workflow_scheduler.models import TaskMode, TaskStatus
    from agent_os_execution_service import ckr6_scheduler_dispatch

    receipt = admitting_receipt()
    monkeypatch.setattr(host, "prewrite_decision", lambda *_a, **_kw: receipt)
    monkeypatch.setattr(ckr6_scheduler_dispatch, "require_protected_scheduler_store",
                        lambda _repo: None)
    claim = {"task_id": "task-1", "workflow_id": "wf-1",
             "owner": "protected-owner", "request_id": "original-request"}
    task = SimpleNamespace(
        id="task-1", workflow_id="wf-1", owner="protected-owner",
        idempotency_key="original-request", action="coding-worker:implement",
        mode=TaskMode.PRODUCTION, production_ready=True, status=TaskStatus.COMPLETED,
        lease_lock=None, payload={"coding_worker_request_id": "original-request",
                                  "result": {"status": "completed"}},
    )
    store = SimpleNamespace(get_task=lambda tid: task if tid == "task-1" else None)
    qa = host.VerifiedQAHandoffPorts(None, object(), lambda _: None, lambda _: None)
    bound = host.CompletedQaRecoveryBindings(store, claim, qa)
    protected = SimpleNamespace(load_completed_qa_recovery=lambda _: bound)
    observed = []
    monkeypatch.setattr(host, "run_verified_qa_handoff",
                        lambda *_a, **kw: observed.append(kw) or "learning-proposal-staged")
    assert host.resume_verified_qa_handoff(
        event(), receipt, transport=object(), reader=object(), host=protected,
    ) == "learning-proposal-staged"
    assert len(observed) == 1
    assert observed[0]["task_id"] == "task-1"
    assert observed[0]["stage_result"].status == "pass"
    assert observed[0]["ports"] is qa
    task.status = TaskStatus.RUNNING
    assert host.resume_verified_qa_handoff(
        event(), receipt, transport=object(), reader=object(), host=protected,
    ) == "learning-qa-recovery-task-not-verified"
    task.status = TaskStatus.COMPLETED
    task.payload.pop("result")
    assert host.resume_verified_qa_handoff(
        event(), receipt, transport=object(), reader=object(), host=protected,
    ) == "learning-qa-recovery-task-not-verified"
    assert len(observed) == 1


def test_late_qa_recovery_refuses_stale_original_admission(monkeypatch):
    receipt = admitting_receipt()
    called = []
    protected = SimpleNamespace(load_completed_qa_recovery=lambda _: called.append(True))
    monkeypatch.setattr(host, "prewrite_decision",
                        lambda *_a, **_kw: {"admitted": False})
    assert host.resume_verified_qa_handoff(
        event(), receipt, transport=object(), reader=object(), host=protected,
    ) == "learning-qa-recovery-head-stale"
    assert host.resume_verified_qa_handoff(
        event(), {"admitted": False}, transport=object(), reader=object(),
        host=protected,
    ) == "learning-qa-recovery-admission-refused"
    assert called == []
