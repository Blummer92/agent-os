"""One task from code, through a red Validation run and one confirmed repair, to a green PR.

Every command is the shipped one. Simulated: GitHub and its Actions runs, the
CKR6 producer, Notion, the Git database, systemd, the sandbox launcher and the
coding model (a script stands in for the CLI).
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production.factory import build_production_ckr6_service
from agent_os_execution_service.ckr_guidance_delivery import LAUNCH_BOUND, NO_APPLICABLE_LESSON
from agent_os_execution_service.coding_worker_workspace import GitWorkspace
import pytest

import test_ckr6_production_connection as base
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from ckr6_github_api_sim import GitHubApiSim, SimHttpClient
from ckr_v2_fixtures import FakeClock, PagedNotion, lesson, notion_adapter, write_config
from test_ckr6_installed_assignment import (  # noqa: F401
    ISSUE, PR, B, Installed, _job, assignment, host, protected, repo, world,
)
from test_ckr6_autonomous_e2e import FILES, PARENT

C = "9" * 40  # the repaired head; the world's own "c" commit is out of scope
D = "8" * 40  # the head after a second repair
# head -> (its tree, its parent)
COMMITS = {B: ("2" * 40, base.A), C: ("3" * 40, B), D: ("4" * 40, C)}


class RepairGit(base.GitObjects):
    """The same fake Git database, one publication further."""

    def get_commit(self, repository, sha):
        if sha in COMMITS:
            tree, parent = COMMITS[sha]
            return base.GitCommitSnapshot(sha, tree, (parent,))
        return super().get_commit(repository, sha)

    def create_tree(self, repository, *, base_tree_sha, entries):
        published = {tree: head for head, (tree, _) in COMMITS.items()}
        if base_tree_sha not in published:
            return super().create_tree(repository, base_tree_sha=base_tree_sha, entries=entries)
        self.writes.append("tree")
        self.entries = tuple(entries)
        return next(tree for tree, parent in COMMITS.values() if parent == published[base_tree_sha])

    def create_commit(self, repository, *, tree_sha, parent_sha, message):
        super().create_commit(repository, tree_sha=tree_sha, parent_sha=parent_sha, message=message)
        return next(head for head, (_, parent) in COMMITS.items() if parent == parent_sha)


class OneGitHub:
    """One GitHub, as in production: the CKR6 request comments are answered by
    the producer double, every other read by the world's repository double."""

    def __init__(self, repository, producer):
        self.repository, self.producer = repository, SimHttpClient(producer)

    def request(self, method, url, *, headers, body=None):
        if re.search(rf"/user$|/issues/(comments/\d+|{ISSUE}/comments|{ISSUE})($|\?)", url):
            return self.producer.request(method, url, headers=headers, body=body)
        return self.repository.request(
            method, url, headers={**headers, "Authorization": "Bearer read-token"}, body=body)


def _serve_producer_actions(producer, transport):
    """The producer's own run, jobs and artifacts; every other run stays the repository's."""
    jobs, runs, artifact = (
        transport.list_run_jobs, transport.list_workflow_runs, transport.download_run_artifact)
    producer.install_actions_reads(transport)
    producer_jobs, producer_runs, producer_artifact = (
        transport.list_run_jobs, transport.list_workflow_runs, transport.download_run_artifact)
    ours = lambda run: int(run) in producer.producer_job_results
    transport.list_run_jobs = lambda run, **kw: (producer_jobs if ours(run) else jobs)(run, **kw)
    transport.list_workflow_runs = lambda workflow, params: (
        producer_runs if workflow == "agent-os-ckr6.yml" else runs)(workflow, params)
    transport.download_run_artifact = lambda run, **kw: (
        producer_artifact if ours(run) else artifact)(run, **kw)


