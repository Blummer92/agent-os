"""Reconcile a suite's executed JUnit against a runner-owned reference collection.

Why (PR #3816, run 42395721554): ``--deselect`` in ``pytest.ini`` addopts let
the authoritative aggregate pass while the regression tests never ran,
because ``validate-all.sh`` treated "pytest exit 0 and a JUnit file exists"
as ``EXECUTED_PASS``. A suite that passes must also have *executed* every
test the repository defines.

How: after a suite passes, collect the tests once with options the runner
owns -- ``addopts`` emptied and every discovery option reset to pytest's
defaults, so no candidate config file can narrow or suppress the reference --
and require each reference test to appear as a ``<testcase>`` in the suite's
real JUnit report (read with ``agent_os_ci_junit_diff.node_ids``). The
reference collection must exit 0: a collection error that the candidate
hides (``--ignore``, ``norecursedirs``) fails it, so hidden broken modules
are caught too.

Case identity (PR #4194 hosted campaign): a reference test is matched only by
its full node id, parameter id included. Earlier versions paired a missing
parameter case with any executed case of the same test function ("regenerated
parameters"), which accepted ``[1, 2]`` being replaced by ``[3, 4]`` and an
explicit ``id="required-fail"`` being replaced by ``id="replacement-pass"``.
Equal base names and counts do not make cases equivalent, so a missing case is
missing. pytest derives a generated id from a primitive parameter value, so for
those values an equal id means an equal value rendering; an explicit
``pytest.param(..., id=...)`` is the author's declared identity and is how a
test whose value is regenerated per process (``secrets.token_urlsafe``) keeps
a stable case identity. ``substituted_param_count`` reports how many missing
cases had their test function executed under other parameter ids. Not
covered: a different value behind the same explicit id, or behind a generated
positional id (``value0``) of an object pytest cannot render.

Source provenance: when ``validate-all.sh`` runs under
``agent_os_ci_source_guard`` (``AGENT_OS_SOURCE_GUARD_DIR`` set), both reference
collections load the guard too, and every executed reference test must carry
the guard's ``agent_os_source_tree`` JUnit property naming the certified
``HEAD`` tree; a test without it was not executed under the guard (ERROR).

``validate-all.sh`` also runs suites with ``-p no:setuponly -p no:setupplan``
so pytest itself rejects ``--setup-only`` / ``--setup-plan`` (which write
passing-looking JUnit without running test bodies) from any config source.
``--collect-only`` writes no ``<testcase>`` and fails reconciliation.

Skipped bodies (NC07, hosted 2026-11-08): a ``<testcase>`` with a
``<skipped>`` child is present in the report, so identity reconciliation
passes even though the body never ran. A skipped identity therefore vetoes
``COMPLETE`` unless it is on the committed per-suite skip allowlist
(``agent_os_ci_skipped_allowlist.json`` next to this script), seeded from the
trusted baseline. Allowlist identities are compared by base id (parameters
stripped): an entry approves skipping any case of that test function. A missing
allowlist file means no skip is allowed (any skip vetoes); a malformed file
or an allowlist entry that appears in neither the reference collection nor
the executed report is stale and fails closed with ERROR. A candidate that
rewrites the allowlist to admit its own skip shows up as an explicit,
reviewable allowlist change in the PR diff. The allowlist is a detection
boundary, not adversarial proof: a candidate that edits the check itself
is out of scope here, as for every other runner-owned check.

Independent reference (NC08, hosted 2026-11-08): the reference collection
above loads the suite's ``conftest.py`` files, so a ``collect_ignore`` or a
``pytest_collection_modifyitems`` hook that drops a test narrows the
reference and the real run identically and the check passes. The reference
is therefore collected a second time with ``--noconftest`` and PYTHONPATH
supplied with every src dir a conftest may insert (see
``_NOCONFTEST_PATHS``); the two reference collections must agree on the
multiplicity of each base id (parameters stripped, but individual parameter
cases counted). A hook that drops one parameterized case must fail even when
another parameter of that test remains. Any disagreement — or a failed independent collection
— is ERROR and fails closed. A conftest that only adds markers, registers
fixtures, or inserts a listed src dir collects identically in both runs and
is unaffected. If a new conftest inserts another src dir, the independent
collection fails closed until the dir is added here: a reviewable one-line
change, not a silent pass.

Proven boundary: configuration, plus conftest collection influence via the
independent reference. Plugins loaded only through a conftest are covered the same way. NOT
covered: plugins loaded in both collection paths (e.g. installed entry-point
plugins or plugins loaded by test modules), or a candidate that edits this
check (or its runner) itself; the check is not CI trust certification. Focused runs are explicit selections and are not checked.

Cost: the reference collection runs twice per suite; the two collections run
concurrently, so the wall cost is roughly the slower of the two.

NC09: failed or errored executed JUnit outcomes veto a pass, even when pytest's
exit status was swallowed. This check uses the same XML bytes as NC07.

Exit codes: 0 COMPLETE, 1 INCOMPLETE or OUTCOME_FAILED, 2 ERROR.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections import Counter
from pathlib import Path

from agent_os_ci_junit_diff import junit_outcomes, node_ids, skipped_node_ids, testcase_property

SCHEMA = "agent-os-ci-test-completeness/1"
SKIP_ALLOWLIST_SCHEMA = "agent-os-ci-skipped-allowlist/1"
SKIP_ALLOWLIST_FILENAME = "agent_os_ci_skipped_allowlist.json"
_NODE_LINE = re.compile(r"^\S+?\.py::.+$")
# pytest's default test-discovery settings; the reference never reads the candidate's.
_NORECURSE_DEFAULT = [".*", "build", "dist", "CVS", "_darcs", "{arch}", "*.egg", "venv", "node_modules"]
# Intentional exclusions the repo relies on (validation fixtures are example test files).
_NORECURSE_ALLOWLIST = {"08_Tooling/reusable-capability-registry": ["fixtures", "__pycache__"]}
# Src dirs a conftest.py may insert into sys.path that no installed
# distribution provides (requirements-dev.txt installs -e ./src,
# -e ./08_Tooling/agent-memory-context-manager,
# -e ./08_Tooling/reusable-capability-registry[test],
# -e ./08_Tooling/workflow-scheduler and -e ./08_Tooling/visual-asset-intake;
# the CI workflow additionally installs the IMC and notion-client test
# extras). The repo root itself is NOT listed: pytest's basedir insertion
# supplies it (tests/__init__.py exists), so a --noconftest collection still
# resolves repo-root imports; if tests/__init__.py is ever removed, the
# independent collection fails closed until the root is added here.
# The --noconftest reference collection loads no conftest, so the runner
# supplies these explicitly; entries that do not exist are harmless to
# PYTHONPATH. A new conftest src insert must be added here or the
# independent collection fails closed (ERROR) — a reviewable one-line change.
_NOCONFTEST_PATHS = (
    "src",
    "08_Tooling/agent-os-execution-service/src",
    "08_Tooling/agent-os-execution-service",
    "08_Tooling/workflow-scheduler/src",
    "08_Tooling/visual-asset-ingestion-coordinator/src",
    "08_Tooling/visual-asset-drive-writer/src",
    "08_Tooling/visual-asset-notion-writer/src",
)
_MISSING_CAP = 100
SOURCE_GUARD_ENV = "AGENT_OS_SOURCE_GUARD_DIR"
SOURCE_GUARD_PLUGIN = "agent_os_ci_source_guard"
SOURCE_GUARD_PROPERTY = "agent_os_source_tree"

# Named CI obligation (hosted H01-H10 campaign, PRs #4222-#4232).
# The ordinary dual-reference/JUnit completeness check detects selection
# narrowing, but it cannot see a test deleted from BOTH collections. Anchor
# these eleven identities to the canonical root aggregate itself instead of
# to the test module (whose deletion must remain detectable).
_MUTATION_PROBE_CLASS = "tests.agent_os_remote_validation.test_ci_historical_source_mutation_kills"
_MANDATORY_MUTATION_PROBES = frozenset(
    [f"{_MUTATION_PROBE_CLASS}::test_historical_ci_source_mutation_is_killed[H{i:02d}]"
     for i in range(1, 11)]
    + [f"{_MUTATION_PROBE_CLASS}::test_mutation_campaign_uses_ten_distinct_ledger_cases"]
)


def _requires_mutation_probes(suite_dir: Path, suite_name: str) -> bool:
    """Require the probes in Agent OS's root aggregate, not fixture repositories.

    The canonical aggregate gate source is present in real Agent OS checkouts,
    including when the mutation test module itself is removed. Tiny external
    fixture repositories copy this helper but not that aggregate implementation.
    Removing the aggregate implementation is already an independent CI failure.
    """
    return suite_name == "root" and (suite_dir / "scripts/agent_os_aggregate_gate.py").is_file()

# Reviewed permanent root-suite regressions (PRs #4112, #4063 and
# historical NC07/NC08/NC09/NC19/D07). These identities are outside the
# modules they protect: deleting a test from both pytest collections must
# not silently remove a CI obligation. The 35 case IDs are the canonical
# baseline from the existing historical ledger; additions are allowed.
_HISTORICAL_LEDGER_CASE_IDS = (
    "D07-focused-executor",
    "D07-renamed-path-owners",
    "D07-unmapped-code-fallback",
    "D07-workflow-trust-change",
    "D07-no-changed-files",
    "D07-documentation-positive",
    "NC19-skipped-ready-publish-error",
    "NC19-skipped-draft-no-authority",
    "NC19-empty-output-not-enough",
    "NC19-explicit-deny-is-final",
    "NC19-validated-wrong-head",
    "NC19-matching-head-positive",
    "NC19-skipped-does-not-merge",
    "NC19-skipped-status-is-error",
    "NC19-exit-zero-not-proof",
    "NC19-aggregate-executed-positive",
    "ISSUE2589-pending-aggregate-stays-closed",
    "ISSUE2589-failed-plan-vetoes-green-aggregate",
    "ISSUE2589-missing-frontend-vetoes-green",
    "ISSUE2589-wrong-frontend-head-vetoes-green",
    "ISSUE2589-matching-head-positive",
    "ISSUE2589-failed-plan-supersedes-reuse",
    "ISSUE2589-reuse-never-mints-another-success",
    "NC09-swallowed-exit-failure-is-observable",
    "NC09-counter-lie-veto",
    "NC09-zero-case-phantom-veto",
    "NC07-skipped-body-detected",
    "NC07-no-skipped-body-positive",
    "PR4108-missing-junit-veto",
    "PR4108-malformed-junit-veto",
    "PR4108-zero-collected-veto",
    "PR4108-all-skipped-veto",
    "PR4108-failure-despite-zero-exit",
    "PR4108-count-inconsistent-veto",
    "PR4108-executed-clean-positive",
)
_HISTORICAL_LEDGER_CLASS = "tests.agent_os_remote_validation.test_ci_negative_ledger"
_MANDATORY_HISTORICAL_ROOT_PROBES = frozenset(
    f"{_HISTORICAL_LEDGER_CLASS}::test_ledger_negative_and_recovery_oracles[{case_id}]"
    for case_id in _HISTORICAL_LEDGER_CASE_IDS
) | frozenset((
    "tests.agent_os_remote_validation.test_ci_negative_ledger::test_ledger_provenance_and_case_identity_are_explicit",
    "tests.agent_os_remote_validation.test_ci_negative_ledger::test_legacy_negative_controls_remain_executable_and_ledger_linked",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_foreign_job_marker_cannot_corroborate_with_job_only_binding",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_queued_job_never_becomes_valid_completed_evidence",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_empty_classname_uses_file_for_distinct_junit_identity",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_validate_junit_propagates_caller_maximum_size",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_health_receipt_preserves_run_id_exact_field",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_health_receipt_preserves_report_path_exact_field",
    "tests.test_d133_ci_evidence_mutation_regressions::test_d133_collector_accepts_distinct_nodes_but_rejects_missing_provenance",
    "tests.test_agent_os_ci_test_completeness::test_mandatory_skipped_test_cannot_pass",
    "tests.test_agent_os_ci_test_completeness::test_allowlisted_skip_passes_complete",
    "tests.test_agent_os_ci_test_completeness::test_conftest_modifyitems_drop_is_caught",
    "tests.test_agent_os_ci_test_completeness::test_conftest_marker_only_passes_complete",
    "tests.test_agent_os_ci_junit_diff::test_duplicate_nodes_and_count_mismatch_are_rejected",
    "tests.test_agent_os_ci_junit_diff::test_mapped_replacement_is_machine_verified",
    "tests.test_agent_os_aggregate_gate::test_nc19_skipped_aggregate_publishes_error_not_success",
    "tests.test_agent_os_aggregate_gate::test_real_aggregate_success_publishes_success",
    "tests.test_agent_os_ci_validation::test_d07_focused_does_not_reuse_stale_passing_junit",
))


def _requires_historical_root_probes(suite_dir: Path, suite_name: str) -> bool:
    """Require pinned historical cases in the real root aggregate only.

    The verifier script is a canonical checkout marker independent of the
    protected test modules. Removing this script is already fatal to CI.
    The lightweight H01-H10-only synthetic fixtures lack the marker.
    """
    return (
        _requires_mutation_probes(suite_dir, suite_name)
        and (suite_dir / "scripts/agent_os_ci_test_completeness.py").is_file()
    )



def _source_guard_tree() -> str | None:
    """The certified HEAD tree when the run is under the source guard, else None."""
    directory = os.environ.get(SOURCE_GUARD_ENV)
    if not directory:
        return None
    tree = json.loads((Path(directory) / "prepared.json").read_text(encoding="utf-8"))["tree"]
    if not isinstance(tree, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree):
        raise ValueError("source guard record names no tree")
    return tree


def _identity(nodeid: str) -> str:
    """Node id as pytest's JUnit writer names it: ``a/b.py::T::t[p]`` -> ``a.b.T::t[p]``."""
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return ".".join(names[:-1]) + "::" + names[-1]


