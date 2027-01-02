"""Commit publication, attribution and interrupted writes.

Collected through test_ckr6_production_publication.py.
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


def test_publication_is_off_by_default_and_needs_its_own_credential(connected):
    run = connected()
    run.code_at_a()
    assert run.publish_result(AGENT_OS_CKR6_RESULT_PUBLISH="") == (3, "disabled")
    assert run.publish_result(AGENT_OS_CKR6_PUBLISH_TOKEN="") == (
        4, "agent_os_ckr6_publish_token-unavailable")
    for other in ("GITHUB_TOKEN", "AGENT_OS_CKR6_STATUS_TOKEN"):
        assert run.publish_result(**{other: "publish-token"}) == (4, "agent_os_ckr6_publish_token-shared")
    assert run.git.writes == []


def test_the_process_that_launches_the_worker_never_holds_the_publish_credential(connected):
    run = connected()
    code, (outcome,) = run.command("reconcile", AGENT_OS_CKR6_PUBLISH_TOKEN="publish-token")
    assert (code, outcome["reason"]) == (4, "agent_os_ckr6_publish_token-not-allowed")
    assert run.launches() == []


def test_a_missing_grant_writes_nothing_and_a_later_grant_publishes_once(connected):
    run = connected()
    run.code_at_a()
    run.granted = False
    assert run.publish_result() == (1, "ckr6-publish-owner-grant-missing")
    assert run.git.writes == [], "not even a blob is uploaded without a grant"
    run.granted = True
    assert run.publish_result() == (0, "result-published")
    run.reach_b()
    assert run.reconcile()[0] == "qa-pending"


@pytest.mark.parametrize("change", [
    {"task_approval_id": "other"}, {"worker_result_id": "other"}, {"expected_head_sha": B},
    {"allowed_paths": ("src/a.py", "src/b.py")}, {"branch": "main"}, {"authorized": 1},
], ids=lambda c: next(iter(c)))
def test_a_grant_for_anything_else_is_no_grant(connected, change):
    run = connected()
    run.code_at_a()
    exact = run.current_grant
    run.current_grant = lambda: {**exact(), **change}
    assert run.publish_result()[0] == 1
    assert run.git.writes == []


def test_the_coding_approval_alone_never_publishes(connected):
    run = connected()
    run.code_at_a()
    proof, approval = run.world.host.verify_coding_head(PR, A)
    run.current_grant = lambda: approval
    assert run.publish_result() == (1, "ckr6-publish-owner-grant-missing")
    assert run.git.writes == []


def test_an_owner_revocation_between_uploads_stops_the_branch_update(connected):
    run = connected()
    run.code_at_a()
    create_commit = run.git.create_commit

    def revoke_after_commit(*args, **kwargs):
        sha = create_commit(*args, **kwargs)
        run.world.authorize(run.world.proposal(), active=False)
        return sha

    run.git.create_commit = revoke_after_commit
    run.current_grant = (lambda grant: lambda: grant)(run.current_grant())
    assert run.publish_result()[0] == 1
    assert run.git.writes == ["blob", "tree", "commit"] and run.world.gh.head == A


def test_an_upload_stored_under_another_identity_stops_before_the_tree(connected):
    run = connected()
    run.code_at_a()
    upload = run.git.create_blob
    run.git.create_blob = lambda *args: upload(*args) and "0" * 40
    assert run.publish_result()[0] == 1
    assert run.git.writes == ["blob"] and run.world.gh.head == A


def test_a_grant_revoked_at_github_loses_the_atomic_comparison(connected):
    run = connected()
    run.code_at_a()
    run.git.grant_oid = "f" * 40
    assert run.publish_result() == (1, "result-publication-unconfirmed")
    assert "ref" not in run.git.writes and run.world.gh.head == A


def test_a_lost_response_is_settled_by_reading_and_never_repeated(connected):
    run = connected()
    run.code_at_a()
    run.git.fault = "lost-response"
    assert run.publish_result() == (0, "result-published")
    assert run.publish_result() == (0, "result-already-published")
    assert run.git.writes.count("ref") == 1
    run.reach_b()
    assert run.reconcile()[0] == "qa-pending"


@pytest.mark.parametrize("step", ["create_blob", "create_tree", "create_commit"])
def test_github_failing_before_the_branch_moves_leaves_a_safe_repeat(connected, monkeypatch, step):
    run = connected()
    run.code_at_a()

    def unavailable(*_args, **_kwargs):
        raise GitObjectTransportError(step, "transport-failure", mutation_state=MutationState.UNCERTAIN)

    with monkeypatch.context() as patch:
        patch.setattr(run.git, step, unavailable, raising=False)
        assert run.publish_result() == (1, "result-publication-unconfirmed")
    assert run.world.gh.head == A and "ref" not in run.git.writes
    assert run.publish_result() == (0, "result-published")
    assert run.git.writes.count("ref") == 1


def test_a_concurrent_publisher_cannot_move_the_branch_twice(connected):
    run = connected()
    run.code_at_a()

    def other_publisher_wins():
        run.git.fault = None
        assert run.publish_result() == (0, "result-published")

    run.git.fault = other_publisher_wins
    assert run.publish_result() == (0, "result-published")  # by content, whoever moved it
    assert run.git.writes.count("ref") == 1


def test_bytes_changed_after_the_worker_exited_are_never_published(connected):
    run = connected()
    run.code_at_a()
    (run.tree / "src" / "b.py").write_text("b = 'tampered'\n")
    assert run.publish_result()[0] == 1
    assert run.git.writes == []


def test_a_head_moved_by_someone_else_is_neither_overwritten_nor_attributed(connected):
    run = connected()
    run.code_at_a()
    run.world.gh.head = B  # same path, same parent, different content
    run.git.entries = (SimpleNamespace(path="src/b.py", mode="100644", sha="9" * 40),)
    assert run.publish_result() == (1, "ckr6-publish-head-moved")
    assert run.git.writes == []
    run.reach_b()
    assert run.reconcile()[0] == "coding-output-unattributed"
    run.deliver_signed_qa()
    assert run.reconcile()[0] == "coding-output-unattributed"
    assert run.staged() == {}


def test_the_workers_own_commit_claim_proves_nothing(connected):
    run = connected(claimed=B)
    run.code_at_a()
    run.world.gh.head = B
    run.git.entries = (SimpleNamespace(path="src/b.py", mode="100644", sha="9" * 40),)
    run.reach_b()
    assert run.reconcile()[0] == "coding-output-unattributed"


@pytest.mark.parametrize("change", [
    lambda git: setattr(git, "parent", BASE),
    lambda git: setattr(git, "entries", git.entries + (SimpleNamespace(
        path="src/a.py", mode="100644", sha="9" * 40),)),
    lambda git: setattr(git, "entries", tuple(SimpleNamespace(
        path=e.path, mode="100755", sha=e.sha) for e in git.entries)),
], ids=["another-parent", "extra-file", "mode"])
def test_only_the_exact_recorded_commit_shape_is_attributed(connected, change):
    run = connected()
    run.publish_b()
    change(run.git)
    assert run.reconcile()[0] == "coding-output-unattributed"


@pytest.mark.parametrize("edit, changed", [
    ('Path("src/b.py").unlink()', ("src/b.py",)),
    (EDIT, ()),
    (EDIT + '; Path("src/extra.py").write_text("x")', ("src/b.py",)),
], ids=["deletion", "unreported-change", "extra-file"])
def test_output_that_is_not_exactly_the_reported_files_is_never_published(connected, edit, changed):
    run = connected(edit=edit, changed=changed)
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    run.reconcile()
    run.world.tick()
    run.reconcile()
    assert run.publish_result()[0] in (0, 1)
    assert run.git.writes == [] and run.world.gh.head == A


# --------------------------------------------------------------------- recovery


def test_a_crash_after_the_receipt_recovers_from_it_without_a_second_launch(connected, monkeypatch):
    run = connected()
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    from agent_os_execution_service.coding_worker_claude_scheduler_host import ProtectedClaudeCodingWorkerHost
    with monkeypatch.context() as patch:
        patch.setattr(ProtectedClaudeCodingWorkerHost, "_verify",
                      lambda *_: (_ for _ in ()).throw(RuntimeError("host died before settling")))
        run.reconcile()
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    assert repository.get_task(run.request.task_id).status is TaskStatus.RUNNING
    repository.close()
    run.world.tick()
    assert run.reconcile()[0] == "coding-continuation-reconciled"
    assert run.reconcile()[0] == "coding-output-unpublished"
    assert len(run.launches()) == 1


def test_publication_waits_for_settled_coding(connected):
    run = connected()
    assert run.publish_result()[0] == 1
    assert run.git.writes == [] and run.launches() == []


# -------------------------------------------------------------- independent QA sweep


__all__ = [
    "test_publication_is_off_by_default_and_needs_its_own_credential",
    "test_the_process_that_launches_the_worker_never_holds_the_publish_credential",
    "test_a_missing_grant_writes_nothing_and_a_later_grant_publishes_once",
    "test_a_grant_for_anything_else_is_no_grant",
    "test_the_coding_approval_alone_never_publishes",
    "test_an_owner_revocation_between_uploads_stops_the_branch_update",
    "test_an_upload_stored_under_another_identity_stops_before_the_tree",
    "test_a_grant_revoked_at_github_loses_the_atomic_comparison",
    "test_a_lost_response_is_settled_by_reading_and_never_repeated",
    "test_github_failing_before_the_branch_moves_leaves_a_safe_repeat",
    "test_a_concurrent_publisher_cannot_move_the_branch_twice",
    "test_bytes_changed_after_the_worker_exited_are_never_published",
    "test_a_head_moved_by_someone_else_is_neither_overwritten_nor_attributed",
    "test_the_workers_own_commit_claim_proves_nothing",
    "test_only_the_exact_recorded_commit_shape_is_attributed",
    "test_output_that_is_not_exactly_the_reported_files_is_never_published",
    "test_a_crash_after_the_receipt_recovers_from_it_without_a_second_launch",
    "test_publication_waits_for_settled_coding",
]