class Repairing(Installed):
    lesson_rows: list = []
    allowed_launches = 2

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.git.__class__ = RepairGit
        self.first_request = self.request

    def owner_grants(self, **kwargs):
        # The fake Git database compares the grant ref the owner created.
        self.git.grant_oid = self.record()[1]["grant_sha"]
        super().owner_grants(**kwargs)

    def finish(self):
        assert len(self.launches()) <= self.allowed_launches, "no launch without its own approval"

    def _learning(self):
        """One configuration for coding and repair, in enforce mode as repair needs."""
        clock = FakeClock()
        pager = PagedNotion(list(self.lesson_rows))
        self.producer = GitHubApiSim(clock, notion=pager, issues=(ISSUE,))
        (self.tmp_path / "repair-ckr6").mkdir(mode=0o700, exist_ok=True)
        env = write_config(self.tmp_path / "repair-ckr6", provider_base="https://127.0.0.1:9/")
        service = build_production_ckr6_service(
            env, github_http=OneGitHub(self.world.gh, self.producer),
            notion_adapter=notion_adapter(pager), clock=clock, sleep=clock.sleep,
            monotonic=lambda: clock().timestamp(), wait=clock.sleep)
        _serve_producer_actions(self.producer, service.transport)
        return service

    # ---------------------------------------------------------- operator steps
    def red_validation(self, head):
        check = self.world.gh.check("agent-os-validation.yml", head, "failure")
        self.world.gh.jobs[check["id"]] = [
            _job("Run aggregate validation", "failure"), _job("Agent OS aggregate gate", "failure")]
        return str(check["id"])

    def checkout_published_head(self, head=B):
        """What `git fetch && git checkout` of the pushed head leaves behind."""
        tree, gitdir = self.root / "workspaces" / "current", self.root / "workspace-git" / "current"

        def git(*args):
            return subprocess.run(
                ["git", "--git-dir", str(gitdir), "--work-tree", str(tree), "-c", "user.name=t",
                 "-c", "user.email=t@example.invalid", *args],
                cwd=tree, check=True, capture_output=True, text=True).stdout.strip()

        git("commit", "-qam", "published")
        published = git("rev-parse", "HEAD")
        run_git = GitWorkspace._git
        self.monkeypatch.setattr(GitWorkspace, "_git", lambda view, *args: (
            lambda out: head.encode() if args[0] == "rev-parse" and out.decode().strip() == published
            else out)(run_git(view, *(published if a == head else a for a in args))))

    def repair_edit(self, old="b = 2", new="b = 3"):
        script = Path(self.binary)
        script.write_text(script.read_text().replace(old, new))

    def prepare_repair(self, run_id, *flags):
        code, (outcome,) = self.command(
            "prepare-repair", "--run-id", run_id, *flags, AGENT_OS_CKR6_CONTINUATION="")
        return code, outcome

    def use_repair_request(self):
        self.request = self.installed_assignment().worker_request

    def installed_assignment(self):
        from agent_os_execution_service.ckr6_production import installed_assignment

        return installed_assignment.read_assignment()


# A criterion the shipped selector matches to this lesson's learning type.
CRITERION = "Testing"
MATCHING = lesson()


@pytest.mark.parametrize("lesson_rows", [[], [MATCHING]], ids=["no-applicable-lesson", "lesson-applies"])
def test_a_red_run_is_repaired_once_under_one_confirmation(host, world, monkeypatch, lesson_rows):
    monkeypatch.setitem(PARENT, C, B)
    monkeypatch.setitem(FILES, C, ["src/b.py"])
    if lesson_rows:  # the owner-approved criteria are what CKR6 selects lessons by
        body = f"## Acceptance criteria\n- [ ] {CRITERION}\n"
        world.gh.issue_body = body
        propose = world.proposal
        monkeypatch.setattr(world, "proposal", lambda **changes: propose(
            **{"issue_digest": issue_body_digest(body), **changes}))
    run = host(Repairing)
    run.lesson_rows = lesson_rows
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    failed_run = run.red_validation(B)
    run.world.tick()
    assert run.reconcile() == ("validation-failed", f"ckr6-validation-run-failed: {failed_run}")
    assert len(run.launches()) == 1, "nothing is repaired without the owner"

    run.checkout_published_head()
    code, offered = run.prepare_repair(failed_run)
    assert (code, offered["state"]) == (0, "repair-awaiting-confirmation"), offered
    assert offered["failed_head_sha"] == B and offered["execution_authorized"] is False
    assert run.installed_assignment().worker_request == run.first_request, "nothing written yet"
    assert run.prepare_repair(failed_run, "--confirm", "ckr6-repair-approval:no")[1]["reason"] == (
        "ckr6-repair-confirmation-mismatch")

    code, prepared = run.prepare_repair(failed_run, "--confirm", offered["repair_approval_id"])
    assert (code, prepared["state"]) == (0, "repair-prepared"), prepared
    run.use_repair_request()
    run.repair_edit()
    run.world.tick()
    state = run.reconcile()
    assert state == ("ci-repair-output-awaiting-publication", None), state
    assert len(run.launches()) == 2
    launch = run.launches()[1]
    assert "verified_ci_failure" in launch["prompt"]
    # A selected lesson travels with the edit lock the worker must clear.
    assert ("--settings" in launch["argv"]) is bool(lesson_rows)
    assert ("found no applicable lesson" in launch["prompt"]) is not bool(lesson_rows)
    delivered = run.task().payload["result"]["guidance_delivery"]["classification"]
    assert delivered == (LAUNCH_BOUND if lesson_rows else NO_APPLICABLE_LESSON)

    run.world.tick()
    run.reconcile()
    assert len(run.launches()) == 2, "one confirmation is one repair"

    run.owner_grants()
    assert run.publish_result() == (0, "result-published")
    assert run.world.gh.head == C
    assert (run.root / "workspaces" / "current" / "src" / "b.py").read_text() == "b = 3\n"

    # The published repair is a new head: verified again, then green, then QA.
    run.world.tick()
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    check = run.world.gh.check("agent-os-validation.yml", C, "success")
    run.world.gh.jobs[check["id"]] = [_job("Run aggregate validation", "success")]
    run.observe_qa_at(C)
    run.world.tick()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa(C) == (0, "qa-attested")
    run.world.tick()
    assert run.reconcile() == ("awaiting-governed-merge", "learning-outcome-recorded")
    assert run.world.gh.pr_state == "open", "merging stays with the owner"
    assert len(run.launches()) == 2


