"""The shipped host composition, provisioned and driven only by the installed commands.

This reuses the production-connection world, but nothing here is a test binding:
the owner's module only imports ``installed_assignment``, the task comes from
``prepare-assignment``, and the grant is a real owner record plus a grant ref.

Simulated as there: GitHub, Notion, the ``claude`` executable, the systemd
readback, the holder's cgroup and the owner's lesson-reviewer model. This is
not evidence about a deployed host.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import io
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import installed_assignment as installed
from agent_os_execution_service.ckr6_production.task_approval import approval_payload, task_approval_identity
from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from workflow_scheduler.models import ApprovalDecision, TaskStatus
from workflow_scheduler.repository import SQLiteRepository, sqlite_repository

import test_ckr6_production_connection as base
from ckr6_production_connection_cases import support as production_support
import test_ckr6_trusted_host as trusted
from ckr_v2_fixtures import selected_reader
from test_ckr6_assignment_learning_replay import ASSIGNMENT, LESSON, assignment  # noqa: F401
from test_ckr6_autonomous_e2e import (  # noqa: F401
    A, B, ISSUE, MAIN, OWNER, PR, REPO, T0, _terminal_lines, _ts, world,
)
from test_ckr6_production_connection import (  # noqa: F401
    Connected, GitHubWithQA, _delivery, _expected, connected, later,
)
from test_ckr6_production_connection import protected, repo  # noqa: F401

PACKET = {"implementation_packet": {"objective": "bounded implementation"},
          "packet_source_fingerprint": "1" * 64, "source_identity_fingerprint": "2" * 64,
          "task_reference": "Implement the owner-approved stage", "worker_version": "2.1.358"}
SLICE = "system.slice"
UNIT = "agent-os-ckr6-reconcile.service"


class GitHubWithGrants(GitHubWithQA):
    grant_ref = None  # (branch, sha) the owner created

    def request(self, method, url, *, headers, body=None):
        marker = f"/repos/{REPO}/git/ref/heads/agent-os/ckr6-grants/"
        if method == "GET" and marker in url:
            branch, sha = self.grant_ref or (None, None)
            if branch is None or not url.endswith("/heads/" + branch):
                return self._json(404, {})
            return self._json(200, {"object": {"sha": sha}})
        return super().request(method, url, headers=headers, body=body)


class Installed(Connected):
    """The same assignment, on the documented directory layout."""

    prepared = True

    def __init__(self, world, tmp_path, provider, *, monkeypatch, **changes):  # noqa: F811
        super().__init__(world, tmp_path, provider, monkeypatch=monkeypatch, **changes)
        world.gh.__class__ = GitHubWithGrants
        self.git.grant_oid = A
        self.root = tmp_path / "worker" / "host"
        for name in ("workspaces", "workspace-git", "worker-output", "audit"):
            (self.root / name).mkdir(parents=True, mode=0o700)
        self.tree = self.tree.rename(self.root / "workspaces" / "current")
        self.gitdir = self.gitdir.rename(self.root / "workspace-git" / "current")
        self.audit_path = self.root / "audit" / "terminal.jsonl"
        monkeypatch.setattr(installed, "ROOT", self.root)
        monkeypatch.setattr(installed, "WORKER_LAUNCHER", self.binary)
        monkeypatch.setattr(installed, "git_objects", lambda token: self.git)
        monkeypatch.setattr(installed, "build_production_ckr6_service", self._learning)
        for name, value in {**self.env, "ANTHROPIC_API_KEY": "model-key",
                            "ANTHROPIC_MODEL": "claude-test-1"}.items():
            monkeypatch.setenv(name, value)
        # The shipped composition wires the owner's reviewer in, and a declined
        # or absent review vetoes staging. So the rig's owner has configured a
        # proving reviewer and QA proved a regression test: staging-expecting
        # tests exercise the reviewed path, never an unreviewed bypass. Tests
        # for the held/absent/declined cases override this explicitly.
        # Independent regression evidence ships switched off; these tests
        # cover the route as it works once a trusted collector exists.
        from agent_os_execution_service.ckr6_production import lesson_review

        config, _asked = _proven_fix(self, tmp_path, monkeypatch)
        monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
        monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
        module = tmp_path / "worker" / "bindings" / "ckr6_host_bindings.py"
        module.write_text(
            "from agent_os_execution_service.ckr6_production.installed_assignment import (\n"
            "    load_autonomous_continuation, load_result_publication)\n")
        # This process is the reconcile unit, as systemd would have started it.
        cgroups, self.proc_cgroup = tmp_path / "worker" / "cgroup2", tmp_path / "worker" / "proc-cgroup"
        cgroups.mkdir()
        (cgroups / "cgroup.controllers").write_text("")
        self.proc_cgroup.write_text(f"0::/{SLICE}/{UNIT}\n")
        monkeypatch.setattr(sqlite_repository, "_CGROUP_V2_ROOT", str(cgroups))
        monkeypatch.setattr(sqlite_repository, "_PROC_SELF_CGROUP", str(self.proc_cgroup))
        monkeypatch.setattr(installed, "CGROUP_ROOT", str(cgroups))
        monkeypatch.setattr(installed, "read_unit", lambda name: installed.UnitState(
            "loaded", "active", "1", SLICE))
        assert self.command("scheduler-bootstrap") == (0, [{"state": "scheduler-store-bootstrapped"}])
        if self.prepared:
            assert self.prepare()[1]["state"] == "prepared"

    def _learning(self):
        """The real composition; its Notion pages and GitHub are this world's."""
        service, self.github, _ = trusted.build(self.tmp_path)
        service.transport = self.world.host._transport
        service.lesson_reader = selected_reader(self.lessons)
        service.existing_lesson_catalogue = lambda: self.existing
        self.journal = base.FileTaskRequestJournal(service.config.journal_dir, task_id="learning-staging")
        return service

    # ---------------------------------------------------------- the new commands
    def prepare(self, *flags, proposal=None, request=None, packet=None, confirm=None):
        proposal = proposal or self.world.proposal()
        files = {"proposal": approval_payload(proposal), "worker-request": request or self.request.to_dict(),
                 "packet": packet or PACKET}
        argv = ["prepare-assignment", "--confirm", confirm or task_approval_identity(proposal), *flags]
        for name, value in files.items():
            path = self.tmp_path / "worker" / f"{name}.json"
            path.write_text(json.dumps(value))
            argv += ["--" + name, str(path)]
        code, (outcome,) = self.command(*argv)
        return code, outcome

    def refused(self, *flags, **changes):
        code, outcome = self.prepare(*flags, **changes)
        assert code in (1, 4), outcome
        return outcome["reason"]

    def store(self):
        return SQLiteRepository(str(self.root / "scheduler" / "tasks.sqlite"))

    def task(self):
        repository = self.store()
        try:
            return repository.get_task(self.request.task_id)
        finally:
            repository.close()

    def record(self):
        """(owner record text, grant ref facts) as the command prints them."""
        out, err = io.StringIO(), io.StringIO()
        with self.monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", out)
            patch.setattr(sys, "stderr", err)
            code = cli.main(["publication-record", "--request", self.request.request_id], env=self.env)
        assert code == 0, out.getvalue()
        return out.getvalue().rstrip("\n"), json.loads(err.getvalue())

    def owner_grants(self, *, author=OWNER):
        text, ref = self.record()
        self.world.gh.comment(author, text)
        self.world.gh.grant_ref = (ref["grant_ref"].removeprefix("refs/heads/"), ref["grant_sha"])

    def publish_b(self):
        self.code_at_a()
        self.owner_grants()
        assert self.publish_result() == (0, "result-published")
        self.reach_b()


class Unprepared(Installed):
    prepared = False


