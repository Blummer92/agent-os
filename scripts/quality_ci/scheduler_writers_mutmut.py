"""PR #4431: existing canonical isolated real mutmut runner for protected writers.

F06 challenge: the earlier 15 mutants targeted only the shared guard.
The lanes have DISJOINT mutation targets; each selected test suite contains
both granted and refused authority cases, so no writer is qualified by
positive-only passing. This does not claim a zero-survivor result in advance.
"""
from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "08_Tooling/workflow-scheduler"
MODULE = "workflow_scheduler.repository.sqlite_repository"
CAMPAIGN = {
    "positive": {
        "targets": {MODULE: [
            "SQLiteRepository.reserve_coding_worker_launch",
            "SQLiteRepository.record_coding_worker_guidance_launch",
        ]},
        "tests": [
            SERVICE + "/tests/test_executor_lease_contract.py",
            SERVICE + "/tests/test_scheduler_prelaunch_abort.py",
            SERVICE + "/tests/test_scheduler_combined_invariants.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_inputs.py",
        ],
        "intent": "reservation and guidance identity/lease/state invariants including grant and refusal",
    },
    "negative": {
        "targets": {MODULE: [
            "SQLiteRepository.settle_unconfirmed_execution",
        ]},
        "tests": [
            SERVICE + "/tests/test_executor_lease_contract.py",
            SERVICE + "/tests/test_repository.py",
            SERVICE + "/tests/test_scheduler_completion_audit_atomicity.py",
            SERVICE + "/tests/test_scheduler_writer_mutation_settlement.py",
        ],
        "intent": "settlement refuses wrong token, request, stale/ambiguous state and audit failure",
    },
}
canonical.SERVICE = SERVICE
canonical.PACKAGE = "workflow_scheduler"
canonical.CAMPAIGNS["scheduler-4431-writers"] = CAMPAIGN

def main():
    canonical.main()

if __name__ == "__main__":
    main()
