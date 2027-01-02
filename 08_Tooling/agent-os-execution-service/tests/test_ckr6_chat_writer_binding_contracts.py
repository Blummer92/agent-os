"""Exact CKR6 chat entry binding, CLI and provenance regression contracts."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace as _NS

import pytest

from agent_os_execution_service.ckr6_chat_writer_entry import (
    CALLING_AGENTS, ChatWriterEntryBlocked, VerifiedRetrieval,
    prepare_after_retrieval, prepare_chat_writer_entry, start_chat_coding_task,
)
from agent_os_execution_service.ckr6_github_bridge import (
    serialize_ckr6_result_comment,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from test_ckr6_chat_writer_entry import PR, ISSUE, HEAD, OTHER, REPO, pull
from test_ckr6_chat_writer_retrieval import (
    REQUEST_ID, RESULT_ID, REQUEST_AT, RUN_AT, RESULT_AT, NOW,
    LESSON_ID, REVISION, GUIDANCE, payload, start, _main_args, entry_mod,
)

def test_main_parser_exact_contract(capsys):
    with pytest.raises(SystemExit) as exc:
        entry_mod.main(["--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert help_text.startswith("usage: agent-os-ckr6-chat-entry ")
    for fragment in (
            "--calling-agent {chatgpt,claude,instinct,muse}",
            "--pr-number PR_NUMBER", "--confirm-pr CONFIRM_PR",
            "--linked-issue-number LINKED_ISSUE_NUMBER",
            "--head-sha HEAD_SHA", "--task-summary TASK_SUMMARY",
            "--resume-request-comment-id RESUME_REQUEST_COMMENT_ID",
            "--request-journal-dir REQUEST_JOURNAL_DIR",
            "durable request journal directory (default: "
            "$AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR or XDG state dir)"):
        assert fragment in help_text, fragment
    # Every required argument is required; calling-agent choices exact.
    full = _main_args()
    for flag in ("--calling-agent", "--pr-number",
                 "--linked-issue-number", "--head-sha", "--task-summary"):
        idx = full.index(flag)
        with pytest.raises(SystemExit) as exc:
            entry_mod.main(full[:idx] + full[idx + 2:])
        assert exc.value.code == 2
        assert flag in capsys.readouterr().err
    bad = _main_args()
    bad[bad.index("--calling-agent") + 1] = "other-agent"
    with pytest.raises(SystemExit) as exc:
        entry_mod.main(bad)
    assert exc.value.code == 2
    assert "invalid choice: 'other-agent'" in capsys.readouterr().err


def _verify_world(monkeypatch, *, status="sufficient", payload_changes=None,
                  scoped_body="BODY", guidance=None):
    """Mock every canonical boundary; record exact calls."""
    calls = {}
    digest = "d" * 64
    monkeypatch.setattr(entry_mod, "_bound_request", lambda call: (
        calls.setdefault("bound", call),
        (ISSUE, "branch", {"created_at": REQUEST_AT}, "BODY", digest))[1])
    def scope(transport, **kw):
        calls["scope"] = (transport, kw)
        return (ISSUE, "issue", REQUEST_AT, scoped_body)
    monkeypatch.setattr(entry_mod, "_request_scope", scope)
    monkeypatch.setattr(entry_mod, "_reader_for",
                        lambda transport, reader: calls.setdefault(
                            "reader_for", (transport, reader)) or "proof-reader")
    def verify(transport, reader, **kw):
        calls["verify"] = (transport, reader, kw)
        return RESULT_ID
    monkeypatch.setattr(entry_mod, "verify_producer", verify)
    result_payload = {
        "request_comment_id": REQUEST_ID, "issue_number": ISSUE,
        "operation": "issue-start", "status": status}
    result_payload.update(payload_changes or {})
    def select(comments, **kw):
        calls["select"] = (comments, kw)
        return result_payload
    monkeypatch.setattr(entry_mod, "select_ckr6_result_comment", select)
    monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                        lambda payload: calls.setdefault("boundary", payload)
                        or True)
    from agent_os_execution_service.ckr_guidance_delivery import (
        SelectedLesson)
    lesson = SelectedLesson(LESSON_ID, REVISION, GUIDANCE)
    def selection(payload):
        calls["selection"] = payload
        return guidance if guidance is not None else (lesson,)
    monkeypatch.setattr(entry_mod, "selection_from_verified_result", selection)
    monkeypatch.setattr(entry_mod, "_assert_unchanged",
                        lambda transport, **kw: calls.__setitem__("unchanged", (transport, kw)))
    reader = _NS(read_issue_comments=lambda repo, thread: (
        calls.setdefault("comments", (repo, thread)) or ["c1"]))
    # _reader_for mock returns a string; use a real reader object instead.
    monkeypatch.setattr(entry_mod, "_reader_for",
                        lambda transport, r: calls.__setitem__(
                            "reader_for", (transport, r)) or reader)
    return calls, digest


def _verify_call(**over):
    values = dict(calling_agent="chatgpt", pr_number=PR,
                  linked_issue_number=ISSUE, head_sha=HEAD,
                  request_comment_id=REQUEST_ID, transport="transport",
                  reader="reader", now=NOW)
    values.update(over)
    return entry_mod.verify_retrieval_canonical(**values)


def test_verify_exact_binding_and_calls(monkeypatch):
    calls, digest = _verify_world(monkeypatch)
    verified = _verify_call()
    assert (verified.calling_agent, verified.pr_number,
            verified.linked_issue_number, verified.head_sha,
            verified.request_comment_id, verified.task_digest,
            verified.status, verified.result_comment_id,
            verified.guidance, verified.verified_at,
            verified.repair_attempt_id) == (
        "chatgpt", PR, ISSUE, HEAD, REQUEST_ID, digest, "sufficient",
        RESULT_ID, verified.guidance, NOW.isoformat(), None)
    assert [(g.lesson_id, g.source_revision, g.guidance_sha256) for g in verified.guidance] == [(LESSON_ID, REVISION, GUIDANCE)]
    assert verified.expires_at > verified.verified_at
    assert calls["reader_for"] == ("transport", "reader")
    assert calls["scope"] == ("transport", {
        "pr": PR, "head": HEAD, "issue": ISSUE, "request_id": REQUEST_ID,
        "task_hash": digest, "selector_at": NOW.isoformat()})
    assert calls["verify"][0:2] == ("transport", calls["verify"][1])
    assert calls["verify"][2] == {
        "thread": ISSUE, "kind": "issue", "request_id": REQUEST_ID,
        "request_created": REQUEST_AT, "request_body": "BODY",
        "selector_created": NOW.isoformat(), "now": NOW,
        "expected_operation": "issue-start", "expected_attempt_id": None}
    assert calls["comments"] == (REPO, ISSUE)
    assert calls["select"][1] == {
        "expected_request_comment_id": REQUEST_ID,
        "expected_request_created_at": REQUEST_AT,
        "expected_issue_number": ISSUE, "expected_repository": REPO,
        "expected_operation": "issue-start", "expected_attempt_id": None,
        "expected_target_kind": "issue"}
    assert calls["unchanged"] == ("transport", {
        "pr_number": PR, "head_sha": HEAD,
        "request_comment_id": REQUEST_ID, "binding": (ISSUE, "branch"),
        "request": {"created_at": REQUEST_AT}, "body": "BODY"})
    # Repair attempt: operation and expected attempt bind everywhere.
    calls, _ = _verify_world(
        monkeypatch, payload_changes={"operation": "failed-repair"})
    verified = _verify_call(repair_attempt_id="qa-123")
    assert verified.repair_attempt_id == "qa-123"
    assert calls["scope"][1]["expected_attempt_id"] == "qa-123"
    assert calls["verify"][2]["expected_operation"] == "failed-repair"
    assert calls["verify"][2]["expected_attempt_id"] == "qa-123"
    assert calls["select"][1]["expected_operation"] == "failed-repair"
    assert calls["select"][1]["expected_attempt_id"] == "qa-123"
    # Not-needed carries no guidance and never asks for a selection.
    calls, _ = _verify_world(monkeypatch, status="not-needed")
    verified = _verify_call()
    assert verified.status == "not-needed" and verified.guidance == ()
    assert "selection" not in calls


def test_verify_exact_refusals(monkeypatch):
    _verify_world(monkeypatch)
    for over, reason in (
            ({"repair_attempt_id": 7}, "chat-writer-identity-invalid"),
            ({"now": datetime(2026, 12, 31, 5, 2)},
             "chat-writer-time-invalid"),
            ({"now": "not-a-datetime"}, "chat-writer-time-invalid")):
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            _verify_call(**over)
        assert str(exc.value) == reason
    # Scoped body changed during proof.
    _verify_world(monkeypatch, scoped_body="OTHER")
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _verify_call()
    assert str(exc.value) == "chat-writer-request-changed"
    # Each payload binding defect alone refuses as unverified.
    for changes in ({"request_comment_id": REQUEST_ID + 1},
                    {"issue_number": ISSUE + 1},
                    {"operation": "failed-repair"}):
        _verify_world(monkeypatch, payload_changes=changes)
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            _verify_call()
        assert str(exc.value) == "chat-writer-retrieval-unverified", changes
    # Boundary refusal alone refuses.
    _verify_world(monkeypatch)
    monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                        lambda payload: False)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _verify_call()
    assert str(exc.value) == "chat-writer-retrieval-unverified"
    # Default clock: verified_at is timezone-aware.
    _verify_world(monkeypatch)
    verified = _verify_call(now=None)
    assert datetime.fromisoformat(verified.verified_at).utcoffset() is not None


def _prepare_world(monkeypatch, *, digest="d" * 64, request=None):
    calls = {}
    monkeypatch.setattr(entry_mod, "_bound_request", lambda call: (
        calls.setdefault("bound", call),
        (ISSUE, "branch", request if request is not None else {"created_at": REQUEST_AT},
         "BODY", digest))[1])
    monkeypatch.setattr(entry_mod, "_request_scope",
                        lambda transport, **kw: calls.__setitem__("scope", (transport, kw)))
    monkeypatch.setattr(entry_mod, "_assert_unchanged",
                        lambda transport, **kw: calls.__setitem__("unchanged", (transport, kw)))
    return calls


def _verified_obj(monkeypatch, **over):
    _verify_world(monkeypatch, **over)
    return _verify_call()


def test_prepare_exact_entry_and_calls(monkeypatch):
    verified = _verified_obj(monkeypatch)
    calls = _prepare_world(monkeypatch)
    entry = prepare_chat_writer_entry(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport="transport", verified=verified, now=NOW)
    assert entry.schema == "agent-os.chat-writer-entry.v2"
    assert (entry.calling_agent, entry.repository, entry.pr_number,
            entry.linked_issue_number, entry.head_sha,
            entry.request_comment_id, entry.task_digest,
            entry.retrieval_status, entry.result_comment_id,
            entry.guidance, entry.verified_at, entry.expires_at,
            entry.next_step, entry.execution_authorized,
            entry.worker_executed, entry.publication_authorized,
            entry.merge_authorized) == (
        "chatgpt", REPO, PR, ISSUE, HEAD, REQUEST_ID, "d" * 64,
        "sufficient", RESULT_ID, verified.guidance, verified.verified_at,
        verified.expires_at,
        "post-owner-comment-on-pr-and-consume-guidance",
        False, False, False, False)
    assert entry.selector_comment == (
        f"/agent-os begin-coding {HEAD} issue={ISSUE} "
        f"request={REQUEST_ID} task={'d' * 64}")
    assert entry.guidance_digest == verified.guidance_digest
    assert calls["scope"] == ("transport", {
        "pr": PR, "head": HEAD, "issue": ISSUE, "request_id": REQUEST_ID,
        "task_hash": "d" * 64, "selector_at": REQUEST_AT})
    assert calls["unchanged"] == ("transport", {
        "pr_number": PR, "head_sha": HEAD,
        "request_comment_id": REQUEST_ID, "binding": (ISSUE, "branch"),
        "request": {"created_at": REQUEST_AT}, "body": "BODY"})
    # Not-needed next step; request without created_at scopes at "".
    verified = _verified_obj(monkeypatch, status="not-needed")
    calls = _prepare_world(monkeypatch, request={})
    entry = prepare_chat_writer_entry(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport="transport", verified=verified, now=NOW)
    assert entry.next_step == \
        "post-owner-comment-on-pr-no-guidance-complete-assessment"
    assert calls["scope"][1]["selector_at"] == ""


def test_prepare_exact_refusals_and_repair_selector(monkeypatch):
    verified = _verified_obj(monkeypatch)
    _prepare_world(monkeypatch)
    base = dict(calling_agent="chatgpt", pr_number=PR,
                linked_issue_number=ISSUE, head_sha=HEAD,
                request_comment_id=REQUEST_ID, transport="transport",
                verified=verified, now=NOW)
    # Each proof binding defect alone refuses (single-defect guards).
    for change in ({"calling_agent": "claude"}, {"pr_number": PR + 1},
                   {"linked_issue_number": ISSUE + 1},
                   {"head_sha": "b" * 40},
                   {"request_comment_id": REQUEST_ID + 1},
                   {"repair_attempt_id": "qa-123"},
                   {"verified": {"status": "sufficient"}},
                   {"verified": True}):
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            prepare_chat_writer_entry(**{**base, **change})
        assert str(exc.value) == "chat-writer-retrieval-unverified", change
    # Stale strictly after expiry; exactly at expiry still admits.
    expires = datetime.fromisoformat(verified.expires_at)
    entry = prepare_chat_writer_entry(**{**base, "now": expires})
    assert entry.expires_at == verified.expires_at
    from datetime import timedelta
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        prepare_chat_writer_entry(
            **{**base, "now": expires + timedelta(seconds=1)})
    assert str(exc.value) == "chat-writer-retrieval-stale"
    # Task digest mismatch exact reason.
    _prepare_world(monkeypatch, digest="e" * 64)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        prepare_chat_writer_entry(**base)
    assert str(exc.value) == "prewrite-task-mismatch"
    # Repair selector exact; malformed repair id refuses at the grammar.
    _verify_world(monkeypatch, payload_changes={"operation": "failed-repair"})
    verified = _verify_call(repair_attempt_id="qa-123")
    calls = _prepare_world(monkeypatch)
    entry = prepare_chat_writer_entry(
        **{**base, "verified": verified, "repair_attempt_id": "qa-123"})
    assert entry.selector_comment.endswith(" repair=qa-123")
    assert calls["scope"][1]["expected_attempt_id"] == "qa-123"
    _verify_world(monkeypatch, payload_changes={"operation": "failed-repair"})
    verified = _verify_call(repair_attempt_id="bad repair!")
    _prepare_world(monkeypatch)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        prepare_chat_writer_entry(
            **{**base, "verified": verified,
               "repair_attempt_id": "bad repair!"})
    assert str(exc.value) == "chat-writer-identity-invalid"


def _start_world(monkeypatch, *, observation=None, entry=None):
    calls = {}
    monkeypatch.setattr(entry_mod, "compose_request_comment",
                        lambda payload, **kw: calls.__setitem__(
                            "compose", (payload, kw)))
    transport = _NS(read_pull=lambda pr: calls.__setitem__("pull", pr)
                    or {"pull": pr},
                    read_issue="read-issue", post_comment="post",
                    read_comment="read-comment",
                    read_comment_page="read-page")
    monkeypatch.setattr(entry_mod, "_pr_binding",
                        lambda pull, pr, head: calls.__setitem__(
                            "binding", (pull, pr, head)) or (ISSUE, "branch"))
    monkeypatch.setattr(entry_mod, "_reader_for",
                        lambda t, r: calls.__setitem__("reader_for", (t, r))
                        or "proof-reader")
    def observe(**kw):
        calls["observe"] = kw
        return observation
    monkeypatch.setattr(entry_mod, "observe_task_start", observe)
    monkeypatch.setattr(entry_mod, "prepare_after_retrieval",
                        lambda **kw: calls.__setitem__("prepare", kw) or entry)
    return calls, transport


def _start_call(transport, **over):
    values = dict(calling_agent="chatgpt", pr_number=PR,
                  linked_issue_number=ISSUE, head_sha=HEAD,
                  task_summary="  Repair it.  ", transport=transport,
                  reader="reader", hints={"known_facts": ["a", "b"]},
                  request_journal="journal", now=lambda: NOW,
                  wait="wait-fn", max_polls=3, poll_spacing_seconds=1,
                  deadline_seconds=60)
    values.update(over)
    return start_chat_coding_task(**values)


def _start_entry(*, guidance=(), retrieval_status="not-needed", next_step="assess"):
    """Use the actual verified-selector result contract, not a shape-only fake.

    Production projects the ready handoff from this existing object.
    """
    return entry_mod.ChatWriterEntry(
        schema="agent-os.chat-writer-entry.v2",
        calling_agent="chatgpt", repository=REPO, pr_number=PR,
        linked_issue_number=ISSUE, head_sha=HEAD,
        request_comment_id=REQUEST_ID, task_digest="a" * 64,
        selector_comment="selector", guidance=guidance,
        retrieval_status=retrieval_status, next_step=next_step,
    )


def test_start_exact_ready_handoff(monkeypatch):
    from agent_os_execution_service.ckr_guidance_delivery import (
        SelectedLesson)
    lesson = SelectedLesson(LESSON_ID, REVISION, GUIDANCE)
    entry = _start_entry(guidance=(lesson,), retrieval_status="sufficient",
                         next_step="consume")
    observation = _NS(request_comment_id=REQUEST_ID,
                      reason="result-consumed",
                      result={"status": "sufficient"})
    calls, transport = _start_world(monkeypatch, observation=observation,
                                    entry=entry)
    monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                        lambda result: True)
    handoff = _start_call(transport)
    assert (handoff.schema, handoff.state, handoff.calling_agent,
            handoff.repository, handoff.pr_number,
            handoff.linked_issue_number, handoff.head_sha,
            handoff.request_comment_id, handoff.retrieval_status,
            handoff.entry, handoff.guidance, handoff.resolved_guidance,
            handoff.next_step, handoff.execution_authorized) == (
        "agent-os.chat-coding-handoff.v1", "ready", "chatgpt", REPO, PR,
        ISSUE, HEAD, REQUEST_ID, "sufficient", entry, (lesson,), (),
        "consume", False)
    payload, compose_kw = calls["compose"]
    assert payload == {
        "operation": "issue-start", "repository": REPO,
        "issue_number": ISSUE,
        "task_reference": f"PR #{PR} exact head {HEAD} coding task. Repair it.",
        "specialized_knowledge_required": True,
        "known_facts": ["a", "b"]}
    assert compose_kw == {"pr_number": PR, "head_sha": HEAD,
                          "linked_issue_number": ISSUE}
    assert calls["binding"] == ({"pull": PR}, PR, HEAD)
    assert calls["reader_for"] == (transport, "reader")
    observe = calls["observe"]
    assert {k: v for k, v in observe.items() if k != "producer_ready"} == {
        "enabled": True, "verified_linked_issues": (ISSUE,),
        "request": payload, "read_issue": "read-issue",
        "post_comment": "post", "read_comment": "read-comment",
        "read_comment_page": "read-page", "resume_request_comment_id": None,
        "request_journal": "journal", "wait": "wait-fn", "max_polls": 3,
        "poll_spacing_seconds": 1, "deadline_seconds": 60}
    assert calls["prepare"] == {
        "calling_agent": "chatgpt", "pr_number": PR,
        "linked_issue_number": ISSUE, "head_sha": HEAD,
        "request_comment_id": REQUEST_ID, "transport": transport,
        "reader": "proof-reader", "now": NOW}
    # producer_ready: exact verify_producer call; unproven -> False.
    verify_calls = []
    monkeypatch.setattr(entry_mod, "verify_producer",
                        lambda t, r, **kw: verify_calls.append((t, r, kw)))
    assert observe["producer_ready"](REQUEST_ID, REQUEST_AT, "BODY", {}) \
        is True
    assert verify_calls == [(transport, "proof-reader", {
        "thread": ISSUE, "kind": "issue", "request_id": REQUEST_ID,
        "request_created": REQUEST_AT, "request_body": "BODY",
        "selector_created": NOW.isoformat(), "now": NOW})]
    def unproven(t, r, **kw):
        raise entry_mod.ProducerUnproven("nope")
    monkeypatch.setattr(entry_mod, "verify_producer", unproven)
    assert observe["producer_ready"](REQUEST_ID, REQUEST_AT, "BODY", {}) \
        is False
    # Guidance resolution: exact rows passthrough and failure reason.
    resolved = (_NS(lesson_id=LESSON_ID),)
    fetch = lambda lesson_id: [{"row": lesson_id}]
    monkeypatch.setattr(entry_mod, "resolve_guidance",
                        lambda guidance, fetch_rows: (
                            guidance, fetch_rows) and resolved)
    handoff = _start_call(transport, fetch_guidance_rows=fetch)
    assert handoff.resolved_guidance == resolved
    def refused(guidance, fetch_rows):
        raise entry_mod.DeliveryRefused("digest-mismatch")
    monkeypatch.setattr(entry_mod, "resolve_guidance", refused)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _start_call(transport, fetch_guidance_rows=fetch)
    assert str(exc.value) == "chat-writer-guidance-digest-mismatch"


def test_start_exact_pending_and_refusals(monkeypatch):
    for reason in ("result-pending", "result-timeout",
                   "result-read-unavailable", "result-snapshot-incomplete",
                   "result-clock-unavailable"):
        observation = _NS(request_comment_id=REQUEST_ID, reason=reason,
                          result=None)
        calls, transport = _start_world(monkeypatch, observation=observation)
        handoff = _start_call(transport)
        assert (handoff.schema, handoff.state, handoff.calling_agent,
                handoff.repository, handoff.pr_number,
                handoff.linked_issue_number, handoff.head_sha,
                handoff.request_comment_id, handoff.retrieval_status,
                handoff.entry, handoff.guidance, handoff.resolved_guidance,
                handoff.next_step) == (
            "agent-os.chat-coding-handoff.v1", "pending", "chatgpt", REPO,
            PR, ISSUE, HEAD, REQUEST_ID, None, None, (), (),
            "resume-with-request-comment-id-do-not-repost"), reason
    # Uncertain/unattempted writes refuse with the exact bounded reason.
    for request_id, reason in ((None, "result-pending"),
                               (REQUEST_ID, "result-unknown"),
                               (None, "post-failed")):
        observation = _NS(request_comment_id=request_id, reason=reason,
                          result=None)
        _calls, transport = _start_world(monkeypatch, observation=observation)
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            _start_call(transport)
        assert str(exc.value) == f"chat-writer-{reason}"
    # Non-admitting / boundary-refused results: bounded status in reason.
    for status, boundary, expected in (
            ("insufficient", True, "chat-writer-retrieval-insufficient"),
            ("sufficient", False, "chat-writer-retrieval-sufficient"),
            ("x" * 32, True, "chat-writer-retrieval-" + "x" * 32),
            ("x" * 33, True, "chat-writer-retrieval-malformed"),
            ("caf\u00e9", True, "chat-writer-retrieval-malformed"),
            (7, True, "chat-writer-retrieval-malformed"),
            (None, True, "chat-writer-retrieval-malformed")):
        observation = _NS(request_comment_id=REQUEST_ID,
                          reason="result-consumed",
                          result={"status": status})
        _calls, transport = _start_world(monkeypatch, observation=observation)
        monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                            lambda result, b=boundary: b)
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            _start_call(transport)
        assert str(exc.value) == expected, status
    # Task/hints/issue refusals exact, each defect alone.
    observation = _NS(request_comment_id=REQUEST_ID, reason="result-pending",
                      result=None)
    _calls, transport = _start_world(monkeypatch, observation=observation)
    for over, reason in (
            ({"task_summary": ""}, "chat-writer-task-invalid"),
            ({"task_summary": "   "}, "chat-writer-task-invalid"),
            ({"task_summary": 7}, "chat-writer-task-invalid"),
            ({"hints": {"known_facts": "a-string"}},
             "chat-writer-hints-invalid"),
            ({"hints": {"known_facts": 7}}, "chat-writer-hints-invalid")):
        with pytest.raises(ChatWriterEntryBlocked) as exc:
            _start_call(transport, **over)
        assert str(exc.value) == reason, over
    monkeypatch.setattr(entry_mod, "_pr_binding",
                        lambda pull, pr, head: (ISSUE + 1, "branch"))
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _start_call(transport)
    assert str(exc.value) == "chat-writer-issue-mismatch"
    # Defaults are exact (poll budget) and default clock is aware.
    import inspect
    params = inspect.signature(start_chat_coding_task).parameters
    assert (params["max_polls"].default,
            params["poll_spacing_seconds"].default,
            params["deadline_seconds"].default) == (12, 30, 360)
    entry = _start_entry()
    observation = _NS(request_comment_id=REQUEST_ID,
                      reason="result-consumed",
                      result={"status": "not-needed"})
    calls, transport = _start_world(monkeypatch, observation=observation,
                                    entry=entry)
    monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                        lambda result: True)
    handoff = _start_call(transport, now=None, hints=None)
    assert handoff.state == "ready"
    assert calls["prepare"]["now"].utcoffset() is not None
    assert "known_facts" not in calls["compose"][0]


def test_verify_error_passthrough_exact(monkeypatch):
    _verify_world(monkeypatch)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _verify_call(request_comment_id=0)
    assert str(exc.value) == "chat-writer-identity-invalid"
    # Unexpected boundary failure collapses to the exact unavailable reason.
    _verify_world(monkeypatch)
    def boom(call):
        raise RuntimeError("secret-ish detail")
    monkeypatch.setattr(entry_mod, "_bound_request", boom)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _verify_call()
    assert str(exc.value) == "chat-writer-retrieval-unavailable"
    # Producer-unproven reasons pass through exactly (producer=True).
    _verify_world(monkeypatch)
    def unproven(transport, reader, **kw):
        raise entry_mod.ProducerUnproven("producer-proof-missing")
    monkeypatch.setattr(entry_mod, "verify_producer", unproven)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _verify_call()
    assert str(exc.value) == "producer-proof-missing"


def test_prepare_default_clock_admits_unexpired(monkeypatch):
    verified = _verified_obj(monkeypatch)
    object.__setattr__(verified, "expires_at", "2999-01-01T00:00:00+00:00")
    _prepare_world(monkeypatch)
    entry = prepare_chat_writer_entry(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport="transport", verified=verified, now=None)
    assert entry.expires_at == "2999-01-01T00:00:00+00:00"


def test_start_error_passthrough_exact(monkeypatch):
    observation = _NS(request_comment_id=REQUEST_ID, reason="result-pending",
                      result=None)
    _calls, transport = _start_world(monkeypatch, observation=observation)
    def compose_boom(payload, **kw):
        raise entry_mod.ComposeBlocked("ambiguous-reference")
    monkeypatch.setattr(entry_mod, "compose_request_comment", compose_boom)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _start_call(transport)
    assert str(exc.value) == "chat-writer-request-ambiguous-reference"
    _calls, transport = _start_world(monkeypatch, observation=observation)
    def binding_boom(pull, pr, head):
        raise RuntimeError("secret-ish detail")
    monkeypatch.setattr(entry_mod, "_pr_binding", binding_boom)
    with pytest.raises(ChatWriterEntryBlocked) as exc:
        _start_call(transport)
    assert str(exc.value) == "chat-writer-readback-unavailable"
    # Default poll budget reaches the observer exactly.
    entry = _start_entry()
    observation = _NS(request_comment_id=REQUEST_ID,
                      reason="result-consumed",
                      result={"status": "not-needed"})
    calls, transport = _start_world(monkeypatch, observation=observation,
                                    entry=entry)
    monkeypatch.setattr(entry_mod, "ckr6_result_admits_boundary",
                        lambda result: True)
    _start_call(transport, max_polls=12, poll_spacing_seconds=30,
                deadline_seconds=360)
    assert (calls["observe"]["max_polls"],
            calls["observe"]["poll_spacing_seconds"],
            calls["observe"]["deadline_seconds"]) == (12, 30, 360)
