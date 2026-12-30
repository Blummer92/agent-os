from __future__ import annotations

import inspect
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_os_execution_service import host_github_read_transport, mcp_server
from agent_os_execution_service.lesson_reader_composition import LESSONS_LEARNED_DATA_SOURCE_ENV
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

_DRAFT_BODY = "assignment_goal: draft-pr-delivery\n"
_DRAFT_DIGEST = issue_body_digest(_DRAFT_BODY)
_NO_PR_BODY = "## Acceptance criteria\n- [ ] diagnostic packet\n- [ ] live host mutation\n"


def _no_pr_evidence(issue: int, body: str) -> dict[str, object]:
    """Canonical no-PR binding (#2607): repository packet met, external step residual."""
    entries = parse_criteria_section(body)
    return {
        "current_issue_body_digest": issue_body_digest(body),
        "satisfaction": {
            "repository": "Blummer92/agent-os",
            "issue_number": issue,
            "issue_body_digest": issue_body_digest(body),
            "status": "incomplete",
            "criteria": [
                {
                    "index": entry.index,
                    "identity": entry.identity,
                    "disposition": state,
                    "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
                    "evidence": ["criterion-source-observation"],
                }
                for entry, state in zip(entries, ("satisfied", "unsatisfied"))
            ],
        },
    }


@pytest.fixture
def read_draft_assignment(monkeypatch):
    calls = []

    class Reader:
        def get_issue(self, repository, number):
            calls.append((repository, number))
            return SingleIssueTransportResult(
                outcome=SingleIssueTransportOutcome.OK,
                item={"number": number, "body": _NO_PR_BODY if number == 1386 else _DRAFT_BODY},
            )

    monkeypatch.setattr(
        host_github_read_transport, "build_host_github_read_transport_from_environment", Reader
    )
    return calls

EXPECTED_TOOLS = frozenset(
    {
        "bind_agent_os_request_interpretation_tool",
        "plan_connected_issue_creation_tool",
        "reconcile_agent_os_proposed_work_tool",
        "plan_agent_os_continuation_tool",
        "admit_agent_os_primary_pr_creation_tool",
        "admit_agent_os_primary_pr_edit_tool",
        "admit_agent_os_batch_pr_packaging_tool",
        "activate_agent_os_issue_start_lessons_tool",
        "activate_agent_os_failed_repair_tool",
        "admit_agent_os_failed_repair_tool",
        "consume_agent_os_ckr6_result_tool",
        "admit_agent_os_ready_for_review_tool",
        "verify_agent_os_ready_admission_receipt_tool",
        "evaluate_agent_os_provisional_ready_reconciliation_tool",
        "classify_agent_os_mission_completion_tool",
        "classify_agent_os_issue_batch_completion_tool",
        "classify_agent_os_investigation_completion_tool",
        "classify_agent_os_continuation_tool",
        "classify_agent_os_bulk_repair_continuation_tool",
        "admit_agent_os_issue_comment_mutation_tool",
        "project_agent_os_lane_post_pr_issue_reconciliation_tool",
        "admit_agent_os_issue_closure_tool",
        "verify_agent_os_issue_closure_admission_tool",
    }
)