@pytest.fixture
def host(assignment, monkeypatch):  # noqa: F811
    return lambda kind=Installed, **changes: assignment(kind, monkeypatch=monkeypatch, **changes)


# ------------------------------------------------------------------ whole chain
def test_the_shipped_composition_carries_one_assignment_to_retirement(host):
    run = host()
    run.code_at_a()
    (launch,) = run.launches()
    assert set(launch["env"]) - {"LC_CTYPE"} == {"ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"}, "only what the sandbox passes on"
    assert run.publish_result() == (1, "ckr6-publish-owner-grant-missing")
    run.owner_grants()
    assert run.git.writes == []
    assert run.publish_result() == (0, "result-published")
    assert run.publish_result() == (0, "result-already-published")
    run.reach_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The signed outcome reaches the governed intake, which stages and never publishes.
    # Staging came through the owner's reviewer, not around it.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    (record,) = run.staged().values()
    assert record["rule_review"]["state"] == "accepted"
    assert record["rule_review"]["reviewer"] == "automatic:review-model-2"
    assert record["publication_authorized"] is False and record["activation_authorized"] is False
    assert run.writes() == (0, 0)
    run.world.gh.pr_state, run.world.gh.merge_commit = "closed", MAIN
    run.world.gh.issue_state, run.world.gh.issue_state_reason = "closed", "completed"
    assert run.reconcile()[0] == "terminal-completed"
    assert len(_terminal_lines(run.audit_path)) == 1 and len(run.launches()) == 1
    assert run.git.writes == ["blob", "tree", "commit", "ref"]


def test_a_later_assignment_receives_the_earlier_lesson_without_being_told(later, monkeypatch):  # noqa: F811
    """``later`` publishes a first lesson, then provisions unrelated-looking work that needs it."""
    run = later()
    run.reconcile()
    (launch,) = run.launches()
    assert LESSON["Guardrail"] in launch["prompt"]
    recorded = _delivery(run.task())
    assert recorded["guidance_identity_sha256"] == guidance_identity_sha256([_expected(run.page)])


@pytest.fixture(autouse=True)
def _later_runs_on_the_shipped_composition(monkeypatch):
    monkeypatch.setattr(production_support, "Connected", Installed)


def test_an_edited_lesson_never_reaches_the_worker(later):  # noqa: F811
    run = later()
    run.page["last_edited_time"] = "2027-01-01T00:00:00.000Z"
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []


def test_a_refused_lesson_attempt_leaves_room_for_a_fresh_admission(later):  # noqa: F811
    """A refusal ends one attempt. The issue, approval and signed admission stay usable."""
    run = later(decision="uncertain")
    run.reconcile()
    assert run.task().status is TaskStatus.GOVERNANCE_BLOCKED and len(run.launches()) == 1

    binary = Path(run.binary)
    binary.write_text(binary.read_text().replace("cli.assess('uncertain')", "cli.assess('relevant')"))
    refused = run.request
    run.log.write_text("")
    # The refused request itself stays ended, however often it is prepared or swept.
    assert run.prepare()[1]["task_status"] == "governance_blocked"
    run.world.tick()
    run.reconcile()
    assert run.launches() == []
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"
    run.request = replace(run.request, request_id="", task_id="stage-b-2")
    run.world.tick()
    run.reconcile()
    assert len(run.launches()) == 1 and run.task().status is TaskStatus.COMPLETED
    assert run.request.request_id != refused.request_id


@pytest.mark.parametrize("change", ["lesson-revised", "approval-revoked", "head-moved"])
def test_a_fresh_attempt_cannot_use_an_authorization_that_is_no_longer_current(later, change):  # noqa: F811
    run = later(decision="uncertain")
    run.reconcile()
    run.log.write_text("")
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"
    run.request = replace(run.request, request_id="", task_id="stage-b-2")
    if change == "lesson-revised":
        run.page["last_edited_time"] = "2027-01-01T00:00:00.000Z"
    elif change == "approval-revoked":
        run.world.authorize(run.world.proposal(), active=False)
    else:
        run.world.gh.head = "c" * 40
    run.world.tick()
    run.reconcile()
    assert run.launches() == [] and run.task().status is TaskStatus.DRAFT


def test_without_the_lesson_reader_nothing_starts(host, monkeypatch):
    run = host()
    build = run._learning

    def switched_off():
        service = build()
        service.lesson_reader = None
        return service

    monkeypatch.setattr(installed, "build_production_ckr6_service", switched_off)
    code, (outcome,) = run.command("reconcile")
    assert (code, outcome["reason"]) == (4, "ckr6-lesson-reader-unavailable")
    assert run.launches() == []


def test_reconcile_names_a_missing_assignment(host):
    run = host(Unprepared)
    code, (outcome,) = run.command("reconcile")
    assert (code, outcome["reason"]) == (4, "ckr6-assignment-missing")


# ------------------------------------------------------------------ C1 provisioning
def test_prepare_writes_one_draft_task_one_approval_and_one_private_file(host):
    run = host(Unprepared)
    code, outcome = run.prepare("--dry-run")
    assert (code, outcome["state"]) == (0, "would-prepare")
    assert run.task() is None and not (run.root / "assignment.json").exists()

    code, outcome = run.prepare()
    approval_id = task_approval_identity(run.world.proposal())
    assert (code, outcome) == (0, {
        "state": "prepared", "workflow_id": outcome["workflow_id"], "task_id": run.request.task_id,
        "request_id": run.request.request_id, "task_approval_id": approval_id,
        "execution_authorized": False})
    task = run.task()
    assert task.status is TaskStatus.DRAFT and task.idempotency_key == run.request.request_id
    assert task.payload == {"coding_worker_request_id": run.request.request_id}
    repository = run.store()
    approval = repository.get_approval_request(task.id)
    repository.close()
    assert (approval.decision, approval.approver, approval.reason) == (
        ApprovalDecision.APPROVED, OWNER, approval_id)
    path = run.root / "assignment.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert "model-key" not in path.read_text() and "environment" not in path.read_text()
    before = path.read_bytes()
    assert run.prepare() == (0, {**outcome, "state": "already-prepared"})
    assert path.read_bytes() == before and run.launches() == []


@pytest.mark.parametrize("crash", ["create_workflow_with_tasks", "create_approval_request", "file"])
def test_a_crash_between_writes_is_refused_by_the_launch_and_finished_by_a_rerun(host, monkeypatch, crash):
    run = host(Unprepared)
    with monkeypatch.context() as patch:
        if crash == "file":
            patch.setattr(installed.os, "replace", _die)
        else:
            original = getattr(SQLiteRepository, crash)

            def write_then_die(self, *args):
                original(self, *args)
                _die()

            patch.setattr(SQLiteRepository, crash, write_then_die)
        with pytest.raises(KeyboardInterrupt):
            run.prepare()
    code, (outcome,) = run.command("reconcile")
    assert (code, outcome["reason"]) == (4, "ckr6-assignment-missing")
    assert sorted(p.name for p in run.root.glob(".assignment-*")) == []
    assert run.prepare()[1]["state"] == "prepared"
    run.code_at_a()
    assert len(run.launches()) == 1


def _die(*_args):
    raise KeyboardInterrupt


def test_concurrent_provisioners_produce_one_assignment(host, monkeypatch):
    run = host(Unprepared)
    service = run.world.make_service()
    proposal = run.world.proposal()

    def go(_):
        return installed.prepare_assignment(
            service, proposal=proposal, worker_request=run.request.to_dict(), packet=PACKET,
            confirm=task_approval_identity(proposal))["state"]

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(go, range(4))) == ["already-prepared"] * 3 + ["prepared"]
    with sqlite3.connect(run.root / "scheduler" / "tasks.sqlite") as con:
        assert [con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("workflows", "tasks", "approval_requests")] == [1, 1, 1]


