"""Hermetic two-step GitHub/CKR6 transport tests (no Notion/API credentials)."""
import base64
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_context_manager.agent_native_lesson_relevance import (
    AgentLessonPreparation, prepare_agent_lesson_packet,
)
from agent_memory_context_manager.coding_knowledge_selection import (
    CodingKnowledgeRequest, KnowledgeCurrentness,
)
from agent_memory_context_manager.lesson_preflight import LessonRecordEvidence
from agent_os_execution_service import ckr2_native_github_exchange as x
from agent_os_execution_service.ckr6_github_bridge import _request, envelope_from_event

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
THREAD = 4491
REQUEST_ID = 1001
OWNER_ID = 32861845


def event(*, body=None, comment_id=REQUEST_ID, actor="Blummer92", actor_id=OWNER_ID):
    if body is None:
        payload = {
            "operation": "issue-start", "repository": REPO,
            "issue_number": THREAD,
            "task_reference": f"Fix PR #{THREAD} at exact head {HEAD}",
            "capability_keywords": ["CI recovery"],
            "specialized_knowledge_required": True,
        }
        body = "/agent-os ckr6 " + json.dumps(
            payload, sort_keys=True, separators=(",", ":"),
        )
    comment = {
        "id": comment_id,
        "body": body,
        "user": {"login": actor, "id": actor_id},
        "created_at": "2026-12-27T04:00:00Z",
        "updated_at": "2026-12-27T04:00:00Z",
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{THREAD}",
    }
    return {
        "repository": {"full_name": REPO},
        "issue": {"number": THREAD, "pull_request": {"url": "trusted"}},
        "comment": comment,
    }


def current_pr(head=HEAD, state="open", draft=True):
    return {"number": THREAD, "state": state, "draft": draft, "head": {"sha": head}}


def record():
    return LessonRecordEvidence(
        lesson_id="LL-10",
        source_revision="2026-12-01T00:00:00.000Z",
        title="Retry only after checking previous execution state",
        ecosystem="agent-os",
        capability_kind="quality",
        status="Applied", surface_before_work=True,
        currentness=KnowledgeCurrentness.CURRENT,
        what_to_do_next_time="Inspect the original task claim before another retry.",
        guardrail="Never bypass CKR6.",
        canonical_github_refs=("https://github.com/Blummer92/agent-os/issues/42",),
        evidence_refs=("https://github.com/Blummer92/agent-os/issues/42",),
    )


def mock_preparation(monkeypatch, change_revision=False):
    calls = []
    def make(req, *, repository, issue_number, source_head_sha,
             attempt_binding, agent_id, execute_read, **kwargs):
        assert execute_read is not None
        calls.append((repository, issue_number, source_head_sha, attempt_binding, agent_id))
        lesson = record()
        if change_revision:
            lesson = replace(lesson, source_revision="2026-12-02T00:00:00.000Z")
        packet = prepare_agent_lesson_packet(
            req, (lesson,), repository=repository, issue_number=issue_number,
            source_head_sha=source_head_sha, attempt_binding=attempt_binding,
            agent_id=agent_id, retrieval_complete=True,
        )
        return AgentLessonPreparation(
            packet=packet, effective_request=req, source_records=(lesson,),
        )
    monkeypatch.setattr(x, "prepare_agent_lesson_candidates", make)
    return calls


def assessment(packet):
    return {
        "schema": "agent-os/lesson-assessment/v1",
        "packet_id": packet.packet_id,
        "task_digest": packet.task_digest,
        "assessments": [{
            "lesson_id": "LL-10", "source_revision": packet.candidates[0].source_revision,
            "decision": "relevant", "task_evidence_refs": ["task_reference"],
            "lesson_evidence_refs": ["use_when[0]"],
            "reason_code": "task-condition-matches",
        }],
    }


def assessment_event(packet):
    original = event()
    body = x.ASSESS_COMMAND + json.dumps({
        "request_comment_id": REQUEST_ID,
        "assessment": assessment(packet),
    }, sort_keys=True, separators=(",", ":"))
    return event(body=body, comment_id=REQUEST_ID + 1), original["comment"]


def test_prepare_reuses_existing_owner_ckr6_comment_and_source(monkeypatch):
    calls = mock_preparation(monkeypatch)
    prepared, request_id = x._prepare(event(), current_pr(), lambda _query: {})
    assert request_id == REQUEST_ID
    assert calls == [(REPO, THREAD, HEAD, f"github-comment-{REQUEST_ID}", "chatgpt")]
    assert prepared.packet.candidates[0].lesson_id == "LL-10"
    assert prepared.packet.execution_authorized is False


@pytest.mark.parametrize("changed", [
    {"actor": "Mallory"},
    {"actor_id": 99},
])
def test_only_canonical_owner_comment_accepted(changed):
    with pytest.raises(x.NativeGithubExchangeRefused, match="owner-pr-comment-unverified"):
        x._original_envelope(event(**changed), current_pr())


def test_stale_head_or_edited_or_unbound_request_cannot_prepare(monkeypatch):
    mock_preparation(monkeypatch)
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-request-head-unbound"):
        x._prepare(event(), current_pr(head="b" * 40), lambda _query: {})
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-pr-not-current-draft"):
        x._prepare(event(), current_pr(draft=False), lambda _query: {})
    bad = event()
    bad["issue"]["pull_request"] = None
    with pytest.raises(x.NativeGithubExchangeRefused, match="owner-pr-comment-unverified"):
        x._prepare(bad, current_pr(), lambda _query: {})


