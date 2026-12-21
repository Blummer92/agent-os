"""AOS-GCE2C (#1300): isolated host installation/importability proof.

These tests build the real distributions, install them into an isolated
environment, and prove that the frozen governed-resume runtime behind
``/usr/local/libexec/agent-os-governed-resume`` imports its complete production
dependency graph there -- with no repository-root ``PYTHONPATH``, no editable
checkout, no conftest path injection, and no dependence on the current working
directory.

Everything here is offline: wheels are built from this checkout and installed
with ``--no-index``. No GitHub, network, cloud, IAM, VM, SSH, or IAP effect
occurs, and no Scheduler job, lease acquisition, or reconstruction is executed --
this proves installation and import/startup only. Live qualification stays with
#1239.

The isolated environment does **not** inherit system site packages. The
developer loop installs several Agent OS distributions editable (see
``requirements-dev.txt``), and an editable install registers a meta-path finder
that would otherwise resolve ``workflow_scheduler`` and the ``scripts.*``
packages straight back to this checkout -- exactly the editable-checkout
accident #1300 must prove the host does not depend on. So every Agent OS
distribution is installed from a freshly built wheel, and only the third-party
dependencies (PyGithub/requests/PyYAML and their own dependencies) are vendored
in from the running environment, offline, by copying the distributions pip
already resolved. Provenance of every imported module is asserted below.
"""

from __future__ import annotations

from email.parser import Parser
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import venv
import zipfile

import pytest


ROOT = Path(__file__).parents[3]
EXECUTION_SERVICE_PROJECT = ROOT / "08_Tooling" / "agent-os-execution-service"
WORKFLOW_SCHEDULER_PROJECT = ROOT / "08_Tooling" / "workflow-scheduler"
CONTEXT_MANAGER_PROJECT = ROOT / "08_Tooling" / "agent-memory-context-manager"
CAPABILITY_REGISTRY_PROJECT = ROOT / "08_Tooling" / "reusable-capability-registry"
# #3158: the repository ``src/`` project builds the
# ``instructional-workflow-contracts`` distribution that the installed
# ``agent-os-mcp`` server imports at module scope.
INSTRUCTIONAL_CONTRACTS_PROJECT = ROOT / "src"
# The repository-root pyproject.toml builds the canonical Navigation Registry
# wheel required by agent-os-execution-service. Keep it in the offline closure.
NAVIGATION_REGISTRY_PROJECT = ROOT

RUNTIME_PROJECTS = (
    CAPABILITY_REGISTRY_PROJECT,
    CONTEXT_MANAGER_PROJECT,
    WORKFLOW_SCHEDULER_PROJECT,
    EXECUTION_SERVICE_PROJECT,
    INSTRUCTIONAL_CONTRACTS_PROJECT,
    NAVIGATION_REGISTRY_PROJECT,
)

# The canonical descriptor loader production host composition binds (#1287).
CANONICAL_DESCRIPTOR_LOADER = "scripts/agent_os_execution_checkpoint/invocation_descriptor.py"


