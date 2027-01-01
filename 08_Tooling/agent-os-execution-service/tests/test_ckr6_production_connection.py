"""The installed commands drive one assignment from owner approval to a dormant lesson.

This extends the assignment replay: the same world, trusted host, journal,
publisher and Notion writer, but coding, result publication, independent QA and
completion now run through the production connection instead of test callbacks.

Real here: the ``reconcile``, ``publish-result`` and ``qa-sweep`` commands, the
owner-installed bindings loader, a separate worker process, a real Git checkout,
the worker receipt, the scoped publisher, content attribution, the signed QA
store and its live reader.

Simulated: GitHub (REST and Git objects), the ``claude`` executable (a script
that edits one file), Notion, and the owner's grant. This is not evidence about
a deployed host.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import zipfile

import pytest

from agent_os_execution_service import ckr6_actions_protected_host as protected_host
from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import continuation
from agent_os_execution_service.ckr6_production.continuation import (
    AssignmentConnection, ConnectionInvalid, ResultPublication, git_objects,
)
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_production.observability import AuditLog
from agent_os_execution_service.ckr6_production.qa_producer import (
    ASSESSMENT_ARTIFACT_MEMBER, ASSESSMENT_ARTIFACT_NAME,
)
from agent_os_execution_service.coding_worker_workspace import GitWorkspace
from scripts.agent_os_github_git_objects.models import (
    GitBlobSnapshot, GitChangedFile, GitCommitSnapshot, GitCompareSnapshot, GitRefSnapshot,
    GitTreeSnapshot, MutationState,
)
from scripts.agent_os_github_git_objects.transport import GitObjectTransportError, git_blob_sha
from workflow_scheduler.models import TaskStatus
from workflow_scheduler.repository import SQLiteRepository

import test_ckr6_assignment_learning_replay as replay
import test_ckr6_qa_producer as qa
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr_guidance_delivery import LAUNCH_BOUND, guidance_identity_sha256
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from ckr_v2_fixtures import PagedNotion, read_route, selected_reader
from test_ckr6_assignment_learning_replay import ASSIGNMENT, assignment  # noqa: F401
from test_ckr6_autonomous_e2e import (  # noqa: F401
    A, B, BASE, C, ISSUE, MAIN, PR, REPO, FakeGitHub, _protected_coding_fixture, _terminal_lines,
    make_world, registered, world,
)
from test_coding_worker_workspace import checkout
from tests.agent_os_notion_lessons_write.test_auto_publish_boundaries import repo  # noqa: F401
from tests.agent_os_notion_lessons_write.test_protected_publisher_repair import protected  # noqa: F401

# A separate process, as in production. It edits the checkout and reports, and
# like the real bounded worker it has no Git access and knows no commit.
WORKER = '''#!{python}
import json, os, sys
from pathlib import Path
sys.path[:0] = {path!r}
from agent_os_execution_service.coding_worker_contract import CodingWorkerRequest, CodingWorkerResult, CodingWorkerStatus
from claude_cli_double import lesson_cli
def find(value):
    if isinstance(value, dict):
        if "coding_worker_request" in value: return value["coding_worker_request"]
        value = list(value.values())
    for item in value if isinstance(value, list) else ():
        hit = find(item)
        if hit: return hit
prompt = sys.stdin.read()
packet = find(json.JSONDecoder().raw_decode(prompt.partition("implementation_packet=")[2])[0])
r = CodingWorkerRequest.from_dict(packet)
with open({log!r}, "a") as log: log.write(json.dumps({{"env": sorted(os.environ), "prompt": prompt, "argv": sys.argv}}) + "\\n")
cli = lesson_cli(sys.argv)
if cli: cli.assess({decision!r})
if cli is None or cli.tool("Edit", file_path="src/b.py")[0]:
    {edit}
result = CodingWorkerResult(schema_version=r.schema_version, request_id=r.request_id, task_id=r.task_id,
    repository=r.repository, base_sha=r.base_sha, workspace_identity=r.workspace_identity,
    status=CodingWorkerStatus.COMPLETED, summary="Edited one file", files_inspected=("src/b.py",),
    files_changed={changed!r}, commands_run=(), tests_run=(), test_result_ids=(), diagnostic_ids=(),
    assumption_ids=(), unresolved_question_ids=(), scope_violation_paths=(),
    blocked_reason_or_none=None, patch_identity_or_none=None, result_sha_or_none={claimed!r})
if cli: cli.finish(json.dumps(result.to_dict()))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(result.to_dict())}}))
'''
EDIT = 'Path("src/b.py").write_text("b = 2\\n")'
OUTPUT = b"b = 2\n"


QA_ACTORS = frozenset({"qa-dispatcher-test"})


class GitHubWithQA(FakeGitHub):
    """The same provider, also serving the pinned QA workflow's run, job and artifact."""

    qa_state = None

    def request(self, method, url, *, headers, body=None):
        state = self.qa_state
        root = f"https://api.github.com/repos/{REPO}/actions"
        if state is not None and method == "GET":
            content_path = (f"https://api.github.com/repos/{REPO}/contents/"
                            ".github/workflows/agent-os-independent-qa.yml?ref=")
            if url.startswith(content_path):
                ref = url.removeprefix(content_path)
                assert ref in (MAIN, B, state["head"]), "protected source uses immutable commits"
                data = b"trusted independently reviewed workflow definition"
                if ref == B and state.get("workflow_tampered"):
                    data += b"\\npermissions: write-all\\n"
                return self._json(200, {
                    "type": "file",
                    "path": ".github/workflows/agent-os-independent-qa.yml",
                    "encoding": "base64", "size": len(data),
                    "content": base64.b64encode(data).decode(),
                })
            if url.startswith(f"https://api.github.com/repos/{REPO}/compare/{BASE}...{MAIN}"):
                # This world draws main without history; the QA provenance gate
                # only asks whether the PR base commit is contained in main.
                return self._json(200, {"status": "ahead", "base_commit": {"sha": BASE},
                                        "merge_base_commit": {"sha": BASE}, "files": []})
            if url.startswith(f"{root}/workflows/{qa.WORKFLOW}/runs"):
                rows = [deepcopy(state["run"])] if f"head_sha={state['run']['head_sha']}" in url else []
                return self._json(200, {"total_count": len(rows), "workflow_runs": rows})
            if url == f"{root}/runs/{qa.RUN}":
                return self._json(200, state["run"])
            if url.startswith(f"{root}/runs/{qa.RUN}/jobs"):
                return self._json(200, {"total_count": 1, "jobs": [state["job"]]})
            if url == f"{root}/jobs/{qa.JOB}":
                return self._json(200, state["job"])
            if url.startswith(f"{root}/runs/{qa.RUN}/artifacts"):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w") as archive:
                    archive.writestr(ASSESSMENT_ARTIFACT_MEMBER, json.dumps(state["assessment"]))
                self.artifacts[qa.RUN] = buffer.getvalue()
                return self._json(200, {"total_count": 1, "artifacts": [{
                    "id": qa.RUN, "name": ASSESSMENT_ARTIFACT_NAME, "expired": False,
                    "size_in_bytes": len(self.artifacts[qa.RUN]), "workflow_run": {"id": qa.RUN}}]})
        return super().request(method, url, headers=headers, body=body)


