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

    def list_run_jobs(self, run_id):
        return [{"name": "Execute finite CKR6 request",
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
