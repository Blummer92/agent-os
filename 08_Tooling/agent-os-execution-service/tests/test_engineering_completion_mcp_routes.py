"""The public read boundary keeps canonical assignment and CI/QA ownership."""

from types import SimpleNamespace

import anyio
import pytest
from mcp import Client

from agent_os_execution_service import host_github_read_transport, mcp_server
from scripts.agent_os_candidate_packet_live_input import SingleIssueTransportOutcome
from agent_os_execution_service.issue_batch_completion import classify_issue_batch_completion
from tests.completion_fixtures import (
    DRAFT, DRAFT_ACTION, DRAFT_BODY, DRAFT_REASONS, ENGINEERING_ACTION, ENGINEERING_BODY,
    ENGINEERING_REASONS, ISSUE, LIVE_ACTION, OBSERVED, REPOSITORY, assert_batch, assert_projection,
    call_mcp_batch, call_mcp_single, canonical_bodies, green_admission, install_issue_reader,
    live_observation, pr_lane,
)

ACCEPTANCE = "reacquire-current-acceptance-evidence"
VALIDATION = "repair-or-rerun-required-validation"
UNTRUSTED_VERDICTS = ("required-validation-not-passed", "independent-qa-not-passed")


def _criterion_issue(item, state):
    return f"{item['index']}:{item['identity']}:{state}"


def test_mcp_single_missing_satisfaction_uses_canonical_population(monkeypatch):
    proof = green_admission()
    unresolved = tuple(_criterion_issue(item, "unverified") for item in proof.pop("satisfaction")["criteria"])
    result = call_mcp_single(monkeypatch, proof)
    assert_projection(
        result, action=ACCEPTANCE, reasons=("assignment-criterion-evidence-missing", *UNTRUSTED_VERDICTS),
        unresolved=unresolved,
    )


def test_mcp_rejects_omitted_consumer_even_with_matching_caller_digest(monkeypatch):
    proof = green_admission()
    unresolved = (_criterion_issue(proof["satisfaction"]["criteria"].pop(), "missing"),)
    result = call_mcp_single(monkeypatch, proof)
    assert_projection(
        result, action=ACCEPTANCE, reasons=("assignment-criterion-population-mismatch", *UNTRUSTED_VERDICTS),
        unresolved=unresolved,
    )
    lane = pr_lane(satisfaction=proof["satisfaction"])
    batch = call_mcp_batch(monkeypatch, lane)
    assert_batch(batch, (ISSUE, False, ("assignment-criterion-population-mismatch", *UNTRUSTED_VERDICTS), ACCEPTANCE))
    assert batch["lanes"][0]["unresolved_criteria"] == list(unresolved)


def test_mcp_cannot_disable_required_qa_or_forge_pass(monkeypatch):
    proof = green_admission(independent_qa_required=False)
    result = call_mcp_single(monkeypatch, proof)
    assert_projection(
        result, action=ACCEPTANCE, reasons=("assignment-qa-requirement-not-canonical", "required-validation-not-passed"),
    )
    assert_projection(
        call_mcp_single(monkeypatch, green_admission()), action=VALIDATION, reasons=UNTRUSTED_VERDICTS,
    )
    assert_projection(
        call_mcp_single(monkeypatch, green_admission(qa_required=False)), action=VALIDATION,
        reasons=("required-validation-not-passed",),
    )


def test_mcp_batch_preserves_proven_live_observation_when_stripping_verdicts(monkeypatch):
    lane = pr_lane() | live_observation()
    pure = classify_issue_batch_completion(
        repository=REPOSITORY, issue_number=3277, lane_evidence=[lane], canonical_issue_bodies=canonical_bodies(lane),
    )
    assert_batch(pure, (ISSUE, True, (OBSERVED, *ENGINEERING_REASONS), ENGINEERING_ACTION))
    missing_identity = pr_lane(ISSUE + 1, 3281) | live_observation(ISSUE + 1) | {"live_consumer_identity": None}
    batch = call_mcp_batch(monkeypatch, lane, missing_identity)
    assert_batch(
        batch, (ISSUE, False, (*UNTRUSTED_VERDICTS, OBSERVED), VALIDATION),
        (ISSUE + 1, False, ("required-live-consumer-identity-not-proven", *UNTRUSTED_VERDICTS), LIVE_ACTION),
    )
    assert [entry["unresolved_criteria"] for entry in batch["lanes"]] == [[], []]
    assert lane["validation_status"] == lane["independent_qa_status"] == "passed"