class GitObjects:
    """GitHub's Git database. Only the atomic two-ref comparison can move the PR head."""

    def __init__(self, gh):
        self.gh, self.writes, self.blobs, self.entries = gh, [], {}, ()
        self.grant_oid, self.parent, self.fault = "e" * 40, A, None

    def get_ref(self, repository, branch):
        assert branch == "ckr6-work"
        return GitRefSnapshot(repository, branch, self.gh.head)

    def get_commit(self, repository, sha):
        tree, parent = ("1" * 40, BASE) if sha == A else ("2" * 40, self.parent)
        return GitCommitSnapshot(sha, tree, (parent,))

    def get_blob(self, repository, sha):
        if sha not in self.blobs:
            raise GitObjectTransportError("get-blob", "not-found")
        return GitBlobSnapshot(sha, len(self.blobs[sha]), "none")

    def get_tree(self, repository, sha, *, recursive=False):
        return GitTreeSnapshot(sha, self.entries, False)

    def compare(self, repository, *, base_sha, head_sha):
        return GitCompareSnapshot("ahead", 1, 0, 1, tuple(
            GitChangedFile(e.path, "modified", e.sha) for e in self.entries), 1, 1)

    def create_blob(self, repository, data):
        self.writes.append("blob")
        self.blobs[git_blob_sha(data)] = data
        return git_blob_sha(data)

    def create_tree(self, repository, *, base_tree_sha, entries):
        assert base_tree_sha == "1" * 40 and all(e.sha in self.blobs for e in entries)
        self.writes.append("tree")
        self.entries = tuple(entries)
        return "2" * 40

    def create_commit(self, repository, *, tree_sha, parent_sha, message):
        self.writes.append("commit")
        self.parent = parent_sha
        return B

    def update_ref(self, *_args, **_kwargs):
        raise AssertionError("only the atomic grant comparison may move the branch")

    def update_ref_cas(self, repository, *, branch, commit_sha, expected_old_sha, guard_branch,
                       expected_guard_sha, force=False):
        if callable(self.fault):
            self.fault()
        if expected_old_sha != self.gh.head or expected_guard_sha != self.grant_oid:
            raise GitObjectTransportError("update-ref-cas", "authorization-ref-changed",
                                          mutation_state=MutationState.FAILED_BEFORE_SIDE_EFFECT)
        self.writes.append("ref")
        self.gh.head = commit_sha
        if self.fault == "lost-response":
            raise GitObjectTransportError("update-ref-cas", "transport-failure",
                                          mutation_state=MutationState.UNCERTAIN)
        return GitRefSnapshot(repository, branch, commit_sha)


