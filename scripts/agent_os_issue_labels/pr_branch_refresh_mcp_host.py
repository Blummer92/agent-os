"""GitHub MCP host shim for governed PR refresh from chat (#3463).

This module binds the chat-host contract in ``pr_branch_refresh_chat_host``
(``get(url)``, ``post_comment(target, body) -> comment_id``, and the
ancestry-evidence callable) to the owner-connected GitHub MCP tools:
``add_issue_comment`` for the two posts, ``issue_read`` /
``pull_request_read`` for PR, issue, file, and comment reads, and
``list_commits`` for the main SHA and ancestry membership. It contains
no refresh logic of its own: scope checks, authorization rendering,
receipt correlation, and verification stay in the existing modules, and
the governed Actions runner remains the only branch writer.

The MCP caller is injected as ``mcp_call(tool_name, arguments) ->
decoded payload`` so the host owns transport, approval cards, and
identity, and tests mock the boundary. This module holds no token,
imports no HTTP client, and has no dependency on any connector binary.
Each ``add_issue_comment`` call is write-classified by the connector
and asks for its own approval, so one refresh approval turn surfaces
two approval taps (authorization record, then trigger); that is the
accepted connector reality, not something this shim batches around.

Shape normalization, and exactly where MCP shapes are weaker than the
REST shapes the adapter consumes. Every synthesized canonical value is
gated on a proving field validated first; anything unproven raises and
the submission fails closed before (or without) posting:

- Repository numeric id: MCP PR reads return ``base.repo.full_name`` /
  ``head.repo.full_name`` but no ``repo.id``. The canonical id is
  synthesized only when ``full_name`` casefold-equals the canonical
  repository (owner/name uniquely identifies a repository). A present
  but mismatched ``full_name`` yields ``id=None`` (or its own
  non-canonical id) so the adapter's scope check rejects it; a missing
  repo/full_name, a present id contradicting a proven full_name, or
  the canonical id under a mismatched full_name, raises.
- Issue ``repository_url`` / ``pull_request``: MCP issue reads return
  neither. Both are synthesized (canonical URL, ``pull_request=None``)
  only when ``html_url`` is exactly
  ``https://github.com/Blummer92/agent-os/issues/<number>``, which
  proves the repository and that the target is an ordinary issue. A
  ``/pull/<number>`` html_url yields a non-None ``pull_request`` so the
  adapter rejects the scope; a missing or other html_url raises.
- Comment ``issue_url``: MCP comment rows omit it. It is synthesized
  from the known requested target; membership in that target's comment
  list is the target evidence. When ``html_url`` is present it must
  name the same target number and comment id, else the row raises.
- Comment id: MCP returns it as a string; it is int-converted only
  after decimal validation. ``user.id`` is likewise validated.
- Single-comment read: MCP has no get-comment-by-id tool, so it is
  list-plus-filter over the complete (short-final-page, cap 512)
  comment list of the target this binding has seen the comment on or
  posted it to. An unknown comment id, or a match count other than
  one, raises.
- Main SHA: ``list_commits`` with ``sha="main"``, ``perPage=1``; the
  first row's SHA is validated before use.
- Ancestry: bounded commit-membership over ``list_commits`` (see
  ``pr_branch_refresh_chat_host``). MCP has no compare tool; by owner
  decision this weaker evidence is used rather than a second
  credentialed read path, and unproven membership is ``unverified``,
  never a fabricated refusal.
- ``post_comment`` makes exactly one ``add_issue_comment`` attempt and
  never retries. The comment id is extracted from ``{"id": ...}`` or
  ``{"comment": {"id": ...}}`` (int or decimal string) and validated;
  any other response shape raises, leaving the write uncertain for
  readback reconciliation. That return shape is unverified against a
  live post, as are posting identity and byte-exact body preservation;
  the adapter's owner-authored byte-exact readback catches a footer or
  wrong actor fail-closed before the trigger is posted.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable

from .pr_branch_refresh_actions import _REPOSITORY, _REPOSITORY_ID
from .pr_branch_refresh_authorization_source import MAX_COMMENTS
from .pr_branch_refresh_chat_host import (
    COMMIT_MEMBERSHIP_PAGE_SIZE,
    AncestryCheck,
    ChatRefreshOutcome,
    OwnerChatTurn,
    approve_refresh_from_chat,
    commit_membership_check,
)
from .pr_branch_refresh_host import _API

_OWNER, _REPO = _REPOSITORY.split("/", 1)
_HTML = f"https://github.com/{_REPOSITORY}"
_SHA40 = re.compile(r"[0-9a-f]{40}")
_COMMENT_HTML_URL = re.compile(
    r"https://github\.com/" + re.escape(_REPOSITORY)
    + r"/(issues|pull)/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)"
)

# (tool_name, arguments) -> decoded MCP payload; raises on any refusal,
# approval denial, or transport uncertainty.
McpCall = Callable[[str, dict], object]


def _positive_int(value: object, field: str) -> int:
    """Validate an MCP id that may arrive as int or decimal string."""
    if type(value) is int and value > 0:
        return value
    if (
        type(value) is str
        and value.isascii()
        and value.isdecimal()
        and int(value) > 0
        and str(int(value)) == value
    ):
        return int(value)
    raise ValueError(f"MCP {field} is not a positive integer id")


def _dict(payload: object, what: str) -> dict:
    if type(payload) is not dict:
        raise ValueError(f"MCP {what} payload is not an object")
    return payload


def _page(payload: object, what: str) -> list:
    if type(payload) is not list or len(payload) > 100:
        raise ValueError(f"MCP {what} page is not a bounded list")
    return payload


class McpRefreshBinding:
    """One refresh turn's MCP-backed ``get``/``post_comment``/ancestry.

    A fresh binding per approval turn: it remembers which targets are
    PRs versus ordinary issues and which target each seen/posted
    comment belongs to, which the single-comment read depends on.
    """

    def __init__(self, mcp_call: McpCall) -> None:
        if not callable(mcp_call):
            raise ValueError("host must supply an mcp_call callable")
        self._mcp_call = mcp_call
        self._pr_numbers: set[int] = set()
        self._issue_numbers: set[int] = set()
        self._comment_targets: dict[int, int] = {}

    # -- MCP helpers ---------------------------------------------------
    def _call(self, tool_name: str, arguments: dict) -> object:
        return self._mcp_call(tool_name, {"owner": _OWNER, "repo": _REPO, **arguments})

    # -- normalization -------------------------------------------------
    @staticmethod
    def _repo_id(repo: object, side: str) -> int | None:
        repo = _dict(repo, f"pull request {side} repo")
        full_name = repo.get("full_name")
        if type(full_name) is not str or not full_name:
            raise ValueError(f"MCP pull request {side} repo has no full_name")
        proven = full_name.casefold() == _REPOSITORY.casefold()
        if "id" in repo and repo["id"] is not None:
            repo_id = _positive_int(repo["id"], f"{side} repo id")
            # Either direction is a contradiction: a proven name with
            # another id, or the canonical id under another name.
            if proven != (repo_id == _REPOSITORY_ID):
                raise ValueError(f"MCP pull request {side} repo id contradicts full_name")
            return repo_id
        # Synthesize the canonical id only on proven full_name equality;
        # an unproven repository yields None for the adapter to reject.
        return _REPOSITORY_ID if proven else None

    def _pull_request(self, pr_number: int) -> dict:
        payload = _dict(
            self._call("pull_request_read", {"method": "get", "pullNumber": pr_number}),
            "pull request",
        )
        if payload.get("number") != pr_number:
            raise ValueError("MCP pull request number mismatch")
        html_url = payload.get("html_url")
        if html_url is not None and html_url != f"{_HTML}/pull/{pr_number}":
            raise ValueError("MCP pull request html_url mismatch")
        base = _dict(payload.get("base"), "pull request base")
        head = _dict(payload.get("head"), "pull request head")
        if type(base.get("ref")) is not str or type(head.get("sha")) is not str:
            raise ValueError("MCP pull request base/head shape unproven")
        if type(payload.get("changed_files")) is not int:
            raise ValueError("MCP pull request changed_files missing")
        self._pr_numbers.add(pr_number)
        return {
            "number": pr_number,
            "state": payload.get("state"),
            "title": payload.get("title"),
            "body": payload.get("body"),
            "base": {"ref": base["ref"], "repo": {"id": self._repo_id(base.get("repo"), "base")}},
            "head": {"sha": head["sha"], "repo": {"id": self._repo_id(head.get("repo"), "head")}},
            "changed_files": payload["changed_files"],
        }

    def _issue(self, issue_number: int) -> dict:
        payload = _dict(
            self._call("issue_read", {"method": "get", "issue_number": issue_number}),
            "issue",
        )
        if payload.get("number") != issue_number:
            raise ValueError("MCP issue number mismatch")
        if "repository_url" in payload and payload["repository_url"] != _API:
            raise ValueError("MCP issue repository_url mismatch")
        html_url = payload.get("html_url")
        if html_url == f"{_HTML}/issues/{issue_number}":
            # Proven: canonical repository, ordinary issue.
            pull_request = payload.get("pull_request")
            if pull_request is not None:
                raise ValueError("MCP issue pull_request contradicts html_url")
            self._issue_numbers.add(issue_number)
            return {
                "number": issue_number,
                "state": payload.get("state"),
                "repository_url": _API,
                "pull_request": None,
            }
        if html_url == f"{_HTML}/pull/{issue_number}":
            # Proven pull request, not an ordinary issue: surface it so
            # the adapter's scope check rejects, do not synthesize None.
            self._pr_numbers.add(issue_number)
            return {
                "number": issue_number,
                "state": payload.get("state"),
                "repository_url": _API,
                "pull_request": {"html_url": html_url},
            }
        raise ValueError("MCP issue html_url does not prove repository and issue kind")

    def _files_page(self, pr_number: int, page: int) -> list:
        rows = _page(
            self._call("pull_request_read", {
                "method": "get_files", "pullNumber": pr_number,
                "page": page, "perPage": 100,
            }),
            "pull request files",
        )
        normalized = []
        for row in rows:
            row = _dict(row, "pull request file row")
            if type(row.get("filename")) is not str or type(row.get("status")) is not str:
                raise ValueError("MCP file row missing filename/status")
            entry = {"filename": row["filename"], "status": row["status"]}
            if "previous_filename" in row:
                if type(row["previous_filename"]) is not str:
                    raise ValueError("MCP file row previous_filename malformed")
                entry["previous_filename"] = row["previous_filename"]
            normalized.append(entry)
        return normalized

    def _comment_row(self, row: object, target: int) -> dict:
        row = _dict(row, "comment row")
        comment_id = _positive_int(row.get("id"), "comment id")
        user = _dict(row.get("user"), "comment user")
        author_id = _positive_int(user.get("id"), "comment author id")
        if type(row.get("body")) is not str:
            raise ValueError("MCP comment body missing")
        html_url = row.get("html_url")
        if html_url is not None:
            match = (
                _COMMENT_HTML_URL.fullmatch(html_url)
                if type(html_url) is str else None
            )
            if (
                match is None
                or int(match.group(2)) != target
                or int(match.group(3)) != comment_id
                or (match.group(1) == "pull") != (target in self._pr_numbers)
            ):
                raise ValueError("MCP comment html_url does not prove target")
        known = self._comment_targets.setdefault(comment_id, target)
        if known != target:
            raise ValueError("MCP comment seen on two targets")
        return {
            "id": comment_id,
            # Synthesized from the known requested target; list
            # membership (cross-checked by html_url above) is the proof.
            "issue_url": f"{_API}/issues/{target}",
            "user": {"id": author_id},
            "body": row["body"],
        }

    def _comments_page(self, target: int, page: int) -> list:
        if target in self._pr_numbers:
            payload = self._call("pull_request_read", {
                "method": "get_comments", "pullNumber": target,
                "page": page, "perPage": 100,
            })
        elif target in self._issue_numbers:
            payload = self._call("issue_read", {
                "method": "get_comments", "issue_number": target,
                "page": page, "perPage": 100,
            })
        else:
            raise ValueError("comment target kind unproven for this binding")
        return [
            self._comment_row(row, target)
            for row in _page(payload, "comments")
        ]

    def _single_comment(self, comment_id: int) -> dict:
        target = self._comment_targets.get(comment_id)
        if target is None:
            raise ValueError("comment target unknown to this binding")
        rows: list[dict] = []
        for page in range(1, MAX_COMMENTS // 100 + 2):
            chunk = self._comments_page(target, page)
            rows.extend(chunk)
            if len(rows) > MAX_COMMENTS:
                break
            if len(chunk) < 100:
                matches = [row for row in rows if row["id"] == comment_id]
                if len(matches) != 1:
                    raise ValueError("single-comment readback match count is not one")
                return matches[0]
        raise ValueError("comment pagination incomplete or oversized")

    def _main_sha(self) -> dict:
        payload = self._call("list_commits", {"sha": "main", "page": 1, "perPage": 1})
        if type(payload) is not list or not payload:
            raise ValueError("MCP main commit list unavailable")
        first = _dict(payload[0], "main commit row")
        sha = first.get("sha")
        if type(sha) is not str or _SHA40.fullmatch(sha) is None:
            raise ValueError("MCP main commit sha malformed")
        return {"commit": {"sha": sha}}

    def _commits_page(self, sha: str, page: int) -> list:
        payload = self._call("list_commits", {
            "sha": sha, "page": page, "perPage": COMMIT_MEMBERSHIP_PAGE_SIZE,
        })
        if type(payload) is not list or len(payload) > COMMIT_MEMBERSHIP_PAGE_SIZE:
            raise ValueError("MCP commit page unavailable")
        return [
            {"sha": _dict(row, "commit row").get("sha")} for row in payload
        ]

    # -- chat-host contract --------------------------------------------
    def get(self, url: str) -> object:
        """Serve one adapter REST route from MCP reads; raise otherwise."""
        if type(url) is not str or not url.startswith(_API + "/"):
            raise ValueError("route outside canonical repository")
        route = url.removeprefix(_API + "/")
        match = re.fullmatch(r"pulls/([1-9][0-9]*)", route)
        if match:
            return self._pull_request(int(match.group(1)))
        match = re.fullmatch(r"issues/([1-9][0-9]*)", route)
        if match:
            return self._issue(int(match.group(1)))
        match = re.fullmatch(
            r"pulls/([1-9][0-9]*)/files\?per_page=100&page=([1-9][0-9]*)", route,
        )
        if match:
            return self._files_page(int(match.group(1)), int(match.group(2)))
        if route == "branches/main":
            return self._main_sha()
        match = re.fullmatch(
            r"issues/([1-9][0-9]*)/comments\?per_page=100&page=([1-9][0-9]*)", route,
        )
        if match:
            return self._comments_page(int(match.group(1)), int(match.group(2)))
        match = re.fullmatch(r"issues/comments/([1-9][0-9]*)", route)
        if match:
            return self._single_comment(int(match.group(1)))
        match = re.fullmatch(
            r"commits\?sha=([0-9a-f]{40})&per_page="
            + str(COMMIT_MEMBERSHIP_PAGE_SIZE) + r"&page=([1-9][0-9]*)",
            route,
        )
        if match:
            return self._commits_page(match.group(1), int(match.group(2)))
        raise ValueError(f"unsupported route for MCP binding: {route}")

    def post_comment(self, target: int, body: str) -> int:
        """Exactly one ``add_issue_comment`` attempt; never retry.

        The returned comment id is validated from ``{"id": ...}`` or
        ``{"comment": {"id": ...}}``; any other shape raises so the
        write is treated as uncertain and reconciled by readback.
        """
        if type(target) is not int or target <= 0 or type(body) is not str or not body:
            raise ValueError("post_comment target/body malformed")
        payload = self._call("add_issue_comment", {
            "issue_number": target, "body": body,
        })
        comment_id = None
        if type(payload) is dict:
            if "id" in payload:
                comment_id = _positive_int(payload["id"], "posted comment id")
            elif type(payload.get("comment")) is dict and "id" in payload["comment"]:
                comment_id = _positive_int(payload["comment"]["id"], "posted comment id")
        if comment_id is None:
            raise ValueError("MCP add_issue_comment response shape unproven")
        known = self._comment_targets.setdefault(comment_id, target)
        if known != target:
            raise ValueError("posted comment id already bound to another target")
        return comment_id

    def ancestry_evidence(self, expected_main_sha: str, new_head_sha: str) -> AncestryCheck:
        """Bounded commit-membership over ``list_commits`` (weaker than compare)."""

        def fetch_page(page: int) -> object:
            return [row["sha"] for row in self._commits_page(new_head_sha, page)]

        return commit_membership_check(fetch_page, expected_main_sha, new_head_sha)


def approve_refresh_from_chat_via_mcp(
    *,
    pr_numbers: tuple[int, ...],
    turn: OwnerChatTurn,
    mcp_call: McpCall,
    poll_timeout_seconds: float = 900.0,
    poll_interval_seconds: float = 15.0,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
) -> tuple[ChatRefreshOutcome, ...]:
    """Run one owner approval turn through the GitHub MCP binding.

    Two ``add_issue_comment`` approval taps per submitted PR are the
    connector reality. Ancestry is bounded commit-membership, named
    honestly on each outcome that reaches that check.
    """
    binding = McpRefreshBinding(mcp_call)
    return approve_refresh_from_chat(
        pr_numbers=pr_numbers,
        turn=turn,
        get=binding.get,
        post_comment=binding.post_comment,
        ancestry_evidence=binding.ancestry_evidence,
        poll_timeout_seconds=poll_timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
        clock=clock,
        sleeper=sleeper,
    )
