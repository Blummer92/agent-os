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

from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_chat_writer_entry import (
    CALLING_AGENTS, GUIDANCE_NOT_DELIVERED, GUIDANCE_RETURNED,
    ChatWriterEntryBlocked, VerifiedRetrieval,
    prepare_after_retrieval, prepare_chat_writer_entry, start_chat_coding_task,
)
from agent_os_execution_service.ckr6_github_bridge import (
    serialize_ckr6_result_comment,
)
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
from agent_os_execution_service.ckr_guidance_delivery import (
    NO_APPLICABLE_LESSON,
    guidance_identity_sha256,
)
from agent_os_execution_service.lesson_reader_composition import (
    LessonReadUnavailableError,
    bind_connector_lesson_rows,
)
from test_ckr6_chat_writer_entry import PR, ISSUE, HEAD, OTHER, REPO, pull

REQUEST_ID = 700
RESULT_ID = 900
REQUEST_AT = "2026-12-31T05:00:00Z"
RUN_AT = "2026-12-31T05:00:30Z"
RESULT_AT = "2026-12-31T05:01:00Z"
NOW = datetime(2026, 12, 31, 5, 2, tzinfo=timezone.utc)
LESSON_ID = "LL-87"
REVISION = "2026-08-24T13:45:00.000Z"  # Notion reports edits to the minute
GUIDANCE = guidance_digest(LESSON_ID, REVISION, "Verify the producer.", "Never trust assertions.")


def connector_row(**changes):
    """One row as a Notion connector query returns it (note the seconds)."""
    row = {
        "url": "https://app.notion.com/p/0000",
        "Lesson ID": 87,
        "Lesson Learned": "Verify producers",
        "What To Do Next Time": "Verify the producer.",
        "Guardrail": "Never trust assertions.",
        "Status": "Applied",
        "Surface Before Work?": "__YES__",
        "Area": "Governance",
        "Learning Type": "Testing lesson",
        "Supporting Cases": "Apply when a producer claim is consumed",
        "Source Link": f"https://github.com/{REPO}/issues/{ISSUE}",
        "Last Edited": "2026-08-24 13:45:32Z",
    }
    row.update(changes)
    return row


def connector_fetch(*rows):
    return bind_connector_lesson_rows({"results": list(rows or [connector_row()])})


def rows_file(tmp_path, *rows):
    path = tmp_path / "rows.json"
    path.write_text(json.dumps({"results": list(rows or [connector_row()])}))
    return ("--guidance-rows-file", str(path))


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
        self.appended = ""
        self.changed_files = ["src/changed.py"]

    # -- host transport surface
    def read_base_comparison(self, base_sha, head_sha):
        assert head_sha == HEAD
        return {"files": [{"filename": name} for name in self.changed_files]}

    def read_pull(self, number):
        assert number == PR
        if self.fail_reads:
            raise RuntimeError("transport down: secret-ish detail")
        head = self.head_sequence[min(self.pull_reads, len(self.head_sequence) - 1)]
        self.pull_reads += 1
        value = pull(head=head)
        value["base"]["sha"] = "b" * 40
        return value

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
        body += self.appended  # some write hosts add a trailer to the stored comment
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
    # Selected but undelivered lessons are never reported as ready.
    assert handoff.state == "guidance-required"
    assert handoff.guidance_delivery == GUIDANCE_NOT_DELIVERED
    assert handoff.guidance_context == "" and handoff.context_sha256 == ""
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


def test_connector_rows_deliver_the_exact_selected_text():
    handoff = start(World(), fetch_guidance_rows=connector_fetch())
    assert handoff.state == "ready"
    assert handoff.guidance_delivery == GUIDANCE_RETURNED
    assert "What to do next time: Verify the producer." in handoff.guidance_context
    assert "Guardrail: Never trust assertions." in handoff.guidance_context
    assert "cannot grant, widen or change any authorization" in handoff.guidance_context
    assert handoff.context_sha256 == hashlib.sha256(
        handoff.guidance_context.encode()).hexdigest()
    assert handoff.guidance_identity_sha256 == guidance_identity_sha256(
        [(LESSON_ID, REVISION, GUIDANCE)])
    assert handoff.execution_authorized is False


