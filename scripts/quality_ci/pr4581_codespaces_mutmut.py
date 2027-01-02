"""PR 4581 - targeted real mutmut of Codespaces ingress and recovery.

Reuses the existing exact-head canonical mutmut runner and import guard.
Positive and negative lanes have disjoint production function targets.
"""
from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "08_Tooling/workflow-scheduler"
PACKAGE = "workflow_scheduler"
CAMPAIGN_NAME = "pr4581-codespaces"
TESTS = [
    SERVICE + "/tests/test_codespaces_first_route.py",
    SERVICE + "/tests/test_github_issue_comment_ingress.py",
    SERVICE + "/tests/test_governed_resume_codespaces.py",
    # The dev-validation suite checks physical source-tree packaging that
    # cannot be reproduced under the canonical mutmut scratch projection.
    # Run the whole suite separately as the real-source baseline in CI.
]
CAMPAIGN = {
    "positive": {
        "verify_killed": True,
        "targets": {
            PACKAGE + ".governance.codespaces_first_route": [
                "resolve_ingress_route", "_execute_route_cli", "main",
            ],
            PACKAGE + ".governance._json_evidence": ["write_json"],
            PACKAGE + ".governance.github_issue_comment_ingress": ["ingress_result_from_file"],
        },
        "tests": TESTS,
        "intent": "valid identities survive canonical JSON round-trip; exactly one qualified operation is selected and evidence bytes are stable",
    },
    "negative": {
        "verify_killed": True,
        "targets": {
            PACKAGE + ".governance.governed_resume_codespaces": [
                "_valid_ingress", "_verify_host_evidence",
                "_receipt_requires_reconciliation",
            ],
        },
        "tests": TESTS,
        "intent": "conflicting identity, forged digest, broken receipt and inconsistent terminal result cannot dispatch as verified completion",
    },
}


def bind():
    canonical.SERVICE = SERVICE
    canonical.PACKAGE = PACKAGE
    canonical.CAMPAIGNS[CAMPAIGN_NAME] = CAMPAIGN


def main():
    bind()
    canonical.main()


if __name__ == "__main__":
    main()
