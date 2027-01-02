"""Sandboxed worker execution and end-to-end production commands.

Collected through test_ckr6_production_worker.py.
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


def test_the_commands_alone_carry_one_assignment_to_a_dormant_lesson_and_retirement(connected):
    run = connected()
    run.code_at_a()
    assert len(run.launches()) == 1 and run.git.writes == [], "coding may not publish"

    assert run.publish_result() == (0, "result-published")
    assert run.git.writes == ["blob", "tree", "commit", "ref"]
    assert list(run.git.blobs.values()) == [OUTPUT]
    assert run.publish_result() == (0, "result-already-published")
    run.reach_b()
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    assert run.sweep_qa() == (0, "qa-run-not-found")

    assert run.deliver_signed_qa() == (0, "qa-attested")
    assert run.sweep_qa() == (0, "qa-already-attested")
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    assert run.writes() == (0, 0), "staging is not publication"
    assert run.publish() == "learning-recovery-scan-complete" and run.writes() == (1, 1)
    (receipt,) = run.receipts()
    assert receipt["activation_authorized"] is False

    run.world.gh.pr_state, run.world.gh.merge_commit = "closed", MAIN
    assert run.reconcile()[0] == "merged-closure-pending"
    assert run.sweep_qa() == (0, "qa-head-not-open")
    run.world.gh.issue_state, run.world.gh.issue_state_reason = "closed", "completed"
    assert run.reconcile()[0] == "terminal-completed"
    assert len(_terminal_lines(run.audit_path)) == 1
    assert run.command("reconcile") == (0, [])
    assert len(run.launches()) == 1 and run.git.writes == ["blob", "tree", "commit", "ref"]
    assert run.writes() == (1, 1)


def test_the_worker_process_gets_only_the_environment_the_owner_chose(connected, monkeypatch):
    for name in ("GITHUB_TOKEN", "AGENT_OS_CKR6_STATUS_TOKEN", "NOTION_TOKEN"):
        monkeypatch.setenv(name, "host-secret")
    run = connected()
    run.code_at_a()
    (launch,) = run.launches()
    assert set(launch["env"]) <= {"PATH", "LC_CTYPE"}


@pytest.mark.parametrize("environment", [
    None, {"GITHUB_TOKEN": "x"}, {"GH_TOKEN": "x"}, {"NOTION_TOKEN": "x"},
    {"AGENT_OS_QA_SIGNING_KEY_FILE": "/etc/key"},
])
def test_a_worker_that_would_inherit_or_receive_host_credentials_is_refused(connected, environment):
    run = connected()
    with pytest.raises(ConnectionInvalid, match="worker-environment"):
        run.connection(worker_environment=environment)


def test_nothing_starts_until_the_worker_sandbox_is_installed(connected, monkeypatch):
    run = connected()
    Path(run.binary).parent.chmod(0o755)
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    assert set(run.checked) == {(run.binary, str(run.tree))}
    with monkeypatch.context() as patch:
        patch.setattr(continuation, "require_installed", run.sandbox_check)
        for _ in range(2):
            code, (outcome,) = run.command("reconcile")
            assert code == 4 and outcome["reason"] == "coding-worker-sandbox-launcher-not-approved"
    assert run.launches() == []

    # The claim was not spent, so the same assignment continues once it is fixed.
    assert run.reconcile()[0] == "verified-current-head"
    run.world.tick()
    assert run.reconcile()[0] == "coding-output-unpublished" and len(run.launches()) == 1


def test_publishing_never_launches_a_worker_so_it_does_not_need_the_sandbox(connected):
    run = connected()
    run.code_at_a()
    run.checked.clear()
    assert run.publish_result() == (0, "result-published") and run.checked == []


# -------------------------------------------------------------- result publication


__all__ = [
    "test_the_commands_alone_carry_one_assignment_to_a_dormant_lesson_and_retirement",
    "test_the_worker_process_gets_only_the_environment_the_owner_chose",
    "test_a_worker_that_would_inherit_or_receive_host_credentials_is_refused",
    "test_nothing_starts_until_the_worker_sandbox_is_installed",
    "test_publishing_never_launches_a_worker_so_it_does_not_need_the_sandbox",
]