def test_mcp_server_exposes_only_bounded_agent_os_tools() -> None:
    # Profile tests can trim the process-wide registry. Recreate the checkout's
    # import order in a fresh interpreter and reject any stale installed copy.
    probe = """
import asyncio
import json
from pathlib import Path
import sys

sys.path[:] = json.load(sys.stdin)
from agent_os_execution_service import mcp_server
if Path(mcp_server.__file__).resolve() != Path(sys.argv[1]).resolve():
    raise RuntimeError("MCP probe loaded a different server module")
print(json.dumps([tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())]))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, mcp_server.__file__],
        input=json.dumps(sys.path),
        text=True,
        stdout=subprocess.PIPE,
        check=True,
        timeout=30,
    )
    served = json.loads(result.stdout)
    exposed = set(served)
    assert exposed == EXPECTED_TOOLS, (
        "MCP tool surface drifted; "
        f"added={sorted(exposed - EXPECTED_TOOLS)} removed={sorted(EXPECTED_TOOLS - exposed)}"
    )
    assert len(served) == len(exposed)


def test_mcp_server_contains_no_execution_or_store_primitives() -> None:
    source = inspect.getsource(mcp_server)
    forbidden = (
        "subprocess",
        "os.system",
        "checkpoint_store",
        "handoff_store",
        "PyGithub",
        "requests.",
        "run_authorized_validation",
        "activate_first_publication",
        "run_governed",
    )
    for token in forbidden:
        assert token not in source




def test_2981_mcp_tool_exposes_pr_delivery_requirement(read_draft_assignment) -> None:
    result = mcp_server.classify_agent_os_mission_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2981,
        assignment_goal="draft-pr-delivery",
        current_issue_body_digest=_DRAFT_DIGEST,
        branch_exists=True,
        implementation_commit_count=1,
        draft_pr_exists=False,
        canonical_pr_readback_verified=False,
        capable_route_available=True,
        subordinate_writes_only=False,
        implementation_pr_required=True,
    )
    assert result["completion_admissible"] is False
    assert result["reason_codes"] == ["draft-pr-not-proven", "required-implementation-pr-not-proven"]
    assert read_draft_assignment == [("Blummer92/agent-os", 2981)]
    assert result["agent_os_continuation"]["terminal"] is False

def _request_interpretation_payload() -> dict[str, object]:
    import hashlib
    raw = "work on #2821"
    return {
        "schema_name": "request-interpretation",
        "contract_version": "request-interpretation-v1",
        "record_revision": 1,
        "observed_at": "2026-09-23T12:00:00Z",
        "interpreter_id": "chatgpt-orchestrator",
        "raw_input_digest": hashlib.sha256(raw.encode()).hexdigest(),
        "instruction_origin": "direct-user",
        "action": "implement",
        "requested_effect": "mutate",
        "continuation_mode": "new",
        "target": {"system": "github", "resource_kind": "issue", "repository": "Blummer92/agent-os", "resource_id": "2821"},
        "requested_outputs": [],
        "constraints": [],
        "reason_codes": [],
        "evidence_references": [],
    }


def test_request_binding_produces_stable_non_authorizing_identity_before_dispatch() -> None:
    first = mcp_server.bind_agent_os_request_interpretation_tool(_request_interpretation_payload())
    second = mcp_server.bind_agent_os_request_interpretation_tool(_request_interpretation_payload())
    assert first["status"] == "valid"
    assert first["dispatch_admitted"] is True
    assert first["record_id"] == second["record_id"]
    assert first["raw_input_digest"] == second["raw_input_digest"]
    assert first["execution_authorized"] is False
    assert first["github_writes_authorized"] is False
    assert first["side_effects_performed"] is False


def test_request_binding_fails_closed_before_dispatch_for_ambiguous_input() -> None:
    payload = _request_interpretation_payload()
    payload["action"] = "unknown"
    result = mcp_server.bind_agent_os_request_interpretation_tool(payload)
    assert result["status"] == "manual-review-required"
    assert result["dispatch_admitted"] is False
    assert result["record_id"] is not None
    assert "action.ambiguous" in result["details"]


def _image_generation_request(
    *,
    include_chair: bool,
    duplicate_chair: bool = False,
) -> dict[str, object]:
    payload = _request_interpretation_payload()
    payload["action"] = "generate"
    payload["requested_effect"] = "propose"
    payload["constraints"] = [{"name": "image-reference-id", "value": "IMG_2116"}]
    references = [
        {
            "system": "google-drive",
            "stable_id": "prior-handoff-infographic",
            "exact_location": "drive-file-stale",
            "verification_evidence": "sha256-stale",
        }
    ]
    if include_chair:
        references.append(
            {
                "system": "google-drive",
                "stable_id": "IMG_2116",
                "exact_location": "drive-file-chair",
                "verification_evidence": "sha256-chair-current",
            }
        )
    if duplicate_chair:
        references.append(
            {
                "system": "google-drive",
                "stable_id": "IMG_2116",
                "exact_location": "drive-file-chair-duplicate",
                "verification_evidence": "sha256-chair-duplicate",
            }
        )
    payload["evidence_references"] = references
    return payload


def test_2966_connected_request_binding_selects_exact_current_image_reference() -> None:
    result = mcp_server.bind_agent_os_request_interpretation_tool(
        _image_generation_request(include_chair=True)
    )
    assert result["status"] == "valid"
    assert result["dispatch_admitted"] is True
    assert result["details"] == []
    assert result["execution_authorized"] is False
    assert result["side_effects_performed"] is False


def test_2966_connected_request_binding_blocks_missing_current_image_reference() -> None:
    result = mcp_server.bind_agent_os_request_interpretation_tool(
        _image_generation_request(include_chair=False)
    )
    assert result["status"] == "valid"
    assert result["dispatch_admitted"] is False
    assert result["details"] == ["image-reference.missing"]


def test_2966_connected_request_binding_blocks_ambiguous_current_image_reference() -> None:
    result = mcp_server.bind_agent_os_request_interpretation_tool(
        _image_generation_request(include_chair=True, duplicate_chair=True)
    )
    assert result["status"] == "valid"
    assert result["dispatch_admitted"] is False
    assert result["details"] == ["image-reference.multiple"]


CONNECTED_ISSUE_BODY = """### Issue tier

