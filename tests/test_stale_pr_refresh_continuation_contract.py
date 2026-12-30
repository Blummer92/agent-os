from pathlib import Path

AGENTS = Path("AGENTS.md").read_text(encoding="utf-8")
NAV_REGISTRY = (Path("04_Registry/navigation-alias-registry.md")).read_text(encoding="utf-8")
ORCHESTRATOR_OVERLAY = (Path("02_Agent_Overlays/chatgpt-orchestrator.md")).read_text(encoding="utf-8")
SAFE = Path("01_Shared_Standards/github/safe-implementation-lane.md").read_text(encoding="utf-8")


def test_stale_pr_refresh_is_not_parent_mission_completion():
    assert "branch:behind" in SAFE
    assert "separately governed branch-refresh path" in SAFE
    assert "continue" in SAFE


def test_capability_surface_miss_is_not_terminal_truth():
    assert "Absence of a same-named local tool or command is surface evidence only" in NAV_REGISTRY
    assert "Navigation Alias Registry" in NAV_REGISTRY


def test_subordinate_handoff_cannot_finish_parent_mission():
    assert "subordinate GitHub mutation" in ORCHESTRATOR_OVERLAY
    assert "never as parent-mission completion by itself" in ORCHESTRATOR_OVERLAY
    assert "reacquire the parent issue/PR/branch/head/CI checkpoint" in ORCHESTRATOR_OVERLAY
