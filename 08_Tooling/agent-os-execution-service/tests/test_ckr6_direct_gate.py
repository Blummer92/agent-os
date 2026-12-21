"""Direct producer evidence at the existing mutation gate and Validation Gate.

The real ``ckr6_mutation_gate.main`` entrypoint and the aggregate-gate script,
invoked as the workflow invokes it, run here; only GitHub is simulated (see
``test_ckr6_autonomous_e2e.FakeGitHub``). This is local acceptance, not hosted
qualification. The mutation gate remains closed for artifact-only evidence.
"""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
import yaml

from agent_os_execution_service import ckr6_mutation_gate as gate
from agent_os_execution_service.ckr6_production import autonomous_service as service_mod
from agent_os_execution_service.ckr6_production import gate_evidence
from agent_os_execution_service.ckr6_production.github_transport import (
    GitHubRestTransport, GitHubTransportError,
)
from agent_os_execution_service.ckr6_production.http import HttpResponse
from test_ckr6_autonomous_e2e import (  # noqa: F401 - ``world`` is the shared fixture
    A, B, C, GATE_FILE, ISSUE, PR, REPO, VALIDATION_FILE, WRITER, registered, world,
)

ROOT = next(p for p in Path(__file__).resolve().parents if (p / ".github").is_dir())
WORKFLOWS = ROOT / ".github/workflows"


@pytest.fixture
def run_gate(world, monkeypatch, tmp_path):
    """Invoke the workflow's gate entrypoint exactly as the job does."""
    def http_get(url, headers):
        response = world.gh.request("GET", url, headers=headers)
        return response.status, response.body

    reader_class = gate.PaginatedIssueCommentReader
    monkeypatch.setattr(gate, "PaginatedIssueCommentReader",
                        lambda token_provider: reader_class(token_provider=token_provider, http_get=http_get))
    monkeypatch.setattr(gate_evidence, "UrllibHttpClient", lambda **_: world.gh)
    monkeypatch.setattr(gate_evidence, "_now", lambda: world.now[0])
    monkeypatch.setenv("GITHUB_TOKEN", "read-token")
    monkeypatch.setenv("AGENT_OS_CKR6_AUTONOMY", "enabled")

    def run(head=None, body=f"Part of #{ISSUE}"):
        head = head or world.gh.head
        event = tmp_path / "event.json"
        event.write_text(json.dumps({"pull_request": {
            "number": PR, "body": body, "draft": True,
            "head": {"sha": head, "ref": "ckr6-work", "repo": {"full_name": REPO}}}}))
        out = io.StringIO()
        with redirect_stdout(out):
            code = gate.main(["--event", str(event), "--repository", REPO])
        decision = json.loads(out.getvalue())
        assert code == (0 if decision["admitted"] else 1)
        world.gh.check(GATE_FILE, head)["conclusion"] = "success" if code == 0 else "failure"
        return decision

    return run


def rejected(decision, fragment):
    assert decision["admitted"] is False, decision
    assert fragment in decision["detail"], decision


def aggregate_for(world, head, validate="success", outcome="success", frontend="success"):
    """The aggregate-gate job's three script invocations for an exact head.

    Returns (CKR6 state, published status state or None, gate open).
    """
    env = dict(
        os.environ, CKR6_AUTONOMY="enabled", CKR6_STATUS_WRITER=WRITER, CKR6_STATUS_WRITER_ID="87000", AUTHORITATIVE="true",
        REUSED="false", VALIDATE_RESULT=validate, AGGREGATE_OUTCOME=outcome, PLAN_RESULT="success",
        FRONTEND_RESULT=frontend, FRONTEND_REQUIRED="true", FRONTEND_TESTED_SHA=head,
        FRONTEND_EXPECTED_SHA=head)

    def script(*args, stdin=""):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/agent_os_aggregate_gate.py"), *args],
            input=stdin, env=env, capture_output=True, text=True, cwd=ROOT, timeout=60)

    statuses = [
        {**row, "creator": {**row["creator"], "id": 87000, "type": "Bot"}}
        for row in world.gh.statuses.get(head, [])
    ]
    resolved = script("ckr6", stdin=json.dumps(statuses))
    env["CKR6_RESULT"] = resolved.stdout.strip().removeprefix("ckr6_result=")
    published = script("status").stdout.strip()
    state = json.loads(published)["state"] if published else None
    return env["CKR6_RESULT"], state, script().returncode == 0