tier:1-standard-implementation

### Primary owner

owner:github-service-agent

### Readiness candidate

status:ready

### Work type

type:bug

### Source of truth

GitHub

### External write boundary

no-external-write

### Prior scope, duplicate, and supersession review

Reviewed current canonical owners and bounded duplicate/supersession evidence.
"""


def test_connected_issue_creation_tool_passes_distinct_bug_admission() -> None:
    result = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=CONNECTED_ISSUE_BODY,
        duplicate_review_disposition="NEW_DISTINCT_BUG",
        candidate_enumeration_complete=True,
    )
    assert result["create_allowed"] is True
    assert result["next_operation"] == "create-then-canonical-readback-and-converge"
    assert result["duplicate_review_disposition"] == "NEW_DISTINCT_BUG"
    assert result["implementation_authorized"] is False
    assert result["merge_authorized"] is False
    assert result["closure_authorized"] is False
    assert result["external_write_authorized"] is False
    assert result["create_response_terminal"] is False
    assert result["post_create_readback_required"] is True
    assert result["post_create_reconciliation_required_on_mismatch"] is True
    assert result["terminal_success_requires_label_convergence"] is True


def test_connected_issue_creation_tool_passes_existing_owner_admission() -> None:
    recurrence = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=CONNECTED_ISSUE_BODY,
        duplicate_review_disposition="RECURRENCE_EXISTING_OWNER",
        canonical_issue_number=2438,
        candidate_evidence=[
            {
                "issue_number": 2438,
                "state": "open",
                "objective_evidence": "candidate objective inspected",
                "causal_seam_evidence": "candidate causal seam inspected",
                "acceptance_evidence": "candidate acceptance inspected",
                "boundary_evidence": "candidate boundary inspected",
                "comparison_outcome": "recurrence",
            }
        ],
        candidate_enumeration_complete=True,
    )
    duplicate = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=CONNECTED_ISSUE_BODY,
        duplicate_review_disposition="DUPLICATE_EXISTING_OWNER",
        canonical_issue_number=2438,
        candidate_evidence=[
            {
                "issue_number": 2438,
                "state": "open",
                "objective_evidence": "candidate objective inspected",
                "causal_seam_evidence": "candidate causal seam inspected",
                "acceptance_evidence": "candidate acceptance inspected",
                "boundary_evidence": "candidate boundary inspected",
                "comparison_outcome": "duplicate",
            }
        ],
        candidate_enumeration_complete=True,
    )
    assert recurrence["create_allowed"] is False
    assert recurrence["canonical_issue_number"] == 2438
    assert recurrence["next_operation"] == "append-recurrence-evidence-to-canonical-issue"
    assert duplicate["create_allowed"] is False
    assert duplicate["canonical_issue_number"] == 2438
    assert duplicate["next_operation"] == "reuse-canonical-issue-no-create"


def test_connected_issue_creation_tool_passes_focused_successor_evidence() -> None:
    result = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=CONNECTED_ISSUE_BODY,
        duplicate_review_disposition="FOCUSED_SUCCESSOR",
        canonical_issue_number=2438,
        candidate_evidence=[
            {
                "issue_number": 2438,
                "state": "open",
                "objective_evidence": "candidate objective inspected",
                "causal_seam_evidence": "candidate causal seam inspected",
                "acceptance_evidence": "candidate acceptance inspected",
                "boundary_evidence": "candidate boundary inspected",
                "comparison_outcome": "distinct",
            }
        ],
        candidate_enumeration_complete=True,
        distinct_repair_seam=True,
    )
    assert result["create_allowed"] is True
    assert result["duplicate_review_disposition"] == "FOCUSED_SUCCESSOR"


def test_connected_issue_creation_tool_missing_admission_fails_closed() -> None:
    result = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=CONNECTED_ISSUE_BODY,
    )
    assert result["create_allowed"] is False
    assert result["duplicate_review_disposition"] == "MANUAL_REVIEW"
    assert result["next_operation"] == "manual-review-duplicate-admission-required"


# #3092 regression at the real host-consumed boundary: a #3088/#3412-shaped
# free-form host body (no canonical tiered metadata) must come back as a
# governed manual-review denial -- never as a raised tool error the host can
# route around by creating natively with labels omitted.
FREEFORM_HOST_BODY_3092 = """## Observed reproduction (2026-10-08)
The user requested `Work on 3361`. The flow fetched the correct open issue
but focused on a historical dependency, reported it resolved, and stopped
without implementing the selected work.

