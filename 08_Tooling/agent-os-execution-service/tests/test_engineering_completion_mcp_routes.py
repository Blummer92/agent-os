"""MCP neither invents canonical assignment content nor authenticates caller CI/QA."""
import pytest

from agent_os_execution_service import host_github_read_transport, mcp_server
from scripts.agent_os_candidate_packet_live_input import (
    SingleIssueTransportOutcome,
    SingleIssueTransportResult,
)
from scripts.agent_os_issue_acceptance.criterion_preservation import parse_criteria_section
from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest

REPO = "Blummer92/agent-os"
HEAD = "a" * 40
ISSUE = 4400
ENGINEERING = "## Acceptance criteria\n- [ ] producer\n- [ ] consumer\n"
DRAFT = "assignment_goal: draft-pr-delivery\n"
UNVERIFIED = ["required-validation-not-passed", "independent-qa-not-passed"]


@pytest.fixture
def read_issues(monkeypatch):
    def install(bodies):
        calls = []

        class Reader:
            def get_issue(self, repository, number):
                calls.append((repository, number))
                if number not in bodies:
                    return SingleIssueTransportResult(
                        outcome=SingleIssueTransportOutcome.SOURCE_INACCESSIBLE,
                    )
                return SingleIssueTransportResult(
                    outcome=SingleIssueTransportOutcome.OK,
                    item={"number": number, "body": bodies[number]},
                )

        monkeypatch.setattr(
            host_github_read_transport,
            "build_host_github_read_transport_from_environment",
            Reader,
        )
        return calls

    return install


def _snapshot(issue, body, *dispositions):
    return {
        "repository": REPO,
        "issue_number": issue,
        "issue_body_digest": issue_body_digest(body),
        "status": "complete" if all(s == "satisfied" for s in dispositions) else "incomplete",
        "criteria": [
            {
                "index": entry.index,
                "identity": entry.identity,
                "disposition": state,
                "reason_code": "criterion-satisfied" if state == "satisfied" else "evidence-missing",
                "evidence": ["criterion-source-observation"],
            }
            for entry, state in zip(parse_criteria_section(body), dispositions)
        ],
    }


def _proof(issue=ISSUE, *, body=ENGINEERING):
    return {
        "issue_number": issue,
        "branch_exists": True,
        "implementation_commit_count": 1,
        "draft_pr_exists": True,
        "canonical_pr_readback_verified": True,
        "canonical_pr_readback_binding": f"readback-digest:canonical-pr:{issue}",
        "capable_route_available": True,
        "subordinate_writes_only": False,
        "current_issue_body_digest": issue_body_digest(body),
    }


def _engineering(**overrides):
    return {
        **_proof(),
        "satisfaction": _snapshot(ISSUE, ENGINEERING, "satisfied", "satisfied"),
        "current_pr_head_sha": HEAD,
        "satisfaction_head_sha": HEAD,
        "validation_status": "passed",
        "validation_head_sha": HEAD,
        "independent_qa_status": "passed",
        "independent_qa_head_sha": HEAD,
        **overrides,
    }


def _single(values):
    return mcp_server.classify_agent_os_mission_completion_tool(repository=REPO, **values)


def _batch(*items):
    return mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPO, issue_number=4402,
        lane_evidence=[
            {
                **item,
                "current_state": "open-ready",
                "repository_gap": "yes",
                "implementation_authorized": True,
                "pr_required": "yes",
                "pr_number": item["issue_number"] + 50,
                "remaining_owner": "GitHub Service Agent",
            }
            for item in items
        ],
    )


def test_mcp_single_default_criterion_gap_is_nonterminal(read_issues):
    calls = read_issues({ISSUE: ENGINEERING})
    result = _single(_engineering(satisfaction=_snapshot(ISSUE, ENGINEERING, "satisfied", "missing")))
    assert calls == [(REPO, ISSUE)]
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["agent_os_continuation"]["action"] == "reconcile-unresolved-assignment-criteria"
    assert result["reason_codes"] == ["assignment-criteria-incomplete", *UNVERIFIED]


def test_mcp_draft_only_requires_the_canonical_draft_assignment(read_issues):
    values = {**_proof(body=DRAFT), "assignment_goal": "draft-pr-delivery"}
    unavailable = read_issues({})
    result = _single(values)
    assert unavailable == [(REPO, ISSUE)]
    assert result["completion_admissible"] is False
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["reason_codes"] == ["canonical-assignment-unavailable"]

    available = read_issues({ISSUE: DRAFT})
    result = _single(values)
    assert available == [(REPO, ISSUE)]
    assert result["completion_admissible"] is True
    assert result["agent_os_continuation"]["terminal"] is True
    assert result["reason_codes"] == ["canonical-implementation-delivery-proven"]


