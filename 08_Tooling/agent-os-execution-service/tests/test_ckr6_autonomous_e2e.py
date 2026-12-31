"""Isolated end-to-end proof of the direct CKR6 lifecycle under ONE owner grant.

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
        self.pr_body = None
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
        """The provider's pull_request run of a gate workflow for an exact head."""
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
        if workflow == GATE_FILE:
            return [self.check(workflow, head)]  # GitHub runs the gate for every push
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
        return {"id": 9001, "number": PR, "state": self.pr_state,
                "body": self.pr_body if self.pr_body is not None else f"Part of #{ISSUE}",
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
                rows = [self.check(GATE_FILE, query["head_sha"])]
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
                if rest[1:] == ["jobs"]:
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


# --------------------------------------------------------------- happy path
def test_one_owner_authorization_drives_a_then_b_with_zero_owner_ckr6_commands(world):
    registered(world)
    assert len(world.gh.comments) == 1  # the single original owner authorization

    a = world.cycle()
    assert a.head_sha == A and world.gh.success_heads() == [A]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == A

    world.gh.head = B  # the agent pushes the next commit; nobody comments
    world.tick()
    b = world.cycle()
    assert b.head_sha == B and sorted(world.gh.success_heads()) == [A, B]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B

    # Zero additional owner commands, CKR6 requests, reruns or re-approvals.
    assert len(world.gh.comments) == 1
    assert {login for login, _ in world.gh.writes} == {"agent-os-ckr6-host", WRITER}
    status_writes = [p for login, p in world.gh.writes if "/statuses/" in p]
    assert all(login == WRITER for login, p in world.gh.writes if "/statuses/" in p)
    assert len(status_writes) == 6  # per head: evaluation required, publishing, success
    assert world.gh.unauthenticated_artifact_reads >= 2

    # Independently re-verify the latest-head result from provider evidence.
    latest = world.gh.statuses[B][0]
    digest = latest["description"].removeprefix("ckr6 receipt sha256:")
    assert world.host.read_status(B, _CONTEXT, "success", digest) is True
    run = max(world.gh.runs)
    evidence = world.host.read_trusted_run(str(run))
    assert evidence["candidate_sha"] == B and evidence["receipt_digest"] == digest
    assert world.host.reconcile()[0].state == "idle"


def test_approved_multi_criterion_task_keeps_relevant_canonical_guidance(world, monkeypatch):
    from agent_os_execution_service import ckr6_github_bridge as bridge
    from ckr_v2_fixtures import notion_row

    body = (
        "## Acceptance criteria\n"
        "- [ ] Verify pagination cursors and quarantine retention.\n"
        "- [ ] Update dashboard navigation, keyboard shortcuts, publication typography, and deployment analytics.\n"
        "- [ ] Document notification templates, onboarding profiles, editorial calendars, and accessibility formatting.\n"
        "- [ ] Review onboarding recordings and accessibility theme metadata for exported videos.\n"
    )
    row = notion_row(87, title="Review bounded pagination", next_time="Verify pagination cursors and quarantine retention.")
    row["properties"]["Supporting Cases"] = {
        "type": "rich_text",
        "rich_text": [{
            "type": "text",
            "text": {"content": "Verify pagination cursors; Verify quarantine retention"},
        }],
    }
    read = []


    def read_page(query):
        read.append(query)
        return {"results": [row], "has_more": False, "next_cursor": None}

    monkeypatch.setattr(bridge, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read_page))
    world.gh.issue_body = body
    approval = world.proposal(issue_digest=issue_body_digest(body))
    world.authorize(approval)
    world.host.register(approval)
    receipt = world.cycle()
    assert receipt.head_sha == A
    proof = world.host.verify_completed(PR, A)
    assert proof.status == "sufficient"
    assert proof.selected_lesson_ids == ("LL-87",)
    assert len(read) == 1


def test_registered_head_a_then_signed_webhook_head_b_stays_exact_and_deduplicated(world):
    """The new trusted CLI seams reach the preexisting A/B producer lifecycle."""
    registered(world)
    first = world.host.reconcile_registered_pr(PR)
    assert (first.state, first.head_sha) == ("producer-dispatched", A)
    assert world.host.reconcile_registered_pr(PR).state == "idle"
    assert len(world.gh.dispatches) == 1
    assert world.run_producer().state == "awaiting-independent-aggregate"
    world.tick()
    assert world.host.reconcile()[0].state == "verified-current-head"

    world.gh.head = B
    world.tick()
    event = json.dumps({
        "action": "synchronize",
        "repository": {"full_name": REPO},
        "pull_request": {"number": PR, "head": {"sha": C}},
    }).encode()
    signature = "sha256=" + hmac.digest(WEBHOOK_SECRET, event, "sha256").hex()
    wake = world.host.receive_webhook(
        body=event, signature=signature, webhook_secret=WEBHOOK_SECRET)
    assert wake.state == "queued" and wake.head_sha == B
    repeat = world.host.receive_webhook(
        body=event, signature=signature, webhook_secret=WEBHOOK_SECRET)
    assert repeat.head_sha == B
    assert len(world.gh.dispatches) == 1
    assert world.run_producer().state == "awaiting-independent-aggregate"
    world.tick()
    published = world.host.reconcile()
    assert published[0].state == "verified-current-head"
    assert published[0].head_sha == B
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert sorted(world.gh.success_heads()) == [A, B]
    assert len(world.gh.comments) == 1  # owner original grant only


def test_concurrent_duplicate_wakes_reserve_only_one_producer_dispatch(world, monkeypatch):
    """Both workers observe due before either reserves; only one may dispatch."""
    registered(world)
    # Enqueue without invoking advance so the race is forced at the same head.
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=int(world.now[0].timestamp()))
    queue = world.host._dispatcher
    original_due = queue.due_stage
    both_read_due = Barrier(2)

    def synchronized_due(*, repository, pr_number, now):
        result = original_due(repository=repository, pr_number=pr_number, now=now)
        assert result == (A, "produce")
        both_read_due.wait(timeout=10)
        return result

    monkeypatch.setattr(queue, "due_stage", synchronized_due)
    now = int(world.now[0].timestamp())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: world.host.advance(PR, now=now), range(2)))
    assert sorted(out.state for out in outcomes) == ["idle", "producer-dispatched"]
    assert world.gh.dispatches == [{"ref": "main", "inputs": {"pr_number": str(PR)}}]
    assert original_due(repository=REPO, pr_number=PR, now=now) is None


@pytest.mark.parametrize("workers", [2, 5, 10, 20])
def test_parallel_independent_dispatch_connections_reserve_once(world, workers):
    """All connections observe due before racing the same protected SQLite row."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    barrier = Barrier(workers)

    def reserve(_):
        # Each worker owns a separate dispatcher and SQLite connection.
        queue = DurableHeadDispatcher(world.state / "heads.db")
        assert queue.due_stage(repository=REPO, pr_number=PR, now=now) == (A, "produce")
        barrier.wait(timeout=20)
        try:
            queue.record_dispatch(
                repository=REPO, pr_number=PR, head_sha=A,
                now=now, until=now + 1800, max_dispatches=10)
            return "reserved"
        except DispatchBlocked as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        decisions = list(pool.map(reserve, range(workers)))
    assert decisions.count("reserved") == 1
    assert decisions.count("ckr6-dispatch-already-dispatched") == workers - 1
    assert world.host._dispatcher.due_stage(repository=REPO, pr_number=PR, now=now) is None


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


def test_separate_processes_cannot_duplicate_dispatch(world):
    """Independent processes sharing the protected DB must agree on one intent."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    ctx = get_context("fork")
    workers = 5
    barrier, output = ctx.Barrier(workers), ctx.Queue()
    procs = [ctx.Process(
        target=_child_reserve_dispatch,
        args=(world.state / "heads.db", barrier, output, now),
    ) for _ in range(workers)]
    try:
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=30)
        assert all(proc.exitcode == 0 for proc in procs)
        decisions = [output.get(timeout=3) for _ in procs]
        assert decisions.count("reserved") == 1
        assert decisions.count("ckr6-dispatch-already-dispatched") == workers - 1
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)
        output.close()


def test_webhook_wake_and_duplicate_delivery_are_idempotent(world):
    registered(world)
    body = json.dumps({"action": "synchronize", "repository": {"full_name": REPO},
                       "pull_request": {"number": PR, "head": {"sha": D}}}).encode()
    sig = "sha256=" + hmac.digest(WEBHOOK_SECRET, body, "sha256").hex()
    for _ in range(2):
        out = world.host.receive_webhook(body=body, signature=sig, webhook_secret=WEBHOOK_SECRET)
        assert out.state == "queued" and out.head_sha == A  # live SHA, not event SHA
    assert len(world.gh.dispatches) == 1


# ------------------------------------------------- original authorization
def test_registration_without_owner_record_is_rejected(world):
    with pytest.raises(TaskApprovalBlocked, match="authorization-missing"):
        world.host.register(world.proposal())
    assert world.store.active_targets() == ()


def test_non_owner_record_cannot_authorize(world):
    approval = world.proposal()
    world.authorize(approval, author="mallory")
    with pytest.raises(TaskApprovalBlocked, match="authorization-missing"):
        world.host.register(approval)


def test_proposal_wider_than_owner_record_is_rejected(world):
    world.authorize(world.proposal())
    wider = world.proposal(allowed_paths=("src/a.py", "src/b.py", "src/outside.py"))
    with pytest.raises(TaskApprovalBlocked, match="ckr6-owner-authorization-"):
        world.host.register(wider)


def test_owner_revocation_stops_the_next_head(world):
    approval = registered(world)
    world.cycle()
    world.authorize(approval, active=False)  # owner's revocation record
    world.gh.head = B
    world.tick()
    assert [o.state for o in world.host.reconcile()] == ["withdrawn"]
    # no new work, and the earlier published result no longer reads as success
    assert world.gh.dispatches == [] and world.gh.success_heads() == []
    assert world.gh.statuses[A][0]["state"] == "failure"


def test_revocation_between_production_and_publication_blocks_result(world):
    approval = registered(world)
    world.host.reconcile()
    world.run_producer()
    world.authorize(approval, active=False)
    world.tick()
    world.host.reconcile()
    assert world.gh.success_heads() == []


# ------------------------------------------------------- head progression
def test_superseded_during_production_only_latest_head_is_accepted(world):
    registered(world)
    world.host.reconcile()

    def push_b():
        world.gh.on_pull_read = None
        world.gh.head = B
    calls = []
    world.gh.on_pull_read = lambda: (calls.append(1), len(calls) == 6 and push_b())
    blocked = world.run_producer()
    assert blocked.state == "blocked" and blocked.reason == "ckr6-direct-head-or-grant-changed"
    world.tick()
    world.cycle()
    assert world.gh.success_heads() == [B]


