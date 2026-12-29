"""Option (i) seam: dispatch provenance inside the exact-type QA reader.

``independent_qa_reader`` must return an exact ``AuthenticatedQAOutcomeReader``
(no plain-function wrapper), whose required veto-only
``read_qualified_dispatch_run`` port re-qualifies workflow-dispatch provenance
twice per read, bound to the MAC-verified payload. The port can only veto; it
cannot mint a verdict, candidate, or outcome. Synthetic fixtures only.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import qa_dispatch_provenance
from agent_os_execution_service.ckr6_production.qa_attestation import (
    AuthenticatedQAOutcomeReader, qa_outcome_schema_version,
)
from agent_os_execution_service.ckr6_production.qa_producer import (
    ProtectedQARecordStore, qa_outcome_reader,
)
from scripts.agent_os_notion_lessons_write.qa_v2_assignment_readback import (
    resolve_verified_qa_for_pr,
)

REPO = "Blummer92/agent-os"
SHA = "a" * 40
KEY = b"Q" * 32
TASK = "task-4391-seam"
PR = 4391
ISSUE = 4267
WORKFLOW, JOB_NAME, RUN, ATTEMPT, JOB = 123, "Independent QA", 456, 1, 789
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{SHA}"


def _signed():
    payload = {
        "schema_version": qa_outcome_schema_version(),
        "assignment_id": TASK, "repository": REPO, "issue_number": ISSUE,
        "pr_number": PR, "head_sha": SHA, "event_id": "independent-qa-1",
        "qa_workflow_id": WORKFLOW, "qa_run_id": RUN,
        "qa_run_attempt": ATTEMPT, "qa_job_id": JOB,
        "candidate": {"evidence_refs": [REF], "reusable_rule_proven": False},
        "verdict": "pass",
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()
    return {"payload": payload,
            "mac": hmac.new(KEY, body, hashlib.sha256).hexdigest()}


def _qualified_run(**overrides):
    run = {"id": RUN, "workflow_id": WORKFLOW, "run_attempt": ATTEMPT,
           "head_sha": SHA, "event": "workflow_dispatch",
           "status": "completed", "conclusion": "success"}
    run.update(overrides)
    return run


def _reader(*, qualified=None, signed=None, head=SHA):
    """Direct exact-type reader with honest ports; returns (reader, state)."""
    state = {"signed": _signed() if signed is None else signed, "head": head,
             "qualified_calls": []}
    run = {**_qualified_run(), "repository": {"full_name": REPO},
           "head_repository": {"full_name": REPO}}
    job = {"id": JOB, "run_id": RUN, "head_sha": SHA, "name": JOB_NAME,
           "status": "completed", "conclusion": "success"}
    authorized = {"assignment_id": TASK, "repository": REPO,
                  "issue_number": ISSUE, "pr_number": PR, "head_sha": SHA}

    def read_qualified_dispatch_run(*, run_id, pr_number, head_sha):
        state["qualified_calls"].append(
            {"run_id": run_id, "pr_number": pr_number, "head_sha": head_sha})
        if qualified is not None:
            return qualified(len(state["qualified_calls"]))
        return _qualified_run()

    reader = AuthenticatedQAOutcomeReader(
        read_signed_record=lambda _: state["signed"],
        read_run=lambda _: deepcopy(run),
        read_job=lambda _: deepcopy(job),
        read_current_head=lambda _: state["head"],
        read_authorized_task=lambda _: deepcopy(authorized),
        read_live_linked_issue=lambda _: ISSUE,
        read_qualified_dispatch_run=read_qualified_dispatch_run,
        qa_key=KEY, trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
        expected_repository=REPO,
    )
    return reader, state


def _production_reader(monkeypatch, tmp_path, *, qualified=None, head=SHA):
    """Real factory/reader via independent_qa_reader; stubs only at cli edge."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    store = ProtectedQARecordStore(state_dir / "qa_records.db")
    store.bootstrap()
    assert store.put(_signed()) is True
    seen = {"qualified": []}
    run = {**_qualified_run(), "repository": {"full_name": REPO},
           "head_repository": {"full_name": REPO}}
    job = {"id": JOB, "run_id": RUN, "head_sha": SHA, "name": JOB_NAME,
           "status": "completed", "conclusion": "success"}
    authorized = {"assignment_id": TASK, "repository": REPO,
                  "issue_number": ISSUE, "pr_number": PR, "head_sha": SHA}
    transport = SimpleNamespace(
        read_workflow_run=lambda _run: deepcopy(run),
        read_job=lambda _job: deepcopy(job),
        read_pull=lambda _pr: {"body": f"Part of #{ISSUE}",
                                "head": {"sha": head}},
    )

    def fake_qualified(transport_arg, *, run_id, workflow_id, pr_number,
                       expected_head, trusted_actors, allow_merged_pr=False):
        seen["qualified"].append({
            "transport": transport_arg, "run_id": run_id,
            "workflow_id": workflow_id, "pr_number": pr_number,
            "expected_head": expected_head, "trusted_actors": trusted_actors,
            "allow_merged_pr": allow_merged_pr})
        if qualified is not None:
            return qualified(len(seen["qualified"]))
        return _qualified_run()

    monkeypatch.setattr(cli, "_qa_identity", lambda _: (WORKFLOW, JOB_NAME))
    monkeypatch.setattr(cli, "_qa_dispatch_actors", lambda _: frozenset({"Blummer92"}))
    monkeypatch.setattr(cli, "_read_transport", lambda _: transport)
    monkeypatch.setattr(cli, "_qa_store", lambda _: store)
    monkeypatch.setattr(cli, "_qa_key", lambda _: KEY)
    monkeypatch.setattr(qa_dispatch_provenance, "qualified_dispatch_run",
                        fake_qualified)
    service = SimpleNamespace(
        active_pull_requests=lambda: (PR,),
        authorized_head=lambda _pr: deepcopy(authorized))
    return cli.independent_qa_reader(service, env={}), seen, transport