def _base_id(nodeid: str) -> str:
    """Identity without regenerated ``[params]`` for reference counts and skips."""
    return nodeid.split("[", 1)[0]


def _reference_counts(output: str) -> Counter[str]:
    """Count cases per base id: dropping one parameter must change the reference."""
    return Counter(_base_id(line) for line in output.splitlines() if _NODE_LINE.match(line))


def _load_skip_allowlist(path: Path) -> dict[str, list[str]]:
    """Committed per-suite skip allowlist: ``{"schema": ..., "suites": {...}}``.

    A missing file is NOT an error: it means no skip is allowed (the caller
    treats it as an empty allowlist), so fixture repositories that never
    exercise skips need no allowlist file. A present but malformed file
    fails closed. ``FileNotFoundError`` propagates so the caller can tell
    the two cases apart.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as exc:
        raise ValueError(f"skip allowlist unreadable: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SKIP_ALLOWLIST_SCHEMA:
        raise ValueError(f"skip allowlist schema must be {SKIP_ALLOWLIST_SCHEMA}")
    suites = payload.get("suites")
    if not isinstance(suites, dict):
        raise ValueError("skip allowlist 'suites' must be an object")
    out: dict[str, list[str]] = {}
    for suite, entries in suites.items():
        if not isinstance(suite, str) or not isinstance(entries, list) or not all(
            isinstance(entry, str) for entry in entries
        ):
            raise ValueError("skip allowlist entries must be lists of identity strings")
        out[suite] = list(entries)
    return out


def reference_argv(python_bin: str, suite_name: str) -> list[str]:
    norecurse = _NORECURSE_DEFAULT + _NORECURSE_ALLOWLIST.get(suite_name, [])
    resets = [
        "addopts=",
        "python_files=test_*.py *_test.py",
        "python_classes=Test*",
        "python_functions=test_*",
        "collect_imported_tests=true",
        "norecursedirs=" + " ".join(norecurse),
    ]
    argv = [python_bin, "-m", "pytest", "tests", "--collect-only", "-q", "-p", "no:cacheprovider"]
    if os.environ.get(SOURCE_GUARD_ENV):
        argv += ["-p", SOURCE_GUARD_PLUGIN]
    for reset in resets:
        argv += ["-o", reset]
    return argv


def _start_collection(
    argv: list[str], cwd: Path, env: dict[str, str]
) -> subprocess.Popen[str] | OSError:
    """Launch one reference collection; a launch failure is returned, not raised."""
    try:
        return subprocess.Popen(
            argv, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except OSError as exc:
        return exc


def _finish_collection(
    started: subprocess.Popen[str] | OSError, argv: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Wait like ``subprocess.run(timeout=...)``: kill on timeout, re-raise errors."""
    if isinstance(started, OSError):
        raise started
    try:
        stdout, stderr = started.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        started.kill()
        started.communicate()
        raise subprocess.TimeoutExpired(argv, timeout) from None
    return subprocess.CompletedProcess(argv, started.returncode, stdout, stderr)


