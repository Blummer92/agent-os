# Agent OS Scripts

Runnable repository-level scripts. Python packages in this directory are
documented by their own modules and the reusable capability registry
(`04_Registry/reusable-capabilities.yml`).

## verify-repo-state.sh

Reusable repository-state verifier. It replaces the Git preflight block that
was previously pasted into Agent OS prompts: prompts now state the contract
("verify branch X against base Y") while the script owns the Git operations,
retries, validation, and evidence output.

```bash
scripts/verify-repo-state.sh [--create-from-base] <branch> [base]
```

Usage, branch-creation policy, dirty-tree policy, examples, and known
limitations are documented in `scripts/verify-repo-state.md`. The stdout
evidence format, stderr logging contract, exit codes, and retry behavior are in
`scripts/verify-repo-state-contract.md`. Tests: `tests/test_verify_repo_state.py`.

## build-chatgpt-checkout-package.sh

Builds one deterministic, exact-head ZIP for offline ChatGPT code-execution
validation, from an explicitly supplied branch, tag, or exact commit SHA. It
reuses `scripts/prepare-issue-worktree.sh` for all checkout/fetch/worktree
behavior rather than duplicating it.

```bash
scripts/build-chatgpt-checkout-package.sh \
  --repository <owner/name> --issue <n> --ref <branch|tag|sha40> \
  --output <absolute .zip path>
```

Syntax, manifest fields, exclusions, and the determinism boundary are documented
in `scripts/build-chatgpt-checkout-package.md`. Tests:
`tests/test_build_chatgpt_checkout_package.py`.

## agent-os-release-run.py

Offline deterministic release-run state evaluator for Issue #903. It consumes freshly reacquired GitHub evidence, reuses #988 validation-failure classification plus #1038 lifecycle-reconciliation and #1187 refresh receipts, binds validation and lifecycle state to the exact current PR head, and returns the next governed lifecycle action without performing GitHub writes itself.

```bash
python scripts/agent-os-release-run.py evidence.json
```

The contract now fails closed on behind/conflicted/unknown freshness, stale validation or reconciliation, unexplained head movement, out-of-band Draft -> Ready, and external merge/closure. Managed lifecycle labels remain non-authoritative derived cache. Contract, mobile/desktop usage, protected authorization pauses, and safety boundaries are documented in `scripts/agent-os-release-run.md`. Tests: `tests/test_agent_os_release_run.py`.

## validate-all.sh

Aggregate local validation runner: conservative Ruff linting, structural
validation, plus every discovered pytest suite.

```bash
./scripts/validate-all.sh
```

After execution, `TIMING RESULTS` reports observational elapsed time for each
check that already runs through the canonical runner boundary, including
Ruff linting, structural validation, optional focused checks, every discovered pytest suite,
and `aggregate total`. Durations are reported in seconds to millisecond display
precision. Timing does not change command selection, command order, failure
handling, overall status, or exit authority. If the runner cannot obtain a safe
timestamp, it reports `unavailable` for that timing rather than changing the
validation result.

Timing instrumentation itself does not add collection or execution passes.
The completeness checker below separately performs two reference collections
per passing suite; timing does not break out those collection durations.

Aggregate pytest suites run with bounded cross-suite concurrency (default: 3,
configurable from 1 through 8 with `VALIDATE_ALL_MAX_PARALLEL`). Each suite keeps
its existing pytest command and isolated output capture; results and timings are
rendered in deterministic discovery order after each bounded batch completes.
The Workflow Scheduler remains one suite with its existing coverage command.