def test_mcp_batch_reuses_same_gate_and_surfaces_unfinished(read_issues):
    calls = read_issues({})
    # No caller field supplies the canonical assignment to MCP.
    batch = _batch({**_proof(body=DRAFT), "assignment_goal": "draft-pr-delivery",
                    "canonical_issue_body": DRAFT})
    assert calls == [(REPO, ISSUE)]
    assert batch["terminal"] is False
    assert batch["unfinished_issue_numbers"] == [ISSUE]
    assert batch["lanes"][0]["reason_codes"] == ["canonical-assignment-unavailable"]
    assert batch["lanes"][0]["next_action"] == "reacquire-current-acceptance-evidence"


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_mcp_rejects_omitted_consumer_even_with_matching_digest(read_issues, batch):
    read_issues({ISSUE: ENGINEERING})
    values = _engineering(satisfaction=_snapshot(ISSUE, ENGINEERING, "satisfied"))
    if batch:
        result = _batch(values)
        assert result["terminal"] is False
        assert result["unfinished_issue_numbers"] == [ISSUE]
        verdict = result["lanes"][0]
    else:
        verdict = _single(values)
        assert verdict["completion_admissible"] is False
        assert verdict["agent_os_continuation"]["terminal"] is False
    identity = parse_criteria_section(ENGINEERING)[1].identity
    assert tuple(verdict["unresolved_criteria"]) == (f"2:{identity}:missing",)
    assert verdict["reason_codes"] == [
        "assignment-criterion-population-mismatch", "assignment-criteria-incomplete", *UNVERIFIED,
    ]


@pytest.mark.parametrize("required, reasons", [
    (True, UNVERIFIED),
    (False, ["assignment-qa-requirement-not-canonical", "required-validation-not-passed"]),
])
def test_mcp_cannot_disable_required_qa_or_forge_pass(read_issues, required, reasons):
    read_issues({ISSUE: ENGINEERING})
    result = _single(_engineering(independent_qa_required=required))
    assert result["completion_admissible"] is False
    assert result["reason_codes"] == reasons


def _live(issue):
    consumer = "actions-host:review-renderer"
    return {
        "live_consumer_required": True,
        "live_consumer_requirement_source": f"issue-contract:#{issue}",
        "live_consumer_reachability_proven": True,
        "live_consumer_identity": consumer,
        "live_consumer_evidence_source": "current-host-readback",
        "live_consumer_evidence_current": True,
        "live_consumer_evidence_kind": "live-consumer-observation",
        "live_consumer_observation_binding": f"observation-digest:live-consumer:{consumer}:{issue}",
    }


def test_mcp_batch_keeps_live_evidence_and_strips_validation_and_qa_per_lane(read_issues):
    draft_issue = ISSUE + 1
    calls = read_issues({ISSUE: ENGINEERING, draft_issue: DRAFT})
    engineering = {**_engineering(), **_live(ISSUE)}
    draft = {**_proof(draft_issue, body=DRAFT), **_live(draft_issue),
             "assignment_goal": "draft-pr-delivery"}
    baseline = _batch(engineering, draft)
    assert calls == [(REPO, ISSUE), (REPO, draft_issue)]
    assert baseline["terminal"] is False
    assert baseline["unfinished_issue_numbers"] == [ISSUE]
    assert [(lane["terminal"], lane["reason_codes"]) for lane in baseline["lanes"]] == [
        (False, UNVERIFIED),
        (True, ["required-live-consumer-current-observation-proven",
                "canonical-implementation-delivery-proven"]),
    ]
    assert baseline["lanes"][0]["next_action"] == "repair-or-rerun-required-validation"

    no_live = {"live_consumer_evidence_current": False}
    result = _batch({**engineering, **no_live}, {**draft, **no_live})
    live_reason = "required-live-consumer-evidence-not-current"
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [ISSUE, draft_issue]
    assert [(lane["terminal"], lane["reason_codes"]) for lane in result["lanes"]] == [
        (False, [live_reason, *UNVERIFIED]),
        (False, [live_reason]),
    ]
    assert [lane["next_action"] for lane in result["lanes"]] == [
        "reconcile-live-consumer-or-successor-evidence",
        "reconcile-live-consumer-or-successor-evidence",
    ]


