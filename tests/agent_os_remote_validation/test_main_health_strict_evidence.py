from dataclasses import replace

import pytest

from scripts.agent_os_remote_validation.main_health_check_selector import (
    AggregateEvidence,
    DispatchEvidence,
    EvidenceState,
    MainEvidenceSnapshot,
    MainEvidenceTarget,
    MainRunEvidence,
    select_main_evidence,
)

MAIN = "2" * 40
WORKFLOW = "a" * 40
TARGET = MainEvidenceTarget("Blummer92/agent-os", MAIN, 314047915, WORKFLOW)
JOB = AggregateEvidence(
    501, "Run aggregate validation", 43, 2, "completed", "success", MAIN, 76, True, "success"
)
RUN = MainRunEvidence(
    TARGET, 43, 11, 2, ".github/workflows/agent-os-validation.yml", "refs/heads/main",
    "push", "push", "owner", "completed", "success", True, (JOB,),
)
RECEIPT = DispatchEvidence(TARGET, 43, 2, True)
DISPATCH = replace(
    RUN, event="workflow_dispatch", mode="main-health-recovery",
    actor="github-actions[bot]", dispatch_receipt=RECEIPT,
)


def select(*runs, sha=MAIN, complete=True):
    return select_main_evidence(TARGET, MainEvidenceSnapshot(sha, complete, runs))


def test_only_canonical_executed_success_qualifies():
    result = select(RUN)
    assert result.state is EvidenceState.SUCCESS and result.eligible_baseline
    assert (result.run_id, result.run_attempt, result.job_id) == (43, 2, 501)
    assert select(DISPATCH).eligible_baseline


def test_complete_empty_is_not_api_unknown_or_healthy():
    assert select().state is EvidenceState.NO_RUN
    assert select(complete=False).state is EvidenceState.UNKNOWN
    assert not select().eligible_baseline
    assert select(RUN, sha="3" * 40).state is EvidenceState.UNKNOWN
    malformed = replace(TARGET, repository="../agent-os")
    assert select_main_evidence(malformed, MainEvidenceSnapshot(MAIN, True, ())).state is EvidenceState.UNKNOWN


def test_overflow_and_unexpected_truthy_flag_are_unknown():
    assert select(*([RUN] * 101)).state is EvidenceState.UNKNOWN
    assert select(RUN, complete=1).state is EvidenceState.UNKNOWN


@pytest.mark.parametrize("patch", [
    {"ref": "refs/heads/alternate"},
    {"workflow_path": ".github/workflows/other.yml"},
    {"target": replace(TARGET, workflow_id=999)},
    {"target": replace(TARGET, workflow_revision="b" * 40)},
    {"target": replace(TARGET, main_sha="b" * 40)},
    {"target": replace(TARGET, repository="Elsewhere/agent-os")},
    {"event": "pull_request"},
    {"mode": "candidate"},
])
def test_same_named_check_cannot_make_a_wrong_origin_authoritative(patch):
    assert select(replace(RUN, **patch)).state is EvidenceState.WRONG_ORIGIN


@pytest.mark.parametrize("patch", [
    {"actor": "owner"},
    {"mode": "final-candidate"},
    {"dispatch_receipt": None},
    {"dispatch_receipt": replace(RECEIPT, verified=False)},
    {"dispatch_receipt": replace(RECEIPT, verified=1)},
    {"dispatch_receipt": replace(RECEIPT, run_id=99)},
    {"dispatch_receipt": replace(RECEIPT, run_attempt=1)},
    {"dispatch_receipt": replace(RECEIPT, target=replace(TARGET, workflow_id=7))},
])
def test_bot_actor_alone_does_not_authorize_a_diagnostic(patch):
    assert select(replace(DISPATCH, **patch)).state is EvidenceState.WRONG_ORIGIN


def test_scheduling_ack_zero_job_pending_and_cancellation_stay_distinct():
    assert select(replace(DISPATCH, jobs=())).state is EvidenceState.NO_JOB
    assert select(replace(DISPATCH, jobs=(), status="queued")).state is EvidenceState.PENDING
    assert select(replace(RUN, jobs_complete=False)).state is EvidenceState.UNKNOWN
    queued = replace(JOB, status="queued", conclusion=None)
    assert select(replace(RUN, jobs=(queued,), status="in_progress")).state is EvidenceState.PENDING
    assert select(replace(RUN, jobs=(), conclusion="cancelled")).state is EvidenceState.CANCELLED
    assert select(replace(RUN, jobs=(replace(JOB, conclusion="cancelled"),))).state is EvidenceState.CANCELLED


@pytest.mark.parametrize("patch", [
    {"checkout_sha": "f" * 40},
    {"executed_test_count": 0},
    {"executed_test_count": True},
    {"execution_receipt_verified": None},
    {"execution_receipt_verified": 1},
    {"aggregate_test_step_conclusion": "skipped"},
    {"run_attempt": 1},
    {"run_id": 101},
    {"job_id": False},
])
def test_success_status_without_exact_execution_proof_stays_unknown(patch):
    job = replace(JOB, **patch)
    assert select(replace(RUN, jobs=(job,))).state is EvidenceState.UNKNOWN


