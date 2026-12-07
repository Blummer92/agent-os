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

import json
import os
import re
from typing import Any, Callable, Mapping, NamedTuple

from ..ckr6_mutation_gate import (
    DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID, _COMMENT_PAGE_SIZE, _MAX_COMMENT_PAGES,
    PaginatedIssueCommentReader, _HEAD_SHA_RE, _linked_issue_from_pr_body, read_bounded_comment_pages,
)
from ..ckr6_task_start import RequestWriteNotAttempted
from .http import HttpClient, HttpTransportError

GITHUB_API_BASE_URL = "https://api.github.com"
_USER_AGENT = "agent-os-ckr6-production"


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
        """Use the same Actions observation as the mutation gate, not push metadata."""
        def get(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
            if not url.startswith(GITHUB_API_BASE_URL + "/"):
                raise GitHubTransportError("github-repository-not-allowed")
            response = self._http.request("GET", self._base + url[len(GITHUB_API_BASE_URL):], headers=headers)
            return response.status, response.body

        token_source = self._token_source

        class TokenProvider:
            def get_installation_token(self) -> str:
                return token_source()

        reader = PaginatedIssueCommentReader(token_provider=TokenProvider(), http_get=get)
        return reader.read_head_observed_at(self._repository, ref, sha, pr_number)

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