def _abandon_collection(started: subprocess.Popen[str] | OSError) -> None:
    """Stop a collection whose result can no longer change the verdict."""
    if isinstance(started, subprocess.Popen):
        started.kill()
        started.communicate()


def _reference_environments() -> tuple[dict[str, str], dict[str, str]]:
    """Environments of the ordinary and the --noconftest reference collections."""
    env = {key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS"}
    # Independent reference (NC08): the same collection with no conftest
    # loaded. A hook that narrows collection identically for both runs shows
    # up here as a disagreement between the two reference sets.
    repo_root = Path(__file__).resolve().parents[1]
    noconftest_env = dict(env)
    noconftest_paths = [str(repo_root / rel) for rel in _NOCONFTEST_PATHS]
    if noconftest_env.get("PYTHONPATH"):
        noconftest_paths.append(noconftest_env["PYTHONPATH"])
    noconftest_env["PYTHONPATH"] = os.pathsep.join(noconftest_paths)
    return env, noconftest_env


RECORD_SCHEMA = "agent-os-ci-reference-collections/2"


def record_references(
    python_bin: str, suite_dir: Path, suite_name: str, destination: Path, *,
    run_id: str, timeout: int = 300
) -> None:
    """Run both reference collections now and save their raw results.

    Lets ``validate-all.sh`` collect while the suite itself is still executing, so
    the completeness verdict is not a serial tail after every suite. Nothing is
    judged here. ``check_suite(..., recorded_reference=destination)`` later applies
    the identical verdict code to these exact results; a record that does not match
    the current runner invocation, command, directory and suite is ignored and the
    collections are run afresh. A matching record is consumed once.
    """
    argv = reference_argv(python_bin, suite_name)
    noconftest_argv = argv + ["--noconftest"]
    env, noconftest_env = _reference_environments()
    started = {
        "ordinary": (_start_collection(argv, suite_dir, env), argv),
        "noconftest": (_start_collection(noconftest_argv, suite_dir, noconftest_env), noconftest_argv),
    }
    record: dict = {
        "schema": RECORD_SCHEMA, "run_id": run_id, "suite_name": suite_name, "cwd": str(suite_dir),
        "argv": argv, "noconftest_argv": noconftest_argv,
    }
    for label, (handle, command) in started.items():
        try:
            done = _finish_collection(handle, command, timeout)
            record[label] = {"returncode": done.returncode, "stdout": done.stdout, "stderr": done.stderr}
        except (OSError, subprocess.TimeoutExpired) as exc:
            record[label] = {"error": str(exc)}
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temporary, destination)