class Connected(replay.Assignment):
    """One assignment installed the way an owner would, driven only by the commands."""

    def __init__(self, world, tmp_path, provider, *, monkeypatch, finding=replay.FINDING, verdict="pass",
                 existing=([], True), edit=EDIT, changed=("src/b.py",), claimed=None,
                 lessons=(), decision="relevant"):
        self.world, self.tmp_path, self.provider = world, tmp_path, provider
        self.lessons = list(lessons)
        self.existing, self.finding, self.monkeypatch = existing, finding, monkeypatch
        self.qa = qa.world(verdict)
        self.observe_qa_at(B)
        self.qa["run"]["event"] = "workflow_dispatch"
        self.qa["run"]["head_branch"] = "ckr6-work"
        world.gh.__class__ = GitHubWithQA
        self.git = GitObjects(world.gh)
        self.granted = True

        place = tmp_path / "worker"
        self.tree, gitdir, self.base, self.head = checkout(place / "checkout")
        binary = place / "bin" / "claude"
        binary.parent.mkdir()
        self.log = place / "launches.jsonl"
        self.log.write_text("")
        binary.write_text(WORKER.format(python=sys.executable, path=[p for p in sys.path if p],
                                        log=str(self.log), edit=edit.replace("\n", "\n    "), changed=changed,
                                        claimed=claimed, decision=decision))
        binary.chmod(0o755)
        self.binary, self.gitdir = str(binary), gitdir
        (place / "receipts").mkdir(mode=0o700)
        (tmp_path / "audit").mkdir(mode=0o700)
        self.audit_path = tmp_path / "audit" / "terminal.jsonl"
        # The simulated provider names its commits a..., b...; the checkout is real Git.
        fake, real = {BASE: self.base, A: self.head}, {self.base: BASE, self.head: A}
        run_git = GitWorkspace._git
        monkeypatch.setattr(GitWorkspace, "_git", lambda view, *args: (
            lambda out: real.get(out.decode().strip(), out.decode()).encode()
            if args[0] == "rev-parse" else out)(run_git(view, *(fake.get(a, a) for a in args))))

        registered(world)
        repository, self.request, self.claim = _protected_coding_fixture(world, tmp_path, head_sha=A)
        repository.close()
        self.env = {**qa._env(tmp_path), "AGENT_OS_CKR6_STATE_DIR": str(world.state),
                    "AGENT_OS_CKR6_CONTINUATION": "enabled"}
        self._install()
        assert self.command("qa-bootstrap")[0] == 0

    def finish(self):
        assert len(self.launches()) <= 1, "the worker ran more than once"

    def launches(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    # ------------------------------------------------- the owner's installed module
    def connection(self, **changes):
        workspace = GitWorkspace(work_tree=str(self.tree), git_dir=str(self.gitdir), repository=REPO,
                                 workspace_identity=self.request.workspace_identity,
                                 base_sha=BASE, head_sha=A)
        return AssignmentConnection(**{**dict(
            scheduler_repository=SQLiteRepository(str(self.tmp_path / "scheduler" / "tasks.sqlite")),
            scheduler_claim=self.claim, worker_request=self.request,
            task_metadata=TrustedTaskMetadata(
                task_id=self.claim["task_id"], repository=REPO, linked_issue_numbers=(ISSUE,),
                task_reference="Implement the owner-approved stage"),
            lesson_reader=selected_reader(self.lessons), workspace=workspace,
            output_journal=FileTaskRequestJournal(str(self.tmp_path / "worker" / "receipts"),
                                                  task_id="coding-worker-output"),
            worker_environment={"PATH": "/usr/bin:/bin",  # only a lesson launch needs a pinned model
                                **({"ANTHROPIC_MODEL": "claude-test-1"} if self.lessons else {})},
            implementation_packet={"objective": "bounded implementation"},
            packet_source_fingerprint="1" * 64, source_identity_fingerprint="2" * 64,
            executable_path=self.binary, observed_version="2.1.358", authenticated=True), **changes})

    def load_autonomous_continuation(self, service):
        self.read_qa = cli.independent_qa_reader(service, env=self.env)
        self.world.host = service
        self.connection().install(
            service, trusted_coder_host=self._trusted_host(), read_verified_qa=self.read_qa,
            read_transport=service._transport, git_reader=self.git,
            audit_log=AuditLog(str(self.audit_path)))

    def load_result_publication(self, _service):
        return ResultPublication(self.connection(), self.current_grant)

    def current_grant(self):
        if not self.granted:
            return None
        result = self.connection()._receipts.read(self.request)
        return {
            "authorized": True, "authorization_oid": "e" * 40,
            "authorization_ref": "refs/heads/agent-os/ckr6-grants/"
                                 + hashlib.sha256(self.request.request_id.encode()).hexdigest(),
            "workflow_id": self.claim["workflow_id"], "task_id": self.claim["task_id"],
            "request_id": self.request.request_id, "worker_result_id": result.result_id,
            "task_approval_id": self.world.host.verify_coding_head(PR, A)[0].task_approval_id,
            "branch": "ckr6-work", "expected_head_sha": A, "allowed_paths": ("src/b.py",),
        }

    def _install(self):
        module = self.tmp_path / "worker" / "bindings" / "ckr6_host_bindings.py"
        module.parent.mkdir(mode=0o755)
        # Delegate dynamically: the re-entrant loader executes the bindings
        # once per process, so captured bound methods would freeze the run.
        module.write_text("import ckr6_connection_under_test as t\n"
                          "def load_autonomous_continuation(service):\n"
                          "    return t.run.load_autonomous_continuation(service)\n"
                          "def load_result_publication(service):\n"
                          "    return t.run.load_result_publication(service)\n")
        # Service-owned private bindings, as the strict host contract requires;
        # a service-owned 0644 file must stay refused in production.
        module.chmod(0o600)
        # Synthesize only the owner-installed ancestry (the production /opt
        # chain), never relax the real ancestor checks for CI temp dirs.
        import os
        import stat as stat_module
        real_lstat = os.lstat
        ancestors = frozenset(module.parents)

        def owner_lstat(path, *args, **kwargs):
            if not args and not kwargs and isinstance(path, (str, os.PathLike)) \
                    and Path(path) in ancestors:
                return SimpleNamespace(st_mode=stat_module.S_IFDIR | 0o755,
                                       st_uid=os.geteuid(), st_nlink=1)
            return real_lstat(path, *args, **kwargs)

        self.monkeypatch.setattr(protected_host.os, "lstat", owner_lstat)
        # Each test installs its own bindings file; the re-entrant loader
        # cache is per-process production state, reset for test isolation.
        self.monkeypatch.delitem(sys.modules, protected_host._BINDINGS_MODULE_NAME,
                                 raising=False)
        self.monkeypatch.setattr(protected_host, "_LOADED_BINDINGS", {})
        self.monkeypatch.setitem(sys.modules, "ckr6_connection_under_test", SimpleNamespace(run=self))
        self.monkeypatch.setattr(protected_host, "_HOST_BINDINGS_FILE", module)

        def build(env, **_kwargs):
            service = self.world.make_service()
            cli._install_continuation(env, service)
            return service

        # The stand-in worker is not the approved launcher. The real check has its
        # own tests, and the one below shows that this command depends on it.
        self.sandbox_check = continuation.require_installed
        self.checked = []
        self.monkeypatch.setattr(continuation, "require_installed", lambda *a: self.checked.append(a))
        self.monkeypatch.setattr(cli, "build_service", build)
        self.monkeypatch.setattr(cli, "_read_transport", lambda _env: self.world.host._transport)
        self.monkeypatch.setattr(cli, "git_objects", lambda token: self.git)

    # ------------------------------------------------------------- the commands
    def command(self, *argv, **env):
        out = io.StringIO()
        with self.monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", out)
            code = cli.main(list(argv), env={**self.env, **env})
        return code, [json.loads(line) for line in out.getvalue().splitlines()]

    def reconcile(self):
        code, (outcome,) = self.command("reconcile")
        return outcome["state"], outcome["reason"]

    def publish_result(self, **env):
        code, (outcome,) = self.command("publish-result", **{
            "AGENT_OS_CKR6_CONTINUATION": "", "AGENT_OS_CKR6_RESULT_PUBLISH": "enabled",
            "AGENT_OS_CKR6_PUBLISH_TOKEN": "publish-token", **env})
        return code, outcome.get("reason", outcome["state"])

    def sweep_qa(self):
        code, (outcome,) = self.command("qa-sweep", AGENT_OS_CKR6_CONTINUATION="")
        return code, outcome.get("reason", outcome["state"])

    def deliver_signed_qa(self, head=B):
        self.world.gh.qa_state = self.qa
        return self.sweep_qa()

    def restart(self):
        """Every command already builds its objects from durable state."""

    # --------------------------------------------------------------- shared steps
    def code_at_a(self):
        assert self.reconcile()[0] == "producer-dispatched"
        self.world.run_producer()
        self.world.tick()
        assert self.reconcile()[0] == "verified-current-head"
        self.world.tick()
        assert self.reconcile()[0] == "coding-output-unpublished"

    def publish_b(self):
        self.code_at_a()
        assert self.publish_result() == (0, "result-published")
        self.reach_b()

    def reach_b(self):
        self.world.tick()
        assert self.reconcile()[0] == "producer-dispatched"
        self.world.run_producer()
        self.world.tick()
        # Simulated GitHub CI is served by FakeGitHub when completion reads it.


@pytest.fixture
def connected(assignment, monkeypatch):  # noqa: F811
    return lambda **changes: assignment(Connected, monkeypatch=monkeypatch, **changes)


# ------------------------------------------------------------------- whole chain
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


def _qa_reader_with(monkeypatch, *, pull=None):
    """Capture the ports independent_qa_reader installs, at the factory edge.

    The factory stub returns a sentinel, never a callable outcome reader:
    no arbitrary callable may stand in for the authenticated exact type.
    """
    ports = {}
    transport = SimpleNamespace(read_job=None, read_pull=pull)
    monkeypatch.setattr(cli, "_qa_identity", lambda _env: (1, "job"))
    monkeypatch.setattr(cli, "_qa_dispatch_actors", lambda _env: QA_ACTORS)
    monkeypatch.setattr(cli, "_read_transport", lambda _env: transport)
    for name in ("_qa_store", "_qa_key"):
        monkeypatch.setattr(cli, name, lambda _env: None)

    def reader(store, **kwargs):
        ports.update(kwargs)
        return object()

    monkeypatch.setattr(cli, "qa_outcome_reader", reader)
    read = cli.independent_qa_reader(
        SimpleNamespace(active_pull_requests=tuple, authorized_head=None), {})
    return read, ports, transport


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


def _qa_attest_ports(monkeypatch, transport):
    from dataclasses import dataclass

    @dataclass
    class Attested:
        verdict: str = "pass"

    seen, ports = [], {}
    monkeypatch.setattr(cli, "_qa_identity", lambda env: (1, "job"))
    monkeypatch.setattr(cli, "_qa_dispatch_actors", lambda _env: QA_ACTORS)
    monkeypatch.setattr(cli, "_qa_key", lambda env: b"k" * 32)
    monkeypatch.setattr(cli, "_qa_store", lambda env: None)
    monkeypatch.setattr(cli, "_read_transport", lambda env: seen.append(env) or transport)
    monkeypatch.setattr(cli, "attest_independent_qa", lambda **kw: ports.update(kw) or Attested())
    monkeypatch.setattr(cli, "_emit", lambda record: None)
    env = {"AGENT_OS_QA_WORKFLOW_ID": "1"}
    service = SimpleNamespace(assignment=lambda repo, pr: SimpleNamespace(task_id="task-1"))
    assert cli._qa_attest(env, service, pr=7, head="a" * 40, run_id=5, run_attempt=1,
                          job_id=9) == 0
    return seen, ports, env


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
MATCHING = "Deduplicate the dispatch lease readback checked twice around a claim."
UNRELATED = "Render the display-only lease history as a table."


@pytest.fixture
def later(connected, tmp_path, monkeypatch):
    """Publish a lesson with one assignment, then start another that knows nothing about it."""
    first = connected()
    first.publish_b()
    first.reconcile()
    first.deliver_signed_qa()
    first.reconcile()
    first.publish()
    page = {**deepcopy(first.provider.transport.row), "object": "page"}  # as Notion always returns

    def start(criterion=MATCHING, *, active=True, outage=None, **options):
        # Stands in for the separate owner activation, which nothing in this repository performs.
        page["properties"]["Surface Before Work?"]["checkbox"] = active
        folder = tmp_path / "state" / "later"
        folder.mkdir()
        world = make_world(folder, monkeypatch)
        body = f"## Acceptance criteria\n- [ ] {criterion}\n"
        world.gh.issue_body = body
        propose = world.proposal
        world.proposal = lambda **changes: propose(
            **{"task_id": "task-later", "issue_digest": issue_body_digest(body), **changes})
        asked = []
        parse = bridge.parse_envelope
        monkeypatch.setattr(bridge, "parse_envelope", lambda payload: asked.append(payload) or parse(payload))
        run = Connected(world, folder, first.provider, monkeypatch=monkeypatch, lessons=[page], **options)
        monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: read_route(run.outage or PagedNotion(run.lessons)))
        run.outage = outage
        run.asked, run.page = asked, page
        assert run.reconcile()[0] == "producer-dispatched"
        run.produced = world.run_producer()
        world.tick()
        return run

    start.page = page
    return start


