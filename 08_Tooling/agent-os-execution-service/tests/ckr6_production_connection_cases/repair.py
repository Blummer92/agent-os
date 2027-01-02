"""CI failure repair callbacks and consumed Scheduler task.

Collected through test_ckr6_production_repair.py.
"""
from __future__ import annotations

from .support import *  # noqa: F401,F403
from .support import (
    _protected_coding_fixture,
    _terminal_lines,
    _qa_reader_with,
    _qa_attest_ports,
    _delivery,
    _selection,
    _expected,
    _settled,
    _lesson_evidence,
    _install_connection_subject,
)


@pytest.mark.parametrize("case", [
    "valid", "empty_files", "wrong_commit_sha", "wrong_parent",
    "wrong_compare_status", "multiple_commits", "missing_change",
    "removed_change", "extra_change", "wrong_blob", "wrong_mode",
    "truncated_tree", "missing_tree_entry", "unexpected_path_same_file_count",
])
def test_published_output_matches_rechecks_exact_git_objects(case, monkeypatch):
    """Direct oracle for the existing GitObjects fixture, not a second Git fake.

    A passing worker receipt is not enough: read back the exact Git delta,
    including its parent, paths, blob identities and file modes.
    """
    from dataclasses import replace
    from agent_os_execution_service.ckr6_scoped_publisher import published_output_matches
    from scripts.agent_os_github_git_objects.models import GitTreeEntry

    git = GitObjects(SimpleNamespace(head=B))
    git.parent = A
    expected = GitTreeEntry(path="src/b.py", mode="100644", type="blob", sha="d" * 40)
    git.entries = (expected,)
    files = {expected.path: (expected.mode, expected.sha)}
    if case == "empty_files":
        files = {}
    elif case == "wrong_commit_sha":
        original = git.get_commit
        monkeypatch.setattr(git, "get_commit", lambda *a, **k: replace(
            original(*a, **k), sha="f" * 40))
    elif case == "wrong_parent":
        git.parent = BASE
    elif case in {"wrong_compare_status", "multiple_commits",
                  "missing_change", "removed_change"}:
        original = git.compare
        def compared(*a, **k):
            result = original(*a, **k)
            if case == "wrong_compare_status":
                return replace(result, status="behind")
            if case == "multiple_commits":
                return replace(result, total_commits=2)
            if case == "missing_change":
                return replace(result, changed_files=())
            return replace(result, changed_files=(
                replace(result.changed_files[0], status="removed"),))
        monkeypatch.setattr(git, "compare", compared)
    elif case == "extra_change":
        git.entries = (expected, GitTreeEntry(
            path="src/extra.py", mode="100644", type="blob", sha="e" * 40))
    elif case == "unexpected_path_same_file_count":
        # Same number and blob hash, but a different path: must reject rather
        # than index an untrusted changed-file name into the allowlisted map.
        git.entries = (replace(expected, path="src/unexpected.py"),)
    elif case == "wrong_blob":
        git.entries = (replace(expected, sha="e" * 40),)
    elif case == "wrong_mode":
        git.entries = (replace(expected, mode="100755"),)
    elif case in {"truncated_tree", "missing_tree_entry"}:
        original = git.get_tree
        def tree(*a, **k):
            result = original(*a, **k)
            if case == "truncated_tree":
                return replace(result, truncated=True)
            return replace(result, entries=())
        monkeypatch.setattr(git, "get_tree", tree)
    assert published_output_matches(
        git, repository=REPO, start=A, head=B, files=files
    ) is (case == "valid")


