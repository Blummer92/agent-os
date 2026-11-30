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

A malformed clone row, for example a reversed start/end span from one historical 4.0.5 artifact, makes the run incomplete. Validated rows may be retained in a clearly labeled `raw/quarantined-report.json` with rejected native row indices. For the first 100 rejected rows, the quarantine also records any bounded claimed coordinates and their committed file identities and physical line counts when the endpoints bind to staged files. It never exports native paths or source fragments. These claimed coordinates are diagnostics, not accepted clone evidence. The quarantine is not the full report and is not eligible as a baseline.


### Advisory guard execution and receipt requirements

Run the guard in both advisory jobs with `if: always()`, after evidence generation and upload. Otherwise a failed earlier step skips the guard before it can report `artifact-missing`. This does not make the guard a dependency of authoritative aggregate validation.

An `ok` report needs its producer's positive completeness marker and a supported profile. A zero-findings report additionally needs nonempty scan evidence (jscpd `scanned_files`, Pyan3 `parsed_files`). Legacy successful reports without completeness are intentionally rejected. Before rollout, make the ordinary pilot producers emit this actual evidence; do not synthesize it in the guard. A truncated preview is exactly 100 summaries and a larger count within the guard cap. No classification grants authority or authorizes code removal.

For 4.0.5, the JSON reporter's clone `lines` is the **first** fragment's
inclusive physical span, not a second-fragment length promise. Both
endpoints must bind and fall inside their own committed file. For unequal
spans the runner accepts only bounded Python slices with the same number of
nonblank lines and matching token sequences in full source context. It ignores
blank-line NL tokens, not comments, indentation, or literal contents. It
refuses slices cutting through a token or exceeding 64 KiB per fragment or
8 MiB total source-byte verification budget per report. Other unequal spans
remain quarantined. This does not certify semantic equivalence or repair
invalid coordinates. Clone span hashes are derived only from staged bytes
that match their committed blob.

Coverage is by exact file/format map presence. v4 numeric extents use
last-minus-first, so a legitimate singleton or single-line map can have zero
extent. Negative, missing, duplicate, or inconsistent coverage is still
refused; zero-extent maps do not substantiate clone claims. This distinction
does not change the policy for incomplete scans.

### Verified token-only matches (Python, mild)

An unequal in-range row that cannot be verified under the line-span rule may
be recorded separately as a token-only match. Both complete reported excerpts
must agree when tokenized in their original source context, excluding only
non-significant newlines. Significant indentation, logical newlines, comments,
and token values must still agree. A match must meet the configured token floor
without counting comments or layout markers. The existing proof budgets apply.

The raw report records these rows under `verified_token_matches`, with the
original ranges, source and span digests, and a token-sequence digest. They
are not added to `duplicates`, the line-candidate count, or line-pair baseline
comparisons. Reversed, out-of-file, unbound, or unproven claims still fail
the advisory evidence check and are retained in quarantine. Strict mode
does not use this token-only path.