def test_a_repair_is_offered_only_for_the_current_failure_at_a_clean_failed_head(host, monkeypatch):
    run = host(Repairing)
    run.publish_b()
    run.reconcile()
    failed_run = run.red_validation(B)
    run.world.tick()
    run.reconcile()

    def refused(run_id, *flags, **env):
        code, outcome = run.command("prepare-repair", "--run-id", run_id, *flags,
                                    AGENT_OS_CKR6_CONTINUATION="", **env)
        assert code != 0, outcome
        return outcome[0]["reason"]

    assert refused(failed_run) == "ckr6-repair-checkout-not-at-failed-head"
    run.checkout_published_head()
    assert refused("1") == "ckr6-repair-run-not-current"
    assert refused(failed_run, AGENT_OS_CKR6_PUBLISH_TOKEN="t") == "agent_os_ckr6_publish_token-not-allowed"
    offered = run.prepare_repair(failed_run)[1]
    assert offered["state"] == "repair-awaiting-confirmation", offered

    # A rerun is a new attempt: the confirmation for the earlier one does not cover it.
    run.world.gh.check("agent-os-validation.yml", B)["run_attempt"] = 2
    assert refused(failed_run, "--confirm", offered["repair_approval_id"]) == (
        "ckr6-repair-confirmation-mismatch")
    again = run.prepare_repair(failed_run)[1]
    assert again["failed_attempt"] == f"ci-{failed_run}-attempt-2"
    assert again["repair_approval_id"] != offered["repair_approval_id"]
    assert run.installed_assignment().worker_request == run.first_request
    assert len(run.launches()) == 1


def test_a_second_red_run_needs_and_gets_its_own_confirmation(host, monkeypatch):
    for head, (_, parent) in ((C, COMMITS[C]), (D, COMMITS[D])):
        monkeypatch.setitem(PARENT, head, parent)
        monkeypatch.setitem(FILES, head, ["src/b.py"])
    run = host(Repairing)
    run.allowed_launches = 3
    run.publish_b()
    run.reconcile()

    def repair(failed_head, run_id):
        run.checkout_published_head(failed_head)
        offered = run.prepare_repair(run_id)[1]
        assert offered["state"] == "repair-awaiting-confirmation", offered
        assert offered["failed_head_sha"] == failed_head
        code, prepared = run.prepare_repair(run_id, "--confirm", offered["repair_approval_id"])
        assert (code, prepared["state"]) == (0, "repair-prepared"), prepared
        run.use_repair_request()
        run.world.tick()
        assert run.reconcile() == ("ci-repair-output-awaiting-publication", None)
        run.owner_grants()
        assert run.publish_result() == (0, "result-published")
        return offered["repair_approval_id"]

    first_run = run.red_validation(B)
    run.world.tick()
    run.reconcile()
    run.repair_edit()
    first = repair(B, first_run)

    run.world.tick()
    assert run.reconcile()[0] == "producer-dispatched"
    run.world.run_producer()
    second_run = run.red_validation(C)
    run.world.tick()
    assert run.reconcile() == ("validation-failed", f"ckr6-validation-run-failed: {second_run}")
    assert len(run.launches()) == 2, "the first confirmation does not cover a later failure"

    run.repair_edit("b = 3", "b = 4")
    assert repair(C, second_run) != first
    assert run.world.gh.head == D
    assert len(run.launches()) == 3
    assert (run.root / "workspaces" / "current" / "src" / "b.py").read_text() == "b = 4\n"