# ------------------------------------------------------------------ positive

def test_positive_provenance_checked_twice_bound_to_signed_payload():
    reader, state = _reader()
    outcome = reader(TASK)
    assert outcome is not None and outcome.qa_verdict == "pass"
    assert state["qualified_calls"] == [
        {"run_id": RUN, "pr_number": PR, "head_sha": SHA}] * 2


def test_positive_exact_type_seam_accepted_by_consumer(monkeypatch, tmp_path):
    reader, seen, transport = _production_reader(monkeypatch, tmp_path)
    assert type(reader) is AuthenticatedQAOutcomeReader
    outcome = resolve_verified_qa_for_pr(
        PR, SHA, read_assignment_for_pr=lambda _pr, _head: TASK,
        qa_reader=reader)
    assert outcome is not None
    assert outcome.assignment_id == TASK and outcome.head_sha == SHA
    assert outcome.qa_verdict == "pass"
    # Two consumer reads x two provenance checks, pinned workflow, merged ok.
    assert len(seen["qualified"]) == 4
    assert all(call["transport"] is transport
               and call["workflow_id"] == WORKFLOW
               and call["run_id"] == RUN and call["pr_number"] == PR
               and call["expected_head"] == SHA
               and call["allow_merged_pr"] is True
               for call in seen["qualified"])


def test_positive_candidate_detached_from_signed_record():
    reader, state = _reader()
    outcome = reader(TASK)
    assert outcome is not None
    state["signed"]["payload"]["candidate"]["reusable_rule_proven"] = True
    assert outcome.candidate["reusable_rule_proven"] is False


# ------------------------------------------------------------------ negative

def test_negative_provenance_port_is_required_and_callable():
    reader, _state = _reader()  # baseline construction succeeds
    assert type(reader) is AuthenticatedQAOutcomeReader
    kwargs = dict(
        read_signed_record=lambda _: None, read_run=lambda _: None,
        read_job=lambda _: None, read_current_head=lambda _: SHA,
        read_authorized_task=lambda _: None,
        read_live_linked_issue=lambda _: ISSUE,
        qa_key=KEY, trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
        expected_repository=REPO)
    with pytest.raises(TypeError):
        AuthenticatedQAOutcomeReader(**kwargs)
    with pytest.raises(ValueError, match="independent-qa-source-unconfigured"):
        AuthenticatedQAOutcomeReader(
            **kwargs, read_qualified_dispatch_run=None)