def test_private_packet_writes_exact_record_only_in_private_owner_repo(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, request_id = x._prepare(event(), current_pr(), lambda _query: {})
    writes = []
    def fake_api(method, path, token, data=None):
        assert token == "private-test-token"
        if method == "GET":
            return 200, {
                "private": True, "archived": False, "full_name": "Blummer92/PrivateLessons",
                "default_branch": "main", "id": 100,
                "owner": {"login": "Blummer92", "id": OWNER_ID},
            }
        raw = base64.b64decode(data["content"])
        assert b"Inspect the original task claim" in raw
        writes.append((path, raw))
        digest = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\x00" + raw).hexdigest()
        return 201, {"content": {"path": path.split("/contents/", 1)[1], "sha": digest}, "commit": {"sha": HEAD}}
    public = x.publish_private_packet(
        prepared, request_id, repository="Blummer92/PrivateLessons",
        token="private-test-token", api=fake_api,
    )
    assert len(writes) == 1
    assert writes[0][0].endswith(f"/issues/{THREAD}/requests/{REQUEST_ID}.json")
    assert "Inspect the original task claim" not in json.dumps(public)
    assert public["candidate_count"] == 1
    assert public["receiving_session_verified"] is False
    assert public["delivery"] == "private-inbox-created-not-received"
    assert not public["execution_authorized"]


def test_private_packet_cannot_be_written_to_public_repository(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, request_id = x._prepare(event(), current_pr(), lambda _query: {})
    called = []
    def fake_api(method, path, token, data=None):
        called.append(method)
        return 200, {
            "private": False, "archived": False,
            "full_name": "Blummer92/Public",
            "owner": {"login": "Blummer92", "id": OWNER_ID},
        }
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-private-inbox-not-verified"):
        x.publish_private_packet(
            prepared, request_id, repository="Blummer92/Public",
            token="private-test-token", api=fake_api,
        )
    assert called == ["GET"]


def test_returned_owner_assessment_rebuilds_current_packet_and_keeps_ckr6_blocked(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    incoming, original = assessment_event(prepared.packet)
    result = x.verify_assessment_event(incoming, original, current_pr(), lambda _query: {})
    assert result["selected_lesson_ids"] == ["LL-10"]
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["source_head_sha"] == HEAD
    assert result["assessment_source"] == "owner-github-comment-not-provider-attested"
    for flag in (
        "receiving_session_verified", "ckr6_admission_proven",
        "execution_authorized", "github_writes_authorized",
        "merge_authorized", "side_effects_performed",
    ):
        assert result[flag] is False


def test_duplicate_json_keys_and_unknown_envelope_fields_fail_closed(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    incoming, original = assessment_event(prepared.packet)
    incoming["comment"]["body"] = x.ASSESS_COMMAND + '{"request_comment_id":1001,"request_comment_id":1001,"assessment":{}}'
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-assessment-json-invalid"):
        x.verify_assessment_event(incoming, original, current_pr(), lambda _query: {})
    incoming, original = assessment_event(prepared.packet)
    data = json.loads(incoming["comment"]["body"][len(x.ASSESS_COMMAND):])
    data["execution_authorized"] = True
    incoming["comment"]["body"] = x.ASSESS_COMMAND + json.dumps(data)
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-assessment-envelope-invalid"):
        x.verify_assessment_event(incoming, original, current_pr(), lambda _query: {})


def test_assessment_rejects_stale_head_or_revised_original_and_packet(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    incoming, original = assessment_event(prepared.packet)
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-request-head-unbound"):
        x.verify_assessment_event(incoming, original, current_pr(head="b" * 40), lambda _query: {})
    revised = {**original, "updated_at": "2026-12-27T05:00:00Z"}
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-original-comment-unverified"):
        x.verify_assessment_event(incoming, revised, current_pr(), lambda _query: {})
    mock_preparation(monkeypatch, change_revision=True)
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-assessment-verification-failed"):
        x.verify_assessment_event(incoming, original, current_pr(), lambda _query: {})


def test_no_public_result_can_carry_private_text(monkeypatch):
    assert x.PREPARED_MARKER != x.ASSESSED_MARKER
    assert not x.PREPARED_MARKER.startswith("/agent-os")
    assert not x.ASSESSED_MARKER.startswith("/agent-os")
    monkeypatch.setattr(x, "_request_json", lambda *a, **kw: {"id": 99})
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-result-too-large$"):
        x._publish_public(THREAD, x.PREPARED_MARKER, {
            "private_text": "secret" * 1000,
        }, "public-test-token")


def test_source_workflow_reuses_existing_ckr6_not_new_dispatcher():
    root = Path(__file__).resolve().parents[3]
    wf = (root / ".github/workflows/agent-os-ckr6.yml").read_text()
    assert "Stage neutral CKR2 candidate packet in existing private inbox" in wf
    assert "AGENT_OS_CKR2_NATIVE_EXCHANGE_ENABLED == 'enabled'" in wf
    assert "AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED == 'enabled'" in wf
    assert "native-assessment:" in wf
    assert "ckr2_native_github_exchange" in wf
    assert "github.actor == 'Blummer92'" in wf
    assert "agent-os-ckr6-result:v1" not in x.PREPARED_MARKER


def test_short_unexpected_public_field_is_refused(monkeypatch):
    monkeypatch.setattr(x, "_request_json", lambda *_: pytest.fail("invalid POST"))
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._publish_public(THREAD, x.PREPARED_MARKER, {"private_text": "short"}, "token")


def test_false_issue_start_materiality_still_reads():
    incoming = event()
    prefix, body = incoming["comment"]["body"].split("ckr6 ", 1)
    request = json.loads(body)
    request["specialized_knowledge_required"] = False
    request["capability_keywords"] = []
    incoming["comment"]["body"] = prefix + "ckr6 " + json.dumps(request)
    reads = []
    prepared, _ = x._prepare(
        incoming, current_pr(),
        lambda query: reads.append(query) or {"results": [], "has_more": False},
    )
    assert reads
    assert prepared.packet.retrieval_complete


def test_injected_private_transport_requires_repository_id(monkeypatch):
    mock_preparation(monkeypatch)
    prepared, request_id = x._prepare(event(), current_pr(), lambda _: {})
    def api(method, *_args):
        assert method == "GET"
        return 200, {
            "private": True, "archived": False, "full_name": "Blummer92/PrivateLessons",
            "default_branch": "main", "owner": {"login": "Blummer92", "id": OWNER_ID},
        }
    with pytest.raises(x.NativeGithubExchangeRefused, match="inbox-not-verified"):
        x.publish_private_packet(prepared, request_id, repository="Blummer92/PrivateLessons",
                                 token="token", api=api)


@pytest.mark.parametrize("mode", ["prepare", "assess"])
def test_exchange_main_preserves_modes_and_exit_codes(monkeypatch, capsys, mode):
    calls = []
    monkeypatch.setattr(x, "_execute", lambda args: calls.append((args.mode, args.event)))
    assert x.main([mode, "--event", "event.json"]) == 0
    assert calls == [(mode, "event.json")]

    def refuse(_args):
        raise x.NativeGithubExchangeRefused("native-command-refused")

    monkeypatch.setattr(x, "_execute", refuse)
    assert x.main([mode, "--event", "event.json"]) == 1
    assert capsys.readouterr().err == "native-command-refused\n"
    with pytest.raises(SystemExit) as error:
        x.main([mode])
    assert error.value.code == 2


# --- Whole commands: real validators, only HTTP and the source read faked --


BOT = {"login": "github-actions[bot]", "id": 41898282}
OWNER = {"login": "Blummer92", "id": OWNER_ID}
PRIVATE_REPO = {
    "private": True, "archived": False, "full_name": "Blummer92/PrivateLessons",
    "default_branch": "main", "id": 100, "owner": OWNER,
}


def blob(raw):
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


class GitHub:
    """A PR thread and a private inbox that behave like the two REST APIs."""

    def __init__(self, monkeypatch, tmp_path, lessons=("LL-10",)):
        self.tmp_path, self.head, self.next_id = tmp_path, HEAD, REQUEST_ID
        self.rows, self.inbox, self.puts = [], {}, []
        self.lose_public_post = self.lose_private_reply = False
        self.strip_challenge_body = False
        self.on_source_read = lambda: None
        self.lessons = [replace(record(), lesson_id=name) for name in lessons]

        def prepare(req, *, execute_read, **binding):
            self.on_source_read()
            packet = prepare_agent_lesson_packet(
                req, tuple(self.lessons), retrieval_complete=True, **binding)
            return AgentLessonPreparation(
                packet=packet, effective_request=req, source_records=tuple(self.lessons))

        real_publish = x.publish_private_packet
        monkeypatch.setattr(x, "prepare_agent_lesson_candidates", prepare)
        monkeypatch.setattr(x, "_request_json", self.rest)
        monkeypatch.setattr(x, "publish_private_packet",
                            lambda *a, **k: real_publish(*a, **k, api=self.private_api))
        monkeypatch.setattr(x, "resolve_lesson_read_route", lambda: SimpleNamespace(
            execute_read=lambda _query: {}))
        monkeypatch.setenv("GITHUB_TOKEN", "public-test-token")
        monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/PrivateLessons")
        monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-test-token")
        self.request = self.comment(event()["comment"]["body"])

    def comment(self, body, user=OWNER):
        row = {**event()["comment"], "id": self.next_id, "body": body, "user": user}
        self.next_id += 1
        self.rows.append(row)
        return row

    def rest(self, method, path, _token, data=None, *, listing=False):
        assert _token == "public-test-token"
        if method == "POST":
            assert path == f"/repos/{REPO}/issues/{THREAD}/comments"
            if self.lose_public_post:
                x._stop("native-github-http-unavailable")
            row = self.comment(data["body"], BOT)
            if self.strip_challenge_body and data["body"].startswith(x.ASSESSED_MARKER):
                marker, payload = row["body"].split("\n", 1)
                item = json.loads(payload)
                item.pop("lesson_challenges", None)
                row["body"] = marker + "\n" + json.dumps(item)
            return dict(row)
        if "/pulls/" in path:
            return current_pr(head=self.head)
        if "/issues/comments/" in path:
            wanted = int(path.rsplit("/", 1)[1])
            return dict(next(row for row in self.rows if row["id"] == wanted))
        assert method == "GET" and listing
        assert path == (
            f"/repos/{REPO}/issues/{THREAD}/comments"
            "?since=2026-12-27T04%3A00%3A00Z&per_page=100")
        return [dict(row) for row in self.rows]

    def private_api(self, method, path, _token, data=None):
        if method == "GET":
            return 200, PRIVATE_REPO
        name, raw = path.split("/contents/", 1)[1], base64.b64decode(data["content"])
        self.puts.append(raw)
        old = self.inbox.get(name)
        # GitHub updates a file only when "sha" names its current content.
        if data.get("sha") != (None if old is None else blob(old)):
            raise ValueError("handoff-github-http-error")
        self.inbox[name] = raw
        if self.lose_private_reply:
            self.lose_private_reply = False
            raise ValueError("handoff-github-unavailable")
        return (201 if old is None else 200), {
            "content": {"path": name, "sha": blob(raw)}, "commit": {"sha": HEAD}}

    def run(self, mode, comment, capsys):
        file = self.tmp_path / "event.json"
        file.write_text(json.dumps({**event(), "comment": comment}))
        code = x.main([mode, "--event", str(file)])
        return code, capsys.readouterr().err.strip()

    def posted(self, marker):
        return [json.loads(row["body"].split("\n", 1)[1]) for row in self.rows
                if row["user"] == BOT and row["body"].startswith(marker)]

    def answer(self, *relevant, request=None, **changes):
        packet = json.loads(next(iter(self.inbox.values())))["packet"]
        data = {
            "schema": "agent-os/lesson-assessment/v1", "packet_id": packet["packet_id"],
            "task_digest": packet["task_digest"],
            "assessments": [{
                "lesson_id": item["lesson_id"], "source_revision": item["source_revision"],
                "decision": "relevant" if item["lesson_id"] in relevant else "not_relevant",
                "task_evidence_refs": ["task_reference"] if item["lesson_id"] in relevant else [],
                "lesson_evidence_refs": ["use_when[0]"] if item["lesson_id"] in relevant else [],
                "reason_code": "task-condition-matches" if item["lesson_id"] in relevant
                else "task-scope-does-not-match",
            } for item in packet["candidates"]], **changes}
        return self.comment(x.ASSESS_COMMAND + json.dumps({
            "request_comment_id": (request or self.request)["id"], "assessment": data}))


@pytest.fixture
def github(monkeypatch, tmp_path):
    return GitHub(monkeypatch, tmp_path, lessons=("LL-10", "LL-11"))


@pytest.fixture
def staged(github, capsys):
    assert github.run("prepare", github.request, capsys) == (0, "")
    return github


def test_whole_exchange_posts_one_pointer_and_one_advisory_result(staged, capsys):
    pointer, = staged.posted(x.PREPARED_MARKER)
    assert pointer["candidate_count"] == 2 and pointer["coverage_truncated"] is False
    assert staged.run("assess", staged.answer("LL-10"), capsys) == (0, "")
    result, = staged.posted(x.ASSESSED_MARKER)
    assert result["selected_lesson_ids"] == ["LL-10"]
    assert result["lesson_retrieval_status"] == "sufficient"
    assert result["coverage_truncated"] is False
    assert result["ckr6_admission_proven"] is False
    public = json.dumps(staged.rows)
    for private in ("Inspect the original task claim", "Never bypass CKR6."):
        assert private not in public
        assert private in next(iter(staged.inbox.values())).decode()


def test_public_records_say_when_eligible_lessons_were_left_out(monkeypatch, tmp_path, capsys):
    github = GitHub(monkeypatch, tmp_path, lessons=[f"LL-{n}" for n in range(10, 17)])
    assert github.run("prepare", github.request, capsys) == (0, "")
    assert github.run("assess", github.answer("LL-10"), capsys) == (0, "")
    for marker in (x.PREPARED_MARKER, x.ASSESSED_MARKER):
        row, = github.posted(marker)
        assert row["coverage_truncated"] is True


# D4: one judgment per packet, whatever became of it.


@pytest.mark.parametrize("erase_reply", (False, True))
def test_refused_reply_consumes_the_packet(staged, capsys, erase_reply):
    bad = staged.answer("LL-10", assessments=[])
    assert staged.run("assess", bad, capsys) == (1, "native-assessment-verification-failed")
    refusal, = staged.posted(x.REFUSED_MARKER)
    assert refusal["assessment_comment_id"] == bad["id"]
    if erase_reply:
        staged.rows.remove(bad)
    code, reason = staged.run("assess", staged.answer("LL-11"), capsys)
    assert (code, reason) == (1, "native-assessment-already-submitted")
    assert staged.posted(x.ASSESSED_MARKER) == []
    # Re-running the refused reply neither succeeds nor posts again.
    if not erase_reply:
        assert staged.run("assess", bad, capsys)[0] == 1
    assert len(staged.posted(x.REFUSED_MARKER)) == 1


def test_refused_reply_consumes_the_packet_even_if_no_refusal_was_posted(staged, capsys):
    staged.lose_public_post = True
    assert staged.run("assess", staged.answer("LL-10", assessments=[]), capsys)[0] == 1
    staged.lose_public_post = False
    assert staged.posted(x.REFUSED_MARKER) == []
    assert staged.run("assess", staged.answer("LL-11"), capsys) == (
        1, "native-assessment-already-submitted")


def test_unreadable_earlier_reply_consumes_the_packet(staged, capsys):
    staged.comment(x.ASSESS_COMMAND + "{not json")
    assert staged.run("assess", staged.answer("LL-11"), capsys) == (
        1, "native-assessment-already-submitted")


def test_reply_to_another_request_does_not_consume_this_packet(staged, capsys):
    staged.answer("LL-11", request={"id": REQUEST_ID - 1})
    assert staged.run("assess", staged.answer("LL-10"), capsys) == (0, "")


def test_first_reply_can_be_verified_again_after_an_outage(staged, capsys):
    first = staged.answer("LL-10")
    second = staged.answer("LL-11")
    staged.on_source_read = lambda: (_ for _ in ()).throw(TimeoutError())
    assert staged.run("assess", first, capsys) == (1, "native-canonical-preview-unavailable")
    staged.on_source_read = lambda: None
    assert staged.run("assess", second, capsys)[0] == 1
    assert staged.run("assess", first, capsys) == (0, "")
    result, = staged.posted(x.ASSESSED_MARKER)
    assert result["selected_lesson_ids"] == ["LL-10"]


def test_accepted_reply_cannot_be_followed_by_another(staged, capsys):
    first = staged.answer("LL-10")
    assert staged.run("assess", first, capsys)[0] == 0
    for reply in (first, staged.answer("LL-11")):
        assert staged.run("assess", reply, capsys) == (1, "native-assessment-already-submitted")
    assert len(staged.posted(x.ASSESSED_MARKER)) == 1


def test_changed_source_consumes_the_packet(staged, capsys):
    reply = staged.answer("LL-10")
    staged.lessons[0] = replace(staged.lessons[0], source_revision="2026-12-03T00:00:00.000Z")
    assert staged.run("assess", reply, capsys) == (1, "native-assessment-verification-failed")
    assert len(staged.posted(x.REFUSED_MARKER)) == 1


# D7: recover an interrupted prepare without ever changing what was stored.


def test_prepare_recovers_after_the_public_post_failed(github, capsys):
    github.lose_public_post = True
    assert github.run("prepare", github.request, capsys) == (1, "native-github-http-unavailable")
    stored = dict(github.inbox)
    assert len(stored) == 1 and github.posted(x.PREPARED_MARKER) == []
    github.lose_public_post = False
    assert github.run("prepare", github.request, capsys) == (0, "")
    assert github.inbox == stored
    assert len(github.posted(x.PREPARED_MARKER)) == 1
    assert github.run("assess", github.answer("LL-10"), capsys) == (0, "")


def test_prepare_recovers_when_only_the_private_reply_was_lost(github, capsys):
    github.lose_private_reply = True
    assert github.run("prepare", github.request, capsys) == (0, "")
    assert len(github.posted(x.PREPARED_MARKER)) == 1


def test_prepare_never_replaces_a_different_stored_packet(github, capsys):
    github.lose_public_post = True
    github.run("prepare", github.request, capsys)
    stored = dict(github.inbox)
    github.lose_public_post = False
    github.lessons[0] = replace(github.lessons[0], guardrail="A different rule.")
    assert github.run("prepare", github.request, capsys) == (
        1, "native-private-publication-unavailable")
    assert github.inbox == stored and github.posted(x.PREPARED_MARKER) == []


def test_repeated_prepare_does_not_post_a_second_pointer(staged, capsys):
    assert staged.run("prepare", staged.request, capsys) == (0, "")
    assert len(staged.posted(x.PREPARED_MARKER)) == 1
    assert staged.run("assess", staged.answer("LL-10"), capsys) == (0, "")
    # Nor does it reopen a packet that was already judged.
    assert staged.run("prepare", staged.request, capsys) == (
        1, "native-assessment-already-submitted")


# Exchange guards that no earlier test exercised.


def test_assessment_without_a_staged_packet_is_refused(github, capsys):
    github.run("prepare", github.request, capsys)
    github.rows = [row for row in github.rows if row["user"] == OWNER]
    assert github.run("assess", github.answer("LL-10"), capsys) == (
        1, "native-staging-unverified")


@pytest.mark.parametrize("field", ("packet_id", "task_digest", "source_head_sha"))
def test_pointer_for_another_packet_is_refused(staged, capsys, field):
    pointer = staged.rows[1]
    value = json.loads(pointer["body"].split("\n", 1)[1])
    value[field] = "c" * len(value[field])
    pointer["body"] = x.PREPARED_MARKER + "\n" + json.dumps(value)
    assert staged.run("assess", staged.answer("LL-10"), capsys) == (
        1, "native-staging-mismatch")


def test_forged_duplicate_or_malformed_pointers_are_refused(staged, capsys):
    pointer = staged.rows[1]
    reply = staged.answer("LL-10")
    staged.rows.append({**pointer, "id": 5000})
    assert staged.run("assess", reply, capsys) == (1, "native-staging-unverified")
    staged.rows[-1] = {**pointer, "id": 5000, "body": x.PREPARED_MARKER + "\n{bad"}
    assert staged.run("assess", reply, capsys) == (1, "native-stage-lookup-incomplete")
    staged.rows.pop()
    pointer["user"] = {"login": "github-actions[bot]", "id": 7}
    assert staged.run("assess", reply, capsys) == (1, "native-staging-unverified")


def test_newer_request_or_full_listing_is_refused(staged, capsys):
    reply = staged.answer("LL-10")
    staged.comment(staged.request["body"])
    assert staged.run("assess", reply, capsys) == (1, "native-request-superseded")
    staged.rows.pop()
    for _ in range(100):
        staged.comment("unrelated", BOT)
    assert staged.run("assess", reply, capsys) == (1, "native-stage-lookup-incomplete")


@pytest.mark.parametrize("mode", ("prepare", "assess"))
def test_head_that_moves_during_the_read_is_refused(github, capsys, mode):
    comment = github.request
    if mode == "assess":
        github.run("prepare", comment, capsys)
        comment = github.answer("LL-10")
    before = len(github.rows)
    github.on_source_read = lambda: setattr(github, "head", "b" * 40)
    assert github.run(mode, comment, capsys) == (1, "native-pr-head-changed")
    assert len(github.rows) == before


def test_comment_that_changes_during_the_read_is_refused(github, capsys):
    github.on_source_read = lambda: github.rows[0].update(body="edited")
    assert github.run("prepare", dict(github.request), capsys) == (1, "native-comment-changed")
    assert github.inbox == {}


@pytest.mark.parametrize("changed,code", [
    ({"updated_at": "2026-12-27T05:00:00Z"}, "native-comment-not-immutable"),
    ({"issue_url": f"https://api.github.com/repos/{REPO}/issues/1"}, "native-comment-thread-mismatch"),
])
def test_edited_or_moved_request_cannot_prepare(changed, code):
    incoming = event()
    incoming["comment"].update(changed)
    with pytest.raises(x.NativeGithubExchangeRefused, match=code):
        x._prepare(incoming, current_pr(), lambda _query: {})


def test_only_issue_start_prepares_and_ids_must_be_publishable(monkeypatch):
    mock_preparation(monkeypatch)
    envelope = envelope_from_event(event(), expected_repository=REPO, allowed_actor="Blummer92")
    with monkeypatch.context() as patch:
        patch.setattr(x, "envelope_from_event",
                      lambda *_a, **_k: replace(envelope, operation="failed-repair"))
        with pytest.raises(x.NativeGithubExchangeRefused, match="only-on-issue-start"):
            x._prepare(event(), current_pr(), lambda _query: {})
    long_id = replace(record(), lesson_id="LL-1234567890")
    monkeypatch.setitem(globals(), "record", lambda: long_id)
    with pytest.raises(x.NativeGithubExchangeRefused, match="nonpublic-lesson-identity"):
        x._prepare(event(), current_pr(), lambda _query: {})


@pytest.mark.parametrize("status,content", [
    (202, {}), (201, {"sha": "0" * 40}), (201, {"path": "elsewhere"}),
])
def test_unverified_private_write_posts_no_pointer(github, capsys, status, content):
    real = github.private_api

    def api(method, *args):
        code, body = real(method, *args)
        if method == "PUT":
            code, body = status, {**body, "content": {**body["content"], **content}}
        return code, body
    github.private_api = api
    assert github.run("prepare", github.request, capsys) == (
        1, "native-private-create-not-verified")
    assert github.posted(x.PREPARED_MARKER) == []


def test_oversize_packet_is_not_written(github, capsys, monkeypatch):
    monkeypatch.setattr(x, "_MAX_PRIVATE", 100)
    assert github.run("prepare", github.request, capsys)[0] == 1
    assert github.puts == []


@pytest.mark.parametrize("marker,changed", [
    ("PREPARED_MARKER", {"merge_authorized": True}),
    ("PREPARED_MARKER", {"coverage_truncated": "yes"}),
    ("ASSESSED_MARKER", {"lesson_retrieval_status": "private lesson text"}),
    ("ASSESSED_MARKER", {"ckr6_admission_proven": True}),
    ("ASSESSED_MARKER", {"coverage_truncated": 1}),
    ("REFUSED_MARKER", {"assessment_comment_id": 1}),
    ("REFUSED_MARKER", {"outcome": "private lesson text"}),
])
def test_public_record_with_a_changed_field_is_not_posted(
    staged, capsys, monkeypatch, marker, changed,
):
    marker = getattr(x, marker)
    if marker == x.ASSESSED_MARKER:
        staged.run("assess", staged.answer("LL-10"), capsys)
    elif marker == x.REFUSED_MARKER:
        staged.run("assess", staged.answer("LL-10", assessments=[]), capsys)
    value, = staged.posted(marker)
    x._validate_public(THREAD, marker, value)
    monkeypatch.setattr(x, "_request_json", lambda *_: pytest.fail("invalid POST"))
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._publish_public(THREAD, marker, {**value, **changed}, "token")


def test_both_workflow_steps_need_both_owner_opt_ins():
    import yaml

    root = Path(__file__).resolve().parents[3]
    jobs = yaml.safe_load((root / ".github/workflows/agent-os-ckr6.yml").read_text())["jobs"]
    prepare, = (step for step in jobs["execute"]["steps"] if step.get("id") == "ckr2_native_prepare")
    for condition in (prepare["if"], jobs["native-assessment"]["if"]):
        assert "&& vars.AGENT_OS_CKR2_NATIVE_EXCHANGE_ENABLED == 'enabled' " in condition
        assert "&& vars.AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED == 'enabled' " in condition
        assert "||" not in condition


def test_reply_must_be_newer_than_the_request_it_names(staged, capsys):
    reply = staged.answer("LL-10", request={"id": 10_000})
    assert staged.run("assess", reply, capsys) == (1, "native-assessment-request-id-invalid")


@pytest.mark.parametrize("changed", [{"private": False}, {"id": 0}, {"archived": True}])
def test_unverified_private_inbox_receives_nothing(github, capsys, monkeypatch, changed):
    monkeypatch.setitem(globals(), "PRIVATE_REPO", {**PRIVATE_REPO, **changed})
    assert github.run("prepare", github.request, capsys) == (
        1, "native-private-inbox-not-verified")
    assert github.puts == []


def _assessed(monkeypatch, decision, reason_code, challenge=None):
    mock_preparation(monkeypatch)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    judged = assessment(prepared.packet)
    judged["assessments"][0].update(decision=decision, reason_code=reason_code)
    if challenge is not None:
        judged["assessments"][0]["challenge"] = challenge
    body = x.ASSESS_COMMAND + json.dumps(
        {"request_comment_id": REQUEST_ID, "assessment": judged},
        sort_keys=True, separators=(",", ":"),
    )
    return x.verify_assessment_event(
        event(body=body, comment_id=REQUEST_ID + 1), event()["comment"],
        current_pr(), lambda _query: {},
    )


def test_challenge_on_an_unselected_lesson_is_recorded_not_dropped(monkeypatch):
    result = _assessed(monkeypatch, "not_relevant", "task-scope-does-not-match", {
        "reason_code": "outdated", "concern": "PRIVATE-CONCERN",
        "proposed_guidance": "PRIVATE-PROPOSAL", "alternative_lesson_id": None,
    })
    assert result["selected_lesson_ids"] == []
    assert result["lesson_challenges"] == [{
        "lesson_id": "LL-10",
        "source_revision": "2026-12-01T00:00:00.000Z",
        "reason_code": "outdated",
        "alternative_lesson_id": None,
        "canonical_github_refs": ["https://github.com/Blummer92/agent-os/issues/42"],
        "canonical_refs_omitted": False,
        "review_required": True,
    }]
    assert "PRIVATE-" not in json.dumps(result)
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)


def test_assessment_without_a_challenge_records_none(monkeypatch):
    result = _assessed(monkeypatch, "relevant", "task-condition-matches")
    assert result["lesson_challenges"] == []
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)


@pytest.mark.parametrize("tampered", [
    {"review_required": False},
    {"reason_code": "approve-and-publish"},
    {"concern": "leaked text"},
    {"canonical_github_refs": ["https://example.com/private"]},
    {"alternative_lesson_id": "LL-10"},
    {"reason_code": "better-alternative", "alternative_lesson_id": None},
    {"source_revision": "+"},
    {"source_revision": "2026-12-01T00:00:00"},
    {"source_revision": "2026-13-01T00:00:00Z"},
    {"source_revision": "2026-12-01 00:00:00+00:00"},
    {"source_revision": "2026-12-01T00:00:00.000000000000000000000Z"},
    {"canonical_github_refs": ["#42", "#42"]},
    {"canonical_refs_omitted": "yes"},
    {"canonical_refs_omitted": 1},
])
def test_tampered_public_challenge_is_refused(monkeypatch, tampered):
    result = _assessed(monkeypatch, "not_relevant", "task-scope-does-not-match", {
        "reason_code": "outdated", "concern": "c",
        "proposed_guidance": None, "alternative_lesson_id": None,
    })
    result["lesson_challenges"][0].update(tampered)
    with pytest.raises(x.NativeGithubExchangeRefused):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)


def test_five_maximal_challenges_still_fit_one_public_reply(monkeypatch):
    result = _assessed(monkeypatch, "relevant", "task-condition-matches")
    result["lesson_challenges"] = [{
        "lesson_id": f"LL-99999999{n}",
        "source_revision": "2026-12-01T00:00:00.000Z",
        "reason_code": "conflicting-evidence",
        "alternative_lesson_id": f"LL-99999998{n}",
        "canonical_github_refs": [
            f"https://github.com/Blummer92/agent-os/issues/999999999{n}",
            f"https://github.com/Blummer92/agent-os/pull/999999998{n}",
        ],
        "canonical_refs_omitted": True, "review_required": True,
    } for n in range(5)]
    stored = {}

    def fake(method, path, _token, data=None, listing=False):
        assert _token == "public-test-token"
        if method == "POST":
            assert path == f"/repos/{REPO}/issues/{THREAD}/comments"
            stored.update(id=99, body=data["body"], user=dict(BOT),
                          issue_url=f"https://api.github.com/repos/{REPO}/issues/{THREAD}")
            return {"id": 99}
        assert method == "GET"
        assert method == "GET"
        assert path == f"/repos/{REPO}/issues/comments/99"
        return dict(stored)

    monkeypatch.setattr(x, "_request_json", fake)
    x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")
    assert len(stored["body"].encode()) <= x._MAX_PUBLIC_REPLY


# C1: a returned ID must not mask a missing or altered stored challenge.

def _challenge_result(monkeypatch):
    return _assessed(monkeypatch, "not_relevant", "task-scope-does-not-match", {
        "reason_code": "outdated", "concern": "c",
        "proposed_guidance": None, "alternative_lesson_id": None,
    })


@pytest.mark.parametrize("stored_change", [
    {"body": "lost"},
    {"id": 100},
    {"issue_url": f"https://api.github.com/repos/{REPO}/issues/1"},
    {"user": {"login": "Mallory", "id": 41898282}},
    {"user": {"login": "github-actions[bot]", "id": 7}},
    {"user": None},
])
def test_publication_readback_mismatch_is_unverified(monkeypatch, stored_change):
    result = _challenge_result(monkeypatch)
    stored = {}

    def fake(method, path, _token, data=None, listing=False):
        assert _token == "public-test-token"
        if method == "POST":
            assert path == f"/repos/{REPO}/issues/{THREAD}/comments"
            stored.update(id=99, body=data["body"], user=dict(BOT),
                          issue_url=f"https://api.github.com/repos/{REPO}/issues/{THREAD}")
            if stored_change.get("body") == "lost":
                marker, payload = data["body"].split("\n", 1)
                item = json.loads(payload)
                item.pop("lesson_challenges", None)
                stored["body"] = marker + "\n" + json.dumps(item)
            else:
                stored.update(stored_change)
            return {"id": 99}
        assert method == "GET"
        assert path == f"/repos/{REPO}/issues/comments/99"
        return dict(stored)

    monkeypatch.setattr(x, "_request_json", fake)
    with pytest.raises(x.NativeGithubExchangeRefused,
                       match="^native-public-comment-unverified$"):
        x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")


def test_publication_readback_outage_is_uncertain_not_success(monkeypatch):
    result = _challenge_result(monkeypatch)

    def fake(method, path, _token, data=None, listing=False):
        if method == "POST":
            return {"id": 99}
        x._stop("native-github-http-unavailable")

    monkeypatch.setattr(x, "_request_json", fake)
    with pytest.raises(x.NativeGithubExchangeRefused,
                       match="^native-github-http-unavailable$"):
        x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")


def test_stored_body_losing_challenges_fails_and_spends_packet(staged, capsys):
    staged.strip_challenge_body = True
    reply = staged.answer("LL-10")
    # Attach a challenge to the reply assessment.
    prefix, payload = reply["body"].split(x.ASSESS_COMMAND, 1)
    data = json.loads(payload)
    data["assessment"]["assessments"][0]["challenge"] = {
        "reason_code": "outdated", "concern": "c",
        "proposed_guidance": None, "alternative_lesson_id": None,
    }
    reply["body"] = x.ASSESS_COMMAND + json.dumps(data)
    assert staged.run("assess", reply, capsys) == (
        1, "native-public-comment-unverified")
    # Reconcile before retry: the stored verdict spends the packet, so the
    # same reply is never posted a second time.
    staged.strip_challenge_body = False
    assert staged.run("assess", reply, capsys) == (
        1, "native-assessment-already-submitted")
    assert len(staged.posted(x.ASSESSED_MARKER)) == 1


# C2: duplicate lessons or selections are impossible combinations.

def test_duplicate_challenge_or_selection_is_refused(monkeypatch):
    result = _challenge_result(monkeypatch)
    result["lesson_challenges"] = result["lesson_challenges"] * 2
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result = _challenge_result(monkeypatch)
    result["selected_lesson_ids"] = ["LL-10", "LL-10"]
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result["selected_lesson_ids"] = ["LL-10", "LL-11"]
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)


def test_better_alternative_with_named_alternative_is_recorded(monkeypatch):
    # Two previewed lessons so the alternative is inside the bound packet.
    lessons = [record(), replace(record(), lesson_id="LL-11")]

    def make(req, *, repository, issue_number, source_head_sha,
             attempt_binding, agent_id, execute_read, **kwargs):
        packet = prepare_agent_lesson_packet(
            req, tuple(lessons), repository=repository, issue_number=issue_number,
            source_head_sha=source_head_sha, attempt_binding=attempt_binding,
            agent_id=agent_id, retrieval_complete=True)
        return AgentLessonPreparation(
            packet=packet, effective_request=req, source_records=tuple(lessons))

    monkeypatch.setattr(x, "prepare_agent_lesson_candidates", make)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    judged = {
        "schema": "agent-os/lesson-assessment/v1",
        "packet_id": prepared.packet.packet_id,
        "task_digest": prepared.packet.task_digest,
        "assessments": [{
            "lesson_id": item.lesson_id, "source_revision": item.source_revision,
            "decision": "not_relevant", "task_evidence_refs": [],
            "lesson_evidence_refs": [], "reason_code": "task-scope-does-not-match",
        } for item in prepared.packet.candidates],
    }
    judged["assessments"][0]["challenge"] = {
        "reason_code": "better-alternative", "concern": "c",
        "proposed_guidance": None, "alternative_lesson_id": "LL-11",
    }
    # Challenge evidence must be bound; relevant-style refs on the item.
    judged["assessments"][0].update(
        task_evidence_refs=["task_reference"], lesson_evidence_refs=["use_when[0]"])
    body = x.ASSESS_COMMAND + json.dumps(
        {"request_comment_id": REQUEST_ID, "assessment": judged},
        sort_keys=True, separators=(",", ":"))
    result = x.verify_assessment_event(
        event(body=body, comment_id=REQUEST_ID + 1), event()["comment"],
        current_pr(), lambda _query: {})
    assert result["lesson_challenges"][0]["alternative_lesson_id"] == "LL-11"
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)