@pytest.fixture
def authenticated_checks(monkeypatch):
    """Fake GitHub JSON only; use the production reader and configuration."""
    from agent_os_execution_service.engineering_completion_readback import (
        QA_CHECK,
        VALIDATION_CHECK,
        engineering_completion_subject,
    )

    repo = {"full_name": REPO}
    base = "b" * 40
    pr = ISSUE + 50

    def install(values, *, batch, mutation=None, body=ENGINEERING, external_id=None):
        payload_claims = {**values, "implementation_pr_required": True} if batch else values
        # Evidence produced for another base, or another PR at the same head commit,
        # must not certify the PR the host reads.
        produced_base = "e" * 40 if mutation == "producer-base-differs" else base
        produced_pr = pr + 1 if mutation == "producer-pr-differs" else pr
        bound = external_id
        if bound is None:
            bound = engineering_completion_subject(REPO, ISSUE, produced_pr, HEAD, produced_base, body, payload_claims)
        raw = [
            {
                "id": index,
                "app": {"id": app_id},
                "url": f"https://api.github.com/repos/{REPO}/check-runs/{index}",
                "name": name,
                "check_suite": {"id": index + 100},
                "external_id": bound,
                "head_sha": HEAD,
                "status": "completed",
                "conclusion": "success",
            }
            for index, (app_id, name) in enumerate(((4321, VALIDATION_CHECK), (4322, QA_CHECK)), 1)
        ]
        calls = []

        def read(path, parameters):
            calls.append(path)
            if path.endswith(f"/issues/{ISSUE}"):
                revision = body + "\nChanged." if mutation == "issue-moved" and calls.count(path) > 1 else body
                return {"number": ISSUE, "body": revision}
            if path.endswith(f"/pulls/{pr}"):
                head = "c" * 40 if mutation == "pr-moved" and calls.count(path) > 1 else HEAD
                if mutation == "stale-claimed-head":
                    head = "c" * 40  # PR already advanced; caller still claims the green HEAD
                return {
                    "number": pr if mutation != "wrong-pr" else pr + 1,
                    "state": "open",
                    "head": {"sha": head, "repo": repo},
                    "base": [] if mutation == "malformed-base" else {
                        "repo": repo, **({} if mutation == "missing-base" else {"sha": base}),
                    },
                }
            assert path.endswith(f"/commits/{HEAD}/check-runs")
            assert parameters == {"filter": "all", "per_page": 100, "page": 1}
            return {"total_count": len(raw) + (mutation == "partial"), "check_runs": raw}

        monkeypatch.setattr(host_github_read_transport, "build_token_client", lambda *a, **k: object())
        monkeypatch.setattr(host_github_read_transport, "build_pygithub_json_reader", lambda _: read)
        monkeypatch.setenv("AGENT_OS_ENGINEERING_EVIDENCE_REPOSITORY", REPO)
        monkeypatch.setenv("AGENT_OS_ENGINEERING_VALIDATION_APP_ID", "4321")
        monkeypatch.setenv("AGENT_OS_ENGINEERING_QA_APP_ID", "4322")
        if mutation == "wrong-validation-app":
            raw[0]["app"]["id"] = 4322
        elif mutation == "malformed-app":
            raw[0]["app"] = []
        elif mutation == "wrong-qa-app":
            raw[1]["app"]["id"] = 4321
        elif mutation == "wrong-check-head":
            raw[0]["head_sha"] = "d" * 40
        elif mutation == "negative-qa":
            raw[1]["conclusion"] = "failure"
        elif mutation == "no-qa":
            raw.pop()
        elif mutation == "stale-qa":
            raw[1]["external_id"] = "old"
        elif mutation == "ambiguous":
            raw.append({**raw[0], "id": 3, "conclusion": "failure"})
        elif mutation == "skipped":
            raw[0]["conclusion"] = "skipped"
        elif mutation == "same-pin":
            monkeypatch.setenv("AGENT_OS_ENGINEERING_QA_APP_ID", "4321")
        elif mutation == "generic-actions":
            monkeypatch.setenv("AGENT_OS_ENGINEERING_VALIDATION_APP_ID", "15368")
            raw[0]["app"]["id"] = 15368
        elif mutation == "wrong-policy-repo":
            monkeypatch.setenv("AGENT_OS_ENGINEERING_EVIDENCE_REPOSITORY", "other/repo")
        elif mutation == "missing-pins":
            monkeypatch.delenv("AGENT_OS_ENGINEERING_VALIDATION_APP_ID", raising=False)
        return calls

    return install