def _delivery(task):
    from test_ckr6_lesson_delivery_dispatch import _recorded_delivery
    return _recorded_delivery(task)


def _selection(run):
    return run.world.host.verify_coding_head(PR, A)[0]


def _expected(page):
    lesson = f"LL-{page['properties']['Lesson ID']['unique_id']['number']}"
    revision = page["last_edited_time"]
    return lesson, revision, guidance_digest(
        lesson, revision, replay.LESSON["What To Do Next Time"], replay.LESSON["Guardrail"])


def test_stage_1_a_later_assignment_selects_the_active_lesson_without_being_told_its_id(later):
    run = later()
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    lesson = _expected(run.page)[0]
    assert proof.status == "sufficient" and proof.selected_lesson_ids == (lesson,)
    payload, session_payload = run.asked
    assert payload == session_payload, "the worker's session is asked exactly the producer's question"
    assert payload["capability_keywords"] == [MATCHING]
    assert "known_knowledge_refs" not in payload and lesson not in json.dumps(payload)


@pytest.mark.parametrize("criterion, active", [(MATCHING, False), (UNRELATED, True)],
                         ids=["still-dormant", "unrelated-work"])
def test_stage_1_a_dormant_or_irrelevant_lesson_is_not_selected(later, criterion, active):
    run = later(criterion, active=active)
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    assert proof.status == "not-needed" and proof.selected_lesson_ids == ()
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] not in launch["prompt"]


