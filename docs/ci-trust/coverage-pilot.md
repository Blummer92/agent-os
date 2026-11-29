# Branch coverage pilot: local replay

Run from a clean checkout with the same validation dependencies as Actions:

```bash
bash scripts/ci-local.sh
```

Use this wrapper to reproduce the pilot locally; `validate-all.sh` alone is
the underlying suite runner, not the coverage gate. The wrapper ignores
inherited JUnit and coverage output paths, prints its private output locations
and retains evidence. Local receipts are explicitly labeled `origin: local`;
their numeric run identifier is not a GitHub Actions run.

Actions calls the same wrapper with `--hosted`; it keeps the existing terminal
publisher. Both paths execute the aggregate once, require exact source paths
and valid reports, and retain the original validation failure. Only pilot
manifests contain the extra command and hash fields. Changing coverage scope
uses `scripts/ci-coverage-suites.tsv`. The coverage checker reads the runner’s
JUnit manifest and compares each report with its recorded SHA-256. A missing
or invalid manifest or a changed report fails the coverage check. The coverage
receipt records the manifest digest so a reviewer can match it across the
JUnit and coverage archives for the same run and attempt. The 80% floor is on the combined line
and branch opportunities, not a repo-wide coverage claim.

The checkout cleanliness checks and post-suite fingerprints detect workspace
drift and changes after the capture point. They are not a security sandbox:
pytest and coverage instrumentation run as the same operating-system user.
Do not treat these receipts as trustworthy attestations against hostile test
code. An independently protected evidence producer is needed for that claim.

Treat the floor as a pilot until real pytest-cov artifacts and hosted healthy,
below-floor, and missing-report controls have been reviewed.

## Receipt interpretation

The validator requires the supplied HEAD to equal the actual Git checkout HEAD
(and the `--root` directory, defaulting to the current working directory, to be
the Git top level). An invalid scope is a distinct primary diagnostic, before
origin, run binding, test-run outcome, and report/manifest checks. The receipt
preserves an earlier coverage failure even if that report also changed after
the runner recorded its hash.

`CI_COVERAGE_ORIGIN` accepts `local` or `hosted`; an unset or empty value keeps
the legacy hosted label. Other values refuse validation and are not normalized
into hosted. The origin label alone is not hosted evidence. The scope TSV's
display field (`term` or `term-missing`) tells the runner how to display pytest
coverage, not which paths are covered, whether the test ran, or which floor
applies.

Evidence input files must be regular final path components within their byte
caps; symlinks and special files are refused. Source-root absence, a symlinked
source path, and a source directory with no Python files have distinct failure
reasons. File summaries must exactly reconcile to report totals. Coverage
metadata must declare branch instrumentation and a numeric three-component
tool version; `--expected-tool-version X.Y.Z` optionally compares the
self-reported version exactly. That option does not identify the executable.

Each required suite independently uses its combined covered
statements plus covered branches divided by all statement and branch
opportunities; a required suite must actually report nonzero branch
opportunities. Advisory inventory measurement may accept a branch-instrumented
report with no available branch opportunities. The lowest-opportunity-weighted
per-file ratio is reported with its numerator, denominator, and path, but it
does not create a per-file or separate branch minimum. Files with zero total
opportunities do not participate in that minimum. A valid report with one
uncovered file can meet the existing per-suite floor.

`report_digest_match` is true or false only when the validator can compare a
valid measured report's bytes with an accepted manifest's recorded digest.
It is null when that comparison was unavailable, never a successful match.
The literal `missing` is a producer absence marker, not a usable digest: an
absent report is still a failure, and a report that appears after the runner
recorded absence is a digest mismatch. An invalid report has no qualifying
report digest even if raw bytes were present.

## Advisory inventory export

```bash
python scripts/agent_os_ci_branch_coverage_inventory.py --root . --head "$(git rev-parse HEAD)"
python scripts/agent_os_ci_branch_coverage_inventory.py --root . --head "$(git rev-parse HEAD)" \
  --suite workflow-scheduler --report /path/to/report.json
```

The inventory refuses unknown layouts rather than guessing a
suite runner: a novel top-level directory outside `src/`, `scripts/`, and
`08_Tooling/` is reported as unclassified until it has an explicitly reviewed
runner path contract. Non-Python files are outside this inventory. Tests,
fixtures, other inventory exclusions, and unsupported Python suffixes
are listed as exclusions, not measured. Counts describe source classification,
not executed tests; a Python source that needs review can be both excluded and
unclassified. Suites and report-relative paths come from the same
committed inventory; duplicate paths or inconsistent suite roles refuse the
export.

The known package directory in each required suite retains its existing
required-scope flag. An exact sibling `src/<package>.py` module is associated
with the same policy in a separate advisory unit; it is **not** then counted
as part of the live required gate, which still measures the package directory.
Advisory `--suite` report checking only measures; it does not enforce an 80%
threshold even for a required-scoped unit. The returned runner and scope file
digests identify the local validation code/configuration used to interpret the
inventory, not the process that produced a supplied coverage report.

An unclassified inventory is printed with exit 1 by default. For inventory
display only, `--allow-unclassified` permits exit 0 with the unclassified list
still present. Missing, invalid, or low-quality evidence cannot use that flag
to qualify a report. Use `--suite` and `--report` together; usage errors such as
a missing flag pair produce argparse diagnostics (exit 2). Invalid inventory,
a misspelled/unknown suite, wrong HEAD, or other input refusals produce
`coverage inventory/refusal` diagnostics (exit 2). A report parsed as a
coverage failure is returned as JSON (exit 1), not a usage error.
