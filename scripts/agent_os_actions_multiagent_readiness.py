"""Read-only Option B qualification evidence for GitHub-hosted Actions.

This does not dispatch work, obtain credentials, install integrations, or grant
coding authority. It inventories source adapters for four agent surfaces and
records why the existing Scheduler's durable claim is not transferable to an
ephemeral runner. No workflow artifact produced here is a Scheduler claim.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
_SCHEMA = "agent-os.actions-multiagent-readiness.v1"
_SOURCES = {
    "claude": (
        "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
        "coding_worker_claude_scheduler_host.py",
    ),
    "muse": ("scripts/agent_os_issue_acceptance/session_closure_adapter.py",),
    "chatgpt": ("02_Agent_Overlays/chatgpt-orchestrator.md",),
    # No reviewed Instinct execution adapter has been identified on main.
    "instinct": (),
}
_SURFACES = {
    "claude": "protected-claude-worker",
    "muse": "connected-github-agent-session",
    "chatgpt": "connected-chatgpt-orchestrator",
    "instinct": "unverified-execution-adapter",
}


def evaluate(*, root: Path, expected_sha: str, actual_sha: str) -> dict[str, object]:
    """Report source presence, never infer runtime availability or authority."""
    if not isinstance(expected_sha, str) or _SHA.fullmatch(expected_sha) is None:
        raise ValueError("expected-sha-invalid")
    if not isinstance(actual_sha, str) or _SHA.fullmatch(actual_sha) is None:
        raise ValueError("actual-sha-invalid")
    if expected_sha != actual_sha:
        raise ValueError("source-head-mismatch")
    if not root.is_dir():
        raise ValueError("checkout-missing")

    agents = {}
    for agent, files in _SOURCES.items():
        source_present = bool(files) and all((root / file).is_file() for file in files)
        agents[agent] = {
            "surface": _SURFACES[agent],
            "source_contract_present": source_present,
            "runtime_connection_verified": False,
            "authorization_verified": False,
            "provider_receipt_verified": False,
        }
    scheduler_path = (
        root / "08_Tooling/workflow-scheduler/src/workflow_scheduler/"
        "execution/executor.py"
    )
    protected_path = (
        root / "08_Tooling/agent-os-execution-service/src/"
        "agent_os_execution_service/ckr6_actions_protected_host.py"
    )
    report = {
        "schema": _SCHEMA,
        "repository": "Blummer92/agent-os",
        "source_sha": actual_sha,
        "runner_class": "github-hosted-ephemeral",
        "scheduler_source_present": scheduler_path.is_file(),
        "protected_dispatch_source_present": protected_path.is_file(),
        "agents": agents,
        "required_before_activation": [
            "original-owner-coding-grant",
            "shared-atomic-one-use-scheduler-claim",
            "uncertain-outcome-recovery",
            "independent-current-ckr6-admission",
            "approved-isolated-agent-execution-ports",
            "independent-provider-delivery-receipts",
            "independent-publication-grant-and-credential-isolation",
        ],
        "execution_authorized": False,
        "provider_invoked": False,
        "durable_claim_verified": False,
        "independent_qa_verified": False,
        "production_activated": False,
        "disposition": "blocked-needs-protected-execution-binding",
    }
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    report["evidence_sha256"] = hashlib.sha256(canonical).hexdigest()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        actual_sha = subprocess.check_output(
            ["git", "-C", str(args.root), "rev-parse", "HEAD"],
            text=True, stderr=subprocess.DEVNULL,
        ).strip()
        report = evaluate(root=args.root, expected_sha=args.expected_sha,
                          actual_sha=actual_sha)
        if (report["execution_authorized"] is not False
                or report["disposition"] != "blocked-needs-protected-execution-binding"):
            raise ValueError("untrusted-readiness-disposition")
        if not args.output.parent.is_dir():
            raise ValueError("output-parent-missing")
        args.output.write_text(
            json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"multiagent-readiness-refused: {type(exc).__name__}", flush=True)
        return 2
    print("multiagent-readiness: evidence-only; coding blocked", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
