"""Failed-QA lesson staging: reviewable on fail, activatable only after repair + passing re-QA.

Owner contract (2027-01-01): a reusable finding from signed failed QA
stages a reviewable proposal automatically through the existing
AssignmentCompletion sweep and EngineeringLearningIntake; publication /
activation stays blocked until a later repair plus passing re-QA event
stages its own proposal, and Notion publication still needs owner
approval. The parallel PR-keyed seam from #4578 is retired; the sweep is
the production caller.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_os_execution_service.ckr6_production import assignment_completion as completion_mod
from agent_os_execution_service.ckr6_production.host import TrustedTaskMetadata
from agent_os_execution_service.ckr6_production.journal import JournalUnavailable
from agent_os_execution_service.ckr6_production.learning import (
    HOLD, NEW_LESSON_CANDIDATE, NO_LESSON_WARRANTED,
    EngineeringLearningIntake, VerifiedEngineeringOutcome, lesson_decision,
)
from agent_os_execution_service.ckr6_production.lesson_review import regression_ref
from agent_os_execution_service.ckr6_production.qa_assignment_readback import (
    resolve_verified_qa_for_pr,
)
from agent_os_execution_service.ckr6_production.qa_producer import (
    ProtectedQARecordStore, attest_independent_qa, qa_outcome_reader,
)

REPO, ISSUE, PR = "Blummer92/agent-os", 4267, 4192
HEAD, REPAIRED = "a" * 40, "b" * 40
TASK = "owner-approved-qa-fixture"
REF = f"https://github.com/{REPO}/pull/{PR}/commits/{HEAD}"
REPAIRED_REF = f"https://github.com/{REPO}/pull/{PR}/commits/{REPAIRED}"
FINDINGS = [{"kind": "failed-test", "suite": "unit",
             "test_id": "tests/test_calc.py::test_adds"}]
KEY = b"synthetic-test-only-qa-key-32-bytes!!"
WORKFLOW, JOB_NAME, RUN, ATTEMPT, JOB = 314, "Independent QA", 9001, 1, 8001


def meta(**over):
    base = dict(task_id=TASK, repository=REPO, linked_issue_numbers=(ISSUE,),
                task_reference=f"#{ISSUE}", pr_number=PR, head_sha=HEAD)
    base.update(over)
    return TrustedTaskMetadata(**base)


def fail_outcome(**over):
    values = dict(
        assignment_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR,
        head_sha=HEAD, event_id="qa-fail-1",
        candidate={
            "source_reference": REF, "evidence_refs": [REF],
            "signal": "substantive-review-finding",
            "failure_signature": "independent-qa-fail", "ecosystem": "python",
            "capability_kind": "full-test-suite", "severity": "medium",
            "owner_agent": "independent-qa-workflow",
            "lesson_summary": "Independent QA verdict: fail.",
            "what_happened": "The full test suite failed on this head.",
            "reusable_rule_proven": False,
        },
        qa_verdict="fail", qa_evidence_id="qa-run:9001.1:8001",
        repair_findings=deepcopy(FINDINGS))
    values.update(over)
    return VerifiedEngineeringOutcome(**values)


def pass_outcome(**over):
    """Passing re-QA on the repaired head, with an accepted-review-ready candidate."""
    ref = regression_ref(REPAIRED_REF, "tests/test_calc.py::test_adds")
    values = dict(
        assignment_id=TASK, repository=REPO, issue_number=ISSUE, pr_number=PR,
        head_sha=REPAIRED, event_id="qa-pass-2",
        candidate={
            "source_reference": REPAIRED_REF, "evidence_refs": [REPAIRED_REF, ref],
            "signal": "ordinary-pass", "failure_signature": "independent-qa-pass",
            "ecosystem": "python", "capability_kind": "full-test-suite",
            "severity": "low", "owner_agent": "independent-qa-workflow",
            "lesson_summary": "Independent QA verdict: pass.",
            "what_happened": "The full test suite ran.",
            "reusable_rule_proven": False,
        },
        qa_verdict="pass", qa_evidence_id="qa-run:9002.1:8002")
    values.update(over)
    return VerifiedEngineeringOutcome(**values)


ACCEPTED_REVIEW = {
    "state": "accepted", "reviewer": "automatic:fake-model",
    "regression_ref": regression_ref(REPAIRED_REF, "tests/test_calc.py::test_adds"),
    "statement": {
        "lesson_summary": "Check both operands when a sum looks right for zero",
        "what_happened": "The addition helper returned its first operand, and only zero was tested.",
        "root_cause": "The single test used the identity value, which hides a dropped operand.",
        "what_to_do_next_time": "Test arithmetic helpers with two different values that are not zero.",
        "guardrail": "Never accept an identity value as the only input of an arithmetic test.",
        "area": "Testing",
        "supporting_cases": ["arithmetic helper returns wrong totals for nonzero operands",
                             "never applies to user interface text changes"],
        "positive_tasks": [
            {"task": "A total is wrong unless one operand is zero",
             "keywords": ["arithmetic helper returns wrong totals for nonzero operands"]},
            {"task": "Repair a sum helper that ignores an operand",
             "keywords": ["arithmetic helper wrong totals with nonzero operands"]}],
        "hard_negative_tasks": [
            {"task": "Rename a settings label", "keywords": ["user interface wording"]},
            {"task": "Reformat a changelog", "keywords": ["markdown list cleanup"]}],
    },
}


class Store:
    """stage_once with the journal's identical-or-conflict contract."""

    def __init__(self):
        self.records = {}

    def stage_once(self, key, payload):
        if key in self.records:
            if self.records[key] != payload:
                raise JournalUnavailable("learning-stage-conflict")
            return False
        self.records[key] = deepcopy(payload)
        return True

    def read_staged(self, key):
        record = self.records.get(key)
        return deepcopy(record) if record is not None else None