def _clean_env() -> dict[str, str]:
    """Environment with no repository-root path injection of any kind."""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def _run(
    command: list[str], *, cwd: Path, check: bool = True
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=_clean_env(),
        check=False,
        capture_output=True,
        text=True,
    )
    if check and completed.returncode != 0:
        raise AssertionError(
            f"command failed ({completed.returncode}): {' '.join(command)}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    return completed


def _copy_worktree(destination: Path) -> None:
    """Copy the checkout's files (tracked, or untracked and not ignored)."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, check=True, timeout=60,
    ).stdout
    for name in filter(None, listing.decode("utf-8").split("\0")):
        source = ROOT / name
        if source.is_file() or source.is_symlink():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)


def stage_project(project: Path, staging: Path) -> Path:
    """Return ``project`` inside a private copy of the checkout, for out-of-tree builds.

    ``pip wheel <dir>`` builds in place: it creates ``build/`` and ``*.egg-info``
    inside the source tree. Those copies of production modules are visible to any
    test (or concurrent root lane) that scans the repository, and they survive the
    run on a reused checkout. Building from a copy leaves the checkout exactly as it
    was. The whole checkout is copied (not just the project) because a project's
    ``pyproject.toml`` may package directories outside itself, e.g. ``../../scripts``.
    Gitignored files (``build/``, ``dist/``, ``*.egg-info``) are not copied, so a
    stale artifact in the checkout cannot leak into the build either.
    """
    repository = staging / "repository"
    if not repository.exists():
        _copy_worktree(repository)
    return repository / project.relative_to(ROOT)


def _build_wheels(output: Path) -> dict[str, Path]:
    output.mkdir(parents=True, exist_ok=True)
    staging = output.parent / (output.name + "-sources")
    staged = [stage_project(project, staging) for project in RUNTIME_PROJECTS]
    _run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(output),
            *(str(project) for project in staged),
        ],
        cwd=output,
    )
    wheels = {wheel.name.split("-")[0]: wheel for wheel in output.glob("*.whl")}
    assert set(wheels) == {
        "agent_os_execution_service",
        "workflow_scheduler",
        "agent_memory_context_manager",
        "reusable_capability_registry",
        "instructional_workflow_contracts",
        "agent_os_navigation_registry",
    }, sorted(wheels)
    return wheels


def _wheel_names(wheel: Path) -> tuple[str, ...]:
    with zipfile.ZipFile(wheel) as archive:
        return tuple(sorted(archive.namelist()))


def _wheel_metadata(wheel: Path) -> Parser:
    with zipfile.ZipFile(wheel) as archive:
        metadata_paths = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        assert len(metadata_paths) == 1
        metadata = archive.read(metadata_paths[0]).decode("utf-8")
    return Parser().parsestr(metadata)


def _venv_python(environment: Path) -> Path:
    if os.name == "nt":
        return environment / "Scripts" / "python.exe"
    return environment / "bin" / "python"


def _venv_site_packages(python: Path) -> Path:
    location = _run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        cwd=python.parent,
    ).stdout.strip()
    return Path(location)


_EXTRA_MARKER = re.compile(r"""extra\s*==\s*['"]([^'"]+)['"]""")
_REQUIREMENT_HEAD = re.compile(r"^([A-Za-z0-9._-]+)\s*(?:\[([^\]]*)\])?")

# Never copied into the isolated environment: overwriting the bootstrap tooling
# a fresh venv installed for itself breaks that environment's own pip.
_BOOTSTRAP_DISTRIBUTIONS = frozenset({"pip", "setuptools", "wheel", "pkg-resources"})


def _requirement_target(requirement: str) -> tuple[str, frozenset[str]]:
    """Split `name[extra1,extra2] >= 1.0 ; marker` into its name and extras."""
    head = requirement.split(";")[0].strip()
    match = _REQUIREMENT_HEAD.match(head)
    if match is None:
        return "", frozenset()
    extras = {part.strip().lower() for part in (match.group(2) or "").split(",")}
    return match.group(1), frozenset(extra for extra in extras if extra)


def _requirement_extra(requirement: str) -> str | None:
    """The extra a requirement is gated behind, if any."""
    marker = requirement.split(";", 1)
    if len(marker) < 2:
        return None
    found = _EXTRA_MARKER.search(marker[1])
    return found.group(1).lower() if found else None


def _third_party_requirements(wheels: dict[str, Path]) -> set[str]:
    """Declared requirements that are not Agent OS distributions themselves."""
    agent_os_names = {name.replace("_", "-") for name in wheels}
    required: set[str] = set()
    for wheel in wheels.values():
        for requirement in _wheel_metadata(wheel).get_all("Requires-Dist", []):
            if _requirement_extra(requirement) is not None:
                continue
            name, _ = _requirement_target(requirement)
            if name and name.lower().replace("_", "-") not in agent_os_names:
                required.add(name)
    return required


def _copy_into(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        return
    if source.is_dir():
        shutil.copytree(source, destination)
    elif source.is_file():
        shutil.copy2(source, destination)


def _copy_distribution(distribution: importlib.metadata.Distribution, site_packages: Path) -> None:
    """Copy one installed distribution into ``site_packages``.

    ``Distribution.files`` is ``None`` for distributions installed without a
    ``RECORD`` (system-packaged ones, for example), so fall back to the
    distribution's declared top-level names next to its metadata directory.
    """
    base = Path(distribution.locate_file(""))
    recorded = distribution.files
    if recorded is not None:
        for relative in recorded:
            source = Path(distribution.locate_file(relative))
            if source.is_file():
                _copy_into(source, site_packages / str(relative))
        return

    metadata_directory = getattr(distribution, "_path", None)
    if metadata_directory is not None:
        _copy_into(Path(metadata_directory), site_packages / Path(metadata_directory).name)
    top_level = distribution.read_text("top_level.txt") or ""
    names = [line.strip() for line in top_level.splitlines() if line.strip()]
    if not names:
        names = [(distribution.metadata["Name"] or "").replace("-", "_")]
    for name in names:
        package = base / name
        if package.is_dir():
            _copy_into(package, site_packages / name)
            continue
        for pattern in (f"{name}.py", f"{name}.pyi", f"{name}*.so"):
            for source in base.glob(pattern):
                _copy_into(source, site_packages / source.name)


def _vendor_offline(names: set[str], site_packages: Path) -> None:
    """Copy already-resolved third-party distributions into the environment.

    Offline by construction: nothing is downloaded, and only distributions
    reachable from the declared third-party requirements are copied, so no
    Agent OS source or editable finder can leak into the isolated environment.

    The walk follows an extra's dependencies only when a requirement actually
    asked for that extra (`pyjwt[crypto]` pulls in `cryptography`). Following
    every extra would drag each distribution's whole test and docs tooling in --
    including `pip` itself, whose metadata would then shadow the one the fresh
    venv bootstrapped for itself and break it.
    """
    site_packages.mkdir(parents=True, exist_ok=True)
    # ``required`` separates what the Agent OS wheels themselves declare -- whose
    # absence is an environment gap worth reporting -- from dependencies
    # discovered while walking, which may legitimately be absent here.
    pending: list[tuple[str, frozenset[str], bool]] = [
        (name, frozenset(), True) for name in names
    ]
    seen: set[str] = set()
    while pending:
        name, extras, required = pending.pop()
        key = name.lower().replace("_", "-")
        if key in seen or key in _BOOTSTRAP_DISTRIBUTIONS:
            continue
        seen.add(key)
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:  # pragma: no cover
            if required:
                pytest.skip(
                    f"declared runtime dependency {name!r} is not installed here, so an "
                    "isolated installation cannot be assembled without network access"
                )
            continue
        _copy_distribution(distribution, site_packages)
        for requirement in distribution.requires or ():
            gate = _requirement_extra(requirement)
            if gate is not None and gate not in extras:
                continue
            dependency, dependency_extras = _requirement_target(requirement)
            if dependency:
                pending.append((dependency, dependency_extras, False))


def build_runtime_wheels(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Build the runtime wheels; ``conftest.built_wheels`` is the only caller."""
    return _build_wheels(tmp_path_factory.mktemp("governed-resume-wheels"))


def install_runtime(
    built_wheels: dict[str, Path], tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path]:
    """Install the supported governed-resume runtime into a clean environment.

    ``conftest.installed_runtime`` is the only caller, so every module in this
    suite shares one build and one installation instead of one per module.
    """
    environment = tmp_path_factory.mktemp("governed-resume-install") / "runtime"
    venv.EnvBuilder(with_pip=True, system_site_packages=False).create(environment)
    python = _venv_python(environment)
    wheel_dir = next(iter(built_wheels.values())).parent
    _vendor_offline(_third_party_requirements(built_wheels), _venv_site_packages(python))
    _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-index",
            "--find-links",
            str(wheel_dir),
            "agent-os-execution-service",
        ],
        cwd=wheel_dir,
    )
    outside_repository = wheel_dir.parent / "outside-repository"
    outside_repository.mkdir(exist_ok=True)
    return python, outside_repository


