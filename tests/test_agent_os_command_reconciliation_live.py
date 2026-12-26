"""Read-only GitHub API reconciliation: evidence, safety, and bounded scans."""
import io
import json
from datetime import datetime, timezone
import zipfile
import pytest
from scripts.agent_os_command_reconciliation_live import (
    _artifact_receipt, _pages, observe, _NoCredentialRedirect,
)
from scripts.agent_os_command_reconciliation import _key

REPO = "Blummer92/agent-os"
NOW = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
def stamp(): return "2026-12-11T17:00:00Z"

def sample():
    comment = {"id": 321, "created_at": stamp(), "updated_at": stamp(), "user": {"login": "Blummer92", "id": 32861845},
               "body": "/agent-os resume executor-handoff:" + "a"*64,
               "issue_url": "https://api.github.com/repos/Blummer92/agent-os/issues/4254"}
    issue = {"number": 4254}
    run = {"id": 876, "run_attempt": 1, "event": "issue_comment",
           "path": ".github/workflows/agent-os-governed-invocation.yml",
           "repository": {"full_name": REPO}, "created_at": stamp()}
    receipt = {"schema_version": 1, "repository": REPO, "issue_number": 4254,
               "comment_id": 321, "operation": "resume", "run_id": 876,
               "run_attempt": 1, "logical_command_key": _key(REPO,4254,321,"resume"),
               "external_effect_disposition": "unverified",
               "transport_disposition": "transport-accepted",
               "terminal_command_disposition": False, "retry_authorized": False}
    artifact = {"id": 599, "name": "agent-os-command-receipt-876-1", "expired": False}
    def zipbytes(contents=receipt):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("command-reconciliation.json", json.dumps(contents))
        return data.getvalue()
    return comment, issue, run, artifact, zipbytes

def calls(*, omit_artifact=False, change_issue=False):
    comment, issue, run, artifact, zipped = sample()
    if change_issue: issue["number"] = 999
    def fetch(path):
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            return [comment]
        if path == "repos/Blummer92/agent-os/issues/4254":
            return issue
        if path.startswith("repos/Blummer92/agent-os/actions/workflows/"):
            return {"workflow_runs":[run]}
        if path == "repos/Blummer92/agent-os/actions/runs/876/jobs?per_page=100":
            return {"total_count":1,"jobs":[{"name":"Validate and transport bounded Agent OS invocation","status":"completed","conclusion":"success"}]}
        if path == "repos/Blummer92/agent-os/actions/runs/876/artifacts?per_page=100":
            return {"total_count":0 if omit_artifact else 1,
                    "artifacts":[] if omit_artifact else [artifact]}
        raise AssertionError(path)
    def download(path):
        assert path == "repos/Blummer92/agent-os/actions/artifacts/599/zip"
        return zipped()
    return fetch, download

def test_verified_provider_history_returns_non_authorizing_receipt():
    fetch, download = calls()
    out=observe(fetch,download,now=NOW)
    assert out["source_commands"]==1 and out["source_runs"]==1
    assert out["findings"][0]["reconciliation_status"]=="accepted-execution-unverified"
    assert out["findings"][0]["retry_authorized"] is False
    assert out["external_writes"]==0 and out["auto_retries"]==0

def test_missing_archive_cannot_be_called_completed():
    fetch, download = calls(omit_artifact=True)
    out=observe(fetch,download,now=NOW)
    assert out["missing_artifact_runs"]==1
    assert out["findings"][0]["reconciliation_status"]=="no-started-run-receipt"

def test_wrong_original_issue_identity_fails_closed():
    fetch, download=calls(change_issue=True)
    with pytest.raises(ValueError,match="source-issue-identity-invalid"):
        observe(fetch,download,now=NOW)

def test_duplicate_archive_member_fails_closed():
    with pytest.raises(ValueError,match="receipt-archive-invalid"):
        _artifact_receipt(lambda _: corrupt_zip(), 599)

def corrupt_zip():
    data=io.BytesIO()
    with zipfile.ZipFile(data,"w") as z:
        z.writestr("command-reconciliation.json","{}")
        z.writestr("extra.json","{}")
    return data.getvalue()