def intake(outcome, store, **kw):
    current = {"outcome": outcome}
    kw.setdefault("read_existing_lessons", lambda: ([], True))
    made = EngineeringLearningIntake(
        read_verified=lambda _task: current["outcome"],
        stage_once=store.stage_once, read_staged=store.read_staged, **kw)
    return made, current


def publisher_admits(record):
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
    from scripts.agent_os_notion_lessons_write.learning_connection import staged_create_entry
    try:
        staged_create_entry(deepcopy(record))
    except WriteBlocked:
        return False
    return True


# ------------------------------------------------------ shared evidence owner
@pytest.mark.parametrize("change,valid", [
    ({}, True),
    ({"assignment_id": "other-task"}, False),
    ({"repository": "different/repo"}, False),
    ({"issue_number": ISSUE + 1}, False),
    ({"pr_number": PR + 1}, False),
    ({"head_sha": REPAIRED}, False),
    ({"head_sha": "not-a-sha"}, False),
    ({"event_id": "bad event id"}, False),
    ({"candidate": []}, False),
    ({"base_sha": "not-a-sha"}, False),
])
def test_signed_qa_identity_reused_at_readback_completion_and_intake(change, valid):
    outcome = fail_outcome(**change)
    assert outcome.matches_binding(
        assignment_id=TASK, repository=REPO, issue_number=ISSUE,
        pr_number=PR, head_sha=HEAD) is valid


# --------------------------------------------------------------- fail staging
def test_signed_fail_stages_reviewable_proposal_that_publisher_cannot_publish():
    store = Store()
    made, _ = intake(fail_outcome(), store)
    assert made.after_task(meta()) == "learning-proposal-staged"
    (record,) = store.records.values()
    proposal = record["outcome"]["lesson_proposal"]
    assert proposal["operation"] == "hold-pending-repair"
    assert proposal["activation_blocked"] == "awaiting-repair-and-passing-re-qa"
    assert proposal["repair_findings"] == FINDINGS
    assert "catalog_entry_draft" not in proposal
    assert record["qa_verdict"] == "fail"
    assert record["decision"]["label"] == HOLD
    assert record["publication_authorized"] is False
    assert record["activation_authorized"] is False
    assert publisher_admits(record) is False
    # Relabelling the stored status cannot make it publishable: the
    # publisher recomputes the decision from the outcome.
    tampered = deepcopy(record)
    tampered["outcome"]["status"] = "reusable-new"
    assert lesson_decision(tampered["outcome"])["label"] == HOLD
    assert publisher_admits(tampered) is False


