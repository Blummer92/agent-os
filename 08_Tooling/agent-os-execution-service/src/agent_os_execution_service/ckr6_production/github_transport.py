"""Production GitHub REST transport for the trusted CKR6 host and gateway.

It satisfies both callers that previously only had in-memory fakes:

* ``ckr6_model_gateway.admission.GitHubTransport`` (post / independent GET /
  complete list) for ``Ckr6Admitter``;
* the four task-start connector calls (fresh issue read, one owner comment,
  independent readback, bounded canonical comment pages).

Guarantees
  * one repository only; issue and comment IDs must be positive ints;
  * the token is read from ``GITHUB_TOKEN`` in the trusted process for each
    request and is never stored on the object, logged, returned, or placed in
    an exception (``repr`` shows nothing about it);
  * comment creation is a single POST that is never retried; any failure is
    an uncertain write that the caller must treat as terminal;
  * readback is always an independent GET by ID, never the POST response;
  * listing walks at most ``_MAX_COMMENT_PAGES`` pages of 100 and fails closed
    when completeness cannot be shown;
  * rate limits, 5xx, timeouts and malformed bodies are bounded failures with
    a finite ``reason_code``; nothing is retried here.

Content checks (actor, ``created_at == updated_at``, clock skew, reread hash)
stay in ``Ckr6Admitter`` and ``observe_task_start``; this transport only proves
that what they check came from an authenticated GitHub read.
"""
from __future__ import annotations

import io
import json
import os
import re
import zipfile
from typing import Any, Callable, Mapping, NamedTuple
from urllib.parse import urlencode, urlsplit

from ..ckr6_github_reader import _COMMENT_PAGE_SIZE, _MAX_COMMENT_PAGES, read_bounded_comment_pages
from ..ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID,
    PaginatedIssueCommentReader, _HEAD_SHA_RE, _linked_issue_from_pr_body,
)
from ..ckr6_task_start import RequestWriteNotAttempted
from .http import HttpClient, HttpTransportError

GITHUB_API_BASE_URL = "https://api.github.com"
_USER_AGENT = "agent-os-ckr6-production"
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
_WORKFLOW_FILE = re.compile(r"[A-Za-z0-9_.-]+\.ya?ml")
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
# Hosts GitHub uses for the signed, short-lived artifact download redirect.
_ARTIFACT_HOST_SUFFIXES = (".blob.core.windows.net", ".actions.githubusercontent.com")
_STATUS_STATES = frozenset({"pending", "success", "failure", "error"})
_REVIEW_PAGE_SIZE = 100
_MAX_REVIEW_PAGES = 20  # 2000 reviews; beyond that completeness is unprovable
_MAX_STATUS_PAGES = 20  # >2000 status events are not proof of absence


class GitHubTransportError(RuntimeError):
    """Bounded GitHub failure. ``args[0]`` is a finite reason code."""

    @property
    def reason_code(self) -> str:
        return str(self.args[0]) if self.args else "github-transport-failed"


class GitHubPreWriteError(GitHubTransportError, RequestWriteNotAttempted):
    """A bounded provenance or transport refusal before comment POST."""


def env_token_source(env: Mapping[str, str] | None = None) -> Callable[[], str]:
    """Read ``GITHUB_TOKEN`` at call time from the trusted process environment."""
    def read() -> str:
        source = os.environ if env is None else env
        token = source.get("GITHUB_TOKEN", "")
        if type(token) is not str or not token.strip() or any(c in token for c in "\r\n "):
            raise GitHubTransportError("github-token-unavailable")
        return token
    return read


class PullRequestBinding(NamedTuple):
    head_ref: str
    base_ref: str
    base_sha: str