@pytest.fixture
def activations(tmp_path, monkeypatch):
    """The owner-installed activations file every lesson reader consults."""
    from agent_os_execution_service import lesson_activation_barrier as barrier
    folder = tmp_path / "owner"
    folder.mkdir(mode=0o700)
    path = folder / "activations.json"

    def write(page=None):
        path.write_text(json.dumps({
            "schema": barrier.SCHEMA, "publisher_user_id": "a" * 32, "managed_since": "2026-01-01T00:00:00Z",
            "active": [] if page is None else [{
                "event_key": "ckr6-learning-v1:" + "1" * 64, "source_id": "f" * 32, "content_digest": "e" * 64,
                "observed_at": "2026-12-28T00:00:00Z", "page_id": page["id"], "lesson_id": _expected(page)[0],
                "dormant_revision": "2020-01-01T00:00:00Z", "active_revision": page["last_edited_time"],
                "content_sha256": barrier.lesson_content_sha256(page)}]}))
        path.chmod(0o600)

    write()
    monkeypatch.setenv(barrier.ACTIVATIONS_ENV, str(path))
    return write


def test_stage_1_a_ticked_box_alone_does_not_make_a_published_lesson_selectable(later, activations):
    run = later(active=True)
    assert run.reconcile()[0] == "verified-current-head"
    proof = _selection(run)
    assert proof.status == "not-needed" and proof.selected_lesson_ids == ()
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] not in launch["prompt"]


def test_stage_1_a_witnessed_lesson_is_selected_and_delivered(later, activations):
    later.page["properties"]["Surface Before Work?"]["checkbox"] = True
    activations(later.page)
    run = later(active=True)
    assert run.reconcile()[0] == "verified-current-head"
    assert _selection(run).selected_lesson_ids == (_expected(run.page)[0],)
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] in launch["prompt"]


def test_stage_1_a_lesson_withdrawn_after_admission_is_never_delivered(later, activations):
    later.page["properties"]["Surface Before Work?"]["checkbox"] = True
    activations(later.page)
    run = later(active=True)
    activations()  # the owner removes the record; the signed admission still names the lesson
    run.reconcile()
    assert run.launches() == []


def test_stage_1_long_criteria_are_read_whole_or_not_at_all():
    from agent_os_execution_service.ckr6_production.autonomous_producer import DirectCkr6Blocked, _criterion_hint_groups
    words = " ".join(f"word{n}" for n in range(300))
    long_criterion, short_criterion = _criterion_hint_groups(
        (SimpleNamespace(text=words), SimpleNamespace(text="Short.")),
    )
    assert " ".join(long_criterion) == words and max(map(len, long_criterion)) <= bridge.MAX_TEXT
    assert short_criterion == ("Short.",)
    with pytest.raises(DirectCkr6Blocked, match="criteria-oversized"):
        _criterion_hint_groups(tuple(SimpleNamespace(text=f"Criterion {n}") for n in range(bridge.MAX_HINTS + 1)))


def test_stage_2_the_selection_names_the_exact_revision_and_digest(later):
    run = later()
    run.reconcile()
    assert tuple(tuple(item) for item in _selection(run).selection) == (_expected(run.page),)


def test_stage_2_a_lesson_edited_after_selection_is_never_launched(later):
    run = later()
    run.page["last_edited_time"] = "2027-01-01T00:00:00.000Z"
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []


def test_stage_3_and_4_the_launch_is_bound_and_the_worker_process_received_that_text(later):
    run = later()
    run.reconcile()
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    task = repository.get_task(run.request.task_id)
    repository.close()
    recorded = _delivery(task)
    assert recorded["guidance_identity_sha256"] == guidance_identity_sha256([_expected(run.page)])
    # Received by the local process. What the model behind the real executable saw is not observable,
    # so the durable record claims a bound launch and nothing more.
    (launch,) = run.launches()
    assert replay.LESSON["Guardrail"] in launch["prompt"]
    assert recorded["classification"] == LAUNCH_BOUND == "launch-bound-provider-receipt-unverified"


def _settled(run):
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    try:
        return repository.get_task(run.request.task_id)
    finally:
        repository.close()


def _lesson_evidence(run):
    return run.connection()._receipts._journal.read_worker_output(run.request.request_id).get("lesson_session")


def test_stage_4_the_worker_assesses_the_signed_lesson_before_it_can_edit(later):
    run = later()
    run.reconcile()
    (launch,) = run.launches()
    assert "--setting-sources=" in launch["argv"] and "mcp__*" not in " ".join(launch["argv"])
    evidence = _lesson_evidence(run)
    assert evidence["outcome"] == "sufficient" and _expected(run.page)[0] in evidence["selected_lesson_ids"]
    assert evidence["guidance_identity_sha256"] == guidance_identity_sha256([_expected(run.page)])
    assert _settled(run).status.value == "completed"
    # The worker's own report of request IDs never upgrades the delivery claim.
    assert _delivery(_settled(run))["classification"] == LAUNCH_BOUND


