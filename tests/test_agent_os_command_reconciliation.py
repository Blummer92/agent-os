"""Offline commands-versus-receipts reconciliation, no external execution."""
import pytest

from scripts.agent_os_command_reconciliation import _key, reconcile

REPO = "Blummer92/agent-os"


def comment(comment_id=101, operation="resume"):
    return {"repository": REPO, "issue_number": 4254, "comment_id": comment_id,
            "actor": "Blummer92", "operation": operation}


def attempt(comment_id=101, *, operation="resume", run_id=17, run_attempt=1,
            transport="transport-accepted", **overrides):
    receipt = {
        "schema_version": 1, "repository": REPO, "issue_number": 4254,
        "comment_id": comment_id, "operation": operation,
        "run_id": run_id, "run_attempt": run_attempt,
        "logical_command_key": _key(REPO, 4254, comment_id, operation),
        "terminal_command_disposition": False,
        "retry_authorized": False,
        "external_effect_disposition": "unverified",
        "transport_disposition": transport,
    }
    receipt.update(overrides)
    return {"repository": REPO, "event": "issue_comment",
            "operation": operation, "run_id": run_id,
            "run_attempt": run_attempt, "receipt": receipt}


def test_no_run_is_not_assumed_unexecuted():
    rows = reconcile([comment()], [])
    assert rows[0]["reconciliation_status"] == "no-started-run-receipt"
    assert rows[0]["retry_authorized"] is False
    assert rows[0]["terminal_command_disposition"] is False


def test_evidenced_transport_still_does_not_certify_external_effects():
    rows = reconcile([comment()], [attempt()])
    assert rows[0]["reconciliation_status"] == "accepted-execution-unverified"
    assert rows[0]["requires_manual_review"] is True
    assert rows[0]["retry_authorized"] is False


def test_rejected_transport_does_not_authorize_replay():
    rows = reconcile([comment()], [attempt(transport="transport-rejected")])
    assert rows[0]["reconciliation_status"] == "transport-rejected"
    assert rows[0]["retry_authorized"] is False


def test_duplicate_or_replayed_delivery_is_not_accepted():
    rows = reconcile([comment()], [attempt(), attempt(run_id=18, run_attempt=2)])
    assert rows[0]["reconciliation_status"] == "duplicate-or-replayed-attempt"


@pytest.mark.parametrize("field,value", [
    ("logical_command_key", "0"*64),
    ("operation", "notion-read"),
    ("retry_authorized", True),
    ("external_effect_disposition", "persisted"),
    ("terminal_command_disposition", True),
])
def test_mismatched_or_authoritative_receipt_rejected(field, value):
    run = attempt()
    run["receipt"][field] = value
    if field in ("logical_command_key", "operation"):
        with pytest.raises(ValueError, match="run-command-identity-mismatch"):
            reconcile([comment()], [run])
    else:
        rows = reconcile([comment()], [run])
        assert rows[0]["reconciliation_status"] == "receipt-invalid-or-incomplete"


@pytest.mark.parametrize("kind", ["duplicate-comment", "duplicate-run", "wrong-actor", "wrong-repo"])
def test_bad_provider_records_fail_closed(kind):
    commands = [comment()]
    runs = [attempt()]
    if kind == "duplicate-comment":
        commands.append(comment())
    if kind == "duplicate-run":
        runs.append(attempt())
    if kind == "wrong-actor":
        commands[0]["actor"] = "untrusted-agent"
    if kind == "wrong-repo":
        commands[0]["repository"] = "untrusted/repo"
    with pytest.raises(ValueError):
        reconcile(commands, runs)


def test_reordered_input_produces_stable_sorted_output():
    commands = [comment(102), comment(101)]
    runs = [attempt(101), attempt(102)]
    assert reconcile(commands, runs) == reconcile(list(reversed(commands)), list(reversed(runs)))


def test_bounded_input_refused():
    with pytest.raises(ValueError):
        reconcile([comment(i + 1) for i in range(501)], [])
