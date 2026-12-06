"""Offline CKR v2 regression fixtures (from the 2026-11-25 adversarial review).

Nothing here talks to a network. Every fake sits at an I/O seam only:
  * notion_row(...)          -> one Notion-API-shaped page dict for normalize_lesson_row
  * PagedNotion              -> a read executor (query -> page) with query-aware pagination
  * FakeGitHub               -> GitHubTransport; its CKR6 "producer" runs the REAL bridge
                                (parse_envelope, classify_envelope, execute_envelope,
                                serialize_ckr6_result_comment) with an injected Notion reader
  * RecordingProvider        -> ProviderBackend that records the exact prompt bytes it receives
  * FakeClock                -> deterministic clock; sleep() advances it
"""
from __future__ import annotations

import json
import os
import uuid
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service.ckr6_model_gateway import GatewayConfig, InvocationRequest, ModelGateway
from agent_os_execution_service.lesson_reader_composition import (
    LessonReadRouteResolution, bind_selected_lesson_row_reader, resolve_lesson_read_route,
)
from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter


def rich_text_property(text: str) -> dict:
    return {"type": "rich_text", "rich_text": [{"plain_text": text}]}


def notion_row(n: int, *, title: str, area: str | None = "Testing", learning_type: str = "Testing lesson",
               applies_to: tuple[str, ...] = (), next_time: str = "Do the documented thing.",
               guardrail: str = "Keep the documented guard.", status: str | None = "Applied",
               surface: bool = True, source_link: str | None = "https://github.com/Blummer92/agent-os/pull/1",
               revision: str = "2026-11-20T10:00:00.000Z", lesson_id_prefix: str = "LL") -> dict:
    props: dict[str, Any] = {
        "Lesson ID": {"type": "unique_id", "unique_id": {"prefix": lesson_id_prefix, "number": n}},
        "Lesson Learned": {"type": "title", "title": [{"plain_text": title}]},
        "Status": {"type": "select", "select": None if status is None else {"name": status}},
        "Surface Before Work?": {"type": "checkbox", "checkbox": surface},
        "Area": {"type": "select", "select": None if area is None else {"name": area}},
        "Learning Type": {"type": "select", "select": {"name": learning_type}},
        "Applies To": {"type": "multi_select", "multi_select": [{"name": a} for a in applies_to]},
        "What To Do Next Time": rich_text_property(next_time),
        "Guardrail": rich_text_property(guardrail),
    }
    if source_link is not None:
        props["Source Link"] = {"type": "url", "url": source_link}
    identity = f"{lesson_id_prefix}-{n}"
    return {"object": "page", "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "fixture:" + identity)),
            "last_edited_time": revision, "url": f"https://www.notion.so/lesson-{identity}", "properties": props}


DIAGNOSTIC_REVISION = "2026-10-08T12:00:00.000Z"


def diagnostic_lesson_row(
    number=999, *, status="New", area="Governance", revision=DIAGNOSTIC_REVISION,
    title="Verify labels after creation",
):
    page = notion_row(
        number, title=title, status=status, area=area, revision=revision,
        learning_type="Mistake", applies_to=("Notion",),
        source_link="https://github.com/Blummer92/agent-os/issues/3305",
        next_time="Use canonical evidence before repair.",
        guardrail="Verify the exact result and do not bypass checks.",
    )
    # Retain the original diagnostic fixture shape: normalization has no page ID.
    del page["id"]
    return {**page, "url": f"https://www.notion.so/{number}"}


def currentness_lesson_row(
    number, *, title="Recheck currentness before routing", revision, applies_to,
):
    page = notion_row(
        number, title=title, revision=revision, applies_to=applies_to,
        source_link="https://github.com/Blummer92/agent-os/issues/520",
        guardrail="Never reuse stale evidence.", next_time="Reacquire evidence after head advances.",
    )
    del page["id"]
    return {**page, "url": f"https://www.notion.so/lesson-{number}"}