def _verdict(values, batch):
    if not batch:
        result = _single({**values, "pr_number": ISSUE + 50})
        return result["completion_admissible"], result["reason_codes"]
    result = _batch(values)
    assert result["unfinished_issue_numbers"] == ([] if result["terminal"] else [ISSUE])
    return result["terminal"], result["lanes"][0]["reason_codes"]


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_registered_route_accepts_only_host_observed_ci_and_qa(authenticated_checks, batch):
    values = _engineering(
        validation_status="failed", validation_head_sha=None,
        independent_qa_status="failed", independent_qa_head_sha=None,
    )
    calls = authenticated_checks(values, batch=batch)
    assert _verdict(values, batch) == (True, ["canonical-implementation-delivery-proven", "engineering-assignment-verified"])
    assert calls == [
        f"/repos/{REPO}/issues/{ISSUE}",
        f"/repos/{REPO}/pulls/{ISSUE + 50}",
        f"/repos/{REPO}/commits/{HEAD}/check-runs",
        f"/repos/{REPO}/pulls/{ISSUE + 50}",
        f"/repos/{REPO}/issues/{ISSUE}",
    ]


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize(
    "mutation",
    [
        "wrong-validation-app", "wrong-qa-app", "wrong-check-head", "stale-qa",
        "malformed-base", "malformed-app",
        "negative-qa", "ambiguous", "skipped", "partial", "issue-moved", "pr-moved",
        "same-pin", "generic-actions", "missing-pins", "wrong-policy-repo", "wrong-pr", "altered-criterion",
        "altered-live-evidence", "producer-base-differs", "producer-pr-differs", "stale-claimed-head",
    ],
)
def test_forged_stale_or_incomplete_provider_evidence_stays_nonterminal(
    authenticated_checks, batch, mutation
):
    values = _engineering()
    authenticated_checks(values, batch=batch, mutation=mutation)
    if mutation == "altered-criterion":
        values["satisfaction"]["criteria"][0]["evidence"] = ["different-observation"]
    if mutation == "altered-live-evidence":
        values.update(_live(ISSUE))
    terminal, reasons = _verdict(values, batch)
    expected = (
        ["independent-qa-not-passed", "independent-qa-head-not-current"]
        if mutation in ("wrong-qa-app", "stale-qa", "negative-qa") else UNVERIFIED
    )
    assert terminal is False
    assert reasons == expected


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_authenticated_validation_can_finish_canonical_qa_optional_assignment(
    authenticated_checks, batch
):
    body = "independent_qa: not-required\n" + ENGINEERING
    values = _engineering(
        **{
            "current_issue_body_digest": issue_body_digest(body),
            "satisfaction": _snapshot(ISSUE, body, "satisfied", "satisfied"),
            "independent_qa_required": False,
        }
    )
    authenticated_checks(values, batch=batch, body=body, mutation="no-qa")
    assert _verdict(values, batch) == (True, ["canonical-implementation-delivery-proven", "engineering-assignment-verified"])


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_canonical_qa_optional_does_not_mask_a_trusted_negative(authenticated_checks, batch):
    body = "independent_qa: not-required\n" + ENGINEERING
    values = _engineering(
        current_issue_body_digest=issue_body_digest(body),
        satisfaction=_snapshot(ISSUE, body, "satisfied", "satisfied"),
        independent_qa_required=False,
    )
    authenticated_checks(values, batch=batch, body=body, mutation="negative-qa")
    assert _verdict(values, batch) == (False, ["required-validation-not-passed"])


# Frozen producer v1 vectors for the _engineering() fixture, generated independently
# using the documented canonical JSON shape and its "base_sha" field. The batch
# request differs only by the mandatory implementation_pr_required claim.
_PRODUCER_V1 = (
    "agent-os-engineering-completion:3ee197078b3cd72f696ea482359df9389c22d265332a4f1645590d04b183aa98",
    "agent-os-engineering-completion:38050a1fa08bcb35ff2501709872ec83e63eede29a0da5b468c366505cf39351",
)


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize("case", ["exact", "missing-base"])
def test_sdk_dispatches_against_frozen_producer_contract(authenticated_checks, batch, case):
    import anyio
    from mcp import Client

    async def probe():
        values = _engineering()
        authenticated_checks(values, batch=batch, mutation=case, external_id=_PRODUCER_V1[batch])
        if batch:
            tool = "classify_agent_os_issue_batch_completion_tool"
            arguments = {"repository": REPO, "issue_number": 4402, "lane_evidence": [{
                **values, "current_state": "open-ready", "repository_gap": "yes",
                "implementation_authorized": True, "pr_required": "yes",
                "pr_number": ISSUE + 50, "remaining_owner": "GitHub Service Agent",
            }]}
        else:
            tool = "classify_agent_os_mission_completion_tool"
            arguments = {"repository": REPO, **values, "pr_number": ISSUE + 50}
        async with Client(mcp_server.mcp) as client:
            response = await client.call_tool(tool, arguments)
        assert not response.is_error
        result = response.structured_content
        terminal = case == "exact"
        assert result["agent_os_continuation"]["terminal"] is terminal
        if batch:
            assert result["terminal"] is terminal
            assert result["unfinished_issue_numbers"] == ([] if terminal else [ISSUE])
            verdict = result["lanes"][0]
        else:
            assert result["completion_admissible"] is terminal
            verdict = result
        assert verdict["reason_codes"] == ([
            "canonical-implementation-delivery-proven",
            "engineering-assignment-verified",
        ] if terminal else UNVERIFIED)

    anyio.run(probe)


def test_public_batch_refuses_duplicate_lane_before_issue_read(read_issues):
    calls = read_issues({ISSUE: ENGINEERING})
    with pytest.raises(ValueError, match="lane issue numbers must be unique"):
        _batch(_engineering(), _engineering())
    assert calls == []


def _no_pr(issue=ISSUE, reason="current-main-satisfies", *dispositions, body=ENGINEERING, **overrides):
    return {
        "issue_number": issue,
        "current_state": "open",
        "repository_gap": "no",
        "implementation_authorized": False,
        "pr_required": "no",
        "no_pr_reason": reason,
        "canonical_no_pr_evidence_verified": True,
        "remaining_owner": "ChatGPT Orchestrator",
        "current_issue_body_digest": issue_body_digest(body),
        "satisfaction": _snapshot(issue, body, *(dispositions or ("satisfied", "satisfied"))),
        **overrides,
    }


def _no_pr_batch(*lanes):
    return mcp_server.classify_agent_os_issue_batch_completion_tool(
        repository=REPO, issue_number=4402, lane_evidence=list(lanes)
    )


CONSUMER = parse_criteria_section(ENGINEERING)[1].identity
REACQUIRE = "reacquire-current-acceptance-evidence"


