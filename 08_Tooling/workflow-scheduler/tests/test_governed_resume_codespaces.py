"""Contract tests for the real Codespaces governed-resume consumer (#3101)."""
from __future__ import annotations

import json
import subprocess
from dataclasses import replace

from workflow_scheduler.governance.dev_validation_codespaces import CodespaceSelection
from workflow_scheduler.governance.github_issue_comment_ingress import IssueCommentIngressResult, _logical_trigger_id, ingress_result_from_file
from workflow_scheduler.governance.governed_resume_codespaces import (
    execute_governed_resume,
    _verify_host_evidence,
)

HANDOFF = "executor-handoff:" + "a" * 64
ENV = {
    "GH_TOKEN": "fixture-read-token",
    "AGENT_OS_CHECKPOINT_STORE_ROOT": "/workspaces/agent-os-state/checkpoints",
    "AGENT_OS_REPOSITORY_ROOT": "/workspaces/agent-os",
    "AGENT_OS_WORKSPACE_PARENT": "/workspaces",
    "AGENT_OS_LEASE_DIRECTORY": "/workspaces/agent-os-state/leases",
}
SHA = "b" * 40
NAME = "qualified-codespace"


def ingress() -> IssueCommentIngressResult:
    return IssueCommentIngressResult(
        schema_version="1.0", status="accepted", reason="accepted-envelope",
        repository="Blummer92/agent-os", issue_number=3101, comment_id=1,
        actor="Blummer92", handoff_id_or_none=HANDOFF,
        logical_trigger_id_or_none=_logical_trigger_id("Blummer92/agent-os", 3101, HANDOFF),
        run_attempt=1,
    )


def host(*, count=1, status="completed"):
    return {
        "schema": "agent-os-governed-resume-host-evidence/v1",
        "handoff_id": HANDOFF, "status": status, "reason_codes": [],
        "scheduler_dispatch_count": count, "accepted": count == 1,
        "scheduler_invocation_id": "scheduler-id" if count else None,
        "execution_id": "result-id" if count else None,
        "terminal_status": "succeeded" if count else "blocked-before-execution",
        "termination_confirmed": True, "lease_released": True,
        "cleanup_complete": True, "retained_lease": False,
        "quarantined": False, "evidence_refs": [],
    }


def test_verified_host_receipt_rejects_forged_identity_or_count():
    assert _verify_host_evidence(host(), HANDOFF) is not None
    assert _verify_host_evidence(host(), "executor-handoff:" + "f" * 64) is None
    forged = host()
    forged["scheduler_dispatch_count"] = True
    assert _verify_host_evidence(forged, HANDOFF) is None


def test_invalid_ingress_and_missing_bindings_never_contact_provider():
    def forbidden(*args, **kwargs):
        raise AssertionError("provider must not be contacted")
    for request in (replace(ingress(), actor="attacker"),
                    replace(ingress(), run_attempt=2),
                    replace(ingress(), handoff_id_or_none=None)):
        assert execute_governed_resume(request, run=forbidden, environ=ENV)["dispatch_status"] == "blocked"
    assert execute_governed_resume(ingress(), run=forbidden, environ={})["dispatch_status"] == "blocked"


def test_codespaces_handoff_success_and_no_gce_fallback(monkeypatch):
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME,
        state="Available",
    ))
    calls = []
    def run(argv, *, timeout):
        calls.append(argv)
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "rev-parse HEAD" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "printf %s" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, NAME, "")
        assert "governed_resume_entrypoint" in argv[-1]
        assert "--handoff-id " + HANDOFF in argv[-1]
        return subprocess.CompletedProcess(argv, 0, json.dumps(host()), "")
    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["dispatch_status"] == "dispatched"
    assert result["scheduler_invoked"] is True
    assert len(calls) == 4
    assert all(call[0] == "gh" for call in calls)
    assert not any("gcloud" in str(call) for call in calls)


def test_remote_host_needs_decision_is_not_reported_as_dispatched(monkeypatch):
    """A schema-valid host warning after dispatch is not a green completion."""
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME,
        state="Available",
    ))
    evidence = host(count=1, status="needs-decision")
    evidence["terminal_status"] = "evidence-incomplete"
    evidence["reason_codes"] = ["host-evidence-identifier-too-long"]

    def run(argv, *, timeout):
        if argv[:2] == ["gh", "api"] or "rev-parse HEAD" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, SHA + chr(10), "")
        if "printf %s" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, NAME, "")
        assert "governed_resume_entrypoint" in argv[-1]
        return subprocess.CompletedProcess(argv, 0, json.dumps(evidence), "")

    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["dispatch_status"] == "needs-decision"
    assert result["dispatch_reason"] == "governed-resume-host-needs-decision"
    assert result["outcome_uncertain"] is True
    assert result["scheduler_invoked"] is None