# C3: withheld canonical references are visible, never silently empty.

@pytest.mark.parametrize("refs,published,omitted", [
    (("https://github.com/Blummer92/agent-os/commit/" + "a" * 40,), [], True),
    (("https://github.com/Blummer92/agent-os/blob/main/README.md",), [], True),
    (("#42", "#43", "#44"), ["#42", "#43"], True),
    (("#42", "#42"), ["#42"], False),
    (("#42", "https://github.com/Blummer92/agent-os/pull/7"),
     ["#42", "https://github.com/Blummer92/agent-os/pull/7"], False),
])
def test_withheld_canonical_refs_are_flagged(monkeypatch, refs, published, omitted):
    original = record()
    monkeypatch.setitem(globals(), "record", lambda: replace(
        original, canonical_github_refs=refs, evidence_refs=refs))
    result = _challenge_result(monkeypatch)
    challenge, = result["lesson_challenges"]
    assert challenge["canonical_github_refs"] == published
    assert challenge["canonical_refs_omitted"] is omitted
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)


# C4: legacy v1 history keeps its spent classification.

@pytest.mark.parametrize("shape", ["legacy", "inconsistent", "refused"])
def test_prior_verdict_history_spends_packet(staged, capsys, shape):
    pointer, = staged.posted(x.PREPARED_MARKER)
    verdict = {
        **{key: pointer[key] for key in (
            "repository", "issue_number", "request_comment_id", "packet_id",
            "task_digest", "source_head_sha")},
        "schema": "agent-os-ckr2-native-assessment-result/v1",
        "assessment_comment_id": REQUEST_ID + 1,
        "lesson_retrieval_status": "sufficient",
        "selected_lesson_ids": ["LL-10"],
        "coverage_truncated": False,
        "source_authority": "advisory-only",
        "assessment_source": "owner-github-comment-not-provider-attested",
        "receiving_session_verified": False, "ckr6_admission_proven": False,
        "execution_authorized": False, "github_writes_authorized": False,
        "merge_authorized": False, "side_effects_performed": False,
    }
    marker = x.ASSESSED_MARKER
    if shape == "inconsistent":
        verdict["lesson_challenges"] = [{
            "lesson_id": "LL-10", "source_revision": "+",
            "reason_code": "better-alternative", "alternative_lesson_id": "LL-10",
            "canonical_github_refs": [], "canonical_refs_omitted": False,
            "review_required": True,
        }]
    elif shape == "refused":
        marker = x.REFUSED_MARKER
        verdict = {
            **{key: pointer[key] for key in (
                "repository", "issue_number", "request_comment_id", "packet_id",
                "task_digest", "source_head_sha")},
            "schema": "agent-os-ckr2-native-refusal/v1",
            "assessment_comment_id": REQUEST_ID + 1,
            "outcome": "refused-packet-consumed",
            "receiving_session_verified": False, "execution_authorized": False,
            "github_writes_authorized": False, "merge_authorized": False,
        }
    staged.comment(marker + "\n" + json.dumps(verdict), BOT)
    assert staged.run("assess", staged.answer("LL-10"), capsys) == (
        1, "native-assessment-already-submitted")
    assert staged.run("prepare", staged.request, capsys) == (
        1, "native-assessment-already-submitted")


