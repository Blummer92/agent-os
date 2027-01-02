"""Test-only GitHub REST API simulator for CKR6 production tests.

It answers the REST endpoints the production ``GitHubRestTransport`` uses, at
the HTTP layer (method, path, headers, JSON bytes). The CKR6 producer runs the
REAL bridge (parse_envelope -> classify_envelope -> _execute_with_read_route ->
serialize_ckr6_result_comment) with the canonical Notion read adapter fed at
its HTTP seam. It can be used in-process (``SimHttpClient``) or behind a real
loopback TLS server (``route`` + ``tests.ckr6_tls_server.tls_server``).
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_production.http import HttpResponse
from agent_os_execution_service.ckr6_producer_attestation import WORKFLOW_FILE, build_attestation

from ckr_v2_fixtures import PagedNotion, iso, read_route

OWNER_LOGIN, OWNER_ID = "Blummer92", 32861845
REPO = bridge.GITHUB_REPOSITORY
API = "https://api.github.com"


class GitHubApiSim:
    def __init__(self, clock: Callable[[], datetime], *, notion: PagedNotion | None, token: str = "ghs_test_token",
                 issues: tuple[int, ...] = (4026,), producer_delay_s: float = 40.0) -> None:
        self.clock = clock
        self.notion = notion
        self.token = token
        self.producer_delay_s = producer_delay_s
        self.producer_enabled = True
        self.lock = threading.RLock()
        self.issues = {n: {"state": "open", "updated_at": iso(clock())} for n in issues}
        self.comments: list[dict[str, Any]] = []
        self.pending: list[tuple[datetime, dict[str, Any]]] = []
        self.next_id = 8_000_000_000
        self.next_run_id = 10_000_000_000
        self.producer_workflow_runs: list[dict[str, Any]] = []
        self.producer_job_results: dict[int, list[dict[str, Any]]] = {}
        self.requests: list[tuple[str, str]] = []
        self.posts = 0
        self.fail_next: dict[str, int] = {}  # route-name -> HTTP status for the next call
        self.tamper: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None
        self.authenticated_actor = {"id": OWNER_ID, "login": OWNER_LOGIN}
        self.pulls: dict[int, dict[str, Any]] = {}
        self.workflow_runs: list[dict[str, Any]] = []
        self.artifacts = {}
        self.producer_runs: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- records
    def _record(self, issue: int, body: str, login: str, uid: int, created: datetime,
                app: str | None = None) -> dict[str, Any]:
        self.next_id += 1
        cid = self.next_id
        rec = {"id": cid, "body": body,
               "user": {"login": login, "id": uid, "type": "Bot" if login.endswith("[bot]") else "User"},
               "created_at": iso(created), "updated_at": iso(created),
               "issue_url": f"{API}/repos/{REPO}/issues/{issue}",
               "html_url": f"https://github.com/{REPO}/issues/{issue}#issuecomment-{cid}",
               "author_association": "OWNER" if login == OWNER_LOGIN else "NONE", "_issue": issue}
        if app:
            rec["performed_via_github_app"] = {"slug": app}
        return rec

    def add_comment(self, issue: int, body: str, *, login: str = OWNER_LOGIN, uid: int = OWNER_ID,
                    app: str | None = None, created: datetime | None = None) -> dict[str, Any]:
        with self.lock:
            rec = self._record(issue, body, login, uid, created or self.clock(), app)
            self.comments.append(rec)
            self.issues[issue]["updated_at"] = rec["created_at"]
            return rec

    def _produce(self, request_rec: dict[str, Any]) -> str:
        payload = bridge._command_payload(request_rec["body"][len(bridge.COMMAND_PREFIX):])  # as production
        envelope = bridge.parse_envelope(payload)
        required = bool(bridge.classify_envelope(envelope)["retrieval_required"])
        route = read_route(self.notion) if required and self.notion is not None else None
        result = bridge._execute_with_read_route(envelope, retrieval_required=required, route=route)
        self.producer_runs.append({"status": result.get("status"), "selected": result.get("selected_lesson_ids")})
        return bridge.serialize_ckr6_result_comment(result, request_comment_id=request_rec["id"])

    def flush(self) -> None:
        with self.lock:
            now = self.clock()
            due = sorted([p for p in self.pending if p[0] <= now], key=lambda p: p[0])
            self.pending = [p for p in self.pending if p[0] > now]
            for when, req in due:
                try:
                    body = self._produce(req)
                except Exception:  # noqa: BLE001 - a failed workflow posts nothing
                    continue
                posted = self.add_comment(req["_issue"], body, login=bridge.CKR6_PRODUCER_LOGIN,
                                 uid=bridge.CKR6_PRODUCER_ACCOUNT_ID, app="github-actions", created=when)

                result = bridge.parse_ckr6_result_comment(body)
                result.pop("request_comment_id")
                # A GitHub request comment is NOT a workflow execution ID.
                self.next_run_id += 1
                run = self.next_run_id
                raw = json.dumps(result).encode()
                proof = build_attestation(
                    {"action": "created", "issue": {"number": req["_issue"]},
                     "repository": {"full_name": REPO}, "comment": req}, raw,
                    env={"GITHUB_REPOSITORY": REPO, "GITHUB_EVENT_NAME": "issue_comment",
                         "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": str(run), "GITHUB_RUN_ATTEMPT": "1",
                         "GITHUB_WORKFLOW_REF": f"{REPO}/{WORKFLOW_FILE}@refs/heads/main"},
                    posted_comment_id=posted["id"])
                self.artifacts[run] = {"producer-attestation.json": json.dumps(proof).encode(), "result.json": raw}
                self.producer_workflow_runs.append({
                    "id": run, "run_attempt": 1, "repository": {"full_name": REPO},
                    "actor": {"id": OWNER_ID}, "path": WORKFLOW_FILE,
                    "event": "issue_comment", "head_branch": "main",
                    "status": "completed", "conclusion": "success",
                    "created_at": req["created_at"],
                })
                self.producer_job_results[run] = [{
                    "name": "Execute finite CKR6 request", "run_attempt": 1,
                    "status": "completed", "conclusion": "success",
                }]

    def install_actions_reads(self, transport):
        """Use run-owned, page-filtered Actions metadata and bounded artifacts."""
        def runs(workflow, params):
            assert workflow == "agent-os-ckr6.yml"
            interval = params.get("created")
            if interval is not None:
                lower, upper = (datetime.fromisoformat(value.replace("Z", "+00:00"))
                                for value in interval.split("..", 1))

            def inside_window(row):
                if interval is None:
                    return True
                created = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
                return lower <= created <= upper

            rows = [dict(row) for row in self.producer_workflow_runs
                    if (params.get("event") is None or row.get("event") == params["event"])
                    and (params.get("branch") is None or row.get("head_branch") == params["branch"])
                    and inside_window(row)]
            rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
            count = len(rows)
            page, size = int(params.get("page", 1)), int(params.get("per_page", 30))
            if page < 1 or not 1 <= size <= 100:
                raise ValueError("invalid workflow run pagination")
            return {"total_count": count, "workflow_runs": rows[(page - 1) * size:page * size]}

        def artifact(run, *, name, member, max_bytes):
            run_id = int(run)
            item = next((r for r in self.producer_workflow_runs if r["id"] == run_id), None)
            if item is None or member not in {"producer-attestation.json", "result.json"}:
                raise OSError("producer artifact unavailable")
            kind = "proof" if member == "producer-attestation.json" else "result"
            if name != f"agent-os-ckr6-{kind}-{run_id}-{item['run_attempt']}":
                raise OSError("producer artifact identity mismatch")
            data = self.artifacts.get(run_id, {}).get(member)
            if type(data) is not bytes or type(max_bytes) is not int or max_bytes < 0 or len(data) > max_bytes:
                raise OSError("producer artifact unavailable or oversized")
            return data

        def jobs(run, *, attempt=None):
            run_id = int(run)
            item = next((r for r in self.producer_workflow_runs if r["id"] == run_id), None)
            if item is None or (attempt is not None and
                                (type(attempt) is not int or attempt != item["run_attempt"])):
                return []
            return [dict(job) for job in self.producer_job_results.get(run_id, [])]

        transport.list_workflow_runs = runs
        transport.list_run_jobs = jobs
        transport.download_run_artifact = artifact

    @staticmethod
    def public(rec: Mapping[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps({k: v for k, v in rec.items() if not k.startswith("_")}))

    # ------------------------------------------------------------------ HTTP
    def handle(self, method: str, url: str, headers: Mapping[str, str], body: bytes) -> tuple[int, dict, bytes]:
        parts = urlsplit(url)
        path, query = parts.path, parse_qs(parts.query)
        with self.lock:
            self.requests.append((method, path))
            lower = {k.lower(): v for k, v in headers.items()}
            if lower.get("authorization") != "Bearer " + self.token:
                return self._json(401, {"message": "Bad credentials"})
            if method == "GET" and path == "/user":
                return self._json(200, self.authenticated_actor)
            segs = path.strip("/").split("/")
            if segs[:3] != ["repos", *REPO.split("/")]:
                return self._json(404, {"message": "Not Found"})
            rest = segs[3:]
            name = None
            if len(rest) == 2 and rest[0] == "issues" and rest[1].isdigit() and method == "GET":
                name = "read_issue"
            elif len(rest) == 3 and rest[0] == "issues" and rest[2] == "comments":
                name = "post" if method == "POST" else "list"
            elif len(rest) == 3 and rest[:2] == ["issues", "comments"] and method == "GET":
                name = "get_comment"
            elif len(rest) == 2 and rest[0] == "pulls" and rest[1].isdigit() and method == "GET":
                name = "read_pull"
            elif rest == ["actions", "runs"] and method == "GET":
                name = "read_actions"
            if name is None:
                return self._json(404, {"message": "Not Found"})
            forced = self.fail_next.pop(name, None)
            if forced is not None:
                return self._json(forced, {"message": "forced"}, {"x-ratelimit-remaining": "0"} if forced == 403 else None)
            if name == "read_pull":
                pull = self.pulls.get(int(rest[1]))
                return self._json(200, pull) if pull is not None else self._json(404, {})
            if name == "read_actions":
                page = int(query.get("page", ["1"])[0])
                size = int(query.get("per_page", ["30"])[0])
                if page < 1 or not 1 <= size <= 100:
                    return self._json(422, {"message": "Invalid workflow pagination"})
                window = query.get("created", [None])[0]
                if window is not None:
                    lower, upper = (datetime.fromisoformat(value.replace("Z", "+00:00"))
                                    for value in window.split("..", 1))
                rows = []
                for run in self.workflow_runs:
                    if any(query.get(field, [None])[0] not in (None, run.get(key))
                           for field, key in (("head_sha", "head_sha"), ("event", "event"),
                                              ("branch", "head_branch"))):
                        continue
                    if window is not None:
                        created = run.get("created_at")
                        if type(created) is not str or not (lower <= datetime.fromisoformat(
                                created.replace("Z", "+00:00")) <= upper):
                            continue
                    rows.append(run)
                return self._json(200, {"total_count": len(rows),
                                        "workflow_runs": rows[(page - 1) * size:page * size]})
            if name == "read_issue":
                self.flush()
                issue = int(rest[1])
                if issue not in self.issues:
                    return self._json(404, {"message": "Not Found"})
                count = sum(1 for c in self.comments if c["_issue"] == issue)
                return self._json(200, {"number": issue, "url": f"{API}/repos/{REPO}/issues/{issue}",
                                        "html_url": f"https://github.com/{REPO}/issues/{issue}",
                                        "state": self.issues[issue]["state"], "comments": count,
                                        "updated_at": self.issues[issue]["updated_at"]})
            if name == "post":
                issue = int(rest[1])
                text = json.loads(body.decode())["body"]
                self.posts += 1
                rec = self.add_comment(issue, text)
                if self.producer_enabled and text.startswith(bridge.COMMAND_PREFIX):
                    self.pending.append((self.clock() + timedelta(seconds=self.producer_delay_s), rec))
                return self._json(201, self.public(rec))
            if name == "list":
                self.flush()
                issue = int(rest[1])
                per_page = int(query.get("per_page", ["30"])[0])
                page = int(query.get("page", ["1"])[0])
                items = [self.public(c) for c in self.comments if c["_issue"] == issue]
                batch = items[(page - 1) * per_page: page * per_page]
                if self.tamper:
                    batch = [self.tamper("list", item) for item in batch]
                return self._json(200, batch)
            cid = int(rest[2])
            for c in self.comments:
                if c["id"] == cid:
                    rec = self.public(c)
                    if self.tamper:
                        rec = self.tamper("get_comment", rec)
                    return self._json(200, rec)
            return self._json(404, {"message": "Not Found"})

    @staticmethod
    def _json(status: int, payload: object, headers: dict | None = None) -> tuple[int, dict, bytes]:
        return status, {"Content-Type": "application/json", **(headers or {})}, json.dumps(payload).encode()

    def route(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        """Adapter for ``tls_server`` (path includes the query string)."""
        return self.handle(method, API + path, headers, body)


class SimHttpClient:
    """In-process HttpClient at the HTTP seam (no sockets)."""

    def __init__(self, sim: GitHubApiSim) -> None:
        self.sim = sim

    def request(self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None = None) -> HttpResponse:
        status, hdrs, data = self.sim.handle(method, url, headers, body or b"")
        return HttpResponse(status, {k.lower(): v for k, v in hdrs.items()}, data)


class LoopbackRewrite:
    """Route https://api.github.com through a real HttpClient to a loopback TLS server."""

    def __init__(self, inner, base_url: str) -> None:
        self.inner, self.base = inner, base_url

    def request(self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None = None) -> HttpResponse:
        assert url.startswith(API + "/")
        return self.inner.request(method, self.base + url[len(API):], headers=headers, body=body)
