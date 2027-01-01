"""Shared trusted production-connection fixtures drive one assignment from owner approval to a dormant lesson.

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


@pytest.fixture
def connected(assignment, monkeypatch):  # noqa: F811
    return lambda **changes: assignment(Connected, monkeypatch=monkeypatch, **changes)


# ------------------------------------------------------------------- whole chain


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


def _settled(run):
    repository = SQLiteRepository(str(run.tmp_path / "scheduler" / "tasks.sqlite"))
    try:
        return repository.get_task(run.request.task_id)
    finally:
        repository.close()


def _lesson_evidence(run):
    return run.connection()._receipts._journal.read_worker_output(run.request.request_id).get("lesson_session")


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