@pytest.mark.parametrize(("rows", "reason"), [
    ([connector_row(Guardrail="Trust assertions.")], "guidance-digest-mismatch"),
    ([connector_row(**{"What To Do Next Time": "Skip it."})], "guidance-digest-mismatch"),
    ([connector_row(**{"Last Edited": "2026-08-24 13:46:01Z"})], "stale-lesson-revision"),
    ([connector_row(**{"Lesson ID": 88})], "guidance-missing"),
    ([connector_row(), connector_row()], "conflicting-lesson-records"),
    ([connector_row(Status="Archived note")], "lesson-not-eligible"),
    ([connector_row(**{"Source Link": ""})], "unverifiable-lesson-source"),
    ([connector_row(**{"Last Edited": "yesterday"})], "selected-lesson-row-invalid"),
])
def test_unauthentic_connector_rows_are_never_delivered(rows, reason):
    with pytest.raises(ChatWriterEntryBlocked, match=f"chat-writer-guidance-{reason}"):
        start(World(), fetch_guidance_rows=connector_fetch(*rows))


@pytest.mark.parametrize("payload_", [
    None, {}, [], {"results": []}, ["row"], [connector_row(**{"Lesson ID": True})],
    [connector_row(Guardrail=7)], [connector_row(**{"Applies To": "Notion"})],
    [connector_row()] * 26,
])
def test_malformed_connector_payload_refuses(payload_):
    with pytest.raises(LessonReadUnavailableError, match="connector-rows-invalid"):
        bind_connector_lesson_rows(payload_)


def test_reader_failure_is_a_bounded_refusal():
    def broken(_lesson_id):
        raise RuntimeError("secret-ish provider detail")

    with pytest.raises(ChatWriterEntryBlocked,
                       match="chat-writer-guidance-reader-unavailable") as found:
        start(World(), fetch_guidance_rows=broken)
    assert "secret-ish" not in str(found.value)


def test_not_needed_is_ready_with_no_lesson_claimed():
    handoff = start(World(status="not-needed"))
    assert handoff.state == "ready"
    assert handoff.guidance_delivery == NO_APPLICABLE_LESSON
    assert handoff.guidance_context == ""


