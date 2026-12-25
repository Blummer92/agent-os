"""Default-off private GitHub delivery: no public lesson disclosure."""
from __future__ import annotations

import base64
import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_os_execution_service import ckr6_private_github_handoff as handoff
from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest


def _blob_sha(record):
    raw = handoff._canonical(record)
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def _repo(target="Blummer92/private-ckr6"):
    return {"id": 424242, "private": True, "archived": False,
            "full_name": target,
            "owner": {"login": "Blummer92", "id": 32861845},
            "default_branch": "main"}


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
                     "owner": {"login": "Blummer92", "id": 32861845}, "default_branch": "main"}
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
            return 200, {"id": 424242, "archived": False, "full_name": "Blummer92/private-ckr6", "private": True,
                         "owner": {"login": "Blummer92", "id": 32861845}, "default_branch": "main"}
        return 201, {"content": {"path": handoff.private_path(4340, 777), "sha": _blob_sha(entry)},
                     "commit": {"sha": "a" * 40}}
    receipt = handoff.publish_private_record("Blummer92/private-ckr6", "secret", entry, api=private)
    assert receipt == {"schema": handoff.RECEIPT_SCHEMA,
                       "repository": "Blummer92/private-ckr6",
                       "repository_id": 424242, "owner_id": 32861845,
                       "path": "ckr6/v1/issues/4340/requests/777.json",
                       "commit_sha": "a" * 40, "blob_sha": _blob_sha(entry),
                       "record_sha256": hashlib.sha256(
                           handoff._canonical(entry)).hexdigest(),
                       "issue_number": 4340, "request_comment_id": 777,
                       "operation": "issue-start", "attempt_id": None}
    # Receipt is text-free: no lesson text or guidance fields.
    assert "what_to_do_next_time" not in json.dumps(receipt)
    assert [c[0] for c in calls] == ["GET", "PUT"]
    data = calls[1][2]
    assert "sha" not in data
    assert data["branch"] == "main"
    assert base64.b64decode(data["content"]) == handoff._canonical(entry)


def test_private_publisher_fails_closed_on_replay_or_malformed_receipt():
    entry, _, _ = _record()
    def already_exists(method, path, token, payload=None):
        if method == "GET":
            return 200, {"id": 424242, "archived": False, "full_name": "Blummer92/private-ckr6", "private": True,
                         "owner": {"login": "Blummer92", "id": 32861845}, "default_branch": "main"}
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
        "comment": {"id": 777, "body": body, "user": {"login": "Blummer92", "id": 32861845}},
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
    lambda x: x.update(unexpected_top_level="untrusted"),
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
    valid = {"id": 424242, "private": True, "archived": False, "full_name": target, "owner": {"login": "Blummer92", "id": 32861845},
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
        {"content": {"path": handoff.private_path(4340, 777), "sha": _blob_sha(record)}, "commit": {"sha": "wrong"}},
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


@pytest.mark.parametrize("wrong_id", [None, False, 0, -1, 1.5, "777"])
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


# Negative-lane hosted mutant regressions (exact provider/API/CLI contracts).
def test_mutmut_negative_failed_repair_receipt_is_bound_to_attempt():
    event, result, reader = _failed_repair_event_and_result()
    rec = handoff.build_private_record(event, result, reader)
    assert handoff.verify_private_record(
        rec, {**result, "request_comment_id": 777}, event["comment"]["body"], 777)
    tampered = deepcopy(rec)
    tampered["attempt_id"] = "old-attempt"
    assert not handoff.verify_private_record(
        tampered, {**result, "request_comment_id": 777}, event["comment"]["body"], 777)
    other = deepcopy(result)
    other["attempt_id"] = "old-attempt"
    assert not handoff.verify_private_record(
        rec, {**other, "request_comment_id": 777}, event["comment"]["body"], 777)


def test_mutmut_negative_verify_exact_boundary_and_type_contract(monkeypatch):
    entry, result, request = _record()
    result = {**result, "request_comment_id": 777}
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    for n in (20, 21):
        batch = []
        identities = []
        for i in range(1, n+1):
            identity, revision = f"LL-{i}", "2026-12-21T10:00:00Z"
            digest = guidance_digest(identity, revision, "Check.", "Guard.")
            batch.append({"lesson_id": identity, "source_revision": revision,
                          "guidance_sha256": digest, "what_to_do_next_time": "Check.", "guardrail": "Guard."})
            identities.append({"lesson_id": identity, "source_revision": revision, "guidance_sha256": digest})
        trial_result = {**result, "selected_lesson_ids": [x["lesson_id"] for x in identities],
                        "selected_lessons": identities}
        trial = {**entry, "result_sha256": handoff._digest({k:v for k,v in trial_result.items()
                    if k != "request_comment_id"}), "lessons": batch}
        assert handoff.verify_private_record(trial, trial_result, request, 777) is (n==20)
    for replacement in ([], {}, "invalid", None):
        trial = dict(entry)
        trial["lessons"] = replacement
        assert handoff.verify_private_record(trial, result, request, 777) is False
    for replacement in (False, 0, None, " "):
        trial = deepcopy(entry)
        trial["lessons"][0]["guardrail"] = replacement
        assert handoff.verify_private_record(trial, result, request, 777) is False


def test_mutmut_negative_verify_refuses_oversize_but_accepts_exact_byte_limit(monkeypatch):
    entry, result, request = _record()
    trusted = {**result, "request_comment_id": 777}
    base = len(handoff._canonical(entry))
    permitted = handoff._MAX_BODY_BYTES - base
    max_entry = deepcopy(entry)
    max_entry["lessons"][0]["guardrail"] += "x" * permitted
    max_result = deepcopy(trusted)
    from agent_os_execution_service.issue_start_lesson_preflight import guidance_digest
    max_result["selected_lessons"][0]["guidance_sha256"] = guidance_digest(
        "LL-53", result["selected_lessons"][0]["source_revision"],
        max_entry["lessons"][0]["what_to_do_next_time"], max_entry["lessons"][0]["guardrail"])
    max_entry["lessons"][0]["guidance_sha256"] = max_result["selected_lessons"][0]["guidance_sha256"]
    max_entry["result_sha256"] = handoff._digest({k:v for k,v in max_result.items() if k!="request_comment_id"})
    # Adding a new digest leaves byte count stable.
    assert len(handoff._canonical(max_entry)) == handoff._MAX_BODY_BYTES
    assert handoff.verify_private_record(max_entry, max_result, request, 777)
    max_entry["lessons"][0]["guardrail"] += "x"
    assert not handoff.verify_private_record(max_entry, max_result, request, 777)


def test_mutmut_negative_api_put_preserves_method_body_headers_and_transport(monkeypatch):
    requests, opened = [], []
    original = handoff.urllib.request.Request
    class Reply:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, n):
            assert n == 16385
            return b'{"private":true}'
    def record_request(url, *, method, data, headers):
        requests.append((url, method, data, dict(headers)))
        return original(url, method=method, data=data, headers=headers)
    def receive(req, timeout):
        opened.append((req.full_url, req.get_method(), timeout, req.data))
        return Reply()
    monkeypatch.setattr(handoff.urllib.request, "Request", record_request)
    monkeypatch.setattr(handoff.urllib.request, "urlopen", receive)
    status, result = handoff.github_api("PUT", "/repos/Blummer92/private-ckr6/contents/a.json",
                                         "private-token", {"content":"abc", "message":"test"})
    assert (status, result) == (201, {"private": True})
    assert opened == [("https://api.github.com/repos/Blummer92/private-ckr6/contents/a.json",
                       "PUT", handoff._TIMEOUT_SECONDS,
                       handoff._canonical({"content":"abc", "message":"test"}))]
    assert requests == [("https://api.github.com/repos/Blummer92/private-ckr6/contents/a.json",
                         "PUT", handoff._canonical({"content":"abc","message":"test"}), {
                             "Accept": "application/vnd.github+json",
                             "Content-Type": "application/json",
                             "X-GitHub-Api-Version": "2022-11-28",
                             "Authorization": "Bearer private-token",
                             "User-Agent": "agent-os-ckr6-private-handoff",
                         })]


def test_mutmut_negative_api_exact_response_limit_and_exception_codes(monkeypatch):
    class Reply:
        status = 200
        def __init__(self, body): self.body=body
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, n): return self.body
    # A valid JSON body of exactly 16 KiB is accepted; larger is forbidden.
    body = b'{"ok":"' + b"x" * (16384-len(b'{"ok":""}')) + b'"}'
    assert len(body)==16384
    monkeypatch.setattr(handoff.urllib.request,"urlopen",lambda *args, **kwargs:Reply(body))
    status, payload=handoff.github_api("GET","/repos/Blummer92/private-ckr6","token")
    assert status==200 and len(payload["ok"])==16384-len(b'{"ok":""}')
    monkeypatch.setattr(handoff.urllib.request,"urlopen",lambda *args, **kwargs:Reply(body+b" "))
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.github_api("GET","/repos/Blummer92/private-ckr6","token")
    assert exc.value.args==("handoff-api-response-oversize",)
    monkeypatch.setattr(handoff.urllib.request,"urlopen",lambda *args, **kwargs:Reply(b"[]"))
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.github_api("GET","/repos/Blummer92/private-ckr6","token")
    assert exc.value.args==("handoff-api-response-invalid",)
    monkeypatch.setattr(handoff.urllib.request,"urlopen",lambda *args, **kwargs:(_ for _ in ()).throw(
        handoff.urllib.error.HTTPError("url",403,"denied",{},None)))
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.github_api("GET","/repos/Blummer92/private-ckr6","token")
    assert exc.value.args==("handoff-github-http-error",)
    monkeypatch.setattr(handoff.urllib.request,"urlopen",lambda *args, **kwargs:(_ for _ in ()).throw(
        handoff.urllib.error.URLError("unavailable")))
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.github_api("GET","/repos/Blummer92/private-ckr6","token")
    assert exc.value.args==("handoff-github-unavailable",)


