"""PR #4435: real mutmut over the protected writers this PR changed (F06).

Independent QA found that the earlier 392-target campaign predates the
guidance SQL, release guard and settlement changes. These lanes mutate the
current writers only. PR #4437 QA Q-06: the launch reservation and the
unconfirmed settlement writers (previously targeted only by the inert
#4431 lane) and the prearmed claim's holder binding are folded in here. Each lane's tests contain both granted and refused
authority cases. Equivalent mutants are never counted as killed; any
survivor is reported with its full diff for owner review.
"""
from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "08_Tooling/workflow-scheduler"
PACKAGE = "workflow_scheduler"
CAMPAIGN_NAME = "scheduler-4435-writers"
MODULE = "workflow_scheduler.repository.sqlite_repository"
CAMPAIGN = {
    "positive": {
        "targets": {MODULE: [
            "SQLiteRepository.record_coding_worker_guidance_launch",
            "SQLiteRepository.authorize_coding_worker_provider_dispatch",
            "SQLiteRepository._claim_of_terminated_holder",
            "SQLiteRepository._audit_claim_blocked",
            "SQLiteRepository.recover_stranded_coding_worker_claim",
            "SQLiteRepository.quarantine_unreceipted_coding_worker_claim",
            "SQLiteRepository.coding_worker_provider_dispatch_authorized",
            "SQLiteRepository.read_unconfirmed_coding_worker_claim",
            "SQLiteRepository.has_unconfirmed_execution_claim",
            "SQLiteRepository.abort_unlaunched_coding_worker_claim",
            "SQLiteRepository.reserve_coding_worker_launch",
        ]},
        # test_executor_lease_contract.py is left out of both lanes: its
        # call-time imports do not survive mutmut's in-process reruns.
        "tests": [
            SERVICE + "/tests/test_scheduler_qa4435_residual_repairs.py",
            SERVICE + "/tests/test_scheduler_4435_writer_survivors.py",
            SERVICE + "/tests/test_scheduler_claim_quarantine.py",
            SERVICE + "/tests/test_scheduler_muse_qa_residuals.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_inputs.py",
            SERVICE + "/tests/test_scheduler_prelaunch_abort.py",
            SERVICE + "/tests/test_scheduler_muse_f05_alias_siblings.py",
            SERVICE + "/tests/test_scheduler_combined_invariants.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_settlement.py",
        ],
        "intent": ("launch reservation, guidance parent fence, one-shot dispatch authorization, attested recovery "
                   "and the protected claim readers and abort, granted and refused"),
    },
    "negative": {
        "targets": {MODULE: [
            "SQLiteRepository.update_claimed_task",
            "SQLiteRepository._validate_transition_audits",
            "SQLiteRepository.update_task",
            "SQLiteRepository.release_execution_claim",
            "SQLiteRepository.settle_unconfirmed_execution",
            "SQLiteRepository.try_claim_execution",
            "SQLiteRepository.try_decide_pending_approval",
            "SQLiteRepository.update_workflow",
        ]},
        "tests": [
            SERVICE + "/tests/test_scheduler_qa4435_residual_repairs.py",
            SERVICE + "/tests/test_scheduler_4435_writer_survivors.py",
            SERVICE + "/tests/test_scheduler_f07_all_settlements_atomic.py",
            SERVICE + "/tests/test_scheduler_completion_audit_atomicity.py",
            SERVICE + "/tests/test_audit_persistence.py",
            SERVICE + "/tests/test_atomic_execution_claim.py",
            SERVICE + "/tests/test_scheduler_write_transaction.py",
            SERVICE + "/tests/test_repository.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_settlement.py",
            SERVICE + "/tests/test_scheduler_qa4437_operator_atomicity.py",
            SERVICE + "/tests/test_scheduler_qa4437_writer_survivors.py",
            SERVICE + "/tests/test_approvals.py",
            SERVICE + "/tests/test_recovery_and_transitions.py",
        ],
        "intent": ("operator decisions and workflow cancel commit with their audit, "
                   "unconfirmed settlement only after a committed dispatch authorization, "
                   "single-winner claim with its holder binding, claimed and unclaimed settlement refuse forged, duplicate or reordered audits, "
                   "roll back on audit failure, and release only claims with no recovery marker"),
    },
}


def bind():
    """Point the canonical harness at this campaign; called only by the CLI.

    Binding at import leaked into every test module that shares a pytest
    process with tests/quality_ci/test_mutmut_campaign.py.
    """
    canonical.SERVICE = SERVICE
    canonical.PACKAGE = PACKAGE
    canonical.CAMPAIGNS[CAMPAIGN_NAME] = CAMPAIGN


def main():
    bind()
    canonical.main()


if __name__ == "__main__":
    main()
