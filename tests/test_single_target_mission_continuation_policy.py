"""Regression contract for #1995 single-target diagnosis continuation."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "AGENTS.md"
MISSION_CONTINUITY = ROOT / "01_Shared_Standards/github/mission-continuity.md"
ORCHESTRATOR = ROOT / "02_Agent_Overlays/chatgpt-orchestrator.md"
PREFLIGHT_TEST = ROOT / "tests/test_investigation_lesson_preflight_policy.py"


def normalized(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_single_target_historical_identity_is_routing_evidence_not_completion() -> None:
    agents = normalized(MISSION_CONTINUITY)
    for phrase in (
        "direct single-target `Work on <number>` or `Fix <number>` mission",
        "identifier verification, diagnosis, and historical-state classification are routing evidence, not terminal outcomes",
        "merged PR, closed/completed issue, stale historical branch",
        "continue the same bounded mission through current GitHub truth",
        "Diagnosis alone is never completion",
    ):
        assert phrase in agents


def test_single_target_mission_requires_governed_terminal_disposition() -> None:
    agents = normalized(MISSION_CONTINUITY)
    for phrase in (
        "current work completed or advanced",
        "an existing current PR resumed",
        "a current actionable successor identified and advanced",
        "current `main` proven to already satisfy the requested contract",
        "a specific authorization/governance/external-capability blocker identified",
        "manual review required after bounded escalation",
    ):
        assert phrase in agents
    for intermediate in ("`I'm checking`", "`I'm tracing`", "`likely mismatch`"):
        assert intermediate in agents

    # R1 (causal QA): resuming/advancing is terminal only when it is the
    # requested outcome; an authorized next action must still be taken.
    for phrase in (
        "Advancement, resumption, or successor identification is a terminal disposition only when that advancement, resumption, or identification is itself the requested outcome",
        "while an authorized next action remains (for example validation, repair, or publication), continue that action instead of stopping",
    ):
        assert phrase in agents


def test_historical_routing_does_not_widen_authority_or_create_new_state_model() -> None:
    agents = normalized(MISSION_CONTINUITY)
    assert "Historical classification never reopens an issue, creates a successor, widens scope, or grants excluded-surface authority by itself" in agents
    assert "Reuse the finite-mission continuation semantics already used for bounded bug batches rather than creating another scheduler, queue, or state model" in agents
    assert "always emit the required final report for the terminal disposition" in agents


def test_single_target_continuation_reuses_1994_preflight_and_existing_orchestrator_cursor() -> None:
    agents = normalized(AGENTS)
    orchestrator = normalized(ORCHESTRATOR)
    preflight_test = normalized(PREFLIGHT_TEST)
    assert "Before forming the first substantial investigation, implementation, or repair hypothesis" in agents
    assert "Coding Lessons Learned Preflight" in agents
    assert "Final finite-mission reconciliation" in orchestrator
    assert "test_fix_1683_style_investigation_cannot_skip_initial_lesson_outcome" in preflight_test


def test_reduction_candidate_inventory_is_reconciled_before_reuse() -> None:
    agents = normalized(AGENTS)
    for phrase in (
        "Before reusing any persisted reduction, retirement, refactor, or deletion-candidate inventory",
        "reconcile every candidate against current `main`",
        "Treat the persisted inventory as historical evidence until that check completes",
        "A candidate path absent from current `main` is `HISTORICAL-ONLY / already retired`",
        "remove it from the active candidate population",
        "Rebuild the active population from only surviving current paths",
        "absence alone never proves that a surviving path is safe to delete",
    ):
        assert phrase in agents


def test_reduction_inventory_currentness_reuses_existing_architecture() -> None:
    agents = normalized(AGENTS)
    assert "Reuse existing currentness and retirement discipline" in agents
    for forbidden in (
        "another scanner",
        "registry",
        "cache",
        "currentness service",
        "scheduler",
        "state store",
    ):
        assert forbidden in agents