## Expected behavior
Preserve the explicitly selected canonical issue through all dependency checks.

## Actual behavior
Dependency verification became the final outcome. No implementation was produced.
"""


def test_3092_connected_issue_creation_tool_denies_freeform_body_without_raising() -> None:
    result = mcp_server.plan_connected_issue_creation_tool(
        repository="Blummer92/agent-os",
        issue_body=FREEFORM_HOST_BODY_3092,
    )
    assert result["create_allowed"] is False
    assert result["duplicate_review_disposition"] == "MANUAL_REVIEW"
    assert result["next_operation"] == "manual-review-duplicate-admission-required"
    assert result["proposed_labels"] == []
    assert result["required_managed_label_readback"] == []
    assert result["post_create_readback_required"] is False
    assert result["post_create_reconciliation_required_on_mismatch"] is False
    assert result["terminal_success_requires_label_convergence"] is False
    assert result["side_effects_performed"] is False


PR_TEMPLATE_3722 = (Path(__file__).resolve().parents[3] / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")


def _admit_3722(title: str, body: str) -> dict:
    return mcp_server.admit_agent_os_primary_pr_creation_tool(
        issue_number=4531, pull_request_title=title, pull_request_body=body,
        issue_open=True, evidence_current=True, active_primary_prs=[],
        changed_files=1, in_scope_changed_files=1,
    )


def test_primary_pr_creation_tool_admits_text_linked_to_the_admitted_issue() -> None:
    result = _admit_3722("Runtime slices", PR_TEMPLATE_3722.replace("#N", "#4531"))
    assert result["creation_admitted"] is True
    assert result["github_writes_authorized"] is False


@pytest.mark.parametrize(("title", "body", "reason"), [
    ("Feat/runtime slices 1 3 2", PR_TEMPLATE_3722, "ckr6-issue-link-missing"),
    ("t", "Part of #4531\nPart of #1", "ckr6-issue-link-ambiguous"),
    ("t", "Part of #1", "primary-pr.link-target-mismatch"),
    ("Fixes #1", "Part of #4531", "primary-pr.closing-reference-conflict"),
])
def test_primary_pr_creation_tool_refuses_unlinked_text(title: str, body: str, reason: str) -> None:
    result = _admit_3722(title, body)
    assert result["creation_admitted"] is False
    assert result["reason_codes"] == [reason]


def test_primary_pr_creation_tool_reuses_single_existing_pr() -> None:
    result = mcp_server.admit_agent_os_primary_pr_creation_tool(
        issue_number=2609,
        pull_request_title="Fixture change",
        pull_request_body="Part of #2609\n\nNon-closing: #2609\n",
        issue_open=True,
        evidence_current=True,
        changed_files=1,
        in_scope_changed_files=1,
        active_primary_prs=[
            {
                "pull_request_number": 2610,
                "branch": "agent/2609-open-only-bug-candidates",
                "head_sha": "a" * 40,
            }
        ],
    )
    assert result["action"] == "reuse-existing-primary-pr"
    assert result["creation_admitted"] is False
    assert result["existing_pull_request_number"] == 2610
    assert result["github_writes_authorized"] is False





def test_primary_pr_creation_tool_rejects_zero_net_diff() -> None:
    result = mcp_server.admit_agent_os_primary_pr_creation_tool(
        issue_number=2593,
        pull_request_title="Fixture change",
        pull_request_body="Part of #2593\n\nNon-closing: #2593\n",
        issue_open=True,
        evidence_current=True,
        active_primary_prs=[],
        changed_files=0,
        in_scope_changed_files=0,
    )
    assert result["action"] == "manual-reconciliation"
    assert result["creation_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.empty-implementation-diff"]


def test_primary_pr_creation_tool_fails_closed_for_existing_branch_without_pr() -> None:
    result = mcp_server.admit_agent_os_primary_pr_creation_tool(
        issue_number=2612,
        pull_request_title="Fixture change",
        pull_request_body="Part of #2612\n\nNon-closing: #2612\n",
        issue_open=True,
        evidence_current=True,
        changed_files=1,
        in_scope_changed_files=1,
        active_primary_prs=[],
        branch_exists=True,
    )
    assert result["action"] == "manual-reconciliation"
    assert result["creation_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.branch-without-active-pr"]
    assert result["github_writes_authorized"] is False


def test_primary_pr_creation_tool_fails_closed_on_2609_duplicate_reproduction() -> None:
    result = mcp_server.admit_agent_os_primary_pr_creation_tool(
        issue_number=2609,
        pull_request_title="Fixture change",
        pull_request_body="Part of #2609\n\nNon-closing: #2609\n",
        issue_open=True,
        evidence_current=True,
        changed_files=1,
        in_scope_changed_files=1,
        active_primary_prs=[
            {
                "pull_request_number": 2610,
                "branch": "agent/2609-open-only-bug-candidates",
                "head_sha": "a" * 40,
            },
            {
                "pull_request_number": 2611,
                "branch": "agent/2609-open-only-bug-selection",
                "head_sha": "b" * 40,
            },
        ],
    )
    assert result["action"] == "manual-reconciliation"
    assert result["creation_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.multiple-active"]
    assert result["github_writes_authorized"] is False


def test_2447_batch_packaging_tool_rejects_a_second_execution_wave() -> None:
    """#2688-#2695 reproduction, through the real creation-admission call path."""
    first_wave = mcp_server.admit_agent_os_batch_pr_packaging_tool(
        issue_evidence=[
            {
                "issue_number": 2688,
                "issue_open": True,
                "objective_ref": "objective/lp4-zero-comparable-runs",
                "changed_files": 1,
                "in_scope_changed_files": 1,
                "active_primary_prs": [],
                "proposed_title": "Fixture change",
                "proposed_body": "Part of #2688",
            }
        ],
        evidence_current=True,
    )
    assert first_wave["packaging_admitted"] is True
    assert first_wave["per_issue"][0]["action"] == "create-primary-pr"

    second_wave = mcp_server.admit_agent_os_batch_pr_packaging_tool(
        issue_evidence=[
            {
                "issue_number": 2688,
                "issue_open": True,
                "objective_ref": "objective/lp4-zero-comparable-runs",
                "changed_files": 1,
                "in_scope_changed_files": 1,
                "active_primary_prs": [
                    {
                        "pull_request_number": 2703,
                        "branch": "agent/2688-lp-fix",
                        "head_sha": "6" * 40,
                    }
                ],
            }
        ],
        evidence_current=True,
    )
    assert second_wave["packaging_admitted"] is False
    assert second_wave["per_issue"][0]["action"] == "reuse-existing-primary-pr"
    assert second_wave["per_issue"][0]["existing_pull_request_number"] == 2703
    assert second_wave["github_writes_authorized"] is False


