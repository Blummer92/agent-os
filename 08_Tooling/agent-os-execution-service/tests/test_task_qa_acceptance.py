"""No-network task-bound independent release QA security controls."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import hmac
import json

import pytest

from agent_os_execution_service.ckr6_production.task_qa_acceptance import (
    SCHEMA, TaskQAAcceptanceReader,
)

REPO = "Blummer92/agent-os"
KEY = b"independent-protected-service-only" * 2
SHA = "a" * 40
CRITERIA = "Acceptance criterion one\nAcceptance criterion two\n"
DIGEST = hashlib.sha256(CRITERIA.encode()).hexdigest()


def fixture(verdict="pass"):
    payload = dict(
        schema_version=SCHEMA, assignment_id="assignment-1", repository=REPO,
        issue_number=4254, pr_number=4305, head_sha=SHA, criteria_sha256=DIGEST,
        verdict=verdict, qa_workflow_id=15, qa_run_id=91, qa_run_attempt=2,
        qa_job_id=301,
    )
    def seal():
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode()
        return dict(payload=deepcopy(payload), mac=hmac.new(
            KEY, b"agent-os-task-qa-acceptance-v1\\x00" + encoded, hashlib.sha256
        ).hexdigest())
    state = dict(
        record=seal(),
        grant=dict(assignment_id="assignment-1", repository=REPO, issue_number=4254,
                   pr_number=4305, head_sha=SHA, criteria_sha256=DIGEST),
        pr=dict(number=4305, state="open", head_sha=SHA, linked_issue=4254,
                repository=REPO),
        issue=dict(number=4254, body=CRITERIA, repository=REPO),
        run=dict(id=91, workflow_id=15, run_attempt=2, head_sha=SHA,
                 status="completed", conclusion="success",
                 repository=dict(full_name=REPO), head_repository=dict(full_name=REPO)),
        job=dict(id=301, run_id=91, head_sha=SHA, name="Independent QA",
                 status="completed", conclusion="success"),
    )
    reader = TaskQAAcceptanceReader(
        repository=REPO, qa_key=KEY, workflow_id=15, job_name="Independent QA",
        read_record=lambda _: deepcopy(state["record"]),
        read_authorized_task=lambda _: deepcopy(state["grant"]),
        read_live_pr=lambda _: deepcopy(state["pr"]),
        read_live_issue=lambda _: deepcopy(state["issue"]),
        read_run=lambda _: deepcopy(state["run"]),
        read_job=lambda _: deepcopy(state["job"]),
    )
    return reader, state, payload, seal


@pytest.mark.parametrize("verdict", ["pass", "fail", "incomplete"])
def test_verdicts_are_distinct_and_never_promoted(verdict):
    reader, _, _, _ = fixture(verdict)
    assert reader("assignment-1") == verdict


@pytest.mark.parametrize("part,field,value", [
    ("issue", "body", "changed acceptance criteria"),
    ("issue", "repository", "forged/repo"),
    ("pr", "head_sha", "b" * 40),
    ("pr", "linked_issue", 999),
    ("grant", "head_sha", "b" * 40),
    ("grant", "criteria_sha256", "0" * 64),
    ("run", "run_attempt", 1),
    ("run", "conclusion", "failure"),
    ("job", "name", "Coding Worker"),
    ("job", "head_sha", "b" * 40),
    ("job", "conclusion", "failure"),
])
def test_live_or_original_proof_mismatch_is_refused(part, field, value):
    reader, state, _, _ = fixture()
    state[part][field] = value
    assert reader("assignment-1") is None


@pytest.mark.parametrize("field,value", [
    ("assignment_id", "forged"),
    ("repository", "forged/repo"),
    ("head_sha", "b" * 40),
    ("criteria_sha256", "f" * 64),
    ("verdict", "success"),
    ("qa_workflow_id", 900),
    ("qa_run_id", 900),
    ("qa_run_attempt", 1),
    ("qa_job_id", 900),
])
def test_signed_wrong_context_is_refused(field, value):
    reader, state, payload, seal = fixture()
    payload[field] = value
    state["record"] = seal()
    assert reader("assignment-1") is None


def test_tampered_signature_rejected():
    reader, state, _, _ = fixture()
    state["record"]["mac"] = "f" * 64
    assert reader("assignment-1") is None


def test_changed_criteria_during_final_readback_is_rejected():
    reader, state, _, _ = fixture()
    counter = [0]
    def changing(_):
        counter[0] += 1
        changed = deepcopy(state["issue"])
        if counter[0] > 1:
            changed["body"] += "later criteria"
        return changed
    reader._issue = changing
    assert reader("assignment-1") is None


def test_missing_protected_ports_refused():
    with pytest.raises(ValueError, match="task-qa-protected-ports-unconfigured"):
        TaskQAAcceptanceReader(
            repository=REPO, qa_key=b"short", workflow_id=15,
            job_name="Independent QA", read_record=lambda _: None,
            read_authorized_task=lambda _: None, read_live_pr=lambda _: None,
            read_live_issue=lambda _: None, read_run=lambda _: None,
            read_job=lambda _: None,
        )