def _tree_snapshot(*roots: Path) -> dict[str, tuple[int, int, int]]:
    snapshot = {}
    for root in roots:
        for path in root.rglob("*"):
            if "__pycache__" in path.parts or ".pytest_cache" in path.parts:
                continue
            info = path.lstat()
            # A first import can create an ignored cache and touch its parent.
            snapshot[str(path)] = (
                (info.st_mode, 0, 0) if stat.S_ISDIR(info.st_mode)
                else (info.st_mode, info.st_mtime_ns, info.st_size)
            )
    return snapshot


def test_tree_snapshot_ignores_pytest_cache_but_detects_source_changes(tmp_path: Path) -> None:
    """A concurrent pytest cache is not an artifact created by pip wheel."""
    project = tmp_path / "project"
    project.mkdir()
    module = project / "module.py"
    module.write_text("value = 1\n")
    before = _tree_snapshot(project)

    cache = project / ".pytest_cache"
    cache.mkdir()
    (cache / "CACHEDIR.TAG").write_text("generated by pytest")
    assert _tree_snapshot(project) == before

    module.write_text("value = 2  # changed\n")
    assert _tree_snapshot(project) != before


def test_building_a_wheel_leaves_the_checkout_untouched(tmp_path: Path) -> None:
    """Packaging tests must not leave ``build/`` or ``*.egg-info`` in the checkout.

    Those directories hold copies of production modules. They are visible to every
    other test that scans the repository (and to parallel root lanes), and they
    persist on a reused checkout. Both an installed project and the repository
    root (the Navigation Registry project) are built here.
    """
    projects = (WORKFLOW_SCHEDULER_PROJECT, NAVIGATION_REGISTRY_PROJECT)
    watched = (WORKFLOW_SCHEDULER_PROJECT, ROOT / "src")
    before = _tree_snapshot(*watched)
    root_entries = {path.name for path in ROOT.iterdir()}
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    staging = tmp_path / "sources"
    _run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
         "--wheel-dir", str(wheel_dir), *(str(stage_project(p, staging)) for p in projects)],
        cwd=wheel_dir,
    )
    assert {wheel.name.split("-")[0] for wheel in wheel_dir.glob("*.whl")} == {
        "workflow_scheduler", "agent_os_navigation_registry",
    }
    assert _tree_snapshot(*watched) == before
    assert {path.name for path in ROOT.iterdir()} == root_entries


