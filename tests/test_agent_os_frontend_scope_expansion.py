"""Independent positive and negative controls for the Node package boundary."""
import pytest

from scripts import agent_os_frontend_checks as checks

TEACHER = "08_Tooling/teacher-os-web"


@pytest.mark.parametrize("manifest", ["package.json", "package-lock.json", "pnpm-workspace.yaml", "yarn.lock"])
def test_parent_commands_do_not_validate_a_new_nested_package(manifest):
    nested = f"{TEACHER}/workers/client"
    assert checks.unowned_node_changes([f"{nested}/{manifest}"], []) == (nested,)


def test_trigger_path_is_not_an_independent_package_registration():
    trigger = "08_Tooling/agent-os-execution-service/scripts"
    assert checks.applicable_projects([f"{trigger}/package.json"])
    assert checks.unowned_node_changes([f"{trigger}/package.json"], []) == (trigger,)


def test_existing_unknown_nested_manifest_blocks_change_beneath_it_only():
    nested = f"{TEACHER}/workers/client"
    tracked = [f"{TEACHER}/package.json", f"{nested}/package.json"]
    assert checks.unowned_node_changes([f"{nested}/README.md"], tracked) == (nested,)
    assert checks.unowned_node_changes([f"{TEACHER}/workers/client2/README.md"], tracked) == ()


def test_explicit_nested_registration_passes_without_relaxing_outer_registration():
    nested = f"{TEACHER}/workers/client"
    registered = (*checks.PROJECTS, checks.Project("registered-client", nested, (("npm", "test"),)))
    changed = [f"{nested}/package.json", f"{nested}/src/a.ts"]
    assert checks.unowned_node_changes(changed, changed, registered) == ()
    chosen = {p.name for p in checks.applicable_projects(changed, registered)}
    assert {"teacher-os-web", "registered-client"} <= chosen


@pytest.mark.parametrize("lockfile", ["pnpm-lock.yaml", "pnpm-workspace.yaml", "yarn.lock", "bun.lock", "bun.lockb"])
def test_registered_npm_plan_refuses_an_alternative_package_manager(monkeypatch, capsys, lockfile):
    path = f"{TEACHER}/{lockfile}"
    changed = [f"{TEACHER}/src/a.ts"]
    monkeypatch.setenv("EXPECTED_HEAD_SHA", "a" * 40)
    monkeypatch.setattr(checks, "_git", lambda *args: "a" * 40)
    monkeypatch.setattr(checks, "_git_paths", lambda *args: [path])
    monkeypatch.setattr(checks, "changed_files_against_main", lambda: ("b" * 40, changed, changed))
    monkeypatch.setattr(checks, "run_projects", lambda *args: pytest.fail("npm may not run for an unsupported package manager"))
    assert checks.main() == 1
    assert "unsupported Node package manager configuration" in capsys.readouterr().out


def test_npm_lockfiles_and_untouched_project_do_not_block():
    projects = checks.applicable_projects([f"{TEACHER}/src/a.ts"])
    assert checks.unsupported_node_lockfiles(
        projects, [f"{TEACHER}/package-lock.json", f"{TEACHER}/npm-shrinkwrap.json", "tools/unrelated/yarn.lock"]
    ) == ()