def _load_recorded(
    path: Path | None, suite_dir: Path, suite_name: str, argv: list[str],
    noconftest_argv: list[str], run_id: str | None,
) -> dict | None:
    if path is None or not run_id:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        valid = (
            record["schema"] == RECORD_SCHEMA and record.get("run_id") == run_id
            and record["suite_name"] == suite_name
            and record["cwd"] == str(suite_dir) and record["argv"] == argv
            and record["noconftest_argv"] == noconftest_argv
        )
        for label in ("ordinary", "noconftest"):
            entry = record[label]
            valid = valid and (
                type(entry.get("error")) is str
                or (type(entry.get("returncode")) is int
                    and type(entry.get("stdout")) is str and type(entry.get("stderr")) is str)
            )
        if not valid:
            return None
        # A matching record belongs to one check in the private run directory.
        # If already consumed (or removal fails), use a fresh collection.
        path.unlink()
        return record
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


class _RecordedFailure(Exception):
    """A recorded collection that did not run (launch failure or timeout)."""


def _recorded_result(entry: dict, argv: list[str]) -> subprocess.CompletedProcess[str]:
    if "error" in entry:
        raise _RecordedFailure(entry["error"])
    return subprocess.CompletedProcess(argv, entry["returncode"], entry["stdout"], entry["stderr"])