def test_distributions_carry_one_canonical_copy_of_every_runtime_module(
    built_wheels: dict[str, Path],
) -> None:
    """No module -- above all the descriptor loader -- is shipped twice."""
    wheel_modules = {
        name: {entry for entry in _wheel_names(wheel) if entry.endswith(".py")}
        for name, wheel in built_wheels.items()
    }
    seen: dict[str, str] = {}
    for name, modules in wheel_modules.items():
        for module in modules:
            assert module not in seen, (module, seen[module], name)
            seen[module] = name

    service_modules = wheel_modules["agent_os_execution_service"]
    scheduler_modules = wheel_modules["workflow_scheduler"]
    assert service_modules & scheduler_modules == set()

    # The canonical GitHub provider moved to Scheduler with its direct consumers.
    github_provider = "scripts/agent_os_github_issue_provider/request.py"
    github_carriers = [
        name for name, wheel in built_wheels.items() if github_provider in _wheel_names(wheel)
    ]
    assert github_carriers == ["workflow_scheduler"]

    # The canonical descriptor loader is carried by exactly one distribution.
    carriers = [
        name
        for name, wheel in built_wheels.items()
        if CANONICAL_DESCRIPTOR_LOADER in _wheel_names(wheel)
    ]
    assert carriers == ["workflow_scheduler"]

    # It is distributed, never copied: the shipped bytes are the canonical file.
    with zipfile.ZipFile(built_wheels["workflow_scheduler"]) as archive:
        shipped = archive.read(CANONICAL_DESCRIPTOR_LOADER)
    assert shipped == (ROOT / CANONICAL_DESCRIPTOR_LOADER).read_bytes()

    # #3158: both modules the installed ``agent-os-mcp`` server imports at
    # module scope are carried by exactly one declared host distribution.
    issue_labels_carriers = [
        name
        for name, wheel in built_wheels.items()
        if "scripts/agent_os_issue_labels/connected_issue_creation.py" in _wheel_names(wheel)
    ]
    assert issue_labels_carriers == ["workflow_scheduler"]
    navigation_carriers = [
        name
        for name, wheel in built_wheels.items()
        if "navigation_registry/__init__.py" in _wheel_names(wheel)
    ]
    assert navigation_carriers == ["agent_os_navigation_registry"]
    contracts_carriers = [
        name
        for name, wheel in built_wheels.items()
        if "instructional_workflow_contracts/__init__.py" in _wheel_names(wheel)
    ]
    assert contracts_carriers == ["instructional_workflow_contracts"]


