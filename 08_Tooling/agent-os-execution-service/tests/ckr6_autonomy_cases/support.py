"""Shared fixture for the isolated end-to-end proof of the direct CKR6 lifecycle under ONE owner grant.

Everything below the HTTP boundary is production code: ``GitHubRestTransport``
(reads, run/artifact download, commit statuses, workflow dispatch), the
existing ``HostGitHubReadTransport`` + ``execution_authorization_source`` owner
record reader, ``ProtectedApprovalState`` and ``DurableHeadDispatcher`` on real
SQLite files, the canonical CKR6 bridge engine (NOT monkeypatched), the direct
producer, run-evidence verifier, and the exact-head aggregate.

Only GitHub itself is simulated (``FakeGitHub`` speaks the REST shapes those
modules read) and the producer workflow run is simulated by calling the same
``produce`` entrypoint the workflow invokes. Passing this file does NOT prove
hosted autonomy: no real Actions run, artifact store, runner group, credential
or webhook delivery is exercised.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from multiprocessing import get_context
from threading import Barrier
import hashlib
import hmac
import io
import json
from types import SimpleNamespace
from urllib.parse import urlsplit
import zipfile

import pytest

from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

from agent_os_execution_service.host_github_read_transport import HostGitHubReadTransport
from agent_os_execution_service.ckr6_production import autonomous_service as service_mod
from agent_os_execution_service.ckr6_production.autonomous_aggregate import _CONTEXT, _SOURCE
from agent_os_execution_service.ckr6_production.autonomous_dispatch import DispatchBlocked, DurableHeadDispatcher
from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
from agent_os_execution_service.ckr6_production.http import HttpResponse
from agent_os_execution_service.ckr6_production.owner_authorization import (
    OwnerAuthorizedIntake, owner_authorization_comment, owner_authorization_id,
    strict_owner_read_json,
)
from agent_os_execution_service.ckr6_production.protected_state import ProtectedApprovalState
from agent_os_execution_service.ckr6_production.task_approval import (
    ScopedTaskApproval, TaskApprovalBlocked,
)

REPO, ISSUE, PR, OWNER = "Blummer92/agent-os", 4254, 4255, "Blummer92"
WRITER = "agent-os-ckr6-status[bot]"
WRITER_ID = 87000
OWNER_ID = 32861845
GATE_FILE = "agent-os-ckr6-mutation-gate.yml"
HEAD_OBSERVER_FILE = "agent-os-ckr6-hosted-refresh.yml"
TECHNICAL_QA_FILE = "agent-os-ckr6-mutation-gate.yml"
VALIDATION_FILE = "agent-os-validation.yml"
BASE, A, B, C, D = ("0" * 40, "a" * 40, "b" * 40, "c" * 40, "d" * 40)
MAIN = "e" * 40
PARENT = {BASE: None, A: BASE, B: A, C: B, D: BASE, MAIN: None}
FILES = {A: ["src/a.py"], B: ["src/b.py"], C: ["src/outside.py"], D: ["src/a.py"], MAIN: []}
BODY = "## Acceptance criteria\n- [ ] Preserve both requirements.\n- [ ] Preserve exact head.\n"
T0 = datetime(2026, 12, 7, 20, tzinfo=timezone.utc)
APPROVAL_KEY, RECEIPT_KEY = b"k" * 32, b"r" * 32
WEBHOOK_SECRET = b"w" * 32
TOKENS = {"read-token": "agent-os-ckr6-host", "status-token": WRITER}


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ancestors(sha):
    out = []
    while sha is not None:
        out.append(sha)
        sha = PARENT[sha]
    return out


class FakeGitHub:
    """In-memory GitHub REST surface (HttpClient protocol)."""

    def __init__(self, clock):
        self.clock = clock
        self.head = A
        self.issue_body = BODY
        self.pr_state, self.merge_commit = "open", None
        self.issue_state, self.issue_state_reason = "open", None
        self.comments: list[dict] = []
        self.statuses: dict[str, list[dict]] = {}
        self.dispatches: list[dict] = []
        self.runs: dict[int, dict] = {}
        self.artifacts: dict[int, bytes] = {}
        self.writes: list[tuple[str, str]] = []
        self.unauthenticated_artifact_reads = 0
        self.on_pull_read = None
        self.pr_comments: list[dict] = []
        self.checks: dict[tuple[str, str], dict] = {}  # (workflow file, head) -> run
        self.jobs: dict[int, list[dict]] = {}
        self.reruns: list[tuple[int, str]] = []

    # ----------------------------------------------------------- helpers
    def comment(self, author: str, body: str) -> None:
        self.comments.append({
            "id": len(self.comments) + 1,
            "user": {"login": author, "id": OWNER_ID if author == OWNER else 999},
            "created_at": _ts(self.clock()), "updated_at": _ts(self.clock()), "body": body,
        })

    def check(self, workflow: str, head: str, conclusion: str = "failure") -> dict:
        """The provider's pull_request workflow run for an exact head."""
        run = self.checks.get((workflow, head))
        if run is None:
            run_id = 48000000000 + len(self.checks) + 1
            run = self.checks[(workflow, head)] = {
                "id": run_id, "event": "pull_request", "path": f".github/workflows/{workflow}",
                "head_sha": head, "head_branch": "ckr6-work", "repository": {"full_name": REPO},
                "pull_requests": [{"number": PR}], "created_at": _ts(self.clock()),
                "status": "completed", "conclusion": conclusion, "run_attempt": 1,
            }
        return run

    def workflow_runs(self, workflow: str, query: dict) -> list[dict]:
        if workflow == service_mod.PRODUCER_WORKFLOW_FILE:
            return sorted(self.runs.values(), key=lambda r: -r["id"])
        head = query.get("head_sha", self.head)
        if workflow == HEAD_OBSERVER_FILE:
            return [self.check(workflow, head)]  # GitHub observes the exact PR head without a gate
        if workflow == TECHNICAL_QA_FILE and (workflow, head) not in self.checks:
            # Simulated separate CI, not a protected signed QA verdict.
            qa = self.check(workflow, head, "success")
            self.jobs[qa["id"]] = [
                {"name": name, "status": "completed", "conclusion": "success",
                 "run_attempt": qa["run_attempt"]}
                for name in service_mod._TECHNICAL_QA_JOBS
            ]
        run = self.checks.get((workflow, head))
        return [] if run is None else [run]

    def _compare(self, base, head):
        if base in _ancestors(head):
            path = _ancestors(head)[: _ancestors(head).index(base)]
            status, merge = ("identical" if base == head else "ahead"), base
        elif head in _ancestors(base):
            path, status, merge = [], "behind", head
        else:
            merge = next((s for s in _ancestors(head) if s in _ancestors(base)), "f" * 40)
            path, status = [], "diverged"
        files = sorted({f for sha in path for f in FILES[sha]})
        return {"status": status, "base_commit": {"sha": base},
                "merge_base_commit": {"sha": merge},
                "files": [{"filename": f, "status": "modified"} for f in files]}

    def pull(self):
        if self.on_pull_read is not None:
            self.on_pull_read()
        side = {"repo": {"full_name": REPO}}
        files = self._compare(BASE, self.head)["files"]
        return {"id": 9001, "number": PR, "state": self.pr_state, "body": f"Part of #{ISSUE}",
                "merged": self.merge_commit is not None, "merge_commit_sha": self.merge_commit,
                "changed_files": len(files),
                "head": {**side, "ref": "ckr6-work", "sha": self.head},
                "base": {**side, "ref": "main", "sha": BASE}}

    def new_run(self) -> str:
        run_id = 47900000000 + len(self.runs) + 1
        self.runs[run_id] = {
            "id": run_id, "repository": {"full_name": REPO}, "path": _SOURCE,
            "display_title": f"ckr6-direct pr-{PR}",
            "head_branch": "main", "head_sha": MAIN, "event": "workflow_dispatch",
            "status": "in_progress", "conclusion": None,
        }
        return str(run_id)

    def finish_run(self, run_id: str, conclusion: str, artifact: bytes | None) -> None:
        run = self.runs[int(run_id)]
        run.update(status="completed", conclusion=conclusion)
        if artifact is not None:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr(service_mod.RECEIPT_ARTIFACT_MEMBER, artifact)
            self.artifacts[int(run_id)] = buffer.getvalue()

    def success_heads(self):
        return [sha for sha, rows in self.statuses.items()
                if rows and rows[0]["context"] == _CONTEXT and rows[0]["state"] == "success"]

    # ------------------------------------------------------------ server
    def request(self, method, url, *, headers, body=None):
        parts = urlsplit(url)
        path = parts.path
        if parts.hostname == "pipelines.actions.githubusercontent.com":
            assert "Authorization" not in headers, "GitHub token leaked to artifact storage"
            self.unauthenticated_artifact_reads += 1
            return self._json(200, raw=self.artifacts[int(path.rsplit("/", 1)[1])])
        assert parts.hostname == "api.github.com"
        login = TOKENS[headers["Authorization"].removeprefix("Bearer ")]
        repo = f"/repos/{REPO}"
        if method == "GET":
            if path == repo:
                return self._json(200, {"owner": {"login": OWNER, "id": OWNER_ID, "type": "User"}})
            query = dict(pair.split("=", 1) for pair in parts.query.split("&") if "=" in pair)
            if path == f"{repo}/issues/{PR}/comments":
                return self._json(200, list(self.pr_comments))
            if path.startswith(f"{repo}/issues/") and path.endswith("/comments") \
                    and path.split("/")[-2] not in (str(ISSUE), str(PR)):
                return self._json(200, [])
            if path == f"{repo}/git/ref/heads/main":
                return self._json(200, {"ref": "refs/heads/main", "object": {"type": "commit", "sha": MAIN}})
            if path.startswith(f"{repo}/actions/workflows/") and path.endswith("/runs"):
                rows = self.workflow_runs(path.split("/")[-2], query)
                return self._json(200, {"total_count": len(rows), "workflow_runs": rows})
            if path == f"{repo}/actions/runs":
                rows = [self.check(HEAD_OBSERVER_FILE, query["head_sha"])]
                return self._json(200, {"total_count": len(rows), "workflow_runs": rows})
            if path == f"{repo}/issues/{ISSUE}":
                return self._json(200, {"number": ISSUE, "state": self.issue_state,
                                        "state_reason": self.issue_state_reason,
                                        "body": self.issue_body})
            if path == f"{repo}/issues/{ISSUE}/comments":
                return self._json(200, list(self.comments))
            if path == f"{repo}/pulls/{PR}":
                return self._json(200, self.pull())
            if path.startswith(f"{repo}/compare/"):
                base, head = path.rsplit("/", 1)[1].split("...")
                return self._json(200, self._compare(base, head))
            if path.startswith(f"{repo}/actions/runs/"):
                rest = path[len(f"{repo}/actions/runs/"):].split("/")
                run = self.runs.get(int(rest[0])) or next(
                    (c for c in self.checks.values() if c["id"] == int(rest[0])), None)
                if run is None:
                    return self._json(404, {})
                if rest[1:] == ["jobs"] or (rest[1:2] == ["attempts"] and rest[3:] == ["jobs"]):
                    jobs = self.jobs.get(int(rest[0]), [])
                    return self._json(200, {"total_count": len(jobs), "jobs": jobs})
                if len(rest) == 1:
                    return self._json(200, run)
                rows = [] if int(rest[0]) not in self.artifacts else [{
                    "id": int(rest[0]), "name": service_mod.RECEIPT_ARTIFACT_NAME,
                    "expired": False, "size_in_bytes": len(self.artifacts[int(rest[0])]),
                    "workflow_run": {"id": int(rest[0])}}]
                return self._json(200, {"total_count": len(rows), "artifacts": rows})
            if path.startswith(f"{repo}/actions/artifacts/"):
                artifact = path.split("/")[-2]
                return HttpResponse(302, {"location": f"https://pipelines.actions.githubusercontent.com/a/{artifact}"}, b"")
            if path.startswith(f"{repo}/commits/") and path.endswith("/statuses"):
                return self._json(200, list(self.statuses.get(path.split("/")[-2], [])))
        if method == "POST":
            payload = json.loads(body)
            self.writes.append((login, path))
            if path.startswith(f"{repo}/statuses/"):
                sha = path.rsplit("/", 1)[1]
                row = {"id": len(self.writes), **payload, "creator": {"login": login, "type": "Bot", "id": WRITER_ID}}
                self.statuses.setdefault(sha, []).insert(0, row)
                return self._json(201, row)
            if path.endswith(("/rerun", "/rerun-failed-jobs")):
                self.reruns.append((int(path.split("/")[-2]), path.rsplit("/", 1)[1]))
                return self._json(201, {})
            if path == f"{repo}/actions/workflows/{service_mod.PRODUCER_WORKFLOW_FILE}/dispatches":
                self.dispatches.append(payload)
                return HttpResponse(204, {}, b"")
            if path.endswith("/comments"):
                raise AssertionError("the autonomous lifecycle must never post a comment")
        raise AssertionError(f"unexpected {method} {path}")

    @staticmethod
    def _json(status, value=None, raw=None):
        return HttpResponse(status, {}, raw if raw is not None else json.dumps(value).encode())