@pytest.mark.parametrize("reason, dispositions, codes", [
    ("current-main-satisfies", ("satisfied", "satisfied"), ["no-pr-terminal:current-main-satisfies"]),
    ("external-only", ("satisfied", "unsatisfied"),
     ["no-pr-terminal:external-only", "no-pr-residual-criteria-owned-by-remaining-owner"]),
    ("authorization-blocked", ("unsatisfied", "unsatisfied"),
     ["no-pr-terminal:authorization-blocked", "no-pr-residual-criteria-owned-by-remaining-owner"]),
])
def test_mcp_no_pr_lane_bound_to_canonical_scope_stays_terminal(read_issues, reason, dispositions, codes):
    calls = read_issues({ISSUE: ENGINEERING})
    result = _no_pr_batch(_no_pr(ISSUE, reason, *dispositions))
    assert calls == [(REPO, ISSUE)]
    assert result["terminal"] is True and result["agent_os_continuation"]["terminal"] is True
    residual = reason != "current-main-satisfies"
    assert result["residual_criteria_issue_numbers"] == ([ISSUE] if residual else [])
    assert result["reason_codes"] == ["all-selected-lanes-terminal"] + (
        ["no-pr-residual-criteria-remain"] if residual else []
    )
    lane = result["lanes"][0]
    assert lane["reason_codes"] == codes
    expected = [f"{i}:{e.identity}:unsatisfied" for (i, e), d in
                zip(enumerate(parse_criteria_section(ENGINEERING), 1), dispositions) if d != "satisfied"]
    assert lane["unresolved_criteria"] == expected


@pytest.mark.parametrize("case, bodies, overrides, codes, action", [
    ("caller-boolean-only", {ISSUE: ENGINEERING}, {"satisfaction": None},
     ["assignment-criterion-evidence-missing"], REACQUIRE),
    ("omitted-criterion", {ISSUE: ENGINEERING},
     {"satisfaction": {**_snapshot(ISSUE, ENGINEERING, "satisfied"), "status": "complete"}},
     ["assignment-criterion-population-mismatch", "assignment-criteria-incomplete"], REACQUIRE),
    ("unfinished-consumer-relabelled-no-pr", {ISSUE: ENGINEERING},
     {"satisfaction": _snapshot(ISSUE, ENGINEERING, "satisfied", "missing")},
     ["assignment-criteria-incomplete"], "reconcile-unresolved-assignment-criteria"),
    ("cross-issue-evidence", {ISSUE: ENGINEERING},
     {"satisfaction": _snapshot(ISSUE + 1, ENGINEERING, "satisfied", "satisfied")},
     ["assignment-criterion-issue-mismatch"], REACQUIRE),
    ("body-changed-after-evidence", {ISSUE: ENGINEERING + "- [ ] docs\n"}, {},
     ["canonical-assignment-revision-mismatch", "assignment-criterion-population-mismatch",
      "assignment-criteria-incomplete"], REACQUIRE),
    ("canonical-issue-unavailable", {}, {}, ["canonical-assignment-unavailable"], REACQUIRE),
    ("no-criteria-section", {ISSUE: DRAFT}, {"current_issue_body_digest": issue_body_digest(DRAFT)},
     ["canonical-assignment-criteria-unavailable", "assignment-criterion-issue-revision-stale"], REACQUIRE),
])
def test_mcp_no_pr_lane_cannot_hide_canonical_criteria(read_issues, case, bodies, overrides, codes, action):
    read_issues(bodies)
    result = _no_pr_batch(_no_pr(**overrides))
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [ISSUE]
    # Actionable, not blocked: the driver must keep working the lane.
    continuation = result["agent_os_continuation"]
    assert (continuation["terminal"], continuation["blocked"]) == (False, False)
    assert continuation["action"] == "continue-incomplete-issue-lanes"
    assert not any(value for key, value in result.items() if key.endswith("_authorized"))
    lane = result["lanes"][0]
    assert lane["terminal"] is False
    assert lane["reason_codes"] == codes
    assert lane["next_action"] == action


def test_mcp_terminal_no_pr_sibling_cannot_hide_unfinished_no_pr_lane(read_issues):
    read_issues({ISSUE: ENGINEERING, ISSUE + 1: ENGINEERING})
    result = _no_pr_batch(
        _no_pr(ISSUE, "external-only", "satisfied", "unsatisfied"),
        _no_pr(ISSUE + 1, "current-main-satisfies", "satisfied", "missing"),
    )
    assert result["terminal"] is False
    assert result["unfinished_issue_numbers"] == [ISSUE + 1]
    assert result["lanes"][1]["unresolved_criteria"] == [f"2:{CONSUMER}:missing"]