def test_2447_batch_packaging_tool_keeps_independent_issues_on_separate_prs() -> None:
    result = mcp_server.admit_agent_os_batch_pr_packaging_tool(
        issue_evidence=[
            {
                "issue_number": 2442,
                "issue_open": True,
                "objective_ref": "objective/candidate-packet-identity",
                "changed_files": 1,
                "in_scope_changed_files": 1,
                "active_primary_prs": [],
                "proposed_title": "Fixture change",
                "proposed_body": "Part of #2442",
            },
            {
                "issue_number": 2443,
                "issue_open": True,
                "objective_ref": "objective/candidate-packet-transport",
                "changed_files": 1,
                "in_scope_changed_files": 1,
                "active_primary_prs": [],
                "proposed_title": "Fixture change",
                "proposed_body": "Part of #2443",
            },
        ],
        evidence_current=True,
    )
    assert result["packaging_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.independent-issues-require-separate-prs"]
    assert [item["action"] for item in result["per_issue"]] == [
        "create-primary-pr",
        "create-primary-pr",
    ]


def test_unbound_current_surface_is_projected_without_claiming_source_unavailable(monkeypatch) -> None:
    monkeypatch.delenv(LESSONS_LEARNED_DATA_SOURCE_ENV, raising=False)
    execute_read, status, reason, source_unavailable = mcp_server._lesson_route(None)
    assert execute_read is None
    assert status == "current-surface-unbound"
    assert reason == "connector-surface-unavailable"
    assert source_unavailable is False


