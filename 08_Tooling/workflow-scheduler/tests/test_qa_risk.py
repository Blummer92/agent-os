"""Exact-head QA risk-selection regressions; selection is non-authorizing."""
from dataclasses import replace

import pytest

from workflow_scheduler.governance.qa_risk import QaRiskRequest, select_qa_risk


def request(paths, **extra):
    return QaRiskRequest(
        repository="Blummer92/agent-os",
        base_sha="a" * 40,
        head_sha="b" * 40,
        changed_paths=tuple(paths),
        **extra,
    )


def test_documentation_only_never_claims_qa():
    result = select_qa_risk(request(("docs/README.md", "CHANGELOG.md")))
    assert result.risk == "low" and result.capabilities == ("static",)
    assert not result.execution_authorized
    assert not result.independent_qa_passed
    assert not result.acceptance_authorized


def test_scheduler_change_requires_adversarial_qa():
    result = select_qa_risk(request((
        "08_Tooling/workflow-scheduler/src/workflow_scheduler/cli.py",
    )))
    assert result.risk == "high"
    assert {"mutation", "security", "concurrency", "independent-qa"} <= set(result.capabilities)


def test_unknown_extension_escalates():
    result = select_qa_risk(request(("internal/new_schema.capnp",)))
    assert result.risk == "high"
    assert "unknown-file-surface" in result.reasons


@pytest.mark.parametrize("paths", [
    ("src/change.py", "internal/new_schema.capnp"),
    ("internal/new_schema.capnp", "src/change.py"),
    ("docs/README.md", "src/change.py", "internal/new_schema.capnp"),
    ("internal/new_schema.capnp", "docs/README.md", "src/change.py"),
])
def test_unknown_changed_path_is_high_risk_in_mixed_changes(paths):
    result = select_qa_risk(request(paths))
    assert result.risk == "high"
    assert "unknown-file-surface" in result.reasons
    assert "mutation" in result.capabilities
    assert result.execution_authorized is False
    assert result.independent_qa_passed is False
    assert result.acceptance_authorized is False


def test_previous_failure_escalates_documentation():
    result = select_qa_risk(request(
        ("docs/README.md",), prior_failure_ids=("mutation:12",),
    ))
    assert result.risk == "high"
    assert "prior-failure-requires-reverification" in result.reasons


def test_mutation_survivors_escalate_documentation():
    result = select_qa_risk(request(("docs/README.md",), mutation_survivors=1))
    assert result.risk == "high"


def test_new_head_invalidates_plan_identity():
    original = request(("src/impl.py",))
    one = select_qa_risk(original)
    two = select_qa_risk(replace(original, head_sha="c" * 40))
    assert one.plan_id != two.plan_id


def test_path_order_does_not_change_plan():
    one = select_qa_risk(request(("src/impl.py", "docs/README.md")))
    two = select_qa_risk(request(("docs/README.md", "src/impl.py")))
    assert one == two


@pytest.mark.parametrize("bad", [
    ("/etc/shadow",), ("../outside",), ("docs//readme.md",),
    ("./docs/a.md",), ("x/./y.py",), ("x/../y.py",),
    ("some bad path",), ("x.py", "x.py"), (),
])
def test_bad_paths_fail_closed(bad):
    with pytest.raises(ValueError, match="qa-path"):
        select_qa_risk(request(bad))


def test_wrong_repository_fails_closed():
    with pytest.raises(ValueError, match="qa-repository-unverified"):
        select_qa_risk(replace(request(("src/a.py",)), repository="other/repo"))


@pytest.mark.parametrize("value", [True, -1, 1.5])
def test_invalid_mutation_counts_fail_closed(value):
    with pytest.raises(ValueError, match="qa-mutation-evidence-invalid"):
        select_qa_risk(request(("src/a.py",), mutation_survivors=value))


def test_risk_projection_reuses_canonical_focused_selection_without_claiming_qa():
    from workflow_scheduler.governance.qa_risk import project_qa_validation
    from scripts.agent_os_remote_validation import load_rule_map

    req = request(("tests/agent_os_issue_acceptance/test_records.py",))
    projection = project_qa_validation(
        req, pull_request=4273, rule_map=load_rule_map(),
    )
    assert projection.risk_plan.head_sha == req.head_sha
    assert projection.canonical_profile in {"focused", "aggregate"}
    assert projection.canonical_validation_plan_id.startswith("validation-plan:")
    assert projection.canonical_commands
    assert projection.missing_capabilities
    assert projection.execution_authorized is False
    assert projection.qa_passed is False
    assert projection.acceptance_authorized is False


def test_high_risk_cannot_be_satisfied_by_selected_pytest_plan():
    from workflow_scheduler.governance.qa_risk import project_qa_validation
    from scripts.agent_os_remote_validation import load_rule_map

    projection = project_qa_validation(
        request(("08_Tooling/workflow-scheduler/src/workflow_scheduler/cli.py",)),
        pull_request=4273, rule_map=load_rule_map(),
    )
    assert projection.risk_plan.risk == "high"
    assert "qa-specialized-capabilities-not-dispatched" in projection.blockers
    assert "mutation" in projection.missing_capabilities
    assert projection.qa_passed is False


def test_projections_rebind_exact_head_after_every_new_commit():
    from workflow_scheduler.governance.qa_risk import project_qa_validation
    from scripts.agent_os_remote_validation import load_rule_map

    rules = load_rule_map()
    original = request(("tests/agent_os_issue_acceptance/test_records.py",))
    old = project_qa_validation(original, pull_request=4273, rule_map=rules)
    new = project_qa_validation(
        replace(original, head_sha="c" * 40), pull_request=4273, rule_map=rules,
    )
    assert old.risk_plan.plan_id != new.risk_plan.plan_id
    assert old.canonical_validation_plan_id != new.canonical_validation_plan_id


@pytest.mark.parametrize("pr", [True, 0, -1, "4273"])
def test_projection_rejects_unbound_pr(pr):
    from workflow_scheduler.governance.qa_risk import project_qa_validation
    from scripts.agent_os_remote_validation import load_rule_map

    with pytest.raises(ValueError, match="qa-pr-binding-invalid"):
        project_qa_validation(request(("src/a.py",)), pull_request=pr,
                              rule_map=load_rule_map())
