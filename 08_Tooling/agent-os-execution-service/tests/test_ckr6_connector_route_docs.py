"""PR #4441: the connector-route docs must match the executable CKR6 contracts.

These tests check repository text against code constants. They do not prove
that any ChatGPT host follows the procedure.
"""
from __future__ import annotations

import re
from pathlib import Path

from agent_os_execution_service import ckr6_actions_prewrite as prewrite
from agent_os_execution_service import ckr6_github_bridge as bridge
from agent_os_execution_service import ckr6_task_start as task_start

SERVICE = Path(__file__).resolve().parents[1]
ROUTE = (SERVICE / "docs" / "CKR6_GITHUB_MCP_ONLY.md").read_text(encoding="utf-8")
ISSUE_START = (SERVICE / "ISSUE_START_LESSON_PREFLIGHT.md").read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_documented_begin_coding_selector_is_accepted_by_the_prewrite_grammar():
    (selector,) = re.findall(r"`(/agent-os begin-coding [^`]+)`", ROUTE)
    concrete = (selector.replace("<40-hex-PR-head>", "a" * 40)
                .replace("<linked-issue-number>", "4441")
                .replace("<CKR6-request-comment-id>", "7890370460")
                .replace("<64-hex-task-digest>", "b" * 64))
    assert "<" not in concrete
    assert prewrite._COMMAND.fullmatch(concrete)


def test_documented_envelope_keys_are_exactly_the_issue_start_fields():
    flat = _flat(ROUTE)
    start = flat.index("Required keys are")
    end = flat.index("No other key is accepted", start)
    named = set(re.findall(r"`([a-z_]+)`", flat[start:end]))
    assert named == set(bridge.COMMON_FIELDS)
    assert f"`{bridge.COMMAND_PREFIX}`" in ROUTE
    assert f"{bridge.MAX_COMMENT_BYTES // 1024} KiB" in flat


def test_documented_producer_identity_and_poll_bound_match_the_consumer():
    flat = _flat(ROUTE)
    assert f"`{bridge.CKR6_PRODUCER_LOGIN}`" in flat
    assert f"account {bridge.CKR6_PRODUCER_ACCOUNT_ID}" in flat
    assert f"type `{bridge.CKR6_PRODUCER_ACCOUNT_TYPE}`" in flat
    assert f"app `{bridge.CKR6_PRODUCER_APP_SLUG}`" in flat
    bound = f"at most {task_start._MAX_POLLS} times, at least {task_start._POLL_INTERVAL} seconds apart, within {task_start._DEADLINE // 60} minutes"
    assert bound in flat
    assert "never a reason to repost" in flat


def test_issue_start_doc_never_lists_a_blocked_status_as_admitting():
    flat = _flat(ISSUE_START)
    start = flat.index("## Admission signal")
    section = flat[start:flat.index("This signal controls execution order only", start)]
    admitting, stopping = section.split("remain **STOP**")[0].split("`insufficient`", 1)
    for blocked in ("unavailable-safe-fallback", "manual-review"):
        assert blocked not in admitting
        assert blocked in stopping
    assert "not** a zero-read shortcut" in section
    payload = {"operation": "issue-start", "status": "unavailable-safe-fallback",
               "substantial_hypothesis_admissible": True, "retrieval_required": True,
               "notion_read_performed": True, "selected_lesson_ids": []}
    assert bridge.ckr6_result_admits_boundary(payload) is False


def test_route_doc_separates_enforced_runtime_from_procedural_connector():
    flat = _flat(ROUTE)
    assert "direct connector writes cannot be intercepted by repository code" in flat
    assert 'TaskNotStarted("task-preflight-not-admitted")' in flat
    assert "Only the protected runtime is mechanical enforcement" in flat


def test_docs_never_claim_a_trusted_host_to_scheduler_edge():
    flat = _flat(ROUTE)
    assert "`TrustedCoderHost` is not involved in it" in flat
    assert "never claims or dispatches a Scheduler task" in flat
    assert "deployed-path candidate" in flat
    linked = _flat((SERVICE.parents[1] / "docs" / "AGENT_OS_LINKED_ARCHITECTURE.md")
                   .read_text(encoding="utf-8"))
    assert "no `TrustedCoderHost` → Scheduler edge exists" in linked
    assert "original Scheduler claim (SOURCE-DEFINED, downstream)" not in linked