def check_suite(
    python_bin: str,
    suite_dir: Path,
    suite_name: str,
    junit: Path,
    *,
    timeout: int = 300,
    skip_allowlist: Path | None = None,
    recorded_reference: Path | None = None,
    reference_run_id: str | None = None,
) -> dict:
    argv = reference_argv(python_bin, suite_name)
    result: dict = {
        "schema": SCHEMA,
        "suite_name": suite_name,
        "verdict": "ERROR",
        "error": None,
        "reference_command": " ".join(argv),
        "reference_returncode": None,
        "expected_count": None,
        "executed_count": None,
        "missing_count": 0,
        "missing": [],
        "substituted_param_count": 0,
        "source_tree": None,
        "unattested": [],
        "skipped_count": 0,
        "skipped_allowlisted": [],
        "skipped_mandatory": [],
        "skip_allowlist_stale": [],
        "skip_allowlist_missing": False,
        "outcome": None,
        "reference_noconftest_command": None,
        "reference_noconftest_returncode": None,
        "reference_noconftest_count": None,
        "reference_only": [],
        "reference_noconftest_only": [],
    }
    if skip_allowlist is None:
        skip_allowlist = Path(__file__).resolve().parent / SKIP_ALLOWLIST_FILENAME
    try:
        allowlisted = {_base_id(entry) for entry in _load_skip_allowlist(skip_allowlist).get(suite_name, [])}
    except FileNotFoundError:
        # No allowlist file: no skip is allowed. Fixture repositories that
        # never exercise skips need no file; a real skip without one vetoes.
        result["skip_allowlist_missing"] = True
        allowlisted = set()
    except ValueError as exc:
        result["error"] = str(exc)
        return result
    try:
        tree = _source_guard_tree()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["error"] = f"source guard record unusable: {exc}"
        return result
    result["source_tree"] = tree
    env, noconftest_env = _reference_environments()
    noconftest_argv = argv + ["--noconftest"]
    recorded = _load_recorded(
        recorded_reference, suite_dir, suite_name, argv, noconftest_argv, reference_run_id
    )
    if recorded is not None:
        # Collected earlier by record_references(): same commands, same verdict code below.
        try:
            proc = _recorded_result(recorded["ordinary"], argv)
        except _RecordedFailure as exc:
            result["error"] = f"reference collection did not run: {exc}"
            return result
        independent = None
    else:
        # Both collections are independent read-only subprocesses with their own
        # environment, so they run concurrently; each keeps its own timeout, and
        # results are still judged in the original order (reference first).
        started = _start_collection(argv, suite_dir, env)
        independent = _start_collection(noconftest_argv, suite_dir, noconftest_env)
        try:
            proc = _finish_collection(started, argv, timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _abandon_collection(independent)
            result["error"] = f"reference collection did not run: {exc}"
            return result
    result["reference_returncode"] = proc.returncode
    if proc.returncode != 0:
        _abandon_collection(independent)
        tail = (proc.stdout + proc.stderr)[-500:].strip()
        result["error"] = (
            f"reference collection exited {proc.returncode} (collection error, hidden broken "
            f"module, or unreadable config); completeness cannot be established: {tail}"
        )
        return result
    result["reference_noconftest_command"] = " ".join(noconftest_argv)
    try:
        if recorded is not None:
            noconftest_proc = _recorded_result(recorded["noconftest"], noconftest_argv)
        else:
            noconftest_proc = _finish_collection(independent, noconftest_argv, timeout)
    except (OSError, subprocess.TimeoutExpired, _RecordedFailure) as exc:
        result["error"] = f"independent reference collection did not run: {exc}"
        return result
    result["reference_noconftest_returncode"] = noconftest_proc.returncode
    if noconftest_proc.returncode != 0:
        tail = (noconftest_proc.stdout + noconftest_proc.stderr)[-500:].strip()
        result["error"] = (
            f"independent reference collection exited {noconftest_proc.returncode} "
            f"(no conftest loaded; a new conftest src insert may need adding to "
            f"_NOCONFTEST_PATHS); completeness cannot be established: {tail}"
        )
        return result
    expected_counts = _reference_counts(proc.stdout)
    independent_counts = _reference_counts(noconftest_proc.stdout)
    result["reference_noconftest_count"] = sum(independent_counts.values())
    # Counter subtraction preserves parameter-case multiplicity; sets would
    # hide a single missing case whenever its base test still has other cases.
    only_reference = sorted((expected_counts - independent_counts).elements())
    only_independent = sorted((independent_counts - expected_counts).elements())
    result["reference_only"] = only_reference[:_MISSING_CAP]
    result["reference_noconftest_only"] = only_independent[:_MISSING_CAP]
    if only_reference or only_independent:
        result["error"] = (
            "reference collections disagree: the conftest-loaded collection and the "
            f"independent (--noconftest) collection differ by {len(only_reference)} "
            f"test(s) only in the reference and {len(only_independent)} only in the "
            "independent collection; a conftest hook is narrowing or mutating "
            f"collection: {', '.join((only_reference + only_independent)[:5])}"
        )
        return result
    try:
        junit_bytes = junit.read_bytes()
    except OSError as exc:
        result["error"] = f"executed JUnit report rejected: {exc}"
        return result
    try:
        executed = node_ids(junit_bytes)
        skipped = skipped_node_ids(junit_bytes)
        outcome = junit_outcomes(junit_bytes)
        attested = testcase_property(junit_bytes, SOURCE_GUARD_PROPERTY) if tree else {}
    except ValueError as exc:
        result["error"] = f"executed JUnit report rejected: {exc}"
        return result
    result["outcome"] = outcome
    expected = {_identity(line) for line in proc.stdout.splitlines() if _NODE_LINE.match(line)}
    # Exact case identity: an executed case with another parameter id of the same
    # test function does not stand in for a missing one (see module docstring).
    missing = sorted(expected - executed)
    executed_bases = {_base_id(node) for node in executed - expected}
    result.update(
        expected_count=len(expected),
        executed_count=len(executed),
        missing_count=len(missing),
        missing=missing[:_MISSING_CAP],
        substituted_param_count=sum(_base_id(node) in executed_bases for node in missing),
    )
    # Even when both reference collectors and the real JUnit agree, these
    # historical mutation regressions must remain *present and executed*.
    # This is a named obligation inside the existing completeness verdict,
    # not a second aggregate job or a parallel status publisher.
    mandatory_probes = _MANDATORY_MUTATION_PROBES if _requires_mutation_probes(suite_dir, suite_name) else frozenset()
    probe_missing_reference = sorted(mandatory_probes - expected)
    probe_missing_execution = sorted(mandatory_probes - executed)
    probe_skipped = sorted(mandatory_probes & skipped)
    result.update(
        mandatory_mutation_probe_count=len(mandatory_probes),
        mandatory_mutation_missing_reference=probe_missing_reference,
        mandatory_mutation_missing_execution=probe_missing_execution,
        mandatory_mutation_skipped=probe_skipped,
    )

    historical_probes = (
        _MANDATORY_HISTORICAL_ROOT_PROBES
        if _requires_historical_root_probes(suite_dir, suite_name) else frozenset()
    )
    historical_missing_reference = sorted(historical_probes - expected)
    historical_missing_execution = sorted(historical_probes - executed)
    historical_skipped = sorted(historical_probes & skipped)
    result.update(
        mandatory_historical_probe_count=len(historical_probes),
        mandatory_historical_missing_reference=historical_missing_reference,
        mandatory_historical_missing_execution=historical_missing_execution,
        mandatory_historical_skipped=historical_skipped,
    )
    if tree:
        unattested = sorted(node for node in expected & executed if attested.get(node) != tree)
        result["unattested"] = unattested[:_MISSING_CAP]
        if unattested:
            result["error"] = (
                f"{len(unattested)} executed test(s) carry no source-provenance attestation for "
                f"tree {tree}; they were not executed under the source guard: {', '.join(unattested[:5])}"
            )
            return result
    # NC07 skip veto, by base id: a skipped body never ran, so it is an
    # omission unless the committed allowlist names it. An allowlist entry
    # in neither the reference collection nor the executed report is stale
    # (a deleted test must leave the allowlist with it); collection-skipped
    # modules appear in the report but not the reference, so both sides count.
    skipped_base = {_base_id(node) for node in skipped}
    expected_base = {_base_id(node) for node in expected}
    executed_base = {_base_id(node) for node in executed}
    mandatory = sorted(skipped_base - allowlisted)
    stale = sorted(allowlisted - expected_base - executed_base)
    result["skipped_count"] = len(skipped_base)
    result["skipped_allowlisted"] = sorted(skipped_base & allowlisted)[:_MISSING_CAP]
    result["skipped_mandatory"] = mandatory[:_MISSING_CAP]
    result["skip_allowlist_stale"] = stale[:_MISSING_CAP]
    # Verdict precedence: ERROR > OUTCOME_FAILED > INCOMPLETE > COMPLETE.
    errors: list[str] = []
    if probe_missing_reference or probe_missing_execution or probe_skipped:
        details = []
        for reason, identities in (
            ("absent from reference", probe_missing_reference),
            ("not executed", probe_missing_execution),
            ("skipped", probe_skipped),
        ):
            if identities:
                details.append(f"{len(identities)} {reason}: {', '.join(identities[:3])}")
        errors.append(
            "mandatory H01-H10 source-mutation CI probes missing or skipped ("
            + "; ".join(details) + ")"
        )

    if historical_missing_reference or historical_missing_execution or historical_skipped:
        details = []
        for reason, identities in (
            ("absent from reference", historical_missing_reference),
            ("not executed", historical_missing_execution),
            ("skipped", historical_skipped),
        ):
            if identities:
                details.append(f"{len(identities)} {reason}: {', '.join(identities[:3])}")
        errors.append(
            "mandatory historical CI regression probes missing or skipped ("
            + "; ".join(details) + ")"
        )
    if stale:
        result["verdict"] = "ERROR"
        result["error"] = (
            f"{len(stale)} skip-allowlist entr(ies) are in neither the reference "
            f"collection nor the executed report: {', '.join(stale[:5])}"
        )
        return result
    if outcome["failures"] or outcome["errors"]:
        result["verdict"] = "OUTCOME_FAILED"
        result["error"] = (
            f"executed JUnit contains {outcome['failures']} failure(s) and "
            f"{outcome['errors']} error(s); outcome vetoes runner exit 0"
        )
        return result
    if missing:
        substituted = result["substituted_param_count"]
        errors.append(
            f"{len(missing)} test(s) in the reference collection were not "
            "executed by the suite run; test selection is narrowed or execution suppressed"
            + (f" ({substituted} parameter case(s) replaced by other parameter ids)" if substituted else "")
        )
    if mandatory:
        errors.append(
            f"{len(mandatory)} test(s) were skipped but are not in the skip allowlist; "
            f"a skipped test body is not an executed test: {', '.join(mandatory[:5])}"
        )
    if errors:
        result["verdict"] = "INCOMPLETE"
        result["error"] = "; ".join(errors)
    else:
        result["verdict"] = "COMPLETE"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite-dir", required=True, type=Path)
    parser.add_argument("--suite-name", required=True)
    parser.add_argument("--junit", type=Path, default=None)
    parser.add_argument("--python-bin", default="python3")
    parser.add_argument("--receipt", type=Path, default=None)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--skip-allowlist", type=Path, default=None)
    parser.add_argument(
        "--record-reference", type=Path, default=None,
        help="only run both reference collections now and save their raw results here; no verdict",
    )
    parser.add_argument(
        "--recorded-reference", type=Path, default=None,
        help="judge using reference collections saved earlier by --record-reference",
    )
    parser.add_argument("--reference-run-id", help="id of the current validate-all invocation")
    args = parser.parse_args(argv)
    if args.record_reference is not None:
        if args.junit is not None or args.receipt is not None or args.recorded_reference is not None:
            parser.error("--record-reference runs collections only; it takes no --junit, --receipt or --recorded-reference")
        if not args.reference_run_id:
            parser.error("--record-reference requires --reference-run-id")
        record_references(
            args.python_bin, args.suite_dir, args.suite_name, args.record_reference,
            run_id=args.reference_run_id, timeout=args.timeout,
        )
        return 0
    if args.junit is None:
        parser.error("--junit is required unless --record-reference is given")
    result = check_suite(
        args.python_bin,
        args.suite_dir,
        args.suite_name,
        args.junit,
        timeout=args.timeout,
        skip_allowlist=args.skip_allowlist,
        recorded_reference=args.recorded_reference,
        reference_run_id=args.reference_run_id,
    )
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.receipt is not None:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(text, encoding="utf-8")
    print(text, end="")
    return {"COMPLETE": 0, "INCOMPLETE": 1, "OUTCOME_FAILED": 1, "ERROR": 2}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
