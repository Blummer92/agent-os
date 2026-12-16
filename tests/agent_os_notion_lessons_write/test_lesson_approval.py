"""One owner-approved PR lesson through the real runner, writer and readback.

GitHub and Notion are in-memory fakes at the HTTP boundary. Nothing here is
evidence of a hosted run or a live Notion write.
"""
from copy import deepcopy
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

PR, HEAD, FIX, MOVED = 4400, "a" * 40, "b" * 40, "c" * 40
SOURCE_ID = "00000000-0000-0000-0000-000000000001"
STAMP = "2026-12-16T12:00:00Z"
BASE = f"https://github.com/{REPOSITORY}"
API = f"https://api.github.com/repos/{REPOSITORY}"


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


class World:
    """Fake GitHub and Notion sharing one HTTP opener."""

    def __init__(self):
        self.pull = {
            "number": PR, "state": "open", "draft": False, "merged": False, "mergeable_state": "clean",
            "head": {"sha": HEAD}, "base": {"ref": "main", "repo": {"id": REPOSITORY_ID}},
        }
        self.comments, self.refs, self.pages, self.posts = [], set(), [], 0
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
        if url == API + "/git/refs":
            ref = json.loads(request.data)
            if ref["ref"] in self.refs:
                raise urllib.error.HTTPError(url, 422, "exists", {}, None)
            self.refs.add(ref["ref"])
            return Reply({"ref": ref["ref"], "object": {"sha": ref["sha"]}}, 201)
        if url == "https://api.notion.com/v1/pages" and method == "POST":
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
        number = 138 + len(self.pages)
        props = {name: {"type": kind, kind: [] if kind in ("rich_text", "multi_select", "title") else None}
                 for name, kind in WRITABLE_TYPES.items()}
        for name, value in body["properties"].items():
            props[name] = {"type": WRITABLE_TYPES[name], **value}
        # The live database sets no Status default, so a new page has none.
        props["Status"] = {"type": "select", "select": None}
        props["Surface Before Work?"] = {"type": "checkbox", "checkbox": False}
        props["Lesson ID"] = {"type": "unique_id", "unique_id": {"prefix": "LL", "number": number}}
        self.pages.append({
            "id": f"00000000-0000-0000-0000-{number:012d}", "parent": body["parent"],
            "last_edited_time": "2026-12-16T14:00:00.000Z", "properties": props,
            "archived": False, "in_trash": False})
        if self.lose_reply:
            raise TimeoutError("reply lost")
        return Reply({"id": self.pages[-1]["id"]})

    def read(self, _client, action, **payload):
        if action == "get_data_source":
            schema = {name: {"type": kind} for name, kind in
                      {**WRITABLE_TYPES, "Lesson ID": "unique_id", "Status": "select"}.items()}
            schema["Area"]["select"] = {"options": [{"name": "Testing"}]}
            schema["Learning Type"]["select"] = {"options": [{"name": "QA feedback"}]}
            return {"id": SOURCE_ID, "properties": schema}
        if action == "get_page":
            return deepcopy(next(p for p in self.pages if p["id"] == payload["page_id"]))
        rows = [] if self.hide_rows else self.pages
        if "filter" in payload:
            title = payload["filter"]["title"]["equals"]
            rows = [p for p in rows if p["properties"]["Lesson Learned"]["title"][0]["text"]["content"] == title]
        return {"results": deepcopy(rows), "has_more": False}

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
        env = {"GITHUB_EVENT_NAME": "issue_comment", "GITHUB_REF": "refs/heads/main",
               "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "d" * 40,
               "GITHUB_TOKEN": "synthetic-github", "NOTION_TOKEN": "synthetic-notion",
               live.DATA_SOURCE_ENV: SOURCE_ID}
        with patch.dict(os.environ, env, clear=True), self.network(), \
                patch.object(live.LessonsReadback, "_read", lambda c, a, **p: self.read(c, a, **p)), \
                patch.object(live.LessonsReadback, "verify_binding", lambda c: c.source_id):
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
    assert result["lesson_id"] == "LL-138"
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


# ------------------------------------------------------------------ drafting


def test_proposal_shows_evidence_text_and_commands_together(world):
    proposal = world.propose()
    body = world.comments[0]["body"]
    for value in (*finding()["evidence"].values(), *proposal.properties.values()):
        assert " ".join(value.split()) in " ".join(body.split())
    assert f"/agent-os lesson-approve {HEAD} {proposal.digest}" in body
    assert f"/agent-os lesson-reject {HEAD} {proposal.digest}" in body
    assert COMMAND_PREFIX + proposal.request_id in body


@pytest.mark.parametrize("change", [
    {"reusable_rule_proven": False}, {"signal": "ordinary-pass"}, {"signal": "expected-test-failure"},
])
def test_nothing_reusable_means_no_proposal(world, change):
    value = finding()
    value["candidate"].update(change)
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
    ("verification_url", None), ("fix", "hidden‮text"),
])
def test_drafting_needs_linked_finding_and_a_fix_in_the_pr(world, field, value):
    bad = finding()
    bad["evidence"][field] = value
    with world.network(), pytest.raises(WriteBlocked, match="lesson-evidence-invalid"):
        la.draft(PR, bad)


def test_drafting_refuses_activation_fields_and_unreadable_lessons(world):
    for metadata in ({**finding()["metadata"], "Status": "New"}, {"Area": "Testing"}):
        with world.network(), pytest.raises(WriteBlocked, match="lesson-proposal-invalid"):
            la.draft(PR, finding(metadata=metadata))


def test_publication_path_imports_with_only_the_workflow_source_paths():
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": "src:08_Tooling/workflow-scheduler/src:."}
    code = "import scripts.agent_os_notion_lessons_write.lesson_approval as m; m.approved_lesson"
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)
