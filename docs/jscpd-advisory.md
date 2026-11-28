# jscpd advisory duplicate-code scan (#3688)

jscpd identifies textual clone candidates, not equivalent behavior or safe deletions. No result grants change, issue, or merge authority.

Run from the project root with Node.js/npm:

```bash
python -m scripts.jscpd_advisory --profile production --output tmp/jscpd-production
python -m scripts.jscpd_advisory --profile test --output tmp/jscpd-test
python -m scripts.jscpd_advisory --profile configuration --output tmp/jscpd-configuration
```

- **Production** compares all supported maintained first-party implementation files across packages in one scan.
- **Test** analyzes maintainable test and fixture code independently. Repeated setup may be intentional.
- **Configuration** scans maintained YAML separately. Repeated boilerplate is not proof of useful reuse. Dockerfile and unqualified configuration formats stay out of the production score.
- **Pilot** is the CLI default. It retains the two current workflow roots, Markdown within them, and 8 lines/60 tokens. It explicitly reports omissions and sets input ceilings; it does not inherit the old 1,000-line cap.

The shared Git inventory classifies committed source; `scripts/jscpd-advisory-profiles.json` owns jscpd format/sensitivity policy. Use separate destinations by profile and sensitivity. Use `--sensitivity balanced` (5/40) or `--sensitivity sensitive` (3/25) for comparisons, not as new defaults. Plain v4 textual matching is not renamed-variable or semantic matching.

Git supplies exact committed blobs, not dirty/untracked files. Decoder staging binds each original path to a safe filename without executing source or using candidate scanner config. The runner requests and verifies `jscpd@4.0.5`; an already installed trusted binary may be supplied via `--executable`. Verify package integrity and installation provenance separately. The scan is complete only if each staged physical file occurs in native token-map statistics and expected counts, source spans, output size and SHA agree. Short inputs below a native file threshold are labeled separately. Child max RSS includes Git/npm; scanner wall excludes the version probe.

Top-level JSON preserves the advisory v1 shape. Missing or incomplete analysis is `scanner-error`, not zero findings. It can fail the **advisory** evidence guard but never required aggregate validation. Full normalized findings live in `raw/jscpd-report.json`, with digest in the summary; `raw/source-inventory.json` records every tracked path and exclusion. The first 100 pairs for display are ranked by cross-component location, linked spans and size; exact-span group counts are not semantic classes. Per-component percentages union touched physical line spans, a distinct measure from native aggregate duplicated lines. Raw fragments are not exported. Reports over cap are incomplete, not truncated passes.

To compare a prior same-profile report, supply all of `--baseline`, `--baseline-sha` and `--baseline-digest` from an independently qualified run. Comparison uses endpoint paths and span content. Line shifts within the same file need not make a new pair, but renames or body changes may. Missing, stale, incompatible and malformed baselines cannot establish zero new findings.

Review callers, side effects, provenance, contracts and tests under #1729 Wire-or-Retire and the #2502 retirement gate. The current workflow remains unchanged. Workflow activation, schedule and required-status changes need separate authorization.

A malformed clone row, for example a reversed start/end span from one historical 4.0.5 artifact, makes the run incomplete. Validated rows may be retained in a clearly labeled `raw/quarantined-report.json` with rejected native row indices. That file is not the full report and is not eligible as a baseline.
