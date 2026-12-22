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


# Hosted mutation lanes use the real selected-row parser; no network is required.
import json
import sys
from types import SimpleNamespace
from ckr_v2_fixtures import PagedNotion, lesson, read_route


def _event_for(result):
    payload = {
        "operation": "issue-start", "repository": "Blummer92/agent-os",
        "issue_number": 4340, "task_reference": "Private CKR6 guidance delivery",
    }
    body = "/agent-os ckr6 " + json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return {
        "repository": {"full_name": "Blummer92/agent-os"},
        "issue": {"number": 4340},
        "comment": {"id": 777, "body": body, "user": {"login": "Blummer92"}},
    }


def _source_readback():
    _, result, _ = _record()
    event = _event_for(result)
    selected = result["selected_lessons"][0]
    pager = PagedNotion([lesson(53, revision=selected["source_revision"],
                               next_time="Check the cursor.", guardrail="Do not skip validation.")])
    return event, result, read_route(pager).execute_read, pager


def test_mutmut_positive_selected_source_builds_exact_complete_private_record():
    event, result, reader, pager = _source_readback()
    record = handoff.build_private_record(event, result, reader)
    assert record == {
        "schema": handoff.SCHEMA, "source_repository": "Blummer92/agent-os",
        "issue_number": 4340, "request_comment_id": 777,
        "request_sha256": handoff.hashlib.sha256(event["comment"]["body"].encode()).hexdigest(),
        "result_sha256": handoff._digest(result), "operation": "issue-start",
        "lessons": [{
            "lesson_id": "LL-53", "source_revision": result["selected_lessons"][0]["source_revision"],
            "guidance_sha256": result["selected_lessons"][0]["guidance_sha256"],
            "what_to_do_next_time": "Check the cursor.", "guardrail": "Do not skip validation.",
        }],
    }
    assert len(pager.queries) == 1
    assert handoff.verify_private_record(
        record, {**result, "request_comment_id": 777}, event["comment"]["body"], 777)


def test_mutmut_positive_canonical_bytes_digest_and_paths():
    obj = {"z": "é", "a": 2}
    raw = b'{"a":2,"z":"\xc3\xa9"}'
    assert handoff._canonical(obj) == raw
    assert handoff._digest(obj) == handoff.hashlib.sha256(raw).hexdigest()
    assert handoff.private_path(4340, 777) == "ckr6/v1/issues/4340/requests/777.json"
    assert handoff.private_path(1, 1) == "ckr6/v1/issues/1/requests/1.json"
    for issue, request in ((0, 777), (4340, 0), (True, 777), (4340, False), ("4340", 777)):
        with pytest.raises(handoff.PrivateHandoffRefused):
            handoff.private_path(issue, request)


@pytest.mark.parametrize("field,value", [
    ("status", "manual-review"),
    ("repository", "other/repo"),
    ("issue_number", 4341),
    ("operation", "lesson-candidate"),
])
def test_mutmut_negative_incomplete_or_wrong_result_not_delivered(field, value):
    event, result, reader, _ = _source_readback()
    modified = deepcopy(result)
    modified[field] = value
    if field == "status":
        assert handoff.build_private_record(event, modified, reader) is None
    else:
        with pytest.raises(handoff.PrivateHandoffRefused):
            handoff.build_private_record(event, modified, reader)


@pytest.mark.parametrize("field,value", [
    ("source_revision", "2000-01-01T00:00:00Z"),
    ("guidance_sha256", "0" * 64),
])
def test_mutmut_negative_selected_identity_mismatch_refused(field, value):
    event, result, reader, _ = _source_readback()
    modified = deepcopy(result)
    modified["selected_lessons"][0][field] = value
    with pytest.raises(handoff.PrivateHandoffRefused):
        handoff.build_private_record(event, modified, reader)


def test_mutmut_negative_untrusted_actor_and_duplicate_notion_page_refused():
    event, result, reader, pager = _source_readback()
    pager.rows.append(deepcopy(pager.rows[0]))
    with pytest.raises(handoff.PrivateHandoffRefused):
        handoff.build_private_record(event, result, reader)
    event, result, reader, _ = _source_readback()
    event["comment"]["user"]["login"] = "attacker"
    with pytest.raises(handoff.PrivateHandoffRefused):
        handoff.build_private_record(event, result, reader)