@pytest.mark.parametrize("decision, reason", [
    ("not_relevant", "ckr6-lesson-required-agent-lesson-not-relevant"),
    ("uncertain", "ckr6-lesson-required-agent-lesson-uncertain"),
])
def test_stage_4_a_refused_assessment_blocks_only_this_attempt(later, decision, reason):
    run = later(decision=decision)
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert _settled(run).status.value == "governance_blocked"
    # The Scheduler's own audit names the reason, not only the worker receipt.
    assert reason.encode() in (run.tmp_path / "scheduler" / "tasks.sqlite").read_bytes()
    assert run.connection()._receipts.read(run.request).blocked_reason_or_none == reason
    assert _lesson_evidence(run)["outcome"] == "refused"
    # The signed admission stays what it was. Nothing relabels it ``not-needed``.
    assert _selection(run).status == "sufficient"
    run.reconcile()
    assert len(run.launches()) == 1, "a refused attempt is never repeated on its own"


@pytest.mark.parametrize("criterion", [MATCHING, UNRELATED], ids=["lesson-exists", "no-lesson-applies"])
def test_stage_4_a_failed_search_starts_nothing_and_can_be_repaired(later, criterion):
    """Even for work no lesson fits: an unread catalogue proves nothing about it."""
    def unavailable(_query):
        raise TimeoutError
    run = later(criterion, outage=unavailable)
    for _ in range(2):
        run.reconcile()
        run.world.tick()
    with pytest.raises(Exception):
        _selection(run)
    assert run.launches() == [] and _settled(run).status.value == "draft"

    run.outage = None
    for _ in range(8):
        if run.world.gh.dispatches:
            run.produced = run.world.run_producer()
        run.world.tick(600)
        run.reconcile()
        if run.launches():
            break
    assert _selection(run).status == ("sufficient" if criterion is MATCHING else "not-needed")
    assert len(run.launches()) == 1 and _settled(run).status.value == "completed"


def test_stage_4_verified_unrelated_work_codes_without_a_lesson_session(later):
    run = later(UNRELATED)
    assert run.reconcile()[0] == "verified-current-head"
    assert _selection(run).status == "not-needed"
    (launch,) = run.launches()
    assert "mcp__*" in " ".join(launch["argv"]) and "--mcp-config" not in launch["argv"]
    assert _settled(run).status.value == "completed" and _lesson_evidence(run) is None


def test_stage_4_an_admission_replaced_during_the_session_admits_nothing(later, monkeypatch):
    """Still verifiable, but no longer the one this launch was admitted under."""
    run = later()
    service = type(run.world.host)
    verify = service.verify_coding_head

    def replaced(self, pr_number, head):
        proof, approval = verify(self, pr_number, head)
        return (proof, approval) if not run.launches() else (proof, "another approval")
    monkeypatch.setattr(service, "verify_coding_head", replaced)
    run.reconcile()
    assert len(run.launches()) == 1
    assert run.connection()._receipts.read(run.request).blocked_reason_or_none == "ckr6-lesson-admission-not-current"


def test_stage_4_an_unpinned_model_refuses_the_launch_and_leaves_the_claim_unused(later):
    run = later()
    connection = run.connection
    run.connection = lambda **changes: connection(**{"worker_environment": {"PATH": "/usr/bin:/bin"}, **changes})
    assert run.reconcile()[0] == "coding-continuation-pending"
    assert run.launches() == []
    run.connection = connection
    run.reconcile()
    assert len(run.launches()) == 1, "correcting the host is enough"
    assert _settled(run).status.value == "completed"


def test_stage_5_receiving_a_lesson_is_not_evidence_of_using_it(later):
    """The existing review, fed this run's real selection, launch record and worker output."""
    from agent_os_execution_service.ckr6_application_review import review_lesson_application
    from agent_os_execution_service.ckr6_lesson_fulfillment import LandingSubject, LookupEvidence
    from agent_os_execution_service.ckr6_model_gateway.contract import canonical_json, sha256_text
    from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson

    run = later()
    run.reconcile()
    assert len(run.launches()) == 1
    lesson, revision, digest = _expected(run.page)
    result = {"status": "sufficient", "operation": "issue-start", "repository": REPO, "issue_number": PR,
              "request_comment_id": 1, "selected_lesson_ids": [lesson],
              "selected_lessons": [{"lesson_id": lesson, "source_revision": revision, "guidance_sha256": digest}]}
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    recorded = _delivery(repository.get_task(run.request.task_id))
    repository.close()
    review = review_lesson_application(
        lookup=LookupEvidence(LandingSubject(REPO, (ISSUE,), PR, A, "task-later"), 1,
                              sha256_text(canonical_json(result)), (SelectedLesson(lesson, revision, digest),)),
        result=result, result_comment_id=2, launch_binding=recorded,
        worker_request=run.request, worker_result=run.connection()._receipts.read(run.request))
    assert dict(review.steps) == {
        "selection_verified": True, "launch_bound": True, "provider_received": False,
        "coder_change_reported": False, "use_receipts_correlated": False, "guardrail_qa_verified": False}
    assert review.reason == "provider-receipt-unverified"


# ---------------------------------------------------------------------- installation
def test_a_connection_needs_its_exact_typed_parts(connected):
    run = connected()
    for changes in ({"workspace": object()}, {"output_journal": object()}, {"lesson_reader": lambda _: ()},
                    {"scheduler_claim": {**run.claim, "request_id": "other"}},
                    {"worker_request": object()}):
        with pytest.raises(ConnectionInvalid):
            run.connection(**changes)


def test_a_missing_publication_binding_is_a_configuration_error(connected):
    run = connected()
    run.code_at_a()
    run.load_result_publication = lambda _service: object()
    module = Path(protected_host._HOST_BINDINGS_FILE)
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-bindings-invalid")
    module.write_text("pass\n")
    # Changed bindings identity fails closed; the new file is never executed.
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-unavailable")
    module.chmod(0o666)
    assert run.publish_result() == (4, "agent_os_ckr6_result_publish-unavailable")
    assert run.git.writes == []