def test_only_the_owners_current_record_is_projected(host):
    run = host(Unprepared)
    unknown = replace(run.world.proposal(), task_id="task-never-approved")
    assert run.refused(proposal=unknown).startswith("ckr6-owner-authorization-")
    assert run.refused(confirm="agent-os.ckr6-task-approval:" + "0" * 64) == (
        "ckr6-assignment-confirmation-mismatch")
    run.world.authorize(run.world.proposal(), active=False)
    assert run.refused() == "ckr6-owner-authorization-authorization-revoked"
    assert run.task() is None and not (run.root / "assignment.json").exists()


@pytest.mark.parametrize("change", [
    dict(base_sha="9" * 40), dict(issue_or_handoff_identity="issue:1"),
    dict(allowed_paths=("src/b.py", "src/c.py")),
])
def test_a_request_outside_the_approval_is_refused(host, change):
    run = host(Unprepared)
    request = replace(run.request, request_id="", **change).to_dict()
    assert run.refused(request=request) == "ckr6-assignment-request-mismatch"


def test_altered_or_unusable_inputs_are_refused(host):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation

    run = host(Unprepared)
    assert run.refused(request={**run.request.to_dict(), "task_id": "other"}) == (
        "ckr6-assignment-request-invalid")
    repair = replace(run.request, request_id="", operation=CodingWorkerOperation.REPAIR,
                     normalized_failure_evidence_id_or_none="ci-1-attempt-1")
    assert run.refused(request=repair.to_dict()) == "ckr6-assignment-operation-unsupported"
    for change in ({"worker_environment": {}}, {"worker_version": 1}, {"packet_source_fingerprint": "x"},
                   {"implementation_packet": {"objective": ["x"] * 3, "unusable": float("nan")}}):
        assert run.refused(packet={**PACKET, **change}) in (
            "ckr6-assignment-packet-invalid", "ckr6-assignment-invalid")
    assert run.task() is None


def test_the_live_head_and_the_checkout_must_be_exactly_the_approved_start(host):
    run = host(Unprepared)
    (run.tree / "left-over.log").write_text("ignored files count")
    assert run.refused() == "ckr6-assignment-checkout-not-clean"
    (run.tree / "left-over.log").unlink()
    run.world.gh.head = B
    assert run.refused() == "ckr6-task-approval-head-stale"
    run.world.gh.head = A
    assert run.prepare()[0] == 0


def test_a_second_assignment_waits_for_the_first(host):
    run = host()
    second = replace(run.request, request_id="", task_id="stage-b-2").to_dict()
    assert run.refused(request=second) == "ckr6-assignment-other-active"  # not started
    run.code_at_a()
    assert run.refused(request=second) == "ckr6-assignment-other-active"  # settled, not finished
    assert run.prepare()[1]["state"] == "already-prepared"


def test_a_lost_store_is_never_replaced_by_an_empty_one(host):
    run = host()
    store = run.root / "scheduler" / "tasks.sqlite"
    assert run.command("scheduler-bootstrap")[1][0]["reason"] == "ckr6-scheduler-store-lost"
    store.unlink()
    assert run.refused() == "ckr6-scheduler-store-missing" and not store.exists()
    assert run.command("scheduler-bootstrap")[1][0]["reason"] == "ckr6-scheduler-store-lost"
    store.touch(mode=0o600)
    assert run.refused() == "ckr6-scheduler-store-lost"


def test_a_missing_input_or_directory_is_a_named_refusal(host, monkeypatch):
    run = host(Unprepared)
    code, (outcome,) = run.command("prepare-assignment", "--proposal", "/nonexistent", "--worker-request", "w",
                                   "--packet", "p", "--confirm", "c")
    assert (code, outcome["reason"]) == (4, "proposal-invalid")
    monkeypatch.setattr(installed, "ROOT", run.root / "absent")
    assert run.refused() == "ckr6-assignment-root-unavailable"


def test_a_request_with_a_receipt_is_never_prepared_again(host):
    run = host()
    run.code_at_a()
    (run.tree / "src" / "b.py").write_text("b = 1\n")  # the checkout is clean again
    (run.root / "assignment.json").unlink()
    (run.root / "scheduler" / "tasks.sqlite").unlink()
    assert run.command("scheduler-bootstrap")[0] == 0
    assert run.refused() == "ckr6-assignment-request-already-used"


@pytest.mark.parametrize("damage", ["mode", "link", "claim", "extra", "text"])
def test_an_altered_assignment_file_is_refused(host, damage):
    run = host()
    path = run.root / "assignment.json"
    value = json.loads(path.read_text())
    if damage == "mode":
        path.chmod(0o640)
    elif damage == "link":
        path.rename(run.root / "elsewhere")
        path.symlink_to(run.root / "elsewhere")
    elif damage == "claim":
        value["scheduler_claim"]["request_id"] = "other"
        path.write_text(json.dumps(value))
    elif damage == "extra":
        path.write_text(json.dumps({**value, "worker_environment": {}}))
    else:
        path.write_text("{")
    code, (outcome,) = run.command("reconcile")
    assert code == 4 and outcome["reason"].startswith("ckr6-assignment-")
    assert run.launches() == []


# ------------------------------------------------------------------ C4 publication grant
@pytest.fixture
def settled(host):
    run = host()
    run.code_at_a()
    run.owner_grants()
    assignment_now = installed.read_assignment()
    run.read_grant = lambda **changes: installed.publish_grant_reader(
        run.world.make_service(), replace(assignment_now, **changes))()
    return run


def test_the_grant_is_exactly_what_the_publisher_expects(settled):
    claim = installed.read_assignment().scheduler_claim
    grant = settled.read_grant()
    assert grant["authorized"] is True and grant["authorization_oid"] == A
    assert grant["allowed_paths"] == ("src/b.py",) and grant["branch"] == "ckr6-work"
    assert grant["workflow_id"] == claim["workflow_id"] and len(grant) == 11


@pytest.mark.parametrize("field, value", [
    ("workflow_id", "other"), ("task_id", "other"), ("request_id", "other"), ("worker_result_id", "other"),
    ("task_approval_id", "other"), ("branch", "other"), ("expected_head_sha", B),
    ("allowed_paths", ("src/a.py", "src/b.py")), ("issue_number", ISSUE + 1),
])
def test_a_record_for_any_other_fact_grants_nothing(settled, field, value):
    service = settled.world.make_service()
    scope = installed._publication_scope(service, installed.read_assignment())
    assert service._intake.publication_is_current(scope) is True
    assert service._intake.publication_is_current(replace(scope, **{field: value})) is False


def test_no_part_of_the_grant_stands_in_for_another(settled):
    gh = settled.world.gh
    exact, record = gh.grant_ref, gh.comments[-1]
    for ref in (None, (exact[0], B), ("agent-os/ckr6-grants/" + "0" * 64, A)):
        gh.grant_ref = ref
        assert settled.read_grant() is None
    gh.grant_ref = exact
    assert settled.read_grant() is not None

    gh.comments.remove(record)  # the ref and the coding approval alone
    assert settled.read_grant() is None
    gh.comments.append({**record, "updated_at": "2027-01-01T00:00:00Z"})  # edited
    assert settled.read_grant() is None
    gh.comments[-1] = {**record, "user": {"login": "someone", "id": 5}}
    assert settled.read_grant() is None
    gh.comments[-1] = record
    settled.world.tick(24 * 3600)  # expired
    assert settled.read_grant() is None
    assert settled.publish_result()[0] == 1 and settled.git.writes == []


def test_revoking_the_coding_approval_withdraws_publication(settled):
    settled.world.authorize(settled.world.proposal(), active=False)
    assert settled.read_grant() is None


