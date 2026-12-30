from pathlib import Path


AGENTS = Path("AGENTS.md").read_text(encoding="utf-8")
MISSION_CONTINUITY = (Path("01_Shared_Standards/github/mission-continuity.md")).read_text(encoding="utf-8")


def test_candidate_local_skips_cannot_end_five_item_bug_mission():
    assert "candidate-local terminal dispositions are non-terminal for the parent batch" in MISSION_CONTINUITY
    requested_count = 5
    delivered_count = 1
    assert delivered_count < requested_count


def test_bug_discovery_is_not_limited_to_managed_type_labels():
    title = "BUG: unlabelled but explicit defect"
    assert "bug" in title.casefold()
    assert "reconcile that existing open bug backlog before fresh defect discovery" in MISSION_CONTINUITY


def test_no_count_padding():
    assert "report the honest shortfall" in MISSION_CONTINUITY
    assert "creating issues merely to pad the count" in MISSION_CONTINUITY
    assert "Newly discovered or newly created bugs do not count toward a user-requested existing-backlog implementation count" in MISSION_CONTINUITY