def test_explicit_package_lists_still_cover_every_source_module(
    built_wheels: dict[str, Path],
) -> None:
    """Guard the cost of listing packages explicitly.

    ``packages.find`` cannot discover the out-of-tree ``scripts.*`` packages, so
    both distributions list their packages by hand. A new subpackage added to
    either source tree would otherwise be dropped from the wheel silently.
    """
    shipped = {
        name
        for wheel in built_wheels.values()
        for name in _wheel_names(wheel)
        if name.endswith(".py")
    }
    sources = {
        WORKFLOW_SCHEDULER_PROJECT / "src" / "workflow_scheduler": "workflow_scheduler",
        EXECUTION_SERVICE_PROJECT / "src" / "agent_os_execution_service": "agent_os_execution_service",
    }
    for package in (
        "agent_os_candidate_packet",
        "agent_os_candidate_packet_live_input",
        "agent_os_execution_capabilities",
        "agent_os_execution_checkpoint",
        "agent_os_github_issue_provider",
        "agent_os_issue_acceptance",
        "agent_os_issue_labels",
        "agent_os_remote_validation",
        "agent_os_required_check",
    ):
        sources[ROOT / "scripts" / package] = f"scripts/{package}"

    missing = []
    for source_root, shipped_prefix in sources.items():
        for module in source_root.rglob("*.py"):
            if "__pycache__" in module.parts:
                continue
            relative = module.relative_to(source_root).as_posix()
            if f"{shipped_prefix}/{relative}" not in shipped:
                missing.append(f"{shipped_prefix}/{relative}")
    assert missing == []


def test_execution_service_declares_a_deterministic_scheduler_dependency(
    built_wheels: dict[str, Path],
) -> None:
    requirements = _wheel_metadata(
        built_wheels["agent_os_execution_service"]
    ).get_all("Requires-Dist", [])
    scheduler = [
        requirement.replace(" ", "")
        for requirement in requirements
        if requirement.lower().startswith("workflow-scheduler")
    ]
    assert len(scheduler) == 1
    assert ">=0.18.0" in scheduler[0]
    assert "<0.19.0" in scheduler[0]

    # The Scheduler distribution must not depend back on the execution service.
    scheduler_requirements = _wheel_metadata(
        built_wheels["workflow_scheduler"]
    ).get_all("Requires-Dist", [])
    assert not any(
        requirement.lower().startswith("agent-os-execution-service")
        for requirement in scheduler_requirements
    )