def test_diagnostic_rows_do_not_depend_on_current_surface_binding(monkeypatch) -> None:
    monkeypatch.delenv(LESSONS_LEARNED_DATA_SOURCE_ENV, raising=False)
    execute_read, status, reason, source_unavailable = mcp_server._lesson_route([{"id": "fixture"}])
    assert execute_read is not None
    # Well-formed terminal page: the override must satisfy the orchestrator's
    # pagination mandate (has_more + next_cursor), not just return raw rows.
    assert execute_read({}) == {"results": [{"id": "fixture"}], "has_more": False, "next_cursor": None}
    assert status == "diagnostic-override"
    assert reason == "diagnostic-lesson-rows"
    assert source_unavailable is False


def test_2781_not_needed_issue_start_requires_a_completed_lesson_route(monkeypatch) -> None:
    calls = []

    class Route:
        status = type("Status", (), {"value": "configured-canonical-reader"})()
        reason_code = "configured-canonical-reader"
        canonical_source_unavailable = False

        @staticmethod
        def execute_read(query):
            calls.append("read")
            return {"results": [], "has_more": False}

    monkeypatch.setattr(
        mcp_server, "resolve_lesson_read_route",
        lambda: calls.append("resolved") or Route(),
    )
    result = mcp_server.activate_agent_os_issue_start_lessons_tool(
        repository="Blummer92/agent-os",
        issue_number=2781,
        task_reference="issue:#2781",
        specialized_knowledge_required=False,
    )

    assert calls == ["resolved", "read"]
    assert result["lesson_retrieval_status"] == "not-needed"
    assert result["lesson_read_route_status"] == "configured-canonical-reader"
    assert result["lesson_read_route_reason_code"] == "configured-canonical-reader"
    assert result["substantial_hypothesis_admissible"] is True