def test_mutmut_negative_publish_exact_arguments_and_receipt_reason():
    rec, _, _ = _record()
    target="Blummer92/private-ckr6"
    expected_path=handoff.private_path(4340,777)
    calls=[]
    def mock(method,path,token,payload=None):
        calls.append((method,path,token,payload))
        if method=="GET":
            return 200, {"id":424242,"archived":False,"full_name":target,"private":True,
                         "owner":{"login":"Blummer92","id":32861845},"default_branch":"main"}
        return 201, {"content":{"path":expected_path,"sha":_blob_sha(rec)},"commit":{"sha":"a"*40}}
    out=handoff.publish_private_record(target,"private-token",rec,api=mock)
    assert out=={"schema":handoff.RECEIPT_SCHEMA,"repository":target,"repository_id":424242,"owner_id":32861845,"path":expected_path,"commit_sha":"a"*40,"blob_sha":_blob_sha(rec),"record_sha256":hashlib.sha256(handoff._canonical(rec)).hexdigest(),"issue_number":4340,"request_comment_id":777,"operation":"issue-start","attempt_id":None}
    assert calls==[
        ("GET",f"/repos/{target}","private-token",None),
        ("PUT",f"/repos/{target}/contents/{expected_path}","private-token",{
            "message":"Store CKR6 verified private guidance for approved GitHub connector read",
            "content":base64.b64encode(handoff._canonical(rec)).decode("ascii"),
            "branch":"main",
        }),
    ]
    def fail_api(method,path,token,payload=None):
        if method=="GET":return 200,{"id":424242,"archived":False,"full_name":target,"private":True,
                                      "owner":{"login":"Blummer92","id":32861845},"default_branch":"main"}
        return 200,{}
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.publish_private_record(target,"token",rec,api=fail_api)
    assert exc.value.args==("handoff-private-create-unverified",)


def test_mutmut_negative_publish_rejects_malformed_and_max_boundary(monkeypatch):
    entry, _, _=_record()
    target="Blummer92/private-ckr6"
    for bad in (None, [], {"schema": "wrong"}):
        with pytest.raises(handoff.PrivateHandoffRefused) as exc:
            handoff.publish_private_record(target,"token",bad,api=lambda *a:pytest.fail("network"))
        assert exc.value.args==("handoff-record-invalid",)
    no_network=lambda *a:pytest.fail("unexpected network")
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.publish_private_record("", "token",entry,api=no_network)
    assert exc.value.args==("handoff-destination-unconfigured",)
    original=handoff._MAX_BODY_BYTES
    length=len(handoff._canonical(entry))
    # Tighten budget to the exact valid record size, then one below.
    monkeypatch.setattr(handoff,"_MAX_BODY_BYTES",length)
    def good(method,path,token,payload=None):
        if method=="GET":return 200,{"id":424242,"archived":False,"full_name":target,"private":True,"owner":{"login":"Blummer92","id":32861845},"default_branch":"main"}
        return 201,{"content":{"path":handoff.private_path(4340,777),"sha":_blob_sha(entry)},"commit":{"sha":"a"*40}}
    assert handoff.publish_private_record(target,"token",entry,api=good)["repository"]==target
    monkeypatch.setattr(handoff,"_MAX_BODY_BYTES",length-1)
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.publish_private_record(target,"token",entry,api=no_network)
    assert exc.value.args==("handoff-record-oversize",)


@pytest.mark.parametrize("invalid", [{"status":"sufficient"}, [],
                                       {"status":"sufficient","operation":"issue-start"}])
def test_mutmut_negative_cli_invalid_input_fails_with_exact_reason(monkeypatch,tmp_path,capsys,invalid):
    ev=tmp_path/"event.json";rs=tmp_path/"result.json"
    ev.write_text(json.dumps(invalid),encoding="utf-8")
    rs.write_text(json.dumps(invalid),encoding="utf-8")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED","enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY","Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN","secret")
    monkeypatch.setattr(sys,"argv",["program","--event",str(ev),"--result",str(rs)])
    assert handoff.main()==1
    out=capsys.readouterr().out
    assert out.startswith("ckr6-private-handoff: ")
    assert "Traceback" not in out


def test_mutmut_negative_cli_missing_reader_and_generic_failure(monkeypatch,tmp_path,capsys):
    ev,rs=tmp_path/"event.json",tmp_path/"result.json"
    ev.write_text(json.dumps({}))
    rs.write_text(json.dumps({"status":"sufficient"}))
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED","enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY","Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN","secret")
    monkeypatch.setattr(sys,"argv",["program","--event",str(ev),"--result",str(rs)])
    monkeypatch.setattr(handoff,"resolve_lesson_read_route",lambda:SimpleNamespace(execute_read=None))
    assert handoff.main()==1
    assert "handoff-notion-reader-unavailable" in capsys.readouterr().out
    monkeypatch.setattr(handoff,"resolve_lesson_read_route",lambda:(_ for _ in ()).throw(RuntimeError("private leaked secret")))
    assert handoff.main()==1
    out=capsys.readouterr().out
    assert "ckr6-private-handoff: handoff-unavailable" in out
    assert "private leaked secret" not in out


# Final negative lane: full CLI and raw API observable contracts.
def test_mutmut_cli_requires_both_command_line_paths(monkeypatch, capsys):
    for args in ([], ["--event", "present"], ["--result", "present"]):
        monkeypatch.setattr(sys, "argv", ["handoff", *args])
        with pytest.raises(SystemExit) as exc:
            handoff.main()
        assert exc.value.code == 2
        stderr = capsys.readouterr().err
        assert "required" in stderr


def test_mutmut_cli_refuses_each_missing_setting_independently(monkeypatch, tmp_path, capsys):
    path = tmp_path / "input.json"
    path.write_text("{}")
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", str(path), "--result", str(path)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    for key, other in (
        ("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN"),
        ("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "AGENT_OS_CKR6_PRIVATE_REPOSITORY"),
    ):
        monkeypatch.setenv(other, "configured")
        monkeypatch.delenv(key, raising=False)
        assert handoff.main() == 1
        assert capsys.readouterr().out == "ckr6-private-handoff: handoff-destination-unconfigured\n"
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", raising=False)


def test_mutmut_cli_non_mapping_json_is_refused(monkeypatch, tmp_path, capsys):
    ev, rs = tmp_path / "event.json", tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", str(ev), "--result", str(rs)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "token")
    for bad_ev, bad_result in (([], {}), ({}, [])):
        ev.write_text(json.dumps(bad_ev))
        rs.write_text(json.dumps(bad_result))
        assert handoff.main() == 1
        assert capsys.readouterr().out == "ckr6-private-handoff: handoff-input-invalid\n"


def test_mutmut_cli_exact_success_and_no_selection_status(monkeypatch, tmp_path, capsys):
    ev = tmp_path / "event.json"
    rs = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", str(ev), "--result", str(rs)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "token")
    ev.write_text("{}")
    rs.write_text('{"status":"not-needed"}')
    assert handoff.main() == 0
    assert capsys.readouterr().out == "ckr6-private-handoff: no-selected-guidance\n"
    event, result, read, _ = _source_readback()
    ev.write_text(json.dumps(event))
    rs.write_text(json.dumps(result))
    monkeypatch.setattr(handoff, "resolve_lesson_read_route", lambda: SimpleNamespace(execute_read=read))
    monkeypatch.setattr(handoff, "publish_private_record", lambda *args, **kwargs: {
        "repository": "Blummer92/private-ckr6", "path": handoff.private_path(4340,777),
        "commit_sha": "a"*40,
    })
    assert handoff.main() == 0
    assert capsys.readouterr().out == "ckr6-private-handoff: published-private-verified\n"