class PagedNotion:
    """In-memory Notion pages, filtered before the offset is applied."""

    def __init__(self, rows: list[dict], *, page_size: int = 100) -> None:
        self.rows = deepcopy(rows)
        self.page_size = page_size
        self.queries: list[dict] = []

    @classmethod
    def _matches(cls, row: Mapping[str, Any], predicate: Mapping[str, Any]) -> bool:
        for group, combine in (("and", all), ("or", any)):
            if set(predicate) == {group}:
                return combine(cls._matches(row, nested) for nested in predicate[group])
        kinds = set(predicate) - {"property"}
        if "property" in predicate and len(kinds) == 1:
            prop = row.get("properties", {}).get(predicate["property"], {})
            kind, = kinds
            condition = predicate[kind]
            value = prop.get(kind)
            if kind in {"select", "unique_id"}:
                value = (value or {}).get("name" if kind == "select" else "number")
            if set(condition) == {"equals"} and kind in {"checkbox", "select", "unique_id"}:
                return value == condition["equals"]
            if set(condition) == {"does_not_equal"} and kind == "select":
                return value != condition["does_not_equal"]
            if set(condition) == {"contains"}:
                if kind == "multi_select":
                    return any(item.get("name") == condition["contains"] for item in (value or []))
                if kind == "title":
                    plain_text = "".join(part.get("plain_text", "") for part in (value or []))
                    return condition["contains"] in plain_text
        raise ValueError("unsupported fixture filter")

    def __call__(self, query: Mapping[str, Any]) -> dict:
        self.queries.append(deepcopy(dict(query)))
        start = int(query.get("start_cursor", "0") or 0)
        size = min(int(query.get("page_size", self.page_size)), self.page_size)
        predicate = query.get("filter")
        visible = [row for row in self.rows if predicate is None or self._matches(row, predicate)]
        page = deepcopy(visible[start:start + size])
        more = start + size < len(visible)
        return notion_page(*page, object="list", has_more=more, next_cursor=str(start + size) if more else None)


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("clock advances must be nonnegative")
        self.now += timedelta(seconds=seconds)

    advance = sleep


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class RecordingProvider:
    def __init__(self, *, reply: Callable[[str], str] | None = None,
                 chunks: tuple[str, ...] = ("chunk-1", "chunk-2")) -> None:
        self.prompts: list[str] = []
        self.calls = self.prompts  # Gateway assertions use the same recorded prompts.
        self._reply = reply
        self._chunks = chunks

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self._reply(prompt) if self._reply is not None else f"model-output-{len(self.prompts)}"

    def stream(self, prompt: str):
        self.prompts.append(prompt)
        yield from self._chunks


def read_route(pager: PagedNotion) -> LessonReadRouteResolution:
    """Use the canonical route and adapter; only the HTTP seam is fake."""
    def unexpected_get(*_args):
        raise AssertionError("lesson fixture requires the query endpoint")

    def post(url, _headers, query, _timeout):
        if urlsplit(url).path != "/v1/data_sources/fixture-source/query":
            raise AssertionError("lesson fixture requires its bound data-source query")
        return pager(query)

    return resolve_lesson_read_route(
        data_source_id="fixture-source",
        adapter=NotionReadOnlyAdapter(token="", http_get=unexpected_get, http_post_query_data_source=post),
    )


def selected_reader(rows: list[dict]):
    return bind_selected_lesson_row_reader(read_route(PagedNotion(rows)).execute_read)


@dataclass(frozen=True)
class AdditionalComment:
    body: str
    delay: float
    login: str
    account_id: int
    app: str | None = None