def bind_live_pull_request(
    pull: Mapping[str, object], *, repository: str, pr_number: int, head_sha: str, issue_number: int,
) -> PullRequestBinding:
    """Check a live provider read, not event payload or prior CKR6 results."""
    if type(pull.get("number")) is not int or pull["number"] != pr_number or pull.get("state") != "open":
        raise ValueError("pr-identity-invalid")
    head, base = pull.get("head"), pull.get("base")
    if not isinstance(head, Mapping) or not isinstance(base, Mapping):
        raise ValueError("pr-identity-invalid")
    for side in (head, base):
        repo, ref = side.get("repo"), side.get("ref")
        if (
            not isinstance(repo, Mapping) or repo.get("full_name") != repository
            or type(ref) is not str or not ref or ref.strip() != ref
        ):
            raise ValueError("pr-identity-invalid")
    if head.get("sha") != head_sha:
        raise ValueError("pr-head-not-current")
    base_sha = base.get("sha")
    if type(base_sha) is not str or not _HEAD_SHA_RE.fullmatch(base_sha):
        raise ValueError("pr-identity-invalid")
    if _linked_issue_from_pr_body(pull.get("body")) != issue_number:
        raise ValueError("pr-issue-mismatch")
    return PullRequestBinding(head["ref"], base["ref"], base_sha)


