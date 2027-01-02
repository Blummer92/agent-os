#!/usr/bin/env python3
"""Audit externally configured CKR6 write-boundary readiness (read-only).

No credentials are accepted as arguments and no GitHub mutation is performed.
`gh` must be installed and authenticated to a *read-only* audit identity.
This is an acceptance tool, not an enforcement gateway or production proof.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys


REPOSITORY = "Blummer92/agent-os"
REQUIRED_WORKFLOW = "agent-os-ckr6-prewrite.yml"
PROTECTED_ENVIRONMENT = "agent-os-ckr6-protected"


def _read(path: str) -> object:
    proc = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError("github-audit-read-unavailable") from None
    try:
        return json.loads(proc.stdout)
    except (TypeError, ValueError):
        raise RuntimeError("github-audit-response-invalid") from None


def audit(repo: str = REPOSITORY) -> dict[str, object]:
    if repo != REPOSITORY:
        raise ValueError("github-repository-unapproved")
    # Only GET requests. No branch, workflow, permission, or token changes.
    rules = _read(f"repos/{repo}/rulesets")
    environment = _read(f"repos/{repo}/environments/{PROTECTED_ENVIRONMENT}")
    workflow = _read(f"repos/{repo}/actions/workflows/{REQUIRED_WORKFLOW}")
    if not isinstance(rules, list) or not isinstance(environment, dict) or not isinstance(workflow, dict):
        raise RuntimeError("github-audit-response-invalid")
    active = [r for r in rules if isinstance(r, dict) and r.get("enforcement") == "active"]
    deployment_rules = environment.get("protection_rules")
    reviewer_rule = isinstance(deployment_rules, list) and any(
        isinstance(item, dict) and item.get("type") == "required_reviewers"
        for item in deployment_rules
    )
    return {
        "repository": repo,
        "active_ruleset_count": len(active),
        "protected_environment_reviewers_configured": reviewer_rule,
        "trusted_workflow_present": workflow.get("name") is not None,
        # These cannot be established by read-only repo API calls alone.
        "chatgpt_connector_contents_read_only": "NOT_VERIFIED",
        "publisher_app_permissions_isolated": "NOT_VERIFIED",
        "protected_runner_bound_and_qualified": "NOT_VERIFIED",
        "ckr6_producer_and_host_live_canary": "NOT_RUN",
        "production_enforcement_qualified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only CKR6 external write-boundary audit")
    parser.add_argument("--repository", default=REPOSITORY)
    args = parser.parse_args(argv)
    try:
        report = audit(args.repository)
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"qualified": False, "error": str(exc)}), file=sys.stdout)
        return 2
    print(json.dumps(report, sort_keys=True, indent=2))
    # Fail closed until host/App isolation, actor identity, runner, actual
    # denied direct write and admitted protected write have live evidence.
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