def test_the_git_client_never_retries_a_write_by_itself():
    client = git_objects("token").client
    assert client.requester._Requester__retry is None
    with pytest.raises(ConnectionInvalid):
        git_objects("")



def test_qa_dispatch_with_pr_modified_workflow_file_never_reaches_signer(connected):
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    run.qa["workflow_tampered"] = True
    assert run.deliver_signed_qa()[0] == 1
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    assert run.staged() == {}



def test_a_previously_signed_qa_record_is_refused_if_pr_workflow_later_changes(connected):
    """The CKR5 reader must recheck workflow provenance, not just stored HMAC.

    A valid signed record is accepted while the live workflow matches the
    protected main copy. After PR source drift, the exact same record cannot
    be reused as an independently verified lesson finding.
    """
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The real completion path re-installs its independently authenticated
    # reader after the signer has durably recorded this exact QA event.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    # QA is bound to the original owner-approved assignment, not the
    # Scheduler child claim used to launch a coding worker.
    task_id = run.world.host.assignment(REPO, PR).task_id
    before = run.read_qa(task_id)
    assert before is not None and before.qa_verdict == "pass"

    # No record, grant or HMAC changes; only the PR-selected workflow differs.
    run.qa["workflow_tampered"] = True
    assert run.read_qa(task_id) is None
    assert run.reconcile() == ("qa-pending", "learning-qa-evidence-unavailable")
    # A later untrusted source does not mutate the already-staged event.
    assert len(run.staged()) == 1


def test_a_previously_signed_qa_record_is_refused_without_proven_dispatch(connected):
    """A signed record from a different event topology is not reusable."""
    run = connected()
    run.publish_b()
    assert run.reconcile()[0] == "qa-pending"
    assert run.deliver_signed_qa() == (0, "qa-attested")
    # The real completion path re-installs its independently authenticated
    # reader after the signer has durably recorded this exact QA event.
    assert run.reconcile() == ("awaiting-governed-merge", "learning-proposal-staged")
    # QA is bound to the original owner-approved assignment, not the
    # Scheduler child claim used to launch a coding worker.
    task_id = run.world.host.assignment(REPO, PR).task_id
    assert run.read_qa(task_id) is not None

    run.qa["run"]["event"] = "pull_request_target"
    assert run.read_qa(task_id) is None
    # A later untrusted source does not mutate the already-staged event.
    assert len(run.staged()) == 1


def _install_connection_subject(operation, *, worker=None):
    """One install test fixture for both protected REPAIR and IMPLEMENT paths."""
    conn = object.__new__(AssignmentConnection)
    conn._request = SimpleNamespace(operation=operation, task_id="task-4374",
                                    normalized_failure_evidence_id_or_none="ci-9001-attempt-1")
    conn._claim = {"pr_number": 4374, "head_sha": "a" * 40}
    conn._repository = object()
    conn._launcher = ("/usr/local/bin/claude", "/workspace")
    conn._worker = worker if worker is not None else object()
    conn._lesson_reader = object()
    conn._metadata = object()
    conn._receipts = object()
    return conn


def test_repair_connection_installs_existing_ci_callback_without_normal_launch(monkeypatch):
    """The protected REPAIR assignment must reach the original CI host callback.

    This is a local composition test, not an owner approval or a real Claude
    launch. The autonomous head-success callback may never run a REPAIR task.
    """
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production import autonomous_service

    conn = _install_connection_subject(CodingWorkerOperation.REPAIR)
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost
    from agent_os_execution_service.ckr6_production.factory import ProductionCkr6Service
    # Only the host's type and existing protected runner port are relevant
    # to this install-level test. No worker is launched and no authorization
    # is synthesized.
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = lambda *_: "pass"
    current = {}
    installed = {}
    woken = []
    fake_callback = lambda *_: woken.append(True) or True

    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    monkeypatch.setattr(continuation, "scheduler_claim_guard",
                        lambda **_: lambda *_: True)
    monkeypatch.setattr(continuation, "AssignmentCompletion",
                        lambda **_: object())
    monkeypatch.setattr(autonomous_service, "bind_ci_debugging_callback",
                        lambda value, **_: (current.update(host=value) or fake_callback))
    monkeypatch.setattr(continuation, "run_verified_head_coding_stage",
                        lambda **_: pytest.fail("repair must not launch on green head"))
    service = SimpleNamespace(install_continuation=lambda **kwargs: installed.update(kwargs))
    host._service = object.__new__(ProductionCkr6Service)
    conn.install(
        service, trusted_coder_host=host,
        read_verified_qa=lambda *_: None, read_transport=object(),
        git_reader=object(), audit_log=object(),
    )
    assert current["host"] is host
    # The callback only ever wakes the host for the run the owner confirmed:
    # with no confirmed attempt, or no live repair task, nothing is posted.
    conn._repository = SimpleNamespace(get_task=lambda _: None)
    assert installed["on_verified_ci_failure"](object(), 4374, "9001") is False and woken == []
    assert installed["on_verified_head"](SimpleNamespace(head_sha="a" * 40)) is False