# ------------------------------------------------------- required acceptance
def test_a_and_b_producer_runs_do_not_bypass_protected_gate(world, run_gate):
    registered(world)

    rejected(run_gate(), "ckr6-gate-direct-evidence-missing")  # head A pushed, not yet evaluated
    world.cycle()
    gate_run_a = world.gh.check(GATE_FILE, A)["id"]
    assert (gate_run_a, "rerun") in world.gh.reruns  # host re-runs the gate, nobody else
    rejected(run_gate(), gate.DIRECT_PROGRESSION_UNVERIFIED)

    world.gh.head = B
    world.tick()
    rejected(run_gate(), "ckr6-gate-direct-evidence-missing")  # A's receipt never admits B
    world.cycle()
    assert (world.gh.check(GATE_FILE, B)["id"], "rerun") in world.gh.reruns
    rejected(run_gate(), gate.DIRECT_PROGRESSION_UNVERIFIED)

    ckr6, status, gate_open = aggregate_for(world, B)
    assert (ckr6, status, gate_open) == ("accepted", "error", False)

    assert len(world.gh.comments) == 1 and world.gh.pr_comments == []


def test_rewound_old_success_cannot_reopen_admission_or_aggregate(world, run_gate):
    """After B is accepted, an old provider success on A remains advisory only."""
    from agent_os_execution_service.ckr6_production.autonomous_dispatch import DispatchBlocked

    registered(world)
    world.cycle()  # Accept A.
    world.gh.head = B
    world.tick()
    world.cycle()  # Accept B and advance the durable cursor.
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B

    # GitHub preserves A's earlier successful status even if the PR is rewound.
    assert A in world.gh.success_heads()
    world.gh.head = A
    rejected(run_gate(), gate.DIRECT_PROGRESSION_UNVERIFIED)
    state, terminal, allowed = aggregate_for(world, A)
    assert (state, terminal, allowed) == ("accepted", "error", False)
    with pytest.raises(DispatchBlocked, match="head-not-latest-completed"):
        world.host.verify_completed(PR, A)
    assert world.store.snapshot(REPO, PR).latest_accepted_head == B


@pytest.mark.parametrize("validate,outcome,frontend", [
    ("failure", "failure", "success"),
    ("cancelled", "", "success"),
    ("success", "success", "failure"),
])
def test_accepted_ckr6_never_overrides_failed_independent_validation(
        world, run_gate, validate, outcome, frontend):
    registered(world)
    world.cycle()
    ckr6, status, gate_open = aggregate_for(world, A, validate, outcome, frontend)
    assert ckr6 == "accepted" and gate_open is False and status != "success"


