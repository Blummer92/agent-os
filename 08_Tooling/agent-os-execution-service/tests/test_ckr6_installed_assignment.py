"""The shipped host composition, provisioned and driven only by the installed commands.

This reuses the production-connection world, but nothing here is a test binding:
the owner's module only imports ``installed_assignment``, the task comes from
``prepare-assignment``, and the grant is a real owner record plus a grant ref.

Simulated as there: GitHub, Notion, the ``claude`` executable, the systemd
readback and the holder's cgroup. This is not evidence about a deployed host.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import io
import json
import sqlite3
import sys

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import installed_assignment as installed
from agent_os_execution_service.ckr6_production.task_approval import approval_payload, task_approval_identity
from agent_os_execution_service.ckr_guidance_delivery import guidance_identity_sha256
from workflow_scheduler.models import ApprovalDecision, TaskStatus
from workflow_scheduler.repository import SQLiteRepository

import test_ckr6_production_connection as base
import test_ckr6_trusted_host as trusted
from ckr_v2_fixtures import selected_reader
from test_ckr6_assignment_learning_replay import ASSIGNMENT, LESSON, assignment  # noqa: F401
from test_ckr6_autonomous_e2e import A, B, ISSUE, MAIN, OWNER, PR, REPO, _terminal_lines, world  # noqa: F401
from test_ckr6_production_connection import (  # noqa: F401
    Connected, GitHubWithQA, _delivery, _expected, connected, later,
)
from test_ckr6_production_connection import protected, repo  # noqa: F401

PACKET = {"implementation_packet": {"objective": "bounded implementation"},
          "packet_source_fingerprint": "1" * 64, "source_identity_fingerprint": "2" * 64,
          "task_reference": "Implement the owner-approved stage", "worker_version": "2.1.233"}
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
        for name, value in {**self.env, "ANTHROPIC_API_KEY": "model-key"}.items():
            monkeypatch.setenv(name, value)
        module = tmp_path / "worker" / "bindings" / "ckr6_host_bindings.py"
        module.write_text(
            "from agent_os_execution_service.ckr6_production.installed_assignment import (\n"
            "    load_autonomous_continuation, load_result_publication)\n")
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
    assert set(launch["env"]) - {"LC_CTYPE"} == {"ANTHROPIC_API_KEY"}, "only what the sandbox passes on"
    assert run.publish_result() == (1, "ckr6-publish-owner-grant-missing")
    run.owner_grants()
    assert run.git.writes == []
    assert run.publish_result() == (0, "result-published")
    assert run.publish_result() == (0, "result-already-published")
    run.reach_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The signed outcome reaches the governed intake, which stages and never publishes.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    (record,) = run.staged().values()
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
    monkeypatch.setattr(base, "Connected", Installed)


def test_an_edited_lesson_never_reaches_the_worker(later):  # noqa: F811
    run = later()
    run.page["last_edited_time"] = "2027-01-01T00:00:00.000Z"
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []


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
                   {"implementation_packet": {"objective": "x" * 70000}}):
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
        from workflow_scheduler.repository import sqlite_repository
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
    assert run.prepare()[1]["state"] == "already-prepared"  # the same request stays ended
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