def test_mutmut_cli_reader_missing_refusal_is_exact(monkeypatch, tmp_path, capsys):
    ev,rs=tmp_path/"event.json",tmp_path/"result.json"
    ev.write_text("{}")
    rs.write_text('{"status":"sufficient"}')
    monkeypatch.setattr(sys,"argv",["handoff","--event",str(ev),"--result",str(rs)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED","enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY","Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN","token")
    monkeypatch.setattr(handoff,"resolve_lesson_read_route",lambda:SimpleNamespace(execute_read=None))
    assert handoff.main()==1
    assert capsys.readouterr().out=="ckr6-private-handoff: handoff-notion-reader-unavailable\n"


def test_mutmut_api_invalid_method_reason_exact_and_get_body_none(monkeypatch):
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.github_api("POST", "/repos/Blummer92/private", "token")
    assert exc.value.args == ("handoff-api-request-invalid",)
    class Reply:
        status = 200
        def __enter__(self): return self
        def __exit__(self,*args):return False
        def read(self,n):return b'{"private":true}'
    calls=[]
    def receiver(request,timeout):
        calls.append((request.get_method(), request.data))
        return Reply()
    monkeypatch.setattr(handoff.urllib.request, "urlopen", receiver)
    assert handoff.github_api("GET","/repos/Blummer92/private","token") == (200,{"private":True})
    assert calls == [("GET",None)]


def test_mutmut_publisher_refuses_nonstring_token_and_bad_commit_type():
    entry,_,_ = _record()
    for token in (None,[],0):
        with pytest.raises(handoff.PrivateHandoffRefused) as exc:
            handoff.publish_private_record("Blummer92/private-ckr6",token,entry,
                                           api=lambda *a:pytest.fail("network"))
        assert exc.value.args == ("handoff-destination-unconfigured",)
    calls=[]
    def malformed(method,path,token,payload=None):
        calls.append(method)
        if method=="GET":
            return 200,{"id":424242,"private":True,"archived":False,"full_name":"Blummer92/private-ckr6",
                        "owner":{"login":"Blummer92","id":32861845},"default_branch":"main"}
        return 201,{"content":{"path":handoff.private_path(4340,777)},"commit":None}
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.publish_private_record("Blummer92/private-ckr6","token",entry,api=malformed)
    assert exc.value.args == ("handoff-private-create-unverified",)
    assert calls == ["GET","PUT"]


def test_mutmut_verify_rejects_invalid_multiselection_and_invalid_last_lesion():
    entry,result,request = _record()
    trusted = {**result,"request_comment_id":777}
    altered = deepcopy(entry)
    altered["lessons"].append(deepcopy(altered["lessons"][0]))
    assert not handoff.verify_private_record(altered,trusted,request,777)
    altered = deepcopy(entry)
    altered["lessons"][0]["guardrail"] = []
    assert not handoff.verify_private_record(altered,trusted,request,777)


def test_mutmut_publisher_created_status_must_be_201():
    entry,_,_=_record()
    target="Blummer92/private-ckr6"
    def transport(method,path,token,payload=None):
        if method=="GET":
            return 200,{"id":424242,"private":True,"archived":False,"full_name":target,
                        "owner":{"login":"Blummer92","id":32861845},"default_branch":"main"}
        return 200,{"content":{"path":handoff.private_path(4340,777)},
                    "commit":{"sha":"a"*40}}
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff.publish_private_record(target,"token",entry,api=transport)
    assert exc.value.args == ("handoff-private-create-unverified",)


def test_mutmut_negative_verification_exception_refuses_without_authority(monkeypatch):
    record, result, request = _record()
    original = handoff._canonical
    def broken(value):
        if value is record:
            raise RuntimeError("canonical private JSON unavailable")
        return original(value)
    monkeypatch.setattr(handoff, "_canonical", broken)
    assert handoff.verify_private_record(
        record, {**result, "request_comment_id": 777}, request, 777) is False


def test_mutmut_private_destination_refusal_has_exact_stable_code():
    record, _, _ = _record()
    def public_repository(method, path, token, payload=None):
        assert method == "GET"
        return 200, {"private": False, "full_name": "Blummer92/private-ckr6",
                     "owner": {"login": "Blummer92", "id": 32861845}, "default_branch": "main"}
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.publish_private_record("Blummer92/private-ckr6",
                                       "token", record, api=public_repository)
    assert error.value.args == ("handoff-destination-not-verified-private",)


def test_mutmut_disabled_feature_has_exact_refusal(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", "none", "--result", "none"])
    monkeypatch.delenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", raising=False)
    assert handoff.main() == 1
    assert capsys.readouterr().out == "ckr6-private-handoff: handoff-not-enabled\n"


def test_mutmut_cli_sufficient_but_missing_selected_record_is_exact_refusal(monkeypatch, tmp_path, capsys):
    """Protect the last fail-closed branch even when the reader returns None."""
    event, result, reader, _ = _source_readback()
    event_path, result_path = tmp_path / "event.json", tmp_path / "result.json"
    event_path.write_text(json.dumps(event))
    result_path.write_text(json.dumps(result))
    monkeypatch.setattr(sys, "argv", ["handoff", "--event", str(event_path),
                                      "--result", str(result_path)])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY", "Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "token")
    monkeypatch.setattr(handoff, "resolve_lesson_read_route",
                        lambda: SimpleNamespace(execute_read=reader))
    monkeypatch.setattr(handoff, "build_private_record", lambda *args: None)
    monkeypatch.setattr(handoff, "publish_private_record",
                        lambda *args: pytest.fail("missing guidance must not be published"))
    assert handoff.main() == 1
    assert capsys.readouterr().out == "ckr6-private-handoff: handoff-guidance-unverifiable\n"


def test_mutation_attestation_repository_id_zero_is_not_valid():
    from dataclasses import replace
    from test_ckr6_private_coder_delivery import synthetic_attestation

    pin = synthetic_attestation()
    assert handoff.attestation_matches(
        pin, repository=pin.repository, thread=4375, request_id=777)
    assert not handoff.attestation_matches(
        replace(pin, repository_id=0),
        repository=pin.repository, thread=4375, request_id=777)


@pytest.mark.parametrize("bad_token", ["", None, "has space", "line\nbreak", "token\tbad"])
def test_mutation_github_api_refuses_invalid_token_before_network(monkeypatch, bad_token):
    monkeypatch.setattr(handoff.urllib.request, "urlopen",
                        lambda *a, **kw: pytest.fail("invalid token reached network"))
    with pytest.raises(handoff.PrivateHandoffRefused) as failure:
        handoff.github_api("GET", "/repos/Blummer92/private-ckr6", bad_token)
    assert failure.value.args == ("handoff-credential-invalid",)


@pytest.mark.parametrize("change", [
    {"id": None}, {"id": "424242"}, {"id": True}, {"id": 0},
    {"owner": None}, {"owner": {}},
    {"owner": {"login": "Blummer92", "id": 0}},
    {"owner": {"login": "Blummer92", "id": "32861845"}},
    {"owner": {"login": "blummer92", "id": 32861845}},
    {"default_branch": 7}, {"default_branch": ""},
])
def test_mutation_private_publisher_refuses_each_bad_repo_field_before_put(change):
    """The ledger requires all privacy, owner and identity predicates independently."""
    record, _, _ = _record()
    calls = []
    def api(method, path, token, payload=None):
        calls.append(method)
        assert method == "GET", "unverified private destination reached PUT"
        return 200, {**_repo(), **change}
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.publish_private_record("Blummer92/private-ckr6", "token",
                                       record, api=api)
    assert error.value.args == ("handoff-destination-not-verified-private",)
    assert calls == ["GET"]


def test_mutation_private_publisher_accepts_first_positive_numeric_repo_id():
    """GitHub IDs are strictly positive, not accidentally required to exceed one."""
    record, _, _ = _record()
    raw_path = handoff.private_path(4340, 777)
    def api(method, path, token, payload=None):
        if method == "GET":
            return 200, {**_repo(), "id": 1}
        assert method == "PUT"
        return 201, {"content": {"path": raw_path, "sha": _blob_sha(record)},
                     "commit": {"sha": "a" * 40}}
    result = handoff.publish_private_record(
        "Blummer92/private-ckr6", "token", record, api=api)
    assert result["repository_id"] == 1
    assert result["blob_sha"] == _blob_sha(record)


@pytest.mark.parametrize(("response_code", "change"), [
    (200, {}),
    (201, {"content": None}),
    (201, {"content": 7}),
    (201, {"content": {}}),
    (201, {"commit": None}),
    (201, {"commit": 7}),
    (201, {"commit": {}}),
    (201, {"commit": {"sha": 3}}),
    (201, {"commit": {"sha": "a" * 39}}),
])
def test_mutation_private_publisher_requires_every_create_receipt_field(
    response_code, change,
):
    record, _, _ = _record()
    valid = {
        "content": {"path": handoff.private_path(4340, 777),
                    "sha": _blob_sha(record)},
        "commit": {"sha": "a" * 40},
    }
    def api(method, path, token, payload=None):
        if method == "GET":
            return 200, _repo()
        return response_code, {**valid, **change}
    with pytest.raises(handoff.PrivateHandoffRefused) as error:
        handoff.publish_private_record("Blummer92/private-ckr6", "token",
                                       record, api=api)
    assert error.value.args == ("handoff-private-create-unverified",)


# --- F4: persisted receipt -> reader pin; F10: pinned parent walk ---

def _receipt(**overrides):
    receipt = {"schema": handoff.RECEIPT_SCHEMA,
               "repository": "Blummer92/private-ckr6",
               "repository_id": 424242, "owner_id": 32861845,
               "path": "ckr6/v1/issues/4340/requests/777.json",
               "commit_sha": "a" * 40, "blob_sha": "b" * 40,
               "record_sha256": "c" * 64, "issue_number": 4340,
               "request_comment_id": 777, "operation": "issue-start",
               "attempt_id": None}
    receipt.update(overrides)
    return receipt


def _receipt_dir(tmp_path):
    directory = tmp_path / "pin"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory


def test_receipt_reservation_commit_round_trips_to_reader_pin(tmp_path):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    old_umask = os.umask(0o777)
    try:
        with handoff._ReceiptReservation(str(target)) as reservation:
            reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                               thread=4340, request_id=777)
    finally:
        os.umask(old_umask)
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_text()) == _receipt()
    assert list(directory.iterdir()) == [target]  # temp linked away
    pin = handoff.private_attestation_from_file(
        str(target), repository="Blummer92/private-ckr6",
        thread=4340, request_id=777)
    assert pin is not None
    assert pin.commit_sha == "a" * 40 and pin.blob_sha == "b" * 40
    assert pin.record_sha256 == "c" * 64
    # Wrong thread/request/repository: receipt for a different record refused.
    for thread, request_id, repo in ((4341, 777, "Blummer92/private-ckr6"),
                                     (4340, 778, "Blummer92/private-ckr6"),
                                     (4340, 777, "Blummer92/other-private")):
        assert handoff.private_attestation_from_file(
            str(target), repository=repo, thread=thread,
            request_id=request_id) is None