def test_newer_authoritative_red_does_not_fall_back_to_old_green():
    job = replace(JOB, job_id=550, run_id=45, conclusion="failure")
    red = replace(RUN, run_number=12, run_id=45, jobs=(job,), conclusion="failure")
    assert select(red, RUN).state is EvidenceState.FAILED
    assert select(RUN, red).state is EvidenceState.FAILED
    assert select(RUN, replace(red, run_number=RUN.run_number)).state is EvidenceState.UNKNOWN


def test_duplicate_job_or_unresolved_run_inventory_stays_unknown():
    assert select(replace(RUN, jobs=(JOB, JOB))).state is EvidenceState.UNKNOWN
    assert select(RUN, replace(RUN, run_number=RUN.run_number + 1)).state is EvidenceState.UNKNOWN


def test_too_many_aggregate_rows_do_not_hide_missing_or_ambiguous_data():
    other = replace(JOB, name="not the target job")
    assert select(replace(RUN, jobs=(other,) * 101)).state is EvidenceState.UNKNOWN
    assert select(replace(RUN, jobs=(other,) * 99 + (JOB,))).eligible_baseline


def test_current_run_with_terminal_failure_cannot_promote_old_job_success():
    assert select(replace(RUN, conclusion="failure")).state is EvidenceState.FAILED


def test_existing_projector_only_opens_for_proof_of_executed_success():
    from scripts.agent_os_remote_validation.main_health import project_selected_main_health

    strict, projected = project_selected_main_health(TARGET, MainEvidenceSnapshot(MAIN, True, (RUN,)))
    assert strict.eligible_baseline and projected.ordinary_admission_allowed
    assert not projected.merge_authorized and not projected.recovery_admission_allowed

    missing, projected = project_selected_main_health(
        TARGET, MainEvidenceSnapshot(MAIN, True, (replace(DISPATCH, jobs=()),))
    )
    assert missing.state is EvidenceState.NO_JOB and not projected.ordinary_admission_allowed


def test_projector_distinguishes_test_failure_from_infrastructure_failure():
    from scripts.agent_os_remote_validation.main_health import project_selected_main_health

    actual = replace(JOB, conclusion="failure", aggregate_test_step_conclusion="failure")
    red = replace(RUN, jobs=(actual,), conclusion="failure")
    selected, projected = project_selected_main_health(TARGET, MainEvidenceSnapshot(MAIN, True, (red,)))
    assert selected.state is EvidenceState.REPOSITORY_FAILED and projected.health == "unhealthy"
    refused = replace(red, jobs=(replace(actual, execution_receipt_verified=False),))
    selected, projected = project_selected_main_health(TARGET, MainEvidenceSnapshot(MAIN, True, (refused,)))
    assert selected.state is EvidenceState.FAILED and projected.health == "unknown"
    assert not projected.ordinary_admission_allowed


def test_composed_absence_custody_does_not_green_by_acknowledgment(tmp_path):
    from scripts.agent_os_remote_validation.main_health import project_selected_main_health
    from scripts.agent_os_remote_validation.main_recovery_custody import (
        DecisionCode, SQLiteRecoveryCustody, SubmissionOutcome, SubmissionReceipt,
        reserve_observed_main_recovery,
    )

    where = tmp_path / "trusted-store.sqlite"
    custody = SQLiteRecoveryCustody(where)

    def attempt(id, *runs, main=MAIN, complete=True):
        snap = MainEvidenceSnapshot(main, complete, runs)
        return reserve_observed_main_recovery(TARGET, snap, attempt_id=id, custody=custody)

    assert attempt("healthy", RUN).evidence.state is EvidenceState.SUCCESS
    assert attempt("stale", main="b" * 40).evidence.state is EvidenceState.UNKNOWN
    assert attempt("unknown", complete=False).evidence.state is EvidenceState.UNKNOWN
    assert attempt("wrong-ref", replace(RUN, ref="refs/heads/other")).evidence.state is EvidenceState.WRONG_ORIGIN
    assert attempt("queued", replace(DISPATCH, status="queued", jobs=())).evidence.state is EvidenceState.PENDING
    queued = attempt("queued-id", replace(DISPATCH, status="queued", jobs=()))
    assert queued.evidence.job_id is None
    assert not where.exists()
    won = attempt("one")
    assert won.code is DecisionCode.RESERVATION_ACQUIRED
    assert attempt("two").code is DecisionCode.RESERVATION_HELD
    ack = custody.record_receipt(SubmissionReceipt(won.key, "one", SubmissionOutcome.ACKNOWLEDGED, 43))
    assert ack.code is DecisionCode.SUBMISSION_RECORDED
    assert attempt("three").receipt.outcome is SubmissionOutcome.ACKNOWLEDGED
    _, health = project_selected_main_health(TARGET, MainEvidenceSnapshot(MAIN, True, ()))
    assert not health.ordinary_admission_allowed
    _, health = project_selected_main_health(TARGET, MainEvidenceSnapshot(MAIN, True, (RUN,)))
    assert health.ordinary_admission_allowed
