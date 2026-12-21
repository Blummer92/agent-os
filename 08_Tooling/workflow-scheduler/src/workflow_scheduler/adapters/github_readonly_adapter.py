"""Read-only GitHub REST API adapter."""
from __future__ import annotations

import math
import os
from typing import Any, Callable, Dict, Optional

from workflow_scheduler.adapters.base_adapter import TaskAdapter
from workflow_scheduler.models import Task

from scripts.agent_os_github_issue_provider.auth import build_token_client
from scripts.agent_os_github_issue_provider.request import GitHubRequestError, request_json

_VALID_PR_LIST_STATES = {"open", "closed", "all"}
_MAX_RECENT_PRS_LIMIT = 100


class GitHubReadOnlyAdapterError(Exception):
    def __init__(self, message: str, is_transient: bool = False):
        super().__init__(message)
        self.is_transient = is_transient


def _default_http_get(path: str, token: Optional[str], timeout: float) -> Any:
    """Use the canonical Agent OS PyGithub requester for one bounded GET."""
    del timeout
    environment = dict(os.environ)
    if token is not None:
        environment["GITHUB_TOKEN"] = token
    try:
        client = build_token_client(environment, user_agent="agent-os-workflow-scheduler/1")
        return request_json(client, "GET", path, max_attempts=1).payload
    except GitHubRequestError as exc:
        status = exc.status
        transient = exc.kind in {"rate-limited", "transport-unavailable"} or (
            status is not None and status in {429, 500, 502, 503, 504}
        )
        raise GitHubReadOnlyAdapterError(
            f"GitHub API request failed: {exc.kind}"
            + (f" (HTTP {status})" if status is not None else ""),
            is_transient=transient,
        ) from exc
    except RuntimeError as exc:
        raise GitHubReadOnlyAdapterError(str(exc)) from exc


