from dataclasses import replace
import hashlib
import json

import pytest

from agent_os_execution_service.ckr6_github_bridge import (
    select_ckr6_result_comment,
)
from agent_os_execution_service.work_reconciliation_facade import (
    MainFirstAssessment,
    MainFirstCriterion,
    MainFirstRevision,
    check_main_first_dispatch,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_acceptance_criteria
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
from test_ckr6_result_consumption import _comment


@pytest.fixture
def dispatch_inputs():
    repo = "Blummer92/agent-os"
    body = "## Acceptance criteria\n\n- [ ] Validate the entry.\n- [ ] Report the error.\n"
    revision = MainFirstRevision(repo, 12, "a" * 40, issue_body_digest(body), "b" * 64)
    payload = {
        "operation": "issue-start",
        "repository": repo,
        "issue_number": 12,
        "status": "sufficient",
        "reason_codes": ["lesson-retrieval-required"],
        "selected_lesson_ids": ["LL-111"],
        "retrieval_required": True,
        "notion_read_performed": True,
        "substantial_hypothesis_admissible": True,
        "mutation_admissible": False,
        "execution_authorized": False,
        "github_writes_authorized": False,
        "merge_authorized": False,
        "closure_authorized": False,
        "side_effects_performed": False,
    }
    created = "2026-12-02T01:00:01Z"
    comment = _comment(
        payload, request_comment_id=51, comment_id=52, created_at=created,
        issue=12, repository=repo,
    )
    request_created_at = "2026-12-02T01:00:00Z"
    verified = select_ckr6_result_comment(
        (comment,),
        expected_request_comment_id=51,
        expected_request_created_at=request_created_at,
        expected_issue_number=12,
        expected_repository=repo,
        expected_operation="issue-start",
    )
    result_digest = hashlib.sha256(
        json.dumps(verified, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    criteria = tuple(
        MainFirstCriterion(c.identity, c.index == 1, "src/check.py:10", "positive", "negative")
        for c in parse_acceptance_criteria(body)
    )
    return {
        "assessment": MainFirstAssessment(revision, 51, result_digest, criteria),
        "current": revision,
        "issue_body": body,
        "request_comment_id": 51,
        "request_created_at": request_created_at,
        "issue_comments": (comment,),
        "comments_complete": True,
        "reconciliation_evidence": {
            "subject": "Report the missing error",
            "github_search_complete": True,
            "github_issue_evidence_current": True,
            "pr_lineage_evidence_current": True,
            "capability_registry_evidence_current": True,
            "lineage": [],
            "capabilities": [],
            "navigation_applicable": False,
            "navigation_evidence_current": False,
            "navigation_outcome": None,
        },
        "authorized_criteria": frozenset({criteria[1].identity}),
        "verify_current_evidence": lambda revision, evidence: frozenset({criteria[0].identity}),
    }


def test_narrows_to_authorized_unmet_criteria(dispatch_inputs):
    assert check_main_first_dispatch(**dispatch_inputs) == (
        "authorized-remainder", tuple(dispatch_inputs["authorized_criteria"])
    )


def test_no_dispatch_for_satisfied_main(dispatch_inputs):
    assessment = dispatch_inputs["assessment"]
    dispatch_inputs["assessment"] = replace(
        assessment, criteria=tuple(replace(c, satisfied=True) for c in assessment.criteria)
    )
    dispatch_inputs["verify_current_evidence"] = lambda revision, evidence: frozenset(
        criterion.identity for criterion in assessment.criteria
    )
    assert check_main_first_dispatch(**dispatch_inputs) == ("already-satisfied-on-main", ())

@pytest.mark.parametrize("verify", [None, lambda revision, evidence: None, lambda revision, evidence: frozenset()])
def test_dispatch_requires_independently_verified_current_evidence(dispatch_inputs, verify):
    dispatch_inputs["verify_current_evidence"] = verify
    assert check_main_first_dispatch(**dispatch_inputs) == ("needs-evidence", ())


@pytest.mark.parametrize("field,value", [
    ("main_sha", "c" * 40),
    ("issue_body_digest", "d" * 64),
    ("lineage_digest", "e" * 64),
])
def test_stale_bound_revision_blocks(dispatch_inputs, field, value):
    dispatch_inputs["current"] = replace(dispatch_inputs["current"], **{field: value})
    assert check_main_first_dispatch(**dispatch_inputs) == ("needs-evidence", ())


def test_incomplete_lineage_blocks(dispatch_inputs):
    dispatch_inputs["reconciliation_evidence"]["pr_lineage_evidence_current"] = False
    assert check_main_first_dispatch(**dispatch_inputs) == ("manual-review", ())


def test_active_work_routes_to_existing_reconciliation(dispatch_inputs):
    dispatch_inputs["reconciliation_evidence"]["lineage"] = [{
        "issue_number": 13, "state": "open", "match": "exact", "lifecycle_stage": "draft-pr",
    }]
    assert check_main_first_dispatch(**dispatch_inputs) == ("continue-current-work", ())


def test_untrusted_result_blocks(dispatch_inputs):
    dispatch_inputs["issue_comments"][0]["user"]["login"] = "untrusted"
    assert check_main_first_dispatch(**dispatch_inputs) == ("needs-evidence", ())


def test_missing_scope_blocks(dispatch_inputs):
    dispatch_inputs["authorized_criteria"] = frozenset()
    assert check_main_first_dispatch(**dispatch_inputs) == ("needs-owner-decision", ())


def test_missing_distinguishing_evidence_blocks(dispatch_inputs):
    assessment = dispatch_inputs["assessment"]
    dispatch_inputs["assessment"] = replace(
        assessment, criteria=(assessment.criteria[0], replace(
            assessment.criteria[1], distinguishing_check=""
        ))
    )
    assert check_main_first_dispatch(**dispatch_inputs) == ("needs-evidence", ())
