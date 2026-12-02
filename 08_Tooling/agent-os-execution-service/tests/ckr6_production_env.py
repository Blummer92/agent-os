"""Test-only helpers that write a real production config file, mode file and environment."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from workflow_scheduler.adapters.notion_readonly_adapter import NotionReadOnlyAdapter

from ckr_v2_fixtures import PagedNotion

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