def test_fail_candidate_assertions_cannot_qualify_a_lesson():
    forged = fail_outcome(candidate={
        **fail_outcome().candidate, "reusable_rule_proven": True,
        "what_to_do_next_time": "Do the thing.", "guardrail": "Never skip the thing.",
        "root_cause_or_diagnosis": "It was skipped."})
    store = Store()
    made, _ = intake(forged, store,
                     review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    assert made.after_task(meta()) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["decision"]["label"] == HOLD
    assert publisher_admits(record) is False


def test_fail_without_bounded_findings_holds_instead_of_discarding():
    store = Store()
    made, _ = intake(fail_outcome(repair_findings=None), store)
    assert made.after_task(meta()) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["decision"]["label"] == HOLD
    assert "failed-qa-findings-unbounded" in record["outcome"]["reason_codes"]
    assert publisher_admits(record) is False


def test_reviewer_is_not_asked_about_a_failed_head():
    asked = []
    store = Store()
    made, _ = intake(fail_outcome(), store,
                     review_rule=lambda _o, _k: asked.append(1))
    assert made.after_task(meta()) == "learning-proposal-staged"
    assert asked == []


# ------------------------------------------------- repair + passing re-QA path
def test_fail_then_repair_then_passing_reqa_stages_publishable_proposal():
    store = Store()
    made, current = intake(fail_outcome(), store,
                           review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    assert made.after_task(meta()) == "learning-proposal-staged"
    (held,) = store.records.values()
    assert publisher_admits(held) is False

    current["outcome"] = pass_outcome()
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-proposal-staged"
    assert len(store.records) == 2
    publishable = [r for r in store.records.values() if publisher_admits(r)]
    assert len(publishable) == 1
    assert publishable[0]["head_sha"] == REPAIRED
    assert publishable[0]["decision"]["label"] == NEW_LESSON_CANDIDATE
    # The held fail record is unchanged and still unpublishable.
    assert held in store.records.values() and publisher_admits(held) is False


def test_ordinary_pass_without_proven_rule_stages_no_proposal():
    ordinary = pass_outcome(event_id="qa-pass-ordinary")
    store = Store()
    made, _ = intake(ordinary, store)
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-outcome-recorded"
    (record,) = store.records.values()
    assert record["outcome"]["lesson_proposal"] is None
    assert record["decision"]["label"] == NO_LESSON_WARRANTED
    assert publisher_admits(record) is False


def test_declined_review_on_pass_is_no_lesson_not_a_proposal():
    store = Store()
    made, _ = intake(pass_outcome(), store,
                     review_rule=lambda _o, _k: {"state": "declined"})
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-outcome-recorded"
    (record,) = store.records.values()
    assert record["decision"]["label"] == NO_LESSON_WARRANTED
    assert publisher_admits(record) is False


# ------------------------------------------------------- replay and conflicts
def test_replay_is_idempotent_and_conflicting_payload_refuses():
    store = Store()
    made, current = intake(fail_outcome(), store)
    assert made.after_task(meta()) == "learning-proposal-staged"
    assert made.after_task(meta()) == "learning-event-already-staged"
    assert len(store.records) == 1
    # Same event identity, different finding: a conflict, never an overwrite.
    current["outcome"] = fail_outcome(repair_findings=[
        {"kind": "missing-test", "suite": "unit", "test_id": "tests/test_other.py::test_x"}])
    assert made.after_task(meta()) == "learning-handoff-unavailable:learning-stage-conflict"
    (record,) = store.records.values()
    assert record["outcome"]["lesson_proposal"]["repair_findings"] == FINDINGS


def test_conflicting_review_on_replay_does_not_rewrite_staged_record():
    store = Store()
    reviews = iter([deepcopy(ACCEPTED_REVIEW),
                    {**deepcopy(ACCEPTED_REVIEW),
                     "statement": {**ACCEPTED_REVIEW["statement"],
                                   "guardrail": "A different guardrail entirely."}}])
    made, _ = intake(pass_outcome(), store,
                     review_rule=lambda _o, _k: next(reviews))
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-proposal-staged"
    before = deepcopy(store.records)
    # The stored review is reused; the conflicting second answer is never read.
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-event-already-staged"
    assert store.records == before


# ------------------------------------------- signed readback (packaged module)
def signed_reader(tmp_path, verdict):
    store = ProtectedQARecordStore(tmp_path / "qa.sqlite")
    tmp_path.chmod(0o700)
    store.bootstrap()
    candidate = {
        "source_reference": REF, "evidence_refs": [REF],
        "signal": "ordinary-pass" if verdict == "pass" else "substantive-review-finding",
        "failure_signature": f"independent-qa-{verdict}", "ecosystem": "python",
        "capability_kind": "full-test-suite", "severity": "low" if verdict == "pass" else "medium",
        "owner_agent": "independent-qa-workflow", "lesson_summary": "Synthetic QA",
        "what_happened": "Synthetic.", "reusable_rule_proven": False,
    }
    run = {"id": RUN, "workflow_id": WORKFLOW, "run_attempt": ATTEMPT, "head_sha": HEAD,
           "status": "completed", "conclusion": "success",
           "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
    job = {"id": JOB, "run_id": RUN, "head_sha": HEAD, "name": JOB_NAME,
           "status": "completed", "conclusion": "success"}
    assessment = {"assignment_id": TASK, "repository": REPO, "issue_number": ISSUE,
                  "pr_number": PR, "head_sha": HEAD, "qa_run_id": RUN, "qa_job_id": JOB,
                  "finding_candidate": candidate, "qualified": True, "verdict": verdict,
                  **({"repair_findings": deepcopy(FINDINGS)} if verdict == "fail" else {})}
    ports = {"read_run": lambda _: deepcopy(run), "read_job": lambda _: deepcopy(job),
             "read_current_head": lambda _: HEAD,
             "read_authorized_task": lambda _: {"assignment_id": TASK, "repository": REPO,
                                                "issue_number": ISSUE, "pr_number": PR,
                                                "head_sha": HEAD},
             "read_live_linked_issue": lambda _: ISSUE}
    result = attest_independent_qa(
        store=store, task_id=TASK, repository=REPO, pr_number=PR, head_sha=HEAD,
        qa_run_id=RUN, qa_run_attempt=ATTEMPT, qa_job_id=JOB,
        trusted_workflow_id=WORKFLOW, trusted_job_name=JOB_NAME,
        read_assessment=lambda _: deepcopy(assessment), signing_key=KEY, **ports)
    assert result.state == "qa-attested", result

    def dispatch(*, run_id, pr_number, head_sha):
        if (run_id, pr_number, head_sha) != (RUN, PR, HEAD):
            return None
        return {**deepcopy(run), "event": "workflow_dispatch"}

    return qa_outcome_reader(store, qa_key=KEY, trusted_workflow_id=WORKFLOW,
                             trusted_job_name=JOB_NAME, expected_repository=REPO,
                             read_qualified_dispatch_run=dispatch, **ports)


def test_signed_fail_resolves_only_when_caller_asks_for_fail(tmp_path):
    reader = signed_reader(tmp_path, "fail")
    lookup = lambda _pr, _head: TASK
    # Default stays pass-only for the observational readiness ingress.
    assert resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lookup, qa_reader=reader) is None
    outcome = resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lookup, qa_reader=reader,
        verdicts=("pass", "fail"))
    assert outcome is not None and outcome.qa_verdict == "fail"
    assert outcome.repair_findings == FINDINGS
    # Stale head and lookup drift still refuse.
    assert resolve_verified_qa_for_pr(
        PR, "b" * 40, read_assignment_for_pr=lookup, qa_reader=reader,
        verdicts=("pass", "fail")) is None
    seq = iter([TASK, "another-task"])
    assert resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lambda _p, _h: next(seq),
        qa_reader=reader, verdicts=("pass", "fail")) is None