def test_posting_the_publication_record_leaves_the_coding_approval_current(settled):
    assert settled.world.make_service().verify_coding_head(PR, A)[0].head_sha == A


def test_there_is_no_record_before_coding_settles_or_for_another_request(host):
    run = host()
    for request in (run.request.request_id, "other"):
        code, (outcome,) = run.command("publication-record", "--request", request)
        assert code == 1 and outcome["reason"] in (
            "ckr6-publish-claim-not-settled", "ckr6-assignment-request-mismatch")


# ------------------------------------------------------------------ C3 recovery
@pytest.fixture
def stranded(host, monkeypatch, tmp_path):
    """A claim held by a reconcile unit that died, seen from a different unit."""

    def start(stage):
        run = host()
        cgroups = tmp_path / "state" / "cgroup2"
        cgroups.mkdir()
        (cgroups / "cgroup.controllers").write_text("")
        proc = tmp_path / "state" / "proc-self-cgroup"
        monkeypatch.setattr(sqlite_repository, "_CGROUP_V2_ROOT", str(cgroups))
        monkeypatch.setattr(sqlite_repository, "_PROC_SELF_CGROUP", str(proc))
        monkeypatch.setattr(installed, "CGROUP_ROOT", str(cgroups))
        run.holder = cgroups / SLICE / UNIT
        run.holder.mkdir(parents=True)
        run.enter = lambda name: proc.write_text(f"0::/{name}\n")
        run.enter(f"{SLICE}/{UNIT}")
        repository = run.store()
        token = repository.try_claim_execution(run.request.task_id, prearm_external_reconciliation=True)
        assert token
        if stage != "claimed":
            assert repository.reserve_coding_worker_launch(run.request.task_id, run.request.request_id, token)
        if stage == "dispatched":
            assert repository.authorize_coding_worker_provider_dispatch(
                run.request.task_id, run.request.request_id, token)
        repository.close()
        run.units = {UNIT: installed.UnitState("loaded", "failed", "0", SLICE),
                     UNIT.replace(".service", ".timer"): installed.UnitState("loaded", "inactive", "", "")}
        read = installed.recover_claim
        monkeypatch.setattr(installed, "recover_claim",
                            lambda **ids: read(**ids, read_unit=lambda name: run.units[name]))
        run.recover = lambda **ids: _recover(run, **ids)
        run.holder.rmdir()
        run.enter(f"{SLICE}/recovery.service")
        return run

    return start


def _recover(run, task=None, request=None, review="review-1"):
    code, (outcome,) = run.command("recover-claim", "--task", task or run.request.task_id,
                                   "--request", request or run.request.request_id, "--review", review)
    return code, outcome.get("reason", outcome["state"])


def _blocks(run):
    with sqlite3.connect(run.root / "scheduler" / "tasks.sqlite") as con:
        return con.execute("SELECT COUNT(*) FROM audit_log WHERE event_type='task_governance_blocked'"
                           ).fetchone()[0]


@pytest.mark.parametrize("stage, state", [
    ("claimed", "claim-released-before-launch"),
    ("reserved", "claim-quarantined-provider-outcome-unknown"),
    ("dispatched", "claim-quarantined-provider-outcome-unknown"),
])
def test_a_dead_claim_ends_once_and_is_never_launched_again(stranded, stage, state):
    run = stranded(stage)
    run.world.authorize(run.world.proposal(), active=False)  # stopping work needs no grant
    assert run.recover() == (0, state)
    assert run.task().status is TaskStatus.GOVERNANCE_BLOCKED and _blocks(run) == 1
    assert run.recover() == (1, "ckr6-recovery-claim-not-recoverable")
    assert _blocks(run) == 1 and run.launches() == [] and run.git.writes == []


def test_recovery_refuses_everything_it_cannot_prove(stranded):
    run = stranded("dispatched")
    timer = UNIT.replace(".service", ".timer")
    stopped = dict(run.units)
    for name, change in ((UNIT, dict(active_state="activating")), (UNIT, dict(main_pid="77")),
                         (UNIT, dict(load_state="not-found")), (timer, dict(active_state="active"))):
        run.units = {**stopped, name: replace(stopped[name], **change)}
        assert run.recover() == (1, "ckr6-recovery-reconcile-not-stopped")
    run.units = {**stopped, UNIT: replace(stopped[UNIT], slice="other.slice")}
    assert run.recover() == (1, "ckr6-recovery-claim-not-recoverable")
    run.units = stopped

    run.enter(f"{SLICE}/{UNIT}")
    assert run.recover() == (1, "ckr6-recovery-needs-its-own-unit")
    run.enter(f"{SLICE}/recovery.service")
    run.holder.mkdir()  # the kernel still shows the holder, whatever systemd says
    assert run.recover() == (1, "ckr6-recovery-claim-not-recoverable")
    run.holder.rmdir()
    assert run.recover(request="other") == (1, "ckr6-recovery-task-mismatch")
    assert run.recover(task="other") == (1, "ckr6-recovery-task-mismatch")
    assert run.recover(review="") == (1, "ckr6-recovery-review-invalid")

    (run.root / "worker-output").rename(run.root / "gone")
    assert run.recover() == (1, "ckr6-worker-output-missing")
    (run.root / "gone").rename(run.root / "worker-output")
    assert run.task().status is TaskStatus.RUNNING and _blocks(run) == 0


def test_a_receipt_sends_the_operator_back_to_reconcile(stranded):
    from _scheduler_coding_worker_fixtures import verified_result

    run = stranded("dispatched")
    result = verified_result(run.request, files_inspected=("src/b.py",), files_changed=())
    installed.WorkerOutputReceipts(installed._output_journal(), installed.read_assignment().workspace()).write(
        run.request, result)
    assert run.recover() == (1, "ckr6-recovery-receipt-exists-run-reconcile")
    assert run.task().status is TaskStatus.RUNNING


def test_after_a_quarantine_only_a_new_request_can_be_prepared(stranded):
    run = stranded("dispatched")
    assert run.recover()[0] == 0
    run.units = {}
    outcome = run.prepare()[1]  # the same request stays ended
    assert (outcome["state"], outcome["task_status"]) == ("already-prepared", "governance_blocked")
    run.enter(f"{SLICE}/{UNIT}")
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    run.reconcile()
    assert run.launches() == []
    second = replace(run.request, request_id="", task_id="stage-b-2").to_dict()
    assert run.prepare(request=second)[1]["state"] == "prepared"


@pytest.mark.parametrize("slice_name, folder", [
    ("system.slice", "/system.slice"), ("a-b.slice", "/a.slice/a-b.slice"), ("-.slice", "")])
def test_the_unit_cgroup_follows_systemds_slice_nesting(slice_name, folder):
    assert installed._unit_cgroup("x.service", slice_name) == f"/sys/fs/cgroup{folder}/x.service"


def test_unit_state_comes_from_systemctl_and_fails_closed(monkeypatch):
    calls = []

    def run(argv, **options):
        calls.append(argv)
        assert "GITHUB_TOKEN" not in options["env"]
        return type("Done", (), {"stdout": "LoadState=loaded\nActiveState=inactive\nMainPID=0\nSlice=system.slice\n"})()

    monkeypatch.setattr(installed.subprocess, "run", run)
    assert installed.read_unit(UNIT) == installed.UnitState("loaded", "inactive", "0", "system.slice")
    assert calls[0][:3] == ["/usr/bin/systemctl", "show", UNIT]
    monkeypatch.setattr(installed.subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(OSError()))
    with pytest.raises(installed.AssignmentRefused, match="unit-state-unavailable"):
        installed.read_unit(UNIT)


