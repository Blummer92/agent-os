# Shared committed-source inventory and Black baseline

The inventory is a read-only description of one immutable Git revision. It does not run analyzers, import target modules, modify a worktree, publish a status, or confer deletion authority. Its intended workflow coverage records what the currently configured selection can reach, not when an actual analyzer ran.

```sh
python -m scripts.agent_os_ci_source_inventory --revision HEAD --output /tmp/agent-os-inventory.json
python -m scripts.agent_os_ci_black_baseline --head "$(git rev-parse HEAD)" --config-mode repo --output /tmp/black-default.json
python -m scripts.agent_os_ci_black_baseline --head "$(git rev-parse HEAD)" --config-mode package --output /tmp/black-packages.json
```

All analyzer pilots remain unchanged. In particular, the existing five-source Visual Asset Intake Black check in `scripts/ci-local.sh` remains part of aggregate validation. Broad Black findings are advisory; the baseline command returns 2 for unavailable/incomplete evidence, 0 for a verified scan (either clean or findings). A clean baseline is never a receipt for the old required check.

## Eligibility

One Git tree traversal inventories every path by blob identity, size when the object is locally materialized, ownership component, language, scope profile, reason, intended current analyzer selection, workflow, effect, and consumer. Repo path provenance excludes worktree-only additions until committed; new committed Python/JS/etc directories automatically participate. The inventory retains excluded, non-source, and review-only entries rather than silently dropping them.

- **Production:** maintained implementation, CLI/CI scripts and tooling, frontend source and maintained Apps Script. Apps Script has JavaScript syntax; the .gs suffix and exact path are preserved. Extensionless shell identifies explicit first-party entrypoints and service wrapper paths; unknown executables are marked review-only rather than guessed.
- **Test:** maintained test implementation, mocks, fixture-builder code and e2e support. Static input (e.g. the capture HTML page), synthetic validation repository fixtures, and raw data are not included. Keep this separate from production in headline totals.
- **Configuration:** maintained CI YAML, composite Actions, root Cloud Build files, validation profiles, reviewed configuration registry, devcontainer/validation Dockerfiles. Formatting or clone usefulness is scanner-specific, not inferred by inclusion. Repeated YAML keys are not inherently cleanup candidates.
- **Excluded/non-source:** vendored/dependency/output/snapshot/lock data, templates, examples, docs and archive/staging, package metadata and unknown formats. Inspect reason per path. Unsupported scanner formats must additionally be recorded by consumers.

## Black baseline

Uses `black==26.10.0` and read-only `--check --no-cache --workers 1`, not `--diff` or formatting. At most four bounded batches run concurrently (`--batch-workers 1` uses one lane); the total run deadline remains 240 seconds. Common config is the existing `scripts/ci-python-quality.toml`. Package mode uses the nearest applicable committed `pyproject.toml` with a nonempty Black table, otherwise the repo default. A bounded batch must account for every file. Missing tool/config, stale head, changed/missing/noncanonical source, malformed totals, partial output, oversized output or timeouts are explicitly errors. Input bytes are verified against the Git blob before copying to a temporary scan stage; no tracked source is reformatted. Outputs include exact head, tree, expected/observed version, config blob and files per group, checked count, elapsed time, and would-reformat paths only.

Continue the existing pilot and qualify the broad baseline outside the PR critical path. Prefer scheduled or manual advisory with pinned dependencies on a clean trusted runner. Avoid introducing autoformat work, full-repo `--diff` logs, or a required check without separate authorization; compare timing and formatting debt, then consider changed-file advisory feedback on high-value scoped packages. Maintain feed authority separately from scan status.