def test_public_lesson_bounds_are_exact(monkeypatch):
    result = _challenge_result(monkeypatch)
    base = result["lesson_challenges"][0]
    result["lesson_challenges"] = [
        {**base, "lesson_id": f"LL-{20 + n}"} for n in range(6)]
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result["lesson_challenges"] = result["lesson_challenges"][:5]
    result["selected_lesson_ids"] = ["LL-10", "LL-11", "LL-12"]
    x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result["selected_lesson_ids"].append("LL-13")
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result["selected_lesson_ids"] = "LL-10"
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)
    result["selected_lesson_ids"] = []
    result["lesson_challenges"] = {"lesson_id": "LL-10"}
    with pytest.raises(x.NativeGithubExchangeRefused, match="^native-public-projection-invalid$"):
        x._validate_public(THREAD, x.ASSESSED_MARKER, result)


# Mutant killers: exact transport, boundaries and history-scan skipping.

@pytest.mark.parametrize("created_id", [0, -1, "99", None, True])
def test_nonpositive_or_typed_public_id_is_unverified(monkeypatch, created_id):
    result = _challenge_result(monkeypatch)
    calls = []

    def fake(method, path, _token, data=None, listing=False):
        calls.append(method)
        return {"id": created_id}

    monkeypatch.setattr(x, "_request_json", fake)
    with pytest.raises(x.NativeGithubExchangeRefused,
                       match="^native-public-comment-unverified$"):
        x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")
    assert calls == ["POST"]