def test_isolated_installation_imports_the_production_governed_resume_graph(
    installed_runtime: tuple[Path, Path],
) -> None:
    """The #1287 production composition imports from a clean installation."""
    python, outside_repository = installed_runtime
    probe = _run(
        [
            str(python),
            "-c",
            (
                "import json, sys; "
                "import agent_os_execution_service as service; "
                "import workflow_scheduler; "
                "from scripts.agent_os_execution_checkpoint.invocation_descriptor "
                "import load_invocation_descriptor; "
                "import agent_os_execution_service.production_host_composition as phc; "
                "import agent_os_execution_service.production_host_bootstrap as bootstrap; "
                "import agent_os_execution_service.host_github_read_transport as ghread; "
                "import agent_os_execution_service.governed_resume_entrypoint as entrypoint; "
                "print(json.dumps({"
                "'service': service.__file__, "
                "'scheduler_paths': list(workflow_scheduler.__path__), "
                "'loader': load_invocation_descriptor.__module__, "
                "'composition': phc.__file__, "
                "'bootstrap': bootstrap.__file__, "
                "'github_read': ghread.__file__, "
                "'entrypoint': entrypoint.__file__, "
                "'one_loader': phc.load_invocation_descriptor is load_invocation_descriptor, "
                "'sys_path': sys.path}))"
            ),
        ],
        cwd=outside_repository,
    )
    observed = json.loads(probe.stdout)

    environment_root = python.parent.parent.resolve()
    repository_root = ROOT.resolve()
    located = {
        key: observed[key]
        for key in (
            "service",
            "composition",
            "bootstrap",
            "github_read",
            "entrypoint",
        )
    }
    # ``workflow_scheduler`` is a namespace package, so it is located by its
    # search path rather than by a module file.
    located.update(
        {f"scheduler[{index}]": entry for index, entry in enumerate(observed["scheduler_paths"])}
    )
    assert observed["scheduler_paths"]
    for key, location in located.items():
        module_path = Path(location).resolve()
        assert module_path.is_relative_to(environment_root), (key, location)
        assert not module_path.is_relative_to(repository_root), (key, location)

    # Production composition binds the one canonical descriptor loader.
    assert observed["loader"] == "scripts.agent_os_execution_checkpoint.invocation_descriptor"
    assert observed["one_loader"] is True

    # The success above cannot be a repository-root or checkout accident.
    for entry in observed["sys_path"]:
        if not entry:
            continue
        resolved = Path(entry).resolve()
        assert not resolved.is_relative_to(repository_root), entry


def test_isolated_installation_imports_the_mcp_server_closure(
    installed_runtime: tuple[Path, Path],
) -> None:
    """The #2528 ``agent-os-mcp`` server imports from a clean installation.

    #3158: wheels built from main failed here with
    ``ModuleNotFoundError: No module named 'instructional_workflow_contracts'``
    (and would next fail on ``scripts.agent_os_issue_labels``) because the
    import closure of ``agent_os_execution_service.mcp_server`` reached modules
    no declared host distribution shipped. Import/startup only: the module
    import executes the full closure, which is exactly the boundary the
    installed ``agent-os-mcp`` entry point crosses before serving stdio.
    """
    python, outside_repository = installed_runtime
    probe = _run(
        [
            str(python),
            "-c",
            (
                "import json, sys; "
                "import agent_os_execution_service.mcp_server as server; "
                "import instructional_workflow_contracts as contracts; "
                "from scripts.agent_os_issue_labels import connected_issue_creation; "
                "print(json.dumps({"
                "'server': server.__file__, "
                "'contracts': contracts.__file__, "
                "'issue_labels': connected_issue_creation.__file__, "
                "'sys_path': sys.path}))"
            ),
        ],
        cwd=outside_repository,
    )
    observed = json.loads(probe.stdout)

    environment_root = python.parent.parent.resolve()
    repository_root = ROOT.resolve()
    for key in ("server", "contracts", "issue_labels"):
        module_path = Path(observed[key]).resolve()
        assert module_path.is_relative_to(environment_root), (key, observed[key])
        assert not module_path.is_relative_to(repository_root), (key, observed[key])

    # The two #3158 modules resolve through their single declared carriers.
    assert (
        Path(observed["contracts"]).resolve().parent.name
        == "instructional_workflow_contracts"
    )
    assert "scripts/agent_os_issue_labels" in observed["issue_labels"].replace("\\", "/")

    # The success above cannot be a repository-root or checkout accident.
    for entry in observed["sys_path"]:
        if not entry:
            continue
        resolved = Path(entry).resolve()
        assert not resolved.is_relative_to(repository_root), entry