def test_signed_fail_stages_through_intake_end_to_end(tmp_path):
    reader = signed_reader(tmp_path, "fail")
    outcome = resolve_verified_qa_for_pr(
        PR, HEAD, read_assignment_for_pr=lambda _p, _h: TASK, qa_reader=reader,
        verdicts=("pass", "fail"))
    store = Store()
    made = EngineeringLearningIntake(
        read_verified=reader, stage_once=store.stage_once,
        read_staged=store.read_staged, read_existing_lessons=lambda: ([], True))
    assert made.after_task(meta(), expected_outcome=outcome) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["decision"]["label"] == HOLD and publisher_admits(record) is False


# ------------------------------------------------- sweep is the production caller
CLAIM = {"workflow_id": "workflow-1", "task_id": "stage-1", "owner": "system",
         "request_id": "req-1", "repository": REPO, "pr_number": PR,
         "head_sha": HEAD, "issue_number": ISSUE, "assignment_id": TASK}
ASSIGNMENT = SimpleNamespace(repository=REPO, pr_number=PR,
                             linked_issue_numbers=(ISSUE,), task_id=TASK)


def sweep(monkeypatch, outcome, store):
    task = SimpleNamespace(payload={"result": {
        "coding_worker_base_sha": "0" * 40,
        "coding_worker_files_changed": ["src/b.py"],
        "coding_worker_result_sha": REPAIRED}})
    from agent_os_execution_service import ckr6_scheduler_dispatch as dispatch
    monkeypatch.setattr(dispatch, "require_completed_coding_task", lambda _r, _c: task)
    compare = {("0" * 40, HEAD): {"status": "ahead", "merge_base_commit": {"sha": "0" * 40},
                                  "files": []},
               (HEAD, REPAIRED): {"status": "ahead", "merge_base_commit": {"sha": HEAD},
                                  "files": [{"filename": "src/b.py", "status": "modified"}]}}
    transport = SimpleNamespace(
        read_pull=lambda _pr: {"head": {"sha": REPAIRED}},
        read_base_comparison=lambda base, head: compare.get((base, head), {"status": "diverged"}),
        read_issue=lambda _n: {"number": ISSUE, "state": "closed", "state_reason": "completed"})
    made, _ = intake(outcome, store,
                     review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    host = SimpleNamespace(after_verified_qa=lambda metadata, **kw: made.after_task(metadata, **kw))
    return completion_mod.AssignmentCompletion(
        scheduler_repository=object(), scheduler_claim=dict(CLAIM),
        task_metadata=meta(task_id="stage-1", pr_number=None, head_sha=None), trusted_coder_host=host,
        read_verified_qa=lambda _task: outcome, transport=transport,
        audit_log=SimpleNamespace(write=lambda _record: None))


def test_sweep_automatically_stages_failed_qa_and_requires_repair(monkeypatch):
    store = Store()
    outcome = fail_outcome(head_sha=REPAIRED, candidate={
        **fail_outcome().candidate, "source_reference": REPAIRED_REF,
        "evidence_refs": [REPAIRED_REF]})
    completion = sweep(monkeypatch, outcome, store)
    step = completion.after_coding(
        ASSIGNMENT, SimpleNamespace(pr_number=PR, head_sha=REPAIRED))
    assert step.state == "repair-task-approval-required"
    assert step.reason == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["decision"]["label"] == HOLD and publisher_admits(record) is False
    # Next reconcile tick: idempotent, still repair-required.
    step = completion.after_coding(
        ASSIGNMENT, SimpleNamespace(pr_number=PR, head_sha=REPAIRED))
    assert step.reason == "learning-event-already-staged" and len(store.records) == 1


def test_sweep_refuses_metadata_mismatch_and_stale_head(monkeypatch):
    store = Store()
    wrong_pr = fail_outcome(head_sha=REPAIRED, pr_number=9999, candidate={
        **fail_outcome().candidate, "evidence_refs": [REPAIRED_REF]})
    completion = sweep(monkeypatch, wrong_pr, store)
    step = completion.after_coding(
        ASSIGNMENT, SimpleNamespace(pr_number=PR, head_sha=REPAIRED))
    assert step.state == "qa-pending" and store.records == {}

    stale = fail_outcome()  # outcome head HEAD, live head REPAIRED
    completion = sweep(monkeypatch, stale, store)
    step = completion.after_coding(
        ASSIGNMENT, SimpleNamespace(pr_number=PR, head_sha=REPAIRED))
    assert step.state == "qa-pending" and store.records == {}


def test_terminal_sweep_stages_failed_qa_but_never_retires(monkeypatch):
    store = Store()
    outcome = fail_outcome(head_sha=REPAIRED, candidate={
        **fail_outcome().candidate, "evidence_refs": [REPAIRED_REF]})
    completion = sweep(monkeypatch, outcome, store)
    pull = {"number": PR, "state": "closed", "merged": True,
            "merge_commit_sha": "e" * 40, "head": {"sha": REPAIRED},
            "base": {"ref": "main"}}
    step = completion.terminal(ASSIGNMENT, pull)
    assert step.state == "merged-qa-not-passed" and step.terminal is None
    assert step.reason == "learning-proposal-staged"
    (record,) = store.records.values()
    assert publisher_admits(record) is False


def test_trusted_no_match_knowledge_gap_reaches_held_fail_record():
    from agent_os_execution_service.ckr6_task_start import TaskStartObservation

    observation = TaskStartObservation("result-consumed", 337, {
        "operation": "issue-start", "repository": REPO, "issue_number": ISSUE,
        "request_comment_id": 337, "status": "insufficient",
        "reason_codes": ["no-relevant-candidate"], "selected_lesson_ids": [],
        "selected_lessons": [], "substantial_hypothesis_admissible": False,
        "handoff_projection": {
            "known_facts": ["coding-knowledge-selection-basis:no-relevant-signal"]},
    })
    store = Store()
    made, _ = intake(fail_outcome(), store)
    assert made.after_task(meta(), trusted_no_match=observation) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["knowledge_gap"] == {
        "selection_basis": "no-relevant-signal", "request_comment_id": 337}
    assert publisher_admits(record) is False


def test_trusted_head_proof_knowledge_gap_reaches_held_fail_record():
    from agent_os_execution_service.ckr6_production.autonomous_aggregate import AggregateReceipt

    proof = AggregateReceipt(
        repository=REPO, pr_number=PR, head_sha=HEAD, producer_run_id="123",
        receipt_digest="d" * 64, status="not-needed", task_approval_id="owner-record",
        issue_number=ISSUE, result_digest="e" * 64)
    store = Store()
    made, _ = intake(fail_outcome(), store,
                     read_verified_head=lambda _pr, _head: proof)
    assert made.after_task(meta(), trusted_head_proof=proof) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["knowledge_gap"] == {
        "selection_basis": "verified-zero-selection", "head_sha": HEAD,
        "receipt_digest": "d" * 64}
    assert publisher_admits(record) is False


# ------------------------------------------------------------ packaged layout
def test_packaged_layout_imports_without_scripts_notion_package(tmp_path):
    """Installed layout: only distribution-declared packages on the path.

    The retired seam raised ModuleNotFoundError here; the sweep, intake
    and readback must import and refuse finite without the repository
    root (and without scripts.agent_os_notion_lessons_write) present.
    """
    repo = Path(__file__).resolve().parents[3]
    declared = [
        "agent_os_execution_capabilities", "agent_os_execution_checkpoint",
        "agent_os_execution_interface", "agent_os_issue_acceptance",
        "agent_os_github_git_objects", "agent_os_github_issue_provider",
        "agent_os_github_target_guard", "agent_os_issue_labels",
        "agent_os_remote_validation", "agent_os_required_check",
        "agent_os_candidate_packet", "agent_os_candidate_packet_live_input",
    ]
    installed = tmp_path / "installed" / "scripts"
    installed.mkdir(parents=True)
    for name in declared:
        (installed / name).symlink_to(repo / "scripts" / name)
    code = (
        "from agent_os_execution_service.ckr6_production.assignment_completion "
        "import AssignmentCompletion\n"
        "from agent_os_execution_service.ckr6_production.learning "
        "import EngineeringLearningIntake, lesson_decision\n"
        "from agent_os_execution_service.ckr6_production.qa_assignment_readback "
        "import resolve_verified_qa_for_pr\n"
        "print(resolve_verified_qa_for_pr(1, 'a' * 40))\n"
        "print(lesson_decision({'status': 'insufficient-evidence', 'lesson_proposal': "
        "{'operation': 'hold-pending-repair'}})['label'])\n"
        "try:\n"
        "    import agent_os_execution_service.ckr6_production.qa_learning_handoff\n"
        "    print('seam-still-present')\n"
        "except ModuleNotFoundError:\n"
        "    print('seam-retired')\n"
    )
    env = {**os.environ, "PYTHONPATH": ":".join([
        str(tmp_path / "installed"),
        str(repo / "08_Tooling/agent-os-execution-service/src"),
        str(repo / "src"),
        str(repo / "08_Tooling/agent-memory-context-manager/src"),
        str(repo / "08_Tooling/workflow-scheduler/src"),
        str(repo / "08_Tooling/reusable-capability-registry/src"),
    ])}
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["None", "hold", "seam-retired"]


# ------------------------------------------------------- re-QA residual fixes
def test_wholesale_journal_forge_of_failed_record_still_holds():
    # Re-QA Low 1: rewriting every publishable field of a held fail record
    # (status, operation, catalog draft, publication review, markers gone)
    # must not relabel it while the retained qa_verdict is "fail".
    store = Store()
    made, current = intake(fail_outcome(), store,
                           review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    assert made.after_task(meta()) == "learning-proposal-staged"
    current["outcome"] = pass_outcome()
    assert made.after_task(meta(head_sha=REPAIRED)) == "learning-proposal-staged"
    held = next(r for r in store.records.values() if r.get("qa_verdict") == "fail")
    publishable = next(r for r in store.records.values() if publisher_admits(r))
    forged = deepcopy(held)
    forged["outcome"] = deepcopy(publishable["outcome"])
    forged["outcome"]["lesson_proposal"]["qa_verdict"] = "fail"
    assert lesson_decision(forged["outcome"])["label"] == HOLD
    assert publisher_admits(forged) is False
    # Even with the proposal verdict scrubbed, the retained top-level
    # verdict on the staged record holds it at the publisher boundary.
    forged["outcome"]["lesson_proposal"].pop("qa_verdict")
    assert publisher_admits(forged) is False
    # And a qualified outcome carrying the verdict at top level holds too.
    assert lesson_decision({**publishable["outcome"], "qa_verdict": "fail"})["label"] == HOLD


def test_metadata_pr_head_bind_when_present_and_absent_still_stages():
    # Re-QA Low 2: metadata PR/head, when present, must match the outcome;
    # absent fields remain sweep-bound and stage as before.
    for over in ({"pr_number": 9999}, {"head_sha": "c" * 40},
                 {"pr_number": "4192"}, {"head_sha": 123}):
        store = Store()
        made, _ = intake(fail_outcome(), store)
        assert made.after_task(meta(**over)) == "learning-evidence-binding-invalid"
        assert store.records == {}
    store = Store()
    made, _ = intake(fail_outcome(), store)
    assert made.after_task(meta(pr_number=None, head_sha=None)) == "learning-proposal-staged"
    (record,) = store.records.values()
    assert record["pr_number"] == PR and record["head_sha"] == HEAD


def test_intake_port_failures_have_distinct_finite_codes():
    # Medium 8 remainder: reader, catalog, review, staged-reader, host-state
    # and stage failures are distinguishable finite codes, with no exception
    # text crossing the seam.
    def boom(*_a):
        raise OSError("secret-ish /etc/passwd detail")

    store = Store()
    cases = [
        (EngineeringLearningIntake(boom, store.stage_once), "evidence-reader-failed", meta()),
        (EngineeringLearningIntake(lambda _: fail_outcome(), boom), "stage-failed", meta()),
    ]
    made, _ = intake(pass_outcome(), Store(), read_existing_lessons=boom,
                     review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    cases.append((made, "catalog-reader-failed", meta(head_sha=REPAIRED)))
    made, _ = intake(pass_outcome(), Store(), review_rule=boom)
    cases.append((made, "rule-review-failed", meta(head_sha=REPAIRED)))
    made = EngineeringLearningIntake(
        read_verified=lambda _t: pass_outcome(), stage_once=Store().stage_once,
        read_staged=boom, read_existing_lessons=lambda: ([], True),
        review_rule=lambda _o, _k: deepcopy(ACCEPTED_REVIEW))
    cases.append((made, "staged-reader-failed", meta(head_sha=REPAIRED)))
    statuses = set()
    for intake_obj, code, metadata in cases:
        status = intake_obj.after_task(metadata)
        assert status == f"learning-handoff-unavailable:{code}", status
        assert "secret" not in status and "passwd" not in status
        statuses.add(status)
    made, _ = intake(fail_outcome(), Store())
    status = made.after_task(meta(), learning_enabled=boom)
    assert status == "learning-handoff-unavailable:host-state-failed"
    statuses.add(status)
    assert len(statuses) == 6


# --- Exact-output mutation kills (focused campaign #4584) ---

def test_lesson_decision_exact_labels_and_reasons():
    from agent_os_execution_service.ckr6_production.learning import (
        LINK_EXISTING_LESSON, REVISE_EXISTING_LESSON)
    hold_reason = "failed-qa-awaiting-repair-and-passing-re-qa"
    cases = [
        # Each failed-QA trigger alone holds, even over a publishable status.
        ({"status": "reusable-new", "qa_verdict": "fail",
          "reason_codes": ["r1", 7, "r2"]},
         {"label": HOLD, "reason_codes": ["r1", "r2", hold_reason]}),
        ({"status": "reusable-new",
          "lesson_proposal": {"operation": "hold-pending-repair"}},
         {"label": HOLD, "reason_codes": [hold_reason]}),
        ({"status": "reusable-new",
          "lesson_proposal": {"operation": "create",
                              "activation_blocked": False}},
         {"label": HOLD, "reason_codes": [hold_reason]}),
        ({"status": "reusable-new",
          "lesson_proposal": {"operation": "create", "qa_verdict": "fail"}},
         {"label": HOLD, "reason_codes": [hold_reason]}),
        ({"status": "non-reusable", "reason_codes": ["x"]},
         {"label": NO_LESSON_WARRANTED, "reason_codes": ["x"]}),
        ({"status": "insufficient-evidence"},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": "nope"},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {}},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {
            "publication_review": {"verdict": "update-existing",
                                   "matched_lesson_id": "LL-1",
                                   "expected_revision": "rev-2",
                                   "reason_codes": ["m", None]}}},
         {"label": REVISE_EXISTING_LESSON, "reason_codes": ["m"],
          "matched_lesson_id": "LL-1", "expected_revision": "rev-2"}),
        ({"status": "reusable-new", "lesson_proposal": {
            "publication_review": {"verdict": "duplicate",
                                   "matched_lesson_id": "LL-3"}}},
         {"label": LINK_EXISTING_LESSON, "reason_codes": [],
          "matched_lesson_id": "LL-3"}),
        # Non-string matched/revision are omitted, label still exact.
        ({"status": "reusable-new", "lesson_proposal": {
            "publication_review": {"verdict": "duplicate",
                                   "matched_lesson_id": 9,
                                   "expected_revision": "rev-9"}}},
         {"label": LINK_EXISTING_LESSON, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {
            "operation": "create", "catalog_ready": True,
            "publication_review": {"verdict": "no-lexical-match"}}},
         {"label": NEW_LESSON_CANDIDATE, "reason_codes": []}),
        # Each conjunct of the new-candidate guard falsified alone.
        ({"status": "reusable-new", "lesson_proposal": {
            "operation": "create", "catalog_ready": False,
            "publication_review": {"verdict": "no-lexical-match"}}},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "other", "lesson_proposal": {
            "operation": "create", "catalog_ready": True,
            "publication_review": {"verdict": "no-lexical-match"}}},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {
            "operation": "update", "catalog_ready": True,
            "publication_review": {"verdict": "no-lexical-match"}}},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {
            "operation": "create", "catalog_ready": True,
            "publication_review": {"verdict": "unknown"}}},
         {"label": HOLD, "reason_codes": []}),
        ({"status": "reusable-new", "lesson_proposal": {
            "operation": "create", "catalog_ready": True,
            "publication_review": "not-a-mapping"}},
         {"label": HOLD, "reason_codes": []}),
    ]
    for qualified, expected in cases:
        assert lesson_decision(qualified) == expected, qualified
    # Reason codes are capped at exactly 16.
    many = {"status": "non-reusable",
            "reason_codes": [f"r{i}" for i in range(20)]}
    assert lesson_decision(many) == {
        "label": NO_LESSON_WARRANTED,
        "reason_codes": [f"r{i}" for i in range(16)]}