def test_ci_debugging_callback_uses_original_host_and_rejects_stale_assignments():
    """Exercise the real callback; installation tests previously stubbed it out."""
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production.autonomous_service import (
        AssignmentMetadata, bind_ci_debugging_callback,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost
    from test_ckr6_trusted_host import meta

    owner = meta()
    host = TrustedCoderHost(SimpleNamespace())
    host._sessions[owner.task_id] = SimpleNamespace(metadata=owner)
    calls = []
    state = {"result": SimpleNamespace(
        admitted=True, reason="repair-stage-executed", output="pass",
    )}

    def completed(task_id, *, pr_number, run_id):
        calls.append((task_id, pr_number, run_id))
        return state["result"]
    host.on_ci_run_completed = completed
    wake = bind_ci_debugging_callback(host)
    assigned = AssignmentMetadata(
        task_id=owner.task_id, repository=owner.repository,
        linked_issue_numbers=owner.linked_issue_numbers,
        pr_number=PR, task_reference="separate descriptive assignment prose",
        hints=owner.hints,
    )
    assert wake(assigned, PR, "9001") is True
    assert calls == [(owner.task_id, PR, "9001")]
    assert wake(replace(assigned, task_reference="other harmless prose"),
                PR, "9002") is True
    assert calls[-1] == (owner.task_id, PR, "9002")
    count = len(calls)
    for wrong in (
        replace(assigned, task_id="different-task"),
        replace(assigned, repository="different/repository"),
        replace(assigned, linked_issue_numbers=(4027,)),
        replace(assigned, pr_number=PR + 1),
    ):
        assert wake(wrong, PR, "9001") is False
    assert wake(assigned, PR + 1, "9001") is False
    assert wake(object(), PR, "9001") is False
    assert len(calls) == count, "invalid assignment must never dispatch CI repair"
    for rejected in (
        None,
        SimpleNamespace(admitted=False, reason="repair-stage-executed", output="pass"),
        SimpleNamespace(admitted=True, reason="admitted", output="pass"),
        SimpleNamespace(admitted=True, reason="repair-stage-executed", output="failure"),
    ):
        state["result"] = rejected
        assert wake(assigned, PR, "9001") is False
    host.on_ci_run_completed = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("provider unavailable"))
    assert wake(assigned, PR, "9001") is False
    with pytest.raises(TypeError, match="ckr6-ci-debugging-host-untrusted"):
        bind_ci_debugging_callback(object())