def test_installed_agent_os_mcp_entry_point_exists(
    installed_runtime: tuple[Path, Path],
) -> None:
    """The ``agent-os-mcp`` console script is installed with the service."""
    python, _outside_repository = installed_runtime
    script = python.parent / ("agent-os-mcp.exe" if os.name == "nt" else "agent-os-mcp")
    assert script.is_file(), script
    assert "agent_os_execution_service.mcp_server" in script.read_text()


def test_installed_host_ingress_entry_points_reach_their_argv_boundary(
    installed_runtime: tuple[Path, Path],
) -> None:
    """All five #3333 host ingress console scripts install and resolve.

    Each script is executed with no arguments in the isolated environment:
    argparse rejects the missing required options (exit code 2), which
    proves the script's module target and its full import graph resolved
    from the installed wheels. A ModuleNotFoundError or ImportError would
    mean the packaged entry point cannot reach its own runtime.
    """
    python, outside_repository = installed_runtime
    required_option = {
        "agent-os-host-capture-custody": "--dependency-readiness-evidence-id",
        "agent-os-host-freeze-pre-validation-evidence": "--candidate-provenance-id",
        "agent-os-host-originate-authorized-validation-request": (
            "--candidate-provenance-id"
        ),
        "agent-os-host-record-dependency-readiness": "--candidate-provenance-id",
        "agent-os-host-run-authorized-validation": "--expected-request-id",
    }
    for name, option in required_option.items():
        script = python.parent / (f"{name}.exe" if os.name == "nt" else name)
        assert script.is_file(), script
        assert "agent_os_execution_service.host_ingress" in script.read_text()
        result = _run(
            [str(script)],
            cwd=outside_repository,
            check=False,
        )
        assert result.returncode == 2, (name, result.returncode, result.stderr)
        assert option in result.stderr, (name, result.stderr)
        assert "ModuleNotFoundError" not in result.stderr
        assert "ImportError" not in result.stderr


def test_installed_entrypoint_reaches_its_argv_boundary_without_dispatching(
    installed_runtime: tuple[Path, Path],
) -> None:
    """``python3 -m ...governed_resume_entrypoint`` is what the wrapper runs.

    Import/startup only: with no ``--handoff-id`` the frozen contract rejects
    argv before reconstruction or dispatch can occur, which is exactly the
    boundary #1300 proves. No Scheduler job, lease, or reconstruction runs.
    """
    python, outside_repository = installed_runtime
    result = _run(
        [
            str(python),
            "-m",
            "agent_os_execution_service.governed_resume_entrypoint",
        ],
        cwd=outside_repository,
        check=False,
    )
    assert result.returncode != 0
    assert "--handoff-id" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr
    assert "ImportError" not in result.stderr


def test_missing_runtime_dependency_fails_explicitly(
    built_wheels: dict[str, Path], tmp_path: Path
) -> None:
    """An incomplete installation must fail loudly, never silently degrade."""
    environment = tmp_path / "incomplete"
    venv.EnvBuilder(with_pip=True, system_site_packages=False).create(environment)
    python = _venv_python(environment)
    wheel_dir = built_wheels["agent_os_execution_service"].parent
    _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            str(built_wheels["agent_os_execution_service"]),
        ],
        cwd=wheel_dir,
    )
    result = _run(
        [str(python), "-c", "import agent_os_execution_service"],
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode != 0
    assert "ModuleNotFoundError" in result.stderr