def test_2781_required_issue_start_resolves_lesson_route_once(monkeypatch) -> None:
    calls = []

    class Route:
        status = type("Status", (), {"value": "configured-canonical-reader"})()
        reason_code = "configured-canonical-reader"
        canonical_source_unavailable = False

        @staticmethod
        def execute_read(_query):
            return {"results": []}

    monkeypatch.setattr(
        mcp_server,
        "resolve_lesson_read_route",
        lambda: calls.append("resolved") or Route(),
    )

    result = mcp_server.activate_agent_os_issue_start_lessons_tool(
        repository="Blummer92/agent-os",
        issue_number=2781,
        task_reference="issue:#2781",
        specialized_knowledge_required=True,
    )

    assert calls == ["resolved"]
    assert result["lesson_read_route_status"] == "configured-canonical-reader"


def test_issue_batch_completion_tool_requires_pr_or_explicit_no_pr_terminal_proof(
    read_draft_assignment,
) -> None:
    result = mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2607,
        lane_evidence=[
            {
                "issue_number": 2600,
                "assignment_goal": "draft-pr-delivery",
                "current_issue_body_digest": _DRAFT_DIGEST,
                "current_state": "open-ready",
                "repository_gap": "yes",
                "implementation_authorized": True,
                "pr_required": "yes",
                "pr_number": 2606,
                "remaining_owner": "GitHub Service Agent",
                "branch_exists": True,
                "implementation_commit_count": 1,
                "draft_pr_exists": True,
                "canonical_pr_readback_verified": True,
                "canonical_pr_readback_binding": "readback-digest:canonical-pr:2600",
                "capable_route_available": True,
                "subordinate_writes_only": False,
            },
            {
                "issue_number": 1386,
                "current_state": "open-external-boundary",
                "repository_gap": "no",
                "implementation_authorized": False,
                "pr_required": "no",
                "no_pr_reason": "external-only",
                "canonical_no_pr_evidence_verified": True,
                "remaining_owner": "ChatGPT Orchestrator",
                **_no_pr_evidence(1386, _NO_PR_BODY),
            },
        ],
    )
    assert read_draft_assignment == [("Blummer92/agent-os", 2600), ("Blummer92/agent-os", 1386)]
    assert result["terminal"] is True
    assert result["unfinished_issue_numbers"] == []
    assert result["reason_codes"] == ["all-selected-lanes-terminal", "no-pr-residual-criteria-remain"]
    assert result["residual_criteria_issue_numbers"] == [1386]
    assert [(lane["terminal"], lane["reason_codes"]) for lane in result["lanes"]] == [
        (True, ["canonical-implementation-delivery-proven"]),
        (True, ["no-pr-terminal:external-only", "no-pr-residual-criteria-owned-by-remaining-owner"]),
    ]
    assert result["agent_os_continuation"]["terminal"] is True
    assert result["github_writes_authorized"] is False


def test_investigation_completion_tool_continues_after_checkpoint_when_branch_remains() -> None:
    result = mcp_server.classify_agent_os_investigation_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2522,
        material_branch_states=("resolved-supported", "in-progress"),
        executable_next_action_available=True,
        subordinate_write_performed=True,
    )
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["agent_os_continuation"]["blocked"] is False
    assert result["agent_os_continuation"]["action"] == "continue-same-lineage-investigation"
    assert result["github_writes_authorized"] is False


