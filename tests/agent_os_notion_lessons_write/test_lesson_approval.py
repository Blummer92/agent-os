"""One owner-approved PR lesson through the real runner, reader, writer and readback.

GitHub and Notion are in-memory fakes at the HTTP boundary. Nothing here is
evidence of a hosted run or a live Notion write.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "08_Tooling" / "agent-os-execution-service" / "src"))

from scripts.agent_os_notion_lessons_write import lesson_approval as la
from scripts.agent_os_notion_lessons_write import live
from scripts.agent_os_notion_lessons_write.admission import (
    COMMAND_PREFIX, OWNER_ID, REPOSITORY, REPOSITORY_ID, WORKFLOW_REF, WriteBlocked,
)
from scripts.agent_os_notion_lessons_write.catalog import WRITABLE_TYPES
from scripts.agent_os_notion_lessons_write.runner import main
from scripts.agent_os_notion_lessons_write.sanitize_receipt import sanitize
from scripts.agent_os_notion_read_request.binding_verification import LESSONS_LEARNED_REFERENCE_PAGE_ID
from tests.agent_os_notion_lessons_write.test_writer import SOURCE_ID

PR, HEAD, FIX, MOVED = 4400, "a" * 40, "b" * 40, "c" * 40
STAMP = "2026-12-16T12:00:00Z"
BASE = f"https://github.com/{REPOSITORY}"
API = f"https://api.github.com/repos/{REPOSITORY}"
NOTION = "https://api.notion.com/v1"


def finding(**changes):
    value = {
        "head_sha": HEAD,
        "candidate": {
            "source_reference": f"{BASE}/pull/{PR}",
            "signal": "substantive-review-finding",
            "failure_signature": "timeout-reported-as-suite-failure",
            "ecosystem": "python", "capability_kind": "quality-assurance",
            "lesson_summary": "A timed out suite is not a failed suite",
            "what_happened": "QA reported a failing verdict when the suite only hit its time limit.",
            "severity": "medium", "owner_agent": "qa",
            "canonical_github_refs": [f"{BASE}/pull/{PR}"],
            "evidence_refs": [f"{BASE}/pull/{PR}#issuecomment-1"],
            "what_to_do_next_time": "Give no verdict unless the suite exits 0 or 1.",
            "guardrail": "Test the timeout exit code beside pass and fail.",
            "reusable_rule_proven": True,
        },
        "metadata": {"Area": "Testing",
                     "Supporting Cases": "Apply when a runner maps process exit codes to a QA verdict"},
        "evidence": {
            "finding": "Exit 124 was recorded as a failed suite.",
            "finding_url": f"{BASE}/pull/{PR}#issuecomment-1",
            "fix": "Any exit code other than 0 or 1 gives no verdict.",
            "fix_commit": FIX,
            "verification": "The timeout test failed before the fix and passes after it.",
            "verification_url": f"{BASE}/actions/runs/123",
        },
    }
    value.update(changes)
    return value


def row(page_id, number, title=None):
    """One page as Notion API version 2026-03-11 returns it."""
    props = {name: {"type": kind, kind: [] if kind in ("rich_text", "multi_select", "title") else None}
             for name, kind in WRITABLE_TYPES.items()}
    if title is not None:
        props["Lesson Learned"]["title"] = [{"type": "text", "text": {"content": title}, "plain_text": title}]
    props["Status"] = {"type": "select", "select": None}
    props["Surface Before Work?"] = {"type": "checkbox", "checkbox": False}
    props["Lesson ID"] = {"type": "unique_id", "unique_id": {"prefix": "LL", "number": number}}
    return {"id": page_id or f"00000000-0000-0000-0000-{number:012d}",
            "parent": {"type": "data_source_id", "data_source_id": SOURCE_ID},
            "last_edited_time": "2026-12-16T14:00:00.000Z", "properties": props,
            "is_archived": False, "in_trash": False}


class World:
    """Fake GitHub and Notion sharing one HTTP opener."""

    def __init__(self):
        self.pull = {
            "number": PR, "state": "open", "draft": False, "merged": False, "mergeable_state": "clean",
            "head": {"sha": HEAD}, "base": {"ref": "main", "repo": {"id": REPOSITORY_ID}},
        }
        self.comments, self.refs, self.pages, self.posts = [], set(), [], 0
        self.anchor = {**row(LESSONS_LEARNED_REFERENCE_PAGE_ID, 1), "properties": {}}
        self.hide_rows = self.lose_reply = False

    # -- GitHub
    def comment(self, body, *, user=OWNER_ID, edited=False):
        login = "Blummer92" if user == OWNER_ID else "someone-else"
        row = {"id": 1000 + len(self.comments), "body": body, "created_at": STAMP,
               "updated_at": "2026-12-16T13:00:00Z" if edited else STAMP,
               "user": {"id": user, "login": login, "type": "User"}}
        self.comments.append(row)
        return row

    def merge(self):
        self.pull.update(merged=True, state="closed")

    def open(self, request, timeout):
        url, method = request.full_url, request.get_method()
        if url.startswith(NOTION) and (method, url) != ("POST", NOTION + "/pages"):
            return Reply(self.read(url[len(NOTION):], json.loads(request.data or b"{}")))
        if url == API + "/git/refs":
            ref = json.loads(request.data)
            if ref["ref"] in self.refs:
                raise urllib.error.HTTPError(url, 422, "exists", {}, None)
            self.refs.add(ref["ref"])
            return Reply({"ref": ref["ref"], "object": {"sha": ref["sha"]}}, 201)
        if url == NOTION + "/pages":
            return self.create(json.loads(request.data))
        assert method == "GET" and url.startswith(API), url
        path = url[len(API):]
        if path == f"/pulls/{PR}":
            return Reply(self.pull)
        if path == f"/pulls/{PR}/commits?per_page=100&page=1":
            return Reply([{"sha": FIX}, {"sha": HEAD}])
        if path.startswith(f"/issues/{PR}/comments?per_page=100&page="):
            page = int(path.rsplit("=", 1)[1])
            return Reply(self.comments[(page - 1) * 100:page * 100])
        if path == "/issues/3417":
            return Reply({"number": 3417, "state": "open"})
        if path == "/issues/comments/99":
            return Reply({**self.request, "issue_url": API + "/issues/3417"})
        raise AssertionError(url)

    # -- Notion
    def create(self, body):
        self.posts += 1
        # The live database sets no Status default, so a new page has none.
        page = row(None, 138 + len(self.pages))
        for name, value in body["properties"].items():
            page["properties"][name] = {"type": WRITABLE_TYPES[name], **value}
        self.pages.append(page)
        if self.lose_reply:
            raise TimeoutError("reply lost")
        return Reply({"id": page["id"]})

    def read(self, path, body):
        if path == f"/data_sources/{SOURCE_ID}":
            schema = {name: {"type": kind} for name, kind in
                      {**WRITABLE_TYPES, "Lesson ID": "unique_id", "Status": "select"}.items()}
            schema["Area"]["select"] = {"options": [{"name": "Testing"}]}
            schema["Learning Type"]["select"] = {"options": [{"name": "QA feedback"}]}
            schema["Applies To"]["multi_select"] = {"options": [{"name": "Notion"}, {"name": "Drive"}]}
            return {"id": SOURCE_ID, "properties": schema}
        if path.startswith("/pages/"):
            return next(page for page in (self.anchor, *self.pages) if page["id"] == path[7:])
        assert path == f"/data_sources/{SOURCE_ID}/query", path
        rows = [] if self.hide_rows else self.pages
        if "filter" in body:
            title = body["filter"]["title"]["equals"]
            rows = [page for page in rows
                    if page["properties"]["Lesson Learned"]["title"][0]["text"]["content"] == title]
        start = int(body.get("start_cursor", 0))
        end = start + body["page_size"]
        more = end < len(rows)
        return {"results": rows[start:end], "has_more": more, "next_cursor": str(end) if more else None}

    # -- flow
    def propose(self, value=None):
        with self.network():
            body = la.draft(PR, value or finding())
        self.comment(body)
        return la.read_proposal(body)

    def decide(self, verb, proposal, **kwargs):
        return self.comment(f"/agent-os lesson-{verb} {proposal.head} {proposal.digest}", **kwargs)

    def network(self):
        return patch("urllib.request.build_opener", return_value=self)

    def publish(self, proposal, tmp_path):
        self.request = {"id": 99, "body": COMMAND_PREFIX + proposal.request_id, "created_at": STAMP,
                        "updated_at": STAMP, "user": {"id": OWNER_ID, "login": "Blummer92", "type": "User"}}
        event = {"action": "created", "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID},
                 "issue": {"number": 3417, "state": "open"}, "comment": self.request}
        (tmp_path / "event.json").write_text(json.dumps(event))
        (tmp_path / "execution-started").touch()  # workflow marker before execute
        env = {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_REF": "refs/heads/main",
               "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "d" * 40,
               "GITHUB_TOKEN": "synthetic-github", "NOTION_TOKEN": "synthetic-notion",
               live.DATA_SOURCE_ENV: SOURCE_ID}
        with patch.dict(os.environ, env, clear=True), self.network(), \
                patch("urllib.request.urlopen", self.open):
            code = main(["--phase", "execute", "--event", str(tmp_path / "event.json"),
                         "--output", str(tmp_path / "result.json")])
        return code, sanitize(tmp_path), json.loads((tmp_path / "result.json").read_text())


class Reply(io.BytesIO):
    def __init__(self, value, status=200):
        super().__init__(json.dumps(value).encode())
        self.status = status
        self.headers = {}


@pytest.fixture
def world():
    return World()


def refused(world, proposal, tmp_path, reason):
    before = (world.posts, len(world.pages), set(world.refs))
    code, public, _ = world.publish(proposal, tmp_path)
    assert (code, public["status"], public["reason_code"], public["write_attempts"]) == (1, "blocked", reason, 0)
    assert (world.posts, len(world.pages), world.refs) == before


def test_one_approved_lesson_is_published_once_and_read_back(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()

    code, public, result = world.publish(proposal, tmp_path)

    assert (code, public["status"], public["independent_state"]) == (0, "persisted", "verified-current-state")
    assert (result["lesson_id"], result["comment_id"]) == ("LL-138", 99)
    assert world.posts == len(world.pages) == 1
    written = world.pages[0]["properties"]
    assert written["Guardrail"]["rich_text"][0]["text"]["content"] == proposal.properties["Guardrail"]
    assert written["Status"]["select"] is None and written["Surface Before Work?"]["checkbox"] is False

    # The same request again reuses the page and writes nothing.
    code, public, _ = world.publish(proposal, tmp_path)
    assert (code, public["status"], public["write_attempts"]) == (0, "unchanged", 0)
    # Even while Notion's search cannot see the first page yet.
    world.hide_rows = True
    refused(world, proposal, tmp_path, "create-reservation-already-exists")
    assert world.posts == len(world.pages) == 1


def test_a_lost_create_reply_is_never_posted_again(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    world.lose_reply = world.hide_rows = True
    code, public, _ = world.publish(proposal, tmp_path)
    assert (code, public["status"]) == (1, "uncertain")
    refused(world, proposal, tmp_path, "create-reservation-already-exists")
    assert world.posts == 1


def test_unmerged_pr_publishes_nothing(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    refused(world, proposal, tmp_path, "lesson-pr-not-merged")
    world.pull["state"] = "closed"  # closed without merging
    refused(world, proposal, tmp_path, "lesson-pr-not-merged")


def test_merge_into_another_branch_is_not_a_merge_to_main(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    world.pull["base"]["ref"] = "release"
    refused(world, proposal, tmp_path, "lesson-pr-not-merged")


def test_merge_without_lesson_approval_publishes_nothing(world, tmp_path):
    proposal = world.propose()
    world.comment("LGTM, merging")
    world.merge()
    refused(world, proposal, tmp_path, "lesson-approval-missing")


@pytest.mark.parametrize("kwargs", [{"user": 5}, {"edited": True}])
def test_only_an_unedited_owner_approval_counts(world, tmp_path, kwargs):
    proposal = world.propose()
    world.decide("approve", proposal, **kwargs)
    world.merge()
    refused(world, proposal, tmp_path, "lesson-approval-missing")


def test_approval_for_an_earlier_revision_is_stale(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.pull["head"]["sha"] = MOVED
    world.merge()
    refused(world, proposal, tmp_path, "lesson-approval-stale")


def test_approval_command_naming_another_revision_does_not_count(world, tmp_path):
    proposal = world.propose()
    world.comment(f"/agent-os lesson-approve {MOVED} {proposal.digest}")
    world.merge()
    refused(world, proposal, tmp_path, "lesson-approval-missing")


def test_changing_the_proposed_text_after_approval_is_stale(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    original = world.comments[0]["body"]
    world.comments[0]["body"] = original.replace("exits 0 or 1", "exits 0")
    refused(world, proposal, tmp_path, "lesson-approval-stale")
    # Visible text that no longer matches the bound record is refused too.
    world.comments[0]["body"] = original.replace("Exit 124 was", "Exit 125 was", 1)
    refused(world, proposal, tmp_path, "lesson-approval-stale")


@pytest.mark.parametrize("verb", ["reject", "edit"])
def test_a_later_reject_or_edit_withdraws_approval(world, tmp_path, verb):
    proposal = world.propose()
    world.decide("approve", proposal)
    if verb == "edit":
        world.comment(f"/agent-os lesson-edit {HEAD} {proposal.digest}\nGuardrail: Shorter rule.")
    else:
        world.decide(verb, proposal)
    world.merge()
    refused(world, proposal, tmp_path, "lesson-approval-missing")


def test_a_later_approval_replaces_a_rejection(world, tmp_path):
    proposal = world.propose()
    world.decide("reject", proposal)
    world.decide("approve", proposal)
    world.merge()
    assert world.publish(proposal, tmp_path)[0] == 0


def test_owner_edit_makes_a_new_proposal_that_needs_its_own_approval(world, tmp_path):
    first = world.propose()
    world.decide("approve", first)
    world.comment(f"/agent-os lesson-edit {HEAD} {first.digest}\nGuardrail: Test every exit code.")
    with world.network():
        body = la.revise(PR, first.digest)
    world.comment(body)
    second = la.read_proposal(body)
    assert second.digest != first.digest
    assert second.properties == {**first.properties, "Guardrail": "Test every exit code."}
    world.merge()
    refused(world, second, tmp_path, "lesson-approval-missing")
    world.decide("approve", second)
    assert world.publish(second, tmp_path)[0] == 0
    assert world.pages[0]["properties"]["Guardrail"]["rich_text"][0]["text"]["content"] == "Test every exit code."
    refused(world, first, tmp_path, "lesson-approval-missing")


@pytest.mark.parametrize("guardrail,outcome", [
    (None, (0, "unchanged", "direct-duplicate-reused")),
    ("Reject unknown exit codes.", (1, "blocked", "possible-semantic-duplicate")),
])
def test_an_approved_duplicate_creates_no_new_page(world, tmp_path, guardrail, outcome):
    first = world.propose()
    changed = finding()
    changed["candidate"]["lesson_summary"] = "A timed out suite is not one failed suite result"
    changed["candidate"]["guardrail"] = guardrail or changed["candidate"]["guardrail"]
    second = world.propose(changed)
    world.decide("approve", first)
    world.decide("approve", second)
    world.merge()
    assert world.publish(first, tmp_path)[0] == 0
    code, public, _ = world.publish(second, tmp_path)
    assert (code, public["status"], public["reason_code"]) == outcome
    assert public["write_attempts"] == 0 and world.posts == len(world.pages) == 1


def test_approval_withdrawn_during_the_run_stops_before_reservation(world, tmp_path):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    read = world.read

    def withdraw_then_read(*args, **kwargs):
        if len(world.comments) == 2:
            world.decide("reject", proposal)
        return read(*args, **kwargs)

    world.read = withdraw_then_read
    refused(world, proposal, tmp_path, "lesson-approval-missing")


def test_each_lesson_needs_its_own_approval(world, tmp_path):
    first = world.propose()
    other = finding()
    other["candidate"].update(lesson_summary="Pin linters before comparing reports",
                              failure_signature="unpinned-linter-drift")
    second = world.propose(other)
    world.decide("approve", first)
    world.merge()
    refused(world, second, tmp_path, "lesson-approval-missing")
    assert world.publish(first, tmp_path)[0] == 0


def test_approval_is_found_beyond_the_first_page_of_comments(world, tmp_path):
    for _ in range(130):
        world.comment("chatter")
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    assert world.publish(proposal, tmp_path)[0] == 0


@pytest.mark.parametrize("existing,reason", [
    (["Same title"], "existing-lesson-requires-reviewed-update-entry"),
    (["Same title"] * 2, "ambiguous-lesson"),
    (["Unrelated"] * 201, "incomplete-duplicate-scan"),
])
def test_the_public_receipt_names_why_an_approved_lesson_was_refused(world, tmp_path, existing, reason):
    value = finding()
    value["candidate"]["lesson_summary"] = "Same title"
    proposal = world.propose(value)
    world.decide("approve", proposal)
    world.merge()
    world.pages = [row(None, number, title) for number, title in enumerate(existing, 1)]
    code, public, _ = world.publish(proposal, tmp_path)
    assert (code, public["reason_code"], public["write_attempts"], world.posts) == (1, reason, 0, 0)


@pytest.mark.parametrize("failing,reason", [
    ("/query", "canonical-notion-read-unavailable"), ("/git/refs", "create-reservation-unavailable"),
])
def test_a_provider_outage_is_named_and_writes_nothing(world, tmp_path, failing, reason):
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    answer = world.open

    def outage(request, timeout):
        if request.full_url.endswith(failing):
            raise urllib.error.HTTPError(request.full_url, 500, "down", {}, io.BytesIO(b"{}"))
        return answer(request, timeout)

    world.open = outage
    code, public, _ = world.publish(proposal, tmp_path)
    assert (code, public["reason_code"], public["write_attempts"], world.posts) == (1, reason, 0, 0)


def test_a_lesson_for_several_surfaces_publishes_into_a_two_page_database(world, tmp_path):
    proposal = world.propose(finding(metadata={**finding()["metadata"], "Applies To": ["Notion", "Drive"]}))
    world.decide("approve", proposal)
    world.merge()
    world.pages = [row(None, number, f"Unrelated {number}") for number in range(1, 138)]
    assert world.publish(proposal, tmp_path)[0] == 0
    assert world.pages[-1]["properties"]["Applies To"]["multi_select"] == [{"name": "Notion"}, {"name": "Drive"}]


def test_a_strangers_malformed_proposal_cannot_block_an_approved_lesson(world, tmp_path):
    nested = '{"pr":' + "[" * 20_000 + "]" * 20_000 + "}"
    world.comment(f"{la.MARKER}\n~~~~json\n{nested}\n~~~~", user=5)
    proposal = world.propose()
    world.decide("approve", proposal)
    world.merge()
    assert world.publish(proposal, tmp_path)[0] == 0


# ------------------------------------------------------------------ drafting


def test_proposal_shows_evidence_text_and_commands_together(world):
    proposal = world.propose()
    body = world.comments[0]["body"]
    for value in (*finding()["evidence"].values(), *proposal.properties.values()):
        assert " ".join(value.split()) in " ".join(body.split())
    assert f"/agent-os lesson-approve {HEAD} {proposal.digest}" in body
    assert f"/agent-os lesson-reject {HEAD} {proposal.digest}" in body
    assert COMMAND_PREFIX + proposal.request_id in body


def test_nothing_reusable_means_no_proposal(world):
    value = finding()
    value["candidate"]["signal"] = "ordinary-pass"
    with world.network():
        assert la.draft(PR, value) is None


@pytest.mark.parametrize("pull", [
    {"draft": True}, {"state": "closed"}, {"mergeable_state": "blocked"}, {"head": {"sha": MOVED}},
])
def test_drafting_waits_for_a_ready_pr_at_the_tested_revision(world, pull):
    world.pull.update(pull)
    with world.network(), pytest.raises(WriteBlocked, match="lesson-pr-not-ready"):
        la.draft(PR, finding())


@pytest.mark.parametrize("field,value", [
    ("finding", ""), ("finding_url", "https://example.com/x"), ("fix_commit", MOVED),
    ("verification_url", "https://example.com/x"), ("fix", "hidden‮text"),
])
def test_drafting_needs_linked_finding_and_a_fix_in_the_pr(world, field, value):
    bad = finding()
    bad["evidence"][field] = value
    with world.network(), pytest.raises(WriteBlocked, match="lesson-evidence-invalid"):
        la.draft(PR, bad)


@pytest.mark.parametrize("metadata", [
    {**finding()["metadata"], "Status": "New"}, {**finding()["metadata"], "Guardrail": "Replaced."}, {"Area": "Testing"},
])
def test_metadata_cannot_activate_replace_or_leave_a_lesson_unreadable(world, metadata):
    with world.network(), pytest.raises(WriteBlocked, match="lesson-proposal-invalid"):
        la.draft(PR, finding(metadata=metadata))


@pytest.mark.parametrize("change", [
    {"guardrail": "hidden‮text"},
    {"source_reference": f"{BASE}/pull/1", "canonical_github_refs": [f"{BASE}/pull/1"]},
])
def test_a_lesson_cannot_hide_text_or_credit_another_pr(world, change):
    value = finding()
    value["candidate"].update(change)
    with world.network(), pytest.raises(WriteBlocked, match="lesson-proposal-invalid"):
        la.draft(PR, value)


@pytest.mark.parametrize("edit,reason", [
    (None, "lesson-edit-missing"), ("", "lesson-edit-invalid"), ("Guardrail", "lesson-edit-invalid"),
    (f"Source Link: {BASE}/pull/1", "lesson-edit-invalid"), ("Applies To: Notion", "lesson-edit-invalid"),
])
def test_an_unusable_edit_makes_no_proposal(world, edit, reason):
    proposal = world.propose()
    world.decide("approve", proposal)
    if edit is not None:
        world.comment(f"/agent-os lesson-edit {HEAD} {proposal.digest}\n{edit}")
    with world.network(), pytest.raises(WriteBlocked, match=reason):
        la.revise(PR, proposal.digest)


def test_publication_path_imports_with_only_the_workflow_source_paths():
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": "src:08_Tooling/workflow-scheduler/src:."}
    code = "import scripts.agent_os_notion_lessons_write.lesson_approval as m; m.approved_lesson"
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)


def test_the_documented_command_finds_its_own_packages(tmp_path):
    (tmp_path / "finding.json").write_text("{}")
    # Only the GitHub-reading step is replaced; it then loads what drafting needs.
    code = ("import sys, importlib; from scripts.agent_os_notion_lessons_write import lesson_approval as m\n"
            "m.draft = lambda *_: [importlib.import_module(n) for n in sys.argv[2:]] and None\n"
            "m.main(['--pr', '1', '--finding', sys.argv[1]])")
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "finding.json"),
         "agent_os_execution_service.lesson_learning_loop", "agent_memory_context_manager"],
        cwd=ROOT, env={"PATH": os.environ["PATH"]}, capture_output=True, text=True, check=False)
    assert (result.returncode, result.stderr[:9]) == (0, "No lesson"), result.stderr


def test_the_command_explains_a_missing_file_or_an_unreachable_github(tmp_path):
    (tmp_path / "finding.json").write_text(json.dumps(finding()))
    for path in (tmp_path / "missing.json", tmp_path / "finding.json"):
        result = subprocess.run(
            [sys.executable, "-m", "scripts.agent_os_notion_lessons_write.lesson_approval",
             "--pr", str(PR), "--finding", str(path)],
            cwd=ROOT, env={"PATH": os.environ["PATH"], "https_proxy": "http://127.0.0.1:9"},
            capture_output=True, text=True, check=False)
        assert result.returncode == 1 and result.stderr.startswith("No proposal: ")
        assert "Traceback" not in result.stderr and result.stdout == ""


def test_automatic_lesson_approval_before_merge_is_pending_then_publishes(world, tmp_path):
    from scripts.agent_os_notion_lessons_write import admission
    from scripts.agent_os_notion_lessons_write import runner
    original = world.propose()
    automatic = la._build(PR, HEAD, original.evidence, original.properties, automatic=True)
    world.comments[-1]["body"] = la.render(la._sorted(automatic))
    owner_comment = world.decide("approve", automatic)
    event = {"action": "created",
             "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID},
             "issue": {"number": PR, "pull_request": {}},
             "comment": owner_comment}
    (tmp_path / "event.json").write_text(json.dumps(event))
    env = {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_REF": "refs/heads/main",
           "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1"}
    with patch.dict(os.environ, env, clear=True), world.network():
        assert runner.main(["--phase", "admit", "--event", str(tmp_path / "event.json"),
                            "--output", str(tmp_path / "admission.json")]) == 0
    receipt = json.loads((tmp_path / "admission.json").read_text())
    assert receipt["status"] == "pending"
    assert world.posts == 0
    world.merge()
    merge_event = {"action": "closed",
                   "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID},
                   "pull_request": {**world.pull, "merged": True}}
    (tmp_path / "merge.json").write_text(json.dumps(merge_event))
    env["GITHUB_EVENT_NAME"] = "pull_request"
    with patch.dict(os.environ, env, clear=True), world.network():
        assert runner.main(["--phase", "admit", "--event", str(tmp_path / "merge.json"),
                            "--output", str(tmp_path / "merge-admission.json")]) == 0
    merged = json.loads((tmp_path / "merge-admission.json").read_text())
    assert merged["status"] == "admitted"
    assert merged["request_id"] == automatic.request_id
    assert merged["comment_id"] == owner_comment["id"]


def test_merge_without_approval_is_skipped_and_late_approval_is_admitted(world, tmp_path):
    from scripts.agent_os_notion_lessons_write import admission
    original = world.propose()
    automatic = la._build(PR, HEAD, original.evidence, original.properties, automatic=True)
    world.comments[-1]["body"] = la.render(la._sorted(automatic))
    world.merge()
    event = {"action": "closed",
             "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID},
             "pull_request": dict(world.pull)}
    context = dict(event_name="pull_request", ref="refs/heads/main",
                   workflow_ref=WORKFLOW_REF, run_attempt="1")
    with world.network(), pytest.raises(WriteBlocked, match="lesson-approval-missing"):
        admission.admit(event, **context)
    approval = world.decide("approve", automatic)
    with world.network():
        admitted = admission.admit(event, **context)
    assert admitted.request_id == automatic.request_id
    assert admitted.comment_id == approval["id"]
    assert world.posts == 0


def test_merge_rejects_stale_or_withdrawn_automatic_approval(world):
    from scripts.agent_os_notion_lessons_write import admission
    original = world.propose()
    automatic = la._build(PR, HEAD, original.evidence, original.properties, automatic=True)
    world.comments[-1]["body"] = la.render(la._sorted(automatic))
    world.decide("approve", automatic)
    world.decide("reject", automatic)
    world.merge()
    event = {"action": "closed",
             "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID},
             "pull_request": dict(world.pull)}
    context = dict(event_name="pull_request", ref="refs/heads/main",
                   workflow_ref=WORKFLOW_REF, run_attempt="1")
    with world.network(), pytest.raises(WriteBlocked, match="lesson-approval-missing"):
        admission.admit(event, **context)
    world.decide("approve", automatic)
    world.pull["head"]["sha"] = MOVED
    with world.network(), pytest.raises(WriteBlocked, match="lesson-approval-stale"):
        admission.admit(event, **context)


def test_automatic_lesson_workflow_has_both_event_triggers():
    workflow = (ROOT / ".github/workflows/agent-os-notion-lessons-write.yml").read_text()
    assert "pull_request:\n    types: [closed]" in workflow
    assert "issue_comment:\n    types: [created]" in workflow
    assert "steps.ready.outputs.execute == 'true'" in workflow
    assert "runner --phase" not in workflow