def test_receipt_reservation_refuses_existing_destination_and_abort_cleans(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    target.write_text("{}")
    target.chmod(0o600)
    with pytest.raises(handoff.PrivateHandoffRefused,
                       match="^handoff-receipt-unavailable$"):
        with handoff._ReceiptReservation(str(target)):
            pytest.fail("existing pin must never be clobbered")
    target.unlink()
    with pytest.raises(RuntimeError):
        with handoff._ReceiptReservation(str(target)):
            raise RuntimeError("publish failed")
    assert list(directory.iterdir()) == []  # abort removed only its temp


def test_receipt_commit_failure_is_persist_failed_not_silent(tmp_path, monkeypatch):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    real_link = handoff.os.link
    monkeypatch.setattr(handoff.os, "link",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("link")))
    with pytest.raises(handoff.PrivateHandoffRefused,
                       match="^handoff-receipt-persist-failed$"):
        with handoff._ReceiptReservation(str(target)) as reservation:
            reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                               thread=4340, request_id=777)
    assert not target.exists()  # never partial; temp left for reconciliation
    assert len(list(directory.iterdir())) == 1
    monkeypatch.setattr(handoff.os, "link", real_link)


@pytest.mark.parametrize("mutate", [
    "extra-key", "missing-key", "bool-id", "bad-schema", "bad-digest",
    "attempt-on-issue-start", "failed-repair-no-attempt", "wrong-owner",
    "public-repo", "relative-path", "mode-0640", "symlink", "hardlink",
    "duplicate-keys", "oversize",
])
def test_receipt_file_loader_rejects_tampered_or_unsafe_pins(tmp_path, mutate):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    receipt = _receipt()
    raw = None
    if mutate == "extra-key":
        receipt["lesson_text"] = "must not be accepted"
    elif mutate == "missing-key":
        receipt.pop("blob_sha")
    elif mutate == "bool-id":
        receipt["repository_id"] = True
    elif mutate == "bad-schema":
        receipt["schema"] = "agent-os-ckr6-private-record-receipt/v2"
    elif mutate == "bad-digest":
        receipt["record_sha256"] = "xyz"
    elif mutate == "attempt-on-issue-start":
        receipt["attempt_id"] = "attempt-1"
    elif mutate == "failed-repair-no-attempt":
        receipt["operation"] = "failed-repair"
    elif mutate == "wrong-owner":
        receipt["owner_id"] = 999
    elif mutate == "public-repo":
        receipt["repository"] = "Blummer92/agent-os"
    elif mutate == "duplicate-keys":
        raw = (b'{"schema": "' + handoff.RECEIPT_SCHEMA.encode()
               + b'", "schema": "x"}')
    elif mutate == "oversize":
        raw = b"x" * 4097
    if raw is None:
        raw = json.dumps(receipt).encode()
    if mutate == "symlink":
        real = directory / "real.json"
        real.write_bytes(raw)
        real.chmod(0o600)
        target.symlink_to(real)
    else:
        target.write_bytes(raw)
        target.chmod(0o640 if mutate == "mode-0640" else 0o600)
        if mutate == "hardlink":
            os.link(target, directory / "alias.json")
    path = "relative/receipt.json" if mutate == "relative-path" else str(target)
    repo = "Blummer92/agent-os" if mutate == "public-repo" else "Blummer92/private-ckr6"
    assert handoff.private_attestation_from_file(
        path, repository=repo, thread=4340, request_id=777) is None


def test_host_config_receipt_file_and_env_pin_must_agree(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    with handoff._ReceiptReservation(str(target)) as reservation:
        reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                           thread=4340, request_id=777)
    env = {"AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE": str(target)}
    pin = handoff.private_attestation_from_host_config(
        env, repository="Blummer92/private-ckr6", thread=4340, request_id=777)
    assert pin is not None and pin.record_sha256 == "c" * 64
    agreeing = {**env,
                "AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": "424242",
                "AGENT_OS_CKR6_PRIVATE_OWNER_ID": "32861845",
                "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA": "a" * 40,
                "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": "b" * 40}
    assert handoff.private_attestation_from_host_config(
        agreeing, repository="Blummer92/private-ckr6",
        thread=4340, request_id=777) == pin
    disagreeing = {**agreeing,
                   "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": "d" * 40}
    assert handoff.private_attestation_from_host_config(
        disagreeing, repository="Blummer92/private-ckr6",
        thread=4340, request_id=777) is None
    # Invalid file + valid env pin: no silent fallback.
    broken = {**agreeing,
              "AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE": str(directory / "absent.json")}
    assert handoff.private_attestation_from_host_config(
        broken, repository="Blummer92/private-ckr6",
        thread=4340, request_id=777) is None