def test_duplication_failure_is_repairable_and_a_crashed_confirm_resumes(host, monkeypatch):
    monkeypatch.setitem(PARENT, C, B)
    monkeypatch.setitem(FILES, C, ["src/b.py"])
    run = host(Repairing)
    run.publish_b()
    run.reconcile()
    # Only the duplication job failed: reconcile names it validation-failed,
    # so prepare-repair must be able to register the same failure.
    check = run.world.gh.check("agent-os-validation.yml", B, "failure")
    run.world.gh.jobs[check["id"]] = [
        _job("Run validation plan", "success"),
        _job("Run aggregate validation", "success"),
        _job("Block new production duplication", "failure"),
        _job("Agent OS aggregate gate", "failure")]
    failed_run = str(check["id"])
    run.world.tick()
    assert run.reconcile() == ("validation-failed", f"ckr6-validation-run-failed: {failed_run}")
    run.checkout_published_head()
    offered = run.prepare_repair(failed_run)[1]
    assert offered["state"] == "repair-awaiting-confirmation", offered
    assert "Block new production duplication" in offered["failure"]

    # A confirm that crashes after registering the repair task but before
    # writing the assignment is finished by confirming again, not wedged.
    before = (run.root / "assignment.json").read_bytes()
    code, prepared = run.prepare_repair(failed_run, "--confirm", offered["repair_approval_id"])
    assert (code, prepared["state"]) == (0, "repair-prepared"), prepared
    (run.root / "assignment.json").write_bytes(before)
    code, resumed = run.prepare_repair(failed_run, "--confirm", offered["repair_approval_id"])
    assert (code, resumed["state"]) == (0, "repair-prepared"), resumed
    assert run.installed_assignment().worker_request.task_id == offered["task_id"]

    # Once that repair has run and failed, the same confirmation is consumed:
    # the offer must refuse instead of promising what confirm refuses.
    import sqlite3
    with sqlite3.connect(run.root / "scheduler" / "tasks.sqlite") as db:
        db.execute("UPDATE tasks SET status='failed' WHERE id=?", (offered["task_id"],))
    code, outcome = run.prepare_repair(failed_run)
    assert code != 0 and outcome["reason"] == "ckr6-repair-already-used", outcome


def test_trusted_reconcile_stages_current_red_ci_repair_without_another_owner_selector(
        host, monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation

    run = host(Repairing)
    run.publish_b()
    run.reconcile()
    original_approval = run.installed_assignment().task_approval_id
    failed_run = run.red_validation(B)
    run.checkout_published_head()
    run.world.tick()
    code, (outcome,) = run.command(
        "reconcile", AGENT_OS_CKR6_AUTO_REPAIR="enabled")
    assert code == 0, outcome
    assert outcome["state"] == "auto-repair-prepared", outcome
    assert outcome["failed_attempt"] == f"ci-{failed_run}-attempt-1"
    prepared = run.installed_assignment()
    assert prepared.worker_request.operation is CodingWorkerOperation.REPAIR
    assert prepared.worker_request.normalized_failure_evidence_id_or_none == outcome["failed_attempt"]
    assert prepared.task_approval_id == original_approval
    assert len(run.launches()) == 1  # provisioning never runs the worker
    assert run.world.gh.head == B
    run.use_repair_request()
    run.repair_edit()
    run.world.tick()
    assert run.reconcile() == ("ci-repair-output-awaiting-publication", None)
    assert len(run.launches()) == 2  # next protected cycle actually repaired


def test_trusted_reconcile_never_auto_retries_without_opt_in(host):
    run = host(Repairing)
    run.publish_b()
    run.reconcile()
    failed_run = run.red_validation(B)
    run.checkout_published_head()
    run.world.tick()
    code, (outcome,) = run.command("reconcile")
    assert code == 0 and outcome["state"] == "validation-failed"
    assert run.installed_assignment().worker_request == run.first_request
    assert len(run.launches()) == 1


def test_automatic_repair_refuses_dirty_or_unsynchronized_checkout_without_a_new_claim(host):
    run = host(Repairing)
    run.publish_b()
    run.reconcile()
    run.red_validation(B)
    run.world.tick()
    code, (outcome,) = run.command("reconcile", AGENT_OS_CKR6_AUTO_REPAIR="enabled")
    assert code == 1 and outcome["state"] == "auto-repair-pending", outcome
    assert outcome["reason"] == "ckr6-repair-checkout-not-at-failed-head"
    assert run.installed_assignment().worker_request == run.first_request
    assert len(run.launches()) == 1


def test_invalid_automatic_repair_configuration_is_rejected_before_reconcile(host):
    run = host(Repairing)
    code, (outcome,) = run.command("reconcile", AGENT_OS_CKR6_AUTO_REPAIR="maybe")
    assert code != 0 and outcome["reason"] == "ckr6-auto-repair-mode-invalid"
    assert len(run.launches()) == 0