def test_stale_head_refuses_before_dispatch(monkeypatch):
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME,
        state="Available",
    ))
    calls = []
    def run(argv, *, timeout):
        calls.append(argv)
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "f" * 40 + "\n", "")
    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["dispatch_reason"] == "governed-resume-remote-head-stale"
    assert len(calls) == 2


def test_remote_transport_failure_is_uncertain_not_retryable(monkeypatch):
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME,
        state="Available",
    ))
    def run(argv, *, timeout):
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "rev-parse HEAD" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "printf %s" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, NAME, "")
        raise subprocess.TimeoutExpired(argv, timeout)
    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["outcome_uncertain"] is True
    assert result["scheduler_invoked"] is None
    assert result["dispatch_status"] == "needs-decision"


def test_cli_transport_and_result_output_contract(tmp_path, monkeypatch, capsys):
    """Keep the public CLI flags and bounded result emission through the refactor."""
    import workflow_scheduler.governance.governed_resume_codespaces as module

    transport = tmp_path / "ingress.json"
    transport.write_text("{}", encoding="utf-8")
    output = tmp_path / "nested" / "receipt.json"
    observed = []

    def read_ingress(path):
        observed.append(path)
        return ingress()

    def handle(request):
        assert request.handoff_id_or_none == HANDOFF
        return {"dispatch_status": "blocked", "dispatch_reason": "fixture-blocked"}

    monkeypatch.setattr(module, "ingress_result_from_file", read_ingress)
    monkeypatch.setattr(module, "execute_governed_resume", handle)

    from workflow_scheduler.governance.codespaces_first_route import main

    assert main(["resume", "--transport", str(transport), "--result-output", str(output)]) == 0
    assert observed == [transport]
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "dispatch_status": "blocked", "dispatch_reason": "fixture-blocked"
    }
    assert json.loads(capsys.readouterr().out) == {
        "dispatch_status": "blocked", "dispatch_reason": "fixture-blocked"
    }


def test_missing_or_invalid_remote_credential_never_dispatches(monkeypatch):
    """A local GH_TOKEN does not prove the Codespace has its own token."""
    import workflow_scheduler.governance.governed_resume_codespaces as module

    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME,
        state="Available",
    ))
    for response in ("missing-host-credential", "invalid-host-credential"):
        commands = []

        def run(argv, *, timeout):
            commands.append(argv)
            if argv[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
            if "rev-parse HEAD" in argv[-1]:
                return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
            assert "gh auth status" in argv[-1]
            return subprocess.CompletedProcess(argv, 0, response, "")

        result = execute_governed_resume(ingress(), run=run, environ=ENV)
        assert result["dispatch_status"] == "blocked"
        assert result["dispatch_reason"] == "governed-resume-remote-credential-unavailable"
        assert result["scheduler_invoked"] is False
        assert len(commands) == 3
        assert not any("governed_resume_entrypoint" in str(command) for command in commands)


def test_remote_authenticated_session_without_codespace_name(monkeypatch):
    """Missing remote CODESPACE_NAME does not refute the verified SSH target."""
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME, state="Available",
    ))
    calls = []
    def run(argv, *, timeout):
        calls.append(argv)
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "rev-parse HEAD" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "gh auth status" in argv[-1]:
            assert "${CODESPACE_NAME:-}" in argv[-1]
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert "governed_resume_entrypoint" in argv[-1]
        return subprocess.CompletedProcess(argv, 0, json.dumps(host()), "")
    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["dispatch_status"] == "dispatched"
    assert result["scheduler_invoked"] is True
    assert len(calls) == 4


def test_conflicting_remote_codespace_name_refuses_before_dispatch(monkeypatch):
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME, state="Available",
    ))
    calls = []
    def run(argv, *, timeout):
        calls.append(argv)
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        if "rev-parse HEAD" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
        assert "gh auth status" in argv[-1]
        return subprocess.CompletedProcess(argv, 0, "wrong-codespace", "")
    result = execute_governed_resume(ingress(), run=run, environ=ENV)
    assert result["dispatch_status"] == "blocked"
    assert result["dispatch_reason"] == "governed-resume-codespace-identity-mismatch"
    assert result["scheduler_invoked"] is False
    assert len(calls) == 3