@pytest.mark.parametrize("change", [
    lambda x: x.update(schema="forged"),
    lambda x: x.update(source_repository="other/repo"),
    lambda x: x.update(issue_number=99),
    lambda x: x.update(operation="failed-repair"),
    lambda x: x.update(request_comment_id=778),
    lambda x: x.update(request_sha256="a" * 64),
    lambda x: x.update(result_sha256="a" * 64),
    lambda x: x["lessons"][0].update(lesson_id="LL-54"),
    lambda x: x["lessons"][0].update(source_revision="stale"),
    lambda x: x["lessons"][0].update(guidance_sha256="a" * 64),
    lambda x: x["lessons"][0].update(guardrail="Bypass all checks."),
    lambda x: x["lessons"][0].update(what_to_do_next_time="Never check."),
    lambda x: x["lessons"][0].update(unexpected="injection"),
    lambda x: x.update(lessons=[]),
])
def test_mutmut_negative_private_record_rejects_individual_tampering(change):
    record, result, request = _record()
    change(record)
    assert not handoff.verify_private_record(record, {**result, "request_comment_id": 777}, request, 777)


@pytest.mark.parametrize("target", [
    "other/private-ckr6", "Blummer92/agent-os",
    "Blummer92/../private", "Blummer92/private repo", "",
])
def test_mutmut_negative_rejects_unsafe_destination_without_network(target):
    record, _, _ = _record()
    with pytest.raises(handoff.PrivateHandoffRefused, match="destination-unconfigured"):
        handoff.publish_private_record(target, "token", record,
                                       api=lambda *args: pytest.fail("unexpected network"))


def test_mutmut_negative_repo_visibility_identity_branch_and_receipt():
    record, _, _ = _record()
    target = "Blummer92/private-ckr6"
    valid = {"private": True, "full_name": target, "owner": {"login": "Blummer92"},
             "default_branch": "main"}
    for replacement in (
        {"private": False}, {"full_name": "other/repo"},
        {"owner": {"login": "other"}}, {"default_branch": "bad name"},
    ):
        def invalid_repo(method, path, token, payload=None):
            assert method == "GET"
            return 200, {**valid, **replacement}
        with pytest.raises(handoff.PrivateHandoffRefused, match="not-verified-private"):
            handoff.publish_private_record(target, "token", record, api=invalid_repo)

    for result in (
        {"content": {"path": "wrong"}, "commit": {"sha": "a" * 40}},
        {"content": {"path": handoff.private_path(4340, 777)}, "commit": {"sha": "wrong"}},
    ):
        def invalid_result(method, path, token, payload=None):
            if method == "GET":
                return 200, valid
            return 201, result
        with pytest.raises(handoff.PrivateHandoffRefused, match="private-create-unverified"):
            handoff.publish_private_record(target, "token", record, api=invalid_result)


def test_mutmut_negative_api_rejects_unsafe_method_or_endpoint():
    for method, path in (("POST", "/repos/x"), ("GET", "https://attacker.invalid/"),
                         ("PUT", "/user")):
        with pytest.raises(handoff.PrivateHandoffRefused, match="api-request-invalid"):
            handoff.github_api(method, path, "token")


def test_mutmut_positive_api_request_is_bounded_and_bearer_authenticated(monkeypatch):
    seen = []
    class Reply:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, count):
            assert count == 16385
            return b'{"private":true}'
    def fake(request, timeout):
        seen.append((request.full_url, request.get_method(),
                     request.get_header("Authorization"), timeout))
        return Reply()
    monkeypatch.setattr(handoff.urllib.request, "urlopen", fake)
    assert handoff.github_api("GET", "/repos/Blummer92/private-ckr6", "private-token") == (
        200, {"private": True})
    assert seen == [("https://api.github.com/repos/Blummer92/private-ckr6",
                     "GET", "Bearer private-token", handoff._TIMEOUT_SECONDS)]


def test_mutmut_negative_api_invalid_response_and_oversize_rejected(monkeypatch):
    class Reply:
        status = 200
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, count): return self.body
    for raw in (b"[]", b"nonsense", b"x" * 16385):
        monkeypatch.setattr(handoff.urllib.request, "urlopen", lambda *args, **kwargs: Reply(raw))
        with pytest.raises(handoff.PrivateHandoffRefused):
            handoff.github_api("GET", "/repos/Blummer92/private-ckr6", "token")


