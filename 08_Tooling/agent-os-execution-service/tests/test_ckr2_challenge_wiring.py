"""F3: default-off lesson-challenge wiring (sink, discovery, dispatch)."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli
from agent_os_execution_service.ckr6_production.challenge_wiring import (
    ChallengeWiringInvalid, challenge_sink_from_env, dispatch_owner_comment,
    host_challenge_settings, list_lesson_challenges,
)
from scripts.agent_os_notion_lessons_write import challenge_revision
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(__file__))
from test_ckr2_challenge_journal import proposal  # noqa: E402
from test_ckr2_challenge_revision import NOW, prepare, reader_for  # noqa: E402

REPO = "Blummer92/agent-os"


def env(tmp_path, mode="request-review", policy="ask-owner"):
    return {
        "AGENT_OS_LESSON_CHALLENGE_MODE": mode,
        "AGENT_OS_LESSON_CHALLENGE_JOURNAL_DIR": str(tmp_path / "private"),
        "AGENT_OS_LESSON_CHALLENGE_POLICY": policy,
        "GITHUB_EVENT_NAME": "issue_comment",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": "",
        "GITHUB_RUN_ATTEMPT": "",
    }


def test_off_is_default_and_stages_nothing(tmp_path):
    assert challenge_sink_from_env({}) == ("off", None)
    assert host_challenge_settings({}) == {
        "lesson_challenge_mode": "off", "lesson_challenge_review_sink": None}
    assert list_lesson_challenges(env(tmp_path, mode="off"))["state"] == "disabled"
    assert dispatch_owner_comment(
        {"comment": {"body": "/agent-os lesson-review x y approved"}},
        env(tmp_path, mode="off"))["state"] == "disabled"
    assert not (tmp_path / "private").exists()
    with pytest.raises(ChallengeWiringInvalid):
        challenge_sink_from_env({"AGENT_OS_LESSON_CHALLENGE_MODE": "on"})
    with pytest.raises(ChallengeWiringInvalid):
        challenge_sink_from_env({"AGENT_OS_LESSON_CHALLENGE_MODE": "request-review"})


def test_sink_stages_and_discovery_lists(tmp_path):
    mode, sink = challenge_sink_from_env(env(tmp_path))
    assert mode == "request-review" and callable(sink)
    sink(SimpleNamespace(repository=REPO), (proposal(),))
    listed = list_lesson_challenges(env(tmp_path))
    assert listed["state"] == "listed" and len(listed["slots"]) == 1
    assert listed["more"] is False


def test_dispatch_owner_decision_and_publish_offline(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch, review="pending")
    digest = hashlib.sha256(json.dumps(
        j.read_lesson_challenge(slot)["proposal"], sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    original = challenge_revision._get

    def approving(path):
        value = original(path)
        if path == "/issues/comments/101":
            value = {**value,
                     "body": f"/agent-os lesson-review {slot} {digest} approved"}
        return value

    monkeypatch.setattr(challenge_revision, "_get", approving)
    review_event = {"comment": {"id": 101,
                                "body": f"/agent-os lesson-review {slot} {digest} approved"}}
    outcome = dispatch_owner_comment(review_event, env(tmp_path))
    assert outcome["state"] == "decided", outcome
    assert j.read_lesson_challenge(slot)["review_status"] == "approved"

    published = dispatch_owner_comment(
        ev, env(tmp_path), client_factory=lambda _id: client,
        independent_factory=lambda _id: reader_for(client))
    assert published["state"] == "verified-write", published
    assert client.calls.count("write") == 1


def test_dispatch_forged_and_unrelated_refused(tmp_path, monkeypatch):
    j, slot, ev, client = prepare(tmp_path, monkeypatch)
    assert dispatch_owner_comment(
        {"comment": {"body": "hello"}}, env(tmp_path))["state"] == "ignored"
    forged = json.loads(json.dumps(ev))
    forged["comment"]["user"]["id"] = 123
    outcome = dispatch_owner_comment(
        forged, env(tmp_path), client_factory=lambda _id: client,
        independent_factory=lambda _id: reader_for(client))
    assert outcome["state"] == "blocked", outcome
    assert client.calls.count("write") == 0


def test_cli_list_default_off_and_enabled(tmp_path, capsys):
    assert autonomous_cli.main(["lesson-challenge-list"], env={}) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "disabled"
    mode, sink = challenge_sink_from_env(env(tmp_path))
    sink(SimpleNamespace(repository=REPO), (proposal(),))
    assert autonomous_cli.main(["lesson-challenge-list"], env=env(tmp_path)) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["state"] == "listed" and len(listed["slots"]) == 1