class World(SimpleNamespace):
    def proposal(self, **changes):
        fields = dict(
            decision_id="execution-authorization:" + "0" * 64,
            task_id="task-4254-direct", repository=REPO, issue_number=ISSUE,
            issue_digest=issue_body_digest(BODY), pr_number=PR,
            head_ref="ckr6-work", base_ref="main", base_sha=BASE, first_head_sha=A,
            allowed_paths=("src/a.py", "src/b.py"),
            approved_at=_ts(T0 - timedelta(hours=1)), expires_at=_ts(T0 + timedelta(days=2)),
        )
        fields.update(changes)
        draft = ScopedTaskApproval(**fields)
        return ScopedTaskApproval(**{**fields, "decision_id": owner_authorization_id(draft, owner_login=OWNER)})

    def authorize(self, approval, *, author=OWNER, active=True):
        """The repository owner's ONE original authorization (or its revocation)."""
        self.gh.comment(author, owner_authorization_comment(approval, owner_login=OWNER,
                                                            execution_authorized=active))

    def tick(self, seconds=60):
        self.now[0] += timedelta(seconds=seconds)

    def run_producer(self, conclusion="success"):
        """Simulate the default-branch producer workflow on the trusted runner."""
        request = self.gh.dispatches.pop(0)
        assert request == {"ref": "main", "inputs": {"pr_number": str(PR)}}
        run_id = self.gh.new_run()
        produced = []
        outcome = self.producer.produce(PR, run_id=run_id, write_artifact=produced.append)
        self.gh.finish_run(run_id, conclusion, produced[0] if produced else None)
        return outcome

    def cycle(self):
        """One autonomous head: host detects -> producer run -> host aggregate."""
        first = self.host.reconcile()
        assert [o.state for o in first] == ["producer-dispatched"], first
        produced = self.run_producer()
        assert produced.state == "awaiting-independent-aggregate", produced
        self.tick()
        published = self.host.reconcile()
        assert [o.state for o in published] == ["verified-current-head"], published
        return published[0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


def make_world(tmp_path, monkeypatch):
    # The protected producer's new relevance obligation must have an honest,
    # complete canonical read in this fake-GitHub acceptance environment.
    # An unavailable real reader remains a blocked outcome in production.
    from agent_os_execution_service import ckr6_github_bridge as bridge
    monkeypatch.setattr(
        bridge, "resolve_lesson_read_route",
        lambda: SimpleNamespace(
            execute_read=lambda query: {
                "results": [], "has_more": False, "next_cursor": None,
            },
            reason_code="configured-canonical-reader",
        ),
    )
    now = [T0]
    clock = lambda: now[0]  # noqa: E731
    gh = FakeGitHub(clock)
    state = tmp_path / "trusted"
    state.mkdir(mode=0o700)

    def make_service():
        read = GitHubRestTransport(gh, repository=REPO, token_source=lambda: "read-token")
        status = GitHubRestTransport(gh, repository=REPO, token_source=lambda: "status-token")
        intake = OwnerAuthorizedIntake(
            transport=HostGitHubReadTransport(read_json=strict_owner_read_json(read.read_json)),
            key=APPROVAL_KEY, clock=clock)
        store = ProtectedApprovalState(state / "approvals.db", original_is_active=intake.original_is_active)
        return service_mod.Ckr6AutonomyService(
            transport=read, status_transport=status, store=store,
            dispatcher=DurableHeadDispatcher(state / "heads.db"), intake=intake,
            approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY, clock=clock,
            status_writer_login=WRITER, status_writer_id=WRITER_ID), store

    host, store = make_service()
    store.bootstrap()
    DurableHeadDispatcher(state / "heads.db").bootstrap()
    producer, _ = make_service()  # separate process sharing the protected volume
    return World(gh=gh, now=now, host=host, producer=producer, store=store, state=state,
                 make_service=lambda: make_service()[0])


def registered(world):
    approval = world.proposal()
    world.authorize(approval)
    world.host.register(approval)
    return approval


def _child_reserve_dispatch(db_path, barrier, output, now):
    """Top-level fork-safe worker: no inherited in-memory dispatcher state."""
    queue = DurableHeadDispatcher(db_path)
    try:
        stage = queue.due_stage(repository=REPO, pr_number=PR, now=now)
        if stage != (A, "produce"):
            raise AssertionError(f"unexpected stage: {stage}")
        barrier.wait(timeout=20)
        queue.record_dispatch(
            repository=REPO, pr_number=PR, head_sha=A,
            now=now, until=now + 1800, max_dispatches=10)
        output.put("reserved")
    except DispatchBlocked as exc:
        output.put(str(exc))
    except Exception as exc:
        output.put(f"unexpected-{type(exc).__name__}")


def _protected_coding_fixture(world, tmp_path, *, approved=True, head_sha=B):
    from agent_os_execution_service.coding_worker_contract import (
        CODING_WORKER_SCHEMA_VERSION, CodingWorkerOperation, CodingWorkerRequest,
    )
    from workflow_scheduler.models import (
        ApprovalDecision, ApprovalRequest, TaskStatus, WorkflowMode, WorkflowPlan,
    )
    from workflow_scheduler.repository import SQLiteRepository
    from _scheduler_coding_worker_fixtures import task_for

    # The one original engineering assignment authorizes scoped child stages;
    # the Scheduler still requires an independently approved concrete child task.
    request = CodingWorkerRequest(
        schema_version=CODING_WORKER_SCHEMA_VERSION,
        task_id="stage-b-1", repository=REPO,
        issue_or_handoff_identity=f"issue:{ISSUE}", base_sha=BASE,
        workspace_identity="isolated-work-b",
        operation=CodingWorkerOperation.IMPLEMENT,
        implementation_packet_source_identity="packet-stage-b-1",
        executor_handoff_id="handoff-stage-b-1",
        allowed_paths=("src/b.py",), forbidden_paths=(".github",),
    )
    folder = tmp_path / "scheduler"
    folder.mkdir(mode=0o700)
    path = folder / "tasks.sqlite"
    repository = SQLiteRepository(str(path))
    path.chmod(0o600)
    task = task_for(request, status=TaskStatus.DRAFT, lease_lock=None)
    plan = WorkflowPlan(
        workflow_id=task.workflow_id, title="Governed exact-head coding stage",
        created_by=task.owner, mode=WorkflowMode.PRODUCTION,
    )
    plan.add_task(task.id)
    plan.mark_running()
    assert repository.create_workflow_with_tasks(plan, [task])
    if approved:
        repository.create_approval_request(ApprovalRequest(
            id="original-approval-for-child-stage", task_id=task.id,
            requested_by="system", decision=ApprovalDecision.APPROVED,
        ))
    claim = {
        "workflow_id": task.workflow_id, "task_id": task.id,
        "owner": task.owner, "request_id": request.request_id,
        "repository": REPO, "pr_number": PR, "head_sha": head_sha,
        "issue_number": ISSUE, "assignment_id": world.proposal().task_id,
    }
    return repository, request, claim


def _completion_world(world, tmp_path, *, result_sha=B, verdict="pass", trusted_host=None, read_qa=None):
    """Public continuation path: original claim at A, worker publishes B.

    ``trusted_host`` and ``read_qa`` replace the recording learning host and the
    in-memory QA reader with real components.
    """
    from agent_os_execution_service.ckr6_production.assignment_completion import AssignmentCompletion
    from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
    from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome
    from agent_os_execution_service.ckr6_production.observability import AuditLog
    from agent_os_execution_service.ckr6_scheduler_dispatch import (
        run_verified_head_coding_stage, scheduler_claim_guard,
    )
    from _scheduler_coding_worker_fixtures import verified_result

    registered(world)
    repository, request, claim = _protected_coding_fixture(world, tmp_path, head_sha=A)
    launches, staged, qa = [], [], {"outcome": None}

    def invoke(bound):
        launches.append(bound.request_id)
        return verified_result(bound, files_inspected=("src/b.py",),
                               files_changed=("src/b.py",), result_sha_or_none=result_sha)

    def on_head(proof):
        outcome = run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=proof.head_sha,
            scheduler_claim=claim, worker_request=request, repository=repository,
            provider_invoke=invoke, verify_result=lambda *_: True)
        world.gh.head = B  # the worker's verified output is published on the PR
        return outcome.status == "pass"

    class Learning:
        def after_verified_qa(self, metadata, *, expected_outcome=None, trusted_no_match=None,
                              trusted_head_proof=None):
            # The protected direct-producer can deliver zero-selection evidence.
            # This fixture models a staged CKR5 outcome, not lesson publication.
            if trusted_head_proof is not None:
                assert trusted_head_proof.status == "not-needed"
                assert trusted_head_proof.head_sha == expected_outcome.head_sha
            if any(item.event_id == expected_outcome.event_id for item in staged):
                return "learning-event-already-staged"
            staged.append(expected_outcome)
            return "learning-proposal-staged"

    def publish_qa():
        qa["outcome"] = VerifiedEngineeringOutcome(
            assignment_id=claim["assignment_id"], repository=REPO, issue_number=ISSUE,
            pr_number=PR, head_sha=B, event_id="independent-qa-1",
            candidate={"evidence_refs": [f"https://github.com/{REPO}/pull/{PR}/commits/{B}"]},
            qa_verdict=verdict, qa_evidence_id="qa-run:456.1:789")

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(mode=0o700)
    audit_path = audit_dir / "terminal.jsonl"
    audit_log = AuditLog(str(audit_path))
    default_host = Learning() if trusted_host is None else trusted_host

    def install(service, host=default_host):
        completion = AssignmentCompletion(
            scheduler_repository=repository, scheduler_claim=claim,
            task_metadata=TrustedTaskMetadata(
                task_id=claim["task_id"], repository=REPO, linked_issue_numbers=(ISSUE,),
                task_reference="Implement the owner-approved stage"),
            trusted_coder_host=host, read_verified_qa=read_qa or (lambda _task: qa["outcome"]),
            transport=world.host._transport, audit_log=audit_log)
        service.install_continuation(
            on_verified_head=on_head,
            scheduler_claim_ready=scheduler_claim_guard(
                repository=repository, scheduler_claim=claim, worker_request=request),
            completion=completion)

    install(world.host)
    return SimpleNamespace(repository=repository, launches=launches, staged=staged,
                           publish_qa=publish_qa, audit_path=audit_path, install=install)


def _states(world):
    return [outcome.state for outcome in world.host.reconcile()]


def _drive_to_published_b(world):
    assert _states(world) == ["producer-dispatched"]
    world.run_producer()
    world.tick()
    assert _states(world) == ["verified-current-head"]  # coding ran at A, B published
    world.tick()
    assert _states(world) == ["producer-dispatched"]
    world.run_producer()
    world.tick()


def _terminal_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]
