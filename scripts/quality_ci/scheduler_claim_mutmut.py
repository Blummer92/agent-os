"""PR #4424: reuse the canonical isolated mutmut 3.10 runner for Scheduler.

No production provider, state write, or new mutation execution engine.
Both independent lanes target the same shared guard intentionally: it is
the only new function, and each lane must independently prove no survivors.
"""
from __future__ import annotations

from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "08_Tooling/workflow-scheduler"
MODULE = "workflow_scheduler.repository.sqlite_repository"
TARGET = "_holds_original_execution_claim"

_TESTS = [
    SERVICE + "/tests/test_executor_lease_contract.py",
]
# Opposite-polarity regression evidence is already parameterized in the
# same Scheduler claim test file, so neither lane omits denial cases.
CAMPAIGN = {
    "positive": {
        "targets": {MODULE: [TARGET]},
        "tests": list(_TESTS),
        "intent": "original RUNNING owner with matching token and lease remains admissible; "
                  "approved worker reservation and settlement still function",
    },
    "negative": {
        "targets": {MODULE: [TARGET]},
        "tests": [*_TESTS, SERVICE + "/tests/test_repository.py"],
        "intent": "wrong token, missing lease, terminal status or absent row refuse "
                  "without granting an external launch or terminal settlement",
    },
}

# The canonical harness takes package and source-root parameters as module
# constants. Configure those for this single Scheduler PR rather than
# copying its mutmut runner, reporter, or independently replayed oracles.
canonical.SERVICE = SERVICE
canonical.PACKAGE = "workflow_scheduler"
canonical.CAMPAIGNS["scheduler-4424-held-claim"] = CAMPAIGN


def main() -> None:
    canonical.main()


if __name__ == "__main__":
    main()