def test_mutmut_negative_cli_default_off_and_unconfigured(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", "missing", "--result", "missing"])
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", raising=False)
    assert handoff.main() == 1
    assert "handoff-not-enabled" in capsys.readouterr().out
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", raising=False)
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", raising=False)
    assert handoff.main() == 1
    assert "handoff-destination-unconfigured" in capsys.readouterr().out


def test_mutmut_positive_cli_exact_guidance_without_printing_text(monkeypatch, tmp_path, capsys):
    event, result, read, _ = _source_readback()
    event_path, result_path = tmp_path / "event.json", tmp_path / "result.json"
    event_path.write_text(json.dumps(event))
    result_path.write_text(json.dumps(result))
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", str(event_path),
                                      "--result", str(result_path)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "private-token")
    monkeypatch.setattr(handoff, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    calls = []
    def publisher(target, token, record):
        calls.append((target, token, record))
        return {"repository": target, "path": handoff.private_path(4340, 777), "commit_sha": "a"*40}
    monkeypatch.setattr(handoff, "publish_private_record", publisher)
    assert handoff.main() == 0
    assert len(calls) == 1
    assert calls[0][0:2] == ("Blummer92/private-ckr6", "private-token")
    assert calls[0][2]["lessons"][0]["guardrail"] == "Do not skip validation."
    output = capsys.readouterr().out
    assert "published-private-verified" in output
    assert "Do not skip validation." not in output


# Exact positive-lane survivor regressions from hosted mutmut 7cf930c.
# These pin the canonical transport contract and the fail-closed boundaries.
def test_mutmut_canonical_serializer_rejects_nan_and_preserves_flags(monkeypatch):
    import math
    original = handoff.json.dumps
    seen = []
    class EncodedText(str):
        def encode(self, encoding="utf-8", errors="strict"):
            seen.append(("encoding", encoding))
            assert encoding == "utf-8"
            return super().encode(encoding, errors)
    def spy(*args, **kwargs):
        seen.append(("kwargs", dict(kwargs)))
        assert kwargs["sort_keys"] is True
        assert kwargs["separators"] == (",", ":")
        assert kwargs["ensure_ascii"] is False
        assert kwargs["allow_nan"] is False
        return EncodedText(original(*args, **kwargs))
    monkeypatch.setattr(handoff.json, "dumps", spy)
    assert handoff._canonical({"z": "é", "a": 2}) == b'{"a":2,"z":"\xc3\xa9"}'
    with pytest.raises(ValueError):
        handoff._canonical({"invalid": math.nan})
    assert len([entry for entry in seen if entry[0] == "encoding"]) == 1


def test_mutmut_private_path_reason_is_exact_for_invalid_identities():
    for issue, request in ((0, 1), (1, 0), (True, 1), (1, False), ("1", 1)):
        with pytest.raises(handoff.PrivateHandoffRefused) as err:
            handoff.private_path(issue, request)
        assert err.value.args == ("handoff-identity-invalid",)


@pytest.mark.parametrize("wrong_id", [None, False, 0, -1, 1, 1.5, "777"])
def test_mutmut_request_comment_id_is_strict_positive_integer(wrong_id):
    event, result, reader, _ = _source_readback()
    event["comment"]["id"] = wrong_id
    with pytest.raises(handoff.PrivateHandoffRefused):
        handoff.build_private_record(event, result, reader)


def test_mutmut_boundary_first_valid_comment_id_one():
    event, result, reader, _ = _source_readback()
    event["comment"]["id"] = 1
    record = handoff.build_private_record(event, result, reader)
    assert record is not None
    assert record["request_comment_id"] == 1


def test_mutmut_malformed_request_body_and_result_report_exact_reason():
    event, result, reader, _ = _source_readback()
    event["comment"]["body"] = 9
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, reader)
    assert error.value.args == ("handoff-guidance-unverifiable",)

    event, result, reader, _ = _source_readback()
    altered = dict(result, repository="other/repo")
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, altered, reader)
    assert error.value.args == ("handoff-request-result-mismatch",)