def test_every_new_writing_command_obeys_the_kill_switch(capsys):
    for argv in (["scheduler-bootstrap"], ["recover-claim", "--task", "t", "--request", "r", "--review", "v"],
                 ["publication-record", "--request", "r"],
                 ["prepare-assignment", "--proposal", "p", "--worker-request", "w", "--packet", "k",
                  "--confirm", "c"]):
        assert cli.main(argv, env={}) == 3
    assert capsys.readouterr().out.count("disabled") == 4


# ------------------------------------------------------------------ confirmed QA findings of PR #4477
def _to_launch(run):
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    return run.reconcile()


def _later_request(run):
    return replace(run.request, request_id="", task_id="stage-b-2").to_dict()


def _receipt(run):
    return installed._output_journal().read_worker_output(run.request.request_id)


@pytest.fixture
def unit(monkeypatch):
    """The reconcile unit has stopped, and the operator is in another one."""

    def stop(run):
        cgroups = run.proc_cgroup.parent / "cgroup2"
        assert not (cgroups / SLICE / UNIT).exists(), "the kernel removed the holder"
        run.units = {UNIT: installed.UnitState("loaded", "failed", "0", SLICE),
                     UNIT.replace(".service", ".timer"): installed.UnitState("loaded", "inactive", "", "")}
        real = installed.recover_claim
        monkeypatch.setattr(installed, "recover_claim",
                            lambda **ids: real(**ids, read_unit=lambda name: run.units[name]))
        run.enter = lambda name: run.proc_cgroup.write_text(f"0::/{name}\n")
        run.enter(f"{SLICE}/recovery.service")

    return stop


def _unsettled(run):
    code, (outcome,) = run.command("recover-claim", "--task", run.request.task_id, "--request",
                                   run.request.request_id, "--review", "review-1", "--result-unsettled")
    return code, outcome.get("reason", outcome["state"])


def _ends_once_and_frees_the_slot(run, unit):
    launches, receipt = len(run.launches()), _receipt(run)
    assert run.task().status is TaskStatus.RUNNING and receipt is not None
    for _ in range(2):
        run.world.tick()
        run.command("reconcile")
    assert run.task().status is TaskStatus.RUNNING, "ordinary settlement cannot accept it"
    unit(run)
    assert _recover(run) == (1, "ckr6-recovery-receipt-exists-run-reconcile"), "never by default"
    assert _unsettled(run) == (0, "claim-quarantined-result-not-settled")
    task = run.task()
    assert task.status is TaskStatus.GOVERNANCE_BLOCKED and _blocks(run) == 1
    assert task.payload["error"] == "worker-result-not-settled" and _receipt(run) == receipt
    assert _unsettled(run) == (1, "ckr6-recovery-claim-not-recoverable") and _blocks(run) == 1
    run.enter(f"{SLICE}/{UNIT}")
    run.world.tick()
    run.command("reconcile")
    assert len(run.launches()) == launches and run.git.writes == []


@pytest.mark.parametrize("event", ["head-moved", "approval-revoked"])
def test_a_result_overtaken_by_the_owner_can_be_ended(host, unit, monkeypatch, event):
    from agent_os_execution_service import coding_worker_claude_scheduler_host as worker_host

    run = host()
    real = worker_host.run_bounded_posix_process

    def meanwhile(*args, **options):
        done = real(*args, **options)
        if event == "head-moved":
            run.world.gh.head = B
        else:
            run.world.authorize(run.world.proposal(), active=False)
        return done

    monkeypatch.setattr(worker_host, "run_bounded_posix_process", meanwhile)
    _to_launch(run)
    _ends_once_and_frees_the_slot(run, unit)


def test_a_result_the_checkout_does_not_confirm_can_be_ended(host, unit):
    run = host(edit='Path("src/b.py").write_text("b = 2\\n"); Path("scratch.log").write_text("x")')
    _to_launch(run)
    _ends_once_and_frees_the_slot(run, unit)
    for path, text in (("src/b.py", "b = 1\n"),):
        (run.tree / path).write_text(text)
    (run.tree / "scratch.log").unlink()
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"


@pytest.mark.parametrize("status", ["blocked", "needs-decision"])
def test_an_interrupted_blocked_answer_can_be_ended(host, unit, status):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerStatus
    from agent_os_execution_service.coding_worker_workspace import WorkerOutputReceipts

    run = host(edit="pass", changed=())
    write = WorkerOutputReceipts.write

    def answer_then_die(self, request, result):
        write(self, request, replace(
            result, result_id="", status=CodingWorkerStatus(status),
            blocked_reason_or_none="needs-owner-input", unresolved_question_ids=("q-1",)))
        _die()

    with run.monkeypatch.context() as patch:
        patch.setattr(WorkerOutputReceipts, "write", answer_then_die)
        with pytest.raises(KeyboardInterrupt):
            _to_launch(run)
    _ends_once_and_frees_the_slot(run, unit)
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"


def test_the_unsettled_flag_needs_a_receipt_and_accepts_a_damaged_one(stranded):
    run = stranded("dispatched")
    assert _unsettled(run) == (1, "ckr6-recovery-receipt-missing")
    assert run.task().status is TaskStatus.RUNNING and _blocks(run) == 0
    slot = run.root / "worker-output" / f"worker-{run.request.request_id.rsplit(':', 1)[-1]}.json"
    slot.write_text("{")
    slot.chmod(0o600)
    assert run.recover() == (1, "ckr6-worker-output-unavailable")
    assert _unsettled(run) == (0, "claim-quarantined-result-not-settled")


@pytest.mark.parametrize("ending", ["closed-unmerged", "merged"])
def test_revoking_a_finished_assignment_frees_the_slot(host, ending):
    """Q-02: the closed PR has no gate to re-run, so withdrawal must not wait for one."""
    run = host()
    run.code_at_a()
    run.world.gh.pr_state = "closed"
    if ending == "merged":
        run.world.gh.merge_commit = MAIN
    assert run.refused(request=_later_request(run)) == "ckr6-assignment-other-active"
    run.world.authorize(run.world.proposal(), active=False)
    run.world.tick()
    assert run.reconcile()[0] == "withdrawn"
    run.world.gh.pr_state = "open"  # the later assignment's own live PR
    assert run.refused(request=_later_request(run)) != "ckr6-assignment-other-active"


def test_a_cancelled_unlaunched_task_frees_the_slot(host):
    """Q-04: the documented operator command, run exactly as documented."""
    from workflow_scheduler import cli as scheduler_cli

    run = host()
    assert run.refused(request=_later_request(run)) == "ckr6-assignment-other-active"
    run.monkeypatch.setattr(sys, "argv", [
        "workflow_scheduler.cli", "cancel-task", run.request.task_id, "--reason", "approval withdrawn",
        "--db", str(run.root / "scheduler" / "tasks.sqlite")])
    try:
        scheduler_cli.main()
    except SystemExit as done:
        assert not done.code
    assert run.task().status is TaskStatus.CANCELLED
    assert run.prepare()[1]["task_status"] == "cancelled"
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"


def test_only_the_registered_approval_can_be_prepared(host):
    """Q-05: a current owner record that ``register`` never installed cannot launch."""
    run = host(Unprepared)
    other = run.world.proposal(expires_at=_ts(T0 + timedelta(days=3)))
    run.world.tick()
    run.world.authorize(other)
    assert run.refused(proposal=other) == "ckr6-assignment-approval-not-registered"
    assert run.task() is None and not (run.root / "assignment.json").exists()


@pytest.mark.parametrize("where", ["user.slice/session-1.scope", f"user.slice/{UNIT}", f"{SLICE}/{UNIT}/nested"])
def test_reconcile_outside_its_unit_never_takes_a_claim(host, where):
    """Q-07: recovery could never prove that such a holder is gone."""
    run = host()
    run.proc_cgroup.write_text(f"0::/{where}\n")
    code, (outcome,) = run.command("reconcile")
    assert (code, outcome["reason"]) == (4, "ckr6-assignment-not-in-reconcile-unit")
    assert run.task().status is TaskStatus.DRAFT and run.launches() == []