class FakeGitHub:
    """In-memory GitHubTransport. The CKR6 producer is the REAL bridge code.

    producer_delay_s: simulated workflow latency between request creation and result post.
    notion: in-memory pages supplied at the canonical read adapter's HTTP seam.
    forger: optional synthetic comments with explicit account and app metadata.
    """

    def __init__(self, bridge, clock: FakeClock, *, repository: str, request_login: str,
                 notion: PagedNotion | None, producer_delay_s: float = 45.0,
                 forger: Callable[[dict], list[AdditionalComment]] | None = None,
                 producer_enabled: bool = True) -> None:
        self.bridge = bridge
        self.clock = clock
        self.repository = repository
        self.request_login = request_login
        self.notion = notion
        self.producer_delay_s = producer_delay_s
        self.forger = forger
        self.producer_enabled = producer_enabled
        self.comments: list[dict] = []
        self.next_id = 7_000_000_000
        self.pending: list[tuple[datetime, dict]] = []  # (post_time, record)
        self.posts = 0
        self.producer_runs: list[dict] = []
        self.producer_failures: list[int] = []

    # -- record helpers
    def _record(self, issue: int, body: str, login: str, uid: int, created: datetime,
                app: str | None = None) -> dict:
        self.next_id += 1
        cid = self.next_id
        rec = {
            "id": cid, "body": body, "user": {"login": login, "id": uid,
                                                 "type": "Bot" if login.endswith("[bot]") else "User"},
            "created_at": iso(created), "updated_at": iso(created),
            "issue_url": f"https://api.github.com/repos/{self.repository}/issues/{issue}",
            "html_url": f"https://github.com/{self.repository}/issues/{issue}#issuecomment-{cid}",
            "_issue": issue,
        }
        if app:
            rec["performed_via_github_app"] = {"slug": app}
        return rec

    def _run_producer(self, request_rec: dict) -> str:
        bridge = self.bridge
        payload = json.loads(request_rec["body"][len(bridge.COMMAND_PREFIX):])
        envelope = bridge.parse_envelope(payload)
        required = bool(bridge.classify_envelope(envelope)["retrieval_required"])

        route = read_route(self.notion) if required and self.notion is not None else None
        result = bridge._execute_with_read_route(envelope, retrieval_required=required, route=route)
        self.producer_runs.append({"retrieval_required": required, "status": result.get("status"),
                                   "selected": result.get("selected_lesson_ids")})
        return bridge.serialize_ckr6_result_comment(result, request_comment_id=request_rec["id"])

    def _check_repository(self, repository: str) -> None:
        if repository != self.repository:
            raise LookupError("repository not found")

    # -- GitHubTransport protocol
    def post_issue_comment(self, repository: str, issue_number: int, body: str) -> int:
        self._check_repository(repository)
        self.posts += 1
        rec = self._record(issue_number, body, self.request_login, 9_000_001, self.clock())
        self.comments.append(rec)
        if self.producer_enabled:
            self.pending.append((self.clock() + timedelta(seconds=self.producer_delay_s), {"kind": "result", "req": rec}))
        if self.forger is not None:
            for extra in self.forger(deepcopy(rec)):
                self.pending.append((self.clock() + timedelta(seconds=extra.delay), {"extra": extra, "req": rec}))
        return rec["id"]

    def _flush(self) -> None:
        now = self.clock()
        due = sorted([p for p in self.pending if p[0] <= now], key=lambda p: p[0])
        self.pending = [p for p in self.pending if p[0] > now]
        for when, item in due:
            req = item["req"]
            extra = item.get("extra")
            if extra is not None:
                rec = self._record(req["_issue"], extra.body, extra.login, extra.account_id, when, app=extra.app)
            else:
                try:
                    body = self._run_producer(req)
                except Exception:  # a failed workflow emits no result, but GitHub listing still works
                    self.producer_failures.append(req["id"])
                    continue
                rec = self._record(req["_issue"], body, self.bridge.CKR6_PRODUCER_LOGIN,
                                   self.bridge.CKR6_PRODUCER_ACCOUNT_ID, when, app="github-actions")
            self.comments.append(rec)

    def get_issue_comment(self, repository: str, comment_id: int) -> Mapping[str, Any]:
        self._check_repository(repository)
        for rec in self.comments:
            if rec["id"] == comment_id:
                return self._public(rec)
        raise LookupError("not found")

    @staticmethod
    def _public(rec):
        return deepcopy({k: v for k, v in rec.items() if not k.startswith("_")})

    def list_issue_comments(self, repository: str, issue_number: int):
        self._check_repository(repository)
        self._flush()
        return [self._public(rec) for rec in self.comments if rec["_issue"] == issue_number]


REPO = "Blummer92/agent-os"
CFG = GatewayConfig(allowed_repositories=(REPO,), request_author_login="Blummer92")
GUIDANCE = "Restore the patched scheduler clock in teardown."
HOST = "Implement only the scoped change. Do not merge or push."


