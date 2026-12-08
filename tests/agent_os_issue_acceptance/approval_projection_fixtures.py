"""Shared Scheduler handoff setup for approval and projection tests."""

from scripts.agent_os_issue_acceptance.scheduler_handoff import (
    HandoffCohort,
    SchedulerPlanningHandoff,
    compute_handoff_digest,
)


def planning_handoff_fixture(issue_id: str, **changes):
    payload = {
        "contract_version": "0.2.0",
        "planning_result_version": "0.1.0",
        "evaluator_commit_sha": ("d" * 40),
        "repository": "blummer92/agent-os",
        "base_branch": "main",
        "evaluated_repository_sha": ("a" * 40),
        "supplied_node_ids": [issue_id],
        "graph_digest": ("1" * 64),
        "planning_result_digest": ("2" * 64),
        "cohort_summaries": [
            {
                "node_ids": [issue_id],
                "classification": "parallel-candidate",
                "reason_codes": ["covered-no-deterministic-conflict"],
            }
        ],
        "planning_scope": "supplied-graph-only",
        "execution_authorized": False,
        "created_at": "2026-07-20T11:00:00Z",
        "handoff_digest": "0" * 64,
    }
    payload.update(changes)
    payload["handoff_digest"] = compute_handoff_digest(payload)
    return SchedulerPlanningHandoff(
        contract_version=payload["contract_version"],
        planning_result_version=payload["planning_result_version"],
        evaluator_commit_sha=payload["evaluator_commit_sha"],
        repository=payload["repository"],
        base_branch=payload["base_branch"],
        evaluated_repository_sha=payload["evaluated_repository_sha"],
        supplied_node_ids=tuple(payload["supplied_node_ids"]),
        graph_digest=payload["graph_digest"],
        planning_result_digest=payload["planning_result_digest"],
        cohort_summaries=tuple(
            HandoffCohort(**item) for item in payload["cohort_summaries"]
        ),
        created_at=payload["created_at"],
        handoff_digest=payload["handoff_digest"],
    )

