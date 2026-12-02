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
from typing import Any, Callable, Mapping

from ..ckr6_mutation_gate import _COMMENT_PAGE_SIZE, _MAX_COMMENT_PAGES, read_bounded_comment_pages
from .http import HttpClient, HttpTransportError

GITHUB_API_BASE_URL = "https://api.github.com"
_USER_AGENT = "agent-os-ckr6-production"


class GitHubTransportError(RuntimeError):
    """Bounded GitHub failure. ``args[0]`` is a finite reason code."""

    @property
    def reason_code(self) -> str:
        return str(self.args[0]) if self.args else "github-transport-failed"


def env_token_source(env: Mapping[str, str] | None = None) -> Callable[[], str]:
    """Read ``GITHUB_TOKEN`` at call time from the trusted process environment."""
    def read() -> str:
        source = os.environ if env is None else env
        token = source.get("GITHUB_TOKEN", "")
        if type(token) is not str or not token.strip() or any(c in token for c in "\r\n "):
            raise GitHubTransportError("github-token-unavailable")
        return token
    return read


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
    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + self._token_source(),
            "User-Agent": _USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _call(self, method: str, path: str, payload: Mapping[str, Any] | None = None,
              expect: int = 200) -> Any:
        body = None
        headers = self._headers()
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
        except (UnicodeDecodeError, json.JSONDecodeError):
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

    def post_comment(self, issue: int, body: str) -> int:
        """Exactly one POST. Any failure is an uncertain write (never retried)."""
        if type(body) is not str or not body:
            raise GitHubTransportError("github-comment-body-invalid")
        self.calls["post"] += 1
        record = self._record(self._call(
            "POST", f"/repos/{self._repository}/issues/{self._positive(issue)}/comments",
            {"body": body}, expect=201))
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