def test_bounded_file_parent_symlink_swap_cannot_redirect_read(tmp_path, monkeypatch):
    # F10: after the parent is pinned, swapping the parent path for a
    # symlink to a different directory must not change what is read.
    import os
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    (real_dir / "data.txt").write_bytes(b"original")
    evil_dir = tmp_path / "evil"
    evil_dir.mkdir()
    (evil_dir / "data.txt").write_bytes(b"redirected")
    real_open = os.open
    swapped = []

    def swapping_open(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        if path == "real" and not swapped:
            swapped.append(True)
            real_dir.rename(tmp_path / "real-moved")
            (tmp_path / "real").symlink_to(evil_dir, target_is_directory=True)
        return descriptor

    monkeypatch.setattr(handoff.os, "open", swapping_open)
    assert handoff.read_bounded_regular_file(
        str(real_dir / "data.txt"), max_bytes=64) == b"original"
    assert swapped == [True]


def test_bounded_file_symlinked_ancestor_and_nul_refused(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    (real_dir / "data.txt").write_bytes(b"original")
    link = tmp_path / "link"
    link.symlink_to(real_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="^bounded-file-symlink$"):
        handoff.read_bounded_regular_file(str(link / "data.txt"), max_bytes=64)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff.read_bounded_regular_file("bad\x00path", max_bytes=64)
    with pytest.raises(ValueError, match="^bounded-file-not-regular$"):
        handoff.read_bounded_regular_file("/", max_bytes=64)


# --- _open_pinned_dir direct mutation-killing coverage (F6/F10) ---

def test_open_pinned_dir_defaults_flags_relative_and_missing(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    sub = tmp_path / "sub"
    sub.mkdir(mode=0o700)
    real_open = os.open
    calls = []

    def spy_open(path, flags, mode=0o777, *, dir_fd=None):
        calls.append((path, flags, dir_fd))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "open", spy_open)
    fd = handoff._open_pinned_dir(sub)
    os.close(fd)
    assert calls[0][0] == "/"
    assert all(flags & os.O_CLOEXEC for _, flags, _ in calls)
    assert all(flags & os.O_NOFOLLOW for _, flags, _ in calls)
    assert all(flags & os.O_DIRECTORY for _, flags, _ in calls)
    assert all(dir_fd is not None for _, _, dir_fd in calls[1:])
    assert calls[-1][0] == "sub"

    calls.clear()
    monkeypatch.chdir(tmp_path)
    fd = handoff._open_pinned_dir(Path("sub"))
    os.close(fd)
    assert calls[0][0] == "."
    assert calls[-1][0] == "sub"
    fd = handoff._open_pinned_dir(Path("."))
    os.close(fd)

    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(missing)
    assert not missing.exists()
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(missing, create_missing=False)
    assert not missing.exists()


def test_open_pinned_dir_degraded_without_nofollow(tmp_path, monkeypatch):
    import os
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    monkeypatch.delattr(handoff.os, "O_NOFOLLOW")
    real_stat = os.stat
    stat_calls = []

    def spy_stat(path, *, dir_fd=None, follow_symlinks=True):
        stat_calls.append((path, dir_fd, follow_symlinks))
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(handoff.os, "stat", spy_stat)
    with pytest.raises(ValueError, match="^bounded-file-symlink$"):
        handoff._open_pinned_dir(tmp_path / "link")
    assert any(path == "link" and dir_fd is not None
               and follow is False
               for path, dir_fd, follow in stat_calls)
    fd = handoff._open_pinned_dir(real)
    os.close(fd)
    created = tmp_path / "created"
    fd = handoff._open_pinned_dir(created, create_missing=True)
    os.close(fd)
    assert created.stat().st_mode & 0o777 == 0o700

    def failing_stat(path, *, dir_fd=None, follow_symlinks=True):
        if path == "real":
            raise PermissionError("denied")
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(handoff.os, "stat", failing_stat)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(real)


def test_open_pinned_dir_create_missing_failures_and_race(tmp_path, monkeypatch):
    import os
    real_mkdir = os.mkdir
    mkdir_calls = []

    def failing_mkdir(path, mode=0o777, *, dir_fd=None):
        mkdir_calls.append((path, mode, dir_fd))
        raise OSError("cannot create")

    monkeypatch.setattr(handoff.os, "mkdir", failing_mkdir)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(tmp_path / "new", create_missing=True)
    assert mkdir_calls[0][0] == "new"
    assert mkdir_calls[0][1] == 0o700
    assert mkdir_calls[0][2] is not None

    def racing_mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, 0o755, dir_fd=dir_fd)
        os.chmod(path, 0o755, dir_fd=dir_fd)
        raise FileExistsError(path)

    fchmod_calls = []
    monkeypatch.setattr(handoff.os, "mkdir", racing_mkdir)
    monkeypatch.setattr(handoff.os, "fchmod",
                        lambda fd, mode: fchmod_calls.append((fd, mode)))
    raced = tmp_path / "raced"
    fd = handoff._open_pinned_dir(raced, create_missing=True)
    os.close(fd)
    # A raced pre-existing directory is re-validated, never re-moded.
    assert raced.stat().st_mode & 0o777 == 0o755
    assert fchmod_calls == []


def test_open_pinned_dir_permission_retry_only_for_own_created(tmp_path, monkeypatch):
    import os
    import stat as stat_module
    real_open, real_stat, real_chmod = os.open, os.stat, os.chmod
    state = {"opens": 0}
    chmod_calls, stat_calls = [], []

    def denying_open(path, flags, mode=0o777, *, dir_fd=None):
        # First open misses (FileNotFound -> mkdir); second open is the
        # post-mkdir open that a mode-0000 directory denies.
        if path == "new":
            state["opens"] += 1
            if state["opens"] == 2:
                raise PermissionError("mode 0000")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    def spy_stat(path, *, dir_fd=None, follow_symlinks=True):
        stat_calls.append((path, dir_fd, follow_symlinks))
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def spy_chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
        chmod_calls.append((path, mode, dir_fd))
        return real_chmod(path, mode, dir_fd=dir_fd,
                          follow_symlinks=follow_symlinks)

    monkeypatch.setattr(handoff.os, "open", denying_open)
    monkeypatch.setattr(handoff.os, "stat", spy_stat)
    monkeypatch.setattr(handoff.os, "chmod", spy_chmod)
    target = tmp_path / "new"
    fd = handoff._open_pinned_dir(target, create_missing=True)
    os.close(fd)
    assert target.stat().st_mode & 0o777 == 0o700
    assert chmod_calls[0][0] == "new"
    assert chmod_calls[0][1] == 0o700
    assert chmod_calls[0][2] is not None
    assert any(path == "new" and dir_fd is not None and follow is False
               for path, dir_fd, follow in stat_calls)

    # Foreign-owned or non-directory retry target: refuse, never chmod.
    for bad_mode, bad_uid in ((stat_module.S_IFDIR | 0o700, os.geteuid() + 1),
                              (stat_module.S_IFREG | 0o600, os.geteuid())):
        state["opens"] = 0
        chmod_calls.clear()
        monkeypatch.setattr(
            handoff.os, "stat",
            lambda path, *, dir_fd=None, follow_symlinks=True,
            _m=bad_mode, _u=bad_uid: (
                SimpleNamespace(st_mode=_m, st_uid=_u) if path == "new2"
                else real_stat(path, dir_fd=dir_fd,
                               follow_symlinks=follow_symlinks)))

        def denying_open2(path, flags, mode=0o777, *, dir_fd=None):
            if path == "new2":
                state["opens"] += 1
                if state["opens"] == 2:
                    raise PermissionError("mode 0000")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(handoff.os, "open", denying_open2)
        with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
            handoff._open_pinned_dir(tmp_path / "new2", create_missing=True)
        assert chmod_calls == []
        # Clean the mode-0000/0700 created dir for the next parametrize.
        created_dir = tmp_path / "new2"
        if created_dir.exists():
            real_chmod(created_dir, 0o700)
            created_dir.rmdir()

    # Permission failure on a pre-existing directory is never chmodded.
    existing = tmp_path / "existing"
    existing.mkdir(mode=0o700)
    chmod_calls.clear()
    monkeypatch.setattr(handoff.os, "stat", spy_stat)

    def denying_existing(path, flags, mode=0o777, *, dir_fd=None):
        if path == "existing":
            raise PermissionError("denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "open", denying_existing)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(existing, create_missing=True)
    assert chmod_calls == []


def test_open_pinned_dir_created_owner_mismatch_and_retry_oserror(
        tmp_path, monkeypatch):
    import os
    real_open, real_close = os.open, os.close
    close_calls, fchmod_calls = [], []
    monkeypatch.setattr(handoff.os, "fstat",
                        lambda fd: SimpleNamespace(st_uid=os.geteuid() + 1))
    monkeypatch.setattr(handoff.os, "fchmod",
                        lambda fd, mode: fchmod_calls.append((fd, mode)))

    def spy_close(fd):
        close_calls.append(fd)
        return real_close(fd)

    monkeypatch.setattr(handoff.os, "close", spy_close)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(tmp_path / "foreign", create_missing=True)
    assert fchmod_calls and fchmod_calls[0][1] == 0o700
    assert fchmod_calls[0][0] in close_calls

    monkeypatch.undo()
    state = {"stage": 0}

    def flaky_open(path, flags, mode=0o777, *, dir_fd=None):
        if path == "flaky":
            state["stage"] += 1
            if state["stage"] == 2:
                raise PermissionError("mode 0000")
            if state["stage"] > 2:
                raise OSError("io error")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "open", flaky_open)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(tmp_path / "flaky", create_missing=True)


def test_open_pinned_dir_closes_parent_on_later_failure(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    (tmp_path / "a").mkdir(mode=0o700)
    monkeypatch.chdir(tmp_path)
    real_close = os.close
    close_calls = []
    monkeypatch.setattr(handoff.os, "close",
                        lambda fd: (close_calls.append(fd), real_close(fd))[1])
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(Path("a/missing"))
    # "." fd closed when advancing to "a"; "a" fd closed on failure.
    assert len(close_calls) == 2
    assert len(set(close_calls)) == 2


def test_open_pinned_dir_symlink_classification_and_nul(tmp_path, monkeypatch):
    import errno
    import os
    from pathlib import Path
    sub = tmp_path / "sub"
    sub.mkdir(mode=0o700)
    real_open, real_stat = os.open, os.stat
    stat_calls = []

    def spy_stat(path, *, dir_fd=None, follow_symlinks=True):
        stat_calls.append((path, dir_fd, follow_symlinks))
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(handoff.os, "stat", spy_stat)

    def enotdir_open(path, flags, mode=0o777, *, dir_fd=None):
        if path == "sub":
            raise OSError(errno.ENOTDIR, "not a directory")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "open", enotdir_open)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(sub)
    assert any(path == "sub" and dir_fd is not None and follow is False
               for path, dir_fd, follow in stat_calls)

    # Stat itself failing: ELOOP still classifies as symlink, ENOTDIR not.
    def failing_stat(path, *, dir_fd=None, follow_symlinks=True):
        if path == "sub":
            raise OSError("stat failed")
        return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(handoff.os, "stat", failing_stat)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(sub)

    def eloop_open(path, flags, mode=0o777, *, dir_fd=None):
        if path == "sub":
            raise OSError(errno.ELOOP, "symlink loop")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "open", eloop_open)
    with pytest.raises(ValueError, match="^bounded-file-symlink$"):
        handoff._open_pinned_dir(sub)

    monkeypatch.undo()
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(Path(str(tmp_path) + "/bad\x00name"))


def test_open_pinned_dir_raced_open_failure_exact_code(tmp_path, monkeypatch):
    import os
    real_mkdir, real_open = os.mkdir, os.open

    def racing_mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, 0o700, dir_fd=dir_fd)
        raise FileExistsError(path)

    opens = {"count": 0}

    def failing_open(path, flags, mode=0o777, *, dir_fd=None):
        # First open misses (FileNotFound -> racing mkdir); second open
        # is the raced-directory open that must map to the exact code.
        if path == "raced":
            opens["count"] += 1
            if opens["count"] == 2:
                raise OSError("cannot open raced directory")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(handoff.os, "mkdir", racing_mkdir)
    monkeypatch.setattr(handoff.os, "open", failing_open)
    with pytest.raises(ValueError, match="^bounded-file-unavailable$"):
        handoff._open_pinned_dir(tmp_path / "raced", create_missing=True)


# --- Negative-lane survivor regressions: exact single-fault behavior ---

def _attest(receipt, thread=4340, request_id=777):
    return handoff._attestation_from_receipt(
        receipt, repository="Blummer92/private-ckr6",
        thread=thread, request_id=request_id)


def test_attestation_from_receipt_repository_id_exact_bounds():
    assert _attest(_receipt(repository_id=1)) is not None
    assert _attest(_receipt(repository_id=10 ** 19 - 1)) is not None
    assert _attest(_receipt(repository_id=10 ** 19)) is None
    assert _attest(_receipt(repository_id=0)) is None
    # Wrong type refuses as None, never raises from the range comparison.
    assert _attest(_receipt(repository_id="424242")) is None
    assert _attest(_receipt(repository_id=True)) is None


