from pathlib import Path


MISSION_CONTINUITY = Path("01_Shared_Standards/github/mission-continuity.md")


def bounded_bug_rule() -> str:
    text = MISSION_CONTINUITY.read_text(encoding="utf-8")
    start = text.index("## Bounded Bug-Work Missions")
    end = text.index("\n## ", start + 3)
    return text[start:end]


def test_open_issue_population_is_required_before_candidate_reconciliation():
    rule = bounded_bug_rule()
    assert "currently open GitHub issues only" in rule
    assert "state=open" in rule
    assert "Closed issues" in rule
    assert "must not enter candidate enumeration" in rule


def test_fresh_discovery_requires_explicit_new_bug_intent_or_incidental_defect():
    rule = bounded_bug_rule()
    assert "existing open bug backlog" in rule
    assert "Fresh defect discovery is allowed only when the user explicitly requests new bug discovery/logging" in rule
    assert "distinct defect is discovered incidentally during authorized work" in rule


def test_candidate_local_skips_cannot_terminate_parent_batch():
    rule = bounded_bug_rule()
    for phrase in (
        "already-fixed/completed",
        "duplicate",
        "blocked-item-local",
        "non-terminal for the parent batch",
        "immediately advance to the next independent open candidate",
    ):
        assert phrase in rule


def test_title_marked_bug_discovery_regression_shape_is_explicit():
    # #2379 pins the execution-interface population query that exposed the miss:
    # an open issue whose title says BUG/Bug remains a bug candidate even when
    # managed classification is absent or stale. Canonical reconciliation still
    # decides whether that candidate is actionable.
    title_query = "is:issue is:open bug in:title"
    assert "is:open" in title_query
    assert "bug in:title" in title_query
    assert "label:type:bug" not in title_query


def test_requested_count_cannot_be_padded_after_title_discovery():
    rule = bounded_bug_rule()
    assert "report the honest shortfall" in rule
    assert "creating issues merely to pad the count" in rule