def test_transport_identity_roundtrip_refuses_conflicting_fields(tmp_path):
    from workflow_scheduler.governance.governed_resume_codespaces import _valid_ingress
    original = ingress()
    path = tmp_path / "transport.json"
    assert _valid_ingress(original)
    cases = [
        ("ppux_projection_branch_or_none", "forged-branch"),
        ("codespace_implementation_handoff_id_or_none", "conflicting-handoff"),
        ("dev_validation_sha_or_none", "b" * 40),
        ("ready_recovery_pr_number_or_none", 4581),
        ("actor", "mallory"),
        ("logical_trigger_id_or_none", "issue-comment-trigger:" + "0" * 64),
        ("logical_trigger_id_or_none", "issue-comment-trigger:"),
    ]
    for key, value in cases:
        candidate = replace(original, **{key: value})
        path.write_text(json.dumps(candidate.to_dict()), encoding="utf-8")
        restored = ingress_result_from_file(path)
        assert getattr(restored, key) == value
        assert not _valid_ingress(restored), key
    path.write_text(json.dumps(original.to_dict()), encoding="utf-8")
    assert _valid_ingress(ingress_result_from_file(path))


def test_host_receipt_and_terminal_inconsistency_require_reconciliation(monkeypatch):
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace", lambda run: CodespaceSelection(
        selected=True, reason="codespaces-current", codespace_name=NAME, state="Available"
    ))
    unrecorded = host()
    unrecorded["reason_codes"] = ["completion-receipt-unrecorded"]
    missing_ids = host()
    missing_ids["execution_id"] = None
    inconsistent = host(status="blocked")
    inconsistent["execution_id"] = None
    for evidence in (unrecorded, missing_ids, inconsistent):
        calls = []
        def run(argv, *, timeout):
            calls.append(argv)
            if argv[:2] == ["gh", "api"] or "rev-parse HEAD" in argv[-1]:
                return subprocess.CompletedProcess(argv, 0, SHA + "\n", "")
            if "gh auth status" in argv[-1]:
                return subprocess.CompletedProcess(argv, 0, NAME, "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(evidence), "")
        result = execute_governed_resume(ingress(), run=run, environ=ENV)
        assert len(calls) == 4
        assert result["dispatch_status"] == "needs-decision"
        assert result["dispatch_reason"] == "governed-resume-reconciliation-required"
        assert result["outcome_uncertain"] is True
        assert result["scheduler_invoked"] is None
        assert result["host_terminal_status"] == evidence["terminal_status"]
    assert result["completion_receipt_status"] == "not-independently-verified"

def test_all_governed_resume_security_identity_fields_refuse_conflicts(tmp_path):
    """Round-trip all declared operation selectors, not only a hand-picked set."""
    from dataclasses import fields
    from workflow_scheduler.governance.governed_resume_codespaces import _valid_ingress
    original = ingress()
    path = tmp_path / "transport.json"
    assert _valid_ingress(original)
    for field in fields(original):
        if not field.init or not field.name.endswith("_or_none"):
            continue
        if field.name in ("handoff_id_or_none", "logical_trigger_id_or_none"):
            continue
        candidate = replace(original, **{field.name: "conflicting-selector"})
        path.write_text(json.dumps(candidate.to_dict()), encoding="utf-8")
        assert not _valid_ingress(ingress_result_from_file(path)), field.name
    for key, value in (
        ("schema_version", "2.0"), ("status", "blocked"),
        ("reason", "accepted-dev-validation-envelope"),
        ("repository", "attacker/repo"), ("actor", "mallory"),
        ("comment_id", 0), ("comment_id", True),
        ("issue_number", "3101"), ("issue_number", True),
        ("run_attempt", 2), ("run_attempt", True),
        ("handoff_id_or_none", "executor-handoff:" + "B" * 64),
        ("logical_trigger_id_or_none", "issue-comment-trigger:" + "0" * 64),
    ):
        candidate = replace(original, **{key: value})
        path.write_text(json.dumps(candidate.to_dict()), encoding="utf-8")
        assert not _valid_ingress(ingress_result_from_file(path)), key
    # Matching digest isolates issue-number boundaries from digest rejection.
    for issue, admitted in ((0, False), (1, True)):
        candidate = replace(
            original, issue_number=issue,
            logical_trigger_id_or_none=_logical_trigger_id("Blummer92/agent-os", issue, HANDOFF),
        )
        assert _valid_ingress(candidate) is admitted


def test_host_evidence_schema_adversarial_boundary_matrix():
    """Malformed identities, flags, sizes and counts must never validate."""
    valid = host()
    blocked = host(count=0, status="blocked")
    assert _verify_host_evidence(valid, HANDOFF) is not None
    assert _verify_host_evidence(blocked, HANDOFF) is not None
    for key, invalid in (
        ("scheduler_dispatch_count", 2), ("scheduler_dispatch_count", -1),
        ("scheduler_dispatch_count", True), ("accepted", 1),
        ("status", ""), ("status", "s" * 81), ("status", 1),
        ("reason_codes", "bad"), ("reason_codes", None),
        ("reason_codes", ["valid"] * 33), ("reason_codes", [""]),
        ("reason_codes", ["r" * 161]), ("reason_codes", [1]),
        ("reason_codes", [None]), ("evidence_refs", "bad"),
        ("evidence_refs", None), ("evidence_refs", ["a"] * 33),
        ("evidence_refs", [None]), ("evidence_refs", ["r" * 257]),
        ("scheduler_invocation_id", 3), ("execution_id", 3),
        ("terminal_status", 3), ("scheduler_invocation_id", "r" * 257),
        ("execution_id", "r" * 257), ("terminal_status", "r" * 257),
    ):
        candidate = {**valid, key: invalid}
        assert _verify_host_evidence(candidate, HANDOFF) is None, key
    for name in ("termination_confirmed", "lease_released", "cleanup_complete",
                 "retained_lease", "quarantined"):
        assert _verify_host_evidence({**valid, name: None}, HANDOFF) is None
    for name, bad in (
        ("scheduler_invocation_id", "invocation"),
        ("execution_id", "execution"),
        ("retained_lease", True), ("quarantined", True),
    ):
        assert _verify_host_evidence({**blocked, name: bad}, HANDOFF) is None, name
    for name in ("retained_lease", "quarantined"):
        assert _verify_host_evidence({**valid, name: True}, HANDOFF) is not None
    for status in ("s", "s" * 80):
        assert _verify_host_evidence({**valid, "status": status}, HANDOFF) is not None
    for reasons in (["r"] * 32, ["r" * 160]):
        assert _verify_host_evidence({**valid, "reason_codes": reasons}, HANDOFF) is not None
    for refs in (["r"] * 32, ["r" * 256]):
        assert _verify_host_evidence({**valid, "evidence_refs": refs}, HANDOFF) is not None
    for name in ("scheduler_invocation_id", "execution_id", "terminal_status"):
        assert _verify_host_evidence({**valid, name: "r" * 256}, HANDOFF) is not None

def test_receipt_reconciliation_distinguishes_all_terminal_states():
    from workflow_scheduler.governance.governed_resume_codespaces import _receipt_requires_reconciliation
    completed = host()
    assert _receipt_requires_reconciliation(completed) is False
    assert _receipt_requires_reconciliation({**completed, "terminal_status": "validation-failed"}) is True
    assert _receipt_requires_reconciliation({**completed, "reason_codes": ["completion-receipt-unrecorded"]}) is True
    for key in ("scheduler_invocation_id", "execution_id"):
        assert _receipt_requires_reconciliation({**completed, key: None}) is True
    for status in ("blocked", "unexpected"):
        assert _receipt_requires_reconciliation({**completed, "status": status}) is True
    for status in ("failed", "cancelled", "timed-out", "quarantined"):
        assert _receipt_requires_reconciliation({**completed, "status": status, "terminal_status": status}) is False
    for status in ("blocked", "needs-decision"):
        assert _receipt_requires_reconciliation(host(count=0, status=status)) is False
    assert _receipt_requires_reconciliation({**completed, "status": "needs-decision"}) is False


def test_conflicting_transport_file_cli_fails_before_codespaces(monkeypatch, tmp_path):
    """Real CLI must reject conflicting serialized identities without provider IO."""
    from workflow_scheduler.governance.codespaces_first_route import main
    import workflow_scheduler.governance.governed_resume_codespaces as module
    monkeypatch.setattr(module, "resolve_current_codespace",
                        lambda _: (_ for _ in ()).throw(AssertionError("provider contacted")))
    original = ingress()
    for extra in (
        {"ppux_projection_branch_or_none": "forged"},
        {"codespace_implementation_handoff_id_or_none": "forged"},
        {"logical_trigger_id_or_none": "issue-comment-trigger:"},
    ):
        transport = tmp_path / "transport.json"
        output = tmp_path / "nested" / "result.json"
        transport.write_text(json.dumps({**original.to_dict(), **extra}), encoding="utf-8")
        assert main(["resume", "--transport", str(transport), "--result-output", str(output)]) == 0
        result = json.loads(output.read_text(encoding="utf-8"))
        assert result["dispatch_status"] == "blocked"
        assert result["dispatch_reason"] == "invalid-governed-resume-envelope"
        assert result["scheduler_invoked"] is False


def test_host_rejects_out_of_range_dispatch_count_even_with_matching_accepted_flag():
    """Count bounds must stand independently from the boolean equivalence check."""
    for count in (-2, -1, 2, 3):
        evidence = host()
        evidence["scheduler_dispatch_count"] = count
        evidence["accepted"] = (count == 1)
        assert _verify_host_evidence(evidence, HANDOFF) is None, count

