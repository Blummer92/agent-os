"""PR #4440: real mutmut over the code that fixes the independent QA findings.

The QA pinned to 0e105171 found wedge-class gaps in the chat-host refresh
route (F-01, F-02) and four P3 gaps (F-04 to F-07). These lanes mutate only
the functions that fix them. The positive lane holds the paths that accept,
resume or verify a refresh; the negative lane holds the paths that refuse,
skip or fail closed. Both lanes run all three refresh host test files.
Equivalent mutants are never counted as killed; any survivor is reported
with its full diff for owner review.

The canonical harness keeps its module-level SERVICE and PACKAGE; they are
switched to this repository-root package only when this file runs as the
CLI, so importing it (for example from its tests) changes nothing else.
"""
from scripts.quality_ci import mutmut_campaign as canonical

SERVICE = "."
PACKAGE = "scripts.agent_os_issue_labels"
HOST = PACKAGE + ".pr_branch_refresh_host"
CHAT = PACKAGE + ".pr_branch_refresh_chat_host"
MCP = PACKAGE + ".pr_branch_refresh_mcp_host"
TESTS = [
    "tests/agent_os_issue_labels/test_pr_branch_refresh_host.py",
    "tests/agent_os_issue_labels/test_pr_branch_refresh_chat_host.py",
    "tests/agent_os_issue_labels/test_pr_branch_refresh_mcp_host.py",
]
CAMPAIGN_NAME = "refresh-4440-findings"
CAMPAIGN = {
    "positive": {
        "targets": {
            HOST: [
                "_recorded_decision", "_submit", "_trigger_after",
                "_releases_lane", "_applicable", "submit_refresh_batch",
            ],
            CHAT: ["_resolve_uncertain_trigger", "approve_refresh_from_chat"],
        },
        "tests": list(TESTS),
        "intent": ("same-turn replay resumes only the trigger, recorded decisions are named exactly, "
                   "a terminal receipt frees the issue lane, and a landed but unconfirmed trigger "
                   "is decided by receipt correlation"),
    },
    "negative": {
        "targets": {
            HOST: ["_conversation_evidence", "_bound"],
            CHAT: ["_matching_receipts", "_reconcile_uncertain_approval"],
            MCP: ["McpRefreshBinding._repo_id"],
        },
        "tests": list(TESTS),
        "intent": ("malformed or misbound trusted records refuse with a reason, older or foreign bot "
                   "receipts are skipped while newer garbage fails closed, an unproven approval stays "
                   "unreconciled, and a repo id contradicting its full_name raises"),
    },
}


def main():
    canonical.SERVICE = SERVICE
    canonical.PACKAGE = PACKAGE
    canonical.CAMPAIGNS[CAMPAIGN_NAME] = CAMPAIGN
    canonical.main()


if __name__ == "__main__":
    main()