def test_one_grant_publishes_once_even_after_a_branch_reset(settled):
    """Q-06"""
    assert settled.publish_result() == (0, "result-published")
    writes = list(settled.git.writes)
    settled.world.gh.head = A
    settled.git.head = A
    assert settled.publish_result() == (1, "ckr6-publish-grant-already-used")
    assert settled.git.writes == writes


def test_the_owner_record_binds_the_exact_output(settled):
    """Q-15"""
    service = settled.world.make_service()
    scope = installed._publication_scope(service, installed.read_assignment())
    assert service._intake.publication_is_current(replace(scope, output_sha256="0" * 64)) is False


def test_already_prepared_is_only_said_of_a_launchable_draft(host):
    """Q-13"""
    run = host()
    (run.tree / "stray").write_text("")
    assert run.refused() == "ckr6-assignment-checkout-not-clean"
    (run.tree / "stray").unlink()
    run.world.authorize(run.world.proposal(), active=False)
    assert run.refused() == "ckr6-owner-authorization-authorization-revoked"


def test_a_prepared_packet_is_never_swapped(host):
    """Q-14: ``--confirm`` names the approval, not the packet."""
    run = host()
    before = (run.root / "assignment.json").read_bytes()
    changed = {**PACKET, "implementation_packet": {"objective": "something else"}}
    assert run.refused(packet=changed) == "ckr6-assignment-packet-changed"
    assert (run.root / "assignment.json").read_bytes() == before