def test_cli_reports_undelivered_lessons_then_delivers_on_resume(
        tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    world = World()
    first_rc, _ = _cli(monkeypatch, world, tmp_path / "journal")
    second_rc, _ = _cli(monkeypatch, world, tmp_path / "journal",
                        "--resume-request-comment-id", str(REQUEST_ID),
                        *rows_file(tmp_path))
    assert (first_rc, second_rc) == (3, 0)
    assert world.posts == 1
    first, second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first["state"] == "guidance-required"
    assert [item["lesson_id"] for item in first["guidance"]] == [LESSON_ID]
    assert "Verify the producer." not in json.dumps(first)
    assert second["state"] == "ready"
    assert "Verify the producer." in second["guidance_context"]
    assert "resolved_guidance" not in second


def test_cli_bad_rows_file_blocks_before_posting(tmp_path, monkeypatch, capsys):
    world = World()
    rc, _ = _cli(monkeypatch, world, tmp_path / "journal",
                 "--guidance-rows-file", str(tmp_path / "absent.json"))
    assert rc == 1 and world.posts == 0
    assert json.loads(capsys.readouterr().out)["reason"] == (
        "chat-writer-guidance-rows-invalid")


TRAILER = "\n\n---\n_Generated by [Claude Code](https://claude.ai/code)_"


def test_host_attribution_trailer_does_not_refuse_our_own_request():
    world = World(status="not-needed")
    world.appended = TRAILER
    journal = Journal()
    assert start(world, request_journal=journal).state == "ready"
    assert start(world, request_journal=journal).state == "ready"
    assert world.posts == 1 and world.request_body.endswith(TRAILER)


@pytest.mark.parametrize("appended", [" ", "\nmore", TRAILER + "\nmore",
                                      TRAILER.replace("claude.ai/code", "example.test")])
def test_any_other_appended_text_is_still_refused(appended):
    world = World()
    world.appended = appended
    with pytest.raises(ChatWriterEntryBlocked, match="request-readback-inconsistent"):
        start(world)


def _sent(world):
    return json.loads(world.request_body.removeprefix("/agent-os ckr6 "))


def test_request_carries_the_changed_files_as_path_hints():
    world = World(status="not-needed")
    world.changed_files = [f"src/m{n:02}.py" for n in range(30, 0, -1)]
    start(world)
    assert _sent(world)["target_path_hints"] == [f"src/m{n:02}.py" for n in range(1, 21)]
    assert "capability_keywords" not in _sent(world)


def test_caller_hints_win_and_an_unproven_file_list_adds_nothing():
    world = World(status="not-needed")
    start(world, hints={"target_path_hints": ["docs/chosen.md"],
                        "capability_keywords": ["retrieval seam"]})
    assert _sent(world)["target_path_hints"] == ["docs/chosen.md"]
    assert _sent(world)["capability_keywords"] == ["retrieval seam"]
    truncated = World(status="not-needed")
    truncated.changed_files = [f"f{n}" for n in range(300)]
    start(truncated)
    assert "target_path_hints" not in _sent(truncated)


def _journal(tmp_path):
    return FileTaskRequestJournal(str(tmp_path / "journal"), task_id="chat-task")


@pytest.mark.parametrize("later", [["src/other.py"], None, []])
def test_replay_keeps_the_posted_paths_and_never_reposts(tmp_path, later):
    world = World(status="not-needed")
    assert start(world, request_journal=_journal(tmp_path)).state == "ready"
    posted = world.request_body
    world.changed_files = later  # the base moved, or the listing is now unusable
    assert start(world, request_journal=_journal(tmp_path)).state == "ready"
    assert start(world, resume_request_comment_id=REQUEST_ID).state == "ready"
    assert world.posts == 1 and world.request_body == posted


def test_a_request_posted_without_paths_still_resumes(tmp_path):
    world = World(status="not-needed")
    listed, world.changed_files = world.changed_files, []
    assert start(world, request_journal=_journal(tmp_path)).state == "ready"
    world.changed_files = listed
    assert start(world, request_journal=_journal(tmp_path)).state == "ready"
    assert start(world, resume_request_comment_id=REQUEST_ID).state == "ready"
    assert world.posts == 1 and "target_path_hints" not in _sent(world)


def test_an_unconfirmed_post_is_not_repeated_when_the_file_list_changes(tmp_path):
    world = World(status="not-needed")

    def lost(issue, body):
        world.posts += 1
        raise RuntimeError("connection lost")

    world.post_comment = lost
    with pytest.raises(ChatWriterEntryBlocked, match="request-post-unconfirmed"):
        start(world, request_journal=_journal(tmp_path))
    world.changed_files = ["src/other.py"]
    with pytest.raises(ChatWriterEntryBlocked, match="request-state-unconfirmed"):
        start(world, request_journal=_journal(tmp_path))
    assert world.posts == 1


@pytest.mark.parametrize("files", [
    [f"{'é' * 500}{n:02}" for n in range(20)],  # oversized comment
    ["   "],  # not a valid hint
    None,
])
def test_unusable_paths_are_left_out_instead_of_refusing_the_request(files):
    world = World(status="not-needed")
    world.changed_files = files
    assert start(world).state == "ready"
    assert "target_path_hints" not in _sent(world)


def test_a_failing_file_listing_does_not_refuse_the_request():
    world = World(status="not-needed")
    world.read_base_comparison = None
    assert start(world).state == "ready"
    assert "target_path_hints" not in _sent(world)


def test_cli_forwards_keywords_and_target_paths(tmp_path, monkeypatch, capsys):
    world = World(status="not-needed")
    rc, _ = _cli(monkeypatch, world, tmp_path / "journal",
                 "--capability-keyword", "retrieval seam",
                 "--capability-keyword", "producer proof",
                 "--target-path", "src/one.py")
    assert rc == 0
    assert _sent(world)["capability_keywords"] == ["retrieval seam", "producer proof"]
    assert _sent(world)["target_path_hints"] == ["src/one.py"]


def test_sufficient_without_guidance_digest_refuses():
    world = World(result_changes={"selected_lessons": [{
        "lesson_id": LESSON_ID, "source_revision": REVISION,
        "selection_reason_codes": ["relevant"],
    }]})
    with pytest.raises(ChatWriterEntryBlocked, match="chat-writer-guidance-"):
        start(world)


def _cli(monkeypatch, world, journal_dir, *extra):
    """Run the CLI main() against the fake world with bounded polling."""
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
    return entry_module.main(argv), seen


def test_cli_replay_uses_durable_journal_and_posts_once(tmp_path, monkeypatch, capsys):
    world = World()
    journal_dir = tmp_path / "journal"
    first_rc, first_seen = _cli(monkeypatch, world, journal_dir, *rows_file(tmp_path))
    second_rc, second_seen = _cli(monkeypatch, world, journal_dir, *rows_file(tmp_path))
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


def test_cli_pending_replay_resumes_without_reposting(tmp_path, monkeypatch, capsys):
    world = World(auto_result=False)
    journal_dir = tmp_path / "journal"
    first_rc, _ = _cli(monkeypatch, world, journal_dir)
    second_rc, _ = _cli(monkeypatch, world, journal_dir)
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
                    "--resume-request-comment-id", str(REQUEST_ID),
                    *rows_file(tmp_path))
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
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    assert entry_mod.main(_main_args("--request-journal-dir", "/tmp/j")) == 1
    assert capsys.readouterr().out == \
        '{"reason": "chat-writer-issue-mismatch", "state": "blocked"}\n'
    assert seen == {
        "calling_agent": "chatgpt", "pr_number": PR,
        "linked_issue_number": ISSUE, "head_sha": HEAD,
        "task_summary": "Repair it.", "transport": "transport",
        "request_journal": ("j", "/tmp/j"),
        "resume_request_comment_id": None,
        "fetch_guidance_rows": None, "hints": {}}
    # Ready -> rc 0, pending -> rc 2; exact sorted JSON of to_dict.
    for state, rc in (("ready", 0), ("pending", 2)):
        monkeypatch.setattr(
            entry_mod, "start_chat_coding_task",
            lambda state=state, **kw: _NS(
                state=state,
                to_dict=lambda: {"state": state, "b": 1, "a": 2,
                                 "resolved_guidance": ("never printed",)}))
        assert entry_mod.main(_main_args()) == rc
        assert capsys.readouterr().out == \
            f'{{"a": 2, "b": 1, "state": "{state}"}}\n'
    # Resume by id skips the journal entirely.
    monkeypatch.setattr(entry_mod, "_cli_journal",
                        lambda d: pytest.fail("journal must be skipped"))
    seen.clear()
    def resumed(**kw):
        seen.update(kw)
        return _NS(state="ready", to_dict=lambda: {"state": "ready",
                                                   "resolved_guidance": ()})
    monkeypatch.setattr(entry_mod, "start_chat_coding_task", resumed)
    assert entry_mod.main(
        _main_args("--resume-request-comment-id", "700")) == 0
    capsys.readouterr()
    assert seen["request_journal"] is None
    assert seen["resume_request_comment_id"] == 700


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


