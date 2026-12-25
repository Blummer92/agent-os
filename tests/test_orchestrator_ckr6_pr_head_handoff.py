"""Guard the GitHub MCP Orchestrator's PR-head CKR6 publication contract.

These tests check the documented caller boundary against the canonical host,
bridge, and revalidation entry points. They do not claim deployment of a
GitHub event subscriber or native ChatGPT MCP tool interception.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "02_Agent_Overlays/chatgpt-orchestrator.md"
HOST = ROOT / (
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
    "ckr6_production/host.py"
)
REVALIDATOR = ROOT / (
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
    "ckr6_gate_revalidate.py"
)
COMPOSER = ROOT / (
    "08_Tooling/agent-os-execution-service/src/agent_os_execution_service/"
    "ckr6_request_composer.py"
)


def publication_contract() -> str:
    overlay = OVERLAY.read_text(encoding="utf-8")
    return overlay.split(
        "### CKR6 exact-head handoff after GitHub MCP PR publication", 1
    )[1].split("## Canonical Role", 1)[0]


def test_first_and_subsequent_head_require_distinct_verified_ckr6():
    contract = publication_contract()
    assert "An issue-start CKR6 result obtained before coding" in contract
    assert "cannot satisfy the later **PR-head** mutation gate" in contract
    assert "A newly opened Draft with head A" in contract
    assert "a synchronized" in contract
    assert "head B" in contract
    assert "distinct request and result for B" in contract
    assert "An older green check for A is **never** green for B" in contract


def test_no_duplicate_request_on_repeated_event_or_missing_result():
    contract = publication_contract()
    assert "If no matching request exists" in contract
    assert "reconcile its pending" in contract
    assert "never blindly retried" in contract
    assert "A `pull_request.edited`" in contract
    assert "a CI rerun, or a CKR6 bot result" in contract
    assert "justify a second request" in contract


def test_request_is_bound_to_owner_pr_sha_and_first_actions_observation():
    contract = publication_contract()
    assert "approved owner" in contract
    assert "full 40-hex head SHA" in contract
    assert "first observation" in contract
    assert "after the owner request" not in contract
    assert "ckr6_request_composer.compose_request_comment" in contract
    composer = COMPOSER.read_text(encoding="utf-8")
    assert "def compose_request_comment(" in composer
    assert "pr-head-unbound-or-ambiguous" in composer
    host = HOST.read_text(encoding="utf-8")
    assert "def refresh_pr_request(" in host
    assert "pr-head-not-observed" in host
    assert 'task_id=f"pr:{pr_number}:{sha}"' in host


def test_result_requires_postback_revalidation_not_a_forged_green():
    contract = publication_contract()
    assert "revalidate-after-postback" in contract
    assert "admitted-current-head" in contract
    assert "blocked-current-head" in contract
    assert "never** green for B" in contract
    assert "do not certify" in contract
    revalidator = REVALIDATOR.read_text(encoding="utf-8")
    assert "def _completed_result_for_owner(" in revalidator
    assert "def evaluate(event, token, *, postback_complete=False):" in revalidator
    # #3690: only the boundary-verdict job is rerun; same-run QA evidence is kept.
    assert 'f"/actions/jobs/{job_id}/rerun"' in revalidator
    assert 'f"/actions/runs/{run_id}/rerun"' not in revalidator


def test_documentation_does_not_claim_a_deployed_unattended_dispatcher():
    contract = publication_contract()
    assert "unattended producer deployment" in contract
    assert "the protected #4254 dispatcher" in contract
    assert "arbitrary GitHub pushes cannot" in contract
    assert "Never move a personal" in contract
    host = HOST.read_text(encoding="utf-8")
    assert "Run from the trusted PR lifecycle after Actions sees the new head" in host