@pytest.mark.parametrize("count", [128, 129])
def test_registered_routes_respect_criterion_population_limit(authenticated_checks, count):
    body = "## Acceptance criteria\n" + "".join(f"- [ ] evidence {n}\n" for n in range(count))
    values = _engineering(
        current_issue_body_digest=issue_body_digest(body),
        satisfaction=_snapshot(ISSUE, body, *("satisfied",) * count),
    )
    if count == 128:
        for batch in (False, True):
            authenticated_checks(values, batch=batch, body=body)
            assert _verdict(values, batch) == (True, [
                "canonical-implementation-delivery-proven", "engineering-assignment-verified",
            ])
    else:
        readback = authenticated_checks(values, batch=True, body=body, external_id="unused")
        result = _no_pr_batch(_no_pr(ISSUE, "current-main-satisfies", *("satisfied",) * count, body=body))
        assert result["unfinished_issue_numbers"] == [ISSUE]
        assert result["lanes"][0]["reason_codes"] == ["canonical-assignment-criteria-unavailable"]
        assert readback == [f"/repos/{REPO}/issues/{ISSUE}"]


@pytest.mark.parametrize("length", [1024, 1025])
def test_producer_subject_honors_exact_claim_size_bound(length):
    from agent_os_execution_service.engineering_completion_readback import engineering_completion_subject

    values = _engineering(live_consumer_identity="x" * length)
    args = (REPO, ISSUE, ISSUE + 50, HEAD, "b" * 40, ENGINEERING, values)
    if length == 1025:
        with pytest.raises(ValueError, match="^engineering-claim-invalid$"):
            engineering_completion_subject(*args)
    else:
        assert engineering_completion_subject(*args).startswith("agent-os-engineering-completion:")


def test_16_digit_safely_representable_check_owners_remain_supported(monkeypatch):
    monkeypatch.setattr(host_github_read_transport, "build_token_client", lambda *a, **k: object())
    monkeypatch.setattr(host_github_read_transport, "build_pygithub_json_reader", lambda _: lambda *a: None)
    env = {
        "AGENT_OS_ENGINEERING_EVIDENCE_REPOSITORY": REPO,
        "AGENT_OS_ENGINEERING_VALIDATION_APP_ID": "1000000000000000",
        "AGENT_OS_ENGINEERING_QA_APP_ID": "1000000000000001",
    }
    owners = host_github_read_transport.build_host_github_read_transport_from_environment(
        environ=env,
    ).engineering_check_owners
    assert owners is not None, "valid 16-digit producer pins must remain configured"
    assert (owners.repository, owners.validation_app_id, owners.qa_app_id) == (
        REPO, 10**15, 10**15 + 1,
    )


def test_completed_draft_is_not_blocked_when_no_more_work_can_run(read_issues):
    read_issues({ISSUE: DRAFT})
    result = _single({
        **_proof(body=DRAFT),
        "assignment_goal": "draft-pr-delivery",
        "capable_route_available": False,
    })
    assert result["reason_codes"] == ["canonical-implementation-delivery-proven"]
    assert result["agent_os_continuation"]["terminal"] is True
    assert result["agent_os_continuation"]["blocked"] is False


def test_producer_will_not_issue_subject_from_stale_snapshot():
    from agent_os_execution_service.engineering_completion_readback import engineering_completion_subject

    values = _engineering()
    args = (REPO, ISSUE, ISSUE + 50, HEAD, "b" * 40, ENGINEERING)
    assert engineering_completion_subject(*args, values)
    with pytest.raises(ValueError, match="^engineering-criterion-binding-invalid$"):
        engineering_completion_subject(*args, {**values, "satisfaction_head_sha": "c" * 40})


def test_producer_requires_typed_optional_claims():
    from agent_os_execution_service.engineering_completion_readback import engineering_completion_subject

    args = (REPO, ISSUE, ISSUE + 50, HEAD, "b" * 40, ENGINEERING)
    assert engineering_completion_subject(*args, _engineering(live_consumer_identity="validation-host"))
    with pytest.raises(ValueError, match="^engineering-claim-invalid$"):
        engineering_completion_subject(*args, _engineering(live_consumer_identity=["validation-host"]))


@pytest.mark.parametrize("repository", [9, "malformed"])
def test_pinned_check_owner_rejects_invalid_repository(repository):
    from agent_os_execution_service.engineering_completion_readback import EngineeringCheckOwners

    assert EngineeringCheckOwners(REPO, 4321, 4322).repository == REPO
    with pytest.raises(ValueError, match="^engineering-check-repository-invalid$"):
        EngineeringCheckOwners(repository, 4321, 4322)


@pytest.mark.parametrize("pr_number, raw_pr", [(0, None), (4450, {"number": 4450})])
def test_evidence_reader_refuses_missing_pr_identity_without_fetching_checks(pr_number, raw_pr):
    from types import SimpleNamespace

    from agent_os_execution_service.engineering_completion_readback import (
        EngineeringCheckOwners,
        read_engineering_completion,
    )

    paths = []

    def read(path, _):
        paths.append(path)
        return raw_pr

    reader = SimpleNamespace(read_json=read)
    owners = EngineeringCheckOwners(REPO, 4321, 4322)
    values = _engineering(pr_number=pr_number)
    assert read_engineering_completion(reader, owners, REPO, ISSUE, ENGINEERING, values) is None
    assert paths == ([] if pr_number == 0 else [f"/repos/{REPO}/pulls/{pr_number}"])