def test_implementation_connection_retains_original_head_callback(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation

    lesson_tasks = []
    conn = _install_connection_subject(
        CodingWorkerOperation.IMPLEMENT,
        worker=SimpleNamespace(
            trusted_scheduler_ports=lambda _, *, lesson_task: lesson_tasks.append(lesson_task) or {}),
    )
    installed = {}
    invoked = []
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    monkeypatch.setattr(continuation, "scheduler_claim_guard",
                        lambda **_: lambda *_: True)
    monkeypatch.setattr(continuation, "AssignmentCompletion", lambda **_: object())
    monkeypatch.setattr(continuation, "run_verified_head_coding_stage",
                        lambda **kwargs: (invoked.append(kwargs) or SimpleNamespace(status="pass")))
    service = SimpleNamespace(install_continuation=lambda **kwargs: installed.update(kwargs))
    conn.install(
        service, trusted_coder_host=object(), read_verified_qa=lambda *_: None,
        read_transport=object(), git_reader=object(), audit_log=object(),
    )
    assert installed["on_verified_ci_failure"] is None
    assert installed["on_verified_head"](SimpleNamespace(head_sha="a" * 40)) is True
    assert len(invoked) == 1 and callable(lesson_tasks[0])


def test_repair_connection_refuses_missing_owner_installed_runner(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost

    conn = object.__new__(AssignmentConnection)
    conn._request = SimpleNamespace(operation=CodingWorkerOperation.REPAIR)
    conn._claim = {"pr_number": 4374, "head_sha": "a" * 40}
    conn._launcher = ("/usr/local/bin/claude", "/workspace")
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = None
    with pytest.raises(ConnectionInvalid, match="ckr6-repair-runner-not-installed"):
        conn.install(
            SimpleNamespace(install_continuation=lambda **_: pytest.fail("cannot install")),
            trusted_coder_host=host, read_verified_qa=lambda *_: None,
            read_transport=object(), git_reader=object(), audit_log=object(),
        )


def test_repair_connection_rejects_coder_host_for_other_service(monkeypatch):
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from agent_os_execution_service.ckr6_production.host import TrustedCoderHost

    conn = object.__new__(AssignmentConnection)
    conn._request = SimpleNamespace(operation=CodingWorkerOperation.REPAIR)
    conn._claim = {"pr_number": 4374, "head_sha": "a" * 40}
    conn._launcher = ("/usr/local/bin/claude", "/workspace")
    monkeypatch.setattr(continuation, "require_installed", lambda *_: None)
    host = object.__new__(TrustedCoderHost)
    host._trusted_repair_runner = lambda *_: "pass"
    host._service = object()
    with pytest.raises(ConnectionInvalid, match="ckr6-repair-host-service-mismatch"):
        conn.install(
            SimpleNamespace(install_continuation=lambda **_: pytest.fail("cannot install")),
            trusted_coder_host=host, read_verified_qa=lambda *_: None,
            read_transport=object(), git_reader=object(), audit_log=object(),
        )


def test_repair_publish_command_composes_independent_failure_reader(monkeypatch):
    """A new publisher process uses the verified head, not the coder's cache."""
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production import ci_failure_source
    from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from _scheduler_coding_worker_fixtures import worker_request
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata

    request = replace(worker_request(), operation=CodingWorkerOperation.REPAIR,
                      normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
                      request_id="")
    owner_metadata = TrustedTaskMetadata(
        task_id=request.task_id, repository=request.repository,
        linked_issue_numbers=(4267,), task_reference="Original owner-approved repair task",
    )
    reads = []
    sentinel = object()
    def verified(self, service, *, pr_number, task_metadata):
        reads.append(("verify", service, pr_number, task_metadata, self._transport))
        return lambda _: sentinel

    monkeypatch.setattr(ci_failure_source.TrustedCIFailureSource,
                        "bind_publisher_reader", verified)
    published = []
    conn = SimpleNamespace(_request=request, _claim={"pr_number": 4374},
                           repair_metadata=lambda _service: owner_metadata)
    def publish(service, **kwargs):
        published.append((service, kwargs))
        assert kwargs["read_verified_failed_attempt"]("ci-9001-attempt-1") is sentinel
        return "result-published"
    conn.publish = publish
    owner_grant = lambda: None
    monkeypatch.setattr(protected_host, "_load_protected_host",
                        lambda: SimpleNamespace(
                            load_result_publication=lambda _: ResultPublication(
                                conn, owner_grant)))
    monkeypatch.setattr(cli, "_read_transport", lambda _env: object())
    monkeypatch.setattr(cli, "git_objects", lambda token: ("git", token))
    service = object.__new__(Ckr6AutonomyService)
    service._transport = object()
    assert cli._publish_result({"AGENT_OS_CKR6_PUBLISH_TOKEN": "separate-token"}, service) == 0
    assert reads == [("verify", service, 4374, owner_metadata, service._transport)]
    assert len(published) == 1
    assert published[0][1]["current_publish_grant"] is owner_grant


def test_repair_publish_command_refuses_untrusted_current_attempt_reader(monkeypatch):
    from dataclasses import replace
    from agent_os_execution_service.ckr6_production import ci_failure_source
    from agent_os_execution_service.ckr6_production.autonomous_service import Ckr6AutonomyService
    from agent_os_execution_service.coding_worker_contract import CodingWorkerOperation
    from _scheduler_coding_worker_fixtures import worker_request

    request = replace(worker_request(), operation=CodingWorkerOperation.REPAIR,
                      normalized_failure_evidence_id_or_none="ci-9001-attempt-1",
                      request_id="")
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
    owner_metadata = TrustedTaskMetadata(
        task_id=request.task_id, repository=request.repository,
        linked_issue_numbers=(4267,), task_reference="Original owner-approved repair task",
    )
    conn = SimpleNamespace(_request=request, _claim={"pr_number": 4374},
                           _metadata=owner_metadata,
                           publish=lambda *_a, **_k: pytest.fail("no publisher on reader error"))
    monkeypatch.setattr(protected_host, "_load_protected_host",
                        lambda: SimpleNamespace(
                            load_result_publication=lambda _: ResultPublication(
                                conn, lambda: None)))
    def unavailable(self, *args, **kwargs):
        raise ValueError("protected owner context unavailable")
    monkeypatch.setattr(ci_failure_source.TrustedCIFailureSource,
                        "bind_publisher_reader", unavailable)
    service = object.__new__(Ckr6AutonomyService)
    service._transport = object()
    with pytest.raises(cli.ConfigError, match="agent_os_ckr6_repair_publish-reader-unavailable"):
        cli._publish_result({"AGENT_OS_CKR6_PUBLISH_TOKEN": "separate-token"}, service)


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