@pytest.mark.parametrize("overrides,thread,request_id", [
    ({"issue_number": 4341}, 4340, 777),          # issue mismatch alone
    ({"issue_number": True}, 1, 777),             # bool issue alone
    ({"request_comment_id": 778}, 4340, 777),     # request mismatch alone
    ({"request_comment_id": True}, 4340, 1),      # bool request alone
    ({"operation": "bogus"}, 4340, 777),          # unknown operation alone
    ({"record_sha256": 123}, 4340, 777),          # non-str digest alone
    ({"record_sha256": "xyz"}, 4340, 777),        # malformed digest alone
])
def test_attestation_from_receipt_single_fault_refuses(
        overrides, thread, request_id):
    receipt = _receipt(**overrides)
    if thread == 1:
        receipt["path"] = "ckr6/v1/issues/1/requests/777.json"
    if request_id == 1:
        receipt["path"] = "ckr6/v1/issues/4340/requests/1.json"
    assert _attest(receipt, thread=thread, request_id=request_id) is None


def test_attestation_from_receipt_failed_repair_exact_attempt():
    pin = _attest(_receipt(operation="failed-repair", attempt_id="attempt-1"))
    assert pin is not None
    assert pin.record_sha256 == "c" * 64
    assert _attest(_receipt(operation="failed-repair",
                            attempt_id="  ")) is None
    assert _attest(_receipt(operation="failed-repair",
                            attempt_id=7)) is None


def test_attestation_matches_record_sha256_must_be_exact_digest():
    base = handoff.PrivateRecordAttestation(
        repository="Blummer92/private-ckr6", repository_id=424242,
        owner_id=32861845, path="ckr6/v1/issues/4340/requests/777.json",
        commit_sha="a" * 40, blob_sha="b" * 40, record_sha256="c" * 64)
    kwargs = {"repository": "Blummer92/private-ckr6", "thread": 4340,
              "request_id": 777}
    assert handoff.attestation_matches(base, **kwargs) is True
    for bad in ("xyz", "C" * 64, 123, ""):
        from dataclasses import replace
        altered = replace(base, record_sha256=bad)
        assert handoff.attestation_matches(altered, **kwargs) is False


def _committed_receipt(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    with handoff._ReceiptReservation(str(target)) as reservation:
        reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                           thread=4340, request_id=777)
    return target


def test_host_config_empty_receipt_file_uses_env_pin(tmp_path):
    env = {"AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE": "",
           "AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID": "424242",
           "AGENT_OS_CKR6_PRIVATE_OWNER_ID": "32861845",
           "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA": "a" * 40,
           "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA": "b" * 40}
    pin = handoff.private_attestation_from_host_config(
        env, repository="Blummer92/private-ckr6", thread=4340,
        request_id=777)
    assert pin is not None
    assert pin.record_sha256 is None
    assert pin.commit_sha == "a" * 40 and pin.blob_sha == "b" * 40


@pytest.mark.parametrize("name", [
    "AGENT_OS_CKR6_PRIVATE_REPOSITORY_ID",
    "AGENT_OS_CKR6_PRIVATE_OWNER_ID",
    "AGENT_OS_CKR6_PRIVATE_RECORD_COMMIT_SHA",
    "AGENT_OS_CKR6_PRIVATE_RECORD_BLOB_SHA",
])
def test_host_config_each_env_pin_var_alone_must_agree(tmp_path, name):
    target = _committed_receipt(tmp_path)
    env = {"AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE": str(target),
           name: "disagreeing-value"}
    assert handoff.private_attestation_from_host_config(
        env, repository="Blummer92/private-ckr6", thread=4340,
        request_id=777) is None


def test_receipt_reservation_abort_exact_state_and_idempotent(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    reservation = handoff._ReceiptReservation(str(target))
    reservation.__enter__()
    reservation.abort()
    assert reservation._temp_fd is None
    assert reservation._temp_name is None
    assert reservation._parent_fd is None
    reservation.abort()  # second abort is a no-op, never an error
    assert list(directory.iterdir()) == []


def test_receipt_reservation_abort_identity_without_temp_is_noop(tmp_path):
    reservation = handoff._ReceiptReservation(str(tmp_path / "receipt.json"))
    reservation._temp_identity = (1, 2)
    reservation.abort()  # must not stat a missing temp name
    assert reservation._parent_fd is None


def test_receipt_reservation_abort_never_follows_temp_symlink(tmp_path):
    import os
    directory = _receipt_dir(tmp_path)
    real = directory / "real.json"
    real.write_text("{}")
    link = directory / "receipt.json.tmp-link"
    link.symlink_to(real)
    reservation = handoff._ReceiptReservation(
        str(directory / "receipt.json"))
    reservation._parent_fd = os.open(directory, os.O_RDONLY)
    reservation._temp_name = link.name
    info = real.stat()
    reservation._temp_identity = (info.st_dev, info.st_ino)
    reservation.abort()
    # lstat identity of the symlink differs from the target identity, so
    # abort must leave both the symlink and its target untouched.
    assert link.is_symlink()
    assert real.read_text() == "{}"


def test_main_receipt_file_help_text_exact(monkeypatch, capsys):
    import sys
    monkeypatch.setattr(sys, "argv", ["handoff", "--help"])
    with pytest.raises(SystemExit) as exc:
        handoff.main()
    assert exc.value.code == 0
    normalized = " ".join(capsys.readouterr().out.split())
    assert ("--receipt-file RECEIPT_FILE owner-specified absolute path; "
            "the text-free "
            "producer receipt is reserved before publish and persisted "
            "0600 there for the reader pin (never printed or uploaded)"
            in normalized)


def test_main_receipt_file_exact_publish_and_commit_calls(
        monkeypatch, tmp_path, capsys):
    import sys
    ev, rs = tmp_path / "event.json", tmp_path / "result.json"
    ev.write_text("{}")
    rs.write_text('{"status":"sufficient"}')
    receipt_path = str(tmp_path / "pin" / "receipt.json")
    monkeypatch.setattr(sys, "argv", [
        "handoff", "--event", str(ev), "--result", str(rs),
        "--receipt-file", receipt_path])
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED", "enabled")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_REPOSITORY",
                       "Blummer92/private-ckr6")
    monkeypatch.setenv("AGENT_OS_CKR6_PRIVATE_GITHUB_TOKEN", "token")
    monkeypatch.setattr(handoff, "resolve_lesson_read_route",
                        lambda: SimpleNamespace(execute_read=lambda q: {}))
    record = {"issue_number": 4340, "request_comment_id": 777}
    monkeypatch.setattr(handoff, "build_private_record",
                        lambda event, result, read: record)
    calls = []
    receipt = {"schema": handoff.RECEIPT_SCHEMA}

    def publish(target, token, rec):
        calls.append(("publish", target, token, rec))
        return receipt

    class FakeReservation:
        def __init__(self, path):
            calls.append(("reserve", path))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def commit(self, rec, *, repository, thread, request_id):
            calls.append(("commit", rec, repository, thread, request_id))

    monkeypatch.setattr(handoff, "publish_private_record", publish)
    monkeypatch.setattr(handoff, "_ReceiptReservation", FakeReservation)
    assert handoff.main() == 0
    assert capsys.readouterr().out == (
        "ckr6-private-handoff: published-private-verified\n")
    assert calls == [
        ("reserve", receipt_path),
        ("publish", "Blummer92/private-ckr6", "token", record),
        ("commit", receipt, "Blummer92/private-ckr6", 4340, 777),
    ]


# --- survivor-targeted exact coverage: attestation file / reservation ---

def _attestation_file(tmp_path, raw=None, *, parent_mode=0o700):
    import os
    directory = _receipt_dir(tmp_path)
    directory.chmod(parent_mode)
    target = directory / "receipt.json"
    target.write_bytes(json.dumps(_receipt()).encode() if raw is None else raw)
    target.chmod(0o600)
    return directory, target


def _load_pin(path):
    return handoff.private_attestation_from_file(
        path, repository="Blummer92/private-ckr6", thread=4340,
        request_id=777)


def _fake_fstats(monkeypatch, fakes):
    """Replace os.fstat with queued fakes; later calls use the real one."""
    import os
    real = os.fstat
    queue = list(fakes)
    calls = []

    def fake(fd):
        calls.append(fd)
        if queue:
            return queue.pop(0)
        return real(fd)

    monkeypatch.setattr(handoff.os, "fstat", fake)
    return calls


def _stat_fake(mode, uid, *, nlink=1, size=0):
    return SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=nlink,
                           st_size=size, st_dev=7, st_ino=4242)


def test_attestation_file_path_type_and_relative_single_faults(
        tmp_path, monkeypatch):
    directory, target = _attestation_file(tmp_path)
    assert _load_pin(str(target)) is not None
    assert _load_pin("") is None
    assert _load_pin(None) is None
    assert _load_pin(123) is None

    class AbsoluteStr(str):
        pass

    # Exact str type required even for a valid absolute path.
    assert _load_pin(AbsoluteStr(str(target))) is None
    # Relative path to a valid receipt in cwd still refused.
    monkeypatch.chdir(directory)
    assert _load_pin("receipt.json") is None
    assert _load_pin("./receipt.json") is None


