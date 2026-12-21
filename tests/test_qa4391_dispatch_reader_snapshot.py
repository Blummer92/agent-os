"""Adversarial QA-v2 reader cache-alias contract for the protected issuer.

The signed record can be verified yet still contain a mutable nested
candidate, and a record port may return the same cached object on every
read. The exact-type reader must detach the MAC-verified record before its
provenance re-qualification, refuse mutation introduced during either
provenance check, and return a candidate detached from the cache. These
fixtures never access real secrets and never substitute a plain callable
for the authenticated reader.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import hmac
import json

from agent_os_execution_service.ckr6_production.qa_attestation import (
    AuthenticatedQAOutcomeReader, qa_outcome_schema_version,
)

REPO = "Blummer92/agent-os"
SHA = "a" * 40
KEY = b"Q" * 32
TASK = "task-qa-source"
PR = 4422
ISSUE = 4267
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{SHA}"


def _reader(*, on_source_check=None):
    payload = {
        "schema_version": qa_outcome_schema_version(),
        "assignment_id": TASK, "repository": REPO, "issue_number": ISSUE,
        "pr_number": PR, "head_sha": SHA, "event_id": "qa-event-432",
        "qa_workflow_id": 7, "qa_run_id": 111, "qa_run_attempt": 1,
        "qa_job_id": 222,
        "candidate": {"evidence_refs": [REF], "reusable_rule_proven": False},
        "verdict": "pass",
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()
    cached = {"payload": payload,
              "mac": hmac.new(KEY, body, hashlib.sha256).hexdigest()}
    seen = {"source": 0, "reads": 0}
    run = {"id": 111, "workflow_id": 7, "run_attempt": 1, "head_sha": SHA,
           "event": "workflow_dispatch", "status": "completed",
           "conclusion": "success", "repository": {"full_name": REPO},
           "head_repository": {"full_name": REPO}}
    job = {"id": 222, "run_id": 111, "head_sha": SHA,
           "name": "Independent QA", "status": "completed",
           "conclusion": "success"}
    authorized = {"assignment_id": TASK, "repository": REPO,
                  "issue_number": ISSUE, "pr_number": PR, "head_sha": SHA}

    def read_signed_record(_task):
        seen["reads"] += 1
        return cached  # deliberately aliased, never copied

    def read_qualified_dispatch_run(*, run_id, pr_number, head_sha):
        assert (run_id, pr_number, head_sha) == (111, PR, SHA)
        seen["source"] += 1
        if on_source_check:
            on_source_check(cached, seen["source"])
        return deepcopy(run)

    reader = AuthenticatedQAOutcomeReader(
        read_signed_record=read_signed_record,
        read_run=lambda _: deepcopy(run),
        read_job=lambda _: deepcopy(job),
        read_current_head=lambda _: SHA,
        read_authorized_task=lambda _: deepcopy(authorized),
        read_live_linked_issue=lambda _: ISSUE,
        read_qualified_dispatch_run=read_qualified_dispatch_run,
        qa_key=KEY, trusted_workflow_id=7,
        trusted_job_name="Independent QA", expected_repository=REPO,
    )
    assert type(reader) is AuthenticatedQAOutcomeReader
    return reader, cached, seen


def test_negative_cached_candidate_mutation_during_first_source_check_refused():
    """Mutation between source readbacks cannot be hidden by object aliasing."""
    def mutate(cached, attempt):
        if attempt == 1:
            cached["payload"]["candidate"]["reusable_rule_proven"] = True

    reader, cached, seen = _reader(on_source_check=mutate)
    assert reader(TASK) is None
    assert cached["payload"]["candidate"]["reusable_rule_proven"] is True
    assert seen == {"source": 2, "reads": 2}


def test_negative_cached_candidate_mutation_during_second_source_check_refused():
    def mutate(cached, attempt):
        if attempt == 2:
            cached["payload"]["candidate"]["unreviewed_new_rule"] = "fabricated"

    reader, cached, seen = _reader(on_source_check=mutate)
    assert reader(TASK) is None
    assert cached["payload"]["candidate"]["unreviewed_new_rule"] == "fabricated"
    assert seen == {"source": 2, "reads": 2}


def test_positive_stable_cached_record_returns_detached_outcome():
    reader, cached, seen = _reader()
    expected_candidate = deepcopy(cached["payload"]["candidate"])
    result = reader(TASK)
    assert result is not None
    assert result.candidate == expected_candidate
    assert result.candidate is not cached["payload"]["candidate"]
    assert seen == {"source": 2, "reads": 2}
    cached["payload"]["candidate"]["new_untrusted_data"] = True
    assert result.candidate == expected_candidate


def test_negative_source_changes_on_second_provenance_check():
    def reject(_cached, attempt):
        if attempt == 2:
            raise ValueError("independent-qa-dispatch-source-drift")

    reader, _cached, seen = _reader(on_source_check=reject)
    assert reader(TASK) is None
    assert seen == {"source": 2, "reads": 1}
