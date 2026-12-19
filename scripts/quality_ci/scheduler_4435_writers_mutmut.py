"""PR #4435: real mutmut over the protected writers this PR changed (F06).

Independent QA found that the earlier 392-target campaign predates the
guidance SQL, release guard and settlement changes. These lanes mutate the
current writers only. Each lane's tests contain both granted and refused
authority cases. Equivalent mutants are never counted as killed; any
survivor is reported with its full diff for owner review.
"""
from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "08_Tooling/workflow-scheduler"
MODULE = "workflow_scheduler.repository.sqlite_repository"
CAMPAIGN = {
    "positive": {
        "targets": {MODULE: [
            "SQLiteRepository.record_coding_worker_guidance_launch",
            "SQLiteRepository.authorize_coding_worker_provider_dispatch",
            "SQLiteRepository.recover_stranded_coding_worker_claim",
        ]},
        "tests": [
            SERVICE + "/tests/test_scheduler_qa4435_residual_repairs.py",
            SERVICE + "/tests/test_scheduler_muse_qa_residuals.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_inputs.py",
            SERVICE + "/tests/test_executor_lease_contract.py",
        ],
        "intent": "guidance parent fence, one-shot dispatch authorization and attested recovery, granted and refused",
    },
    "negative": {
        "targets": {MODULE: [
            "SQLiteRepository.update_claimed_task",
            "SQLiteRepository._validate_transition_audits",
        ]},
        "tests": [
            SERVICE + "/tests/test_scheduler_qa4435_residual_repairs.py",
            SERVICE + "/tests/test_scheduler_f07_all_settlements_atomic.py",
            SERVICE + "/tests/test_scheduler_completion_audit_atomicity.py",
            # test_executor_lease_contract.py is not used here: its call-time
            # imports do not survive mutmut's in-process pytest reruns once
            # Executor settlement (update_claimed_task) is a target.
            SERVICE + "/tests/test_audit_persistence.py",
            SERVICE + "/tests/test_atomic_execution_claim.py",
        ],
        "intent": "claimed settlement refuses forged, duplicate or reordered audits and rolls back on audit failure",
    },
}
canonical.SERVICE = SERVICE
canonical.PACKAGE = "workflow_scheduler"
canonical.CAMPAIGNS["scheduler-4435-writers"] = CAMPAIGN


def main():
    canonical.main()


if __name__ == "__main__":
    main()
