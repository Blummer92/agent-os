"""Offline producer provenance and freshness adversarial tests."""
from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone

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
        self.query_request_at = REQUEST_AT
        self.query_selector_at = SELECTOR_AT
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
        expected = {
            "event": "issue_comment", "branch": "main",
            "created": f"{self.query_request_at}..{self.query_selector_at}",
            "per_page": "100", "page": "1",
        }
        assert workflow == "agent-os-ckr6.yml"
        assert params == expected, (params, expected)
        return {"total_count": 1, "workflow_runs": [self.run]}

    def list_run_jobs(self, run_id, *, attempt):
        assert (run_id, attempt) == ("400", 1)
        return [{"name": "Execute finite CKR6 request", "status": "completed",
                 "run_attempt": 1, "conclusion": "success"}]

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        assert run_id == "400"
        assert (name, member, max_bytes) in {
            ("agent-os-ckr6-proof-400-1", "producer-attestation.json", 4096),
            ("agent-os-ckr6-result-400-1", "result.json", 65536),
        }, (name, member, max_bytes)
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
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
        verify(Transport(result, record, **changed), record)



def test_producer_run_binding_is_exact_and_blocks_cross_run_replay(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    kwargs = dict(thread=PR, kind="pr", request_id=700,
                  request_created=REQUEST_AT, request_body=REQUEST_BODY,
                  selector_created=SELECTOR_AT)
    assert verify_producer(
        transport, Reader([record]), **kwargs,
        expected_run_id=400, expected_run_attempt=1
    ) == 900
    for run_id, attempt in ((401, 1), (400, 2)):
        with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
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
    with pytest.raises(ProducerUnproven, match=r"^ckr6-task-evidence-stale$"):
        verify(Transport(result, record), record)


def test_synthetic_bot_record_without_matching_run_is_refused(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["conclusion"] = "failure"
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
        verify(transport, record)


class _NoProvenanceReads:
    def list_workflow_runs(self, *args):
        raise AssertionError("provenance re-read despite proven receipt")

    list_run_jobs = download_run_artifact = list_workflow_runs


def _verify_proven(record, proven, *, records=None, selector=SELECTOR_AT, **kwargs):
    return verify_producer(
        _NoProvenanceReads(), Reader(records if records is not None else [record]),
        thread=PR, kind="pr", request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=selector, proven_result_comment_id=proven, **kwargs)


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
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-changed$"):
        _verify_proven(record, proven)


def test_proven_receipt_never_bypasses_freshness_checks(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    duplicate = dict(record, id=902)
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-ambiguous$"):
        _verify_proven(record, 900, records=[record, duplicate])
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-changed$"):
        _verify_proven(record, 900, expected_result=dict(result, status="not-needed"))
    monkeypatch.setattr(module, "datetime", TwoDaysLater)
    with pytest.raises(ProducerUnproven, match=r"^ckr6-task-evidence-stale$"):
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
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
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
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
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
    with pytest.raises(ProducerUnproven, match=f"^{reason}$"):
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
                       match=r"^ckr6-producer-runs-incomplete$"):
        verify(transport, record)
    assert pages == ["1"]  # Duplicate executions cannot certify a complete page.


def _verify_at(monkeypatch, *, request_at=REQUEST_AT, selector=SELECTOR_AT,
               now=None):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    # The proof binds the request creation time; keep it consistent so only
    # the freshness bound under test can refuse.
    transport = Transport(result, record, request_created_at=request_at)
    transport.query_request_at = request_at
    transport.query_selector_at = selector
    return verify_producer(
        transport, Reader([record]), thread=PR, kind="pr",
        request_id=700, request_created=request_at,
        request_body=REQUEST_BODY, selector_created=selector, now=now)


def test_24h_request_to_selector_boundary(monkeypatch):
    # Exactly 24h admits; one second beyond is stale. Selector is also the
    # run-population upper bound, so move now with it.
    assert _verify_at(
        monkeypatch, request_at="2026-12-08T17:02:00Z",
        now=datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc)) == 900
    with pytest.raises(ProducerUnproven, match=r"^ckr6-task-evidence-stale$"):
        _verify_at(monkeypatch, request_at="2026-12-08T17:01:59Z",
                   now=datetime(2026, 12, 9, 17, 3, tzinfo=timezone.utc))


def test_24h_selector_to_now_boundary(monkeypatch):
    assert _verify_at(
        monkeypatch,
        now=datetime(2026, 12, 10, 17, 2, tzinfo=timezone.utc)) == 900
    with pytest.raises(ProducerUnproven, match=r"^ckr6-task-evidence-stale$"):
        _verify_at(monkeypatch,
                   now=datetime(2026, 12, 10, 17, 2, 1,
                                tzinfo=timezone.utc))


@pytest.mark.parametrize("request_at,selector,now", [
    ("2026-12-09T17:02:01Z", SELECTOR_AT, None),   # request after selector
    (REQUEST_AT, "2026-12-09T17:03:01Z", None),    # selector after now
])
def test_chronology_inversion_is_stale(monkeypatch, request_at, selector, now):
    with pytest.raises(ProducerUnproven, match=r"^ckr6-task-evidence-stale$"):
        _verify_at(monkeypatch, request_at=request_at, selector=selector,
                   now=now)


@pytest.mark.parametrize(("scope", "code"), [
    ({"expected_run_id": 400}, "ckr6-producer-run-scope-invalid"),
    ({"expected_run_attempt": 1}, "ckr6-producer-run-scope-invalid"),
    ({"expected_run_id": 0, "expected_run_attempt": 1},
     "ckr6-producer-run-scope-invalid"),
    ({"expected_run_id": True, "expected_run_attempt": 1},
     "ckr6-producer-run-scope-invalid"),
    ({"expected_run_id": "400", "expected_run_attempt": 1},
     "ckr6-producer-run-scope-invalid"),
    ({"expected_run_id": 400, "expected_run_attempt": False},
     "ckr6-producer-run-scope-invalid"),
    ({"expected_run_id": 400, "expected_run_attempt": 0},
     "ckr6-producer-run-scope-invalid"),
])
def test_run_scope_invalid_fields_fail_with_stable_reason(monkeypatch, scope, code):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    with pytest.raises(ProducerUnproven) as exc:
        verify_producer(
            Transport(result, record), Reader([record]),
            thread=PR, kind="pr", request_id=700,
            request_created=REQUEST_AT, request_body=REQUEST_BODY,
            selector_created=SELECTOR_AT, **scope
        )
    assert str(exc.value) == code


def test_result_body_nonstring_is_ignored_before_parsing(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    malformed = dict(record, id=901, body=None)
    assert verify(
        Transport(result, record), record
    ) == 900
    assert verify_producer(
        Transport(result, record), Reader([malformed, record]),
        thread=PR, kind="pr", request_id=700,
        request_created=REQUEST_AT, request_body=REQUEST_BODY,
        selector_created=SELECTOR_AT
    ) == 900


def test_unscoped_two_distinct_valid_producer_runs_are_ambiguous(monkeypatch):
    """A second successful run cannot borrow an existing posted comment's authority."""
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class TwoProducers(Transport):
        def list_workflow_runs(self, workflow, params):
            original = super().list_workflow_runs(workflow, params)
            second = dict(self.run, id=401)
            return {"total_count": 2, "workflow_runs": [self.run, second]}

        def list_run_jobs(self, run_id, *, attempt):
            assert run_id in ("400", "401") and attempt == 1
            return [{"name": "Execute finite CKR6 request",
                     "run_attempt": 1, "status": "completed",
                     "conclusion": "success"}]

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            assert run_id in ("400", "401")
            suffix = "proof" if member == "producer-attestation.json" else "result"
            assert name == f"agent-os-ckr6-{suffix}-{run_id}-1"
            assert max_bytes == (4096 if suffix == "proof" else 65536)
            if suffix == "proof":
                return json.dumps(dict(self.proof, run_id=int(run_id))).encode()
            return self.result_bytes

    transport = TwoProducers(result, record)
    with pytest.raises(ProducerUnproven) as exc:
        verify(transport, record)
    assert str(exc.value) == "ckr6-producer-unproven"
    assert verify_producer(
        transport, Reader([record]), thread=PR, kind="pr",
        request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=SELECTOR_AT, expected_run_id=400, expected_run_attempt=1
    ) == 900


def test_exact_run_id_one_is_a_valid_positive_scope(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class FirstRun(Transport):
        def __init__(self, result, record):
            super().__init__(result, record)
            self.run["id"] = self.proof["run_id"] = 1

        def list_run_jobs(self, run_id, *, attempt):
            assert (run_id, attempt) == ("1", 1)
            return [{"name": "Execute finite CKR6 request",
                     "run_attempt": 1, "status": "completed",
                     "conclusion": "success"}]

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            assert run_id == "1"
            prefix = "proof" if member == "producer-attestation.json" else "result"
            assert name == f"agent-os-ckr6-{prefix}-1-1"
            assert max_bytes == (4096 if prefix == "proof" else 65536)
            return (json.dumps(self.proof).encode() if prefix == "proof"
                    else self.result_bytes)

    transport = FirstRun(result, record)
    assert verify_producer(
        transport, Reader([record]), thread=PR, kind="pr",
        request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=SELECTOR_AT, expected_run_id=1, expected_run_attempt=1
    ) == 900


def test_utc_now_passes_timezone_when_now_is_implicit(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module

    class StrictDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is timezone.utc
            return datetime(2026, 12, 9, 17, 3, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", StrictDatetime)
    result, record = fixture()
    assert verify(Transport(result, record), record) == 900


def test_exact_selector_now_boundary_is_fresh(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    now = datetime.fromisoformat(SELECTOR_AT.replace("Z", "+00:00"))
    assert verify_producer(
        Transport(result, record), Reader([record]),
        thread=PR, kind="pr", request_id=700,
        request_created=REQUEST_AT, request_body=REQUEST_BODY,
        selector_created=SELECTOR_AT, now=now
    ) == 900



def test_operation_and_attempt_binding_are_forwarded_to_canonical_selector(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    original = module.select_ckr6_result_comment
    calls = []

    def recording_selector(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "select_ckr6_result_comment", recording_selector)
    result, record = fixture()
    transport = Transport(result, record)
    # A failed-repair envelope is required to test the exact attempt without
    # inventing an admissible failed-repair result; inspect the forwarding call
    # while the canonical selector rejects a mismatched attempt.
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-unavailable$"):
        verify_producer(
            transport, Reader([record]), thread=PR, kind="pr",
            request_id=700, request_created=REQUEST_AT,
            request_body=REQUEST_BODY, selector_created=SELECTOR_AT,
            expected_operation="failed-repair", expected_attempt_id="attempt-boundary"
        )
    assert calls[-1]["expected_operation"] == "failed-repair"
    assert calls[-1]["expected_attempt_id"] == "attempt-boundary"


def test_false_boundary_admission_refuses_before_producer_queries(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    monkeypatch.setattr(module, "ckr6_result_admits_boundary", lambda payload: False)
    result, record = fixture()

    class NoProvenance(Transport):
        def list_workflow_runs(self, *args, **kwargs):
            raise AssertionError("blocked result must not read producer artifacts")

    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-blocked$"):
        verify(NoProvenance(result, record), record)



@pytest.mark.parametrize("failure", [
    "run-metadata", "producer-job", "missing-artifact", "proof-identity", "unexpected-error",
])
def test_unrelated_first_run_never_prevents_later_valid_proof(monkeypatch, failure):
    """One hostile run must not mask the next complete canonical producer."""
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class HostileFirst(Transport):
        def list_workflow_runs(self, workflow, params):
            super().list_workflow_runs(workflow, params)
            bad = dict(self.run, id=401)
            if failure == "run-metadata":
                bad["actor"] = {"id": 42}
            return {"total_count": 2, "workflow_runs": [bad, self.run]}

        def list_run_jobs(self, run_id, *, attempt):
            if run_id == "401":
                return [{
                    "name": "Execute finite CKR6 request",
                    "run_attempt": 1, "status": "completed",
                    "conclusion": ("failure" if failure == "producer-job" else "success"),
                }]
            return super().list_run_jobs(run_id, attempt=attempt)

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            if run_id == "401":
                if failure == "missing-artifact":
                    raise OSError("invalid artifact for unrelated run")
                if failure == "unexpected-error":
                    raise RuntimeError("invalid response for unrelated run")
                if member == "producer-attestation.json":
                    return json.dumps(dict(self.proof, run_id=401,
                        request_sha256="f" * 64)).encode()
                return self.result_bytes
            return super().download_run_artifact(
                run_id, name=name, member=member, max_bytes=max_bytes
            )

    assert verify(HostileFirst(result, record), record) == 900


def test_unrelated_invalid_result_record_does_not_hide_canonical_result(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    malformed = dict(record, id=999, body="not a CKR6 result")
    assert verify_producer(
        Transport(result, record), Reader([malformed, record]),
        thread=PR, kind="pr", request_id=700,
        request_created=REQUEST_AT, request_body=REQUEST_BODY,
        selector_created=SELECTOR_AT,
    ) == 900


def test_request_selector_and_now_can_be_the_same_instant(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    same_time = SELECTOR_AT
    equal_record = dict(record, created_at=same_time, updated_at=same_time)
    transport = Transport(result, equal_record, request_created_at=same_time)
    transport.query_request_at = same_time
    transport.query_selector_at = same_time
    transport.run["created_at"] = same_time
    instant = datetime.fromisoformat(same_time.replace("Z", "+00:00"))
    assert verify_producer(
        transport, Reader([equal_record]), thread=PR, kind="pr",
        request_id=700, request_created=same_time,
        request_body=REQUEST_BODY, selector_created=same_time, now=instant,
    ) == 900


def test_run_scoped_cache_refusal_code_is_exact():
    """The cache cannot convey immutable workflow-attempt authority."""
    result, record = fixture()
    with pytest.raises(ProducerUnproven) as exc:
        _verify_proven(
            record, 900, expected_run_id=400, expected_run_attempt=1
        )
    assert str(exc.value) == "ckr6-producer-run-scoped-cache-unproven"


def test_nonmapping_earlier_comment_does_not_shadow_verified_result(monkeypatch):
    """A malformed unrelated item cannot suppress a valid later comment."""
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    assert verify_producer(
        Transport(result, record), Reader([None, record]),
        thread=PR, kind="pr", request_id=700,
        request_created=REQUEST_AT, request_body=REQUEST_BODY,
        selector_created=SELECTOR_AT
    ) == 900


def test_unscoped_zero_run_id_never_admits_a_valid_looking_proof(monkeypatch):
    """Run ID zero is never a genuine GitHub Actions execution identity."""
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class ZeroRun(Transport):
        def __init__(self, result, record):
            super().__init__(result, record)
            self.run["id"] = 0
            self.proof["run_id"] = 0

        def list_run_jobs(self, run_id, *, attempt):
            assert (run_id, attempt) == ("0", 1)
            return [{"name": "Execute finite CKR6 request",
                     "run_attempt": 1, "status": "completed",
                     "conclusion": "success"}]

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            assert run_id == "0"
            kind = "proof" if member == "producer-attestation.json" else "result"
            assert name == f"agent-os-ckr6-{kind}-0-1"
            assert max_bytes == (4096 if kind == "proof" else 65536)
            return (json.dumps(self.proof).encode()
                    if kind == "proof" else self.result_bytes)

    with pytest.raises(ProducerUnproven) as exc:
        verify(ZeroRun(result, record), record)
    assert str(exc.value) == "ckr6-producer-unproven"


@pytest.mark.parametrize("invalid_now", [
    datetime(2026, 12, 9, 17, 3),
    "2026-12-09T17:03:00Z",
    True,
])
def test_invalid_now_has_controlled_refusal_before_reading(invalid_now):
    class NoComments:
        def read_issue_comments(self, *args):
            raise AssertionError("invalid clock must fail before comment access")

    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-time-invalid$"):
        verify_producer(
            _NoProvenanceReads(), NoComments(), thread=PR, kind="pr",
            request_id=700, request_created=REQUEST_AT,
            request_body=REQUEST_BODY, selector_created=SELECTOR_AT,
            now=invalid_now,
        )


def test_producer_verifier_exposes_no_unverified_parent_issue_argument():
    assert "expected_issue" not in inspect.signature(verify_producer).parameters

def test_single_pass_comment_iterator_uses_one_snapshot(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class SinglePass(Reader):
        def read_issue_comments(self, repository, number):
            return iter(super().read_issue_comments(repository, number))

    assert verify_producer(
        Transport(result, record), SinglePass([record]), thread=PR, kind="pr",
        request_id=700, request_created=REQUEST_AT,
        request_body=REQUEST_BODY, selector_created=SELECTOR_AT,
    ) == 900


def test_pre_request_workflow_never_reads_job_or_artifacts(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.run["created_at"] = "2026-12-09T16:59:59Z"
    transport.list_run_jobs = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("pre-request run must be filtered before job reads")
    )
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
        verify(transport, record)


def test_invalid_unrelated_run_time_cannot_hide_valid_producer(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()

    class InvalidFirst(Transport):
        def list_workflow_runs(self, workflow, params):
            super().list_workflow_runs(workflow, params)
            return {"total_count": 2, "workflow_runs": [
                dict(self.run, id=401, created_at="invalid"), self.run,
            ]}

        def list_run_jobs(self, run_id, *, attempt):
            assert run_id == "400", "irrelevant run must not reach the job API"
            return super().list_run_jobs(run_id, attempt=attempt)

    assert verify(InvalidFirst(result, record), record) == 900


def test_string_proof_artifact_is_never_a_valid_transport_bytes_read(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    original = transport.download_run_artifact

    def bad_proof(run_id, *, name, member, max_bytes):
        value = original(run_id, name=name, member=member, max_bytes=max_bytes)
        return value.decode() if member == "producer-attestation.json" else value

    transport.download_run_artifact = bad_proof
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
        verify(transport, record)


def test_boolean_producer_job_attempt_cannot_equal_integer_one(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = Transport(result, record)
    transport.list_run_jobs = lambda *args, **kwargs: [{
        "name": "Execute finite CKR6 request", "run_attempt": True,
        "status": "completed", "conclusion": "success",
    }]
    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-unproven$"):
        verify(transport, record)


def _verify_with(monkeypatch, transport_type=None, *, population=None, **changes):
    """Run the real verifier with one changed input; return (outcome, transport)."""
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    result, record = fixture()
    transport = (transport_type or Transport)(result, record)
    reader = Reader([record] if population is None else population(record))
    kwargs = dict(thread=PR, kind="pr", request_id=700, request_created=REQUEST_AT,
                  request_body=REQUEST_BODY, selector_created=SELECTOR_AT)
    kwargs.update(changes)
    try:
        return verify_producer(transport, reader, **kwargs), transport
    except ProducerUnproven as exc:
        return str(exc), transport


@pytest.mark.parametrize("change", [
    {"thread": 0}, {"thread": True}, {"thread": str(PR)}, {"kind": "commit"},
    {"request_id": 0}, {"request_id": True}, {"request_id": "700"}, {"request_body": b"{}"},
])
def test_each_malformed_request_field_refuses_before_any_read(monkeypatch, change):
    def unread(record):
        raise AssertionError("malformed request must not read comments")

    class Unread:
        read_issue_comments = staticmethod(lambda *args: unread(None))

    with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-request-invalid$"):
        verify_producer(_NoProvenanceReads(), Unread(), **{
            **dict(thread=PR, kind="pr", request_id=700, request_created=REQUEST_AT,
                   request_body=REQUEST_BODY, selector_created=SELECTOR_AT), **change})


def test_issue_threads_and_thread_number_one_reach_the_comment_read(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "datetime", FrozenDatetime)
    seen = []

    class Empty:
        def read_issue_comments(self, repository, number):
            seen.append(number)
            return []

    for kind in ("issue", "pr"):
        with pytest.raises(ProducerUnproven, match=r"^ckr6-producer-result-unavailable$"):
            verify_producer(_NoProvenanceReads(), Empty(), thread=1, kind=kind, request_id=700,
                            request_created=REQUEST_AT, request_body=REQUEST_BODY,
                            selector_created=SELECTOR_AT)
    assert seen == [1, 1]


def test_naive_now_is_refused(monkeypatch):
    outcome, _ = _verify_with(monkeypatch, now=datetime(2026, 12, 9, 17, 3))
    assert outcome == "ckr6-producer-time-invalid"


def test_comment_population_bound_is_exact_and_lazy(monkeypatch):
    from agent_os_execution_service import ckr6_producer_verification as module
    monkeypatch.setattr(module, "MAX_PRODUCER_COMMENTS", 3)
    noise = {"body": "unrelated"}
    outcome, _ = _verify_with(monkeypatch, population=lambda record: [record, noise, noise])
    assert outcome == 900
    consumed = []

    def endless(record):
        yield record
        while True:
            consumed.append(1)
            assert len(consumed) <= 3, "the reader population must be bounded"
            yield noise

    outcome, _ = _verify_with(monkeypatch, population=endless)
    assert (outcome, len(consumed)) == ("ckr6-producer-comments-incomplete", 3)


@pytest.mark.parametrize("error", [TypeError, ValueError, RuntimeError, OSError])
def test_unreadable_comments_have_a_stable_refusal(monkeypatch, error):
    def broken(record):
        raise error("private detail")
        yield record

    assert _verify_with(monkeypatch, population=broken)[0] == "ckr6-producer-comments-unavailable"


def _paged(pages, *, with_valid_run=True):
    """Transport serving fixed (total, rows) pages; other rows are foreign runs."""
    class Paged(Transport):
        def list_workflow_runs(self, workflow, params):
            self.pages = [*getattr(self, "pages", []), params["page"]]
            total, size = pages[int(params["page"]) - 1]
            start = int(params["page"]) * 1000
            rows = [{"id": start + n, "run_attempt": 1} for n in range(size)]
            if with_valid_run and params["page"] == str(len(pages)) and rows:
                rows[-1] = self.run
            return {"total_count": total, "workflow_runs": rows}
    return Paged


@pytest.mark.parametrize(("pages", "outcome"), [
    ([(1, 1)], 900),
    ([(100, 100)], 900),
    ([(150, 100), (150, 50)], 900),
    ([(200, 100), (200, 100)], 900),
    ([(201, 100)], "ckr6-producer-runs-incomplete"),
    ([(101, 101)], "ckr6-producer-runs-incomplete"),
    ([(-1, 0)], "ckr6-producer-runs-incomplete"),
    ([(2, 1)], "ckr6-producer-runs-incomplete"),
    ([(150, 100), (151, 51)], "ckr6-producer-runs-incomplete"),
    ([(150, 100), (150, 49)], "ckr6-producer-runs-incomplete"),
    ([(150, 100), (150, 100)], "ckr6-producer-runs-incomplete"),
    ([(0, 0)], "ckr6-producer-unproven"),
])
def test_run_population_must_be_complete_and_bounded(monkeypatch, pages, outcome):
    actual, transport = _verify_with(monkeypatch, _paged(pages))
    assert actual == outcome
    assert transport.pages == [str(n + 1) for n in range(len(pages))]


@pytest.mark.parametrize("identity", [
    {"id": [401]}, {"id": "401"}, {"run_attempt": None}, {"run_attempt": [1]},
])
def test_malformed_run_identities_are_ignored_not_counted_as_duplicates(monkeypatch, identity):
    class Malformed(Transport):
        def list_workflow_runs(self, workflow, params):
            bad = {"id": 401, "run_attempt": 1, **identity}
            return {"total_count": 3, "workflow_runs": [bad, dict(bad), self.run]}

    assert _verify_with(monkeypatch, Malformed)[0] == 900


def test_a_malformed_run_does_not_end_duplicate_detection(monkeypatch):
    class DuplicateAfterMalformed(Transport):
        def list_workflow_runs(self, workflow, params):
            return {"total_count": 3, "workflow_runs": [{"id": None}, self.run, self.run]}

    assert _verify_with(monkeypatch, DuplicateAfterMalformed)[0] == "ckr6-producer-runs-incomplete"


def _hostile_first(**behaviour):
    """An otherwise canonical run 401 precedes the valid run 400."""
    class HostileFirst(Transport):
        def list_workflow_runs(self, workflow, params):
            bad = dict(self.run, id=401, **behaviour.get("run", {}))
            return {"total_count": 2, "workflow_runs": [bad, self.run]}

        def list_run_jobs(self, run_id, *, attempt):
            return super().list_run_jobs("400", attempt=attempt)

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            if run_id == "400":
                return super().download_run_artifact(run_id, name=name, member=member, max_bytes=max_bytes)
            if member == "producer-attestation.json":
                return behaviour.get("proof", b"{}")
            return behaviour.get("result", b"{}")
    return HostileFirst


@pytest.mark.parametrize("behaviour", [
    {"run": {"created_at": "yesterday"}},
    {"run": {"created_at": "2026-12-09T16:59:59Z"}},
    {"run": {"created_at": "2026-12-09T17:02:01Z"}},
    {"proof": b" " * 4097},
    {"proof": "{}"},
    {"result": b" " * 65537},
    {"result": "{}"},
])
def test_malformed_first_run_evidence_never_hides_the_valid_run(monkeypatch, behaviour):
    assert _verify_with(monkeypatch, _hostile_first(**behaviour))[0] == 900


@pytest.mark.parametrize(("member", "size", "accepted"), [
    ("proof", 4096, True), ("proof", 4097, False),
    ("result", 65536, True), ("result", 65537, False),
])
def test_artifact_size_bounds_are_exact(monkeypatch, member, size, accepted):
    class Padded(Transport):
        def __init__(self, result, record):
            super().__init__(result, record)
            if member == "result":
                self.result_bytes = self.result_bytes.ljust(size)
                self.proof["result_sha256"] = hashlib.sha256(self.result_bytes).hexdigest()

        def download_run_artifact(self, run_id, **kwargs):
            data = super().download_run_artifact(run_id, **kwargs)
            is_proof = kwargs["member"] == "producer-attestation.json"
            return data.ljust(size) if member == "proof" and is_proof else data

    outcome, _ = _verify_with(monkeypatch, Padded)
    assert outcome == (900 if accepted else "ckr6-producer-unproven")


def test_non_bytes_result_artifact_is_refused(monkeypatch):
    class TextResult(Transport):
        def download_run_artifact(self, run_id, **kwargs):
            data = super().download_run_artifact(run_id, **kwargs)
            return data.decode() if kwargs["member"] == "result.json" else data

    assert _verify_with(monkeypatch, TextResult)[0] == "ckr6-producer-unproven"


def test_second_matching_run_stops_further_evidence_reads(monkeypatch):
    class ThreeProducers(Transport):
        reads = ()

        def list_workflow_runs(self, workflow, params):
            return {"total_count": 3,
                    "workflow_runs": [dict(self.run, id=n) for n in (400, 401, 402)]}

        def list_run_jobs(self, run_id, *, attempt):
            self.reads += (run_id,)
            return super().list_run_jobs("400", attempt=attempt)

        def download_run_artifact(self, run_id, *, name, member, max_bytes):
            if member == "producer-attestation.json":
                return json.dumps(dict(self.proof, run_id=int(run_id))).encode()
            return self.result_bytes

    outcome, transport = _verify_with(monkeypatch, ThreeProducers)
    assert (outcome, transport.reads) == ("ckr6-producer-unproven", ("400", "401"))
