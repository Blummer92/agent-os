"""Adversarial QA-v2 reader cache-alias contract for the protected issuer.

The signed record can be verified yet still contain a mutable nested candidate.
The read port must snapshot the *first* verified content before a second
independent provenance observation. These fixtures never access real secrets.
"""
from __future__ import annotations

from types import SimpleNamespace
from copy import deepcopy

from agent_os_execution_service.ckr6_production import autonomous_cli as cli
from agent_os_execution_service.ckr6_production import qa_dispatch_provenance
from agent_os_execution_service.ckr6_production.learning import VerifiedEngineeringOutcome


def _reader(monkeypatch, *, on_source_check=None, on_verified_read=None):
    cached = VerifiedEngineeringOutcome(
        assignment_id="task-qa-source",
        repository="Blummer92/agent-os",
        issue_number=4267,
        pr_number=4422,
        head_sha="a" * 40,
        event_id="qa-event-432",
        candidate={"evidence_refs": ["https://github.com/Blummer92/agent-os/pull/4422/commits/"
                                     + "a" * 40],
                   "reusable_rule_proven": False},
        qa_verdict="pass",
        qa_evidence_id="qa-run:111.1:222",
    )
    seen = {"source": 0, "reads": 0}

    def read_verified(_task):
        seen["reads"] += 1
        if on_verified_read:
            on_verified_read(cached, seen["reads"])
        return cached

    def qualified(*_args, **_kwargs):
        seen["source"] += 1
        if on_source_check:
            on_source_check(cached, seen["source"])
        return {"id": 111, "head_sha": "a" * 40}

    monkeypatch.setattr(cli, "_qa_identity", lambda _: (7, "Independent QA"))
    monkeypatch.setattr(cli, "_read_transport", lambda _: SimpleNamespace(
        read_workflow_run=lambda *_: None, read_job=lambda *_: None,
        read_pull=lambda *_: None,
    ))
    monkeypatch.setattr(cli, "_qa_store", lambda _: object())
    monkeypatch.setattr(cli, "_qa_key", lambda _: b"Q" * 32)
    monkeypatch.setattr(cli, "qa_outcome_reader", lambda *_a, **_kw: read_verified)
    monkeypatch.setattr(qa_dispatch_provenance, "qualified_dispatch_run", qualified)
    service = SimpleNamespace(active_pull_requests=lambda: (),
                              authorized_head=lambda *_: None)
    return cli.independent_qa_reader(service, env={}), cached, seen


def test_negative_cached_qa_candidate_mutation_during_source_check_refused(monkeypatch):
    """Mutation between source readbacks cannot be hidden by object aliasing."""
    def mutate(outcome, attempt):
        if attempt == 1:
            outcome.candidate["reusable_rule_proven"] = True

    reader, cached, seen = _reader(monkeypatch, on_source_check=mutate)
    assert reader("task-qa-source") is None
    assert cached.candidate["reusable_rule_proven"] is True
    assert seen == {"source": 1, "reads": 2}


def test_negative_second_cached_read_mutation_refused(monkeypatch):
    """Reader callback must not return a drifted cached object as signed truth."""
    def mutate(outcome, attempt):
        if attempt == 2:
            outcome.candidate["unreviewed_new_rule"] = "fabricated"

    reader, cached, seen = _reader(monkeypatch, on_verified_read=mutate)
    assert reader("task-qa-source") is None
    assert cached.candidate["unreviewed_new_rule"] == "fabricated"
    assert seen == {"source": 1, "reads": 2}


def test_positive_stable_cached_reader_returns_detached_verified_snapshot(monkeypatch):
    reader, cached, seen = _reader(monkeypatch)
    expected = deepcopy(cached)
    result = reader("task-qa-source")
    assert result == expected
    assert result is not cached
    assert result.candidate is not cached.candidate
    assert seen == {"source": 2, "reads": 2}
    cached.candidate["new_untrusted_data"] = True
    assert result.candidate == expected.candidate


def test_negative_source_changes_after_second_verified_read(monkeypatch):
    def reject(_outcome, attempt):
        if attempt == 2:
            raise ValueError("independent-qa-dispatch-source-drift")

    reader, _, seen = _reader(monkeypatch, on_source_check=reject)
    assert reader("task-qa-source") is None
    assert seen == {"source": 2, "reads": 2}
