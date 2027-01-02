"""Notion reads cannot trigger GCE authentication or VM dispatch (#3101).

The canonical Notion reader is GitHub-hosted. This workflow no longer
contains a GCE transport, even for malformed or stale Notion envelopes.
"""
from pathlib import Path

ROOT = Path(__file__).parents[1]
WORKFLOW = ROOT / ".github/workflows/agent-os-governed-invocation.yml"


def test_governed_workflow_has_no_gcp_auth_or_vm_dispatch() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "google-github-actions/auth@" not in text
    assert "google-github-actions/setup-gcloud@" not in text
    assert "gce_gcloud_adapter" not in text
    assert "id-token: write" not in text


def test_notion_read_route_is_explicitly_unavailable_in_this_workflow() -> None:
    from workflow_scheduler.governance.codespaces_first_route import resolve_ingress_route

    route = resolve_ingress_route({
        "schema_version": "1.0",
        "status": "accepted",
        "reason": "accepted-notion-read-envelope",
        "operation": "notion-read",
    })
    assert route["preferred"] == "none"
    assert route["reason_codes"] == ["notion-read-separate-hosted-workflow"]
    assert route["gce_fallback_allowed"] is False