def test_mcp_batch_reports_live_gap_without_draft_verdict_failures(monkeypatch):
    lane = pr_lane(goal=DRAFT) | live_observation() | {"live_consumer_reachability_proven": False}
    lane["next_action"] = DRAFT_ACTION
    draft_reason = ("required-live-consumer-reachability-not-proven",)
    result = call_mcp_batch(monkeypatch, lane)
    assert_batch(result, (ISSUE, False, draft_reason, LIVE_ACTION))
    lane["live_consumer_reachability_proven"] = True
    lane["next_action"] = LIVE_ACTION
    assert_batch(call_mcp_batch(monkeypatch, lane), (ISSUE, True, (OBSERVED, *DRAFT_REASONS), DRAFT_ACTION))


def test_mcp_batch_uses_fetched_body_instead_of_body_supplied_by_caller(monkeypatch):
    lane = pr_lane(goal=DRAFT)
    result = call_mcp_batch(monkeypatch, lane, bodies={ISSUE: ENGINEERING_BODY})
    assert_batch(
        result, (ISSUE, False, ("canonical-assignment-revision-mismatch", "assignment-goal-not-canonical"), ACCEPTANCE),
    )


@pytest.mark.parametrize(
    "reply",
    [
        (ISSUE + 1, DRAFT_BODY),
        (True, DRAFT_BODY),
        (ISSUE, 1),
        OSError("synthetic read failure"),
        SimpleNamespace(outcome=SingleIssueTransportOutcome.NOT_FOUND, item=None),
        SimpleNamespace(outcome=SingleIssueTransportOutcome.OK, item=None),
    ],
)
def test_unusable_canonical_read_blocks_only_affected_lane(monkeypatch, reply):
    draft = green_admission(goal=DRAFT)
    result = call_mcp_single(monkeypatch, draft, replies={ISSUE: reply})
    assert_projection(result, action=ACCEPTANCE, reasons=("canonical-assignment-unavailable",))
    batch = call_mcp_batch(
        monkeypatch, pr_lane(goal=DRAFT), pr_lane(ISSUE + 1, 3281, goal=DRAFT), replies={ISSUE: reply},
    )
    assert_batch(
        batch, (ISSUE, False, ("canonical-assignment-unavailable",), ACCEPTANCE),
        (ISSUE + 1, True, DRAFT_REASONS, DRAFT_ACTION),
    )


def test_registered_completion_tools_dispatch_through_mcp_sdk(monkeypatch):
    proof = green_admission(goal=DRAFT) | live_observation()
    body = proof.pop("canonical_issue_body")
    calls = install_issue_reader(monkeypatch, {ISSUE: body})
    failed_lane = pr_lane(goal=DRAFT) | live_observation() | {"live_consumer_evidence_current": False}

    async def exercise():
        async with Client(mcp_server.mcp) as client:
            single = await client.call_tool("classify_agent_os_mission_completion_tool", proof)
            assert single.is_error is False
            assert_projection(single.structured_content, complete=True, action=DRAFT_ACTION, reasons=(OBSERVED, *DRAFT_REASONS))
            batch = await client.call_tool(
                "classify_agent_os_issue_batch_completion_tool",
                {"repository": REPOSITORY, "issue_number": 3277, "lane_evidence": [failed_lane]},
            )
            assert batch.is_error is False
            assert_batch(batch.structured_content, (ISSUE, False, ("required-live-consumer-evidence-not-current",), LIVE_ACTION))

    anyio.run(exercise)
    assert calls == [(REPOSITORY, ISSUE), (REPOSITORY, ISSUE)]


def test_missing_transport_never_falls_back_to_caller_canonical_data(monkeypatch):
    def unavailable():
        raise RuntimeError("synthetic read transport unavailable")

    monkeypatch.setattr(host_github_read_transport, "build_host_github_read_transport_from_environment", unavailable)
    draft = green_admission(goal=DRAFT)
    draft.pop("canonical_issue_body")
    assert_projection(
        mcp_server.classify_agent_os_mission_completion_tool(**draft),
        action=ACCEPTANCE, reasons=("canonical-assignment-unavailable",),
    )
    assert_batch(
        mcp_server.classify_agent_os_issue_batch_completion_tool(REPOSITORY, 3277, [pr_lane(goal=DRAFT)]),
        (ISSUE, False, ("canonical-assignment-unavailable",), ACCEPTANCE),
    )
