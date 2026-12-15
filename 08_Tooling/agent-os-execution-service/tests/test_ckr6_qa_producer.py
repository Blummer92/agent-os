"""Independent QA producer: protected record store, attestation and CLI (offline)."""
from __future__ import annotations

from copy import deepcopy
import json
import os

import pytest

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production.protected_state import ProtectedStateBlocked
from agent_os_execution_service.ckr6_production.qa_producer import (
    ASSESSMENT_ARTIFACT_MEMBER, ASSESSMENT_ARTIFACT_NAME, ProtectedQARecordStore,
    attest_independent_qa, parse_assessment_artifact, qa_event_id, qa_outcome_reader,
)

REPO = "Blummer92/agent-os"
SHA = "a" * 40
KEY = b"Q" * 32
TASK = "task-4294"
PR = 4294
ISSUE = 4267
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{SHA}"
WORKFLOW, JOB_NAME, RUN, ATTEMPT, JOB = 123, "Independent QA", 456, 1, 789


@pytest.fixture
def store(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    value = ProtectedQARecordStore(state / "qa_records.db")
    value.bootstrap()
    return value


def world(verdict="pass"):
    candidate = {"evidence_refs": [REF], "reusable_rule_proven": False}
    return {
        "head": SHA,
        "run": {"id": RUN, "workflow_id": WORKFLOW, "run_attempt": ATTEMPT, "head_sha": SHA,
                "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO},
                "status": "completed", "conclusion": "success"},
        "job": {"id": JOB, "run_id": RUN, "head_sha": SHA, "name": JOB_NAME,
                "status": "completed", "conclusion": "success"},
        "authorized": {"assignment_id": TASK, "repository": REPO, "issue_number": ISSUE,
                       "pr_number": PR, "head_sha": SHA},
        "linked_issue": ISSUE,
        "assessment": {"assignment_id": TASK, "repository": REPO, "issue_number": ISSUE,
                       "pr_number": PR, "head_sha": SHA, "qa_run_id": RUN, "qa_job_id": JOB,
                       "finding_candidate": candidate, "qualified": True, "verdict": verdict},
    }


def ports(state):
    return dict(
        read_run=lambda _: deepcopy(state["run"]),
        read_job=lambda _: deepcopy(state["job"]),
        read_current_head=lambda _: state["head"],
        read_authorized_task=lambda _: deepcopy(state["authorized"]),
        read_live_linked_issue=lambda _: state["linked_issue"],
    )


def attest(store, state, **overrides):
    args = dict(store=store, task_id=TASK, repository=REPO, pr_number=PR, head_sha=SHA,
                qa_run_id=RUN, qa_run_attempt=ATTEMPT, qa_job_id=JOB,
                trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
                read_assessment=lambda _: deepcopy(state["assessment"]),
                signing_key=KEY, **ports(state))
    args.update(overrides)
    return attest_independent_qa(**args)


def reader(store, state):
    return qa_outcome_reader(store, qa_key=KEY, trusted_workflow_id=WORKFLOW,
                             trusted_job_name=JOB_NAME, expected_repository=REPO, **ports(state))


# --------------------------------------------------------------- store

def test_bootstrap_never_adopts_an_existing_file(store):
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-store-unavailable"):
        store.bootstrap()


def test_store_refuses_a_world_readable_file(store):
    os.chmod(store._file, 0o644)
    with pytest.raises(ProtectedStateBlocked):
        store.get(TASK)


def test_store_refuses_a_missing_store(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    with pytest.raises(ProtectedStateBlocked):
        ProtectedQARecordStore(state / "qa_records.db").get(TASK)


@pytest.mark.parametrize("record", [
    {}, {"payload": {}, "mac": "0" * 64}, {"payload": {"assignment_id": TASK}, "mac": "x"},
    {"payload": {"assignment_id": "bad id"}, "mac": "0" * 64},
    {"payload": {"assignment_id": TASK}, "mac": "0" * 64, "extra": 1},
])
def test_store_refuses_malformed_records(store, record):
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-invalid"):
        store.put(record)


def test_unknown_assignment_reads_as_none(store):
    assert store.get(TASK) is None
    assert store.get("bad id") is None


# --------------------------------------------------------- attestation

@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_pass_and_fail_both_sign_store_and_read_back(store, verdict):
    state = world(verdict)
    result = attest(store, state)
    assert result.state == "qa-attested"
    assert result.verdict == verdict
    assert result.qa_evidence_id == f"qa-run:{RUN}.{ATTEMPT}:{JOB}"
    outcome = reader(store, state)(TASK)
    assert outcome is not None
    assert outcome.qa_verdict == verdict
    assert outcome.head_sha == SHA
    assert store.get(TASK)["payload"]["event_id"] == qa_event_id(RUN, ATTEMPT, JOB)


def test_reattesting_the_same_run_is_idempotent(store):
    state = world()
    attest(store, state)
    assert attest(store, state).state == "qa-already-attested"


def test_a_conflicting_verdict_never_replaces_the_stored_record(store):
    state = world("pass")
    attest(store, state)
    state["assessment"]["verdict"] = "fail"
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-conflict"):
        attest(store, state)
    assert reader(store, state)(TASK).qa_verdict == "pass"


def test_a_later_run_for_the_same_assignment_is_refused(store):
    state = world()
    attest(store, state)
    later = world()
    later["run"]["run_attempt"] = 2
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-conflict"):
        attest(store, later, qa_run_attempt=2)


def test_issue_comes_from_the_authorized_task_not_the_assessment(store):
    state = world()
    state["assessment"]["issue_number"] = 9999
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        attest(store, state)
    assert store.get(TASK) is None


@pytest.mark.parametrize("mutate", [
    lambda s: s["run"].update(conclusion="failure"),
    lambda s: s["run"].update(workflow_id=999),
    lambda s: s["job"].update(name="Implementation Worker"),
    lambda s: s["job"].update(status="in_progress"),
    lambda s: s["assessment"].update(qualified=False),
    lambda s: s["assessment"].update(verdict="qualified"),
    lambda s: s["assessment"].update(head_sha="b" * 40),
    lambda s: s.update(linked_issue=1),
    lambda s: s["authorized"].update(head_sha="b" * 40),
    lambda s: s.update(head="b" * 40),
])
def test_unverified_evidence_is_never_signed_or_stored(store, mutate):
    state = world()
    mutate(state)
    with pytest.raises(ValueError):
        attest(store, state)
    assert store.get(TASK) is None


def test_missing_authorized_task_or_candidate_is_refused(store):
    state = world()
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        attest(store, state, read_authorized_task=lambda _: None)
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        attest(store, state, read_assessment=lambda _: {"finding_candidate": None})
    assert store.get(TASK) is None


def test_assessment_changed_between_reads_is_refused(store):
    state = world()
    reads = []

    def changing(_):
        reads.append(1)
        value = deepcopy(state["assessment"])
        if len(reads) > 2:
            value["verdict"] = "fail"
        return value

    with pytest.raises(ValueError, match="independent-qa-producer-evidence-changed"):
        attest(store, state, read_assessment=changing)
    assert store.get(TASK) is None


def test_record_signed_with_another_key_does_not_verify(store):
    state = world()
    attest(store, state, signing_key=b"R" * 32)
    assert reader(store, state)(TASK) is None


def test_tampered_stored_record_is_refused(store):
    state = world()
    attest(store, state)
    import sqlite3
    con = sqlite3.connect(store._file)
    row = con.execute("SELECT record FROM qa_records").fetchone()[0]
    con.execute("UPDATE qa_records SET record = ?", (row.replace('"pass"', '"fail"'),))
    con.commit()
    con.close()
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-invalid"):
        store.get(TASK)


# ------------------------------------------------------------ artifact

def test_assessment_artifact_parses_strict_json():
    data = json.dumps(world()["assessment"]).encode()
    assert parse_assessment_artifact(data) == world()["assessment"]


@pytest.mark.parametrize("data", [
    b"", b"[]", b"not json", b'{"verdict": "pass", "verdict": "fail"}',
    b'{"x": NaN}', b'{"x": Infinity}', b"\xff\xfe", b"{" + b" " * (33 * 1024) + b"}", "text",
])
def test_assessment_artifact_refuses_ambiguous_or_oversized_input(data):
    with pytest.raises(ValueError, match="independent-qa-assessment-invalid"):
        parse_assessment_artifact(data)


# ----------------------------------------------------------------- CLI

def _env(tmp_path, *, qa_key=b"Q" * 32, workflow="123", job=JOB_NAME):
    state = tmp_path / "state"
    state.mkdir(mode=0o700, exist_ok=True)
    env = {"AGENT_OS_CKR6_AUTONOMY": "enabled", "AGENT_OS_CKR6_STATE_DIR": str(state),
           "AGENT_OS_QA_WORKFLOW_ID": workflow, "AGENT_OS_QA_JOB_NAME": job,
           "GITHUB_TOKEN": "read"}
    for name, value in (("AGENT_OS_CKR6_APPROVAL_KEY_FILE", b"A" * 32),
                        ("AGENT_OS_CKR6_RECEIPT_KEY_FILE", b"R" * 32),
                        ("AGENT_OS_QA_SIGNING_KEY_FILE", qa_key)):
        path = tmp_path / name.lower()
        path.write_bytes(value)
        path.chmod(0o600)
        env[name] = str(path)
    return env


class _Approval:
    task_id, repository, issue_number, pr_number = TASK, REPO, ISSUE, PR


class _Proof:
    head_sha = SHA


class _Service:
    def __init__(self):
        self.verified = []

    def assignment(self, repository, pr):
        assert (repository, pr) == (REPO, PR)
        return _Approval()

    def verify_coding_head(self, pr, head):
        self.verified.append((pr, head))
        return _Proof(), _Approval()


class _Transport:
    def __init__(self, state):
        self.state = state
        self.artifacts = []

    def read_workflow_run(self, run_id):
        assert run_id == str(RUN)
        return deepcopy(self.state["run"])

    def list_run_jobs(self, run_id):
        assert run_id == str(RUN)
        return [deepcopy(self.state["job"])]

    def read_pull(self, number):
        assert number == PR
        return {"head": {"sha": self.state["head"]}, "body": f"Part of #{ISSUE}"}

    def download_run_artifact(self, run_id, *, name, member, max_bytes):
        self.artifacts.append((run_id, name, member))
        return json.dumps(self.state["assessment"]).encode()


def _run(env, *extra):
    return cli.main(["qa-attest", "--pr", str(PR), "--head", SHA, "--run-id", str(RUN),
                     "--run-attempt", str(ATTEMPT), "--job-id", str(JOB), *extra], env=env)


@pytest.fixture
def wired(monkeypatch, tmp_path):
    state = world()
    service, transport = _Service(), _Transport(state)
    seen = {}

    def build(env, **kwargs):
        seen.update(kwargs)
        return service

    monkeypatch.setattr(cli, "build_service", build)
    monkeypatch.setattr(cli, "_read_transport", lambda env: transport)
    env = _env(tmp_path)
    assert cli.main(["qa-bootstrap"], env=env) == 0
    return env, state, service, transport, seen


def _last(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_cli_attests_from_the_pinned_run_artifact_without_status_credential(wired, capsys):
    env, state, service, transport, seen = wired
    assert _run(env) == 0
    out = _last(capsys)
    assert out["state"] == "qa-attested" and out["verdict"] == "pass"
    assert out["execution_authorized"] is False and out["merge_authorized"] is False
    assert seen == {"with_status_writer": False, "verify_status_writer": True}
    assert (PR, SHA) in service.verified
    assert transport.artifacts[0] == (str(RUN), ASSESSMENT_ARTIFACT_NAME, ASSESSMENT_ARTIFACT_MEMBER)
    stored = ProtectedQARecordStore(os.path.join(env["AGENT_OS_CKR6_STATE_DIR"], "qa_records.db"))
    assert stored.get(TASK)["payload"]["verdict"] == "pass"
    assert _run(env) == 0
    assert _last(capsys)["state"] == "qa-already-attested"


def test_cli_refuses_a_qa_key_shared_with_another_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "build_service", lambda env, **_: _Service())
    env = _env(tmp_path, qa_key=b"A" * 32)
    assert _run(env) == 4
    assert _last(capsys)["reason"] == "agent_os_qa_signing_key_file-shared"


@pytest.mark.parametrize("field,value,reason", [
    ("workflow", "", "agent_os_qa_workflow_id-invalid"),
    ("workflow", "012", "agent_os_qa_workflow_id-invalid"),
    ("workflow", "12a", "agent_os_qa_workflow_id-invalid"),
    ("job", "", "agent_os_qa_job_name-invalid"),
    ("job", " Independent QA", "agent_os_qa_job_name-invalid"),
])
def test_cli_requires_pinned_qa_identity(monkeypatch, tmp_path, capsys, field, value, reason):
    monkeypatch.setattr(cli, "build_service", lambda env, **_: _Service())
    env = _env(tmp_path, **{field: value})
    assert _run(env) == 4
    assert _last(capsys)["reason"] == reason


def test_cli_requires_the_qa_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "build_service", lambda env, **_: _Service())
    env = _env(tmp_path)
    os.chmod(env["AGENT_OS_QA_SIGNING_KEY_FILE"], 0o644)
    assert _run(env) == 4
    assert _last(capsys)["reason"] == "agent_os_qa_signing_key_file-untrusted"


def test_cli_kill_switch_blocks_qa_commands(tmp_path, capsys):
    env = {**_env(tmp_path), "AGENT_OS_CKR6_AUTONOMY": "disabled"}
    assert _run(env) == 3
    assert cli.main(["qa-bootstrap"], env=env) == 3


def test_cli_reports_unverified_evidence_without_storing(wired, capsys):
    env, state, *_ = wired
    state["run"]["conclusion"] = "failure"
    assert _run(env) == 1
    assert _last(capsys)["reason"] == "independent-qa-producer-evidence-unverified"
    stored = ProtectedQARecordStore(os.path.join(env["AGENT_OS_CKR6_STATE_DIR"], "qa_records.db"))
    assert stored.get(TASK) is None


def test_cli_never_takes_the_verdict_from_an_argument(wired):
    env, *_ = wired
    with pytest.raises(SystemExit):
        _run(env, "--verdict", "pass")