The root and execution-service suites are each one pytest process and the longest
steps of the aggregate. With `VALIDATE_ALL_ROOT_LANES=auto` and
`VALIDATE_ALL_EXECUTION_SERVICE_LANES=auto` (the defaults) `validate-all.sh` runs
each as up to four concurrent plain `pytest` processes over disjoint whole test
modules, planned by `scripts/agent_os_ci_root_lanes.py` with the repository's
`root_shadow.partition`; execution-service is scheduled right after root so neither
long pole waits behind the short package suites. `auto` needs at least three CPUs,
about 1 GiB of available memory per lane and 64 test modules; otherwise (and with
the setting at `1`) the suite runs as the single process it always was. `2`-`4`
force that many lanes. A suite with a coverage target in
`scripts/ci-coverage-suites.tsv` is never laned, so adding execution-service there
would return it to one process. The lanes are merged back into the one suite JUnit
file, one suite output and one status, and the unchanged completeness check still
compares that file with the reference collection of the whole `tests` tree, so a
module in no lane or in two lanes cannot pass. The planner weights root modules
with `scripts/ci_perf/root_lane_weights.json`; execution-service partitions by test
count only (`--no-weights`), so root weights never leak into its plan. Lane
processes get the repository root on `PYTHONPATH` explicitly, because the
execution-service source imports repo-root `scripts.*` packages that a single
process resolves only through earlier test modules' `sys.path` inserts. Weights only
balance the lanes and never select or exclude a test, so a stale file costs speed,
not correctness. Regenerate it from a serial root JUnit when the balance drifts.