def test_failed_qa_held_outcome_exact_and_boundaries():
    from agent_os_execution_service.ckr6_production.learning import (
        _failed_qa_held_outcome)
    outcome = fail_outcome()
    assert _failed_qa_held_outcome(outcome, HEAD) == {
        "status": "insufficient-evidence",
        "reason_codes": ["failed-qa-awaiting-repair-and-passing-re-qa"],
        "lesson_proposal": {
            "operation": "hold-pending-repair",
            "activation_blocked": "awaiting-repair-and-passing-re-qa",
            "qa_verdict": "fail",
            "qa_evidence_id": "qa-run:9001.1:8001",
            "repair_findings": FINDINGS,
            "evidence_refs": [HEAD],
            "lesson_summary": "Independent QA verdict: fail.",
            "what_happened": "The full test suite failed on this head.",
            "publication_authorized": False,
            "activation_authorized": False,
        },
    }
    # Unbounded findings: empty batch plus the exact extra reason.
    unbounded = _failed_qa_held_outcome(
        fail_outcome(repair_findings=None), HEAD)
    assert unbounded["reason_codes"] == [
        "failed-qa-awaiting-repair-and-passing-re-qa",
        "failed-qa-findings-unbounded"]
    assert unbounded["lesson_proposal"]["repair_findings"] == []
    # Summary/happened bounds: 512/1024 kept, 513/1025/empty/non-str
    # fall back to the exact defaults.
    for length, kept in ((1, True), (512, True), (513, False), (0, False)):
        cand = dict(outcome.candidate, lesson_summary="s" * length)
        got = _failed_qa_held_outcome(fail_outcome(candidate=cand), HEAD)
        assert got["lesson_proposal"]["lesson_summary"] == (
            "s" * length if kept
            else "Independent QA failed with a reusable finding.")
    for length, kept in ((1, True), (1024, True), (1025, False), (0, False)):
        cand = dict(outcome.candidate, what_happened="w" * length)
        got = _failed_qa_held_outcome(fail_outcome(candidate=cand), HEAD)
        assert got["lesson_proposal"]["what_happened"] == (
            "w" * length if kept else
            "Signed independent QA returned a fail verdict for this exact head.")
    cand = dict(outcome.candidate, lesson_summary=7, what_happened=None)
    got = _failed_qa_held_outcome(fail_outcome(candidate=cand), HEAD)
    assert got["lesson_proposal"]["lesson_summary"] == \
        "Independent QA failed with a reusable finding."
    assert got["lesson_proposal"]["what_happened"] == \
        "Signed independent QA returned a fail verdict for this exact head."