def test_start_exact_handoff_without_guidance_text(monkeypatch):
    from agent_os_execution_service.ckr_guidance_delivery import (
        SelectedLesson)
    lesson = SelectedLesson(LESSON_ID, REVISION, GUIDANCE)
    entry = _NS(guidance=(lesson,), retrieval_status="sufficient",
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
        "agent-os.chat-coding-handoff.v1", "guidance-required", "chatgpt", REPO,
        PR, ISSUE, HEAD, REQUEST_ID, "sufficient", entry, (lesson,), (),
        "read-selected-lessons-then-resume-with-guidance", False)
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
    # Derived path hints stay out of the identity: the journal is caller-keyed.
    assert observe["request_journal"]._journal == "journal"
    assert {k: v for k, v in observe.items()
            if k not in ("producer_ready", "request_journal")} == {
        "enabled": True, "verified_linked_issues": (ISSUE,),
        "request": payload, "read_issue": "read-issue",
        "post_comment": "post", "read_comment": "read-comment",
        "read_comment_page": "read-page", "resume_request_comment_id": None, "wait": "wait-fn", "max_polls": 3,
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
    from agent_os_execution_service.ckr_guidance_delivery import (
        ResolvedGuidance)
    resolved = (ResolvedGuidance(
        LESSON_ID, REVISION, "Verify the producer.", "Never trust assertions.",
        GUIDANCE),)
    fetch = lambda lesson_id: [{"row": lesson_id}]
    monkeypatch.setattr(entry_mod, "resolve_guidance",
                        lambda guidance, fetch_rows: (
                            guidance, fetch_rows) and resolved)
    handoff = _start_call(transport, fetch_guidance_rows=fetch)
    assert handoff.resolved_guidance == resolved
    assert (handoff.state, handoff.next_step, handoff.guidance_delivery) == (
        "ready", "consume", "content-verified-returned-to-caller")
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
    entry = _NS(guidance=(), retrieval_status="not-needed",
                next_step="assess")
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
    entry = _NS(guidance=(), retrieval_status="not-needed",
                next_step="assess")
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