The reference collections of the completeness check are recorded while each suite
runs (the Coach suite's after it finishes, because it runs alone) and judged after the
parallel batch with `agent_os_ci_test_completeness.py --recorded-reference`; a missing
or foreign record falls back to collecting afresh, so the receipt is the same either way.

Issue #3432 extends coverage in the **same** aggregate pytest invocations for
`08_Tooling/reusable-capability-registry` and `08_Tooling/visual-asset-intake`.
These two suites report uncovered Python lines in the existing terminal/CI logs
using `--cov-report=term-missing`; Workflow Scheduler retains its original
`--cov=src/workflow_scheduler --cov-report=term` behavior. Coverage is limited
to each package's `src/<package>` directory, excluding separate test trees,
vendor dependencies, and unrelated/generated directories outside that path.
No repository-wide threshold, extra test pass, new dependency, or workflow is
introduced.

The runner sets a distinct temporary `COVERAGE_FILE` for each covered suite,
including parallel suites. Those intermediate data files are removed on exit;
there is no combine step or persistent coverage artifact. The regular aggregate
console output is the coverage report retained by the existing CI log path.
To inspect uncovered lines, run `./scripts/validate-all.sh` and read the
`term-missing` sections for the two packages. Uncovered code is **advisory
test-gap evidence**, not evidence that code is unreachable or safe to remove.
Any wire-or-retire decisions belong to #1729, and static security analysis to
#3427.

### Test-selection completeness (PR #3817)

A suite that passes must also have *executed* every test the repository defines
(PR #3816: `--deselect` in `pytest.ini` produced a green aggregate while the
regression tests never ran). Every suite writes JUnit (published under
`CI_JUNIT_DIR` when set, otherwise a private temp file), and after each passing
suite `scripts/agent_os_ci_test_completeness.py` requires every test of one
runner-owned reference collection (`addopts` emptied, discovery options reset to
pytest defaults, must exit 0) to appear as an executed `<testcase>` **with no
`<skipped>` child** — a skipped test body never ran, so it does not count as
executed. A skipped identity vetoes `COMPLETE` unless it is named in the
committed per-suite skip allowlist (`scripts/agent_os_ci_skipped_allowlist.json`,
seeded from the trusted baseline: 39 skipped testcases = 24 base ids, by base
id with `[params]` stripped). A missing allowlist file means no skip is allowed;
a malformed file or a stale entry (in neither the reference nor the executed
report) fails closed with `ERROR`. Suites run
with `-p no:setuponly -p no:setupplan`, so pytest itself rejects `--setup-only`
and `--setup-plan`. A failure records `TEST_SELECTION_INCOMPLETE` (or
`TEST_COLLECTION_ERROR` when the comparison could not be established) in the
manifest row `test selection completeness: <suite>`, whose receipt is
`test-completeness-<suite>.json`. The completeness checker performs two `--collect-only` reference passes per suite:
one normal and one `--noconftest`, comparing per-base-ID test multiplicity.
A collection failure or mismatch fails closed as `TEST_COLLECTION_ERROR`; the single intentional discovery exclusion is
`08_Tooling/reusable-capability-registry/tests/fixtures`.

Proven boundary: pytest **configuration**, NC07 **skipped test bodies**,
NC09 **failed/errored JUnit outcomes**, and NC08 **conftest collection narrowing**
(`collect_ignore`, `pytest_collection_modifyitems`, including one missing
parameterized case). The independent `--noconftest` reference compares per-test
multiplicity; legitimate conftest markers and fixtures remain supported.
Plugins loaded in both paths, edits to the checker/runner itself, and
intentionally focused test selections remain outside this boundary. This is
not independent CI trust certification.

A reference test matches only an executed testcase with the same full node id,
parameter id included (PR #4194 hosted campaign): another parameter case of the
same test function never stands in for a missing one. A test whose parameter
value is regenerated per process keeps a stable case identity with an explicit
`pytest.param(..., id=...)`; without one it reads as missing (fail closed). The
receipt's `substituted_param_count` counts missing cases whose test function ran
under other parameter ids.

### Source provenance (PR #4194)

`ci-local.sh` (local and `--hosted`) asks `validate-all.sh` to certify the clean
checkout's `HEAD` (`AGENT_OS_SOURCE_GUARD=1`; a plain `./scripts/validate-all.sh`
developer run is unchanged). `scripts/agent_os_ci_source_guard.py prepare` records
`HEAD`'s blob ids and the files already untracked (ignored included) before any check
runs, and every suite run, root lane and reference collection loads `HEAD`'s copy of
the guard plugin (`-p agent_os_ci_source_guard`). Inside each process the guard fails
the session when a repository module is compiled from bytes that are not its `HEAD`
blob (the hashed bytes are the compiled bytes; `__pycache__` bytecode is never used for
repository files, and code compiled from verified bytes is shared between the run's
processes through a runner-private cache keyed by the `HEAD` blob id), when a test reads
a file that was untracked before the run started (tool state such as `__pycache__`,
`.pytest_cache`, `*.egg-info` is exempt; files the run creates are runtime artifacts), or
when a collected test file is not tracked. Each testcase carries an `agent_os_source_tree`
JUnit property naming the `HEAD` tree, which the completeness check requires. The guard
never raises into the code it observes (a test may monkeypatch `os.path`). The final `source provenance` check fails on any
recorded violation, on an untracked test module or `conftest.py` present in a
discoverable place when validation ends, and on a moved `HEAD`. Not covered: processes
a test starts itself, `runpy`/`exec` of a file, transient changes to tracked non-Python
data, Ruff and the structural script, the installed environment outside the checkout,
and edits to the guard or runner themselves.

`08_Tooling/instructional-materials-coach` remains sequential because its
shared-working-tree sentinel is not proven safe for concurrent execution.

### JUnit subtest receipts (pytest 9 counter repair)

pytest 9 counts passing subtests in the suite `tests` total without
emitting one `<testcase>` per subtest, so a genuine aggregate report
can declare more tests than it has testcase elements (observed: root
`tests=11994` with 11,875 elements, surplus 119 passing subtests).
`scripts/agent_os_ci_evidence_health.validate_junit` still requires
declared tests to equal elements: an unexplained surplus stays
rejected there, exactly as before.

The surplus is certified only in the collector, by a source-bound
receipt corroborated against the provider-fetched producer log.
After each suite run, `validate-all.sh` calls
`scripts/agent_os_ci_junit_subtest_receipt.py`, which reads the
suite's captured terminal summary (an independent channel from the
JUnit file) and writes `CI_JUNIT_DIR/junit-subtest-receipt-<suite>.json`
with the terminal counts, the JUnit file's digest and recorded totals,
bound to the workflow run id, attempt and head SHA from the workflow
environment. The extractor also prints exactly one structured marker
line to stdout with the same counts and digest
(`AGENT_OS_JUNIT_SUBTEST_RECEIPT suite=<key> passed=... ...`), which
is replayed into the aggregate job's log, where the provider captures
it. The collector independently fetches that job's log from the
provider (Actions API, `actions: read`, already granted to the
collector workflow) and requires exactly one well-formed marker for
the suite whose counts and digest equal the receipt's claims. The
collector accepts a surplus only when the receipt verifies: same
source run/attempt/head as the provider data, matching JUnit digest,
recorded totals equal to the parsed totals, zero failures/errors
anywhere, declared tests equal to passed + skipped + xfailed + failed
+ errors + passing subtests, suite skipped equal to terminal skipped +
xfailed, and passed/skipped element counts matching the terminal
counts — **and** the provider log corroborates it. A receipt without
its marker in the provider log, a duplicate or malformed marker, or
any marker/receipt mismatch leaves the surplus rejected. A
self-consistent receipt alone never certifies a surplus: the earlier
design point that it could is superseded. The certified evidence is
the element identities plus the verified subtest count; `counts` keeps
`tests`, `testcase_elements` and `subtests_passed` distinct and never
claims `tests` identities.

