"""Adversarial tests for independently authenticated QA evidence (offline)."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import hmac
import json

import pytest

from agent_os_execution_service.ckr6_production.qa_attestation import (
    AuthenticatedQAOutcomeReader, qa_outcome_schema_version,
)

REPO = "Blummer92/agent-os"
SHA = "a" * 40
KEY = b"protected-independent-qa-secret-only" * 2
TASK = "task-4294"
PR = 4294
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{SHA}"


def signed(payload):
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()
    return {"payload": deepcopy(payload), "mac": hmac.new(KEY, body, hashlib.sha256).hexdigest()}


def evidence():
    return {
        "schema_version": qa_outcome_schema_version(),
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267,
        "pr_number": PR, "head_sha": SHA, "event_id": "independent-qa-1",
        "qa_workflow_id": 123, "qa_run_id": 456, "qa_run_attempt": 1,
        "qa_job_id": 789,
        "candidate": {"evidence_refs": [REF], "reusable_rule_proven": False},
        "verdict": "pass",
    }


def ports():
    value = signed(evidence())
    store = {"signed": value, "head": SHA}
    run = {"id": 456, "workflow_id": 123, "run_attempt": 1,
           "head_sha": SHA, "event": "workflow_dispatch",
           "repository": {"full_name": REPO},
           "head_repository": {"full_name": REPO},
           "status": "completed", "conclusion": "success"}
    job = {"id": 789, "run_id": 456, "head_sha": SHA, "name": "Independent QA",
           "status": "completed", "conclusion": "success"}
    authorized = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267,
        "pr_number": PR, "head_sha": SHA,
    }
    state = {"run": run, "job": job, "store": store,
             "authorized": authorized, "linked_issue": 4267}
    reader = AuthenticatedQAOutcomeReader(
        read_signed_record=lambda _: deepcopy(store["signed"]),
        read_run=lambda _: deepcopy(state["run"]),
        read_job=lambda _: deepcopy(state["job"]),
        read_current_head=lambda _: store["head"],
        read_authorized_task=lambda _: deepcopy(state["authorized"]),
        read_live_linked_issue=lambda _: state["linked_issue"],
        read_qualified_dispatch_run=lambda *, run_id, pr_number, head_sha: (
            deepcopy(state["run"])
            if (run_id, pr_number, head_sha) == (
                state["run"]["id"], state["authorized"]["pr_number"],
                state["run"]["head_sha"]) else None),
        qa_key=KEY,
        trusted_workflow_id=123, trusted_job_name="Independent QA",
        expected_repository=REPO,
    )
    return reader, state


def test_authenticated_independent_qa_result_requires_exact_run_and_job():
    reader, state = ports()
    outcome = reader(TASK)
    assert outcome is not None
    assert outcome.assignment_id == TASK
    assert outcome.head_sha == SHA
    assert outcome.candidate["evidence_refs"] == [REF]


@pytest.mark.parametrize("field, replacement", [
    ("head_sha", "b" * 40),
    ("qa_workflow_id", 555),
    ("qa_run_id", 444),
    ("qa_run_attempt", 2),
    ("qa_job_id", 999),
    ("schema_version", "untrusted"),
    ("repository", "attacker/repo"),
    ("event_id", ""),
    ("assignment_id", "other"),
    ("candidate", {"evidence_refs": []}),
    ("verdict", "qualified"),
    ("verdict", True),
])
def test_forged_or_rebound_qa_evidence_is_refused(field, replacement):
    reader, state = ports()
    modified = deepcopy(state["store"]["signed"]["payload"])
    modified[field] = replacement
    state["store"]["signed"] = signed(modified)
    assert reader(TASK) is None


def test_modified_worker_payload_without_valid_producer_mac_is_refused():
    reader, state = ports()
    state["store"]["signed"]["payload"]["candidate"]["reusable_rule_proven"] = True
    assert reader(TASK) is None


@pytest.mark.parametrize("kind,key,value", [
    ("run", "conclusion", "failure"), ("run", "head_sha", "b" * 40),
    ("run", "run_attempt", 2), ("run", "workflow_id", 999),
    ("job", "conclusion", "failure"), ("job", "name", "Implementer"),
    ("job", "run_id", 999), ("job", "status", "in_progress"),
])
def test_independent_run_or_job_readback_refusal(kind, key, value):
    reader, state = ports()
    state[kind][key] = value
    assert reader(TASK) is None


def test_pr_head_change_refuses_even_intact_qa_attestation():
    reader, state = ports()
    state["store"]["head"] = "b" * 40
    assert reader(TASK) is None


def test_producer_secret_and_trusted_ports_are_required():
    with pytest.raises(ValueError, match="independent-qa-source-unconfigured"):
        AuthenticatedQAOutcomeReader(
            read_signed_record=lambda _: {}, read_run=lambda _: {},
            read_job=lambda _: {}, read_current_head=lambda _: SHA,
            read_authorized_task=lambda _: {}, read_live_linked_issue=lambda _: 4267,
            read_qualified_dispatch_run=lambda **_: {},
            qa_key=b"short", trusted_workflow_id=123,
            trusted_job_name="Independent QA", expected_repository=REPO,
        )


def test_independent_qa_producer_signs_only_separately_verified_assessment():
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    reader, state = ports()
    payload = evidence()
    assessment = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267, "pr_number": PR,
        "head_sha": SHA, "qa_run_id": 456, "qa_job_id": 789,
        "finding_candidate": deepcopy(payload["candidate"]), "qualified": True,
        "verdict": "pass",
    }
    def issue(*, current=lambda _: SHA, qualified=assessment, run=None, job=None):
        return sign_independent_qa_result(
            task_id=TASK, repository=REPO, issue_number=4267, pr_number=PR,
            head_sha=SHA, event_id="independent-qa-1",
            candidate=deepcopy(payload["candidate"]),
            qa_run_id=456, qa_run_attempt=1, qa_job_id=789,
            trusted_workflow_id=123, trusted_job_name="Independent QA",
            read_run=lambda _: deepcopy(state["run"] if run is None else run),
            read_job=lambda _: deepcopy(state["job"] if job is None else job),
            read_current_head=current, read_independent_assessment=lambda _: deepcopy(qualified),
            read_authorized_task=lambda _: deepcopy(state["authorized"]),
            read_live_linked_issue=lambda _: state["linked_issue"],
            signing_key=KEY,
        )
    state["store"]["signed"] = issue()
    assert reader(TASK) is not None
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        issue(current=lambda _: "b" * 40)
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        issue(qualified={**assessment, "qualified": False})
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        issue(run={**state["run"], "conclusion": "failure"})
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        issue(job={**state["job"], "name": "Implementation Worker"})


def test_qa_producer_cannot_sign_changed_assessment_between_reads():
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    reader, state = ports()
    assessment = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267, "pr_number": PR,
        "head_sha": SHA, "qa_run_id": 456, "qa_job_id": 789,
        "finding_candidate": evidence()["candidate"], "qualified": True,
        "verdict": "pass",
    }
    count = []
    def shifting(_):
        count.append(True)
        return deepcopy(assessment if len(count) == 1 else {**assessment, "qualified": False})
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-changed"):
        sign_independent_qa_result(
            task_id=TASK, repository=REPO, issue_number=4267, pr_number=PR,
            head_sha=SHA, event_id="independent-qa-1", candidate=evidence()["candidate"],
            qa_run_id=456, qa_run_attempt=1, qa_job_id=789,
            trusted_workflow_id=123, trusted_job_name="Independent QA",
            read_run=lambda _: state["run"], read_job=lambda _: state["job"],
            read_current_head=lambda _: SHA, read_independent_assessment=shifting,
            read_authorized_task=lambda _: deepcopy(state["authorized"]),
            read_live_linked_issue=lambda _: state["linked_issue"],
            signing_key=KEY,
        )


@pytest.mark.parametrize("kind", ["string-repository", "wrong-origin", "wrong-head-repository",
                                  "missing-head-repository", "missing-job-head", "wrong-job-head",
                                  "cross-linked-issue", "wrong-original-issue"])
def test_raw_github_provenance_and_issue_binding_refuse_ambiguous_records(kind):
    reader, state = ports()
    if kind == "string-repository":
        state["run"]["repository"] = REPO
    elif kind == "wrong-origin":
        state["run"]["repository"] = {"full_name": "attacker/repo"}
    elif kind == "wrong-head-repository":
        state["run"]["head_repository"] = {"full_name": "attacker/repo"}
    elif kind == "missing-head-repository":
        state["run"].pop("head_repository")
    elif kind == "missing-job-head":
        state["job"].pop("head_sha")
    elif kind == "wrong-job-head":
        state["job"]["head_sha"] = "b" * 40
    elif kind == "cross-linked-issue":
        state["linked_issue"] = 999
    elif kind == "wrong-original-issue":
        state["authorized"]["issue_number"] = 999
    assert reader(TASK) is None


def test_independent_assessment_issue_must_match_original_issue():
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    _, state = ports()
    assessment = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 999,
        "pr_number": PR, "head_sha": SHA, "qa_run_id": 456, "qa_job_id": 789,
        "finding_candidate": evidence()["candidate"], "qualified": True,
        "verdict": "pass",
    }
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        sign_independent_qa_result(
            task_id=TASK, repository=REPO, issue_number=4267, pr_number=PR,
            head_sha=SHA, event_id="independent-qa-1", candidate=evidence()["candidate"],
            qa_run_id=456, qa_run_attempt=1, qa_job_id=789,
            trusted_workflow_id=123, trusted_job_name="Independent QA",
            read_run=lambda _: state["run"], read_job=lambda _: state["job"],
            read_current_head=lambda _: SHA,
            read_independent_assessment=lambda _: assessment,
            read_authorized_task=lambda _: state["authorized"],
            read_live_linked_issue=lambda _: state["linked_issue"],
            signing_key=KEY,
        )


def test_reader_returns_explicit_verdict_and_run_job_evidence_id():
    reader, state = ports()
    outcome = reader(TASK)
    assert outcome.qa_verdict == "pass"
    assert outcome.qa_evidence_id == "qa-run:456.1:789"
    payload = deepcopy(state["store"]["signed"]["payload"])
    payload["verdict"] = "fail"
    state["store"]["signed"] = signed(payload)
    failed = reader(TASK)
    assert failed is not None and failed.qa_verdict == "fail"


def test_v1_record_without_verdict_is_refused_even_with_valid_mac():
    reader, state = ports()
    payload = deepcopy(state["store"]["signed"]["payload"])
    payload.pop("verdict")
    payload["schema_version"] = "agent-os-independent-qa-v1"
    state["store"]["signed"] = signed(payload)
    assert reader(TASK) is None


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_producer_signs_explicit_pass_and_fail_verdicts(verdict):
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    reader, state = ports()
    assessment = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267, "pr_number": PR,
        "head_sha": SHA, "qa_run_id": 456, "qa_job_id": 789,
        "finding_candidate": evidence()["candidate"], "qualified": True, "verdict": verdict,
    }
    record = sign_independent_qa_result(
        task_id=TASK, repository=REPO, issue_number=4267, pr_number=PR,
        head_sha=SHA, event_id="independent-qa-1", candidate=evidence()["candidate"],
        qa_run_id=456, qa_run_attempt=1, qa_job_id=789,
        trusted_workflow_id=123, trusted_job_name="Independent QA",
        read_run=lambda _: state["run"], read_job=lambda _: state["job"],
        read_current_head=lambda _: SHA,
        read_independent_assessment=lambda _: deepcopy(assessment),
        read_authorized_task=lambda _: state["authorized"],
        read_live_linked_issue=lambda _: state["linked_issue"],
        signing_key=KEY,
    )
    assert record["payload"]["verdict"] == verdict
    state["store"]["signed"] = record
    assert reader(TASK).qa_verdict == verdict


@pytest.mark.parametrize("assessment_change", [
    {"verdict": "qualified"}, {"verdict": None}, {"verdict": "PASS"}, "drop",
])
def test_producer_refuses_missing_or_ambiguous_verdict(assessment_change):
    from agent_os_execution_service.ckr6_production.qa_attestation import sign_independent_qa_result
    _, state = ports()
    assessment = {
        "assignment_id": TASK, "repository": REPO, "issue_number": 4267, "pr_number": PR,
        "head_sha": SHA, "qa_run_id": 456, "qa_job_id": 789,
        "finding_candidate": evidence()["candidate"], "qualified": True, "verdict": "pass",
    }
    if assessment_change == "drop":
        assessment.pop("verdict")
    else:
        assessment.update(assessment_change)
    with pytest.raises(ValueError, match="independent-qa-producer-evidence-unverified"):
        sign_independent_qa_result(
            task_id=TASK, repository=REPO, issue_number=4267, pr_number=PR,
            head_sha=SHA, event_id="independent-qa-1", candidate=evidence()["candidate"],
            qa_run_id=456, qa_run_attempt=1, qa_job_id=789,
            trusted_workflow_id=123, trusted_job_name="Independent QA",
            read_run=lambda _: state["run"], read_job=lambda _: state["job"],
            read_current_head=lambda _: SHA,
            read_independent_assessment=lambda _: deepcopy(assessment),
            read_authorized_task=lambda _: state["authorized"],
            read_live_linked_issue=lambda _: state["linked_issue"],
            signing_key=KEY,
        )


# --- R07 (QA infrastructure audit 2026-12-20): reader-level snapshot ---------
# The reader used the store's own record object after the MAC check. A store
# that hands out an aliased record, and a port that mutates it in place while
# the reader is still checking (here during read_run), made the reader return
# a candidate the MAC never covered. #4391 added a deepcopy snapshot; these
# probes pin that at the reader alone, for every port the reader calls after
# the MAC check, without any caller-side snapshot wrapper.

def _aliased_ports(mutate, *, port="read_run"):
    """Ports whose store returns ONE shared object, mutated by ``port``."""
    _, state = ports()
    shared = state["store"]["signed"]
    calls = {"n": 0}

    def maybe_mutate(kind):
        if kind == port:
            calls["n"] += 1
            mutate(shared)

    def readback(kind):
        def read(_):
            maybe_mutate(kind)
            return deepcopy(state[kind[5:]])
        return read

    def head(_):
        maybe_mutate("read_current_head")
        return SHA

    def dispatch(*, run_id, pr_number, head_sha):
        maybe_mutate("read_qualified_dispatch_run")
        return deepcopy(state["run"])

    reader = AuthenticatedQAOutcomeReader(
        read_signed_record=lambda _: shared,
        read_run=readback("read_run"),
        read_job=readback("read_job"),
        read_current_head=head,
        read_authorized_task=lambda _: deepcopy(state["authorized"]),
        read_live_linked_issue=lambda _: state["linked_issue"],
        read_qualified_dispatch_run=dispatch,
        qa_key=KEY, trusted_workflow_id=123, trusted_job_name="Independent QA",
        expected_repository=REPO,
    )
    return reader, shared, calls


def _grant_reuse(record):
    record["payload"]["candidate"]["reusable_rule_proven"] = True


def _flip_verdict(record):
    record["payload"]["verdict"] = "fail"


def _swap_candidate(record):
    record["payload"]["candidate"] = {"evidence_refs": [REF], "reusable_rule_proven": True,
                                      "injected": "after-mac"}


@pytest.mark.parametrize("mutate", [_grant_reuse, _flip_verdict, _swap_candidate])
@pytest.mark.parametrize("port", ["read_current_head", "read_qualified_dispatch_run", "read_run", "read_job"])
def test_r07_record_mutated_in_place_during_a_readback_is_refused(mutate, port):
    reader, shared, calls = _aliased_ports(mutate, port=port)
    assert reader(TASK) is None
    assert calls["n"] >= 1  # the mutation really happened inside the reader


def test_r07_unmutated_aliased_record_is_still_accepted_and_detached():
    reader, shared, _ = _aliased_ports(lambda record: None)
    outcome = reader(TASK)
    assert outcome is not None and outcome.qa_verdict == "pass"
    assert outcome.candidate == {"evidence_refs": [REF], "reusable_rule_proven": False}
    # The returned candidate is the reader's own copy: changing the store's
    # object afterwards cannot change evidence already handed to the caller.
    shared["payload"]["candidate"]["reusable_rule_proven"] = True
    assert outcome.candidate["reusable_rule_proven"] is False
    outcome.candidate["reusable_rule_proven"] = True
    assert shared["payload"]["candidate"]["evidence_refs"] == [REF]
    again = reader(TASK)
    assert again is None  # the store record now differs from its own MAC


def test_r07_returned_candidate_is_not_shared_between_reads():
    reader, _ = ports()
    first, second = reader(TASK), reader(TASK)
    assert first == second
    first.candidate["reusable_rule_proven"] = True
    assert second.candidate["reusable_rule_proven"] is False



def test_r07_checks_use_the_signed_values_even_if_the_record_changes_and_reverts():
    # A store object changed during the first head read and restored before
    # the final re-read must not redirect which run/job the reader checks:
    # every check uses the MAC-covered snapshot, so the original evidence is
    # still the evidence returned.
    _, state = ports()
    shared = state["store"]["signed"]
    original_job = shared["payload"]["qa_job_id"]
    heads = {"n": 0}

    def head(_):
        heads["n"] += 1
        if heads["n"] == 1:
            shared["payload"]["qa_job_id"] = 999
        else:
            shared["payload"]["qa_job_id"] = original_job
        return SHA

    def read_job(job_id):
        return deepcopy(state["job"]) if job_id == original_job else {**state["job"], "id": job_id,
                                                                       "conclusion": "failure"}

    reader = AuthenticatedQAOutcomeReader(
        read_signed_record=lambda _: shared,
        read_run=lambda _: deepcopy(state["run"]),
        read_job=read_job,
        read_current_head=head,
        read_authorized_task=lambda _: deepcopy(state["authorized"]),
        read_live_linked_issue=lambda _: state["linked_issue"],
        read_qualified_dispatch_run=lambda **_: deepcopy(state["run"]),
        qa_key=KEY, trusted_workflow_id=123, trusted_job_name="Independent QA",
        expected_repository=REPO,
    )
    outcome = reader(TASK)
    assert heads["n"] >= 2
    assert outcome is not None and outcome.qa_evidence_id == f"qa-run:456.1:{original_job}"