def test_negative_factory_requires_provenance_port(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    store = ProtectedQARecordStore(state_dir / "qa_records.db")
    with pytest.raises(TypeError):
        qa_outcome_reader(
            store, qa_key=KEY, trusted_workflow_id=WORKFLOW,
            trusted_job_name=JOB_NAME, expected_repository=REPO,
            read_run=lambda _: None, read_job=lambda _: None,
            read_current_head=lambda _: SHA,
            read_authorized_task=lambda _: None,
            read_live_linked_issue=lambda _: ISSUE)


@pytest.mark.parametrize("fail_on", [1, 2])
def test_negative_provenance_failure_on_either_read_vetoes(fail_on):
    def qualified(call):
        if call == fail_on:
            raise ValueError("independent-qa-workflow-definition-differs")
        return _qualified_run()

    reader, state = _reader(qualified=qualified)
    assert reader(TASK) is None
    assert len(state["qualified_calls"]) == fail_on


@pytest.mark.parametrize("result", [
    None, True, "qualified",
    _qualified_run(id=999), _qualified_run(workflow_id=999),
    _qualified_run(run_attempt=2), _qualified_run(head_sha="b" * 40),
    _qualified_run(event="pull_request_target"),
    _qualified_run(status="in_progress"),
    _qualified_run(conclusion="failure"),
])
def test_negative_unbound_provenance_result_vetoes(result):
    reader, _state = _reader(qualified=lambda _call: result)
    assert reader(TASK) is None


def test_negative_provenance_not_consulted_for_unauthenticated_record():
    signed = _signed()
    signed["mac"] = "0" * 64
    reader, state = _reader(signed=signed)
    assert reader(TASK) is None
    assert state["qualified_calls"] == []


def test_negative_stale_head_refused_before_provenance():
    reader, state = _reader(head="b" * 40)
    assert reader(TASK) is None
    assert state["qualified_calls"] == []


def test_negative_head_drift_during_second_provenance_read_refused():
    reader, state = _reader(
        qualified=lambda call: (state.__setitem__("head", "b" * 40)
                                or _qualified_run()) if call == 2
        else _qualified_run())
    assert reader(TASK) is None
    assert len(state["qualified_calls"]) == 2


def test_negative_candidate_mutation_during_provenance_refused():
    reader, state = _reader(
        qualified=lambda call: (
            state["signed"]["payload"]["candidate"]
            .__setitem__("reusable_rule_proven", True)
            or _qualified_run()) if call == 1 else _qualified_run())
    assert reader(TASK) is None


def test_negative_provenance_failure_on_consumers_second_read(
        monkeypatch, tmp_path):
    def qualified(call):
        if call == 3:  # first provenance check of consumer's second read
            raise ValueError("independent-qa-workflow-definition-differs")
        return _qualified_run()

    reader, seen, _transport = _production_reader(
        monkeypatch, tmp_path, qualified=qualified)
    assert type(reader) is AuthenticatedQAOutcomeReader
    assert resolve_verified_qa_for_pr(
        PR, SHA, read_assignment_for_pr=lambda _pr, _head: TASK,
        qa_reader=reader) is None
    assert len(seen["qualified"]) == 3


@pytest.mark.parametrize("forged", ["plain", "subclass"])
def test_negative_forged_reader_refused_before_assignment_lookup(forged):
    lookups = []

    def lookup(_pr, _head):
        lookups.append(True)
        return TASK

    if forged == "plain":
        qa_reader = lambda _task: object()  # noqa: E731 - forged plain callable
    else:
        class ForgedReader(AuthenticatedQAOutcomeReader):
            def __call__(self, task_id):
                return object()

        qa_reader = ForgedReader.__new__(ForgedReader)
    assert resolve_verified_qa_for_pr(
        PR, SHA, read_assignment_for_pr=lookup, qa_reader=qa_reader) is None
    assert lookups == []
