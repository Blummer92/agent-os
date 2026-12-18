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
        store.get(TASK, SHA)


def test_store_refuses_a_missing_store(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    with pytest.raises(ProtectedStateBlocked):
        ProtectedQARecordStore(state / "qa_records.db").get(TASK, SHA)


@pytest.mark.parametrize("record", [
    {}, {"payload": {}, "mac": "0" * 64}, {"payload": {"assignment_id": TASK}, "mac": "x"},
    {"payload": {"assignment_id": "bad id"}, "mac": "0" * 64},
    {"payload": {"assignment_id": TASK}, "mac": "0" * 64, "extra": 1},
])
def test_store_refuses_malformed_records(store, record):
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-invalid"):
        store.put(record)


def test_unknown_assignment_reads_as_none(store):
    assert store.get(TASK, SHA) is None
    assert store.get("bad id", SHA) is None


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
    assert store.get(TASK, SHA)["payload"]["event_id"] == qa_event_id(RUN, ATTEMPT, JOB)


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


def test_a_later_run_for_the_same_head_is_refused(store):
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
    assert store.get(TASK, SHA) is None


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
    assert store.get(TASK, SHA) is None


def test_missing_authorized_task_or_candidate_is_refused(store):
    state = world()
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        attest(store, state, read_authorized_task=lambda _: None)
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        attest(store, state, read_assessment=lambda _: {"finding_candidate": None})
    assert store.get(TASK, SHA) is None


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
    assert store.get(TASK, SHA) is None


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
        store.get(TASK, SHA)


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
    # This fixture qualifies the QA signer/store, not the independently
    # tested #4423 dispatch workflow-provenance verifier. Preserve exact
    # signer inputs, without pretending this fake transport is a real REST
    # source with a protected main workflow definition.
    from agent_os_execution_service.ckr6_production import qa_dispatch_provenance
    def simulated_protected_dispatch(source, *, run_id, workflow_id,
                                     pr_number, expected_head):
        assert source is transport
        assert (run_id, workflow_id, pr_number, expected_head) == (
            RUN, WORKFLOW, PR, SHA)
        return transport.read_workflow_run(str(run_id))
    monkeypatch.setattr(qa_dispatch_provenance, "qualified_dispatch_run",
                        simulated_protected_dispatch)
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
    assert stored.get(TASK, SHA)["payload"]["verdict"] == "pass"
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
    assert stored.get(TASK, SHA) is None


def test_cli_never_takes_the_verdict_from_an_argument(wired):
    env, *_ = wired
    with pytest.raises(SystemExit):
        _run(env, "--verdict", "pass")


# ------------------------------------------- trust boundary, end to end
#
# Producer -> protected store -> authenticated reader -> the shared completion
# check (``verify_task_qa_outcome``) that both completion routes already use.
# Nothing here wires the reader into production; it proves the boundary the
# wiring would rely on.

from contextlib import contextmanager
from types import SimpleNamespace

from agent_os_execution_service.ckr6_production import qa_producer as _qa_producer
from agent_os_execution_service.ckr6_production.assignment_completion import (
    verify_task_qa_outcome,
)

_META = SimpleNamespace(repository=REPO, linked_issue_numbers=(ISSUE,))


def consume(store, state, task=TASK, pr=PR, head=SHA):
    return verify_task_qa_outcome(
        _META, task_id=task, pr=pr, head=head, read_verified_qa=reader(store, state),
        read_current_pr_head=lambda _: state["head"])


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_consumer_accepts_only_the_attested_verdict(store, verdict):
    state = world(verdict)
    attest(store, state)
    reason, outcome = consume(store, state)
    assert reason is None
    assert (outcome.qa_verdict, outcome.head_sha, outcome.assignment_id) == (verdict, SHA, TASK)
    assert outcome.qa_evidence_id == f"qa-run:{RUN}.{ATTEMPT}:{JOB}"


def test_consumer_rejects_a_missing_record(store):
    assert consume(store, world()) == ("learning-qa-evidence-unavailable", None)


def test_consumer_rejects_a_record_signed_with_another_key(store):
    state = world()
    attest(store, state, signing_key=b"R" * 32)
    assert consume(store, state) == ("learning-qa-evidence-unavailable", None)


def test_consumer_rejects_a_tampered_stored_record(store):
    state = world()
    attest(store, state)
    import sqlite3
    con = sqlite3.connect(store._file)
    row = con.execute("SELECT record FROM qa_records").fetchone()[0]
    con.execute("UPDATE qa_records SET record = ?", (row.replace('"pass"', '"fail"'),))
    con.commit()
    con.close()
    assert consume(store, state) == ("learning-qa-evidence-unavailable", None)


def test_consumer_rejects_an_attestation_for_a_stale_head(store):
    state = world()
    attest(store, state)
    state["head"] = "b" * 40
    # The completion check refuses a moved PR head before it reads QA ...
    assert consume(store, state) == ("learning-qa-head-stale", None)
    # ... and the reader alone also refuses the old head's record.
    assert reader(store, state)(TASK) is None


@pytest.mark.parametrize("mutate", [
    lambda s: s["run"].update(conclusion="failure"),
    lambda s: s["run"].update(run_attempt=2),
    lambda s: s["run"].update(workflow_id=999),
    lambda s: s["job"].update(name="Implementation Worker"),
    lambda s: s["job"].update(run_id=RUN + 1),
    lambda s: s.update(linked_issue=1),
    lambda s: s["authorized"].update(pr_number=PR + 1),
    lambda s: s["authorized"].update(assignment_id="task-other"),
], ids=["run-failed", "run-reattempted", "other-workflow", "other-job",
        "job-from-other-run", "issue-relinked", "task-moved-to-other-pr",
        "task-identity-changed"])
def test_consumer_rejects_a_record_whose_provider_evidence_changed(store, mutate):
    state = world()
    attest(store, state)
    mutate(state)
    assert consume(store, state) == ("learning-qa-evidence-unavailable", None)


def test_a_record_is_never_replayed_for_another_assignment_or_pr(store):
    state = world()
    attest(store, state)
    assert consume(store, state, task="task-other")[1] is None
    assert consume(store, state, pr=PR + 1)[1] is None


@pytest.mark.parametrize("mutate", [
    lambda a: a.update(assignment_id="task-other"),
    lambda a: a.update(repository="attacker/agent-os"),
    lambda a: a.update(pr_number=PR + 1),
    lambda a: a.update(qa_run_id=RUN + 1),
    lambda a: a.update(qa_job_id=JOB + 1),
    lambda a: a.update(verdict="PASS"),
    lambda a: a.pop("qualified"),
    lambda a: a["finding_candidate"].update(evidence_refs=[]),
], ids=["other-task", "other-repository", "other-pr", "other-run", "other-job",
        "verdict-not-canonical", "qualification-missing", "head-evidence-missing"])
def test_a_compromised_assessment_artifact_is_never_signed(store, mutate):
    state = world()
    mutate(state["assessment"])
    with pytest.raises(ValueError):
        attest(store, state)
    assert store.get(TASK, SHA) is None
    assert consume(store, state) == ("learning-qa-evidence-unavailable", None)


@pytest.mark.parametrize("mutate", [
    lambda s: s["run"].update(head_repository={"full_name": "attacker/agent-os"}),
    lambda s: s["run"].update(run_attempt=2),
    lambda s: s["job"].update(run_id=RUN + 1),
    lambda s: s["job"].update(head_sha="b" * 40),
], ids=["fork-run", "other-attempt", "job-from-other-run", "job-for-other-head"])
def test_a_run_outside_the_pinned_workflow_identity_is_never_signed(store, mutate):
    state = world()
    mutate(state)
    with pytest.raises(ValueError):
        attest(store, state)
    assert store.get(TASK, SHA) is None


@contextmanager
def _crash_on_commit(original):
    """Wrap the protected connection so the first COMMIT fails mid-write."""
    calls = {"commit": 0}

    class _Proxy:
        def __init__(self, con):
            self._con = con

        def execute(self, sql, *args):
            if sql == "COMMIT" and calls["commit"] == 0:
                calls["commit"] += 1
                raise RuntimeError("simulated interruption before commit")
            return self._con.execute(sql, *args)

    @contextmanager
    def connect(file):
        with original(file) as con:
            yield _Proxy(con)

    yield connect, calls


def test_an_interrupted_write_leaves_nothing_and_a_retry_stores_once(store, monkeypatch):
    state = world()
    original = _qa_producer.ProtectedApprovalState._private_connection
    with _crash_on_commit(original) as (connect, calls):
        monkeypatch.setattr(_qa_producer.ProtectedApprovalState, "_private_connection",
                            staticmethod(connect))
        with pytest.raises(RuntimeError):
            attest(store, state)
        assert calls["commit"] == 1
        assert store.get(TASK, SHA) is None
        assert consume(store, state) == ("learning-qa-evidence-unavailable", None)
        # Retrying the same pinned run re-signs the identical record and stores it once.
        assert attest(store, state).state == "qa-attested"
    assert attest(store, state).state == "qa-already-attested"
    assert consume(store, state)[1].qa_verdict == "pass"


def test_a_crash_between_signing_and_storing_is_recovered_by_rerun(store, monkeypatch):
    state = world()
    real_put = ProtectedQARecordStore.put
    seen = []

    def failing_put(self, record):
        seen.append(record)
        raise OSError("simulated host loss after signing")

    monkeypatch.setattr(ProtectedQARecordStore, "put", failing_put)
    with pytest.raises(OSError):
        attest(store, state)
    assert store.get(TASK, SHA) is None
    monkeypatch.setattr(ProtectedQARecordStore, "put", real_put)
    assert attest(store, state).state == "qa-attested"
    # Deterministic event id: the rerun stored exactly the record the lost write held.
    assert store.get(TASK, SHA) == seen[0]



# ---------------------------------------------------------------- GCS-backed
# Shared remote-object authority with a preconditioned atomic create.
# These tests deliberately use the existing attestation/reader fixtures.
# The service and credentials are synthetic; production GCP IAM is separate.

from concurrent.futures import ThreadPoolExecutor
import multiprocessing as mp
import threading
from types import SimpleNamespace

from agent_os_execution_service.ckr6_production.qa_gcs_record_store import (
    GCSQARecordStore, _name,
)


class FakeRemoteBucket:
    name = "agent-os-qa-evidence-private"
    retention_policy_locked = True
    retention_period = 400 * 86400

    def __init__(self, records=None, lock=None):
        self.records = {} if records is None else records
        self.lock = threading.RLock() if lock is None else lock
        self.iam_configuration = SimpleNamespace(
            uniform_bucket_level_access_enabled=True,
            public_access_prevention="enforced",
        )
        self.fail_after_write = False
        self.fail_read = False

    def blob(self, name):
        return FakeRemoteBlob(self, name)


class FakeRemoteBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name = bucket, name
        self.generation = None
        self.size = None

    def reload(self, *, timeout):
        from google.api_core.exceptions import NotFound
        assert timeout == 30
        with self.bucket.lock:
            if self.bucket.fail_read:
                raise PermissionError("synthetic credential revoked")
            row = self.bucket.records.get(self.name)
            if row is None:
                raise NotFound("not found")
            self.generation, data = row
            self.size = len(data)

    def download_as_bytes(self, *, if_generation_match, timeout):
        from google.api_core.exceptions import PreconditionFailed
        assert timeout == 30
        with self.bucket.lock:
            if self.bucket.fail_read:
                raise PermissionError("synthetic credential revoked")
            row = self.bucket.records.get(self.name)
            if row is None or row[0] != if_generation_match:
                raise PreconditionFailed("changed")
            return row[1]

    def upload_from_string(self, data, *, content_type, if_generation_match,
                           checksum, timeout):
        from google.api_core.exceptions import PreconditionFailed
        assert content_type == "application/json"
        assert if_generation_match == 0
        assert checksum == "crc32c" and timeout == 30
        with self.bucket.lock:
            if self.name in self.bucket.records:
                raise PreconditionFailed("already created")
            self.bucket.records[self.name] = (1, data)
        if self.bucket.fail_after_write:
            raise ConnectionError("synthetic lost write receipt")


@pytest.fixture
def shared_qa_cloud():
    pytest.importorskip("google.api_core.exceptions")
    return FakeRemoteBucket()


def remote_store(bucket):
    return GCSQARecordStore(bucket, expected_bucket=bucket.name)


def test_remote_qa_producer_and_authenticated_reader_use_existing_protocol(shared_qa_cloud):
    first = remote_store(shared_qa_cloud)
    second = remote_store(shared_qa_cloud)
    state = world()
    assert attest(first, state).state == "qa-attested"
    assert reader(second, state)(TASK).qa_verdict == "pass"
    assert attest(second, state).state == "qa-already-attested"
    assert len(shared_qa_cloud.records) == 1


def test_remote_qa_conflicting_second_run_cannot_overwrite(shared_qa_cloud):
    first, second = remote_store(shared_qa_cloud), remote_store(shared_qa_cloud)
    attest(first, world())
    bad = world("fail")
    with pytest.raises(ProtectedStateBlocked, match="independent-qa-record-conflict"):
        attest(second, bad)
    assert reader(first, world())(TASK).qa_verdict == "pass"


def test_remote_qa_16_concurrent_creates_have_one_winner(shared_qa_cloud):
    signed = _signed_qa_fixture_record()
    def race(_):
        return remote_store(shared_qa_cloud).put(signed)
    with ThreadPoolExecutor(max_workers=16) as pool:
        accepted = list(pool.map(race, range(16)))
    assert accepted.count(True) == 1
    assert accepted.count(False) == 15
    assert len(shared_qa_cloud.records) == 1


def _signed_qa_fixture_record():
    """Reuse the existing signer via a protected fixture file, not another schema."""
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as root:
        path = Path(root)
        store = ProtectedQARecordStore(path / "qa.db")
        store.bootstrap()
        attest(store, world())
        return store.get(TASK, SHA)


def _remote_process_create(bucket, record, queue):
    try:
        queue.put(remote_store(bucket).put(record))
    except Exception as exc:
        queue.put(type(exc).__name__)


def test_remote_store_two_isolated_python_processes_share_one_atomic_identity():
    pytest.importorskip("google.api_core.exceptions")
    context = mp.get_context("spawn")
    signed = _signed_qa_fixture_record()
    with context.Manager() as manager:
        bucket = FakeRemoteBucket(manager.dict(), manager.RLock())
        queue = context.Queue()
        workers = [context.Process(target=_remote_process_create,
                                   args=(bucket, signed, queue)) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)
        assert all(worker.exitcode == 0 for worker in workers)
        assert sorted([queue.get(timeout=3) for _ in workers]) == [False, True]
        assert remote_store(bucket).get(TASK, SHA) == signed


def test_remote_store_lost_success_receipt_fails_closed_then_resolves_identical(
    shared_qa_cloud,
):
    signed = _signed_qa_fixture_record()
    shared_qa_cloud.fail_after_write = True
    with pytest.raises(ProtectedStateBlocked, match="write-uncertain"):
        remote_store(shared_qa_cloud).put(signed)
    shared_qa_cloud.fail_after_write = False
    assert remote_store(shared_qa_cloud).put(signed) is False
    assert remote_store(shared_qa_cloud).get(TASK, SHA) == signed


def test_remote_store_lost_read_permission_never_counts_as_missing(
    shared_qa_cloud,
):
    attest(remote_store(shared_qa_cloud), world())
    shared_qa_cloud.fail_read = True
    with pytest.raises(ProtectedStateBlocked, match="read-unavailable"):
        remote_store(shared_qa_cloud).get(TASK, SHA)


@pytest.mark.parametrize("change", [
    lambda bucket: setattr(bucket.iam_configuration,
                           "uniform_bucket_level_access_enabled", False),
    lambda bucket: setattr(bucket.iam_configuration,
                           "public_access_prevention", "inherited"),
    lambda bucket: setattr(bucket, "retention_policy_locked", False),
    lambda bucket: setattr(bucket, "retention_period", 12),
])
def test_remote_store_refuses_unprotected_bucket(shared_qa_cloud, change):
    change(shared_qa_cloud)
    with pytest.raises(ProtectedStateBlocked, match="policy-untrusted"):
        remote_store(shared_qa_cloud).bootstrap()


def test_remote_store_tampered_bytes_fail_authenticated_qa_reader(shared_qa_cloud):
    signed = _signed_qa_fixture_record()
    remote_store(shared_qa_cloud).put(signed)
    key = _name(TASK, SHA)
    generation, data = shared_qa_cloud.records[key]
    tampered = data.replace(b'"pass"', b'"fail"')
    assert tampered != data
    shared_qa_cloud.records[key] = (generation, tampered)
    # The storage layer checks canonical bytes and identity, not the secret
    # QA MAC: the EXISTING authenticated reader must reject a changed verdict.
    assert remote_store(shared_qa_cloud).get(TASK, SHA)["payload"]["verdict"] == "fail"
    assert reader(remote_store(shared_qa_cloud), world())(TASK) is None


def test_remote_store_rejects_forged_mac_at_authenticated_reader(shared_qa_cloud):
    state = world()
    attest(remote_store(shared_qa_cloud), state, signing_key=b"Z" * 32)
    assert reader(remote_store(shared_qa_cloud), state)(TASK) is None


def test_remote_store_current_head_and_grant_rechecked_by_existing_reader(shared_qa_cloud):
    state = world()
    attest(remote_store(shared_qa_cloud), state)
    state["head"] = "b" * 40
    assert reader(remote_store(shared_qa_cloud), state)(TASK) is None
    state["head"] = SHA
    state["authorized"]["issue_number"] = ISSUE + 1
    assert reader(remote_store(shared_qa_cloud), state)(TASK) is None


def test_remote_store_default_off_and_explicit_host_gate(monkeypatch, tmp_path):
    env = _env(tmp_path)
    assert type(cli._qa_store(env)) is ProtectedQARecordStore
    disabled = {**env, "AGENT_OS_QA_STORAGE_BACKEND": "gcs",
                "AGENT_OS_QA_GCS_BUCKET": FakeRemoteBucket.name}
    with pytest.raises(cli.ConfigError, match="not-authorized"):
        cli._qa_store(disabled)
    unknown = {**env, "AGENT_OS_QA_STORAGE_BACKEND": "arbitrary"}
    with pytest.raises(cli.ConfigError, match="not-authorized"):
        cli._qa_store(unknown)
    fake = remote_store(FakeRemoteBucket())
    monkeypatch.setattr(GCSQARecordStore, "from_bucket_name",
                        classmethod(lambda cls, name: fake))
    approved = {**disabled, "AGENT_OS_QA_GCS_ENABLED": "approved"}
    assert cli._qa_store(approved) is fake
