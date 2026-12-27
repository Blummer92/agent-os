"""Hermetic two-step GitHub/CKR6 transport tests (no Notion/API credentials)."""
import base64
from dataclasses import replace
import hashlib
import json
from pathlib import Path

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
    with pytest.raises(x.NativeGithubExchangeRefused, match="native-public-result-too-large"):
        x._publish_public(THREAD, x.PREPARED_MARKER, {
            "private_text": "secret" * 500,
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


def test_prepare_cli_reuses_ckr6_event_and_private_publisher_without_public_text(
    monkeypatch, tmp_path,
):
    from argparse import Namespace
    from types import SimpleNamespace

    mock_preparation(monkeypatch)
    incoming = event()
    fixture = tmp_path / "issue-comment.json"
    fixture.write_text(json.dumps(incoming))
    monkeypatch.setenv("GITHUB_TOKEN", "public-test-token")
    monkeypatch.setattr(x, "_request_json", lambda _method, path, *_a, **_kw: incoming["comment"] if "/comments/" in path else current_pr())
    monkeypatch.setattr(
        x, "resolve_lesson_read_route",
        lambda: SimpleNamespace(execute_read=lambda _query: {}),
    )
    published = []
    def publish(prepared, request_id, *, repository, token):
        assert prepared.packet.candidates[0].lesson_id == "LL-10"
        assert request_id == REQUEST_ID
        assert repository == "Blummer92/PrivateLessons"
        assert token == "private-test-token"
        return {"status": "private-inbox-created-not-received", "packet_id": prepared.packet.packet_id}
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/PrivateLessons")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-test-token")
    monkeypatch.setattr(x, "publish_private_packet", publish)
    monkeypatch.setattr(x, "_publish_public", lambda *args: published.append(args))
    x._execute(Namespace(mode="prepare", event=str(fixture)))
    assert len(published) == 1
    thread, marker, public, token = published[0]
    assert (thread, marker, token) == (THREAD, x.PREPARED_MARKER, "public-test-token")
    assert public["status"] == "private-inbox-created-not-received"
    assert "Inspect the original task claim" not in json.dumps(public)


def test_assessment_cli_reuses_owner_github_comment_and_canonical_read(
    monkeypatch, tmp_path,
):
    from argparse import Namespace
    from types import SimpleNamespace

    mock_preparation(monkeypatch)
    prepared, _ = x._prepare(event(), current_pr(), lambda _query: {})
    incoming, original = assessment_event(prepared.packet)
    fixture = tmp_path / "owner-assessment.json"
    fixture.write_text(json.dumps(incoming))
    monkeypatch.setenv("GITHUB_TOKEN", "public-test-token")
    paths = []
    def public_read(method, path, _token, _data=None, **kwargs):
        assert method == "GET"
        paths.append(path)
        if path.endswith(f"/pulls/{THREAD}"):
            return current_pr()
        if path.endswith(f"/issues/comments/{REQUEST_ID}"):
            return original
        if path.endswith(f"/issues/comments/{incoming['comment']['id']}"):
            return incoming["comment"]
        pytest.fail("unexpected public GitHub endpoint")
    monkeypatch.setattr(x, "_request_json", public_read)
    monkeypatch.setattr(
        x, "resolve_lesson_read_route",
        lambda: SimpleNamespace(execute_read=lambda _query: {}),
    )
    published = []
    monkeypatch.setattr(x, "_publish_public", lambda *args: published.append(args))
    monkeypatch.setattr(x, "_require_staged", lambda *_: None)
    x._execute(Namespace(mode="assess", event=str(fixture)))
    assert paths.count(f"/repos/{REPO}/pulls/{THREAD}") == 2
    assert paths.count(f"/repos/{REPO}/issues/comments/{REQUEST_ID}") == 2
    assert len(published) == 1
    _, marker, result, _token = published[0]
    assert marker == x.ASSESSED_MARKER
    assert result["selected_lesson_ids"] == ["LL-10"]
    assert result["receiving_session_verified"] is False
    assert result["ckr6_admission_proven"] is False


def test_short_unexpected_public_field_is_refused(monkeypatch):
    monkeypatch.setattr(x, "_request_json", lambda *_: pytest.fail("invalid POST"))
    with pytest.raises(x.NativeGithubExchangeRefused, match="projection-invalid"):
        x._publish_public(THREAD, x.PREPARED_MARKER, {"private_text": "short"}, "token")


def test_native_assessment_requires_staging_and_rejects_replay(monkeypatch):
    original = event()["comment"]
    result = {"request_comment_id": REQUEST_ID, "packet_id": "a" * 64,
              "task_digest": "b" * 64, "source_head_sha": HEAD}
    monkeypatch.setattr(x, "_request_json", lambda *_a, **_kw: [])
    with pytest.raises(x.NativeGithubExchangeRefused, match="staging-unverified"):
        x._require_staged(THREAD, result, original, "token")
    marker = {
        **result, "schema": "agent-os-ckr2-native-pointer/v1", "repository": REPO,
        "issue_number": THREAD, "candidate_count": 1,
        "delivery": "private-inbox-created-not-received",
        **dict.fromkeys(("receiving_session_verified", "execution_authorized",
                         "github_writes_authorized", "merge_authorized"), False),
    }
    bot = {"login": "github-actions[bot]", "id": 41898282}
    comments = [{"user": bot, "body": x.PREPARED_MARKER + "\n" + json.dumps(marker)}]
    monkeypatch.setattr(x, "_request_json", lambda *_a, **_kw: comments)
    x._require_staged(THREAD, result, original, "token")
    receipt = {
        **result, "schema": "agent-os-ckr2-native-assessment-result/v1",
        "repository": REPO, "issue_number": THREAD,
        "assessment_comment_id": REQUEST_ID + 1, "selected_lesson_ids": ["LL-10"],
        "lesson_retrieval_status": "sufficient", "source_authority": "advisory-only",
        "assessment_source": "owner-github-comment-not-provider-attested",
        **dict.fromkeys(("receiving_session_verified", "execution_authorized",
                         "github_writes_authorized", "merge_authorized",
                         "ckr6_admission_proven", "side_effects_performed"), False),
    }
    comments.append({"user": bot, "body": x.ASSESSED_MARKER + "\n" + json.dumps(receipt)})
    with pytest.raises(x.NativeGithubExchangeRefused, match="assessment-already-posted"):
        x._require_staged(THREAD, result, original, "token")
    comments.pop()
    comments.append(comments[0])
    with pytest.raises(x.NativeGithubExchangeRefused, match="staging-unverified"):
        x._require_staged(THREAD, result, original, "token")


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
