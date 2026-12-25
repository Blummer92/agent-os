"""Offline producer provenance and freshness adversarial tests."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest

from agent_os_execution_service.ckr6_producer_verification import (
    ProducerUnproven, verify_producer, utc_time,
)
from agent_os_execution_service.ckr6_github_bridge import serialize_ckr6_result_comment
from test_ckr6_result_consumption import _result
from test_ckr6_actions_prewrite import REPO, PR, OWNER_ID

REQUEST_AT = "2026-12-09T17:00:00Z"
RESULT_AT = "2026-12-09T17:01:00Z"
SELECTOR_AT = "2026-12-09T17:02:00Z"
REQUEST_BODY = '/agent-os ckr6 {"issue_number":4281,"operation":"issue-start","repository":"Blummer92/agent-os","task_reference":"PR #4281 ' + "a" * 40 + '"}'


class FrozenDatetime(datetime):
    """Preserve timestamp parsing while controlling wall-clock freshness."""
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc)


class TwoDaysLater(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 11, 17, 3, tzinfo=timezone.utc)


class Reader:
    def __init__(self, records):
        self.records = records

    def read_issue_comments(self, repository, number):
        assert (repository, number) == (REPO, PR)
        return self.records


class Transport:
    def __init__(self, result, record, **overrides):
        self.result_bytes = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
        self.proof = {
            "schema": "agent-os-ckr6-producer-v2",
            "repository": REPO,
            "workflow": ".github/workflows/agent-os-ckr6.yml",
            "run_id": 400,
            "run_attempt": 1,
            "request_comment_id": 700,
            "request_created_at": REQUEST_AT,
            "request_sha256": hashlib.sha256(REQUEST_BODY.encode()).hexdigest(),
            "thread_number": PR,
            "result_sha256": hashlib.sha256(self.result_bytes).hexdigest(),
            "posted_comment_id": record["id"],
        }
        self.proof.update(overrides)
        self.run = {
            "id": 400, "run_attempt": 1,
            "repository": {"full_name": REPO},
            "actor": {"id": OWNER_ID},
            "path": ".github/workflows/agent-os-ckr6.yml",
            "event": "issue_comment", "head_branch": "main",
            "status": "completed", "conclusion": "success",
            "created_at": "2026-12-09T17:00:30Z",
        }

    def list_workflow_runs(self, workflow, params):
        return {"total_count": 1, "workflow_runs": [self.run]}

    def list_run_jobs(self, run_id, *, attempt):
        assert (run_id, attempt) == ("400", 1)
        return [{"name": "Execute finite CKR6 request", "status": "completed",
                 "run_attempt": 1, "conclusion": "success"}]

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        if member == "producer-attestation.json":
            return json.dumps(self.proof).encode()
        return self.result_bytes


def fixture():
    result = _result(issue_number=PR)
    body = serialize_ckr6_result_comment(result, request_comment_id=700)
    record = {
        "id": 900, "body": body,
        "user": {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"},
        "created_at": RESULT_AT, "updated_at": RESULT_AT,
        "issue_url": f"https://api.github.com/repos/{REPO}/issues/{PR}",
        "html_url": f"https://github.com/{REPO}/pull/{PR}#issuecomment-900",
    }
    return result, record


def verify(transport, record, *, selector=SELECTOR_AT):
    return verify_producer(
        transport, Reader([record]), thread=PR, kind="pr",
        request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=selector,
        expected_issue=2425,
    )


def test_exact_result_and_producer_attestation_matches(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    assert verify(Transport(result, record), record) == 900


@pytest.mark.parametrize("changed", [
    {"request_sha256": "0" * 64},
    {"posted_comment_id": 901},
    {"result_sha256": "f" * 64},
    {"run_attempt": 2},
    {"request_comment_id": 701},
    {"schema": "untrusted"},
])
def test_producer_misbinding_is_refused(monkeypatch, changed):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    with pytest.raises(ProducerUnproven, match="ckr6-producer-unproven"):
        verify(Transport(result, record, **changed), record)



def test_producer_run_binding_is_exact_and_blocks_cross_run_replay(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    kwargs = dict(thread=PR, kind="pr", request_id=700,
                  request_created=REQUEST_AT, request_body=REQUEST_BODY,
                  selector_created=SELECTOR_AT, expected_issue=2425)
    assert verify_producer(
        transport, Reader([record]), **kwargs,
        expected_run_id=400, expected_run_attempt=1
    ) == 900
    for run_id, attempt in ((401, 1), (400, 2)):
        with pytest.raises(ProducerUnproven, match="ckr6-producer-unproven"):
            verify_producer(
                transport, Reader([record]), **kwargs,
                expected_run_id=run_id, expected_run_attempt=attempt
            )
    with pytest.raises(ProducerUnproven, match="run-scope-invalid"):
        verify_producer(
            transport, Reader([record]), **kwargs,
            expected_run_id=400
        )
    with pytest.raises(ProducerUnproven, match="run-scoped-cache-unproven"):
        verify_producer(
            transport, Reader([record]), **kwargs,
            expected_run_id=400, expected_run_attempt=1,
            proven_result_comment_id=900
        )

def test_stale_selector_fails_before_producer_read(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", TwoDaysLater)
    result, record = fixture()
    with pytest.raises(ProducerUnproven, match="ckr6-task-evidence-stale"):
        verify(Transport(result, record), record)


def test_synthetic_bot_record_without_matching_run_is_refused(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["conclusion"] = "failure"
    with pytest.raises(ProducerUnproven, match="ckr6-producer-unproven"):
        verify(transport, record)


class _NoProvenanceReads:
    def list_workflow_runs(self, *args):
        raise AssertionError("provenance re-read despite proven receipt")

    list_run_jobs = download_run_artifact = list_workflow_runs


def _verify_proven(record, proven, *, records=None, selector=SELECTOR_AT, **kwargs):
    return verify_producer(
        _NoProvenanceReads(), Reader(records if records is not None else [record]),
        thread=PR, kind="pr", request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=selector,
        expected_issue=2425, proven_result_comment_id=proven, **kwargs)


def test_proven_receipt_skips_only_immutable_provenance_reads(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    _, record = fixture()
    assert _verify_proven(record, 900) == 900


@pytest.mark.parametrize("proven", [901, 0, -1, True, "900"])
def test_proven_receipt_must_name_the_freshly_selected_record(monkeypatch, proven):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    _, record = fixture()
    with pytest.raises(ProducerUnproven, match="ckr6-producer-result-changed"):
        _verify_proven(record, proven)


def test_proven_receipt_never_bypasses_freshness_checks(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    duplicate = dict(record, id=902)
    with pytest.raises(ProducerUnproven, match="ckr6-producer-result-ambiguous"):
        _verify_proven(record, 900, records=[record, duplicate])
    with pytest.raises(ProducerUnproven, match="ckr6-producer-result-changed"):
        _verify_proven(record, 900, expected_result=dict(result, status="not-needed"))
    monkeypatch.setattr(module, "datetime", TwoDaysLater)
    with pytest.raises(ProducerUnproven, match="ckr6-task-evidence-stale"):
        _verify_proven(record, 900)


# ---------------------------------------------------------------------------
# Lane C: single-field hostile producer provenance. Each case flips exactly
# one field of an otherwise canonical run/job/proof, so a mutant that drops
# or weakens that one conjunct in verify_producer admits and is killed.

def _hostile(monkeypatch, mutate):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    mutate(transport)
    with pytest.raises(ProducerUnproven, match="ckr6-producer-unproven"):
        verify(transport, record)


@pytest.mark.parametrize("field,value", [
    ("actor", {"id": 9999}),                      # not the owner
    ("actor", {"login": "Blummer92"}),            # login without exact id
    ("actor", None),
    ("repository", {"full_name": "fork/agent-os"}),
    ("repository", None),
    ("path", ".github/workflows/other.yml"),
    ("path", ".github/workflows/agent-os-ckr6.yml@refs/heads/evil"),
    ("path", ".github/workflows/agent-os-ckr6.yml@refs/heads/main-evil"),
    ("path", None),
    ("path", 42),
    ("event", "push"),
    ("event", "workflow_dispatch"),
    ("head_branch", "feature"),
    ("head_branch", None),
    ("status", "in_progress"),
    ("status", "queued"),
    ("conclusion", "cancelled"),
    ("conclusion", None),
    ("run_attempt", 0),
    ("run_attempt", -1),
    ("run_attempt", True),
    ("run_attempt", "1"),
    ("id", "400"),
    ("id", True),
    ("created_at", "2026-12-09T17:02:01Z"),      # after the selector
])
def test_single_field_hostile_run_is_refused(monkeypatch, field, value):
    _hostile(monkeypatch, lambda t: t.run.update({field: value}))


def test_canonical_path_with_main_ref_suffix_still_admits(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["path"] = ".github/workflows/agent-os-ckr6.yml@refs/heads/main"
    assert verify(transport, record) == 900


def test_run_created_exactly_at_selector_still_admits(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["created_at"] = SELECTOR_AT
    assert verify(transport, record) == 900


def test_run_with_invalid_created_at_is_typed_refusal(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["created_at"] = "not-a-time"
    with pytest.raises(ProducerUnproven, match="ckr6-producer-time-invalid"):
        verify(transport, record)


@pytest.mark.parametrize("jobs", [
    [],
    [{"name": "Other job", "run_attempt": 1, "status": "completed", "conclusion": "success"}],
    [{"name": "Execute finite CKR6 request", "run_attempt": 1, "status": "completed",
      "conclusion": "failure"}],
    [{"name": "Execute finite CKR6 request", "run_attempt": 1, "status": "completed",
      "conclusion": None}],
    [{"name": "Execute finite CKR6 request", "run_attempt": 2, "status": "completed",
      "conclusion": "success"}],
    [{"name": "Execute finite CKR6 request", "run_attempt": 1, "status": "completed",
      "conclusion": "success"}] * 2,              # two execute jobs
    [{"name": "Execute finite CKR6 request", "run_attempt": 1,
      "status": "in_progress", "conclusion": "success"}],
    ["not-a-mapping"],
])
def test_single_field_hostile_job_set_is_refused(monkeypatch, jobs):
    _hostile(monkeypatch, lambda t: setattr(t, "list_run_jobs",
                                           lambda run_id, *, attempt: jobs))


@pytest.mark.parametrize("changed", [
    {"repository": "fork/agent-os"},
    {"workflow": ".github/workflows/other.yml"},
    {"workflow": ".github/workflows/agent-os-ckr6.yml@refs/heads/main"},
    {"run_id": 401},
    {"thread_number": PR + 1},
    {"request_created_at": "2026-12-09T16:59:00Z"},
])
def test_single_field_hostile_attestation_is_refused(monkeypatch, changed):
    _hostile(monkeypatch, lambda t: t.proof.update(changed))


def test_result_artifact_bytes_must_equal_selected_payload(monkeypatch):
    def swap(transport):
        payload = json.loads(transport.result_bytes)
        payload["status"] = "not-needed"
        transport.result_bytes = json.dumps(
            payload, sort_keys=True, separators=(",", ":")).encode()
        transport.proof["result_sha256"] = hashlib.sha256(
            transport.result_bytes).hexdigest()
    _hostile(monkeypatch, swap)


def test_unavailable_artifact_for_only_candidate_is_refused(monkeypatch):
    def unavailable(transport):
        def download(run_id, *, name, member, max_bytes):
            raise OSError("artifact expired")
        transport.download_run_artifact = download
    _hostile(monkeypatch, unavailable)


@pytest.mark.parametrize("response,reason", [
    ({"total_count": 201, "workflow_runs": []},
     "ckr6-producer-runs-incomplete"),
    ({"total_count": "1", "workflow_runs": []},
     "ckr6-producer-runs-incomplete"),
    ({"total_count": -1, "workflow_runs": []},
     "ckr6-producer-runs-incomplete"),
    ({"total_count": 2, "workflow_runs": []},
     "ckr6-producer-runs-incomplete"),
    ({"total_count": 1, "workflow_runs": ["not-a-mapping"]},
     "ckr6-producer-runs-incomplete"),
    ({"workflow_runs": []}, "ckr6-producer-runs-incomplete"),
    ({"total_count": 0}, "ckr6-producer-runs-unavailable"),
    ({"total_count": 0, "workflow_runs": {}}, "ckr6-producer-runs-unavailable"),
    ([], "ckr6-producer-runs-unavailable"),
])
def test_hostile_run_population_is_refused(monkeypatch, response, reason):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.list_workflow_runs = lambda workflow, params: response
    with pytest.raises(ProducerUnproven, match=reason):
        verify(transport, record)


def test_three_full_pages_are_incomplete_not_truncated(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    pages = []

    def runs(workflow, params):
        pages.append(params["page"])
        return {"total_count": 200,
                "workflow_runs": [dict(transport.run) for _ in range(100)]}

    transport.list_workflow_runs = runs
    with pytest.raises(ProducerUnproven,
                       match="ckr6-producer-runs-incomplete"):
        verify(transport, record)
    assert pages == ["1", "2", "3"]


def _verify_at(monkeypatch, *, request_at=REQUEST_AT, selector=SELECTOR_AT,
               now=None):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    # The proof binds the request creation time; keep it consistent so only
    # the freshness bound under test can refuse.
    transport = Transport(result, record, request_created_at=request_at)
    return verify_producer(
        transport, Reader([record]), thread=PR, kind="pr",
        request_id=700, request_created=request_at,
        request_body=REQUEST_BODY, selector_created=selector,
        expected_issue=2425, now=now)


def test_24h_request_to_selector_boundary(monkeypatch):
    # Exactly 24h admits; one second beyond is stale. Selector is also the
    # run-population upper bound, so move now with it.
    assert _verify_at(
        monkeypatch, request_at="2026-12-08T17:02:00Z",
        now=datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc)) == 900
    with pytest.raises(ProducerUnproven, match="ckr6-task-evidence-stale"):
        _verify_at(monkeypatch, request_at="2026-12-08T17:01:59Z",
                   now=datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc))


def test_24h_selector_to_now_boundary(monkeypatch):
    assert _verify_at(
        monkeypatch,
        now=datetime(2026, 12, 10, 17, 2, tzinfo=timezone.utc)) == 900
    with pytest.raises(ProducerUnproven, match="ckr6-task-evidence-stale"):
        _verify_at(monkeypatch,
                   now=datetime(2026, 12, 10, 17, 2, 1,
                                tzinfo=timezone.utc))


@pytest.mark.parametrize("request_at,selector,now", [
    ("2026-12-09T17:02:01Z", SELECTOR_AT, None),   # request after selector
    (REQUEST_AT, "2026-12-09T17:03:01Z", None),    # selector after now
])
def test_chronology_inversion_is_stale(monkeypatch, request_at, selector, now):
    with pytest.raises(ProducerUnproven, match="ckr6-task-evidence-stale"):
        _verify_at(monkeypatch, request_at=request_at, selector=selector,
                   now=now)
