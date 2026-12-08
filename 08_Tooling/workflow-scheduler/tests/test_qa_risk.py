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