def test_stale_prior_head_receipt_is_never_published(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()          # receipt for A is stored
    world.gh.head = B             # B arrives before the aggregate runs
    world.tick()
    out = world.host.reconcile()  # enqueue B supersedes A, B producer requested
    assert [o.state for o in out] == ["producer-dispatched"] and out[0].head_sha == B
    assert world.gh.success_heads() == []
    world.run_producer()
    world.tick()
    world.host.reconcile()
    assert world.gh.success_heads() == [B]


@pytest.mark.parametrize("bad_head", [A, D], ids=["rewound", "divergent"])
def test_rewound_or_divergent_head_after_acceptance_is_rejected(world, bad_head):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.cycle()
    world.gh.head = bad_head
    world.tick()
    out = world.host.reconcile()
    assert [o.state for o in out] == ["blocked"]
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert world.gh.dispatches == []


def test_out_of_scope_head_is_never_accepted(world):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.cycle()
    world.gh.head = C  # touches src/outside.py
    world.tick()
    # Reject the broadened scope at the protected admission boundary, before
    # a producer workflow is dispatched or a pending status is minted.
    blocked = world.host.reconcile()
    assert [o.state for o in blocked] == ["blocked"]
    assert blocked[0].reason
    assert world.gh.dispatches == []
    assert C not in world.gh.statuses
    assert C not in world.gh.success_heads()
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


# ----------------------------------------------- producer evidence / retry
def test_failed_producer_run_is_reproduced_by_a_new_run(world):
    registered(world)
    world.host.reconcile()
    world.run_producer(conclusion="failure")
    world.tick()
    out = world.host.reconcile()
    assert out[0].state == "retry-pending" and out[0].reason == "ckr6-aggregate-producer-run-failed"
    world.tick(3600)
    world.cycle()
    assert world.gh.success_heads() == [A] and len(world.gh.runs) == 2


def test_in_progress_producer_run_is_retried_not_trusted(world):
    registered(world)
    world.host.reconcile()
    request = world.gh.dispatches.pop(0)
    run_id = world.gh.new_run()
    produced = []
    world.producer.produce(int(request["inputs"]["pr_number"]), run_id=run_id,
                           write_artifact=produced.append)
    world.tick()
    assert world.host.reconcile()[0].state == "retry-pending"
    world.gh.finish_run(run_id, "success", produced[0])
    world.tick(3600)
    assert world.host.reconcile()[0].state == "verified-current-head"


def test_tampered_artifact_is_rejected(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run = max(world.gh.runs)
    data = zipfile.ZipFile(io.BytesIO(world.gh.artifacts[run])).read("receipt.json")
    forged = data.replace(b'"not-needed"', b'"sufficient"', 1)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("receipt.json", forged)
    world.gh.artifacts[run] = buffer.getvalue()
    world.tick()
    out = world.host.reconcile()
    assert (out[0].state, out[0].reason) == ("blocked", "ckr6-aggregate-run-untrusted")
    assert world.gh.success_heads() == []


def test_pull_request_target_run_is_not_producer_evidence(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.gh.runs[max(world.gh.runs)]["event"] = "pull_request_target"
    world.tick()
    out = world.host.reconcile()
    assert (out[0].state, out[0].reason) == ("blocked", "ckr6-aggregate-run-untrusted")
    assert world.gh.success_heads() == []


def test_status_from_another_writer_does_not_count(world):
    registered(world)
    assert world.host.read_status(A, _CONTEXT, "success", "0" * 64) is False
    world.gh.statuses[A] = [{"context": _CONTEXT, "state": "success",
                             "description": "ckr6 receipt sha256:" + "0" * 64,
                             "creator": {"login": "mallory"}}]
    assert world.host.read_status(A, _CONTEXT, "success", "0" * 64) is False


def test_a_verified_head_is_refused_once_its_status_belongs_to_another_writer(world):
    from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateBlocked
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.host.verify_coding_head(PR, A)[0].head_sha == A
    for status in world.gh.statuses[A]:
        status["creator"] = {"login": "mallory"}
    with pytest.raises(AggregateBlocked, match="success-unconfirmed"):
        world.host.verify_coding_head(PR, A)


# ------------------------------------------------------- crash / restart
def test_crash_after_success_before_queue_completion_recovers_once(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()

    def crash(*_args, **_kwargs):
        raise SystemExit("worker killed after success status")
    monkeypatch.setattr(DurableHeadDispatcher, "completed", crash)
    with pytest.raises(SystemExit):
        world.host.reconcile()
    monkeypatch.undo()
    assert world.gh.success_heads() == [A]
    statuses = list(world.gh.statuses[A])

    world.tick(30)
    assert world.host.reconcile()[0].state == "idle"  # lease still held
    world.tick(600)  # lease expired: restart recovery
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.gh.statuses[A] == statuses  # no duplicate/downgrading status write
    assert world.host.reconcile()[0].state == "idle"


def test_restart_with_fresh_service_objects_continues(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    # Rebuild every object from the protected volume, as after a host reboot.
    read = world.host._transport
    intake = world.host._intake
    store = ProtectedApprovalState(world.state / "approvals.db", original_is_active=intake.original_is_active)
    fresh = service_mod.Ckr6AutonomyService(
        transport=read, status_transport=world.host._status, store=store,
        dispatcher=DurableHeadDispatcher(world.state / "heads.db"), intake=intake,
        approval_key=APPROVAL_KEY, receipt_key=RECEIPT_KEY, clock=world.host._clock,
        status_writer_login=WRITER, status_writer_id=WRITER_ID)
    assert fresh.reconcile()[0].state == "verified-current-head"
    assert world.gh.success_heads() == [A]


def test_missing_protected_store_is_not_an_empty_approval(world):
    registered(world)
    (world.state / "approvals.db").unlink()
    with pytest.raises(Exception, match="ckr6-protected-source-unavailable"):
        world.host.reconcile()
    assert world.gh.dispatches == []


def test_receipt_digest_binds_artifact_bytes(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run = max(world.gh.runs)
    data = zipfile.ZipFile(io.BytesIO(world.gh.artifacts[run])).read("receipt.json")
    payload = json.loads(data)["payload"]
    assert payload["head_sha"] == A and payload["producer_run_id"] == str(run)
    world.tick()
    world.host.reconcile()
    status = world.gh.statuses[A][0]["description"].removeprefix("ckr6 receipt sha256:")
    expected = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert status == expected  # the published status names exactly this artifact


def test_host_status_readback_pins_numeric_writer_id(world):
    world.gh.statuses[A] = [{
        "id": 1, "context": _CONTEXT, "state": "pending",
        "description": "ckr6 receipt sha256:" + "0" * 64,
        "creator": {"login": WRITER, "type": "Bot", "id": WRITER_ID},
    }]
    assert world.host.read_status(A, _CONTEXT, "pending", "0" * 64)
    world.gh.statuses[A][0]["creator"]["id"] = WRITER_ID + 1
    assert not world.host.read_status(A, _CONTEXT, "pending", "0" * 64)

def test_advisory_success_recovers_without_rewriting_after_cursor_interruption(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()

    def interrupt(*_args, **_kwargs):
        raise SystemExit("worker interrupted before cursor commit")

    monkeypatch.setattr(ProtectedApprovalState, "record_published_head", interrupt)
    with pytest.raises(SystemExit):
        world.host.reconcile()
    monkeypatch.undo()
    assert world.gh.success_heads() == [A]
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    observed = list(world.gh.statuses[A])

    world.tick(600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.store.snapshot(REPO, PR).latest_accepted_head == A
    assert world.gh.statuses[A] == observed


def test_independent_host_requires_run_revision_on_canonical_main(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    run_id = max(world.gh.runs)
    world.gh.runs[int(run_id)]["head_sha"] = B
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "blocked"
    assert outcome.reason == "ckr6-aggregate-run-untrusted"
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    assert world.gh.success_heads() == []


def test_head_superseded_during_refresh_does_not_complete_old_work(world, monkeypatch):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    observed = []

    def refresh(_pr, head):
        observed.append(head)
        world.gh.head = B

    monkeypatch.setattr(world.host, "_refresh_checks", refresh)
    result = world.host.reconcile()[0]
    assert observed == [A]
    assert (result.state, result.reason) == (
        "blocked", "ckr6-aggregate-approval-or-head-changed")
    assert B not in world.gh.success_heads()



@pytest.mark.parametrize("conclusion", [
    "action_required", "startup_failure", "cancelled", "skipped", "timed_out", None,
])
def test_non_runnable_gate_keeps_exact_head_pending_without_touching_actions(world, conclusion):
    registered(world)
    run = world.gh.check(GATE_FILE, A)
    run["conclusion"] = conclusion
    world.host.reconcile()
    world.run_producer()
    producer_runs = set(world.gh.runs)
    dispatches = list(world.gh.dispatches)
    world.tick()

    result = world.host.reconcile()[0]
    assert (result.state, result.reason) == ("retry-pending", "ckr6-aggregate-gate-run-not-runnable")
    assert world.gh.reruns == []
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)

    # A later runnable exact-head failure can resume the original publication;
    # it must not start a second producer or use a different head's run.
    run["conclusion"] = "failure"
    world.tick(600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.host.verify_completed(PR, A).head_sha == A
    assert [run_id for run_id, _ in world.gh.reruns] == [run["id"]]
    assert set(world.gh.runs) == producer_runs
    assert world.gh.dispatches == dispatches

def test_protected_reader_refuses_rewind_after_newer_completion(world):
    registered(world)
    world.cycle()
    assert world.host.verify_completed(PR, A).head_sha == A

    world.gh.head = B
    world.tick()
    world.cycle()
    writes = list(world.gh.writes)
    dispatches = list(world.gh.dispatches)

    assert world.host.verify_completed(PR, B).head_sha == B

    world.gh.head = A
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)
    with pytest.raises(ValueError, match="approval-or-head-changed"):
        world.host.verify_completed(PR, B)
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B
    assert world.gh.writes == writes
    assert world.gh.dispatches == dispatches


def test_protected_reader_refuses_pending_and_revoked_work(world):
    approval = registered(world)
    world.host.reconcile()
    with pytest.raises(ValueError, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)

    world.run_producer()
    world.tick()
    world.host.reconcile()
    world.authorize(approval, active=False)
    with pytest.raises(ValueError, match="revoked"):
        world.host.verify_completed(PR, A)


def test_protected_reader_does_not_accept_broken_producer_receipt(world):
    registered(world)
    world.cycle()
    world.gh.artifacts[max(world.gh.runs)] = b"unavailable bytes"
    with pytest.raises(ValueError, match="run-unavailable"):
        world.host.verify_completed(PR, A)


def test_protected_pilot_observes_completion_without_accepting_a_rewind(world, monkeypatch, tmp_path, capsys):
    from scripts import agent_os_trusted_status_publisher as pilot
    from agent_os_execution_service.ckr6_production import autonomous_cli

    registered(world)
    world.cycle()
    run = {
        "id": 12, "run_attempt": 1, "workflow_id": 123, "head_sha": A,
        "head_branch": "ckr6-work", "event": "pull_request", "status": "completed",
        "conclusion": "failure", "path": pilot.SOURCE_PATH, "repository": {"full_name": REPO},
    }
    ready = {"number": PR, "head": {"sha": A}}
    jobs = [{
        "run_id": 12, "run_attempt": 1, "name": name,
        "conclusion": "failure" if name == "Agent OS aggregate gate" else "success",
        "steps": [{"name": step, "conclusion": "success"}
                  for step in pilot.REQUIRED_STEPS.get(name, ())],
    } for name in pilot.JOBS]
    monkeypatch.setattr(pilot, "lookup_pr", lambda *_: ready)
    monkeypatch.setattr(pilot, "_current_pr", lambda *_: ready)
    monkeypatch.setattr(pilot, "latest_attempt", lambda *_: (12, 1))
    monkeypatch.setattr(pilot, "changed_paths", lambda *_: {"src/a.py"})
    monkeypatch.setattr(pilot, "jobs_for_attempt", lambda *_: jobs)
    monkeypatch.setenv("AGENT_OS_CKR6_AUTONOMY", "enabled")

    def build(_env, *, with_status_writer, verify_status_writer):
        assert not with_status_writer
        assert verify_status_writer
        return world.host

    monkeypatch.setattr(autonomous_cli, "build_service", build)
    event = tmp_path / "run-event.json"
    event.write_text(json.dumps({"workflow_run": run}))
    args = ["--repository", REPO, "--event", str(event), "--protected-ckr6-shadow"]
    writes = list(world.gh.writes)
    assert pilot.main(args) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "shadow-verified"
    assert world.gh.writes == writes

    world.gh.head = B
    world.tick()
    world.cycle()
    world.gh.head = A
    writes = list(world.gh.writes)
    assert pilot.main(args) == 1
    assert json.loads(capsys.readouterr().out)["state"] is None
    assert world.gh.writes == writes


def test_protected_reader_rechecks_head_after_final_state_read(world, monkeypatch):
    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    lookup = world.host._dispatcher.read_latest_completed_receipt
    reads = 0

    def rewind_after_final_read(**kwargs):
        nonlocal reads
        record = lookup(**kwargs)
        reads += 1
        if reads == 2:
            world.gh.head = A
        return record

    monkeypatch.setattr(world.host._dispatcher, "read_latest_completed_receipt",
                        rewind_after_final_read)
    with pytest.raises(ValueError, match="approval-or-head-changed"):
        world.host.verify_completed(PR, B)
    assert reads == 2
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


def test_cursor_remote_readback_does_not_hold_queue_writer(world, monkeypatch):
    import sqlite3

    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    record = ProtectedApprovalState.record_published_head
    acquired = []

    def checked_record(self, *args, verify_published, **kwargs):
        def readback():
            # No sleeps: another connection can briefly take the same SQLite
            # write lock that a second PR would need while provider I/O runs.
            with sqlite3.connect(world.host._dispatcher._file, timeout=0) as con:
                con.execute("BEGIN IMMEDIATE")
                acquired.append(True)
                con.rollback()
            return verify_published()

        return record(self, *args, verify_published=readback, **kwargs)

    monkeypatch.setattr(ProtectedApprovalState, "record_published_head", checked_record)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert acquired == [True]
    assert world.host.verify_completed(PR, A).head_sha == A


def test_busy_queue_at_cursor_commit_rolls_back_and_can_retry(world, monkeypatch):
    from contextlib import contextmanager
    import sqlite3

    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.tick()
    queue = world.host._dispatcher
    fence = queue.cursor_fence

    @contextmanager
    def busy_fence(claim):
        with sqlite3.connect(queue._file, timeout=0) as con:
            con.execute("BEGIN IMMEDIATE")
            with fence(claim):
                yield

    monkeypatch.setattr(queue, "cursor_fence", busy_fence)
    outcome = world.host.reconcile()[0]
    assert (outcome.state, outcome.reason) == (
        "retry-pending", "ckr6-aggregate-publication-unconfirmed")
    assert world.store.snapshot(REPO, PR).latest_accepted_head is None
    assert world.gh.success_heads() == [A]  # advisory only
    statuses = list(world.gh.statuses[A])
    monkeypatch.undo()
    world.tick(600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert world.gh.statuses[A] == statuses
    assert world.host.verify_completed(PR, A).head_sha == A

@pytest.mark.parametrize("change", ["missing", "pending", "wrong-receipt", "untrusted-writer"])
def test_protected_reader_requires_current_authenticated_status(world, change):
    registered(world)
    world.cycle()
    latest = world.gh.statuses[A][0]
    if change == "missing":
        world.gh.statuses.pop(A)
    elif change == "pending":
        latest["state"] = "pending"
    elif change == "wrong-receipt":
        latest["description"] = "ckr6 receipt sha256:" + "0" * 64
    else:
        latest["creator"]["id"] = 41898282
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-aggregate-success-unconfirmed"):
        world.host.verify_completed(PR, A)
    assert world.gh.writes == writes


def test_protected_reader_rechecks_base_after_status_readback(world, monkeypatch):
    registered(world)
    world.cycle()
    pull = world.gh.pull
    read_status = world.host.read_status

    def changed_base():
        result = pull()
        result["base"]["sha"] = "f" * 40
        return result

    def read_then_change_base(*args):
        confirmed = read_status(*args)
        monkeypatch.setattr(world.gh, "pull", changed_base)
        return confirmed

    monkeypatch.setattr(world.host, "read_status", read_then_change_base)
    with pytest.raises(ValueError, match="ckr6-aggregate-approval-or-head-changed"):
        world.host.verify_completed(PR, A)


def test_protected_reader_rechecks_issue_after_status_readback(world, monkeypatch):
    registered(world)
    world.cycle()
    assert world.host.verify_completed(PR, A).head_sha == A
    read_status = world.host.read_status

    def read_then_change_issue(*args):
        confirmed = read_status(*args)
        world.gh.issue_body += "\n- [ ] Additional approval criterion\n"
        return confirmed

    monkeypatch.setattr(world.host, "read_status", read_then_change_issue)
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-aggregate-approval-or-head-changed"):
        world.host.verify_completed(PR, A)
    assert world.gh.writes == writes


def test_protected_reader_rechecks_queue_after_final_provider_read(world, monkeypatch):
    registered(world)
    world.cycle()
    queue = world.host._dispatcher
    transport = world.host._transport
    lookup = queue.read_latest_completed_receipt
    read_pull = transport.read_pull
    reads = 0
    queued = []

    def count_completed_reads(**kwargs):
        nonlocal reads
        record = lookup(**kwargs)
        reads += 1
        return record

    def read_with_concurrent_successor(pr_number):
        pull = read_pull(pr_number)
        if reads == 2 and not queued:
            # Record a successor as the final provider read returns its snapshot.
            world.gh.head = B
            queued.append(B)
            assert queue.enqueue_current(
                transport=transport, repository=REPO, pr_number=PR,
                issue_number=ISSUE, now=int(world.now[0].timestamp())) == B
        return pull

    monkeypatch.setattr(queue, "read_latest_completed_receipt", count_completed_reads)
    monkeypatch.setattr(transport, "read_pull", read_with_concurrent_successor)
    writes = list(world.gh.writes)
    with pytest.raises(ValueError, match="ckr6-dispatch-head-not-latest-completed"):
        world.host.verify_completed(PR, A)
    assert queued == [B]
    assert world.gh.writes == writes


def test_trusted_admission_cli_requires_latest_protected_completion(world, monkeypatch, tmp_path, capsys):
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli

    registered(world)
    world.cycle()

    def build(_env, *, with_status_writer, verify_status_writer):
        assert not with_status_writer and verify_status_writer
        return world.host

    class Reader:
        def __init__(self, *, token_provider):
            pass

        def read_head_observed_at(self, *_args):
            return _ts(T0)

        def read_issue_comments(self, repository, issue):
            assert repository == REPO
            return list(world.gh.comments) if issue == ISSUE else []

    monkeypatch.setattr(cli, "build_service", build)
    monkeypatch.setattr(gate, "PaginatedIssueCommentReader", Reader)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled"}
    event = tmp_path / "event.json"

    def candidate(pull):
        event.write_text(json.dumps({"pull_request": pull}))

    def decide():
        writes = list(world.gh.writes)
        code = cli.main(["trusted-admission", "--event", str(event)], env=env)
        result = json.loads(capsys.readouterr().out)
        assert world.gh.writes == writes
        return code, result

    first = world.gh.pull()
    candidate(first)
    assert decide() == (0, gate.GateDecision(True, gate.ADMITTED, operation="issue-start",
                                             status="not-needed").as_dict())

    candidate(dict(first, body=f"Part of #{ISSUE + 1}"))
    code, result = decide()
    assert code == 1 and result["admitted"] is False

    world.gh.head = B
    world.tick()
    world.cycle()
    candidate(world.gh.pull())
    assert decide()[0] == 0

    world.gh.head = A
    candidate(first)
    code, result = decide()
    assert code == 1 and result["admitted"] is False
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


# ------------------------------------------- host-posted admission status
_ADMISSION = "agent-os/ckr6-admission"


def _admission_harness(world, monkeypatch, tmp_path, *, env=None):
    """Run ``publish-admission`` against FakeGitHub with the real writer path."""
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_production import autonomous_cli as cli

    built = []

    def build(_env, *, with_status_writer, verify_status_writer):
        built.append((with_status_writer, verify_status_writer))
        return world.host

    class Reader:
        def __init__(self, *, token_provider):
            pass

        def read_head_observed_at(self, *_args):
            return _ts(T0)

        def read_issue_comments(self, repository, issue):
            assert repository == REPO
            return list(world.gh.comments) if issue == ISSUE else []

    writers = []
    real_writer = cli._admission_writer

    def spy_writer(env_, *, head_sha):
        writer = real_writer(env_, head_sha=head_sha)
        writers.append(writer.head_sha)
        return writer

    monkeypatch.setattr(cli, "build_service", build)
    monkeypatch.setattr(cli, "UrllibHttpClient", lambda **_kw: world.gh)
    monkeypatch.setattr(cli, "_admission_writer", spy_writer)
    monkeypatch.setattr(gate, "PaginatedIssueCommentReader", Reader)
    env = env if env is not None else {
        "AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_STATUS_TOKEN": "status-token"}
    event = tmp_path / "admission-event.json"

    def run(pull):
        event.write_text(json.dumps({"pull_request": pull}))
        code = cli.main(["publish-admission", "--event", str(event)], env=env)
        return code, built, writers

    return run


def _admission_writes(world):
    return [(login, path) for login, path in world.gh.writes
            if path.startswith(f"/repos/{REPO}/statuses/")]


def _admission_rows(world, sha):
    return [row for row in world.gh.statuses.get(sha, []) if row["context"] == _ADMISSION]


def test_publish_admission_posts_success_on_the_exact_verified_head(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    before = _admission_writes(world)
    run = _admission_harness(world, monkeypatch, tmp_path)

    code, built, writers = run(world.gh.pull())
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert built == [(False, True)]  # the verifier is built without a status writer
    assert writers == [A]
    assert out["state"] == "published" and out["status_state"] == "success"
    assert out["head_sha"] == A and out["context"] == _ADMISSION
    rows = _admission_rows(world, A)
    assert len(rows) == 1
    assert rows[0]["state"] == "success"
    assert rows[0]["description"] == "ckr6 admitted: issue-start/not-needed"
    assert rows[0]["creator"]["login"] == WRITER
    new = _admission_writes(world)[len(before):]
    assert new == [(WRITER, f"/repos/{REPO}/statuses/{A}")]


def test_publish_admission_posts_failure_with_the_reason_code(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    run = _admission_harness(world, monkeypatch, tmp_path)

    world.gh.pr_body = f"Part of #{ISSUE + 7}"  # live binding matches the event
    code, _built, writers = run(world.gh.pull())
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert writers == [A]
    assert out["state"] == "published" and out["status_state"] == "failure"
    rows = _admission_rows(world, A)
    assert len(rows) == 1 and rows[0]["state"] == "failure"
    assert rows[0]["description"] == "ckr6 blocked: " + out["decision"]["reason_code"]


def test_publish_admission_link_removal_supersedes_success_and_drift_blocks(
        world, monkeypatch, tmp_path, capsys):
    """A1/A2 end to end: drift blocks success; a fresh link denial replaces it."""
    registered(world)
    world.cycle()
    run = _admission_harness(world, monkeypatch, tmp_path)
    assert run(world.gh.pull())[0] == 0
    capsys.readouterr()
    assert [row["state"] for row in _admission_rows(world, A)] == ["success"]

    evaluated = world.gh.pull()
    world.gh.pr_body = "no link"  # link removed after evaluation, same head
    code, _built, writers = run(evaluated)
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["reason"] == "ckr6-admission-binding-changed"
    assert [row["state"] for row in _admission_rows(world, A)] == ["success"]

    code, _built, writers = run(world.gh.pull())  # re-evaluated link denial
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["state"] == "published" and out["status_state"] == "failure"
    assert out["decision"]["reason_code"] == "ckr6-issue-link-missing"
    assert [row["state"] for row in _admission_rows(world, A)] == ["failure", "success"]


def test_publish_admission_posts_nothing_when_the_head_moved(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    evaluated = world.gh.pull()  # the event names head A ...
    world.gh.head = B  # ... and the agent pushes B before the host re-reads the PR
    before = list(world.gh.writes)
    run = _admission_harness(world, monkeypatch, tmp_path)

    code, _built, writers = run(evaluated)
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["state"] == "not-published"
    assert writers == []  # the writer credential is never even loaded
    assert world.gh.writes == before
    assert _admission_rows(world, A) == [] and _admission_rows(world, B) == []


def test_publish_admission_loads_the_writer_token_only_after_verification(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    log = []

    class RecordingEnv(dict):
        def get(self, key, default=None):
            if key == "AGENT_OS_CKR6_STATUS_TOKEN":
                log.append("writer-token")
            return super().get(key, default)

        def __getitem__(self, key):
            if key == "AGENT_OS_CKR6_STATUS_TOKEN":
                log.append("writer-token")
            return super().__getitem__(key)

    verify = world.host.verify_completed

    def recorded_verify(pr, head):
        log.append("verify")
        return verify(pr, head)

    def recorded_live(pr):
        log.append("live-head")
        return type(world.host).read_live_binding(world.host, pr)

    monkeypatch.setattr(world.host, "verify_completed", recorded_verify)
    monkeypatch.setattr(world.host, "read_live_binding", recorded_live)
    env = RecordingEnv({"AGENT_OS_CKR6_AUTONOMY": "enabled",
                        "AGENT_OS_CKR6_STATUS_TOKEN": "status-token"})
    run = _admission_harness(world, monkeypatch, tmp_path, env=env)

    assert run(world.gh.pull())[0] == 0
    capsys.readouterr()
    assert "verify" in log and log.count("writer-token") == 1
    assert log.index("writer-token") > max(i for i, e in enumerate(log) if e in ("verify", "live-head"))


def test_publish_admission_without_writer_token_is_a_config_error(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    before = list(world.gh.writes)
    run = _admission_harness(world, monkeypatch, tmp_path,
                             env={"AGENT_OS_CKR6_AUTONOMY": "enabled"})

    code, _built, _writers = run(world.gh.pull())
    out = json.loads(capsys.readouterr().out)
    assert code == 4
    assert out == {"state": "config-invalid", "reason": "agent_os_ckr6_status_token-missing"}
    assert world.gh.writes == before


def test_publish_admission_is_inert_without_the_autonomy_switch(world, monkeypatch, tmp_path, capsys):
    before = list(world.gh.writes)
    run = _admission_harness(world, monkeypatch, tmp_path,
                             env={"AGENT_OS_CKR6_STATUS_TOKEN": "status-token"})

    code, built, writers = run(world.gh.pull())
    assert code == 3 and json.loads(capsys.readouterr().out) == {"state": "disabled"}
    assert built == [] and writers == [] and world.gh.writes == before


def test_publish_admission_never_binds_an_unreadable_event(world, monkeypatch, tmp_path, capsys):
    registered(world)
    world.cycle()
    before = list(world.gh.writes)
    run = _admission_harness(world, monkeypatch, tmp_path)

    code, _built, writers = run({"number": PR})  # no head record
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["state"] == "not-published"
    assert out["reason"] == "ckr6-admission-event-invalid"
    assert writers == [] and world.gh.writes == before


def test_admission_writer_is_fixed_to_one_head():
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_production.admission_status import (
        CONTEXT, AdmissionStatusWriter, admission_status,
    )

    posted = []

    class Transport:
        def create_commit_status(self, sha, *, state, context, description):
            posted.append((sha, state, context, description))
            return len(posted)

    for bad in ("", "A" * 40, A[:-1], A + "0", None, 1):
        with pytest.raises(ValueError, match="ckr6-admission-head-invalid"):
            AdmissionStatusWriter(Transport(), head_sha=bad)
    writer = AdmissionStatusWriter(Transport(), head_sha=A)
    assert not hasattr(writer, "publish_for") and writer.head_sha == A
    writer.publish(gate.GateDecision(False, "x" * 400))
    writer.publish(gate.GateDecision(True, gate.ADMITTED, operation="issue-start", status="sufficient"))
    assert [p[:3] for p in posted] == [(A, "failure", CONTEXT), (A, "success", CONTEXT)]
    assert len(posted[0][3]) == 140 and posted[0][3].startswith("ckr6 blocked: x")
    assert posted[1][3] == "ckr6 admitted: issue-start/sufficient"
    assert admission_status(gate.GateDecision(True, gate.ADMITTED)) == (
        "success", "ckr6 admitted: none/n/a")


def test_gate_decide_returns_the_judged_head_and_main_output_is_unchanged(tmp_path, capsys):
    from agent_os_execution_service import ckr6_mutation_gate as gate

    event = tmp_path / "bad.json"
    event.write_text(json.dumps({"pull_request": {"number": PR}}))
    run = gate.decide(["--event", str(event), "--repository", REPO], env={})
    assert run.pr_number is None and run.head_sha is None
    assert run.decision.admitted is False and run.decision.reason_code == gate.EVENT_INVALID
    assert gate.main(["--event", str(event), "--repository", REPO], env={}) == 1
    assert json.loads(capsys.readouterr().out) == run.decision.as_dict()


def test_trusted_completion_cannot_override_manual_denial():
    from agent_os_execution_service import ckr6_mutation_gate as gate

    manual = gate.GateDecision(False, gate.BOUNDARY_BLOCKED)
    def unexpected(*args):
        pytest.fail("protected completion must not run after an explicit denial")

    assert gate.apply_direct_evidence(
        manual, env={"AGENT_OS_CKR6_AUTONOMY": "enabled"},
        repository=REPO, pr_number=PR, issue_number=ISSUE, head_sha=A,
        protected_completion=unexpected) == manual


# ---------------------------------------------------------------------------
# Protected CKR6 -> original Scheduler coding claim.  The FakeGitHub boundary
# makes these source-level regressions, not an installed provider canary.
# ---------------------------------------------------------------------------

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


def test_protected_coding_head_rechecks_original_owner_scope(world):
    approval = registered(world)
    world.cycle()
    proof, current = world.host.verify_coding_head(PR, A)
    assert current == approval
    assert proof.head_sha == A and proof.status in {"not-needed", "sufficient"}

    world.gh.head = B  # No next-head CKR6 evaluation yet.
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, A)
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, B)

    world.tick()
    world.cycle()
    assert world.host.verify_coding_head(PR, B)[0].head_sha == B
    world.authorize(approval, active=False)
    with pytest.raises(Exception):
        world.host.verify_coding_head(PR, B)


def test_protected_coding_continuation_uses_existing_scheduler_claim(world, tmp_path):
    from workflow_scheduler.models import TaskStatus
    from _scheduler_coding_worker_fixtures import verified_result
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    calls = []

    def invoke(bound):
        calls.append(bound.request_id)
        return verified_result(
            bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
        )

    try:
        outcome = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request,
            repository=repository, provider_invoke=invoke,
            verify_result=lambda *_: True,
        )
        assert outcome.status == "pass"
        assert calls == [request.request_id]
        assert repository.get_task(request.task_id).status is TaskStatus.COMPLETED
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request,
                repository=repository, provider_invoke=invoke,
                verify_result=lambda *_: True,
            )
        assert calls == [request.request_id]
    finally:
        repository.close()


def test_protected_coding_refuses_stale_and_revoked_heads_without_claim(world, tmp_path):
    from workflow_scheduler.models import TaskStatus
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    calls = []
    try:
        args = dict(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request,
            repository=repository, provider_invoke=lambda bound: calls.append(bound) or None,
            verify_result=lambda *_: True,
        )
        with pytest.raises(dispatch.CodingDispatchBlocked, match="head-unverified"):
            dispatch.run_verified_head_coding_stage(**args)
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT

        world.tick()
        world.cycle()
        world.authorize(approval, active=False)
        with pytest.raises(dispatch.CodingDispatchBlocked, match="head-unverified"):
            dispatch.run_verified_head_coding_stage(**args)
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
        assert calls == []
    finally:
        repository.close()


def test_protected_coding_rejects_unapproved_child_even_when_head_verified(world, tmp_path):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.models import TaskStatus

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path, approved=False)
    called = []
    try:
        with pytest.raises(dispatch.CodingDispatchBlocked, match="owner-approval-missing"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request,
                repository=repository,
                provider_invoke=lambda bound: called.append(bound) or None,
                verify_result=lambda *_: True,
            )
        assert called == []
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("phase", ("restart", "published"))
@pytest.mark.parametrize("scenario", (
    "acknowledged", "already-completed", "completion-error", "continuation-error", "launch-refused",
))
def test_post_proof_continuation_has_one_completion_and_claim_guard_path(
    monkeypatch, phase, scenario,
):
    """Restart and publish share post-proof sequencing but not success states."""
    host = object.__new__(service_mod.Ckr6AutonomyService)
    proof = object()
    seen = []
    host._on_verified_head = lambda _: True
    host._dispatcher = SimpleNamespace(due_stage=lambda **_: (
        None if phase == "restart" else (A, "publish")))
    host._transport = SimpleNamespace(read_pull=lambda _: {"head": {"sha": A}})
    host.verify_coding_head = lambda pr, sha: (proof, None)
    host._withdraw_if_revoked = lambda *_: None
    host._require_status_identity = lambda: None
    host._cycle_args = lambda pr, now: {}
    host._publish_lease = 60  # required by publish-stage run_once invocation
    host._refresh_checks = lambda *args: None

    def completed(pr, receipt):
        assert pr == PR and receipt is proof
        seen.append("complete")
        if scenario == "completion-error":
            raise RuntimeError("temporary completion failure")
        if scenario == "already-completed":
            return service_mod.ReconcileOutcome(PR, "qa-pending", A)
        return None

    def continue_coding(receipt):
        assert receipt is proof
        seen.append("continue")
        if scenario == "launch-refused":
            raise ValueError("ckr6-guidance-launch-refused: synthetic")
        if scenario == "continuation-error":
            raise RuntimeError("temporary callback failure")

    host._completed_coding = completed
    host._continue_coding = continue_coding
    monkeypatch.setattr(service_mod, "run_once", lambda **_: SimpleNamespace(
        state="verified-current-head", head_sha=A, reason=None))

    result = host.advance(PR, now=0)
    expected = {
        "acknowledged": "coding-continuation-reconciled"
            if phase == "restart" else "verified-current-head",
        "already-completed": "qa-pending",
        "completion-error": "completion-pending",
        "continuation-error": "coding-continuation-pending",
        "launch-refused": "coding-continuation-pending",
    }
    assert result.pr_number == PR
    assert result.state == expected[scenario]
    assert result.head_sha == A
    assert seen == (["complete"] if scenario in (
        "already-completed", "completion-error") else ["complete", "continue"])
    if scenario == "launch-refused":
        assert result.reason == "ckr6-guidance-launch-refused: synthetic"
    if scenario == "completion-error":
        assert result.reason == "ckr6-autonomy-completion-unconfirmed"
    if scenario == "continuation-error":
        assert result.reason == "ckr6-autonomy-coding-continuation-unconfirmed"


def test_host_wakes_coding_on_verified_head_and_reconciles_after_restart(world, tmp_path):
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard

    registered(world)
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    received = []

    def on_head(proof):
        received.append((proof.pr_number, proof.head_sha))
        if len(received) == 1:
            raise RuntimeError("coding service temporarily unavailable")
        return True

    world.host.install_continuation(
        on_verified_head=on_head,
        scheduler_claim_ready=scheduler_claim_guard(
            repository=repository, scheduler_claim=claim, worker_request=request,
        ),
        # Legacy coding-wake fixture; no task has completed here.
        completion=SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None),
    )
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert received == []
    world.run_producer()
    assert received == []
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "coding-continuation-pending"
    assert received == [(PR, A)]
    # Completion is still durably recorded and original worker claim has
    # not been consumed by the event; a later host tick wakes it again.
    resumed = world.host.reconcile()[0]
    assert resumed.state == "coding-continuation-reconciled"
    assert received == [(PR, A), (PR, A)]
    repository.close()


def test_host_never_wakes_coding_before_verified_ckr6_or_after_revocation(world, tmp_path):
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard

    approval = registered(world)
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    received = []
    def on_head(proof):
        received.append(proof)
        return True

    world.host.install_continuation(
        on_verified_head=on_head,
        scheduler_claim_ready=scheduler_claim_guard(
            repository=repository, scheduler_claim=claim, worker_request=request,
        ),
        # Legacy coding-wake fixture; no task has completed here.
        completion=SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None),
    )
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert received == []
    world.run_producer()
    assert received == []
    world.tick()
    outcome = world.host.reconcile()[0]
    assert outcome.state == "verified-current-head"
    assert len(received) == 1
    world.authorize(approval, active=False)
    world.tick()
    world.host.reconcile()
    assert len(received) == 1
    repository.close()


# Adversarial producer recovery: a lease timeout is not a failed workflow run.
def test_unreserved_producer_refuses_queued_head(world):
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO, pr_number=PR,
        issue_number=ISSUE, now=now)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-not-reserved"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)


def test_crashed_producer_cannot_reclaim_expired_dispatch(world, monkeypatch):
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    def crashed(**kwargs):
        raise SystemExit("simulated lost worker")
    monkeypatch.setattr(runner, "produce_direct_head", crashed)
    with pytest.raises(SystemExit, match="simulated lost worker"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)
    world.tick(3600)
    reconciled = world.host.reconcile()[0]
    assert (reconciled.state, reconciled.reason) == ("blocked", "ckr6-dispatch-producer-attempt-unconfirmed")
    assert len(world.gh.dispatches) == 1
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-attempt-unconfirmed"):
        world.producer.produce(PR, run_id=world.gh.new_run(),
                               write_artifact=lambda _: None)


def test_producer_local_error_does_not_clear_dispatch_intent(world, monkeypatch):
    """Preserve baseline test identity; known-local failure permits bounded retry."""
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    original = runner.produce_direct_head

    def fail_locally(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-direct-evaluation-unavailable")

    monkeypatch.setattr(runner, "produce_direct_head", fail_locally)
    out = world.producer.produce(PR, run_id=world.gh.new_run(),
                                 write_artifact=lambda _: None)
    assert (out.state, out.reason) == ("retry-pending", "ckr6-direct-evaluation-unavailable")
    with world.host._dispatcher._connect() as con:
        status, reservation, claims = con.execute(
            "SELECT status,dispatched_until,producer_claim_dispatch FROM head_attempts"
        ).fetchone()
    assert status == "pending" and reservation == 0 and claims == 1
    # Consume the first synthetic dispatch. A fresh reservation is required.
    world.gh.dispatches.clear()
    world.tick(3600)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 1
    monkeypatch.setattr(runner, "produce_direct_head", original)
    assert world.run_producer().state == "awaiting-independent-aggregate"


def test_a_refused_evaluation_is_asked_again_a_bounded_number_of_times(world, monkeypatch):
    """Evidence can be repaired, but a refusal never admits and never loops for ever."""
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)

    def refused(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-direct-evaluation-incomplete")

    monkeypatch.setattr(runner, "produce_direct_head", refused)
    runs = 0
    for _ in range(30):
        world.host.reconcile()
        if world.gh.dispatches:
            runs += 1
            assert world.run_producer("failure").state == "retry-pending"
        with pytest.raises(Exception):
            world.host.verify_coding_head(PR, A)
        world.tick(3600)
    assert runs == world.host._max_attempts and world.gh.success_heads() == []
    assert world.host.reconcile()[0].state == "blocked"


def test_unknown_producer_failure_keeps_dispatch_intent_blocked(world, monkeypatch):
    from agent_os_execution_service.ckr6_production import autonomous_runner as runner

    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"

    def fail_ambiguously(**kwargs):
        raise runner.DirectCkr6Blocked("ckr6-producer-run-ambiguous")

    monkeypatch.setattr(runner, "produce_direct_head", fail_ambiguously)
    out = world.producer.produce(PR, run_id=world.gh.new_run(),
                                 write_artifact=lambda _: None)
    assert out.state == "blocked"
    with world.host._dispatcher._connect() as con:
        status, reservation = con.execute(
            "SELECT status,dispatched_until FROM head_attempts"
        ).fetchone()
    assert status == "blocked" and reservation > 0
    world.tick(3600)
    assert world.host.reconcile()[0].state == "blocked"
    assert len(world.gh.dispatches) == 1


@pytest.mark.parametrize("mutation", ["new-head", "revoked-grant", "changed-criteria"])
def test_coding_launch_rechecks_currentness_after_durable_claim(
    world, tmp_path, monkeypatch, mutation
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.execution import Executor
    from workflow_scheduler.models import TaskStatus

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []
    original = Executor._execute_claimed
    def mutate_before_adapter(self, task, token):
        if mutation == "new-head":
            world.gh.head = C
        elif mutation == "revoked-grant":
            world.authorize(approval, active=False)
        else:
            world.gh.issue_body += "\n- [ ] Newly added criterion.\n"
        return original(self, task, token)
    monkeypatch.setattr(Executor, "_execute_claimed", mutate_before_adapter)
    try:
        result = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=repository,
            provider_invoke=lambda bound: launches.append(bound) or None,
            verify_result=lambda *_: True,
        )
        assert result.status != "pass"
        assert launches == []
        assert repository.get_task(request.task_id).status is not TaskStatus.COMPLETED
    finally:
        repository.close()



def test_versioned_dispatch_store_migrates_existing_legacy_rows(tmp_path):
    """Upgrade a real prior-schema store without re-authorizing old dispatches."""
    import sqlite3

    folder = tmp_path / "protected"
    folder.mkdir(mode=0o700)
    file = folder / "heads.db"
    with sqlite3.connect(file) as con:
        con.execute("""CREATE TABLE head_attempts(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            repository TEXT NOT NULL, pr_number INTEGER NOT NULL,
            head_sha TEXT NOT NULL, status TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            lease_until INTEGER NOT NULL DEFAULT 0,
            next_retry INTEGER NOT NULL DEFAULT 0,
            dispatched_until INTEGER NOT NULL DEFAULT 0,
            dispatches INTEGER NOT NULL DEFAULT 0,
            receipt BLOB,
            UNIQUE(repository, pr_number, head_sha))""")
        con.execute(
            """INSERT INTO head_attempts
               (repository, pr_number, head_sha, status, dispatched_until, dispatches)
               VALUES (?, ?, ?, 'pending', 100, 1)""",
            (REPO, PR, A),
        )
    file.chmod(0o600)
    queue = DurableHeadDispatcher(file)
    # A legacy dispatch might have been claimed before the upgrade, so it
    # remains an uncertain fenced intent rather than an "unclaimed" retry.
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-producer-attempt-unconfirmed"):
        queue.due_stage(repository=REPO, pr_number=PR, now=200)
    with sqlite3.connect(file) as con:
        cols = [row[1] for row in con.execute("PRAGMA table_info(head_attempts)")]
        assert "producer_claim_dispatch" in cols
        assert con.execute("PRAGMA user_version").fetchone()[0] == 2
        assert con.execute(
            "SELECT producer_claim_dispatch, dispatches, dispatched_until FROM head_attempts"
        ).fetchone() == (1, 1, 100)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-prior-dispatch-unconfirmed"):
        queue.record_dispatch(
            repository=REPO, pr_number=PR, head_sha=A,
            now=200, until=300, max_dispatches=10,
        )
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-already-exists"):
        queue.bootstrap()


def test_unsupported_dispatch_store_schema_fails_closed(tmp_path):
    import sqlite3

    folder = tmp_path / "protected"
    folder.mkdir(mode=0o700)
    file = folder / "heads.db"
    with sqlite3.connect(file) as con:
        con.execute("CREATE TABLE head_attempts(seq INTEGER PRIMARY KEY, unknown TEXT)")
    file.chmod(0o600)
    queue = DurableHeadDispatcher(file)
    with pytest.raises(DispatchBlocked, match="ckr6-dispatch-schema-unsupported"):
        queue.due_stage(repository=REPO, pr_number=PR, now=10)
    with sqlite3.connect(file) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 0
        assert [v[1] for v in con.execute("PRAGMA table_info(head_attempts)")] == ["seq", "unknown"]


def test_expired_unclaimed_dispatch_requires_operator_recovery_or_new_head(world):
    """Never retry a provider call of unknown acceptance on lease expiry."""
    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 1
    world.tick(3600)
    blocked = world.host.reconcile()[0]
    assert (blocked.state, blocked.reason) == (
        "blocked", "ckr6-dispatch-unclaimed-reconcile-required",
    )
    assert len(world.gh.dispatches) == 1
    # The authorized forward head fences the old one. Never revive head A.
    world.gh.head = B
    assert world.host.reconcile()[0].state == "producer-dispatched"
    assert len(world.gh.dispatches) == 2
    with world.host._dispatcher._connect() as con:
        rows = con.execute(
            "SELECT head_sha, status, dispatches FROM head_attempts ORDER BY seq"
        ).fetchall()
    assert rows == [(A, "superseded", 1), (B, "pending", 1)]


def test_coding_request_using_current_head_as_base_is_rejected(world, tmp_path):
    from dataclasses import replace
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from workflow_scheduler.models import TaskStatus

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    called = []
    try:
        wrong_base = replace(request, base_sha=B, request_id="")
        matching_claim = {**claim, "request_id": wrong_base.request_id}
        with pytest.raises(dispatch.CodingDispatchBlocked, match="worker-binding-mismatch"):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=matching_claim, worker_request=wrong_base,
                repository=repository,
                provider_invoke=lambda bound: called.append(bound),
                verify_result=lambda *_: True,
            )
        assert called == []
        assert repository.get_task(request.task_id).status is TaskStatus.DRAFT
    finally:
        repository.close()


@pytest.mark.parametrize("invalid_stage", ["no-guard", "missing-row", "blocked", "superseded"])
def test_completed_ckr6_cannot_wake_without_exact_scheduler_claim(
    world, tmp_path, invalid_stage,
):
    """A CKR6 receipt is evidence, never a replacement for Scheduler authority."""
    from agent_os_execution_service.ckr6_scheduler_dispatch import scheduler_claim_guard
    from workflow_scheduler.models import TaskStatus
    from workflow_scheduler.repository import SQLiteRepository

    registered(world)
    world.cycle()
    repository, request, claim = _protected_coding_fixture(
        world, tmp_path, head_sha=A,
    )
    callback_calls = []
    world.host._on_verified_head = lambda proof: callback_calls.append(proof) or True
    try:
        if invalid_stage == "no-guard":
            world.host._scheduler_claim_ready = None
        else:
            if invalid_stage == "missing-row":
                # The protected Scheduler volume may be replaced after a crash.
                repository.close()
                lost = tmp_path / "empty-scheduler"
                lost.mkdir(mode=0o700)
                repository = SQLiteRepository(str(lost / "tasks.sqlite"))
                (lost / "tasks.sqlite").chmod(0o600)
            elif invalid_stage == "blocked":
                task = repository.get_task(request.task_id)
                task.status = TaskStatus.CANCELLED
                assert repository.update_task(task)
            else:
                claim = {**claim, "head_sha": B}
            world.host._scheduler_claim_ready = scheduler_claim_guard(
                repository=repository, scheduler_claim=claim, worker_request=request,
            )
        assert world.host.verify_coding_head(PR, A)[0].head_sha == A
        outcome = world.host.reconcile()[0]
        assert outcome.state == "coding-continuation-pending"
        assert callback_calls == []
    finally:
        repository.close()


@pytest.mark.parametrize("mutation", ["new-head", "revoked-grant", "changed-criteria"])
def test_coding_result_is_not_accepted_after_provider_mutates_binding(
    world, tmp_path, mutation,
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from workflow_scheduler.models import TaskStatus

    approval = registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []

    def invoke(bound):
        launches.append(bound.request_id)
        if mutation == "new-head":
            world.gh.head = C
        elif mutation == "revoked-grant":
            world.authorize(approval, active=False)
        else:
            world.gh.issue_body += "\n- [ ] New scope requirement after provider launch."
        return verified_result(
            bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
        )

    try:
        outcome = dispatch.run_verified_head_coding_stage(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=repository,
            provider_invoke=invoke, verify_result=lambda *_: True,
        )
        assert outcome.status != "pass"
        assert launches == [request.request_id]
        task = repository.get_task(request.task_id)
        assert task.status is TaskStatus.RUNNING
        assert task.payload["external_execution_state"] == "dispatch_reserved"
        # No second execution can consume the same external launch permit.
        with pytest.raises(dispatch.CodingDispatchBlocked):
            dispatch.run_verified_head_coding_stage(
                service=world.host, pr_number=PR, head_sha=B,
                scheduler_claim=claim, worker_request=request, repository=repository,
                provider_invoke=invoke, verify_result=lambda *_: True,
            )
        assert launches == [request.request_id]
    finally:
        repository.close()


def test_interrupted_coding_stage_reconciles_original_claim_without_relaunch(
    world, tmp_path,
):
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    from _scheduler_coding_worker_fixtures import verified_result
    from workflow_scheduler.models import TaskStatus
    from workflow_scheduler.repository import SQLiteRepository

    registered(world)
    world.cycle()
    world.gh.head = B
    world.tick()
    world.cycle()
    repository, request, claim = _protected_coding_fixture(world, tmp_path)
    launches = []

    def lost_receipt(bound):
        launches.append(bound.request_id)
        raise RuntimeError("provider returned after caller lost reply")

    result = dispatch.run_verified_head_coding_stage(
        service=world.host, pr_number=PR, head_sha=B,
        scheduler_claim=claim, worker_request=request, repository=repository,
        provider_invoke=lost_receipt, verify_result=lambda *_: True,
    )
    assert result.status == "blocked"
    assert len(launches) == 1
    assert repository.get_task(request.task_id).status is TaskStatus.RUNNING
    path = repository.db_path
    repository.close()

    resumed = SQLiteRepository(path)
    try:
        def never_launch(_):
            pytest.fail("reconciliation must not invoke coding provider")
        options = dict(
            service=world.host, pr_number=PR, head_sha=B,
            scheduler_claim=claim, worker_request=request, repository=resumed,
            provider_invoke=never_launch, verify_result=lambda *_: True,
        )
        with pytest.raises(dispatch.CodingDispatchBlocked, match="reconciliation-required"):
            dispatch.run_verified_head_coding_stage(**options)
        assert resumed.get_task(request.task_id).status is TaskStatus.RUNNING

        reads = []
        def read_only(bound):
            reads.append(bound.request_id)
            return verified_result(
                bound, files_inspected=("src/b.py",), files_changed=("src/b.py",),
            )

        assert dispatch.run_verified_head_coding_stage(
            **options, read_result=read_only,
        ) is True
        assert reads == [request.request_id]
        assert launches == [request.request_id]
        assert resumed.get_task(request.task_id).status is TaskStatus.COMPLETED
        with pytest.raises(dispatch.CodingDispatchBlocked, match="task-unbound"):
            dispatch.run_verified_head_coding_stage(
                **options, read_result=read_only,
            )
        assert reads == [request.request_id]
    finally:
        resumed.close()


# ------------------------------------------- post-coding completion (#4254 P1)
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


def test_completed_coding_continues_to_qa_merge_closure_and_retirement(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    assert _states(world) == ["qa-pending"]  # COMPLETED task never re-enters coding
    assert _states(world) == ["qa-pending"]
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    assert _states(world) == ["awaiting-governed-merge"]
    assert len(ctx.staged) == 1 and ctx.launches == [ctx.launches[0]]
    # Governed merge happens outside the host; the issue is still open.
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    assert _states(world) == ["merged-closure-pending"]
    assert not ctx.audit_path.read_text()
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "completed"
    assert _states(world) == ["terminal-completed"]
    lines = _terminal_lines(ctx.audit_path)
    assert len(lines) == 1 and lines[0]["outcome"] == "terminal-completed"
    assert lines[0]["merged_head"] == B and lines[0]["merge_commit"] == MAIN
    assert lines[0]["qa_evidence_id"] == "qa-run:456.1:789"
    assert world.store.retired(REPO, PR) == (MAIN, lines[0]["terminal_id"])
    assert world.host.reconcile() == ()  # retired: out of the sweep, still not revoked
    assert world.store.read_active(REPO, PR) is not None
    assert ("agent-os-ckr6-status[bot]", f"/repos/{REPO}/issues/{ISSUE}") not in world.gh.writes
    assert len(ctx.launches) == 1
    ctx.repository.close()


def test_failed_independent_qa_requires_new_repair_approval(world, tmp_path):
    ctx = _completion_world(world, tmp_path, verdict="fail")
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["repair-task-approval-required"]
    assert len(ctx.staged) == 1 and len(ctx.launches) == 1  # no repair loop
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "completed"
    assert _states(world) == ["merged-qa-not-passed"]
    assert world.store.retired(REPO, PR) is None
    ctx.repository.close()


def test_unattributed_published_commit_never_reaches_qa(world, tmp_path):
    ctx = _completion_world(world, tmp_path, result_sha=C)
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["coding-output-unattributed"]
    assert ctx.staged == []
    ctx.repository.close()


def test_closed_unmerged_pr_is_not_retired(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    ctx.publish_qa()
    world.gh.pr_state = "closed"
    assert _states(world) == ["pr-closed-unmerged"]
    assert world.store.retired(REPO, PR) is None
    ctx.repository.close()


def test_crash_between_terminal_audit_and_retirement_recovers_once(world, tmp_path, monkeypatch):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedApprovalState

    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    world.gh.pr_state, world.gh.merge_commit = "closed", MAIN
    world.gh.issue_state, world.gh.issue_state_reason = "closed", "not_planned"
    original = ProtectedApprovalState.retire

    def crash(*_args, **_kwargs):
        raise RuntimeError("host killed after the audit write")

    monkeypatch.setattr(ProtectedApprovalState, "retire", crash)
    assert _states(world) == ["retry-pending"]
    assert world.store.retired(REPO, PR) is None
    monkeypatch.setattr(ProtectedApprovalState, "retire", original)
    assert _states(world) == ["terminal-closed-not_planned"]
    lines = _terminal_lines(ctx.audit_path)
    assert len(lines) == 2 and lines[0] == lines[1]  # at-least-once, same terminal id
    assert world.store.retired(REPO, PR) == (MAIN, lines[0]["terminal_id"])
    assert _states(world) == []
    ctx.repository.close()


def test_restarted_host_resumes_completion_without_recoding(world, tmp_path):
    ctx = _completion_world(world, tmp_path)
    _drive_to_published_b(world)
    assert _states(world) == ["qa-pending"]
    # Host restart: fresh service objects on the same protected volume.
    world.host = world.producer
    ctx.install(world.host)
    ctx.publish_qa()
    assert _states(world) == ["awaiting-governed-merge"]
    assert len(ctx.launches) == 1 and len(ctx.staged) == 1
    ctx.repository.close()


def test_continuation_can_be_installed_only_once(world):
    completion = SimpleNamespace(after_coding=lambda *_: None, terminal=lambda *_: None)
    world.host.install_continuation(
        on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: False,
        completion=completion)
    with pytest.raises(ValueError, match="already-installed"):
        world.host.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError):
        type(world.host).install_continuation(
            world.producer, on_verified_head=None, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError, match="completion-invalid"):
        world.producer.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True)
    with pytest.raises(TypeError, match="completion-invalid"):
        world.producer.install_continuation(
            on_verified_head=lambda _p: True, scheduler_claim_ready=lambda _p: True,
            completion=object())


def test_sweep_pages_past_one_hundred_targets_without_global_failure(world, monkeypatch):
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedApprovalState

    registered(world)
    permissive = ProtectedApprovalState(world.state / "approvals.db", original_is_active=lambda _r: True)
    for number in range(10000, 10150):
        permissive.publish_active(REPO, number, b"unrelated-installed-record")
    seen = []
    monkeypatch.setattr(world.host, "_reconcile_target",
                        lambda repository, pr, now: seen.append(pr) or service_mod.ReconcileOutcome(pr, "idle"))
    outcomes = world.host.reconcile()
    assert len(outcomes) == 151 and sorted(seen) == sorted({PR, *range(10000, 10150)})


@pytest.mark.parametrize("flag, error", [
    ("", None), ("disabled", None), ("on", "continuation-invalid"),
])
def test_continuation_loader_is_default_off(flag, error):
    from agent_os_execution_service.ckr6_production import autonomous_cli

    calls = []
    service = SimpleNamespace(_on_verified_head=None, _scheduler_claim_ready=None)
    env = {"AGENT_OS_CKR6_CONTINUATION": flag} if flag else {}
    if error is None:
        autonomous_cli._install_continuation(env, service)
        assert calls == []
    else:
        with pytest.raises(autonomous_cli.ConfigError, match=error):
            autonomous_cli._install_continuation(env, service)


@pytest.mark.parametrize("bindings, error", [
    ("missing-installation", "continuation-unavailable"),
    ("no-loader", "continuation-bindings-missing"),
    ("loader-installs-nothing", "continuation-not-installed"),
    ("installs-without-completion", "continuation-not-installed"),
    ("installs", None),
])
def test_enabled_continuation_requires_owner_installed_bindings(monkeypatch, bindings, error):
    from agent_os_execution_service import ckr6_actions_protected_host as protected
    from agent_os_execution_service.ckr6_production import autonomous_cli

    service = SimpleNamespace(_on_verified_head=None, _scheduler_claim_ready=None,
                              _completion=None)

    def install(target):
        target._on_verified_head = target._scheduler_claim_ready = lambda _p: True
        if bindings == "installs":
            target._completion = SimpleNamespace(
                after_coding=lambda *_: None, terminal=lambda *_: None)

    def load():
        if bindings == "missing-installation":
            raise protected.ProtectedHostBlocked("ckr6-host-installation-missing")
        if bindings == "no-loader":
            return SimpleNamespace()
        if bindings == "loader-installs-nothing":
            return SimpleNamespace(load_autonomous_continuation=lambda _s: None)
        return SimpleNamespace(load_autonomous_continuation=install)

    monkeypatch.setattr(protected, "_load_protected_host", load)
    env = {"AGENT_OS_CKR6_CONTINUATION": "enabled"}
    if error is None:
        autonomous_cli._install_continuation(env, service)
        assert callable(service._on_verified_head)
    else:
        with pytest.raises(autonomous_cli.ConfigError, match=error):
            autonomous_cli._install_continuation(env, service)

def test_reconcile_reports_orphaned_durable_queue_without_dispatch(world):
    # A queue row can survive a state restore while the independent approval
    # store no longer holds the original grant. Never silently skip that row.
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO,
        pr_number=PR, issue_number=ISSUE, now=now,
    )
    assert world.store.active_targets() == ()
    assert world.host._dispatcher.active_targets() == ((REPO, PR),)
    result = world.host.reconcile()
    assert len(result) == 1 and result[0].state == "blocked"
    assert world.gh.dispatches == []


def test_recovery_inventory_is_bounded_and_does_not_grant_approval(world):
    queue = world.host._dispatcher
    assert queue.active_targets() == ()
    with pytest.raises(DispatchBlocked, match="limit-invalid"):
        queue.active_targets(limit=0)

def test_expired_uncertain_dispatch_reservation_is_durable_after_restart(world):
    """Restart/lease expiry cannot authorize another producer dispatch."""
    registered(world)
    now = int(world.now[0].timestamp())
    world.host._dispatcher.enqueue_current(
        transport=world.host._transport, repository=REPO,
        pr_number=PR, issue_number=ISSUE, now=now,
    )
    world.host._dispatcher.record_dispatch(
        repository=REPO, pr_number=PR, head_sha=A,
        now=now, until=now + 30, max_dispatches=10,
    )
    world.tick(120)
    recovered = DurableHeadDispatcher(world.state / "heads.db")
    later = int(world.now[0].timestamp())
    with pytest.raises(DispatchBlocked, match="unclaimed-reconcile-required"):
        recovered.due_stage(repository=REPO, pr_number=PR, now=later)
    with pytest.raises(DispatchBlocked, match="prior-dispatch-unconfirmed"):
        recovered.record_dispatch(
            repository=REPO, pr_number=PR, head_sha=A,
            now=later, until=later + 30, max_dispatches=10,
        )
    assert world.gh.dispatches == []



def test_reconcile_paginates_orphaned_queue_targets_without_global_limit(world, monkeypatch):
    registered(world)
    queue = world.host._dispatcher
    entries = tuple((REPO, number) for number in range(20000, 20150))
    pages = {None: (entries[:100], entries[99]),
             entries[99]: (entries[100:], None)}
    monkeypatch.setattr(queue, "active_targets_page",
                        lambda *, after=None, limit=100: pages[after])
    seen = []
    monkeypatch.setattr(
        world.host, "_reconcile_target",
        lambda repository, pr, now: (
            seen.append((repository, pr)) or service_mod.ReconcileOutcome(pr, "blocked")
        ),
    )
    outcomes = world.host.reconcile()
    assert len(outcomes) == 151
    assert len(seen) == 151 and set(seen) == {(REPO, PR), *entries}
    assert world.gh.dispatches == []


def test_queue_recovery_cursor_validation_and_empty_page(world):
    queue = world.host._dispatcher
    assert queue.active_targets_page() == ((), None)
    with pytest.raises(DispatchBlocked, match="limit-invalid"):
        queue.active_targets_page(limit=0)
    with pytest.raises(DispatchBlocked, match="cursor-invalid"):
        queue.active_targets_page(after="not-a-cursor")


@pytest.mark.parametrize("source", ["approval", "dispatch"])
def test_reconcile_reports_prior_outcomes_when_inventory_page_fails(
        world, monkeypatch, capsys, source):
    from agent_os_execution_service.ckr6_production import autonomous_cli
    from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked

    registered(world)
    queue = world.host._dispatcher
    inventory = world.store if source == "approval" else queue
    cursor = (REPO, PR)
    error = ProtectedStateBlocked if source == "approval" else DispatchBlocked

    def fail_later_page(*, after=None):
        if after is None:
            return (cursor,), cursor
        assert after == cursor
        raise error("ckr6-internal-detail-must-not-be-emitted")

    monkeypatch.setattr(autonomous_cli, "build_service", lambda *_a, **_kw: world.host)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled"}
    with monkeypatch.context() as fault:
        fault.setattr(inventory, "active_targets_page", fail_later_page)
        exit_code = autonomous_cli.main(["reconcile"], env=env)

    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert exit_code == autonomous_cli._EXIT_BLOCKED
    assert records == [
        {"pr_number": PR, "state": "producer-dispatched", "head_sha": A, "reason": None},
        {"state": "inventory-incomplete", "reason": f"ckr6-{source}-inventory-unavailable"},
    ]
    assert len(world.gh.dispatches) == 1

    assert autonomous_cli.main(["reconcile"], env=env) == 0
    assert len(world.gh.dispatches) == 1


def test_reconcile_admission_auto_publishes_only_trusted_verified_head(monkeypatch, capsys):
    from agent_os_execution_service import ckr6_mutation_gate as gate
    from agent_os_execution_service.ckr6_production import autonomous_cli

    pull = {"number": PR, "state": "open", "head": {"sha": A, "ref": "branch",
            "repo": {"full_name": REPO}}, "body": f"Part of #{ISSUE}", "draft": True}
    observed = []
    writer_calls = []
    service = SimpleNamespace(
        _transport=SimpleNamespace(read_pull=lambda number: pull),
        read_live_binding=lambda number: (A, ISSUE, None),
        read_admission_status=lambda head: ("success", "ckr6 admitted: none/n/a"),
    )

    def decide(args, **kwargs):
        observed.append((args, kwargs["event_payload"]))
        return gate.GateRun(gate.GateDecision(True, gate.ADMITTED), PR, A, ISSUE)

    monkeypatch.setattr(gate, "decide", decide)
    monkeypatch.setattr(
        autonomous_cli, "_admission_writer",
        lambda env, *, head_sha: SimpleNamespace(
            publish=lambda decision: writer_calls.append(head_sha) or "success",
        ),
    )
    outcome = SimpleNamespace(pr_number=PR, state="verified-current-head", head_sha=A)
    assert autonomous_cli._reconcile_admission(
        service, {"AGENT_OS_CKR6_ADMISSION_RECONCILE": "enabled"}, (outcome,)
    ) == 0
    assert observed == [(["--repository", REPO], {"pull_request": pull})]
    assert writer_calls == [A]
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "published"
    assert report["head_sha"] == A


def test_reconcile_admission_never_loads_writer_when_head_moves(monkeypatch, capsys):
    from agent_os_execution_service.ckr6_production import autonomous_cli

    pull = {"number": PR, "state": "open", "head": {"sha": B}}
    service = SimpleNamespace(
        _transport=SimpleNamespace(read_pull=lambda number: pull),
        read_live_binding=lambda number: (B, ISSUE, None),
        read_admission_status=lambda head: None,
    )
    monkeypatch.setattr(
        autonomous_cli, "_admission_writer",
        lambda *args, **kwargs: pytest.fail("stale head loaded status writer"),
    )
    outcome = SimpleNamespace(pr_number=PR, state="verified-current-head", head_sha=A)
    assert autonomous_cli._reconcile_admission(
        service, {"AGENT_OS_CKR6_ADMISSION_RECONCILE": "enabled"}, (outcome,)
    ) == 1
    assert json.loads(capsys.readouterr().out)["state"] == "not-published"


def test_reconcile_admission_is_default_off_and_invalid_mode_fails_closed(capsys):
    from agent_os_execution_service.ckr6_production import autonomous_cli
    outcome = SimpleNamespace(pr_number=PR, state="verified-current-head", head_sha=A)
    assert autonomous_cli._reconcile_admission(None, {}, (outcome,)) == 0
    assert capsys.readouterr().out == ""
    with pytest.raises(autonomous_cli.ConfigError, match="admission_reconcile-invalid"):
        autonomous_cli._reconcile_admission(
            None, {"AGENT_OS_CKR6_ADMISSION_RECONCILE": "maybe"}, (outcome,),
        )

@pytest.mark.parametrize("failure", ("none", "status", "binding-changed", "dispatch"))
def test_produce_stage_preserves_reservation_status_and_dispatch_order(
    failure,
):
    """Synthetic host only: mutation proof of reservation/launch sequencing.

    A failed dispatch is ambiguous and must not release its reserved attempt;
    an unissued dispatch on a failed status/binding check must release it.
    """
    host = object.__new__(service_mod.Ckr6AutonomyService)
    calls = []
    stable_binding = object()
    conflicting_binding = object()
    binding_reads = []

    def binding(pr, head):
        assert (pr, head) == (PR, A)
        binding_reads.append(True)
        if failure == "binding-changed" and len(binding_reads) > 1:
            return conflicting_binding
        return stable_binding

    def reserve(**kwargs):
        calls.append(("reserve", kwargs))
        return "synthetic-reservation"

    def release(reservation, *, now):
        calls.append(("release", reservation, now))

    def status(head, *, state, context, description):
        calls.append(("status", head, state, context, description))
        if failure == "status":
            raise RuntimeError("synthetic status failure")

    def dispatch(workflow, *, ref, inputs):
        calls.append(("dispatch", workflow, ref, inputs))
        if failure == "dispatch":
            raise RuntimeError("synthetic ambiguous dispatch")

    host._dispatcher = SimpleNamespace(
        due_stage=lambda **kw: (A, "produce"),
        record_dispatch=reserve,
        _release_undispatched=release,
    )
    host._status = SimpleNamespace(create_commit_status=status)
    host._transport = SimpleNamespace(dispatch_workflow=dispatch)
    host._current_binding = binding
    host._require_status_identity = lambda: calls.append(("status-identity",))
    host._withdraw_if_revoked = lambda *_: None
    host._produce_lease = 75
    host._max_attempts = 3

    result = host.advance(PR, now=120)
    assert result.pr_number == PR
    assert calls[0] == ("status-identity",)
    assert calls[1] == ("reserve", {
        "repository": service_mod.GITHUB_REPOSITORY,
        "pr_number": PR,
        "head_sha": A,
        "now": 120,
        "until": 195,
        "max_dispatches": 3,
    })
    assert calls[2] == (
        "status", A, "pending", service_mod._CONTEXT,
        "ckr6 evaluation required",
    )
    if failure == "none":
        assert len(binding_reads) == 2
        assert calls[3] == ("dispatch", service_mod.PRODUCER_WORKFLOW_FILE,
                            "main", {"pr_number": str(PR)})
        assert len(calls) == 4
        assert (result.state, result.head_sha) == ("producer-dispatched", A)
    elif failure in ("status", "binding-changed"):
        assert not any(call[0] == "dispatch" for call in calls)
        assert calls[-1] == ("release", "synthetic-reservation", 120)
        assert result.reason == ("ckr6-autonomy-dispatch-binding-changed"
                                 if failure == "binding-changed"
                                 else "ckr6-autonomy-advance-unavailable")
        assert result.state in ("blocked", "retry-pending")
        assert (result.state == "blocked") is (failure == "binding-changed")
    else:
        assert len(binding_reads) == 2
        assert calls[3] == ("dispatch", service_mod.PRODUCER_WORKFLOW_FILE,
                            "main", {"pr_number": str(PR)})
        assert not any(call[0] == "release" for call in calls)
        assert result.state == "retry-pending"


@pytest.mark.parametrize("stage", ["restart", "publish"])
@pytest.mark.parametrize("revoked", [True, False])
def test_reverification_failure_preserves_head_and_withdrawal_scope(monkeypatch, stage, revoked):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    due = Mock(return_value=None if stage == "restart" else (A, "publish"))
    host._dispatcher = SimpleNamespace(due_stage=due)
    host._transport = Mock()
    host._transport.read_pull.return_value = {"head": {"sha": B}}
    host._on_verified_head = Mock()
    host.verify_coding_head = Mock(side_effect=ValueError("unverified"))
    withdrawn = service_mod.ReconcileOutcome(PR, "withdrawn", B)
    host._withdraw_if_revoked = Mock(return_value=withdrawn if revoked else None)
    host._require_status_identity = Mock()
    host._cycle_args = Mock(return_value={"clock": 3})
    host._publish_lease = 71
    host._refresh_checks = Mock()
    run = Mock(return_value=service_mod.ReconcileOutcome(PR, "verified-current-head", C))
    monkeypatch.setattr(service_mod, "run_once", run)

    result = host.advance(PR, now=17)
    due.assert_called_once_with(repository=service_mod.GITHUB_REPOSITORY, pr_number=PR, now=17)
    host._on_verified_head.assert_not_called()
    if stage == "restart":
        host._transport.read_pull.assert_called_once_with(PR)
        host.verify_coding_head.assert_called_once_with(PR, B)
        host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)
        assert result == (withdrawn if revoked else service_mod.ReconcileOutcome(PR, "idle"))
        run.assert_not_called()
    else:
        host._cycle_args.assert_called_once_with(PR, 17)
        callback = run.call_args.kwargs["after_publish"]
        run.assert_called_once_with(clock=3, stage="publish", trusted_run_id="0",
                                    lease_seconds=71, after_publish=callback)
        callback(B)
        host._refresh_checks.assert_called_once_with(PR, B)
        host.verify_coding_head.assert_called_once_with(PR, C)
        host._withdraw_if_revoked.assert_not_called()
        assert result == service_mod.ReconcileOutcome(
            PR, "coding-continuation-pending", C, "ckr6-autonomy-coding-continuation-unconfirmed")


@pytest.mark.parametrize("state", ["blocked", "retry-pending", "verified-current-head"])
def test_publish_without_continuation_only_checks_withdrawal_for_failed_states(monkeypatch, state):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    host._dispatcher = SimpleNamespace(due_stage=lambda **kw: (A, "publish"))
    host._require_status_identity = Mock()
    host._cycle_args = Mock(return_value={})
    host._publish_lease = 60
    host._on_verified_head = None
    host._withdraw_if_revoked = Mock(return_value=None)
    outcome = service_mod.ReconcileOutcome(PR, state, B, "specific-reason")
    monkeypatch.setattr(service_mod, "run_once", lambda **kw: outcome)
    assert host.advance(PR, now=3) == outcome
    if state == "verified-current-head":
        host._withdraw_if_revoked.assert_not_called()
    else:
        host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)


@pytest.mark.parametrize("error", [service_mod.ProtectedStateBlocked, service_mod.TaskApprovalBlocked,
                                   service_mod.DispatchBlocked])
def test_advance_blocked_preserves_reason_and_withdrawal_target(error):
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    reason = "ckr6-policy-blocked"
    host._dispatcher = SimpleNamespace(due_stage=Mock(side_effect=error(reason)))
    host._withdraw_if_revoked = Mock(return_value=None)
    assert host.advance(PR, now=1) == service_mod.ReconcileOutcome(PR, "blocked", None, reason)
    host._withdraw_if_revoked.assert_called_once_with(service_mod.GITHUB_REPOSITORY, PR)


@pytest.mark.parametrize("pr_number", [PR, PR + 1])
@pytest.mark.parametrize("idle_path", ["no-continuation", "already-dispatched"])
def test_advance_idle_preserves_exact_pr_identity_without_widening_authority(
    pr_number, idle_path,
):
    """A no-op is scoped to its original PR, not an unidentified global idle."""
    from unittest.mock import Mock

    host = object.__new__(service_mod.Ckr6AutonomyService)
    if idle_path == "no-continuation":
        host._dispatcher = SimpleNamespace(due_stage=Mock(return_value=None))
        host._on_verified_head = None
    else:
        host._dispatcher = SimpleNamespace(
            due_stage=Mock(
                side_effect=service_mod.DispatchBlocked(
                    "ckr6-dispatch-already-dispatched"
                )
            )
        )
        host._withdraw_if_revoked = Mock()

    result = host.advance(pr_number, now=29)

    host._dispatcher.due_stage.assert_called_once_with(
        repository=service_mod.GITHUB_REPOSITORY, pr_number=pr_number, now=29
    )
    assert result == service_mod.ReconcileOutcome(pr_number, "idle")
    assert result.pr_number == pr_number
    assert result.head_sha is None
    assert result.reason is None
    if idle_path == "already-dispatched":
        host._withdraw_if_revoked.assert_not_called()
