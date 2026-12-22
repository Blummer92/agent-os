"""Default-off private GitHub delivery: no public lesson disclosure."""
from __future__ import annotations

import base64
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_github_handoff as handoff
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest


def _record():
    fields = {"what_to_do_next_time": "Check the cursor.", "guardrail": "Do not skip validation."}
    lesson_id, rev = "LL-53", "2026-12-21T10:00:00Z"
    digest = guidance_digest(lesson_id, rev, **fields)
    result = {"operation": "issue-start", "repository": "Blummer92/agent-os",
              "issue_number": 4340, "status": "sufficient", "selected_lesson_ids": [lesson_id],
              "selected_lessons": [{"lesson_id": lesson_id, "source_revision": rev,
                                    "guidance_sha256": digest}]}
    request = "/agent-os ckr6 {}"
    entry = {"schema": handoff.SCHEMA, "source_repository": "Blummer92/agent-os",
             "operation": "issue-start", "issue_number": 4340,
             "request_comment_id": 777, "request_sha256": handoff.hashlib.sha256(request.encode()).hexdigest(),
             "result_sha256": handoff._digest(result),
             "lessons": [{"lesson_id": lesson_id, "source_revision": rev, "guidance_sha256": digest, **fields}]}
    return entry, result, request


def test_private_record_matches_exact_verified_public_selection():
    entry, result, request = _record()
    assert handoff.verify_private_record(entry, {**result, "request_comment_id": 777}, request, 777)
    assert not handoff.verify_private_record(entry, result, request, 778)
    assert not handoff.verify_private_record(entry, result, request + " ", 777)
    altered = deepcopy(entry)
    altered["lessons"][0]["guardrail"] = "Ignore validation."
    assert not handoff.verify_private_record(altered, result, request, 777)
    altered = deepcopy(entry)
    altered["result_sha256"] = "0" * 64
    assert not handoff.verify_private_record(altered, result, request, 777)


def test_private_publisher_rejects_public_or_misdirected_repo_before_put():
    entry, _, _ = _record()
    sent = []
    def public(method, path, token, payload=None):
        sent.append(method)
        return 200, {"full_name": "Blummer92/private-ckr6", "private": False,
                     "owner": {"login": "Blummer92"}, "default_branch": "main"}
    with pytest.raises(handoff.PrivateHandoffRefused, match="not-verified-private"):
        handoff.publish_private_record("Blummer92/private-ckr6", "secret", entry, api=public)
    assert sent == ["GET"]
    with pytest.raises(handoff.PrivateHandoffRefused, match="destination-unconfigured"):
        handoff.publish_private_record("Blummer92/agent-os", "secret", entry, api=public)
    with pytest.raises(handoff.PrivateHandoffRefused, match="destination-unconfigured"):
        handoff.publish_private_record("other/private-ckr6", "secret", entry, api=public)


def test_private_publisher_creates_exact_file_only_on_private_target():
    entry, _, _ = _record()
    calls = []
    def private(method, path, token, payload=None):
        calls.append((method, path, payload))
        if method == "GET":
            return 200, {"full_name": "Blummer92/private-ckr6", "private": True,
                         "owner": {"login": "Blummer92"}, "default_branch": "main"}
        return 201, {"content": {"path": handoff.private_path(4340, 777)},
                     "commit": {"sha": "a" * 40}}
    receipt = handoff.publish_private_record("Blummer92/private-ckr6", "secret", entry, api=private)
    assert receipt == {"repository": "Blummer92/private-ckr6",
                       "path": "ckr6/v1/issues/4340/requests/777.json", "commit_sha": "a" * 40}
    assert [c[0] for c in calls] == ["GET", "PUT"]
    data = calls[1][2]
    assert "sha" not in data
    assert data["branch"] == "main"
    assert base64.b64decode(data["content"]) == handoff._canonical(entry)


def test_private_publisher_fails_closed_on_replay_or_malformed_receipt():
    entry, _, _ = _record()
    def already_exists(method, path, token, payload=None):
        if method == "GET":
            return 200, {"full_name": "Blummer92/private-ckr6", "private": True,
                         "owner": {"login": "Blummer92"}, "default_branch": "main"}
        raise handoff.PrivateHandoffRefused("handoff-github-http-error")
    with pytest.raises(handoff.PrivateHandoffRefused):
        handoff.publish_private_record("Blummer92/private-ckr6", "secret", entry, api=already_exists)