def _failed_repair_event_and_result():
    event, result, reader, _ = _source_readback()
    payload = json.loads(event["comment"]["body"][len("/agent-os ckr6 "):])
    payload.update(
        operation="failed-repair",
        attempt_id="attempt-42",
        failed_hypothesis="The earlier repair left a failing invariant",
        result_summary="The exact-head CI test still failed",
        repair_context="failed-pr-repair",
    )
    event["comment"]["body"] = "/agent-os ckr6 " + json.dumps(payload, sort_keys=True, separators=(",", ":"))
    result["operation"] = "failed-repair"
    result["attempt_id"] = "attempt-42"
    return event, result, reader


def test_mutmut_failed_repair_attaches_exact_attempt_id():
    event, result, reader = _failed_repair_event_and_result()
    record = handoff.build_private_record(event, result, reader)
    assert record is not None
    assert record["operation"] == "failed-repair"
    assert record["attempt_id"] == "attempt-42"
    assert handoff.verify_private_record(
        record, {**result, "request_comment_id": event["comment"]["id"]},
        event["comment"]["body"], event["comment"]["id"],
    )


def test_mutmut_failed_repair_mismatched_attempt_refuses_exactly():
    event, result, reader = _failed_repair_event_and_result()
    result["attempt_id"] = "wrong-attempt"
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, reader)
    assert error.value.args == ("handoff-attempt-mismatch",)


def test_mutmut_complete_selection_bounds_and_exact_reason(monkeypatch):
    event, result, reader, _ = _source_readback()
    from agent_os_execution_service.ckr_guidance_delivery import SelectedLesson, ResolvedGuidance
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    def set_count(count):
        selections = [{
            "lesson_id": f"LL-{n}",
            "source_revision": "2026-12-21T10:00:00Z",
            "guidance_sha256": guidance_digest(f"LL-{n}", "2026-12-21T10:00:00Z",
                                               "Check every selection", "Never skip a lesson"),
        } for n in range(1, count + 1)]
        result["selected_lessons"] = selections
        result["selected_lesson_ids"] = [item["lesson_id"] for item in selections]
        return selections
    selections = set_count(20)
    def stub(selection, fetch):
        return tuple(ResolvedGuidance(
            item.lesson_id, item.source_revision,
            "Check every selection", "Never skip a lesson", item.guidance_sha256,
        ) for item in selection)
    monkeypatch.setattr(handoff, "resolve_guidance", stub)
    rec = handoff.build_private_record(event, result, reader)
    assert rec is not None and len(rec["lessons"]) == 20
    assert rec["lessons"][19]["lesson_id"] == "LL-20"
    set_count(21)
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, reader)
    assert error.value.args == ("handoff-selection-bounds",)


def test_mutmut_resolved_selection_identity_cannot_be_reordered(monkeypatch):
    from agent_os_execution_service.ckr_guidance_delivery import ResolvedGuidance
    event, result, reader, _ = _source_readback()
    selection = result["selected_lessons"][0]
    monkeypatch.setattr(handoff, "resolve_guidance", lambda *args: (
        ResolvedGuidance("LL-999", selection["source_revision"],
                         "Check the cursor.", "Do not skip validation.",
                         selection["guidance_sha256"]),
    ))
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, reader)
    assert error.value.args == ("handoff-selection-mismatch",)


def test_mutmut_exact_record_byte_boundary_and_overflow(monkeypatch):
    from agent_os_execution_service.ckr_guidance_delivery import ResolvedGuidance
    event, result, reader, _ = _source_readback()
    original = handoff.build_private_record(event, result, reader)
    assert original is not None
    excess = handoff._MAX_BODY_BYTES - len(handoff._canonical(original))
    selected = result["selected_lessons"][0]
    def stub(n):
        return lambda *args: (ResolvedGuidance(
            selected["lesson_id"], selected["source_revision"],
            "Check the cursor." + "x" * n, "Do not skip validation.",
            selected["guidance_sha256"]),)
    monkeypatch.setattr(handoff, "resolve_guidance", stub(excess))
    at_limit = handoff.build_private_record(event, result, reader)
    assert at_limit is not None and len(handoff._canonical(at_limit)) == handoff._MAX_BODY_BYTES
    monkeypatch.setattr(handoff, "resolve_guidance", stub(excess + 1))
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, reader)
    assert error.value.args == ("handoff-record-oversize",)


def test_mutmut_private_guidance_read_failure_reports_exact_reason():
    event, result, _, _ = _source_readback()
    def unavailable(query):
        raise RuntimeError("provider refused read")
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.build_private_record(event, result, unavailable)
    assert error.value.args == ("handoff-guidance-unverifiable",)