def test_mcp_main_runs_existing_server_over_stdio(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    def fake_run(**kwargs: object) -> None:
        calls.append(kwargs)
    monkeypatch.setattr(mcp_server.mcp, "run", fake_run)
    mcp_server.main()
    assert calls == [{"transport": "stdio"}]


def test_mcp_main_does_not_register_additional_tools() -> None:
    source = inspect.getsource(mcp_server.main)
    assert "mcp.run" in source
    assert "mcp.tool" not in source


def test_blocked_investigation_completion_preserves_existing_next_action() -> None:
    result = mcp_server.classify_agent_os_investigation_completion_tool(
        repository="Blummer92/agent-os",
        issue_number=2522,
        material_branch_states=("resolved-supported", "in-progress"),
        executable_next_action_available=False,
        subordinate_write_performed=True,
    )
    assert result["completion_admissible"] is False
    assert result["next_action"] == "report-investigation-blocker-with-clearing-condition"
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["agent_os_continuation"]["blocked"] is True
    assert result["agent_os_continuation"]["action"] == result["next_action"]

def test_sdk_lists_and_dispatches_agent_os_tools_in_process() -> None:
    """Exercise the installed SDK registration, schema and dispatch boundary."""
    import anyio
    from mcp import Client

    async def probe() -> None:
        with anyio.fail_after(10):
            async with Client(mcp_server.mcp) as client:
                listed = await client.list_tools()
                assert {tool.name for tool in listed.tools} == EXPECTED_TOOLS

                payload = _request_interpretation_payload()
                valid = await client.call_tool(
                    "bind_agent_os_request_interpretation_tool", {"request": payload}
                )
                assert valid.is_error is False
                result = valid.structured_content
                assert result is not None
                assert result["status"] == "valid"
                assert result["dispatch_admitted"] is True
                assert result["execution_authorized"] is False
                assert result["github_writes_authorized"] is False
                assert result["side_effects_performed"] is False

                payload["action"] = "unknown"
                refused = await client.call_tool(
                    "bind_agent_os_request_interpretation_tool", {"request": payload}
                )
                assert refused.is_error is False
                assert refused.structured_content is not None
                assert refused.structured_content["dispatch_admitted"] is False
                assert refused.structured_content["execution_authorized"] is False

    anyio.run(probe)


def test_primary_pr_edit_tool_rejects_negated_closing_wording_with_safe_alternative() -> None:
    result = mcp_server.admit_agent_os_primary_pr_edit_tool(
        issue_number=123,
        pull_request_title="t",
        pull_request_body="Part of #123\n\ndoes not close #123",
    )
    assert result["admitted"] is False
    assert result["reason_codes"] == ["primary-pr.closing-reference-conflict"]
    assert result["safe_alternative"] == "Part of #123 (non-closing); #123 remains open."
    assert result["github_writes_authorized"] is False


@pytest.mark.parametrize("body", [
    "Closes #123\n\nSummary.",
    "Part of #123 (non-closing); #123 remains open.",
])
def test_primary_pr_edit_tool_admits_legitimate_and_safe_text(body: str) -> None:
    result = mcp_server.admit_agent_os_primary_pr_edit_tool(
        issue_number=123, pull_request_title="t", pull_request_body=body,
    )
    assert result["admitted"] is True
    assert result["safe_alternative"] is None
    assert result["github_writes_authorized"] is False


def test_primary_pr_creation_tool_rejection_carries_safe_alternative() -> None:
    result = _admit_3722("t", "Part of #4531\n\ndoes not close #4531")
    assert result["creation_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.closing-reference-conflict"]
    assert result["safe_alternative"] == (
        "Part of #4531 (non-closing); #4531 remains open."
    )


def test_batch_packaging_tool_blocks_unsafe_proposed_text() -> None:
    result = mcp_server.admit_agent_os_batch_pr_packaging_tool(
        issue_evidence=[{
            "issue_number": 123,
            "issue_open": True,
            "objective_ref": "objective/one-focused-implementation",
            "changed_files": 1,
            "in_scope_changed_files": 1,
            "active_primary_prs": [],
            "proposed_title": "t",
            "proposed_body": "Part of #123\n\ndoes not close #123",
        }],
        evidence_current=True,
    )
    assert result["packaging_admitted"] is False
    assert result["reason_codes"] == ["primary-pr.closing-reference-conflict"]
    assert result["per_issue"][0]["safe_alternative"] == (
        "Part of #123 (non-closing); #123 remains open."
    )