def lesson(n=1, **kw):
    base = dict(title="Restore patched clocks in scheduler fixture teardown", next_time=GUIDANCE,
                guardrail="Never leak a patched clock across tests.")
    base.update(kw)
    return notion_row(n, **base)


def env(rows, **gh_kw):
    clock = FakeClock()
    gh = FakeGitHub(bridge, clock, repository=REPO, request_login="Blummer92", notion=PagedNotion(rows),
                    producer_delay_s=40, **gh_kw)
    return clock, gh


def issue_start(inv="inv-1", prompt="Write the patch now."):
    return InvocationRequest(invocation_id=inv, operation="issue-start", repository=REPO, issue_number=4026,
                             task_reference="Fix flaky pytest fixture teardown in the scheduler tests", prompt=prompt,
                             ecosystem_hints=("python",), capability_keywords=("testing",), known_knowledge_refs=("LL-1",))


def notion_page(*rows, **overrides):
    return {"results": list(rows), "has_more": False, "next_cursor": None, **overrides}


def guidance_gateway(rows, *, fetch, host=HOST):
    clock, github = env(rows)
    provider = RecordingProvider()
    gateway = ModelGateway(
        github, provider, config=CFG, clock=clock, sleep=clock.sleep,
        guidance_read_rows=fetch, guidance_host_instructions=host,
    )
    return gateway, provider, github


# Shared production-pilot test setup. The HTTP and Notion fakes above remain canonical.
DATA_SOURCE = "0123456789abcdef0123456789abcdef"
GITHUB_TOKEN = "ghs_test_token"
NOTION_TOKEN = "ntn_test_token_value"
PROVIDER_CREDENTIAL = "sk-test-provider-credential-0001"
HOST_TEXT = "Implement only the scoped change. Do not merge or push."


def write_config(tmp_path: Path, *, enabled: bool = True, ceiling: str = "enforce", mode: str | None = "enforce",
                 provider_base: str | None = "https://127.0.0.1:9/", ca_file: str | None = None,
                 wire: str = "agent-os-v1", **overrides: Any) -> dict[str, str]:
    root = tmp_path / "ckr6"
    root.mkdir(mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    mode_file = root / "mode"
    if mode is not None:
        mode_file.write_text(mode)
        os.chmod(mode_file, 0o600)  # Explicitly private, independent of runner umask.
    doc: dict[str, Any] = {
        "enabled": enabled, "ceiling": ceiling, "mode_file": str(mode_file),
        "allowed_repositories": ["Blummer92/agent-os"], "request_author_login": "Blummer92",
        "data_source_id": DATA_SOURCE, "journal_dir": str(root / "journal"),
        "audit_log_path": str(root / "audit" / "audit.jsonl"), "metrics_path": str(root / "metrics.json"),
        "host_instructions": HOST_TEXT,
    }
    if provider_base is not None:
        doc["provider"] = {"base_url": provider_base, "wire": wire, "timeout_seconds": 10,
                           **({"model": "claude-opus-5-5"} if wire == "anthropic-messages" else {}),
                           **({"ca_file": ca_file} if ca_file else {})}
    doc.update(overrides)
    path = root / "config.json"
    path.write_text(json.dumps(doc))
    os.chmod(path, 0o600)
    return {"AGENT_OS_CKR6_CONFIG": str(path), "GITHUB_TOKEN": GITHUB_TOKEN, "NOTION_TOKEN": NOTION_TOKEN,
            "AGENT_OS_CKR6_PROVIDER_CREDENTIAL": PROVIDER_CREDENTIAL}


def notion_adapter(pager: PagedNotion) -> NotionReadOnlyAdapter:
    """Canonical adapter; only its HTTP seam is replaced by the in-memory pager."""
    from urllib.parse import urlsplit

    def unexpected_get(*_args):
        raise AssertionError("lesson reads must use the data-source query endpoint")

    def post(url, headers, query, _timeout):
        assert urlsplit(url).path == f"/v1/data_sources/{DATA_SOURCE}/query"
        assert headers.get("Authorization") == "Bearer " + NOTION_TOKEN
        return pager(query)

    return NotionReadOnlyAdapter(token=NOTION_TOKEN, http_get=unexpected_get, http_post_query_data_source=post)
