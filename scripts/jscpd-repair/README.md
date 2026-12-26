# jscpd coordinate repair candidate

The existing advisory, scanner pin, and evidence guard are unchanged.
Required CI only checks this regression file's JavaScript syntax; it does not
download, build, or run the candidate scanner.

The repair preserves independent source verification. It fixes the token
window endpoint, extends a clone only across contiguous frames from the same
source, flushes the final valid window, and reports a terminal newline on its
occupied physical line instead of the following exclusive cursor line. The
candidate uses strict mode so different physical layouts do not become
whole-line clones just because non-whitespace tokens look alike.

## Evidence

[Failing hosted job](https://github.com/Blummer92/agent-os/actions/runs/46727637626/job/142929924885)
and [artifact](https://github.com/Blummer92/agent-os/actions/runs/46727637626/artifacts/15532325451),
at Agent OS head `0d2c14a65d76016f07f359c357384281a380eaf7`. The archive checksum
was verified. All 167 eligible files were restored and matched their exact Git
blob IDs and byte lengths. Source-derived v4 replay plus Agent OS's existing
normalizer produced:

| Arm | Files | Native-shaped records | Accepted | Rejected |
| --- | ---: | ---: | ---: | ---: |
| Current endpoints, mild | 167 | 56 | 39 | 17 |
| Window and continuity repair, mild | 167 | 55 | 46 | 9 |
| Window and continuity repair, strict | 167 | 108 | 107 | 1 |
| All repairs, strict | 167 | 106 | 106 | 0 |

The numbers are from a source-derived replay, not the installed jscpd CLI.
Strict and mild counts are not comparable trends, and the 106 accepted
findings are not deletion recommendations.

## Native qualification

On an approved disposable runner with Git, Node and Python, run
`JSCPD_QUALIFY_DISPOSABLE=1 bash scripts/jscpd-repair/qualify.sh CHECKOUT EXACT_HEAD NEW_OUTPUT_DIR`.
The script fetches the pinned upstream v4 source, applies the repair, builds
with the frozen dependency lock, and uses Agent OS's existing scanner runner
and unchanged evidence guard. It runs all 19 range regressions, then checks a verified clone across two
identical files, a span past EOF refused by the unchanged normalizer, and
a strict-mode negative whose same expressions use different line layouts.
Both files must be covered in each run; a green empty scan does not pass.
The output path is resolved before enforcing that it is outside the
checkout, including when an ancestor is a symlink. Keep the output even
if the guard rejects it.

Run on the failing exact head, then on current main. Require full scan
coverage, zero invalid records, at least one verified positive clone, and
negative controls for broken coordinates and different layouts before
proposing a scanner pin or workflow change. Report strict mode as its own
baseline. No production cutover is included here.

## Duplicate-code gate (#4484)

`duplicate_gate.sh CHECKOUT EXACT_HEAD BASE_COMMIT NEW_OUTPUT_DIR` builds the same
scanner once (`scanner_build.sh`) and runs `scripts/jscpd_duplicate_gate.py`. The
`duplicate-code` job of the validation workflow calls it, and `aggregate-gate`
requires that job's exact success on pull requests and dispatches.

- Compared: every `production` source at the exact head and at its merge base,
  5 lines/40 tokens, strict mode, one policy for both sides.
- Exit 0: qualified, no new pair. Exit 1: verified new production duplication.
  Exit 2: evidence missing, incomplete or incompatible; never a pass.
- Existing duplicates do not fail. Moving, renaming or re-cutting them does not
  either, as long as the base already held both texts as many times as the head.
- The same edit made in both copies of an old clone counts as new duplication:
  extract the shared code instead. There is no allowlist.
- Like every check here, the job runs the pull request's own scripts, so an edited
  script could also remove its own warning. The trusted publisher, which runs from
  `main`, reports an edit to them as pending human review. That status is advisory
  unless the ruleset requires it.
- Not compared: files the source inventory does not class as production, such as
  code under `docs/`, `reports/`, `build/` or `templates/`, files named `test_*.py`
  and executables without an extension. Review new code in those places by hand.
- A verdict belongs to one head and its merge base. After another pull request
  merges, only a new run compares against the new `main`.
- A dispatch for a head that is already on `main` compares only its last commit.
- Uncommenting an old copy is not reported: the text was already there twice.
- The 3-line/25-token comparison is stored next to the verdict for reviewers only.
- The engine tokenizes the `{...}` expressions of a TSX/JSX file a second time,
  without the markup between them. A row from that extra map counts as a clone only
  when the code inside both spans is the same. Otherwise it is listed under
  `embedded_expression_matches` and does not affect the verdict; the whole file is
  still compared as TSX/JSX.
- Strict mode compares exact token streams, so a copy that is reformatted or has
  renamed identifiers is not detected.

Patch base: [upstream source commit](https://github.com/kucherenko/jscpd/tree/e8381ad59d3b0b8d8699b3c3e63df8f5ba56161e).
Upstream MIT license is included alongside the patch.
