"""PR #4546: bounded, independent mutmut campaigns for concrete QA findings.

These campaigns exercise existing production behavior, not speculative P0/P2
features that have not been implemented. A survivor is never a verified kill.
"""
from scripts.quality_ci import mutmut_campaign as canonical

REPAIR = "agent_os_execution_service.ckr6_repair_review"
HISTORY = "agent_os_execution_service.pr_history_review"
TESTS = [
    "08_Tooling/agent-os-execution-service/tests/test_ckr6_repair_review.py",
    "08_Tooling/agent-os-execution-service/tests/test_pr_history_review.py",
]

# Disjoint by (module, function): each exact-head mutant belongs to one finding.
FINDINGS = {
    "f01-test-claims": {
        "targets": {REPAIR: ["_test_jobs", "_all_observed", "_verified_tests"],
                    HISTORY: ["_test_headline"]},
        "intent": "Claude F1: failed, pending, absent or unreadable tests cannot be called passed",
    },
    "f02-diff-integrity": {
        "targets": {REPAIR: ["_hunks", "_anchor", "_window", "_excerpt"]},
        "intent": "Claude F2: new/deleted-file hunk headers and real short excerpts remain valid",
    },
    "f03-missing-history": {
        "targets": {HISTORY: ["_patch_left_out", "_definitions", "_code_paths", "find_history"]},
        "intent": "Claude F3: omitted patches and unreadable prior sources cannot imply no history",
    },
    "f04-refresh-safety": {
        "targets": {HISTORY: ["_no_evidence", "publish_history_review", "wait_for_tests", "_require_read"]},
        "intent": "Claude F4: failed/stale refresh cannot erase a good comment or pass silently",
    },
    "f05-history-accuracy": {
        "targets": {HISTORY: ["_distinct", "_edits", "_spans", "_added_block"]},
        "intent": "Claude F5: moved lines and unrelated identically named methods are not matched",
    },
    "f06-privacy": {
        "targets": {REPAIR: ["_public", "_literal"],
                    HISTORY: ["_earlier_lines"]},
        "intent": "Claude F6: private text, secrets, carriage returns and unsafe excerpts fail closed",
    },
    "f07-independent-qa": {
        "targets": {REPAIR: ["_is_independent", "_review_line", "_reviewed_catalog"]},
        "intent": "Claude low: bot/non-independent review and unmerged lessons are not certified",
    },
    "f08-duplicate-publish": {
        "targets": {REPAIR: ["_posted_ids", "publish_review"]},
        "intent": "Claude low: same-head re-posting and races never silently claim uniqueness",
    },
    "f09-review-evidence": {
        "targets": {HISTORY: ["_ranked", "history_lines", "_change", "_build"]},
        "intent": "History review evidence rendering, bounded lookup and long paths",
    },
}

PREFIX = "ckr6-pr4546-"
CAMPAIGNS = {
    PREFIX + name: {
        "positive": {
            "targets": config["targets"], "tests": list(TESTS),
            "intent": config["intent"], "verify_killed": True,
        },
    }
    for name, config in FINDINGS.items()
}


def main():
    canonical.CAMPAIGNS.update(CAMPAIGNS)
    canonical.main()


if __name__ == "__main__":
    main()