def test_public_id_one_and_exact_size_boundary_publish(monkeypatch):
    result = _challenge_result(monkeypatch)
    stored = {}

    def fake(method, path, token, data=None, listing=False):
        assert token == "public-test-token"
        if method == "POST":
            assert path == f"/repos/{REPO}/issues/{THREAD}/comments"
            stored.update(id=1, body=data["body"], user=dict(BOT),
                          issue_url=f"https://api.github.com/repos/{REPO}/issues/{THREAD}")
            return {"id": 1}
        assert method == "GET" and path == f"/repos/{REPO}/issues/comments/1"
        return dict(stored)

    monkeypatch.setattr(x, "_request_json", fake)
    body = x.ASSESSED_MARKER + "\n" + x._canonical(result).decode()
    monkeypatch.setattr(x, "_MAX_PUBLIC_REPLY", len(body.encode()))
    x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")
    monkeypatch.setattr(x, "_MAX_PUBLIC_REPLY", len(body.encode()) - 1)
    with pytest.raises(x.NativeGithubExchangeRefused,
                       match="^native-public-result-too-large$"):
        x._publish_public(THREAD, x.ASSESSED_MARKER, result, "public-test-token")


def _history(monkeypatch, rows, original_id=REQUEST_ID):
    monkeypatch.setattr(
        x, "_request_json",
        lambda method, path, token, data=None, listing=False: list(rows))
    return x._staged_pointers(
        THREAD, {"id": original_id, "created_at": "2026-12-27T04:00:00Z"}, "tok")


