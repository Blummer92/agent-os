"""Protect the exact PR 4581 positive/negative mutation inventory."""
from pathlib import Path
from scripts.quality_ci import pr4581_codespaces_mutmut as scope


def test_targeted_campaign_binds_existing_canonical_runner():
    assert scope.CAMPAIGN_NAME == "pr4581-codespaces"
    assert scope.SERVICE == "08_Tooling/workflow-scheduler"
    pos = scope.CAMPAIGN["positive"]["targets"]
    neg = scope.CAMPAIGN["negative"]["targets"]
    assert pos and neg
    assert set(pos).isdisjoint(set(neg))
    assert "ingress_result_from_file" in pos["workflow_scheduler.governance.github_issue_comment_ingress"]
    assert "_valid_ingress" in neg["workflow_scheduler.governance.governed_resume_codespaces"]
    assert "_receipt_requires_reconciliation" in neg["workflow_scheduler.governance.governed_resume_codespaces"]
    for lane in ("positive", "negative"):
        assert scope.CAMPAIGN[lane]["verify_killed"] is True
        for test in scope.CAMPAIGN[lane]["tests"]:
            assert Path(test).is_file(), test