def test_missing_repository_pin_disables_observation_without_raising(monkeypatch):
    monkeypatch.setattr(host_github_read_transport, "build_token_client", lambda *a, **k: object())
    monkeypatch.setattr(host_github_read_transport, "build_pygithub_json_reader", lambda _: lambda *a: None)
    env = {
        "AGENT_OS_ENGINEERING_VALIDATION_APP_ID": "4321",
        "AGENT_OS_ENGINEERING_QA_APP_ID": "4322",
    }
    transport = host_github_read_transport.build_host_github_read_transport_from_environment(environ=env)
    assert transport.engineering_check_owners is None


def test_facade_without_explicit_live_freshness_stays_open():
    from agent_os_execution_service.mcp_facade import classify_agent_os_mission_completion

    values = {**_proof(body=DRAFT), **_live(ISSUE), "assignment_goal": "draft-pr-delivery"}
    values.pop("live_consumer_evidence_current")
    result = classify_agent_os_mission_completion(repository=REPO, canonical_issue_body=DRAFT, **values)
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["reason_codes"] == ["required-live-consumer-evidence-not-current"]


def test_facade_defaults_to_requiring_independent_qa():
    from agent_os_execution_service.mcp_facade import classify_agent_os_mission_completion

    values = _engineering(independent_qa_status="unknown", independent_qa_head_sha=None)
    result = classify_agent_os_mission_completion(repository=REPO, canonical_issue_body=ENGINEERING, **values)
    assert result["agent_os_continuation"]["terminal"] is False
    assert result["reason_codes"] == ["independent-qa-not-passed", "independent-qa-head-not-current"]


# ------------------------------------- QA check -> session QaRecord bridge (#4254)
def _qa_bridge_reader(*, qa_conclusion="success", qa_app=4322):
    from agent_os_execution_service.engineering_completion_readback import (
        QA_CHECK, VALIDATION_CHECK, engineering_completion_subject,
    )
    from scripts.agent_os_candidate_packet_live_input import SingleIssueTransportOutcome
    from types import SimpleNamespace

    repo, base, pr = {"full_name": REPO}, "b" * 40, ISSUE + 50
    claims = {**_engineering(), "pr_number": pr}
    subject = engineering_completion_subject(REPO, ISSUE, pr, HEAD, base, ENGINEERING, claims)
    raw = [
        {"id": 700 + index, "app": {"id": app_id},
         "url": f"https://api.github.com/repos/{REPO}/check-runs/{700 + index}",
         "name": name, "check_suite": {"id": index + 100}, "external_id": subject,
         "head_sha": HEAD, "status": "completed", "conclusion": conclusion}
        for index, (app_id, name, conclusion) in enumerate(
            ((4321, VALIDATION_CHECK, "success"), (qa_app, QA_CHECK, qa_conclusion)), 1)
    ]

    def read(path, _parameters):
        if path.endswith(f"/pulls/{pr}"):
            return {"number": pr, "state": "open", "head": {"sha": HEAD, "repo": repo},
                    "base": {"sha": base, "repo": repo}}
        return {"total_count": len(raw), "check_runs": raw}

    issue = SimpleNamespace(outcome=SingleIssueTransportOutcome.OK,
                            item={"number": ISSUE, "body": ENGINEERING})
    return SimpleNamespace(read_json=read, get_issue=lambda *_: issue), claims


@pytest.fixture
def protected_qa_reader(monkeypatch):
    """Trust boundary belongs to the host-created transport, not the caller."""
    from types import SimpleNamespace
    from agent_os_execution_service import host_github_read_transport as host_transport
    from agent_os_execution_service.engineering_completion_readback import read_engineering_completion

    def install(reader, owners):
        def observe(repository, issue_number, body, claims):
            return read_engineering_completion(
                reader, owners, repository, issue_number, body, claims,
            )

        monkeypatch.setattr(
            host_transport, "build_host_github_read_transport_from_environment",
            lambda: SimpleNamespace(
                engineering_check_owners=owners, get_engineering_completion=observe,
            ),
        )

    return install


