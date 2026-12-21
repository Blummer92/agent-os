"""Independent positive and negative controls for the Node package boundary."""
import pytest

from scripts import agent_os_frontend_checks as checks

TEACHER = "08_Tooling/teacher-os-web"
# Synthetic exact identities. Only the diff base differs from the tested checkout.
HEAD = "a" * 40
BASE = "b" * 40


@pytest.mark.parametrize("manifest", ["package.json", "package-lock.json", "pnpm-workspace.yaml", "yarn.lock"])
def test_parent_commands_do_not_validate_a_new_nested_package(manifest):
    nested = f"{TEACHER}/workers/client"
    assert checks.unowned_node_changes([f"{nested}/{manifest}"], [f"{TEACHER}/package.json"]) == (nested,)
    assert checks.unowned_node_changes([f"{nested}/{manifest}"], []) == (nested,)


def test_trigger_path_is_not_an_independent_package_registration():
    trigger = "08_Tooling/agent-os-execution-service/scripts"
    selected = checks.applicable_projects([f"{trigger}/package.json"])
    assert [p.name for p in selected] == ["software-tutorial-capture"]
    assert trigger in selected[0].also_triggered_by
    assert trigger not in {p.directory for p in checks.PROJECTS}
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
    assert chosen == {"teacher-os-web", "registered-client"}


@pytest.mark.parametrize("lockfile", ["pnpm-lock.yaml", "pnpm-workspace.yaml", "yarn.lock", "bun.lock", "bun.lockb"])
def test_registered_npm_plan_refuses_an_alternative_package_manager(monkeypatch, capsys, lockfile):
    path = f"{TEACHER}/{lockfile}"
    changed = [f"{TEACHER}/src/a.ts"]
    monkeypatch.setenv("EXPECTED_HEAD_SHA", HEAD)
    monkeypatch.setattr(checks, "_git", lambda *args: HEAD)
    monkeypatch.setattr(checks, "_git_paths", lambda *args: [path])
    monkeypatch.setattr(checks, "changed_files_against_main", lambda: (BASE, changed, changed))
    monkeypatch.setattr(checks, "run_projects", lambda *args: pytest.fail("npm may not run for an unsupported package manager"))
    assert checks.main() == 1
    assert "unsupported Node package manager configuration" in capsys.readouterr().out


def test_npm_lockfiles_and_untouched_project_do_not_block():
    projects = checks.applicable_projects([f"{TEACHER}/src/a.ts"])
    assert checks.unsupported_node_lockfiles(
        projects, [f"{TEACHER}/package-lock.json", f"{TEACHER}/npm-shrinkwrap.json", "tools/unrelated/yarn.lock"]
    ) == ()


def test_outer_changes_do_not_choose_a_registered_nested_project():
    nested = checks.Project("registered-client", f"{TEACHER}/workers/client", (("npm", "test"),))
    changed = [f"{TEACHER}/README.md"]
    assert {p.name for p in checks.applicable_projects(changed, (*checks.PROJECTS, nested))} == {"teacher-os-web"}


@pytest.mark.parametrize("lockfile", ["yarn.lock", "pnpm-lock.yaml", "pnpm-workspace.yaml", "bun.lock", "bun.lockb"])
def test_alternative_lockfile_blocks_only_its_exact_selected_project(lockfile):
    projects = checks.applicable_projects([f"{TEACHER}/src/a.ts"])
    path = f"{TEACHER}/{lockfile}"
    other = f"{TEACHER}/unrelated/{lockfile}"
    assert checks.unsupported_node_lockfiles(projects, [other, path]) == (path,)
    assert checks.unsupported_node_lockfiles(projects, [other]) == ()


def test_manifest_self_and_deeper_changes_block_but_parent_file_does_not():
    nested = f"{TEACHER}/workers/client"
    manifest = f"{nested}/package.json"
    tracked = [f"{TEACHER}/package.json", manifest]
    assert checks.unowned_node_changes([manifest], tracked) == (nested,)
    assert checks.unowned_node_changes([f"{nested}/src/layers/deeper/a.ts"], tracked) == (nested,)
    assert checks.unowned_node_changes([f"{TEACHER}/workers/README.md"], tracked) == ()


def test_registered_nested_manifest_is_owned_even_with_empty_tracked_roster():
    nested = f"{TEACHER}/workers/client"
    projects = (*checks.PROJECTS, checks.Project("registered-client", nested, (("npm", "test"),)))
    assert checks.unowned_node_changes([f"{nested}/package.json"], [], projects) == ()


def _teacher_main(monkeypatch, tmp_path, *, tracked=(), changed=None):
    from unittest.mock import Mock
    changed = [f"{TEACHER}/src/a.ts"] if changed is None else changed
    monkeypatch.setenv("EXPECTED_HEAD_SHA", HEAD)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    git = Mock(return_value=HEAD + "\n")
    paths = Mock(return_value=list(tracked))
    diff = Mock(return_value=(BASE, changed, changed))
    run = Mock(return_value={})
    evaluate = Mock(return_value=[])
    for name, mock in (("_git", git), ("_git_paths", paths), ("changed_files_against_main", diff),
                       ("run_projects", run), ("evaluate", evaluate)):
        monkeypatch.setattr(checks, name, mock)
    return git, paths, diff, run, evaluate


@pytest.mark.parametrize("tracked", [
    (f"{TEACHER}/package-lock.json", f"{TEACHER}/npm-shrinkwrap.json"),
    ("unrelated/pnpm-lock.yaml", "unrelated/yarn.lock", "unrelated/bun.lock"),
])
def test_main_runs_selected_project_for_supported_or_unrelated_lockfiles(monkeypatch, tmp_path, capsys, tracked):
    _, _, _, run, _ = _teacher_main(monkeypatch, tmp_path, tracked=tracked)
    assert checks.main() == 0
    assert [p.name for p in run.call_args.args[0]] == ["teacher-os-web"]
    assert "::notice title=Frontend checks::Executed and passed: teacher-os-web" in capsys.readouterr().out