def _pointer_row(staged):
    return next(row for row in staged.rows
                if row["body"].startswith(x.PREPARED_MARKER))


def test_history_scan_skips_unrelated_rows_before_pointer(staged, monkeypatch):
    pointer = _pointer_row(staged)
    other = json.loads(pointer["body"].split("\n", 1)[1])
    other["request_comment_id"] = REQUEST_ID - 1
    rows = [
        {"id": 3000, "body": "hello", "user": {"login": "Mallory", "id": 7}},
        {"id": 3001, "body": "hello", "user": "github-actions[bot]"},
        {"id": 3002, "body": "unrelated", "user": dict(BOT)},
        {"id": 3003, "body": x.PREPARED_MARKER + "\n[1]", "user": dict(BOT)},
        {"id": 3004, "body": x.PREPARED_MARKER + "\n" + json.dumps(other),
         "user": dict(BOT)},
        {"id": 3005, "body": None, "user": dict(BOT)},
        {**pointer, "body": pointer["body"] + "\n"},
    ]
    pointers = _history(monkeypatch, rows)
    assert len(pointers) == 1
    assert pointers[0]["request_comment_id"] == REQUEST_ID


def test_history_owner_row_without_id_does_not_spend(monkeypatch):
    rows = [{"body": x.ASSESS_COMMAND + "{}", "user": dict(OWNER)}]
    assert _history(monkeypatch, rows, original_id=0) == []


@pytest.mark.parametrize("count,refused", [(99, False), (100, True)])
def test_history_listing_bound_is_exact(monkeypatch, count, refused):
    rows = [{"id": 4000 + n, "body": "unrelated", "user": dict(BOT)}
            for n in range(count)]
    if refused:
        with pytest.raises(x.NativeGithubExchangeRefused,
                           match="^native-stage-lookup-incomplete$"):
            _history(monkeypatch, rows)
    else:
        assert _history(monkeypatch, rows) == []


def test_history_non_dict_row_is_incomplete(monkeypatch):
    with pytest.raises(x.NativeGithubExchangeRefused,
                       match="^native-stage-lookup-incomplete$"):
        _history(monkeypatch, [["not-a-row"]])