@pytest.mark.parametrize("parent_uid,parent_mode,accepted", [
    ("foreign", 0o700, False),   # foreign parent alone
    (1, 0o700, False),           # uid 1 is not root
    ("euid", 0o720, False),      # group-write alone
    ("euid", 0o702, False),      # other-write alone
    ("euid", 0o701, True),       # other-execute alone is allowed
    (0, 0o700, True),            # root parent allowed
])
def test_attestation_file_parent_owner_mode_exact(
        tmp_path, monkeypatch, parent_uid, parent_mode, accepted):
    import os
    import stat
    directory, target = _attestation_file(tmp_path)
    uid = os.geteuid() + 1 if parent_uid == "foreign" else (
        os.geteuid() if parent_uid == "euid" else parent_uid)
    raw_len = len(target.read_bytes())
    _fake_fstats(monkeypatch, [
        _stat_fake(stat.S_IFDIR | parent_mode, uid),
        _stat_fake(stat.S_IFREG | 0o600, os.geteuid(), size=raw_len),
    ])
    pin = _load_pin(str(target))
    assert (pin is not None) is accepted
    if accepted:
        assert pin.commit_sha == "a" * 40


def test_attestation_file_open_flags_exact(tmp_path, monkeypatch):
    import os
    directory, target = _attestation_file(tmp_path)
    real_open = os.open
    calls = []

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        calls.append((path, flags, args, kwargs, fd))
        return fd

    monkeypatch.setattr(handoff.os, "open", recording_open)
    assert _load_pin(str(target)) is not None
    file_calls = [c for c in calls if c[0] == "receipt.json"]
    assert len(file_calls) == 1
    _, flags, args, kwargs, _ = file_calls[0]
    assert flags == (os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
                     | os.O_NONBLOCK)
    assert args == ()
    assert set(kwargs) == {"dir_fd"}
    assert kwargs["dir_fd"] in [c[4] for c in calls[:-1]]


@pytest.mark.parametrize("file_uid,file_size,accepted", [
    (1, None, False),        # uid 1 is not root
    (0, None, True),         # root-owned file allowed
    ("euid", 1, True),       # st_size lower bound inclusive
    ("euid", 4096, True),    # st_size upper bound inclusive
    ("euid", 4097, False),   # st_size above bound refused
    ("euid", 0, False),
])
def test_attestation_file_owner_and_size_bounds_exact(
        tmp_path, monkeypatch, file_uid, file_size, accepted):
    import os
    import stat
    directory, target = _attestation_file(tmp_path)
    uid = os.geteuid() if file_uid == "euid" else file_uid
    size = len(target.read_bytes()) if file_size is None else file_size
    _fake_fstats(monkeypatch, [
        _stat_fake(stat.S_IFDIR | 0o700, os.geteuid()),
        _stat_fake(stat.S_IFREG | 0o600, uid, size=size),
    ])
    pin = _load_pin(str(target))
    assert (pin is not None) is accepted


def test_attestation_file_read_sizes_and_chunk_join_exact(
        tmp_path, monkeypatch):
    import os
    directory, target = _attestation_file(tmp_path)
    raw_len = len(target.read_bytes())
    real_read = os.read
    sizes = []

    def capped_read(fd, size):
        sizes.append(size)
        return real_read(fd, min(size, 100))

    monkeypatch.setattr(handoff.os, "read", capped_read)
    pin = _load_pin(str(target))
    assert pin is not None and pin.record_sha256 == "c" * 64
    expected = []
    remaining = 4097
    consumed = 0
    while remaining > 0:
        expected.append(remaining)
        chunk = min(100, remaining, raw_len - consumed)
        if chunk == 0:
            break
        consumed += chunk
        remaining -= chunk
    assert sizes == expected


def test_attestation_file_final_read_at_remaining_one(tmp_path, monkeypatch):
    import os
    raw = json.dumps(_receipt()).encode()
    raw = raw + b" " * (4096 - len(raw))  # exactly 4096, valid JSON
    directory, target = _attestation_file(tmp_path, raw)
    real_read = os.read
    sizes = []

    def recording_read(fd, size):
        sizes.append(size)
        return real_read(fd, size)

    monkeypatch.setattr(handoff.os, "read", recording_read)
    assert _load_pin(str(target)) is not None
    assert sizes == [4097, 1]


@pytest.mark.parametrize("raw_len,accepted", [
    (1, True), (4096, True), (4097, False),
])
def test_attestation_file_raw_length_bounds_exact(
        tmp_path, monkeypatch, raw_len, accepted):
    import os
    import stat
    directory, target = _attestation_file(tmp_path, b"x" * raw_len)
    _fake_fstats(monkeypatch, [
        _stat_fake(stat.S_IFDIR | 0o700, os.geteuid()),
        _stat_fake(stat.S_IFREG | 0o600, os.geteuid(),
                   size=min(raw_len, 4096)),
    ])
    strict_calls = []

    def fake_strict(raw, *, max_bytes):
        strict_calls.append((len(raw), max_bytes))
        return _receipt()

    monkeypatch.setattr(handoff, "strict_json_loads", fake_strict)
    pin = _load_pin(str(target))
    assert (pin is not None) is accepted
    if accepted:
        assert strict_calls == [(raw_len, 4096)]
    else:
        assert strict_calls == []


def test_reservation_enter_path_single_faults_exact_code(tmp_path, monkeypatch):
    directory = _receipt_dir(tmp_path)
    for bad in (None, 123, "", "/", "receipt.json", "./receipt.json"):
        reservation = handoff._ReceiptReservation(bad)
        with pytest.raises(handoff.PrivateHandoffRefused) as exc:
            reservation.__enter__()
        assert str(exc.value) == "handoff-receipt-unavailable"
        assert exc.value.args == ("handoff-receipt-unavailable",)
    # Relative name in a trusted cwd still refused, creates nothing.
    monkeypatch.chdir(directory)
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff._ReceiptReservation("receipt.json").__enter__()
    assert str(exc.value) == "handoff-receipt-unavailable"
    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("parent_uid,parent_mode,accepted", [
    ("foreign", 0o700, False),
    (1, 0o700, False),
    ("euid", 0o720, False),
    ("euid", 0o702, False),
    ("euid", 0o701, True),
    (0, 0o700, True),
])
def test_reservation_enter_parent_owner_mode_exact(
        tmp_path, monkeypatch, parent_uid, parent_mode, accepted):
    import os
    import stat
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    uid = os.geteuid() + 1 if parent_uid == "foreign" else (
        os.geteuid() if parent_uid == "euid" else parent_uid)
    real_fstat = os.fstat
    calls = []

    def fake_fstat(fd):
        calls.append(fd)
        if len(calls) == 1:
            return _stat_fake(stat.S_IFDIR | parent_mode, uid)
        return real_fstat(fd)

    monkeypatch.setattr(handoff.os, "fstat", fake_fstat)
    reservation = handoff._ReceiptReservation(str(target))
    if accepted:
        reservation.__enter__()
        reservation.abort()
        assert list(directory.iterdir()) == []
    else:
        with pytest.raises(handoff.PrivateHandoffRefused) as exc:
            reservation.__enter__()
        assert str(exc.value) == "handoff-receipt-unavailable"
        assert list(directory.iterdir()) == []


def test_reservation_enter_dangling_symlink_destination_refused(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    target.symlink_to(directory / "absent.json")
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff._ReceiptReservation(str(target)).__enter__()
    assert str(exc.value) == "handoff-receipt-unavailable"
    assert target.is_symlink()
    assert [p.name for p in directory.iterdir()] == ["receipt.json"]


def test_reservation_enter_temp_name_flags_mode_exact(tmp_path, monkeypatch):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    token_args = []

    def fake_token_hex(n):
        token_args.append(n)
        return "ab" * 16

    monkeypatch.setattr(handoff.secrets, "token_hex", fake_token_hex)
    real_open = os.open
    calls = []

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        calls.append((path, flags, args, kwargs, fd))
        return fd

    monkeypatch.setattr(handoff.os, "open", recording_open)
    reservation = handoff._ReceiptReservation(str(target))
    reservation.__enter__()
    try:
        assert token_args == [16]
        assert reservation._temp_name == "receipt.json.tmp-" + "ab" * 16
        temp_calls = [c for c in calls if c[0] == reservation._temp_name]
        assert len(temp_calls) == 1
        _, flags, args, kwargs, _ = temp_calls[0]
        assert flags == (os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | os.O_NOFOLLOW | os.O_CLOEXEC)
        assert args == (0o600,)
        assert kwargs == {"dir_fd": reservation._parent_fd}
        info = os.fstat(reservation._temp_fd)
        assert info.st_mode & 0o777 == 0o600
        assert info.st_nlink == 1
        assert reservation._temp_identity == (info.st_dev, info.st_ino)
    finally:
        reservation.abort()


@pytest.mark.parametrize("mode,uid,nlink", [
    ("dir", "euid", 1),      # non-regular alone
    ("reg600", "euid", 2),   # hardlink count alone
    ("reg600", "foreign", 1),  # foreign owner alone
    ("reg640", "euid", 1),   # wrong mode alone
])
def test_reservation_enter_temp_identity_single_faults(
        tmp_path, monkeypatch, mode, uid, nlink):
    import os
    import stat
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    modes = {"dir": stat.S_IFDIR | 0o700,
             "reg600": stat.S_IFREG | 0o600,
             "reg640": stat.S_IFREG | 0o640}
    real_fstat = os.fstat
    calls = []

    def fake_fstat(fd):
        calls.append(fd)
        if len(calls) == 1:
            return real_fstat(fd)
        return _stat_fake(
            modes[mode],
            os.geteuid() + 1 if uid == "foreign" else os.geteuid(),
            nlink=nlink)

    monkeypatch.setattr(handoff.os, "fstat", fake_fstat)
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff._ReceiptReservation(str(target)).__enter__()
    assert str(exc.value) == "handoff-receipt-unavailable"
    # Identity was never recorded, so abort cannot prove ownership and
    # leaves exactly the one temp file for reconciliation.
    remaining = list(directory.iterdir())
    assert len(remaining) == 1
    assert remaining[0].name.startswith("receipt.json.tmp-")


def test_reservation_enter_open_oserror_exact_code(tmp_path, monkeypatch):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if isinstance(path, str) and ".tmp-" in path:
            raise OSError("simulated temp open failure")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(handoff.os, "open", failing_open)
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        handoff._ReceiptReservation(str(target)).__enter__()
    assert str(exc.value) == "handoff-receipt-unavailable"
    assert exc.value.__cause__ is None
    assert list(directory.iterdir()) == []


def test_reservation_commit_invalid_receipt_exact_code(tmp_path):
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    with handoff._ReceiptReservation(str(target)) as reservation:
        with pytest.raises(handoff.PrivateHandoffRefused) as exc:
            reservation.commit(_receipt(blob_sha="xyz"),
                               repository="Blummer92/private-ckr6",
                               thread=4340, request_id=777)
    assert str(exc.value) == "handoff-receipt-persist-failed"
    assert not target.exists()


def test_reservation_commit_partial_and_single_byte_writes(tmp_path, monkeypatch):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    real_write = os.write
    sequence = [10, 1]
    calls = []

    def partial_write(fd, data):
        calls.append(len(data))
        if sequence:
            amount = sequence.pop(0)
            return real_write(fd, bytes(data[:amount]))
        return real_write(fd, data)

    monkeypatch.setattr(handoff.os, "write", partial_write)
    reservation = handoff._ReceiptReservation(str(target))
    reservation.__enter__()
    reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                       thread=4340, request_id=777)
    raw = handoff._canonical(_receipt()) + b"\n"
    assert target.read_bytes() == raw
    assert calls == [len(raw), len(raw) - 10, len(raw) - 11]
    assert reservation._temp_fd is None
    assert reservation._temp_name is None
    assert reservation._parent_fd is None
    assert list(directory.iterdir()) == [target]