class GitHubRestTransport:
    def __init__(self, http: HttpClient, *, repository: str, token_source: Callable[[], str],
                 api_base_url: str = GITHUB_API_BASE_URL) -> None:
        if type(repository) is not str or repository.count("/") != 1:
            raise ValueError("github-repository-invalid")
        self._http = http
        self._repository = repository
        self._token_source = token_source
        self._base = api_base_url.rstrip("/")
        self.calls: dict[str, int] = {"read_issue": 0, "post": 0, "get_comment": 0, "list_page": 0}

    def __repr__(self) -> str:
        return f"GitHubRestTransport(repository={self._repository!r})"

    # ------------------------------------------------------------------ core
    def _headers(self, token: str | None = None) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + (self._token_source() if token is None else token),
            "User-Agent": _USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _call(self, method: str, path: str, payload: Mapping[str, Any] | None = None,
              expect: int = 200, *, token: str | None = None) -> Any:
        body = None
        headers = self._headers(token)
        if payload is not None:
            body = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            response = self._http.request(method, self._base + path, headers=headers, body=body)
        except HttpTransportError as exc:
            raise GitHubTransportError("github-" + exc.reason_code.removeprefix("http-")) from None
        status = response.status
        if status != expect:
            remaining = response.headers.get("x-ratelimit-remaining")
            if status == 429 or (status == 403 and remaining == "0"):
                raise GitHubTransportError("github-rate-limited")
            if 500 <= status <= 599:
                raise GitHubTransportError("github-unavailable")
            if 300 <= status <= 399:
                raise GitHubTransportError("github-redirect-refused")
            if status in (401, 403):
                raise GitHubTransportError("github-unauthorized")
            if status == 404:
                raise GitHubTransportError("github-not-found")
            raise GitHubTransportError("github-unexpected-status")
        if expect == 204 or (expect == 201 and not response.body.strip()):
            return None
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise GitHubTransportError("github-response-invalid") from None

    def _repo(self, repository: str) -> None:
        if repository != self._repository:
            raise GitHubTransportError("github-repository-not-allowed")

    @staticmethod
    def _positive(value: object) -> int:
        if type(value) is not int or value < 1:
            raise GitHubTransportError("github-identifier-invalid")
        return value

    @staticmethod
    def _record(value: object) -> dict[str, Any]:
        if not isinstance(value, dict) or type(value.get("id")) is not int:
            raise GitHubTransportError("github-response-invalid")
        return value

    # --------------------------------------------- task-start connector calls
    def read_issue(self, issue: int) -> dict[str, Any]:
        self.calls["read_issue"] += 1
        record = self._call("GET", f"/repos/{self._repository}/issues/{self._positive(issue)}")
        if not isinstance(record, dict):
            raise GitHubTransportError("github-response-invalid")
        return record

    def read_pull(self, pr_number: int) -> dict[str, Any]:
        return self._record(self._call("GET", f"/repos/{self._repository}/pulls/{self._positive(pr_number)}"))

    def read_base_comparison(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        """Compare immutable SHAs; the first page carries the changed-file list."""
        if any(type(sha) is not str or not re.fullmatch(r"[0-9a-f]{40}", sha)
               for sha in (base_sha, head_sha)):
            raise GitHubTransportError("github-identifier-invalid")
        value = self._call(
            "GET", f"/repos/{self._repository}/compare/{base_sha}...{head_sha}?per_page=1&page=1",
        )
        if not isinstance(value, dict):
            raise GitHubTransportError("github-response-invalid")
        return value

    def read_pr_head_observed_at(self, pr_number: int, ref: str, sha: str) -> str | None:
        return self.gate_reader().read_head_observed_at(self._repository, ref, sha, pr_number)

    def gate_reader(self) -> PaginatedIssueCommentReader:
        """Use the same authenticated Actions and thread reads as the mutation gate."""
        def get(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
            if not url.startswith(GITHUB_API_BASE_URL + "/"):
                raise GitHubTransportError("github-repository-not-allowed")
            response = self._http.request("GET", self._base + url[len(GITHUB_API_BASE_URL):], headers=headers)
            return response.status, response.body

        token_source = self._token_source

        class TokenProvider:
            def get_installation_token(self) -> str:
                return token_source()

        return PaginatedIssueCommentReader(token_provider=TokenProvider(), http_get=get)

    def _verified_owner_token(self) -> str:
        """Check the actor before any write; return the exact token checked."""
        token = self._token_source()
        actor = self._record(self._call("GET", "/user", token=token))
        if actor["id"] != DEFAULT_ALLOWED_ACTOR_ID or actor.get("login") != DEFAULT_ALLOWED_ACTOR:
            raise GitHubTransportError("github-request-actor-untrusted")
        return token

    def post_pr_request(self, issue: int, body: str, *, verify_current: Callable[[], None]) -> int:
        """Post only with the same credential whose owner was independently read."""
        return self._post_comment(issue, body, token=self._prepare_write(verify_current))

    def post_comment(self, issue: int, body: str) -> int:
        return self._post_comment(issue, body, token=self._prepare_write())

    def _prepare_write(self, verify_current: Callable[[], None] | None = None) -> str:
        try:
            token = self._verified_owner_token()
            if verify_current is not None:
                verify_current()
        except GitHubTransportError as exc:
            raise GitHubPreWriteError(exc.reason_code) from None
        except (ValueError, OSError, HttpTransportError):
            raise GitHubPreWriteError("github-write-preflight-unavailable") from None
        return token

    def _post_comment(self, issue: int, body: str, *, token: str) -> int:
        """Exactly one POST. Any failure is an uncertain write (never retried)."""
        if type(body) is not str or not body:
            raise GitHubTransportError("github-comment-body-invalid")
        self.calls["post"] += 1
        record = self._record(self._call(
            "POST", f"/repos/{self._repository}/issues/{self._positive(issue)}/comments",
            {"body": body}, expect=201, token=token))
        return self._positive(record["id"])

    def read_comment(self, comment_id: int) -> dict[str, Any]:
        self.calls["get_comment"] += 1
        record = self._record(self._call(
            "GET", f"/repos/{self._repository}/issues/comments/{self._positive(comment_id)}"))
        if record["id"] != comment_id:
            raise GitHubTransportError("github-readback-id-mismatch")
        return record

    def read_comment_page(self, issue: int, page: int) -> list[dict[str, Any]]:
        if type(page) is not int or not 1 <= page <= _MAX_COMMENT_PAGES:
            raise GitHubTransportError("github-page-out-of-bounds")
        self.calls["list_page"] += 1
        batch = self._call("GET", f"/repos/{self._repository}/issues/{self._positive(issue)}"
                                  f"/comments?per_page={_COMMENT_PAGE_SIZE}&page={page}")
        if type(batch) is not list or any(not isinstance(item, dict) for item in batch):
            raise GitHubTransportError("github-response-invalid")
        return batch

    # ------------------------------------------------ Ckr6Admitter transport
    def post_issue_comment(self, repository: str, issue_number: int, body: str) -> int:
        self._repo(repository)
        return self.post_comment(issue_number, body)

    def get_issue_comment(self, repository: str, comment_id: int) -> Mapping[str, Any]:
        self._repo(repository)
        return self.read_comment(comment_id)

    def list_issue_comments(self, repository: str, issue_number: int) -> list[dict[str, Any]]:
        self._repo(repository)
        try:
            return read_bounded_comment_pages(
                lambda page: self.read_comment_page(issue_number, page), require_unique_ids=True)
        except ValueError:
            raise GitHubTransportError("github-comment-population-incomplete") from None

    # ------------------------------------- execution authorization source
    def read_json(self, path: str, params: Mapping[str, object] | None) -> object:
        """Read-only JSON seam for ``HostGitHubReadTransport`` (authorization source)."""
        if type(path) is not str or not path.startswith(f"/repos/{self._repository}"):
            raise GitHubTransportError("github-repository-not-allowed")
        query = "" if not params else "?" + urlencode(sorted(params.items()))
        return self._call("GET", path + query)

    # ----------------------------------- direct CKR6 producer / aggregate
    def read_workflow_run(self, run_id: str) -> dict[str, Any]:
        if type(run_id) is not str or not _RUN_ID.fullmatch(run_id):
            raise GitHubTransportError("github-identifier-invalid")
        return self._record(self._call("GET", f"/repos/{self._repository}/actions/runs/{run_id}"))

    def download_run_artifact(self, run_id: str, *, name: str, member: str,
                              max_bytes: int) -> bytes:
        """Bytes of ``member`` inside the ONE artifact ``name`` attached to ``run_id``."""
        if type(run_id) is not str or not _RUN_ID.fullmatch(run_id):
            raise GitHubTransportError("github-identifier-invalid")
        listing = self._call("GET", f"/repos/{self._repository}/actions/runs/{run_id}/artifacts?per_page=100")
        rows = listing.get("artifacts") if isinstance(listing, dict) else None
        if type(rows) is not list or listing.get("total_count") != len(rows):
            raise GitHubTransportError("github-artifact-listing-invalid")
        matches = [r for r in rows if isinstance(r, dict) and r.get("name") == name]
        if len(matches) != 1:
            raise GitHubTransportError("github-artifact-not-unique")
        artifact = matches[0]
        run = artifact.get("workflow_run")
        if (type(artifact.get("id")) is not int or artifact.get("expired") is not False
                or not isinstance(run, dict) or str(run.get("id")) != run_id
                or type(artifact.get("size_in_bytes")) is not int
                or not 0 < artifact["size_in_bytes"] <= max_bytes + 4096):
            raise GitHubTransportError("github-artifact-invalid")
        url = self._base + f"/repos/{self._repository}/actions/artifacts/{artifact['id']}/zip"
        try:
            redirect = self._http.request("GET", url, headers=self._headers())
        except HttpTransportError as exc:
            raise GitHubTransportError("github-" + exc.reason_code.removeprefix("http-")) from None
        location = redirect.headers.get("location", "")
        parts = urlsplit(location)
        if (redirect.status != 302 or parts.scheme != "https" or not parts.hostname
                or parts.username or parts.password
                or not parts.hostname.endswith(_ARTIFACT_HOST_SUFFIXES)):
            raise GitHubTransportError("github-artifact-redirect-invalid")
        try:
            # The signed URL is the credential: never forward the GitHub token.
            blob = self._http.request("GET", location, headers={"User-Agent": _USER_AGENT})
        except HttpTransportError as exc:
            raise GitHubTransportError("github-" + exc.reason_code.removeprefix("http-")) from None
        if blob.status != 200 or len(blob.body) > max_bytes + 4096:
            raise GitHubTransportError("github-artifact-download-invalid")
        try:
            with zipfile.ZipFile(io.BytesIO(blob.body)) as archive:
                infos = archive.infolist()
                if (len(infos) != 1 or infos[0].filename != member
                        or infos[0].file_size > max_bytes or infos[0].flag_bits & 0x1):
                    raise ValueError
                data = archive.read(infos[0])
        except (zipfile.BadZipFile, ValueError, OSError, RuntimeError, EOFError):
            raise GitHubTransportError("github-artifact-archive-invalid") from None
        if not 0 < len(data) <= max_bytes:
            raise GitHubTransportError("github-artifact-archive-invalid")
        return data

    def list_workflow_runs(self, workflow_file: str, params: Mapping[str, str]) -> dict[str, Any]:
        """One newest-first page of a workflow's runs, by file name or pinned numeric ID."""
        if type(workflow_file) is not str or not (
                _WORKFLOW_FILE.fullmatch(workflow_file) or _RUN_ID.fullmatch(workflow_file)):
            raise GitHubTransportError("github-identifier-invalid")
        value = self._call(
            "GET", f"/repos/{self._repository}/actions/workflows/{workflow_file}/runs?"
            + urlencode(sorted(params.items())))
        if (not isinstance(value, dict) or type(value.get("workflow_runs")) is not list
                or any(not isinstance(r, dict) for r in value["workflow_runs"])):
            raise GitHubTransportError("github-response-invalid")
        return value

    def list_run_jobs(self, run_id: str, *, attempt: int | None = None) -> list[dict[str, Any]]:
        if type(run_id) is not str or not _RUN_ID.fullmatch(run_id):
            raise GitHubTransportError("github-identifier-invalid")
        if attempt is None:
            path = f"/repos/{self._repository}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"
        elif type(attempt) is int and attempt >= 1:
            # Exact-attempt jobs: a later rerun cannot substitute its jobs
            # for the attempt the caller recorded.
            path = (f"/repos/{self._repository}/actions/runs/{run_id}"
                    f"/attempts/{attempt}/jobs?per_page=100")
        else:
            raise GitHubTransportError("github-identifier-invalid")
        value = self._call("GET", path)
        rows = value.get("jobs") if isinstance(value, dict) else None
        if (type(rows) is not list or value.get("total_count") != len(rows)
                or any(not isinstance(r, dict) for r in rows)):
            raise GitHubTransportError("github-response-invalid")
        return rows

    def read_job(self, job_id: int) -> dict[str, Any]:
        return self._record(self._call(
            "GET", f"/repos/{self._repository}/actions/jobs/{self._positive(job_id)}"))

    def rerun_workflow_run(self, run_id: str, *, failed_jobs_only: bool = False) -> None:
        if type(run_id) is not str or not _RUN_ID.fullmatch(run_id):
            raise GitHubTransportError("github-identifier-invalid")
        action = "rerun-failed-jobs" if failed_jobs_only else "rerun"
        self._call("POST", f"/repos/{self._repository}/actions/runs/{run_id}/{action}", {}, expect=201)

    def read_branch_head(self, branch: str) -> str:
        if type(branch) is not str or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", branch) or ".." in branch:
            raise GitHubTransportError("github-identifier-invalid")
        value = self._call("GET", f"/repos/{self._repository}/git/ref/heads/{branch}")
        target = value.get("object") if isinstance(value, dict) else None
        sha = target.get("sha") if isinstance(target, dict) else None
        if type(sha) is not str or not _SHA40.fullmatch(sha):
            raise GitHubTransportError("github-response-invalid")
        return sha

    def create_commit_status(self, sha: str, *, state: str, context: str, description: str) -> int:
        """One POST with this transport's (status-writer) credential; never retried.

        Returns the new status id only when the provider record echoes the
        exact state, context and description requested; anything else is
        an unconfirmed write the caller must reconcile by readback.
        """
        if (type(sha) is not str or not _SHA40.fullmatch(sha) or state not in _STATUS_STATES
                or type(context) is not str or not context or type(description) is not str
                or not 0 < len(description) <= 140):
            raise GitHubTransportError("github-status-invalid")
        record = self._record(self._call(
            "POST", f"/repos/{self._repository}/statuses/{sha}",
            {"state": state, "context": context, "description": description}, expect=201))
        if (record.get("state") != state or record.get("context") != context
                or record.get("description") != description):
            raise GitHubTransportError("github-status-unconfirmed")
        return self._positive(record["id"])

    def list_commit_statuses(self, sha: str) -> list[dict[str, Any]]:
        """Read complete bounded newest-first status history; never infer absence from page one.

        The admission reconciler uses absence to decide whether to post a
        revoked/denied verdict. A truncated status history cannot be treated
        as an empty history: that could leave a stale successful status live.
        """
        if type(sha) is not str or not _SHA40.fullmatch(sha):
            raise GitHubTransportError("github-identifier-invalid")
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        for page in range(1, _MAX_STATUS_PAGES + 1):
            batch = self._call(
                "GET", f"/repos/{self._repository}/commits/{sha}/statuses?per_page=100&page={page}")
            if (type(batch) is not list or len(batch) > 100
                    or any(type(r) is not dict for r in batch)):
                raise GitHubTransportError("github-response-invalid")
            # Every page, including a short final page, must carry reliable
            # identities: a duplicate or malformed id anywhere makes the
            # history unprovable, never a verified absence.
            ids = [r.get("id") for r in batch]
            if (any(type(value) is not int or value <= 0 for value in ids)
                    or len(set(ids)) != len(ids)
                    or any(value in seen for value in ids)):
                raise GitHubTransportError("github-status-history-incomplete")
            seen.update(ids)
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise GitHubTransportError("github-status-history-incomplete")

    def dispatch_workflow(self, workflow_file: str, *, ref: str, inputs: Mapping[str, str]) -> None:
        if (type(workflow_file) is not str or not _WORKFLOW_FILE.fullmatch(workflow_file)
                or ref != "main" or not isinstance(inputs, Mapping)
                or any(type(k) is not str or type(v) is not str for k, v in inputs.items())):
            raise GitHubTransportError("github-dispatch-invalid")
        self._call("POST", f"/repos/{self._repository}/actions/workflows/{workflow_file}/dispatches",
                   {"ref": ref, "inputs": dict(inputs)}, expect=204)

    # -- QA approver reviews (F-01 slice 2; approver-App credential) ------
    def list_pull_reviews(self, pr_number: int) -> list[dict[str, Any]]:
        """Complete PR review listing, bounded; fail closed if unprovable.

        GitHub returns reviews chronologically, so a single page is the
        OLDEST 100: an own approval past page 1 was invisible and a
        stale approval could survive contradiction (QA P2-4). Walk
        pages until a short page proves completeness; a full page at
        the bound, a duplicate id, or a malformed row refuses.
        """
        number = self._positive(pr_number)
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        for page in range(1, _MAX_REVIEW_PAGES + 1):
            batch = self._call(
                "GET",
                f"/repos/{self._repository}/pulls/{number}/reviews"
                f"?per_page={_REVIEW_PAGE_SIZE}&page={page}")
            if (type(batch) is not list
                    or any(not isinstance(r, dict) for r in batch)):
                raise GitHubTransportError("github-response-invalid")
            for row in batch:
                review_id = row.get("id")
                if type(review_id) is int and review_id > 0:
                    if review_id in seen:
                        raise GitHubTransportError(
                            "github-review-population-incomplete")
                    seen.add(review_id)
            rows.extend(batch)
            if len(batch) < _REVIEW_PAGE_SIZE:
                return rows
        raise GitHubTransportError("github-review-population-incomplete")

    def create_pull_review(self, pr_number: int, *, commit_id: str,
                           event: str, body: str) -> int:
        """One review POST, never retried; returns the new review id.

        The id lets the caller dismiss its own just-posted approval if
        the head/verdict moved during the POST (QA P2-3 race bound).
        """
        if (type(commit_id) is not str or not _SHA40.fullmatch(commit_id)
                or event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT")
                or type(body) is not str or not 0 < len(body) <= 4000):
            raise GitHubTransportError("github-review-invalid")
        record = self._record(self._call(
            "POST",
            f"/repos/{self._repository}/pulls/{self._positive(pr_number)}/reviews",
            {"commit_id": commit_id, "event": event, "body": body}, expect=200))
        return self._positive(record["id"])

    def dismiss_pull_review(self, pr_number: int, review_id: int, *,
                            message: str) -> None:
        """Dismiss one review; never retried (caller reconciles by readback)."""
        if type(message) is not str or not 0 < len(message) <= 4000:
            raise GitHubTransportError("github-review-invalid")
        self._record(self._call(
            "PUT",
            f"/repos/{self._repository}/pulls/{self._positive(pr_number)}"
            f"/reviews/{self._positive(review_id)}/dismissals",
            {"message": message}, expect=200))