def test_empty_selection_and_no_registered_projects_are_explicit():
    manifest = f"{TEACHER}/package.json"
    assert checks.applicable_projects([manifest], ()) == ()
    assert checks.unowned_node_changes([manifest], (), ()) == (TEACHER,)
    assert checks.unowned_node_changes([], [manifest]) == ()
    assert checks.unsupported_node_lockfiles([], [f"{TEACHER}/yarn.lock"]) == ()


def test_main_with_no_changes_does_not_run_projects(monkeypatch, tmp_path, capsys):
    _, _, _, run, _ = _teacher_main(monkeypatch, tmp_path, changed=[])
    assert checks.main() == 0
    run.assert_not_called()
    assert "This is non-applicability, not a skipped check." in capsys.readouterr().out


def test_duplicate_empty_and_exact_git_paths():
    manifest = f"{TEACHER}/workers/café client/package.json"
    assert checks.unowned_node_changes([manifest, f"./{manifest}", ""], [manifest, manifest]) == (
        f"{TEACHER}/workers/café client",
    )
    assert checks.unowned_node_changes(["package.json"], []) == ("package.json (repository root)",)
    assert checks.applicable_projects([f"{TEACHER}-other/src/a.ts", ""]) == ()
    assert checks.unowned_node_changes([f"{TEACHER}-other/src/a.ts"], []) == (f"{TEACHER}-other/src/a.ts",)
    lock = f"{TEACHER}/yarn.lock"
    assert checks.unsupported_node_lockfiles(checks.applicable_projects([f"{TEACHER}/src/café.ts"]), ["", lock, f"./{lock}"]) == (lock,)


@pytest.mark.parametrize("manager, lockfile", [("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock")])
def test_requested_alternative_plan_is_not_inferred_from_lockfile(monkeypatch, tmp_path, capsys, manager, lockfile):
    lock = f"{TEACHER}/{lockfile}"
    _, _, _, run, evaluate = _teacher_main(monkeypatch, tmp_path, tracked=[lock])
    assert checks.main() == 1
    run.assert_not_called()
    evaluate.assert_not_called()
    assert f"configuration for the registered frontend plan: {lock}" in capsys.readouterr().out
    assert all(cmd[0] != manager for project in checks.applicable_projects([lock]) for cmd in project.commands)


def test_main_selects_only_the_two_projects_with_changes(monkeypatch, tmp_path):
    other = "05_Examples/ui-cross-platform-reference"
    _, _, _, run, _ = _teacher_main(
        monkeypatch, tmp_path, changed=[f"{TEACHER}/src/a.ts", f"{other}/README.md"],
    )
    assert checks.main() == 0
    assert {p.name for p in run.call_args.args[0]} == {"teacher-os-web", "ui-cross-platform-reference"}


@pytest.mark.parametrize("lockfile, status, annotation", [
    ("package-lock.json", 0, "::notice"),
    ("yarn.lock", 1, "::error"),
])
def test_main_binds_read_calls_and_output_channels(monkeypatch, tmp_path, capsys, lockfile, status, annotation):
    from unittest.mock import ANY
    git, paths, diff, run, evaluate = _teacher_main(monkeypatch, tmp_path, tracked=[f"{TEACHER}/{lockfile}"])
    assert checks.main() == status
    git.assert_called_once_with("rev-parse", "HEAD")
    paths.assert_called_once_with("ls-files", "-z")
    diff.assert_called_once_with()
    if status == 0:
        run.assert_called_once_with(ANY)
        evaluate.assert_called_once_with(run.call_args.args[0], {})
    else:
        run.assert_not_called()
        evaluate.assert_not_called()
    captured = capsys.readouterr()
    assert captured.err == ""
    assert len([line for line in captured.out.splitlines() if line.startswith(f"{annotation} title=Frontend checks::")]) == 1
    assert (tmp_path / "output").read_text() == f"tested_sha={HEAD}\n"
    assert f"Diff base (merge-base with main): `{BASE}`" in (tmp_path / "summary").read_text()


def test_find_package_roots_keeps_deletions_and_trigger_ownership_separate():
    trigger = "08_Tooling/agent-os-execution-service/scripts"
    manifest = f"{trigger}/package.json"
    deleted = f"{TEACHER}/source/deleted.ts"
    roots = checks.find_package_roots([manifest, deleted], [manifest], [])
    assert {project.name for project in roots.applicable} == {"teacher-os-web", "software-tutorial-capture"}
    assert roots.unowned == (trigger,)
    assert checks.find_package_roots([deleted], [], []).unowned == ()


def test_standalone_scanner_check_rejects_unchecked_node_sibling(monkeypatch, tmp_path, capsys):
    directory = "scripts/jscpd-repair"
    fixture = f"{directory}/range_controls.test.mjs"
    sibling = f"{directory}/unchecked.mjs"
    _, _, diff, run, _ = _teacher_main(monkeypatch, tmp_path, changed=[fixture])
    assert checks.main() == 0
    (project,) = run.call_args.args[0]
    assert project.commands == (("node", "--check", "range_controls.test.mjs"),)
    capsys.readouterr()

    diff.return_value = (BASE, [fixture, sibling], [fixture, sibling])
    run.reset_mock()
    assert checks.main() == 1
    run.assert_not_called()
    assert f"not owned by a registered project in scripts/agent_os_frontend_checks.py: {sibling}" in capsys.readouterr().out