def test_summarize_qa_findings_exact_bounds_and_single_defects():
    from agent_os_execution_service.ckr6_production.qa_findings import (
        bounded_repair_findings, summarize_qa_findings)
    row = lambda kind, suite, tid: {"kind": kind, "suite": suite,
                                    "test_id": tid}
    assert summarize_qa_findings([
        row("missing-test", "unit", "tests/b.py::test_b"),
        row("failed-test", "unit", "tests/a.py::test_a")]) == (
        "failed-test unit tests/a.py::test_a; "
        "missing-test unit tests/b.py::test_b")
    assert bounded_repair_findings(FINDINGS) == FINDINGS
    # Count bounds: 0 and 13 refuse, 1 and 12 accept.
    assert summarize_qa_findings([]) is None
    twelve = [row("failed-test", "s", f"t{i}") for i in range(12)]
    assert summarize_qa_findings(twelve) is not None
    assert summarize_qa_findings(
        twelve + [row("failed-test", "s", "t12")]) is None
    assert summarize_qa_findings("nope") is None
    assert summarize_qa_findings(None) is None
    # Each row defect alone refuses the whole batch.
    for bad in (
            "not-a-dict",
            {"kind": "failed-test", "suite": "s"},
            {"kind": "failed-test", "suite": "s", "test_id": "t", "x": 1},
            row("other-kind", "s", "t"),
            row("failed-test", 7, "t"),
            row("failed-test", "s", None),
            row("failed-test", "bad;suite", "t"),
            row("failed-test", "s", "bad\ttest"),
            row("failed-test", "", "t"),
            row("failed-test", "s" * 161, "t")):
        assert summarize_qa_findings([bad]) is None, bad
        assert bounded_repair_findings([bad]) is None, bad
    # Duplicates refuse; summary length 480 accepts, 481 refuses.
    dup = row("failed-test", "s", "t")
    assert summarize_qa_findings([dup, dict(dup)]) is None
    # Summary length exactly 480 accepts; 481 refuses (identity fields
    # are each capped at 160, so build the length from several rows).
    exact = [row("failed-test", "s" * 100, "t" * 125 + str(i))
             for i in range(2)]
    assert len(summarize_qa_findings(exact)) == 480
    over = [row("failed-test", "s" * 100, "t" * 45 + str(i))
            for i in range(3)]
    assert summarize_qa_findings(over) is None