def test_a_busy_store_is_a_named_refusal(stranded):
    """Q-16"""
    run = stranded("dispatched")
    lock = sqlite3.connect(run.root / "scheduler" / "tasks.sqlite", isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    try:
        assert run.recover() == (1, "ckr6-host-store-unavailable")
    finally:
        lock.execute("ROLLBACK")
        lock.close()
    assert run.recover()[0] == 0


def test_a_file_that_could_not_be_read_back_is_never_written(host):
    """Q-17"""
    run = host(Unprepared)
    reason = run.refused(packet={**PACKET, "task_reference": "x" * (installed._MAX_FILE - 1000)})
    assert reason.startswith("ckr6-assignment-too-large: ") and reason.endswith("bytes, limit 262144")
    assert run.task() is None and not (run.root / "assignment.json").exists()


def test_duplicate_keys_and_linked_inputs_are_refused(host, tmp_path):
    """Q-18"""
    run = host(Unprepared)
    path = tmp_path / "worker" / "input.json"
    path.write_text('{"a": 1, "a": 2}')
    with pytest.raises(cli.ConfigError, match="^packet-invalid$"):
        cli._json_file(str(path), "packet")
    path.write_text('{"a": {"b": 1}}')
    assert cli._json_file(str(path), "packet") == {"a": {"b": 1}}
    link = tmp_path / "worker" / "link.json"
    link.symlink_to(path)
    with pytest.raises(cli.ConfigError, match="^packet-invalid$"):
        cli._json_file(str(link), "packet")
    assert run.task() is None


def test_a_stray_file_costs_no_claim(later):  # noqa: F811
    """Q-20: with lessons selected, the launch is built and refused before the claim."""
    run = later()
    (run.tree / "stray").write_text("")
    state, _head, reason = _outcome(run)
    assert state == "coding-continuation-pending"
    assert reason.startswith("ckr6-guidance-launch-refused: coding-worker-checkout-not-clean (lessons 1, ")
    assert run.task().status is TaskStatus.DRAFT and run.launches() == []
    (run.tree / "stray").unlink()
    run.world.tick()
    run.reconcile()
    assert len(run.launches()) == 1


def _outcome(run):
    _code, outcomes = run.command("reconcile")
    return outcomes[-1]["state"], outcomes[-1]["head_sha"], outcomes[-1]["reason"]


def test_prepare_refuses_the_publication_credential(host):
    """Q-21"""
    run = host(Unprepared)
    run.env = {**run.env, "AGENT_OS_CKR6_PUBLISH_TOKEN": "write"}
    assert run.refused() == "agent_os_ckr6_publish_token-not-allowed"


def test_a_masked_unit_counts_as_stopped(stranded):
    """Q-24"""
    run = stranded("dispatched")
    run.units = {name: replace(state, load_state="masked") for name, state in run.units.items()}
    assert run.recover()[0] == 0


# ------------------------------------------------------------------ Q-11: guards that had no failing test
def test_recovery_refuses_a_nested_or_unknown_own_cgroup(stranded):
    run = stranded("dispatched")
    for name in (f"{SLICE}/{UNIT}/nested", ""):
        run.enter(name)
        assert run.recover() == (1, "ckr6-recovery-needs-its-own-unit")
    assert run.task().status is TaskStatus.RUNNING


def test_recovery_only_ends_coding_worker_tasks(stranded):
    run = stranded("dispatched")
    with sqlite3.connect(run.root / "scheduler" / "tasks.sqlite") as con:
        con.execute("UPDATE tasks SET action = 'other:implement'")
    assert run.recover() == (1, "ckr6-recovery-task-mismatch")


def test_the_assignment_file_and_its_directory_are_both_synced(host, monkeypatch):
    run = host(Unprepared)
    steps, fsync, rename = [], installed.os.fsync, installed.os.replace

    def synced(fd):
        steps.append("directory" if installed.stat.S_ISDIR(installed.os.fstat(fd).st_mode) else "file")
        fsync(fd)

    def renamed(old, new):
        steps.append("rename")
        rename(old, new)

    monkeypatch.setattr(installed.os, "fsync", synced)
    monkeypatch.setattr(installed.os, "replace", renamed)
    assert run.prepare()[0] == 0
    assert steps[-3:] == ["file", "rename", "directory"]


def test_an_assignment_file_of_another_user_is_refused(host, monkeypatch):
    host()
    monkeypatch.setattr(installed.os, "geteuid", lambda: installed.os.getuid() + 1)
    with pytest.raises(installed.AssignmentRefused, match="^ckr6-assignment-untrusted$"):
        installed.read_assignment()


def test_a_replaced_approval_leaves_nothing_to_publish(settled):
    assignment_now = installed.read_assignment()
    with pytest.raises(installed.AssignmentRefused, match="^ckr6-assignment-approval-conflict$"):
        installed._publication_scope(
            settled.world.make_service(), replace(assignment_now, task_approval_id="other"))


# ------------------------------------------------------------------ the host owner's lesson reviewer
def _proven_fix(run, tmp_path, monkeypatch, *, answer=None):
    """QA proves one regression test; GitHub shows it in the change."""
    from agent_os_execution_service.ckr6_production import lesson_review
    from test_ckr6_reviewed_lesson_publication import ORDINARY_PASS, STATEMENT, TEST

    head = f"https://github.com/{REPO}/pull/{PR}/commits/{B}"
    run.qa["assessment"]["finding_candidate"] = {
        **ORDINARY_PASS, "source_reference": head,
        "evidence_refs": [head, lesson_review.regression_ref(head, TEST)]}
    owner = tmp_path / "worker" / "reviewer"
    owner.mkdir(mode=0o700, exist_ok=True)
    (owner / "credential").write_text("review-key")
    (owner / "credential").chmod(0o600)
    (owner / "reviewer.json").write_text(json.dumps({
        "schema": lesson_review.SCHEMA, "areas": ["Testing"], "credential_file": str(owner / "credential"),
        "provider": {"base_url": "https://reviewer.example", "wire": "anthropic-messages", "model": "review-model-2"}}))
    (owner / "reviewer.json").chmod(0o600)
    asked = []

    class Backend:
        def __init__(self, settings, credential):
            asked.append((settings.model, credential))

        def complete(self, prompt):
            return json.dumps(answer if answer is not None
                              else {"reusable": True, "test": TEST, **STATEMENT})

    transport = type(run.world.host._transport)
    compare = transport.read_base_comparison
    monkeypatch.setattr(transport, "read_base_comparison", lambda view, base, sha: {
        **compare(view, base, sha), **({"files": [{
            "filename": "tests/test_lease.py", "status": "added", "patch": "+def test_later_check():\n+    pass\n"}]}
            if sys._getframe(1).f_globals["__name__"] == lesson_review.__name__ else {})})
    monkeypatch.setattr("agent_os_execution_service.ckr6_production.factory.http_provider_backend", Backend)
    return owner / "reviewer.json", asked


def test_the_shipped_host_reviews_automatically_with_its_own_model(host, tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import lesson_review

    monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", True)  # it ships switched off
    run = host()
    config, asked = _proven_fix(run, tmp_path, monkeypatch)
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
    monkeypatch.setenv("ANTHROPIC_MODEL", "review-model-2")
    assert run.reconcile() == ("learning-pending", "learning-review-unavailable:reviewer-not-independent")
    assert run.staged() == {} and asked == [("review-model-2", "review-key")], "built, never asked"
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-test-1")
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    (record,) = run.staged().values()
    assert record["rule_review"]["reviewer"] == "automatic:review-model-2"
    assert record["decision"]["label"] == "new-lesson-candidate" and run.writes() == (0, 0)
    (launch,) = run.launches()
    assert "review-key" not in json.dumps(launch) and "AGENT_OS_LESSON_REVIEWER_FILE" not in launch["env"]


def _merged(run):
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    before = run.reconcile()
    run.world.gh.pr_state, run.world.gh.merge_commit = "closed", MAIN
    run.world.gh.issue_state, run.world.gh.issue_state_reason = "closed", "completed"
    return before, run.reconcile()


def test_a_host_without_a_reviewer_retires_a_proven_fix_and_admits_the_next_assignment(host, tmp_path, monkeypatch):
    run = host()
    _config, asked = _proven_fix(run, tmp_path, monkeypatch)
    monkeypatch.delenv("AGENT_OS_LESSON_REVIEWER_FILE", raising=False)
    before, after = _merged(run)
    assert before == ("awaiting-governed-merge", "learning-outcome-recorded")
    assert after[0] == "terminal-completed"
    (record,) = run.staged().values()
    assert record["rule_review"] == {"state": "held", "reason": "reviewer-not-configured"}
    assert record["outcome"]["lesson_proposal"] is None and record["decision"]["label"] == "hold"
    assert record["publication_authorized"] is False and asked == [] and run.writes() == (0, 0)
    # The next assignment starts from its own approved head, open PR and clean checkout.
    run.world.gh.pr_state, run.world.gh.merge_commit, run.world.gh.head = "open", None, A
    run.world.gh.issue_state, run.world.gh.issue_state_reason = "open", None
    (run.tree / "src/b.py").write_text("b = 1\n")
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"


def test_a_declined_review_vetoes_staging_on_the_shipped_host(host, tmp_path, monkeypatch):
    """The reviewer's no is a judgement of no reusable rule: outcome recorded, nothing staged."""
    from agent_os_execution_service.ckr6_production import lesson_review
    from test_ckr6_assignment_learning_replay import FINDING
    from test_ckr6_reviewed_lesson_publication import TEST

    run = host()
    config, _asked = _proven_fix(run, tmp_path, monkeypatch, answer={"reusable": False})
    # A candidate that would stage on its own, so the decline is what stops it.
    head = f"https://github.com/{REPO}/pull/{PR}/commits/{B}"
    run.qa["assessment"]["finding_candidate"] = {
        **FINDING, "source_reference": head,
        "evidence_refs": [head, lesson_review.regression_ref(head, TEST)]}
    monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
    before, after = _merged(run)
    assert before == ("awaiting-governed-merge", "learning-outcome-recorded")
    assert after[0] == "terminal-completed"
    (record,) = run.staged().values()
    assert record["rule_review"]["state"] == "declined"
    assert record["rule_review"]["reviewer"] == "automatic:review-model-2"
    assert record["outcome"]["lesson_proposal"] is None
    assert record["outcome"]["reason_codes"] == ["rule-review-declined"]
    assert record["decision"]["label"] == "no-lesson-warranted"
    assert record["publication_authorized"] is False and run.writes() == (0, 0)


@pytest.mark.parametrize("damage, reason", [
    (lambda path, _: path.unlink(), "reviewer-configuration-invalid"),
    (lambda path, _: path.write_text("{"), "reviewer-configuration-invalid"),
    (lambda path, patch: patch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", ""), "reviewer-configuration-invalid"),
    (lambda path, patch: patch.setenv("ANTHROPIC_MODEL", "review-model-2"), "reviewer-not-independent"),
], ids=["missing", "malformed", "empty-setting", "not-independent"])
def test_a_configured_reviewer_that_fails_still_holds_the_assignment(host, tmp_path, monkeypatch, damage, reason):
    run = host()
    config, _asked = _proven_fix(run, tmp_path, monkeypatch)
    monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
    damage(config, monkeypatch)
    waiting = ("learning-pending", f"learning-review-unavailable:{reason}")
    assert _merged(run) == (waiting, waiting) and run.staged() == {}
    assert run.refused(request=_later_request(run)) == "ckr6-assignment-other-active"


def test_the_shipped_host_asks_no_model_about_evidence_the_pull_request_made(host, tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import factory, lesson_review

    run = host()
    # As shipped: independent regression evidence is switched off, so even a
    # configured reviewer is never asked and nothing stages.
    monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", False)
    config, _asked = _proven_fix(run, tmp_path, monkeypatch)
    monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
    monkeypatch.setattr(factory.http_provider_backend, "complete", lambda *_: pytest.fail("a model was asked"))
    before, after = _merged(run)
    assert before == ("awaiting-governed-merge", "learning-outcome-recorded") and after[0] == "terminal-completed"
    (record,) = run.staged().values()
    assert record["rule_review"] == {"state": "held", "reason": "regression-evidence-not-independent"}
    assert record["outcome"]["lesson_proposal"] is None and run.writes() == (0, 0)


def test_a_person_can_still_review_on_the_shipped_host(host, tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production import lesson_review
    from test_ckr6_reviewed_lesson_publication import STATEMENT, TEST

    # Once independent evidence exists, a manual reviewer is asked like a model.
    monkeypatch.setattr(lesson_review, "INDEPENDENT_REGRESSION_EVIDENCE", True)
    run = host()
    config, asked = _proven_fix(run, tmp_path, monkeypatch)
    reviews = config.parent / "reviews"
    reviews.mkdir(mode=0o700)
    (reviews / f"pr-{PR}-{B}.json").write_text(json.dumps({"reusable": True, "test": TEST, **STATEMENT}))
    (reviews / f"pr-{PR}-{B}.json").chmod(0o600)
    config.write_text(json.dumps({"schema": "agent-os/lesson-reviewer/v1", "mode": "manual", "areas": ["Testing"],
                                  "reviews_dir": str(reviews)}))
    monkeypatch.setenv("AGENT_OS_LESSON_REVIEWER_FILE", str(config))
    assert _merged(run)[0] == ("awaiting-governed-merge", "learning-proposal-staged")
    (record,) = run.staged().values()
    assert record["rule_review"]["reviewer"] == "manual" and record["publication_authorized"] is False
    assert asked == []


# --------------------------------------------- what reconcile says about results
def _job(name, conclusion):
    return {"name": name, "conclusion": conclusion}


GREEN = (_job("Run validation plan", "success"), _job("Run aggregate validation", "success"))


def _published(host, conclusion="failure", jobs=()):
    """One published head B with this validation run, before QA answers."""
    run = host()
    run.publish_b()
    check = run.world.gh.check("agent-os-validation.yml", B, conclusion)
    run.world.gh.jobs[check["id"]] = list(jobs)
    return run, check


@pytest.mark.parametrize("jobs", [
    (_job("Run aggregate validation", "failure"), _job("Agent OS aggregate gate", "failure")),
    (*GREEN, _job("Block new production duplication", "failure"), _job("Agent OS aggregate gate", "failure")),
    (_job("Run validation plan", "failure"), _job("Run aggregate validation", "skipped")),
    (),
    # No required job ran: an advisory failure alone does not prove validation.
    (_job("pyan3 call-graph advisory", "failure"),),
    (_job("Run validation plan", "skipped"), _job("Run aggregate validation", "skipped"),
     _job("Agent OS aggregate gate", "failure")),
], ids=["tests", "duplication", "plan", "no-job-ran", "required-absent", "required-skipped"])
def test_failed_validation_is_never_reported_as_waiting_or_ready(host, jobs):
    run, check = _published(host, jobs=jobs)
    expected = ("validation-failed", f"ckr6-validation-run-failed: {check['id']}")
    assert run.reconcile() == expected, "QA has not answered; the failure is already known"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    run.world.tick()
    assert run.reconcile() == expected, "a QA pass does not turn red tests into a ready change"
    assert len(run.launches()) == 1, "a repair needs its own approval"


@pytest.mark.parametrize("jobs", [
    (*GREEN, _job("Agent OS aggregate gate", "failure")),
    (*GREEN, _job("pyan3 call-graph advisory", "failure")),
], ids=["gate-only", "advisory-only"])
def test_a_failure_that_is_not_validation_changes_nothing(host, jobs):
    run, _ = _published(host, jobs=jobs)
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    run.world.tick()
    assert run.reconcile()[0] == "awaiting-governed-merge"


def test_unfinished_validation_is_not_reported_as_ready(host):
    run = host()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending", "the new head's status is published first"
    check = run.world.gh.check("agent-os-validation.yml", B, "failure")
    check.update(status="in_progress", conclusion=None)
    run.world.tick()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    run.world.tick()
    assert run.reconcile() == ("validation-pending", None)
    check.update(status="completed", conclusion="success")
    run.world.tick()
    assert run.reconcile()[0] == "awaiting-governed-merge"





def _retained_qa_run(run):
    """One technical-CI fixture, never a signed QA verdict."""
    from agent_os_execution_service.ckr6_production import autonomous_service as lifecycle

    qa = run.world.gh.check(lifecycle.TECHNICAL_QA_WORKFLOW_FILE, B, "success")
    run.world.gh.jobs[qa["id"]] = [
        {"name": name, "status": "completed", "conclusion": "success",
         "run_attempt": qa["run_attempt"]}
        for name in lifecycle._TECHNICAL_QA_JOBS
    ]
    return qa


@pytest.mark.parametrize("evidence,expected_state,reason", [
    ("missing", "technical-qa-pending", "ckr6-qa-run-missing"),
    ("running", "technical-qa-pending", "ckr6-qa-run-pending"),
    ("failure", "technical-qa-failed", "ckr6-qa-run-failed"),
    ("skipped-job", "technical-qa-pending", "ckr6-qa-jobs-unverified"),
    ("stale-attempt", "technical-qa-pending", "ckr6-qa-jobs-unverified"),
    ("missing-attempt", "technical-qa-pending", "ckr6-qa-run-unverified"),
    ("wrong-run", "technical-qa-pending", "ckr6-qa-run-missing"),
])
def test_retained_exact_head_ci_is_actually_consumed_before_merge_handoff(
        host, monkeypatch, evidence, expected_state, reason):
    run = host()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    qa = _retained_qa_run(run)
    qa_file = "agent-os-ckr6-mutation-gate.yml"
    if evidence == "missing":
        run.world.gh.checks.pop((qa_file, B))
        original = run.world.gh.workflow_runs
        monkeypatch.setattr(run.world.gh, "workflow_runs", lambda file, query: (
            [] if file == qa_file else original(file, query)
        ))
    elif evidence == "running":
        qa.update(status="in_progress", conclusion=None)
    elif evidence == "failure":
        qa["conclusion"] = "failure"
    elif evidence == "skipped-job":
        run.world.gh.jobs[qa["id"]][0]["conclusion"] = "skipped"
    elif evidence == "stale-attempt":
        qa["run_attempt"] += 1
    elif evidence == "missing-attempt":
        qa.pop("run_attempt")
    elif evidence == "wrong-run":
        qa["path"] = ".github/workflows/unrelated.yml"
    run.world.tick()
    result = run.reconcile()
    assert result[0] == expected_state and result[1].startswith(reason), result
    assert len(run.launches()) == 1  # technical CI never authorizes a retry
    assert run.writes() == (0, 0)  # no Notion publication or activation


def test_retained_exact_head_ci_pass_releases_only_after_signed_qa(host):
    run = host()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    # Technical CI cannot mint a signed verdict.
    _retained_qa_run(run)
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    run.world.tick()
    assert run.reconcile()[0] == "awaiting-governed-merge"


def test_the_required_validation_jobs_are_the_ones_the_gate_needs():
    """A renamed or added job would otherwise be read as advisory."""
    import yaml

    from agent_os_execution_service.ckr6_production import autonomous_service as lifecycle

    root = Path(__file__).resolve().parents[3]
    jobs = yaml.safe_load((root / ".github/workflows/agent-os-validation.yml").read_text())["jobs"]
    gate = jobs["aggregate-gate"]
    assert gate["name"] == "Agent OS aggregate gate"
    # The aggregate job is renamed only on a scheduled run, which no pull request has.
    names = {jobs[need]["name"] for need in gate["needs"] if need != "validate"}
    assert "'Run aggregate validation'" in jobs["validate"]["name"]
    assert names | {"Run aggregate validation"} == lifecycle._REQUIRED_VALIDATION_JOBS


def test_a_blocked_worker_says_why(host, monkeypatch):
    """Later ticks only know the task is blocked, so the launching one must say why."""
    blocked = base.WORKER.replace("status=CodingWorkerStatus.COMPLETED", "status=CodingWorkerStatus.BLOCKED")
    blocked = blocked.replace("blocked_reason_or_none=None", "blocked_reason_or_none='needs-context-file'")
    monkeypatch.setattr(production_support, "WORKER", blocked)
    run = host(edit="pass", changed=())
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    run.world.tick()
    assert run.reconcile() == ("coding-continuation-pending",
                               "ckr6-coding-worker-blocked: needs-context-file")
    assert run.task().status is TaskStatus.GOVERNANCE_BLOCKED

    # The same approval carries a fresh request once the cause is fixed.
    Path(run.binary).write_text(Path(run.binary).read_text()
                                .replace("status=CodingWorkerStatus.BLOCKED", "status=CodingWorkerStatus.COMPLETED")
                                .replace("blocked_reason_or_none='needs-context-file'", "blocked_reason_or_none=None")
                                .replace("    pass\n", "    " + base.EDIT + "\n")
                                .replace("files_changed=()", "files_changed=('src/b.py',)"))
    run.log.write_text("")
    assert run.prepare(request=_later_request(run))[1]["state"] == "prepared"
    run.request = replace(run.request, request_id="", task_id="stage-b-2")
    run.world.tick()
    run.reconcile()
    assert run.task().status is TaskStatus.COMPLETED and len(run.launches()) == 1
