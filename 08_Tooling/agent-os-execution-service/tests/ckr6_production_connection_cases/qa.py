"""Independent QA dispatch, verification and identity.

Collected through test_ckr6_production_qa.py.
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


def test_qa_is_matched_to_its_own_assignment_when_several_are_active(monkeypatch):
    heads = {1: {"assignment_id": "task-1"}, 2: {"assignment_id": "task-2"}, 3: None}
    ports = {}
    monkeypatch.setattr(cli, "_qa_identity", lambda _env: (1, "job"))
    monkeypatch.setattr(cli, "_qa_dispatch_actors", lambda _env: QA_ACTORS)
    monkeypatch.setattr(cli, "_read_transport", lambda _env: SimpleNamespace(read_job=None))
    for name in ("_qa_store", "_qa_key"):
        monkeypatch.setattr(cli, name, lambda _env: None)
    monkeypatch.setattr(cli, "qa_outcome_reader", lambda store, **kwargs: ports.update(kwargs))
    cli.independent_qa_reader(
        SimpleNamespace(active_pull_requests=lambda: tuple(heads), authorized_head=heads.get), {})
    assert ports["read_authorized_task"]("task-2") == heads[2]
    assert ports["read_authorized_task"]("task-3") is None
    assert callable(ports["read_qualified_dispatch_run"])


def test_the_qa_reader_reads_the_process_environment_by_default(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_qa_identity", lambda env: seen.append(env) or (1, "job"))
    monkeypatch.setattr(cli, "_qa_dispatch_actors", lambda env: seen.append(env) or QA_ACTORS)
    monkeypatch.setattr(cli, "_read_transport",
                        lambda env: seen.append(env) or SimpleNamespace(read_job=None))
    for name in ("_qa_store", "_qa_key"):
        monkeypatch.setattr(cli, name, lambda env: seen.append(env))
    monkeypatch.setattr(cli, "qa_outcome_reader", lambda store, **kwargs: None)
    cli.independent_qa_reader(SimpleNamespace(active_pull_requests=tuple, authorized_head=None))
    assert seen and all(env is cli.os.environ for env in seen)


def test_the_live_linked_issue_refuses_a_pull_request_that_names_itself(monkeypatch):
    bodies = {7: "Part of #7", 8: "Part of #7"}
    _, ports, _transport = _qa_reader_with(
        monkeypatch, pull=lambda number: {"body": bodies[number]})
    assert ports["read_live_linked_issue"](8) == 7
    with pytest.raises(ValueError):
        ports["read_live_linked_issue"](7)


def test_the_qualified_dispatch_port_is_pinned_and_allows_merged_prs(monkeypatch):
    # The run ID now comes from the MAC-verified payload inside the reader;
    # production wiring only pins transport + workflow and allows merged PRs.
    from agent_os_execution_service.ckr6_production import qa_dispatch_provenance

    seen = {}
    monkeypatch.setattr(
        qa_dispatch_provenance, "qualified_dispatch_run",
        lambda transport, **kwargs: seen.update(transport=transport, **kwargs)
        or {"id": kwargs["run_id"]})
    _read, ports, transport = _qa_reader_with(monkeypatch)
    result = ports["read_qualified_dispatch_run"](
        run_id=111, pr_number=2, head_sha="a" * 40)
    assert result == {"id": 111}
    assert seen == {"transport": transport, "run_id": 111, "workflow_id": 1,
                    "pr_number": 2, "expected_head": "a" * 40,
                    "trusted_actors": QA_ACTORS, "allow_merged_pr": True}


def test_qa_attest_reads_github_with_its_own_environment(monkeypatch):
    seen, _, env = _qa_attest_ports(monkeypatch, SimpleNamespace())
    assert len(seen) == 1 and seen[0] is env


@pytest.mark.parametrize("rows, found", [
    ([{"id": 9}, {"id": 10}], {"id": 9}),
    ([{"id": 9}, {"id": 9}], None),
    ([{"id": 10}], None),
])
def test_qa_attest_reads_exactly_one_matching_job(monkeypatch, rows, found):
    jobs = SimpleNamespace(list_run_jobs=lambda run: rows if run == "5" else [])
    _, ports, _ = _qa_attest_ports(monkeypatch, jobs)
    assert ports["read_job"](9) == found


def test_qa_attest_refuses_a_pull_request_that_names_itself(monkeypatch):
    bodies = {7: "Part of #7", 8: "Part of #7"}
    pulls = SimpleNamespace(read_pull=lambda number: {"body": bodies[number]})
    _, ports, _ = _qa_attest_ports(monkeypatch, pulls)
    assert ports["read_live_linked_issue"](8) == 7
    with pytest.raises(ValueError):
        ports["read_live_linked_issue"](7)


def test_qa_for_an_older_head_is_never_attested_for_the_new_one(connected):
    run = connected()
    run.publish_b()
    run.reconcile()
    run.observe_qa_at(A)
    assert run.deliver_signed_qa() == (0, "qa-run-not-found")
    assert run.reconcile()[0] == "qa-pending" and run.staged() == {}


@pytest.mark.parametrize("change", [
    lambda s: s["run"].update(conclusion="failure"),
    lambda s: s["run"].update(workflow_id=999),
    lambda s: s["run"].update(head_repository={"full_name": "someone/fork"}),
    lambda s: s["job"].update(name="Another job"),
    lambda s: s["job"].update(conclusion="skipped"),
    lambda s: s["assessment"].update(head_sha=A),
    lambda s: s["assessment"].update(qualified=False),
], ids=["run-failed", "other-workflow", "fork", "other-job", "job-skipped", "other-head", "unqualified"])
def test_the_sweep_signs_nothing_it_cannot_verify(connected, change):
    run = connected()
    run.publish_b()
    run.reconcile()
    change(run.qa)
    run.deliver_signed_qa()
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    assert run.staged() == {}


def test_a_record_signed_with_another_key_never_counts(connected, tmp_path):
    run = connected()
    run.publish_b()
    run.reconcile()
    rogue = tmp_path / "rogue-key"
    rogue.write_bytes(b"X" * 32)
    rogue.chmod(0o600)
    trusted = run.env["AGENT_OS_QA_SIGNING_KEY_FILE"]
    run.env["AGENT_OS_QA_SIGNING_KEY_FILE"] = str(rogue)
    assert run.deliver_signed_qa() == (0, "qa-attested")
    run.env["AGENT_OS_QA_SIGNING_KEY_FILE"] = trusted
    assert run.reconcile()[0] == "qa-pending" and run.staged() == {}


def test_a_withdrawn_owner_grant_stops_the_sweep(connected):
    run = connected()
    run.publish_b()
    run.reconcile()
    run.world.authorize(run.world.proposal(), active=False)
    run.world.gh.qa_state = run.qa
    assert run.sweep_qa()[0] == 1


# ------------------------------------------------------------- merged evidence binding


def test_merged_evidence_needs_the_accepted_head_and_a_current_grant(connected):
    run = connected()
    run.publish_b()
    run.reconcile()
    service, gh = run.world.host, run.world.gh
    assert service.authorized_head(PR)["head_sha"] == B
    gh.pr_state = "closed"
    assert service.authorized_head(PR) is None  # closed without merging
    gh.merge_commit = MAIN
    assert service.authorized_head(PR) == {
        "assignment_id": ASSIGNMENT, "repository": REPO, "issue_number": ISSUE,
        "pr_number": PR, "head_sha": B}
    gh.head = C  # never verified by this service
    assert service.authorized_head(PR) is None
    gh.head = B
    run.world.authorize(run.world.proposal(), active=False)
    with pytest.raises(Exception):
        service.authorized_head(PR)


# ------------------------------------------------ a later, ordinary assignment
#
# Five separate facts, each with its own test: the lesson is selected, its exact
# revision is verified, the launch carries it, a process received it, and it was
# used. None of them implies the next. The last stays unproven here on purpose.


@pytest.mark.parametrize(("raw", "expected"), [
    ("Blummer92", frozenset({"Blummer92"})),
    ("Blummer92,agent-os-qa-dispatcher[bot]", frozenset({"Blummer92", "agent-os-qa-dispatcher[bot]"})),
    (",".join(f"user{i}" for i in range(10)), frozenset(f"user{i}" for i in range(10))),
])
def test_the_qa_dispatch_actors_come_only_from_the_host_setting(raw, expected):
    assert cli._qa_dispatch_actors({"AGENT_OS_QA_DISPATCH_ACTORS": raw}) == expected


@pytest.mark.parametrize("env", [
    {}, {"AGENT_OS_QA_DISPATCH_ACTORS": ""}, {"AGENT_OS_QA_DISPATCH_ACTORS": "Blummer92,"},
    {"AGENT_OS_QA_DISPATCH_ACTORS": "Blummer92, other"}, {"AGENT_OS_QA_DISPATCH_ACTORS": "has space"},
    {"AGENT_OS_QA_DISPATCH_ACTORS": ",".join(f"user{i}" for i in range(11))},
])
def test_a_missing_or_malformed_qa_dispatch_actor_setting_is_a_configuration_error(env):
    with pytest.raises(cli.ConfigError, match="^agent_os_qa_dispatch_actors-invalid$"):
        cli._qa_dispatch_actors(env)


def test_qa_sweep_refuses_missing_dispatch_actors_before_reading_any_head(monkeypatch):
    """Otherwise a misconfigured host reports a clean sweep until the first QA run exists."""
    monkeypatch.setattr(cli, "_qa_identity", lambda env: (1, "job"))
    monkeypatch.setattr(cli, "_qa_key", lambda env: b"k" * 32)
    monkeypatch.setattr(cli, "_qa_store", lambda env: None)
    monkeypatch.setattr(cli, "_read_transport", lambda env: None)
    service = SimpleNamespace(active_pull_requests=lambda: [])
    with pytest.raises(cli.ConfigError, match="^agent_os_qa_dispatch_actors-invalid$"):
        cli._qa_sweep({}, service)
    assert cli._qa_sweep({"AGENT_OS_QA_DISPATCH_ACTORS": "Blummer92"}, service) == 0


def test_both_qa_paths_pin_the_configured_dispatch_actors(monkeypatch):
    from agent_os_execution_service.ckr6_production import qa_dispatch_provenance

    seen = []
    monkeypatch.setattr(qa_dispatch_provenance, "qualified_dispatch_run",
                        lambda transport, **kwargs: seen.append(kwargs["trusted_actors"]) or {})
    _seen_env, ports, _env = _qa_attest_ports(monkeypatch, SimpleNamespace())
    ports["read_run"](5)
    _read, reader_ports, _transport = _qa_reader_with(monkeypatch)
    reader_ports["read_qualified_dispatch_run"](run_id=111, pr_number=2, head_sha="a" * 40)
    assert seen == [QA_ACTORS, QA_ACTORS]


__all__ = [
    "test_qa_is_matched_to_its_own_assignment_when_several_are_active",
    "test_the_qa_reader_reads_the_process_environment_by_default",
    "test_the_live_linked_issue_refuses_a_pull_request_that_names_itself",
    "test_the_qualified_dispatch_port_is_pinned_and_allows_merged_prs",
    "test_qa_attest_reads_github_with_its_own_environment",
    "test_qa_attest_reads_exactly_one_matching_job",
    "test_qa_attest_refuses_a_pull_request_that_names_itself",
    "test_qa_for_an_older_head_is_never_attested_for_the_new_one",
    "test_the_sweep_signs_nothing_it_cannot_verify",
    "test_a_record_signed_with_another_key_never_counts",
    "test_a_withdrawn_owner_grant_stops_the_sweep",
    "test_merged_evidence_needs_the_accepted_head_and_a_current_grant",
    "test_the_qa_dispatch_actors_come_only_from_the_host_setting",
    "test_a_missing_or_malformed_qa_dispatch_actor_setting_is_a_configuration_error",
    "test_qa_sweep_refuses_missing_dispatch_actors_before_reading_any_head",
    "test_both_qa_paths_pin_the_configured_dispatch_actors",
]