def test_intake_ports_exact():
    outcome = fail_outcome()
    # _trusted_existing: no reader, malformed reader results (each
    # conjunct alone), and a valid deep-copied result.
    def make(**kw):
        base = dict(read_verified=lambda _k: None,
                    stage_once=lambda k, p: True,
                    read_existing_lessons=None, read_staged=None,
                    review_rule=None)
        base.update(kw)
        return EngineeringLearningIntake(**base)
    assert make()._trusted_existing() == ([], False)
    for bad in (("not-list", True), ([], "not-bool"), (None, None)):
        intake_obj = make(read_existing_lessons=lambda bad=bad: bad)
        assert intake_obj._trusted_existing() == ([], False)
    existing = [{"id": "LL-1"}]
    got, complete = make(
        read_existing_lessons=lambda: (existing, True))._trusted_existing()
    assert (got, complete) == ([{"id": "LL-1"}], True)
    got[0]["id"] = "mutated"
    assert existing == [{"id": "LL-1"}]
    # _rule_review: no reviewer; stored review replayed without asking;
    # otherwise reviewer gets a deepcopy of the exact outcome + event key.
    assert make()._rule_review(outcome, "evt-1") is None
    asked = []
    stored = {"rule_review": {"verdict": "keep"}}
    intake_obj = make(
        read_staged=lambda key: stored if key == "evt-1" else None,
        review_rule=lambda o, k: asked.append((o, k)) or {"verdict": "new"})
    assert intake_obj._rule_review(outcome, "evt-1") == {"verdict": "keep"}
    assert asked == []
    assert intake_obj._rule_review(outcome, "evt-2") == {"verdict": "new"}
    assert asked[0][1] == "evt-2"
    assert asked[0][0] == outcome and asked[0][0] is not outcome
    # No staged reader at all still asks the reviewer exactly once.
    asked.clear()
    intake_obj = make(
        review_rule=lambda o, k: asked.append((o, k)) or {"verdict": "new"})
    assert intake_obj._rule_review(outcome, "evt-3") == {"verdict": "new"}
    assert [k for _o, k in asked] == ["evt-3"]


def test_lesson_decision_insufficient_holds_over_publishable_and_reasons_add():
    # Insufficient-evidence holds even with an otherwise publishable
    # proposal; qualified and review reason codes accumulate in order.
    assert lesson_decision({
        "status": "insufficient-evidence",
        "lesson_proposal": {"publication_review": {
            "verdict": "duplicate", "matched_lesson_id": "LL-1"}}}) == {
        "label": HOLD, "reason_codes": []}
    assert lesson_decision({
        "status": "reusable-new", "reason_codes": ["qualified-1"],
        "lesson_proposal": {"publication_review": {
            "verdict": "duplicate", "matched_lesson_id": "LL-9",
            "reason_codes": ["review-1"]}}}) == {
        "label": "link-existing-lesson",
        "reason_codes": ["qualified-1", "review-1"],
        "matched_lesson_id": "LL-9"}