# ------------------------------------------------------------- fail closed
def test_missing_owner_grant_is_rejected(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.comments.clear()  # the grant is gone from the only authority source
    rejected(run_gate(), "authorization-missing")


def test_revocation_after_evaluation_is_rejected_and_published_result_withdrawn(world, run_gate):
    approval = registered(world)
    world.cycle()
    rejected(run_gate(), gate.DIRECT_PROGRESSION_UNVERIFIED)

    world.authorize(approval, active=False)
    world.tick()
    rejected(run_gate(), "authorization-revoked")

    world.gh.check(GATE_FILE, A)["conclusion"] = "success"  # not yet re-run by anyone
    world.gh.reruns.clear()
    out = world.host.reconcile()
    assert [o.state for o in out] == ["withdrawn"]
    assert (world.gh.check(GATE_FILE, A)["id"], "rerun") in world.gh.reruns
    assert world.gh.statuses[A][0]["state"] == "failure"
    ckr6, status, gate_open = aggregate_for(world, A)
    assert (ckr6, status, gate_open) == ("blocked", "error", False)
    assert world.host.reconcile() == ()  # durable tombstone

    world.gh.comments.pop()  # deleting the revocation does not resurrect the host grant
    assert world.host.reconcile() == () and world.gh.dispatches == []


def test_superseding_owner_record_withdraws_the_earlier_result(world, run_gate):
    registered(world)
    world.cycle()
    world.authorize(world.proposal(allowed_paths=("src/a.py",)))  # owner narrows the task
    world.tick()
    rejected(run_gate(), "ckr6-gate-direct-approval-mismatch")
    assert [o.state for o in world.host.reconcile()] == ["withdrawn"]
    assert world.gh.statuses[A][0]["state"] == "failure"


def test_unavailable_owner_source_does_not_withdraw_a_result(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.comments.append({"id": 77, "user": None})  # unreadable comment population
    world.tick()
    assert [o.state for o in world.host.reconcile()] == ["blocked"]
    assert world.gh.statuses[A][0]["state"] == "success"


def test_stale_head_event_is_rejected(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.head = B
    rejected(run_gate(head=A), "head-stale")


@pytest.mark.parametrize("change", [
    {"head_branch": "ckr6-work"}, {"event": "pull_request"},
    {"path": ".github/workflows/other.yml"}, {"conclusion": "failure"},
    {"display_title": "ckr6-direct pr-1"},
], ids=lambda c: next(iter(c)))
def test_run_without_trusted_provenance_is_not_evidence(world, run_gate, change):
    registered(world)
    world.cycle()
    world.gh.runs[max(world.gh.runs)].update(change)
    rejected(run_gate(), "ckr6-gate-direct-evidence-missing")


def test_run_of_a_commit_outside_main_is_rejected(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.runs[max(world.gh.runs)]["head_sha"] = C  # e.g. a tag named "main"
    rejected(run_gate(), "ckr6-gate-direct-run-not-on-main")


def _rewrite_receipt(world, edit):
    run = max(world.gh.runs)
    data = json.loads(zipfile.ZipFile(io.BytesIO(world.gh.artifacts[run])).read("receipt.json"))
    edit(data["payload"])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("receipt.json", json.dumps(data, sort_keys=True, separators=(",", ":")))
    world.gh.artifacts[run] = buffer.getvalue()


def test_receipt_cannot_widen_the_owner_authorized_scope(world, run_gate):
    registered(world)
    world.cycle()
    _rewrite_receipt(world, lambda p: p["approval"]["allowed_paths"].append("src/outside.py"))
    rejected(run_gate(), "ckr6-gate-direct-approval-mismatch")


def test_gate_enforces_the_exact_file_scope_independently_of_the_producer(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.head = C  # touches src/outside.py
    _rewrite_receipt(world, lambda p: p.update(head_sha=C))  # a producer that failed to check
    rejected(run_gate(), "ckr6-task-approval-scope-exceeded")


def test_changed_issue_criteria_are_rejected(world, run_gate):
    registered(world)
    world.cycle()
    world.gh.issue_body += "- [ ] A new requirement.\n"
    rejected(run_gate(), "issue-changed")


def test_changed_issue_linkage_is_rejected(world, run_gate):
    registered(world)
    world.cycle()
    assert run_gate(body="Part of #1")["admitted"] is False


@pytest.mark.parametrize("mutate", [
    lambda c: c["user"].update(id=999),
    lambda c: c.update(updated_at="2026-12-07T23:59:59Z"),
], ids=["wrong-account-id", "edited"])
def test_untrustworthy_owner_record_is_rejected(world, run_gate, mutate):
    registered(world)
    world.cycle()
    mutate(world.gh.comments[0])
    rejected(run_gate(), "ckr6-owner-authorization-source-unavailable")


# ------------------------------------------------- manual route preserved
def test_direct_route_is_inert_unless_explicitly_enabled(world, run_gate, monkeypatch):
    registered(world)
    world.cycle()
    monkeypatch.delenv("AGENT_OS_CKR6_AUTONOMY")
    decision = run_gate()
    assert decision == {"admitted": False, "reason_code": gate.REQUEST_MISSING, "operation": None,
                        "status": None, "request_comment_id": None, "detail": ""}


@pytest.mark.parametrize("reason,operation,eligible", [
    (gate.REQUEST_MISSING, None, True),
    (gate.REQUEST_HEAD_UNBOUND, "issue-start", True),
    (gate.REQUEST_HEAD_UNBOUND, "failed-repair", False),
    (gate.REQUEST_STALE, "issue-start", False),
    (gate.REQUEST_UNANSWERED, "issue-start", False),
    (gate.RESULT_INVALID, "issue-start", False),
    (gate.RESULT_AMBIGUOUS, "issue-start", False),
    (gate.BOUNDARY_BLOCKED, "issue-start", False),
    (gate.REQUEST_TARGET_AMBIGUOUS, "issue-start", False),
    (gate.HEAD_PROPOSAL_UNPROVEN, None, False),
    (gate.READ_UNAVAILABLE, None, False),
])
def test_direct_evidence_never_overrides_a_manual_verdict(world, run_gate, reason, operation, eligible):
    registered(world)
    world.cycle()
    manual = gate.GateDecision(False, reason, operation=operation)
    out = gate.apply_direct_evidence(
        manual, env={"AGENT_OS_CKR6_AUTONOMY": "enabled", "GITHUB_TOKEN": "read-token"},
        repository=REPO, pr_number=PR, issue_number=ISSUE, head_sha=A)
    assert out.admitted is False
    if eligible:
        assert gate.DIRECT_PROGRESSION_UNVERIFIED in out.detail
    else:
        assert out is manual


def test_exact_file_pr_thread_route_never_uses_direct_evidence(world, run_gate):
    manual = gate.GateDecision(False, gate.REQUEST_MISSING)
    assert gate.apply_direct_evidence(
        manual, env={"AGENT_OS_CKR6_AUTONOMY": "enabled"}, repository=REPO,
        pr_number=PR, issue_number=PR, head_sha=A) is manual


# ------------------------------------------------------------- recovery
def test_validation_gate_closed_only_by_pending_ckr6_is_rerun_after_acceptance(world):
    registered(world)
    run = world.gh.check(VALIDATION_FILE, A, conclusion="failure")
    world.gh.jobs[run["id"]] = [
        {"name": "Run validation plan", "conclusion": "success"},
        {"name": "Run aggregate validation", "conclusion": "success"},
        {"name": "Agent OS aggregate gate", "conclusion": "failure"},
    ]
    world.cycle()
    assert (run["id"], "rerun-failed-jobs") in world.gh.reruns


def test_validation_gate_with_a_real_failure_is_never_rerun(world):
    registered(world)
    run = world.gh.check(VALIDATION_FILE, A, conclusion="failure")
    world.gh.jobs[run["id"]] = [
        {"name": "Run aggregate validation", "conclusion": "failure"},
        {"name": "Agent OS aggregate gate", "conclusion": "failure"},
    ]
    world.cycle()
    assert all(rid != run["id"] for rid, _ in world.gh.reruns)


def test_gate_run_still_in_progress_is_retried_until_it_can_be_rerun(world):
    registered(world)
    world.host.reconcile()
    world.run_producer()
    world.gh.check(GATE_FILE, A)["status"] = "in_progress"
    world.tick()
    out = world.host.reconcile()
    assert (out[0].state, out[0].reason) == ("retry-pending", "ckr6-aggregate-gate-rerun-pending")
    assert world.gh.reruns == []
    world.gh.check(GATE_FILE, A)["status"] = "completed"
    world.tick(3600)
    assert world.host.reconcile()[0].state == "verified-current-head"
    assert (world.gh.check(GATE_FILE, A)["id"], "rerun") in world.gh.reruns


def test_dispatch_intent_is_durable_before_the_provider_call(world, monkeypatch):
    registered(world)

    calls = []

    def lost_acknowledgement(*args, **kwargs):
        calls.append((args, kwargs))
        raise SystemExit("killed after the provider accepted the dispatch")

    with monkeypatch.context() as patch:
        patch.setattr(world.host._transport, "dispatch_workflow", lost_acknowledgement)
        with pytest.raises(SystemExit):
            world.host.reconcile()
        world.tick()
        assert world.host.reconcile()[0].state == "idle"
        world.tick(1800)
        out = world.host.reconcile()[0]
        assert (out.state, out.reason) == ("blocked", "ckr6-dispatch-unclaimed-reconcile-required")
    assert len(calls) == 1


def test_producer_runs_that_never_claim_do_not_redispatch_forever(world):
    registered(world)
    assert world.host.reconcile()[0].state == "producer-dispatched"
    for _ in range(2):
        world.tick(1801)
        out = world.host.reconcile()[0]
        assert (out.state, out.reason) == ("blocked", "ckr6-dispatch-unclaimed-reconcile-required")
    assert len(world.gh.dispatches) == 1


# ---------------------------------------------------------- workflow wiring

def test_producer_run_name_is_the_title_the_gate_selects():
    text = (WORKFLOWS / "agent-os-ckr6-autonomous-producer.yml").read_text(encoding="utf-8")
    name = yaml.safe_load(text)["run-name"]
    assert name.replace("${{ inputs.pr_number }}", str(PR)) == service_mod.producer_run_title(PR)


def test_mutation_gate_workflow_enables_direct_route_only_by_variable_with_same_permissions():
    workflow = yaml.safe_load((WORKFLOWS / GATE_FILE).read_text(encoding="utf-8"))
    assert workflow["permissions"] == {"actions": "read", "contents": "read", "issues": "read"}
    (step,) = [item for item in workflow["jobs"]["mutation-gate"]["steps"]
               if item["name"] == "Evaluate CKR6 mutation boundary"]
    assert step["env"]["AGENT_OS_CKR6_AUTONOMY"] == "${{ vars.AGENT_OS_CKR6_AUTONOMY }}"


# ---------------------------------------------------- unchanged prior behaviour
def test_empty_201_body_is_tolerated_only_for_reruns():
    class EmptyCreated:
        def request(self, *args, **kwargs):
            return HttpResponse(201, {}, b"")

    transport = GitHubRestTransport(EmptyCreated(), repository=REPO, token_source=lambda: "t")
    transport.rerun_workflow_run("1")
    with pytest.raises(GitHubTransportError, match="github-response-invalid"):
        transport.create_commit_status(A, state="success", context="c", description="d")


@pytest.mark.parametrize("manual_detail,expected", [
    ("manual remediation", "manual remediation; direct evidence: why"),
    (None, "direct evidence: why"),
])
def test_direct_rejection_keeps_the_manual_verdict_and_its_detail(monkeypatch, manual_detail, expected):
    def blocked(*args, **kwargs):
        raise gate_evidence.DirectEvidenceBlocked("why")

    monkeypatch.setattr(gate_evidence, "verify_direct_admission", blocked)
    manual = gate.GateDecision(False, gate.REQUEST_HEAD_UNBOUND, detail=manual_detail)
    decision = gate.apply_direct_evidence(
        manual, env={"AGENT_OS_CKR6_AUTONOMY": "enabled", "GITHUB_TOKEN": "t"},
        repository=REPO, pr_number=PR, issue_number=ISSUE, head_sha=A)
    assert (decision.admitted, decision.reason_code, decision.detail) == (
        False, manual.reason_code, expected)