class GitHubReadOnlyAdapter(TaskAdapter):
    def __init__(self, token: Optional[str] = None, http_get: Optional[Callable[[str, Dict[str, str], float], Any]] = None, timeout: float = 10.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a finite positive number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        self.token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        self._http_get = http_get
        self.timeout = timeout

    def execute(self, task: Task) -> Dict[str, Any]:
        payload = task.payload or {}
        try:
            action = self._require(payload, "action")
            handler = self.ACTIONS.get(action)
            if handler is None:
                raise GitHubReadOnlyAdapterError(f"Unsupported action: {action!r}. Supported: {sorted(self.ACTIONS)}")
            output = handler(self, payload)
            return {"status": "success", "message": f"GitHub {action!r} succeeded", "output": output}
        except GitHubReadOnlyAdapterError as exc:
            if exc.is_transient:
                return {"status": "retryable", "message": str(exc), "retry_after": min(5.0 * (2 ** task.retry_count), 300.0)}
            return {"status": "failure", "message": str(exc)}

    def _require(self, payload: Dict[str, Any], field: str) -> Any:
        if field not in payload or payload[field] in (None, ""):
            raise GitHubReadOnlyAdapterError(f"Missing required payload field: {field!r}")
        return payload[field]

    def _require_repository_full_name(self, payload: Dict[str, Any]) -> str:
        value = self._require(payload, "repository_full_name")
        if not isinstance(value, str):
            raise GitHubReadOnlyAdapterError(f"'repository_full_name' must be a string, got {value!r}")
        parts = value.split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise GitHubReadOnlyAdapterError(
                f"'repository_full_name' must be in 'owner/repo' shape, got {value!r}"
            )
        return value

    def _require_pr_number(self, payload: Dict[str, Any]) -> int:
        value = self._require(payload, "pr_number")
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise GitHubReadOnlyAdapterError(f"'pr_number' must be a positive integer, got {value!r}")
        return value

    def _get(self, path: str) -> Any:
        if self._http_get is not None:
            headers = {"Accept": "application/vnd.github+json"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            return self._http_get(f"https://api.github.com{path}", headers, self.timeout)
        return _default_http_get(path, self.token, self.timeout)

    def _action_get_repo(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        full_name = self._require_repository_full_name(payload)
        data = self._get(f"/repos/{full_name}")
        return {key: data.get(key) for key in ("full_name", "description", "default_branch", "stargazers_count", "open_issues_count", "private")}

    def _action_get_pr_info(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        full_name = self._require_repository_full_name(payload)
        data = self._get(f"/repos/{full_name}/pulls/{self._require_pr_number(payload)}")
        user = data.get("user")
        if user is not None and not isinstance(user, dict):
            raise GitHubReadOnlyAdapterError(
                f"GitHub PR response field 'user' must be an object or null, got {user!r}"
            )
        return {"number": data.get("number"), "title": data.get("title"), "state": data.get("state"), "body": data.get("body"), "user": (user or {}).get("login"), "merged": data.get("merged"), "created_at": data.get("created_at"), "updated_at": data.get("updated_at")}

    def _action_list_pr_changed_filenames(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        full_name = self._require_repository_full_name(payload)
        data = self._get(f"/repos/{full_name}/pulls/{self._require_pr_number(payload)}/files")
        if not isinstance(data, list):
            raise GitHubReadOnlyAdapterError("GitHub changed-files response must be a list")
        filenames = []
        for item in data:
            if not isinstance(item, dict):
                raise GitHubReadOnlyAdapterError(
                    "GitHub changed-files response contains a malformed non-object entry"
                )
            filename = item.get("filename")
            if not isinstance(filename, str) or not filename:
                raise GitHubReadOnlyAdapterError(
                    "GitHub changed-files response contains an invalid filename"
                )
            filenames.append(filename)
        return {"filenames": filenames}

    def _action_list_recent_prs(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        full_name = self._require_repository_full_name(payload)
        state = payload.get("state", "all")
        if not isinstance(state, str) or state not in _VALID_PR_LIST_STATES:
            raise GitHubReadOnlyAdapterError(
                f"'state' must be one of {sorted(_VALID_PR_LIST_STATES)}, got {state!r}"
            )
        limit = payload.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= _MAX_RECENT_PRS_LIMIT):
            raise GitHubReadOnlyAdapterError(
                f"'limit' must be an integer between 1 and {_MAX_RECENT_PRS_LIMIT}, got {limit!r}"
            )
        data = self._get(f"/repos/{full_name}/pulls?state={state}&sort=created&direction=desc&per_page={limit}")
        if not isinstance(data, list):
            raise GitHubReadOnlyAdapterError("GitHub recent-PR response must be a list")
        pull_requests = []
        for pr in data:
            if not isinstance(pr, dict):
                raise GitHubReadOnlyAdapterError(
                    "GitHub recent-PR response contains a malformed non-object entry"
                )
            number = pr.get("number")
            title = pr.get("title")
            pr_state = pr.get("state")
            if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
                raise GitHubReadOnlyAdapterError(
                    "GitHub recent-PR response contains an invalid PR number"
                )
            if not isinstance(title, str) or not title:
                raise GitHubReadOnlyAdapterError(
                    "GitHub recent-PR response contains an invalid title"
                )
            if not isinstance(pr_state, str) or pr_state not in {"open", "closed"}:
                raise GitHubReadOnlyAdapterError(
                    "GitHub recent-PR response contains an invalid state"
                )
            pull_requests.append({"number": number, "title": title, "state": pr_state})
        return {"pull_requests": pull_requests}

    def _action_get_commit(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        full_name = self._require_repository_full_name(payload)
        data = self._get(f"/repos/{full_name}/commits/{self._require(payload, 'sha')}")
        if not isinstance(data, dict):
            raise GitHubReadOnlyAdapterError(
                f"GitHub commit response must be an object, got {data!r}"
            )
        commit = data.get("commit")
        if commit is not None and not isinstance(commit, dict):
            raise GitHubReadOnlyAdapterError(
                f"GitHub commit response field 'commit' must be an object or null, got {commit!r}"
            )
        commit = commit or {}
        author = commit.get("author")
        if author is not None and not isinstance(author, dict):
            raise GitHubReadOnlyAdapterError(
                f"GitHub commit response field 'author' must be an object or null, got {author!r}"
            )
        author = author or {}
        return {"sha": data.get("sha"), "message": commit.get("message"), "author": author.get("name"), "date": author.get("date")}

    def _action_collect_pr_history(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Explicit, default-disabled read-only Phase 3 history discovery.

        The memory manager owns all validation and ranking. This adapter
        reuses its existing GET-only requester, never stores or selects lessons.
        """
        if payload.get("history_discovery_enabled") is not True:
            return {
                "state": "unscorable",
                "reason": "history-discovery-disabled",
                "authoritative": False,
                "leads": [],
            }
        repository = self._require_repository_full_name(payload)
        from agent_memory_context_manager.pr_history_phase3 import (
            MAX_DISCOVERY_PATHS, MAX_DISCOVERY_SYMBOLS, collect_and_discover,
        )
        from agent_memory_context_manager.pr_history_index import (
            _REPO, _TIME, _SHA, _path, _NAME,
        )
        import re

        def context(field: str, value: Any, limit: int, validator: Callable[[str], bool]) -> tuple[str, ...]:
            if type(value) not in (list, tuple) or len(value) > limit:
                raise GitHubReadOnlyAdapterError(f"history-{field}-invalid")
            if any(type(item) is not str or not validator(item) for item in value):
                raise GitHubReadOnlyAdapterError(f"history-{field}-invalid")
            if len(set(value)) != len(value):
                raise GitHubReadOnlyAdapterError(f"history-{field}-invalid")
            return tuple(value)

        # Reject invalid JSON input before performing any GitHub GET.
        head = self._require(payload, "task_head_sha")
        cutoff = self._require(payload, "updated_since")
        if type(repository) is not str or _REPO.fullmatch(repository) is None:
            raise GitHubReadOnlyAdapterError("history-repository-invalid")
        if type(head) is not str or _SHA.fullmatch(head) is None:
            raise GitHubReadOnlyAdapterError("task-head-invalid")
        if type(cutoff) is not str or _TIME.fullmatch(cutoff) is None:
            raise GitHubReadOnlyAdapterError("history-cutoff-invalid")
        paths = context("changed-paths", self._require(payload, "changed_paths"),
                        MAX_DISCOVERY_PATHS, _path)
        symbols = context("changed-symbols", payload.get("changed_symbols", ()),
                          MAX_DISCOVERY_SYMBOLS,
                          lambda name: _NAME.fullmatch(name) is not None)
        try:
            stage, probe = collect_and_discover(
                self._get,
                repository=repository,
                task_head_sha=head,
                updated_since=cutoff,
                changed_paths=paths,
                changed_symbols=symbols,
                enabled=True,
            )
        except (ValueError, TypeError) as exc:
            raise GitHubReadOnlyAdapterError(f"history-collection-refused: {exc}") from exc
        return {
            "state": probe.state,
            "reason": probe.reason,
            "authoritative": False,
            "stage_digest": stage.corpus_sha256 if stage is not None else None,
            "leads": [
                {
                    "pr_number": lead.pr_number,
                    "canonical_url": lead.canonical_url,
                    "outcome": lead.outcome,
                    "finding_disposition": lead.finding_disposition,
                    "matched_paths": list(lead.matched_paths),
                    "matched_symbols": list(lead.matched_symbols),
                    "authoritative": False,
                }
                for lead in probe.leads
            ],
        }

    ACTIONS: Dict[str, Callable[["GitHubReadOnlyAdapter", Dict[str, Any]], Dict[str, Any]]] = {
        "get_repo": _action_get_repo,
        "get_pr_info": _action_get_pr_info,
        "list_pr_changed_filenames": _action_list_pr_changed_filenames,
        "list_recent_prs": _action_list_recent_prs,
        "get_commit": _action_get_commit,
        "collect_pr_history": _action_collect_pr_history,
    }
