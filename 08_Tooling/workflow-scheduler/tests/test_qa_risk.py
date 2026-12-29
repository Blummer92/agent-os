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
    ("bad\ncontrol",), ("x.py", "x.py"), (),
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

# Adversarial coverage for the QA findings on PR #4273.
@pytest.mark.parametrize("path", [
    "requirements-dev.txt",
    "scripts/ci-python-quality-requirements.txt",
    "AGENTS.md",
    "08_Tooling/workflow-scheduler/AGENTS.md",
    "02_Agent_Overlays/qa-test-agent.md",
    "04_Registry/agent-inheritance-registry.md",
    "scripts/agent_os_remote_validation/selector.py",
    "scripts/agent_os_issue_acceptance/exact_file_draft_route.py",
    "08_Tooling/notion-navigation-client/tests/test_registry.py",
    "08_Tooling/agent-memory-context-manager/tests/test_lesson_preflight.py",
    "05_Examples/ui-cross-platform-reference/tests/app.test.js",
])
def test_repaired_sensitive_or_nested_test_paths_are_high(path):
    result = select_qa_risk(request((path,)))
    assert result.risk == "high" and "security" in result.capabilities


@pytest.mark.parametrize("path", [
    "docs/README.md", "docs/release notes.md", "docs/日本語 README.md",
    "docs/" + "a" * 235 + ".md",
])
def test_repaired_valid_document_filenames_stay_low(path):
    assert select_qa_risk(request((path,))).risk == "low"


@pytest.mark.parametrize("path", [
    "foo/../bar.py", "foo//bar.py", "/root/file.py",
    "foo\\bar.py", "docs/.git/config", "foo/\nbar.md",
    "foo/" + "a" * 260 + ".md", "foo/\ud800bad.md",
])
def test_repaired_unsafe_paths_fail_closed(path):
    with pytest.raises(ValueError, match="qa-path-invalid"):
        select_qa_risk(request((path,)))


def test_repaired_rename_source_escalates_protected_path():
    source = "08_Tooling/workflow-scheduler/src/workflow_scheduler/critical.py"
    result = select_qa_risk(request(
        ("docs/archived.md",), renames=((source, "docs/archived.md"),),
    ))
    assert result.risk == "high"
    assert result.changed_paths == ("docs/archived.md",)
    assert result.renames == ((source, "docs/archived.md"),)


def test_repaired_rename_source_escalates_nested_tests():
    result = select_qa_risk(request(
        ("docs/archived.md",),
        renames=(("08_Tooling/notion-navigation-client/tests/check.py", "docs/archived.md"),),
    ))
    assert result.risk == "high"


def test_repaired_code_rename_cannot_become_static():
    result = select_qa_risk(request(
        ("docs/renamed.md",), renames=(("src/previous.py", "docs/renamed.md"),),
    ))
    assert result.risk == "medium"


def test_repaired_docs_rename_remains_low():
    result = select_qa_risk(request(
        ("docs/new.md",), renames=(("docs/old.md", "docs/new.md"),),
    ))
    assert result.risk == "low"


def test_repaired_rename_changes_plan_identity_and_order_is_stable():
    first = request(("docs/new.md", "docs/other.md"), renames=(
        ("docs/old.md", "docs/new.md"),
        ("docs/older.md", "docs/other.md"),
    ))
    second = request(("docs/other.md", "docs/new.md"), renames=(
        ("docs/older.md", "docs/other.md"),
        ("docs/old.md", "docs/new.md"),
    ))
    assert select_qa_risk(first) == select_qa_risk(second)
    assert select_qa_risk(first).plan_id != select_qa_risk(
        request(("docs/new.md", "docs/other.md"))
    ).plan_id


@pytest.mark.parametrize("renames", [
    (("src/a.py", "docs/wrong.md"),),
    (("docs/new.md", "docs/new.md"),),
    (("docs/a.md", "docs/new.md"), ("docs/b.md", "docs/new.md")),
    (("docs/a.md",),),
])
def test_repaired_incomplete_or_ambiguous_rename_fails_closed(renames):
    with pytest.raises(ValueError, match="qa-renames-invalid"):
        select_qa_risk(request(("docs/new.md",), renames=renames))


def test_repaired_canonical_aggregate_config_escalates_risk():
    from scripts.agent_os_remote_validation import load_rule_map
    rules = load_rule_map()
    assert select_qa_risk(
        request(("requirements-dev.txt",)), rule_map=rules
    ).risk == "high"
    assert select_qa_risk(
        request(("docs/README.md",)), rule_map=rules
    ).risk == "low"


def test_repaired_projection_preserves_static_high_risk_blocker():
    from scripts.agent_os_remote_validation import load_rule_map
    from workflow_scheduler.governance.qa_risk import project_qa_validation

    projection = project_qa_validation(
        request(
            ("docs/archived.md",),
            renames=(("scripts/agent_os_remote_validation/selector.py", "docs/archived.md"),),
        ),
        pull_request=4273, rule_map=load_rule_map(),
    )
    assert projection.risk_plan.risk == "high"
    assert "qa-risk-exceeds-static-validation" in projection.blockers
    assert projection.qa_passed is False
    assert projection.execution_authorized is False