def test_ci_debugging_callback_reports_why_a_repair_did_not_pass():
    """The owner is told the gateway's reason; a passing repair reports nothing."""
    from agent_os_execution_service.ckr6_production.autonomous_service import (
        AssignmentMetadata, bind_ci_debugging_callback,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost
    from test_ckr6_trusted_host import meta

    owner = meta()
    host = TrustedCoderHost(SimpleNamespace())
    host._sessions[owner.task_id] = SimpleNamespace(metadata=owner)
    reported = []
    wake = bind_ci_debugging_callback(host, refused=reported.append)
    assigned = AssignmentMetadata(
        task_id=owner.task_id, repository=owner.repository,
        linked_issue_numbers=owner.linked_issue_numbers, pr_number=PR,
        task_reference="prose", hints=owner.hints)
    for admitted, reason, output, passed, expected in (
            (True, "repair-stage-executed", "pass", True, []),
            (True, "repair-stage-executed", "blocked: no-change", False,
             ["repair-stage-executed:blocked: no-change"]),
            (False, "ckr6-not-enforcing", "", False, ["ckr6-not-enforcing"]),
            (False, "ckr6-not-enforcing", None, False, ["ckr6-not-enforcing"])):
        host.on_ci_run_completed = lambda *a, **k: SimpleNamespace(
            admitted=admitted, reason=reason, output=output)
        reported.clear()
        assert wake(assigned, PR, "9001") is passed
        assert reported == expected
    reported.clear()
    host.on_ci_run_completed = lambda *a, **k: None
    assert wake(assigned, PR, "9001") is False and reported == []

    def unavailable(*_, **__):
        raise RuntimeError("ckr6-repair-attempt-superseded")

    host.on_ci_run_completed = unavailable
    assert wake(assigned, PR, "9001") is False
    assert reported == ["ckr6-repair-attempt-superseded"]


def test_published_output_matches_binds_exact_reader_arguments(monkeypatch):
    """The original GitObjects fake must observe correct repo, SHAs and recursive tree."""
    from agent_os_execution_service.ckr6_scoped_publisher import published_output_matches
    from scripts.agent_os_github_git_objects.models import GitTreeEntry

    git = GitObjects(SimpleNamespace(head=B))
    git.parent = A
    entry = GitTreeEntry(path="src/new.py", mode="100755", type="blob", sha="f" * 40)
    git.entries = (entry,)
    observed = []
    commit, compare, tree = git.get_commit, git.compare, git.get_tree

    def read_commit(repository, sha):
        observed.append(("commit", repository, sha))
        return commit(repository, sha)

    def read_compare(repository, *, base_sha, head_sha):
        observed.append(("compare", repository, base_sha, head_sha))
        original = compare(repository, base_sha=base_sha, head_sha=head_sha)
        return replace(original, changed_files=(
            replace(original.changed_files[0], status="added"),))

    def read_tree(repository, sha, *, recursive):
        observed.append(("tree", repository, sha, recursive))
        return tree(repository, sha, recursive=recursive)

    from dataclasses import replace
    monkeypatch.setattr(git, "get_commit", read_commit)
    monkeypatch.setattr(git, "compare", read_compare)
    monkeypatch.setattr(git, "get_tree", read_tree)
    assert published_output_matches(
        git, repository=REPO, start=A, head=B, files={
            entry.path: (entry.mode, entry.sha)
        },
    ) is True
    assert observed == [
        ("commit", REPO, B),
        ("compare", REPO, A, B),
        ("tree", REPO, "2" * 40, True),
    ]


def test_ci_debugging_callback_rejects_wrong_owner_session_identity():
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production.autonomous_service import (
        AssignmentMetadata, bind_ci_debugging_callback,
    )
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost
    from test_ckr6_trusted_host import meta

    owner = meta()
    host = TrustedCoderHost(SimpleNamespace())
    calls = []
    host.on_ci_run_completed = lambda *a, **k: calls.append((a, k)) or SimpleNamespace(
        admitted=True, reason="repair-stage-executed", output="pass")
    assigned = AssignmentMetadata(
        task_id=owner.task_id, repository=owner.repository, pr_number=PR,
        linked_issue_numbers=owner.linked_issue_numbers, task_reference="independent description",
        hints=owner.hints,
    )
    wake = bind_ci_debugging_callback(host)
    for forged in (
        replace(owner, task_id="other-approved-task"),
        replace(owner, repository="other/repository"),
        replace(owner, linked_issue_numbers=(ISSUE + 1,)),
    ):
        host._sessions[owner.task_id] = SimpleNamespace(metadata=forged)
        assert wake(assigned, PR, "9001") is False
    assert calls == []
    with pytest.raises(TypeError) as exc:
        bind_ci_debugging_callback(object())
    assert str(exc.value) == "ckr6-ci-debugging-host-untrusted"


@pytest.mark.parametrize("stale", [False, True])
def test_continuation_passes_consumed_lesson_task_through_real_scheduler_ports(monkeypatch, stale):
    """The connection must reach the actual host port, not a stub accepting unused kwargs.

    A host which accepts lesson_task but ignores it, or a continuation that
    drops it, must fail. No worker process or credential is used here.
    """
    from agent_memory_context_manager.coding_knowledge_selection import CodingKnowledgeRequest
    from agent_os_execution_service.coding_worker_claude_scheduler_host import ProtectedClaudeCodingWorkerHost
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.coding_worker_lesson_session import LessonTask
    from agent_os_execution_service.lesson_reader_composition import bind_selected_lesson_row_reader
    from agent_os_execution_service.ckr6_production import autonomous_producer, task_approval

    events = []
    worker = object.__new__(ProtectedClaudeCodingWorkerHost)
    worker._invoke = lambda *_: None
    worker._verify = lambda *_: True
    worker._receipt_reader = lambda *_: None

    def guided(_request, _carriage, *, lesson=None):
        assert lesson is not None, "lesson_task was discarded by trusted_scheduler_ports"
        read_task, execute_read = lesson
        assert callable(execute_read)
        task = read_task()
        assert type(task) is LessonTask
        events.append(("read-task", task.repository, task.issue_number, task.head_sha))
        task.require_current()  # Must refuse before a simulated launch.
        events.append(("launch-admitted",))
        return "bound-guided-prompt", lambda: None

    worker.guided_launcher = guided
    conn = _install_connection_subject(CodingWorkerOperation.IMPLEMENT, worker=worker)
    conn._claim.update(repository=REPO, issue_number=ISSUE)
    conn._lesson_reader = bind_selected_lesson_row_reader(lambda _q: {"results": [], "has_more": False})
    admitted_reads = []
    signed = ("signed-proof", "owner-approval")

    def verify_current(pr, head):
        admitted_reads.append((pr, head))
        return ("revoked-proof", "owner-approval") if stale and len(admitted_reads) == 2 else signed

    approved_tasks = []
    monkeypatch.setattr(autonomous_producer, "approved_lesson_request",
                        lambda *_a, **_kw: (approved_tasks.append("approved-task") or {}, ()))
    monkeypatch.setattr(task_approval, "_read_criteria", lambda *_a: ())
    monkeypatch.setattr(bridge, "_request", lambda _envelope: CodingKnowledgeRequest(
        task_reference="issue:#42: recover", capability_keywords=("recovery",)))
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    monkeypatch.setattr(continuation, "scheduler_claim_guard", lambda **_: lambda *_: True)
    monkeypatch.setattr(continuation, "AssignmentCompletion", lambda **_: object())

    entered = []
    def stage(**kwargs):
        entered.append(kwargs)
        assert {"provider_invoke", "verify_result", "read_result", "guidance_reader",
                "guided_launcher"} <= set(kwargs)
        assert callable(kwargs["provider_invoke"])
        assert callable(kwargs["verify_result"])
        assert callable(kwargs["read_result"])
        assert kwargs["guidance_reader"] is conn._lesson_reader
        prompt, run = kwargs["guided_launcher"](conn._request, object())
        assert prompt == "bound-guided-prompt" and callable(run)
        return SimpleNamespace(status="pass")
    monkeypatch.setattr(continuation, "run_verified_head_coding_stage", stage)
    installed = {}
    service = SimpleNamespace(
        install_continuation=lambda **kw: installed.update(kw),
        verify_coding_head=verify_current,
        assignment=lambda *_: object(),
    )
    conn.install(service, trusted_coder_host=object(), read_verified_qa=lambda *_: None,
                 read_transport=object(), git_reader=object(), audit_log=object())

    head = conn._claim["head_sha"]
    if stale:
        with pytest.raises(ConnectionInvalid, match="ckr6-connection-admission-changed"):
            installed["on_verified_head"](SimpleNamespace(head_sha=head))
        assert ("launch-admitted",) not in events
    else:
        assert installed["on_verified_head"](SimpleNamespace(head_sha=head)) is True
        assert events[-1] == ("launch-admitted",)
    assert len(entered) == 1
    assert approved_tasks == ["approved-task"]  # exactly one lesson_task() call
    assert len(admitted_reads) == 2


def test_trusted_connection_binds_actual_worker_receipt_writer_not_noop(connected):
    """Mutation guard: an accepting-but-no-op receipt callback cannot count as wired."""
    from agent_os_execution_service.coding_worker_workspace import WorkerOutputReceipts
    run = connected()
    conn = run.connection()
    writer = conn._worker._receipt_writer
    assert getattr(writer, "__self__", None) is conn._receipts
    assert getattr(writer, "__func__", None) is WorkerOutputReceipts.write
    assert callable(conn._worker._receipt_reader)
    assert callable(conn._worker._verify)


__all__ = [
    "test_published_output_matches_rechecks_exact_git_objects",
    "test_ci_debugging_callback_uses_original_host_and_rejects_stale_assignments",
    "test_ci_debugging_callback_reports_why_a_repair_did_not_pass",
    "test_published_output_matches_binds_exact_reader_arguments",
    "test_ci_debugging_callback_rejects_wrong_owner_session_identity",
    "test_continuation_passes_consumed_lesson_task_through_real_scheduler_ports",
    "test_trusted_connection_binds_actual_worker_receipt_writer_not_noop",
]