What corroboration does and does not prove: the marker must appear in
the provider's own capture of the bound aggregate job's log, so a
receipt forged or reused after the run cannot pass. It does not prove
the subtest count was observed by pytest — provider logs contain
producer output, and a party controlling the producer job can print a
marker with any counts. The XML equations still pin passed (via
passed_elements) and the surplus (via tests − elements), so a forged
marker cannot certify any surplus other than the one the XML itself
already implies. The job→artifact join remains BY_NAME
(`NOT_IMPLEMENTED_EXACT`): the log is the same-named aggregate job's
log, not a provider-proven join. No cryptographic proof is claimed.

Limits, all fail-closed: only the all-passing-subtest shape is
supported -- a skipped, xfailed or failed subtest marks its parent
element and breaks the element equation, so it stays rejected, as do
teardown errors and multi-outcome elements. A non-strict xfail
(`xpassed`) top-level test is also rejected: the extractor parses it
but the verifier's total equation omits it, and xpassed elements are
indistinguishable from passed elements in JUnit, so a suite mixing
xpassed with passing subtests stays rejected (fail-closed). Including
`xpassed` in the equation is a future owner decision, not part of
this repair. A receipt is written only
when the summary explicitly shows a `subtests passed` segment (which
needs `-v`, supplied by the root `pytest.ini`); absence is never read
as zero subtests, and focused runs use `-q` so they cannot emit a
receipt. A missing, expired, or unfetchable aggregate job log, or a
log archive that exceeds the size cap, leaves every surplus
uncorroborated and rejected. An unparseable log archive is reported
as `ambiguous` in the receipt's `subtest_log_corroboration`: the
label covers both conflicting markers and archives that cannot be
parsed at all, and means "the log cannot settle the question", not
"markers conflicted" (QA note N2). Either way the surplus stays
rejected. The receipt member's filename carries no trust: the
collector verifies the entry's content, binding, digest, and marker,
not the name it was filed under (QA note N3). Marker lines are matched only at the
start of a log line (after a GitHub timestamp prefix); a tag
appearing mid-line, as in a JSON-embedded nested run, is ignored,
and a malformed or duplicate marker is conflicting evidence that
rejects the suite. `BY_NAME_DESIGN` /
`NOT_IMPLEMENTED_EXACT` job binding is unchanged. Tests:
`tests/test_agent_os_ci_junit_subtest_receipt.py`
(genuine pytest 9.2.0 fixtures, marker/log-corroboration tests,
negative controls, full collector path with fixture provider metadata
and fixture logs).

## agent_os_frontend_checks.py

Profile-independent frontend lane run by the `frontend` job of the Agent OS Validation Gate. With Node 22 on `PATH` and `origin/main` fetched, from the repository root:

```bash
EXPECTED_HEAD_SHA="$(git rev-parse HEAD)" python scripts/agent_os_frontend_checks.py
```