def test_observed_independent_qa_check_projects_to_a_verifiable_session_record(protected_qa_reader):
    from agent_os_execution_service.engineering_completion_readback import (
        EngineeringCheckOwners, qa_record_from_engineering_readback, read_engineering_completion,
    )
    from scripts.agent_os_issue_acceptance.criterion_satisfaction import issue_body_digest
    from scripts.agent_os_issue_acceptance.session_closure_adapter import HostRegistry, verify_qa_record

    owners = EngineeringCheckOwners(REPO, 4321, 4322)
    reader, claims = _qa_bridge_reader()
    protected_qa_reader(reader, owners)
    readback = read_engineering_completion(reader, owners, REPO, ISSUE, ENGINEERING, claims)
    assert readback.qa_passed and readback.qa_check_id == 702
    record = qa_record_from_engineering_readback(
        readback, owners, ISSUE, ENGINEERING, claims=claims)
    assert record.verdict == "pass" and record.validated_head_sha == HEAD
    assert record.evaluator_id == "github-app:4322"
    assert record.evidence_id == record.delivery_ref == "github-check-run:702"
    registry = HostRegistry()
    token = registry.register_qa_delivery(record)
    assert registry.resolve_qa_delivery(token) == record
    ok, reasons = verify_qa_record(
        record, authorizer_id="Blummer92", expected_issue_number=ISSUE,
        expected_body_digest=issue_body_digest(ENGINEERING), expected_head_sha=HEAD)
    assert ok and reasons == ()
    # The unchanged closure gate still refuses a moved head or edited body.
    assert not verify_qa_record(
        record, authorizer_id="Blummer92", expected_issue_number=ISSUE,
        expected_body_digest=issue_body_digest(ENGINEERING), expected_head_sha="c" * 40)[0]
    assert not verify_qa_record(
        record, authorizer_id="Blummer92", expected_issue_number=ISSUE,
        expected_body_digest=issue_body_digest(ENGINEERING + "edit"), expected_head_sha=HEAD)[0]


@pytest.mark.parametrize("change", ["qa-failed", "qa-foreign-app", "wrong-issue", "not-readback"])
def test_no_session_record_without_an_exact_observed_qa_pass(change, protected_qa_reader):
    from agent_os_execution_service.engineering_completion_readback import (
        EngineeringCheckOwners, EngineeringReadback, qa_record_from_engineering_readback,
        read_engineering_completion,
    )

    owners = EngineeringCheckOwners(REPO, 4321, 4322)
    if change == "not-readback":
        forged = {"head_sha": HEAD, "qa_passed": True, "qa_check_id": 702}
        assert qa_record_from_engineering_readback(forged, owners, ISSUE, ENGINEERING) is None
        assert qa_record_from_engineering_readback(
            EngineeringReadback(HEAD, True), owners, ISSUE, ENGINEERING) is None
        return
    reader, claims = _qa_bridge_reader(
        qa_conclusion="failure" if change == "qa-failed" else "success",
        qa_app=9999 if change == "qa-foreign-app" else 4322)
    protected_qa_reader(reader, owners)
    readback = read_engineering_completion(reader, owners, REPO, ISSUE, ENGINEERING, claims)
    issue = 0 if change == "wrong-issue" else ISSUE
    assert readback is None or qa_record_from_engineering_readback(
        readback, owners, issue, ENGINEERING) is None


@pytest.mark.parametrize("rebind", ["other-issue", "edited-body", "other-pr", "other-repo"])
def test_observed_qa_pass_cannot_be_relabelled_for_another_subject(rebind, protected_qa_reader):
    from dataclasses import replace

    from agent_os_execution_service.engineering_completion_readback import (
        EngineeringCheckOwners, qa_record_from_engineering_readback, read_engineering_completion,
    )

    owners = EngineeringCheckOwners(REPO, 4321, 4322)
    reader, claims = _qa_bridge_reader()
    protected_qa_reader(reader, owners)
    readback = read_engineering_completion(reader, owners, REPO, ISSUE, ENGINEERING, claims)
    assert readback.issue_number == ISSUE and readback.pr_number == ISSUE + 50
    assert qa_record_from_engineering_readback(
        readback, owners, ISSUE, ENGINEERING, pr_number=ISSUE + 50,
        claims=claims) is not None
    if rebind == "other-issue":
        assert qa_record_from_engineering_readback(readback, owners, ISSUE + 1, ENGINEERING) is None
    elif rebind == "edited-body":
        assert qa_record_from_engineering_readback(readback, owners, ISSUE, ENGINEERING + "x") is None
    elif rebind == "other-pr":
        assert qa_record_from_engineering_readback(
            readback, owners, ISSUE, ENGINEERING, pr_number=ISSUE + 51) is None
    else:
        assert qa_record_from_engineering_readback(
            replace(readback, repository="other/repo"), owners, ISSUE, ENGINEERING) is None


def test_fabricated_qa_readback_cannot_mint_session_authority(protected_qa_reader):
    from agent_os_execution_service.engineering_completion_readback import (
        EngineeringCheckOwners, EngineeringReadback,
        qa_record_from_engineering_readback, read_engineering_completion,
    )
    owners = EngineeringCheckOwners(REPO, 4321, 4322)
    reader, claims = _qa_bridge_reader()
    protected_qa_reader(reader, owners)
    observed = read_engineering_completion(reader, owners, REPO, ISSUE, ENGINEERING, claims)
    forged = EngineeringReadback(
        head_sha=HEAD, qa_passed=True, qa_check_id=703,
        repository=REPO, issue_number=ISSUE, pr_number=ISSUE + 50,
        issue_body_digest=observed.issue_body_digest,
    )
    assert qa_record_from_engineering_readback(
        forged, owners, ISSUE, ENGINEERING, claims=claims) is None
    assert qa_record_from_engineering_readback(
        observed, owners, ISSUE, ENGINEERING) is None
    assert qa_record_from_engineering_readback(
        observed, owners, ISSUE, ENGINEERING, claims=claims) is not None