def test_provider_pagination_refuses_overflow():
    def many(_): return [{"created_at":stamp()} for _ in range(100)]
    with pytest.raises(ValueError,match="provider-audit-window-truncated"):
        _pages(many,"repos/Blummer92/agent-os/issues/comments?sort=created&direction=desc",
               datetime(2026,12,11,16,tzinfo=timezone.utc))

def test_auth_redirect_strips_sensitive_authorization():
    from urllib.request import Request
    req=Request("https://api.github.com/repos/Blummer92/agent-os/actions/artifacts/3/zip",
                headers={"Authorization":"Bearer protected","X-GitHub-Api-Version":"2022-11-28"})
    next_req=_NoCredentialRedirect().redirect_request(
        req,None,302,"Found",{},"https://objects.example.invalid/archive.zip")
    assert next_req is not None
    assert not next_req.has_header("Authorization")
    assert not next_req.has_header("X-GitHub-Api-Version")


def test_unrelated_skipped_ingress_is_not_a_missing_receipt():
    fetch, download = calls(omit_artifact=True)
    def provider(path):
        if path.endswith("/jobs?per_page=100"):
            return {"total_count":1,"jobs":[{"name":"Validate and transport bounded Agent OS invocation","status":"completed","conclusion":"skipped"}]}
        return fetch(path)
    out = observe(provider, download, now=NOW)
    assert out["missing_artifact_runs"] == 0
    assert out["skipped_non_ingress_runs"] == 1


def test_unknown_ingress_job_is_explicitly_unresolved():
    fetch, download = calls(omit_artifact=True)
    def provider(path):
        if path.endswith("/jobs?per_page=100"):
            return {"total_count":0,"jobs":[]}
        return fetch(path)
    out = observe(provider, download, now=NOW)
    assert out["unknown_run_count"] == 1


def test_edited_command_cannot_be_reported_as_clean():
    fetch, download = calls()
    def provider(path):
        value = fetch(path)
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            value[0]["updated_at"] = "2026-12-11T17:01:00Z"
        return value
    out = observe(provider, download, now=NOW)
    assert out["edited_source_comments"] == 1


def test_edited_to_noncommand_keeps_unmatched_receipt_visible():
    fetch, download = calls()
    def provider(path):
        value = fetch(path)
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            value[0]["body"] = "not a command"
            value[0]["updated_at"] = "2026-12-11T17:01:00Z"
        return value
    out = observe(provider, download, now=NOW)
    assert out["source_commands"] == 0
    assert out["unmatched_receipt_runs"] == 1


def test_deleted_source_comment_keeps_unmatched_receipt_visible():
    fetch, download = calls()
    def provider(path):
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            return []
        return fetch(path)
    out = observe(provider, download, now=NOW)
    assert out["unmatched_receipt_runs"] == 1


def test_changed_operation_cannot_rebind_old_receipt():
    fetch, download = calls()
    def provider(path):
        value = fetch(path)
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            value[0]["body"] = "/agent-os diagnose"
            value[0]["updated_at"] = "2026-12-11T17:01:00Z"
        return value
    out = observe(provider, download, now=NOW)
    assert out["unmatched_receipt_runs"] == 1
    assert out["edited_source_comments"] == 1

def test_owner_login_spoof_cannot_become_reconciled_command():
    fetch, download = calls()
    def spoof(path):
        data = fetch(path)
        if path.startswith("repos/Blummer92/agent-os/issues/comments?"):
            return [{**data[0], "user": {"login": "Blummer92", "id": 123456789}}]
        return data
    result = observe(spoof, download, now=NOW)
    assert result["source_commands"] == 0
    assert result["findings"] == []
    assert result["external_writes"] == 0


def test_dedicated_commands_do_not_require_general_ingress_receipts():
    fetch, download = calls()
    commands = ("ckr6", "notion-write", "validate-draft", "recover-ready",
                "ready-admit", "merge-admit", "codespace-start")

    def provider(path):
        rows = fetch(path)
        if "/issues/comments?" in path:
            original = rows[0]
            return [
                original,
                *(dict(original, id=322 + i,
                       body=f"/agent-os {op}" if op == "codespace-start" else f"/agent-os {op} request")
                  for i, op in enumerate(commands)),
            ]
        return rows

    result = observe(provider, download, now=NOW)
    assert result["source_commands"] == 1
    assert result["unmatched_receipt_runs"] == 0
    assert result["findings"][0]["operation"] == "resume"