It diffs `HEAD` against the merge-base with `origin/main`, runs every registered Node project (`PROJECTS`) that has changed files, and exits `0` when each applicable project passed or none applies, `1` on a failed command, an unregistered `package.json` project or JS/TS source file, or a head mismatch. It writes `tested_sha` to `GITHUB_OUTPUT`, plus check-run annotations and a step summary. Deleted paths select a project (its tests must still pass) but never count as an unknown project, so a project can be removed together with its `PROJECTS` entry. `agent_os_aggregate_gate.py` requires its success for the same SHA the authoritative status is minted for. To bring a new Node project under CI, add it to `PROJECTS`; list in its `also_triggered_by` any repo path outside the project that its tests read (a drift test scans for `../` reads and fails when one is undeclared).

Tests: `python -m pytest tests/test_agent_os_frontend_checks.py tests/test_agent_os_aggregate_gate.py`.

## agent_os_github_git_objects

Bounded local Git Database adapter for Issue #920. It reads exact commit/tree/blob identities, plans a deterministic operation fingerprint, requires explicit matching confirmation, validates an unattached commit before ref movement, and updates only a non-protected branch with `force=false`. Tests use injected fakes; live execution requires separate authorization. See `scripts/agent_os_github_git_objects/README.md`.

## protected_branch_push_guard.py

Local advisory guard against pushes to protected branches, installed as a
`pre-push` hook. Policy lives in
`01_Shared_Standards/github/protected-branch-governance.md`.

## agent-os-execution-interface-preflight.py

Pre-tool governed-route preflight for #1237, wired from `.claude/settings.json` as Claude Code `UserPromptSubmit` and `PreToolUse` hooks so a governed Agent OS request resolves the existing handoff-discovery/resume path before generic GitHub publish tooling checks local `git`/`gh`. It consumes the existing #1237 locator and introduces no second router, locator, descriptor store, transport, Scheduler, lease, or execution authority.

```bash
scripts/agent-os-execution-interface-preflight.py \
  --repository Blummer92/agent-os --issue 1259 --store-root <path>
```

Contract, outcomes, configuration, boundary, and rollback are documented in
`scripts/agent-os-execution-interface-preflight.md`. Tests:
`tests/agent_os_execution_interface/`.

## agent_os_execution_interface/post_selection_continuation.py

Pure post-selection half of the same #1237 seam. When an already-selected tool/action turns out to be insufficient, it classifies the attempt into #1237's six fixed states and returns the obligations the caller must discharge, so a capable approved alternative is consumed on the same issue/branch/PR/checkpoint/lease lineage instead of being reported as a handoff. It consumes the existing #1039 `ExecutionSurfaceAvailabilityOutcome`, delegates repeated transitions to #1200 and cross-surface evidence to #1201, refuses #1209/#1235/#1251 lifecycles outright, and adds no router, retry engine, Scheduler, registry, or authority. See `scripts/agent-os-post-selection-continuation.md`; tests: `tests/agent_os_execution_interface/test_post_selection_continuation.py`.

## agent_os_execution_interface/pre_pr_runtime_compatibility.py

Pure pre-dispatch projection for #1278. It joins existing #1197
`RequiredEnvironmentSpec`/`DependencyReadinessEvidence` into existing #918
`ExecutorCapability` routing inputs so a declared pre-PR developer loop is never
routed to a surface that only edits code or reads/writes GitHub. It adds no
route, runner, Scheduler, registry, dependency framework, or authority. See
`scripts/agent-os-prepr-runtime-compatibility.md`; tests:
`tests/agent_os_execution_interface/test_pre_pr_runtime_compatibility.py`.

### Pytest compatibility skip baseline (NC07)

The root skip policy includes the JUnit subtest-counter compatibility probe,
which skips when pytest reports one testcase rather than pytest 9 subtest totals,
and the version-gated configuration controls in
`test_configuration_narrowing_cannot_pass`. Those controls require pytest 8.1
for `.pytest.ini`, or pytest 9 for `pytest.toml` and `[tool.pytest]`.
The supported pytest 7+ floor is unchanged. These are compatibility exemptions,
not evidence that a skipped body executed. As with the existing policy, parameter
labels are reduced to base identities; the latter exemption therefore covers all
parameters of that one test function. Review future skips of its other variants.
Unlisted mandatory bodies, malformed policy files and stale entries remain vetoed.
