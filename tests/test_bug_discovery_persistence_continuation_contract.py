from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENTS = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
MISSION_CONTINUITY = (ROOT / "01_Shared_Standards/github/mission-continuity.md").read_text(encoding="utf-8")
SIDE_MISSION = (ROOT / "01_Shared_Standards/github/side-mission-continuity.md").read_text(encoding="utf-8")


def test_discovered_process_bug_is_subordinate_not_terminal():
    assert "process/tooling bug is discovered and logged" in SIDE_MISSION
    assert "bug capture as subordinate bookkeeping rather than a terminal outcome" in SIDE_MISSION
    assert "reacquire the parent issue/PR/branch/head checkpoint" in SIDE_MISSION


def test_candidate_local_dispositions_continue_finite_bug_cursor():
    assert "Bind each candidate disposition to the existing finite-mission cursor" in MISSION_CONTINUITY
    assert "candidate-local terminal dispositions are non-terminal for the parent batch" in MISSION_CONTINUITY
    assert "immediately advance to the next independent open candidate" in MISSION_CONTINUITY


def test_finite_bug_work_cannot_pad_or_fall_back_to_closed_issues():
    assert "report the honest shortfall" in MISSION_CONTINUITY
    assert "creating issues merely to pad the count" in MISSION_CONTINUITY
    assert "Newly discovered or newly created bugs do not count toward a user-requested existing-backlog implementation count" in MISSION_CONTINUITY
    assert "Never fall back to closed issues as replacement candidates" in MISSION_CONTINUITY
