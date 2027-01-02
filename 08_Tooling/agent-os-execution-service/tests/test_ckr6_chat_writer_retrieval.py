"""Automatic canonical retrieval before coding: host entry + proof binding.

The fake world below is a faithful producer: posting the owner request
creates the bot result comment, and ``verify_producer`` must still prove it
against the completed canonical run, jobs, and attestation/result artifacts.
No caller assertion can substitute for that proof.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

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

REQUEST_ID = 700
RESULT_ID = 900
REQUEST_AT = "2026-12-31T05:00:00Z"
RUN_AT = "2026-12-31T05:00:30Z"
RESULT_AT = "2026-12-31T05:01:00Z"
NOW = datetime(2026, 12, 31, 5, 2, tzinfo=timezone.utc)
LESSON_ID = "LL-87"
REVISION = "2026-08-24T13:45:32Z"
GUIDANCE = guidance_digest(LESSON_ID, REVISION, "Verify the producer.", "Never trust assertions.")


def payload(status="sufficient", **changes):
    value = {
        "operation": "issue-start",
        "repository": REPO,
        "issue_number": ISSUE,
        "status": status,
        "reason_codes": ["lesson-retrieval-required"],
        "selected_lesson_ids": [LESSON_ID],
        "selected_lessons": [{
            "lesson_id": LESSON_ID,
            "source_revision": REVISION,
            "guidance_sha256": GUIDANCE,
            "selection_reason_codes": ["relevant"],
        }],
        "materiality_source": "caller-asserted-material",
        "canonical_github_refs": [f"{REPO}#{ISSUE}"],
        "rejected_candidate_provenance": [],
        "handoff_projection": {
            "known_facts": ["coding-knowledge-sufficiency:sufficient"],
            "prior_decisions": [], "allowed_inspect_first": [],
            "stop_conditions": [],
        },
        "substantial_hypothesis_admissible": True,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
        "notion_read_performed": True,
        "retrieval_required": True,
        "recommended_escalation": "filtered-data-source-query",
    }
    if status == "not-needed":
        value.update(
            reason_codes=["no-applicable-lesson-after-complete-snapshot"],
            selected_lesson_ids=[], selected_lessons=[],
        )
    if status == "insufficient":
        value.update(selected_lesson_ids=[], selected_lessons=[],
                     substantial_hypothesis_admissible=False)
    value.update(changes)
    return value


class Reader:
    def __init__(self, world):
        self.world = world

    def read_issue_comments(self, repository, thread):
        assert repository == REPO and thread == ISSUE
        return deepcopy(self.world.comments)


class World:
    """Owner request -> bot result -> canonical run proof, all in-memory."""

    def __init__(self, *, status="sufficient", auto_result=True,
                 head_sequence=None, proof_overrides=None, result_changes=None):
        self.status = status
        self.auto_result = auto_result
        self.head_sequence = head_sequence or [HEAD]
        self.proof_overrides = proof_overrides or {}
        self.result_changes = result_changes or {}
        self.comments: list[dict] = []
        self.posts = 0
        self.pull_reads = 0
        self.request_body = ""
        self.result_payload = payload(status, **self.result_changes)
        self.fail_reads = False

    # -- host transport surface
    def read_pull(self, number):
        assert number == PR
        if self.fail_reads:
            raise RuntimeError("transport down: secret-ish detail")
        head = self.head_sequence[min(self.pull_reads, len(self.head_sequence) - 1)]
        self.pull_reads += 1
        return pull(head=head)

    def read_issue(self, number):
        assert number == ISSUE
        return {
            "number": ISSUE, "state": "open",
            "url": f"https://api.github.com/repos/{REPO}/issues/{ISSUE}",
            "html_url": f"https://github.com/{REPO}/issues/{ISSUE}",
            "comments": len(self.comments),
            "updated_at": RESULT_AT,
        }

    def post_comment(self, issue, body):
        assert issue == ISSUE
        self.posts += 1
        self.request_body = body
        self.comments.append({
            "id": REQUEST_ID, "body": body,
            "created_at": REQUEST_AT, "updated_at": REQUEST_AT,
            "user": {"id": 32861845, "login": "Blummer92"},
            "issue_url": f"https://api.github.com/repos/{REPO}/issues/{ISSUE}",
            "html_url": f"https://github.com/{REPO}/issues/{ISSUE}#issuecomment-{REQUEST_ID}",
        })
        if self.auto_result:
            self.comments.append({
                "id": RESULT_ID,
                "body": serialize_ckr6_result_comment(
                    self.result_payload, request_comment_id=REQUEST_ID),
                "created_at": RESULT_AT, "updated_at": RESULT_AT,
                "user": {"login": "github-actions[bot]", "id": 41898282,
                         "type": "Bot"},
                "issue_url": f"https://api.github.com/repos/{REPO}/issues/{ISSUE}",
                "html_url": f"https://github.com/{REPO}/issues/{ISSUE}#issuecomment-{RESULT_ID}",
            })
        return REQUEST_ID

    def read_comment(self, number):
        for record in self.comments:
            if record["id"] == number:
                return deepcopy(record)
        raise RuntimeError("missing comment")

    def read_comment_page(self, issue, page):
        assert issue == ISSUE
        return deepcopy(self.comments) if page == 1 else []

    def gate_reader(self):
        return Reader(self)

    # -- producer provenance surface
    def list_workflow_runs(self, workflow, params):
        assert workflow == "agent-os-ckr6.yml"
        return {"total_count": 1, "workflow_runs": [{
            "id": 400, "run_attempt": 1,
            "repository": {"full_name": REPO},
            "actor": {"id": 32861845},
            "path": ".github/workflows/agent-os-ckr6.yml",
            "event": "issue_comment", "head_branch": "main",
            "status": "completed", "conclusion": "success",
            "created_at": RUN_AT,
        }]}

    def list_run_jobs(self, run_id, *, attempt):
        assert (run_id, attempt) == ("400", 1)
        return [{"name": "Execute finite CKR6 request", "status": "completed",
                 "run_attempt": 1, "conclusion": "success"}]

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        assert run_id == "400"
        result_bytes = json.dumps(
            self.result_payload, sort_keys=True, separators=(",", ":")).encode()
        if member == "result.json":
            return result_bytes
        proof = {
            "schema": "agent-os-ckr6-producer-v2",
            "repository": REPO,
            "workflow": ".github/workflows/agent-os-ckr6.yml",
            "run_id": 400, "run_attempt": 1,
            "request_comment_id": REQUEST_ID,
            "request_created_at": REQUEST_AT,
            "request_sha256": hashlib.sha256(self.request_body.encode()).hexdigest(),
            "thread_number": ISSUE,
            "result_sha256": hashlib.sha256(result_bytes).hexdigest(),
            "posted_comment_id": RESULT_ID,
        }
        proof.update(self.proof_overrides)
        return json.dumps(proof).encode()


class Journal:
    def __init__(self):
        self.claims: dict[tuple[int, str], int] = {}

    def claim(self, issue, body):
        return self.claims.get((issue, body), 0)

    def record(self, issue, body, comment_id):
        self.claims[(issue, body)] = comment_id


def start(world, agent="chatgpt", **overrides):
    values = dict(
        calling_agent=agent, pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, task_summary="Repair the retrieval seam.",
        transport=world, now=lambda: NOW, wait=lambda _s: None,
        max_polls=3, poll_spacing_seconds=1, deadline_seconds=60,
    )
    values.update(overrides)
    return start_chat_coding_task(**values)


@pytest.mark.parametrize("agent", sorted(CALLING_AGENTS))
def test_every_surface_automatically_retrieves_and_gets_guidance(agent):
    world = World()
    handoff = start(world, agent)
    assert world.posts == 1
    assert "/agent-os ckr6 " in world.request_body
    assert handoff.state == "ready"
    assert handoff.retrieval_status == "sufficient"
    assert handoff.request_comment_id == REQUEST_ID
    assert [item.lesson_id for item in handoff.guidance] == [LESSON_ID]
    assert handoff.guidance[0].guidance_sha256 == GUIDANCE
    entry = handoff.entry
    assert entry is not None
    assert entry.selector_comment.startswith("/agent-os begin-coding ")
    assert entry.result_comment_id == RESULT_ID
    assert entry.guidance_digest
    assert entry.next_step.endswith("consume-guidance")
    assert all(handoff.to_dict()[field] is False for field in (
        "execution_authorized", "worker_executed",
        "publication_authorized", "merge_authorized"))


def test_caller_assertion_cannot_substitute_for_producer_proof():
    world = World()
    start(world)
    fake = {"verified": True, "status": "sufficient",
            "head_sha": HEAD, "request_comment_id": REQUEST_ID}
    with pytest.raises(TypeError):
        prepare_after_retrieval(
            calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID,
            transport=world, verify_retrieval=lambda **kw: fake)
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-unverified"):
        prepare_chat_writer_entry(
            calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID,
            transport=world, verified=fake, now=NOW)
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-unverified"):
        VerifiedRetrieval(
            calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID, task_digest="c" * 64,
            status="sufficient", result_comment_id=RESULT_ID, guidance=(),
            verified_at=NOW.isoformat(), expires_at=NOW.isoformat())


def test_forged_result_without_producer_provenance_refuses():
    world = World(proof_overrides={"posted_comment_id": RESULT_ID + 1})
    # Attestation may lag, so the host entry stays pending (no selector);
    # direct verification of the forged proof refuses outright.
    handoff = start(world)
    assert handoff.state == "pending" and handoff.entry is None
    with pytest.raises(ChatWriterEntryBlocked):
        prepare_after_retrieval(
            calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID,
            transport=world, now=NOW)


def test_not_needed_is_distinct_and_carries_no_guidance():
    handoff = start(World(status="not-needed"), "claude")
    assert handoff.state == "ready"
    assert handoff.retrieval_status == "not-needed"
    assert handoff.guidance == ()
    assert handoff.entry is not None
    assert "no-guidance-complete-assessment" in handoff.entry.next_step
    assert handoff.execution_authorized is False


def test_insufficient_result_blocks_without_selector():
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-insufficient"):
        start(World(status="insufficient"))


def test_pending_result_returns_resume_handoff_without_repost():
    world = World(auto_result=False)
    handoff = start(world)
    assert handoff.state == "pending"
    assert handoff.entry is None
    assert handoff.request_comment_id == REQUEST_ID
    assert world.posts == 1


def test_journal_replay_resumes_same_request_and_selector():
    world = World()
    journal = Journal()
    first = start(world, request_journal=journal)
    second = start(world, request_journal=journal)
    assert world.posts == 1
    assert first.entry.selector_comment == second.entry.selector_comment


def test_wrong_agent_or_issue_echo_refuses():
    world = World()
    start(world)
    # Proof bound to chatgpt cannot be spent by another surface.
    from agent_os_execution_service.ckr6_chat_writer_entry import (
        verify_retrieval_canonical,
    )
    verified = verify_retrieval_canonical(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport=world, now=NOW)
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-unverified"):
        prepare_chat_writer_entry(
            calling_agent="muse", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID,
            transport=world, verified=verified, now=NOW)
    with pytest.raises(ChatWriterEntryBlocked):
        start(World(), linked_issue_number=ISSUE + 1)


def test_head_move_during_verification_refuses():
    # Reads: host pre-check, verify binding, verify re-read (moved).
    world = World(head_sequence=[HEAD, HEAD, OTHER])
    with pytest.raises(ChatWriterEntryBlocked, match="head"):
        start(world)


def test_stale_proof_refuses_after_freshness_window():
    world = World()
    start(world)
    late = datetime(2027, 1, 2, 5, 2, tzinfo=timezone.utc)
    with pytest.raises(ChatWriterEntryBlocked):
        prepare_after_retrieval(
            calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
            head_sha=HEAD, request_comment_id=REQUEST_ID,
            transport=world, now=late)


def test_unavailable_transport_fails_closed_without_leaking():
    world = World()
    world.fail_reads = True
    with pytest.raises(ChatWriterEntryBlocked) as found:
        start(world)
    assert "secret-ish" not in str(found.value)
    assert world.posts == 0


def test_guidance_resolution_failure_blocks_handoff():
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-guidance-"):
        start(World(), fetch_guidance_rows=lambda _lesson_id: [])


def test_sufficient_without_guidance_digest_refuses():
    world = World(result_changes={"selected_lessons": [{
        "lesson_id": LESSON_ID, "source_revision": REVISION,
        "selection_reason_codes": ["relevant"],
    }]})
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-guidance-"):
        start(world)


def _cli(monkeypatch, world, journal_dir, *extra, use_hosted=False):
    """Exercise either CLI alias against the same bounded host-entry operation."""
    from agent_os_execution_service import ckr6_chat_writer_entry as entry_module

    seen = {}
    real_start = getattr(entry_module.start_chat_coding_task, "_real",
                         entry_module.start_chat_coding_task)

    def bounded_start(**kwargs):
        seen.update(kwargs)
        return real_start(now=lambda: NOW, wait=lambda _s: None, max_polls=3,
                          poll_spacing_seconds=1, deadline_seconds=60, **kwargs)

    bounded_start._real = real_start
    monkeypatch.setattr(entry_module, "default_transport", lambda: world)
    monkeypatch.setattr(entry_module, "start_chat_coding_task", bounded_start)
    argv = ["--calling-agent", "chatgpt", "--pr-number", str(PR),
            "--confirm-pr", str(PR), "--linked-issue-number", str(ISSUE),
            "--head-sha", HEAD, "--task-summary", "Repair the retrieval seam.",
            "--request-journal-dir", str(journal_dir), *extra]
    if use_hosted:
        from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
        return hosted.main(["chat-entry", *argv]), seen
    return entry_module.main(argv), seen


@pytest.mark.parametrize("first_hosted,second_hosted", [
    (False, False), (False, True), (True, False),
])
def test_cli_replay_uses_durable_journal_and_posts_once(
        tmp_path, monkeypatch, capsys, first_hosted, second_hosted):
    world = World()
    journal_dir = tmp_path / "journal"
    first_rc, first_seen = _cli(monkeypatch, world, journal_dir,
                                use_hosted=first_hosted)
    second_rc, second_seen = _cli(monkeypatch, world, journal_dir,
                                  use_hosted=second_hosted)
    assert (first_rc, second_rc) == (0, 0)
    assert world.posts == 1
    from agent_os_execution_service.ckr6_production.journal import (
        FileTaskRequestJournal,
    )
    assert type(first_seen["request_journal"]) is FileTaskRequestJournal
    assert type(second_seen["request_journal"]) is FileTaskRequestJournal
    states = [json.loads(line)["state"]
              for line in capsys.readouterr().out.splitlines()]
    assert states == ["ready", "ready"]


@pytest.mark.parametrize("first_hosted,second_hosted", [
    (False, False), (False, True), (True, False),
])
def test_cli_pending_replay_resumes_without_reposting(
        tmp_path, monkeypatch, capsys, first_hosted, second_hosted):
    world = World(auto_result=False)
    journal_dir = tmp_path / "journal"
    first_rc, _ = _cli(monkeypatch, world, journal_dir,
                       use_hosted=first_hosted)
    second_rc, _ = _cli(monkeypatch, world, journal_dir,
                        use_hosted=second_hosted)
    assert (first_rc, second_rc) == (2, 2)
    assert world.posts == 1
    handoffs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [item["state"] for item in handoffs] == ["pending", "pending"]
    assert {item["request_comment_id"] for item in handoffs} == {REQUEST_ID}


def test_cli_untrusted_journal_blocks_before_posting(tmp_path, monkeypatch, capsys):
    world = World()
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir(mode=0o755)  # group/other access: journal refuses it
    rc, _seen = _cli(monkeypatch, world, journal_dir)
    assert rc == 1
    assert world.posts == 0
    assert json.loads(capsys.readouterr().out)["reason"] == (
        "chat-writer-journal-unavailable")


def test_cli_resume_by_id_skips_journal(tmp_path, monkeypatch, capsys):
    world = World()
    start(world)
    rc, seen = _cli(monkeypatch, world, tmp_path / "missing",
                    "--resume-request-comment-id", str(REQUEST_ID))
    assert rc == 0
    assert world.posts == 1
    assert seen["request_journal"] is None
    assert json.loads(capsys.readouterr().out)["state"] == "ready"


def test_proof_forgery_bypasses_refuse():
    from dataclasses import replace

    from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson

    world = World()
    start(world)
    from agent_os_execution_service.ckr6_chat_writer_entry import (
        verify_retrieval_canonical,
    )
    verified = verify_retrieval_canonical(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        transport=world, now=NOW)
    # dataclasses.replace cannot carry the construction key into a mutated
    # guidance set; object.__new__ forgeries lack the key at issuance.
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-unverified"):
        replace(verified, guidance=(
            SelectedLesson("LL-99", "2026-01-01T00:00:00Z", "e" * 64),))
    forged = object.__new__(VerifiedRetrieval)
    for name, value in dict(
            calling_agent="chatgpt", pr_number=PR,
            linked_issue_number=ISSUE, head_sha=HEAD,
            request_comment_id=REQUEST_ID,
            task_digest=hashlib.sha256(world.request_body.encode()).hexdigest(),
            status="sufficient", result_comment_id=RESULT_ID,
            guidance=(SelectedLesson(LESSON_ID, REVISION, GUIDANCE),),
            verified_at=NOW.isoformat(),
            expires_at="2027-01-01T05:00:00+00:00",
            repair_attempt_id=None).items():
        object.__setattr__(forged, name, value)
    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-retrieval-unverified"):
        prepare_chat_writer_entry(
            calling_agent="chatgpt", pr_number=PR,
            linked_issue_number=ISSUE, head_sha=HEAD,
            request_comment_id=REQUEST_ID, transport=world,
            verified=forged, now=NOW)


def test_private_key_forged_selector_is_refused_by_prewrite():
    """In-process key import can mint a selector; it gains no authority.

    The main-owned prewrite re-verifies producer evidence from GitHub, so a
    selector backed by retrieval that never happened is refused there.
    """
    from agent_os_execution_service.ckr6_actions_prewrite import (
        prewrite_decision,
    )
    from agent_os_execution_service.ckr6_chat_writer_entry import _VERIFIED_KEY
    from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson

    world = World(auto_result=False)
    handoff = start(world)
    assert handoff.state == "pending" and world.posts == 1
    forged = VerifiedRetrieval(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID,
        task_digest=hashlib.sha256(world.request_body.encode()).hexdigest(),
        status="sufficient", result_comment_id=RESULT_ID,
        guidance=(SelectedLesson(LESSON_ID, REVISION, GUIDANCE),),
        verified_at=NOW.isoformat(),
        expires_at="2027-01-01T05:00:00+00:00",
        _construction_key=_VERIFIED_KEY)
    entry = prepare_chat_writer_entry(
        calling_agent="chatgpt", pr_number=PR, linked_issue_number=ISSUE,
        head_sha=HEAD, request_comment_id=REQUEST_ID, transport=world,
        verified=forged, now=NOW)
    selector = {
        "id": 701, "body": entry.selector_comment,
        "created_at": RESULT_AT, "updated_at": RESULT_AT,
        "user": {"id": 32861845, "login": "Blummer92"},
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{PR}",
        "html_url": f"https://github.com/{REPO}/pull/{PR}#issuecomment-701",
    }
    world.comments.append(selector)
    decision = prewrite_decision(
        {"action": "created", "repository": {"full_name": REPO},
         "sender": {"id": 32861845},
         "issue": {"number": PR,
                   "pull_request": {"url": "https://api.github.com/pr"}},
         "comment": selector},
        transport=world, reader=Reader(world))
    assert decision["admitted"] is False
    assert decision["write_authorized"] is False
    assert decision["worker_executed"] is False


# --- Exact-output mutation kills (focused campaign #4584) ---
from agent_os_execution_service import ckr6_chat_writer_entry as entry_mod  # noqa: E402
from types import SimpleNamespace as _NS  # noqa: E402


def test_cli_journal_exact_resolution(monkeypatch):
    made = []
    monkeypatch.setattr(entry_mod, "FileTaskRequestJournal",
                        lambda path, *, task_id: made.append((path, task_id))
                        or ("journal", path, task_id))
    for name in ("AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR", "XDG_STATE_HOME",
                 "HOME"):
        monkeypatch.delenv(name, raising=False)
    # Explicit flag wins over env; env wins over XDG; XDG over HOME.
    monkeypatch.setenv("AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR", "/env/journal")
    monkeypatch.setenv("XDG_STATE_HOME", "/xdg")
    monkeypatch.setenv("HOME", "/home/tester")
    assert entry_mod._cli_journal("/flag/journal") == (
        "journal", "/flag/journal", "chat-writer-entry")
    assert entry_mod._cli_journal(None) == (
        "journal", "/env/journal", "chat-writer-entry")
    monkeypatch.delenv("AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR")
    assert entry_mod._cli_journal("") == (
        "journal", "/xdg/agent-os/ckr6-chat-entry-journal",
        "chat-writer-entry")
    monkeypatch.delenv("XDG_STATE_HOME")
    assert entry_mod._cli_journal(None) == (
        "journal", "/home/tester/.local/state/agent-os/ckr6-chat-entry-journal",
        "chat-writer-entry")
    # Relative XDG falls back to HOME; relative HOME refuses exactly.
    monkeypatch.setenv("XDG_STATE_HOME", "relative/xdg")
    assert entry_mod._cli_journal(None)[1] == \
        "/home/tester/.local/state/agent-os/ckr6-chat-entry-journal"
    monkeypatch.setenv("HOME", "relative/home")
    with pytest.raises(entry_mod.JournalUnavailable) as exc:
        entry_mod._cli_journal(None)
    assert str(exc.value) == "journal-dir-unavailable"
    monkeypatch.delenv("HOME")
    monkeypatch.delenv("XDG_STATE_HOME")
    with pytest.raises(entry_mod.JournalUnavailable) as exc:
        entry_mod._cli_journal(None)
    assert str(exc.value) == "journal-dir-unavailable"
    # Relative explicit/env journal dirs refuse exactly.
    for bad in ("relative/journal", ".", ".."):
        with pytest.raises(entry_mod.JournalUnavailable) as exc:
            entry_mod._cli_journal(bad)
        assert str(exc.value) == "journal-dir-unavailable"
    monkeypatch.setenv("AGENT_OS_CKR6_CHAT_ENTRY_JOURNAL_DIR", "rel/env")
    with pytest.raises(entry_mod.JournalUnavailable):
        entry_mod._cli_journal(None)


def _main_args(*extra):
    return ["--calling-agent", "chatgpt", "--pr-number", str(PR),
            "--confirm-pr", str(PR), "--linked-issue-number", str(ISSUE),
            "--head-sha", HEAD, "--task-summary", "Repair it.", *extra]


def test_main_exact_outputs(monkeypatch, capsys):
    # Confirm mismatch: exact JSON (sorted keys), rc 1, no journal/transport.
    args = _main_args()
    args[args.index("--confirm-pr") + 1] = str(PR + 1)
    assert entry_mod.main(args) == 1
    assert capsys.readouterr().out == \
        '{"reason": "confirm-pr-mismatch", "state": "blocked"}\n'
    # Missing confirm also mismatches.
    args = [a for a in _main_args() if a not in ("--confirm-pr", str(PR))]
    # (the PR number appears twice; rebuild explicitly)
    args = ["--calling-agent", "chatgpt", "--pr-number", str(PR),
            "--linked-issue-number", str(ISSUE), "--head-sha", HEAD,
            "--task-summary", "Repair it."]
    assert entry_mod.main(args) == 1
    assert capsys.readouterr().out == \
        '{"reason": "confirm-pr-mismatch", "state": "blocked"}\n'
    # Journal unavailable blocks before transport, exact JSON.
    def bad_journal(_dir):
        raise entry_mod.JournalUnavailable("journal-dir-unavailable")
    monkeypatch.setattr(entry_mod, "_cli_journal", bad_journal)
    monkeypatch.setattr(entry_mod, "default_transport",
                        lambda: pytest.fail("transport must not be used"))
    assert entry_mod.main(_main_args()) == 1
    assert capsys.readouterr().out == (
        '{"reason": "chat-writer-journal-unavailable", '
        '"state": "blocked"}\n')
    # Blocked handoff: exact reason passthrough.
    monkeypatch.setattr(entry_mod, "_cli_journal", lambda d: ("j", d))
    monkeypatch.setattr(entry_mod, "default_transport", lambda: "transport")
    seen = {}
    def blocked(**kw):
        seen.update(kw)
        raise ChatWriterEntryBlocked("chat-writer-issue-mismatch")
    monkeypatch.setattr(entry_mod, "start_chat_coding_task", blocked)
    assert entry_mod.main(_main_args("--request-journal-dir", "/tmp/j")) == 1
    assert capsys.readouterr().out == \
        '{"reason": "chat-writer-issue-mismatch", "state": "blocked"}\n'
    assert seen == {
        "calling_agent": "chatgpt", "pr_number": PR,
        "linked_issue_number": ISSUE, "head_sha": HEAD,
        "task_summary": "Repair it.", "transport": "transport",
        "request_journal": ("j", "/tmp/j"),
        "resume_request_comment_id": None}
    # Ready -> rc 0, pending -> rc 2; exact sorted JSON of to_dict.
    for state, rc in (("ready", 0), ("pending", 2)):
        monkeypatch.setattr(
            entry_mod, "start_chat_coding_task",
            lambda state=state, **kw: _NS(
                state=state,
                to_dict=lambda: {"state": state, "b": 1, "a": 2}))
        assert entry_mod.main(_main_args()) == rc
        assert capsys.readouterr().out == \
            f'{{"a": 2, "b": 1, "state": "{state}"}}\n'
    # Resume by id skips the journal entirely.
    monkeypatch.setattr(entry_mod, "_cli_journal",
                        lambda d: pytest.fail("journal must be skipped"))
    seen.clear()
    def resumed(**kw):
        seen.update(kw)
        return _NS(state="ready", to_dict=lambda: {"state": "ready"})
    monkeypatch.setattr(entry_mod, "start_chat_coding_task", resumed)
    assert entry_mod.main(
        _main_args("--resume-request-comment-id", "700")) == 0
    capsys.readouterr()
    assert seen["request_journal"] is None
    assert seen["resume_request_comment_id"] == 700


def test_legacy_chat_cli_imports_existing_dispatcher(monkeypatch):
    from agent_os_execution_service import ckr6_actions_hosted_writer as hosted
    seen = []
    def existing_cli(argv, *, legacy_chat_entry=False):
        seen.append((argv, legacy_chat_entry))
        return 2
    monkeypatch.setattr(hosted, "main", existing_cli)
    assert entry_mod.main(["--pr-number", str(PR)]) == 2
    assert seen == [(["chat-entry", "--pr-number", str(PR)], True)]