def test_reservation_commit_zero_write_is_persist_failed(tmp_path, monkeypatch):
    import os
    directory = _receipt_dir(tmp_path)
    target = directory / "receipt.json"
    real_write = os.write
    calls = []

    def zero_then_real(fd, data):
        calls.append(len(data))
        if len(calls) == 1:
            return 0
        return real_write(fd, data)

    monkeypatch.setattr(handoff.os, "write", zero_then_real)
    reservation = handoff._ReceiptReservation(str(target))
    reservation.__enter__()
    with pytest.raises(handoff.PrivateHandoffRefused) as exc:
        reservation.commit(_receipt(), repository="Blummer92/private-ckr6",
                           thread=4340, request_id=777)
    assert str(exc.value) == "handoff-receipt-persist-failed"
    assert len(calls) == 1  # stalled write never retried
    assert not target.exists()


def test_publish_failed_repair_receipt_attempt_id_exact():
    entry, _, _ = _record()
    entry = {**entry, "operation": "failed-repair",
             "attempt_id": "attempt-42"}

    def private(method, path, token, payload=None):
        if method == "GET":
            return 200, _repo()
        return 201, {"content": {"path": handoff.private_path(4340, 777),
                                  "sha": _blob_sha(entry)},
                     "commit": {"sha": "a" * 40}}

    receipt = handoff.publish_private_record(
        "Blummer92/private-ckr6", "secret", entry, api=private)
    assert receipt["operation"] == "failed-repair"
    assert receipt["attempt_id"] == "attempt-42"


def test_open_pinned_dir_child_dir_fd_exact(tmp_path, monkeypatch):
    import os
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    real_open = os.open
    calls = []

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        calls.append((path, kwargs.get("dir_fd", "absent"), fd))
        return fd

    monkeypatch.setattr(handoff.os, "open", recording_open)
    fd = handoff._open_pinned_dir(nested)
    try:
        assert os.fstat(fd).st_ino == nested.stat().st_ino
        # Root open has no dir_fd; every component open is relative to
        # the previously pinned parent descriptor, never cwd/None.
        assert calls[0][0] == "/"
        assert calls[0][1] == "absent"
        for index in range(1, len(calls)):
            assert calls[index][1] == calls[index - 1][2]
        assert calls[-1][0] == "b"
        assert calls[-1][2] == fd
    finally:
        os.close(fd)


def test_open_pinned_dir_raced_creation_reopen_dir_fd_exact(
        tmp_path, monkeypatch):
    import os
    real_mkdir, real_open = os.mkdir, os.open
    open_calls = []

    def racing_mkdir(path, mode=0o777, *, dir_fd=None):
        real_mkdir(path, 0o755, dir_fd=dir_fd)
        raise FileExistsError(path)

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        open_calls.append((path, kwargs.get("dir_fd", "absent"), fd))
        return fd

    monkeypatch.setattr(handoff.os, "mkdir", racing_mkdir)
    monkeypatch.setattr(handoff.os, "open", recording_open)
    raced = tmp_path / "raced"
    fd = handoff._open_pinned_dir(raced, create_missing=True)
    try:
        assert os.fstat(fd).st_ino == raced.stat().st_ino
        raced_calls = [c for c in open_calls if c[0] == "raced"]
        assert len(raced_calls) == 1
        # Re-open after raced creation is relative to the pinned parent,
        # never cwd (dir_fd omitted/None).
        parent_fd = open_calls[open_calls.index(raced_calls[0]) - 1][2]
        assert raced_calls[0][1] == parent_fd
        assert raced_calls[0][2] == fd
    finally:
        os.close(fd)


# --- replay-timeout mutants: exact bounded-file open/read contract ---
# Mutants that drop O_NONBLOCK (or otherwise change the final-component
# open flags / fstat refusal) hang independent replay on the FIFO case in
# the hardening suite: opening a FIFO O_RDONLY without O_NONBLOCK blocks
# forever. These tests pin the exact contract and fail fast instead: the
# FIFO open is intercepted and a missing O_NONBLOCK raises immediately
# rather than delegating to a blocking open.

def test_bounded_file_open_flags_fdopen_and_read_size_exact(
        tmp_path, monkeypatch):
    import os
    target = tmp_path / "data.txt"
    target.write_bytes(b"synthetic")
    real_open = os.open
    open_calls = []

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        open_calls.append((path, flags, args, kwargs, fd))
        return fd

    fdopen_calls = []
    read_sizes = []

    class RecordingStream:
        def __init__(self, fd):
            self._fd = fd

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            os.close(self._fd)
            return False

        def fileno(self):
            return self._fd

        def read(self, size):
            read_sizes.append(size)
            return os.read(self._fd, size)

    def recording_fdopen(fd, mode):
        fdopen_calls.append((fd, mode))
        return RecordingStream(fd)

    monkeypatch.setattr(handoff.os, "open", recording_open)
    monkeypatch.setattr(handoff.os, "fdopen", recording_fdopen)
    assert handoff.read_bounded_regular_file(
        str(target), max_bytes=64) == b"synthetic"
    file_calls = [c for c in open_calls if c[0] == "data.txt"]
    assert len(file_calls) == 1
    _, flags, args, kwargs, file_fd = file_calls[0]
    assert flags == (os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
                     | os.O_NONBLOCK)
    assert args == ()
    assert set(kwargs) == {"dir_fd"}
    # Final component opened relative to the pinned parent descriptor,
    # and that parent descriptor is closed before returning.
    assert kwargs["dir_fd"] in [c[4] for c in open_calls[:-1]]
    with pytest.raises(OSError):
        os.fstat(kwargs["dir_fd"])
    assert fdopen_calls == [(file_fd, "rb")]
    assert read_sizes == [65]
    with pytest.raises(OSError):
        os.fstat(file_fd)


def test_bounded_file_fifo_refused_without_blocking_open(
        tmp_path, monkeypatch):
    import os
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    real_open = os.open
    file_flags = []

    def guarded_open(path, flags, *args, **kwargs):
        if path == "fifo":
            file_flags.append(flags)
            if not flags & os.O_NONBLOCK:
                # Fail fast: delegating would block forever on the FIFO.
                raise AssertionError(
                    f"FIFO opened without O_NONBLOCK: flags={flags:#o}")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(handoff.os, "open", guarded_open)
    with pytest.raises(ValueError, match="^bounded-file-not-regular$"):
        handoff.read_bounded_regular_file(str(fifo), max_bytes=64)
    assert file_flags == [os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
                          | os.O_NONBLOCK]


def test_attestation_file_read_loop_stops_at_remaining_zero(
        tmp_path, monkeypatch):
    # mutmut_82: `while remaining > 0` -> `>= 0` adds a read(fd, 0) call
    # once exactly 4097 bytes have been consumed. Pin the exact sequence.
    import os
    directory, target = _attestation_file(tmp_path)
    chunks = [b"x" * 4096, b"y"]
    sizes = []

    def fake_read(fd, size):
        sizes.append(size)
        if len(sizes) > 2:
            raise AssertionError(f"extra os.read call: sizes={sizes}")
        return chunks.pop(0)

    monkeypatch.setattr(handoff.os, "read", fake_read)
    assert _load_pin(str(target)) is None  # 4097 raw bytes: oversized
    assert sizes == [4097, 1]
