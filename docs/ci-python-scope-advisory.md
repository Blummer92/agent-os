# Local Ruff/mypy expanded advisory baseline

This adds no required check and does not change the existing Python-quality pilot or root Ruff invocation. It consumes the shared Git-tree source inventory from `scripts/agent_os_ci_source_inventory.py`. Stage the intended checkout's tracked files and relevant Ruff configurations, then verify each Git blob before launching either tool. No working source or scanner settings are rewritten.

```sh
sha=$(git rev-parse HEAD)
python -m scripts.agent_os_ci_python_scope --root . --head "$sha" --tool ruff \
  --scope all --profile correctness --out /tmp/agent-os-ruff-correctness
python -m scripts.agent_os_ci_python_scope --root . --head "$sha" --tool mypy \
  --scope production --out /tmp/agent-os-mypy-production
```

Use fresh output directories and pinned versions: Ruff 0.17.6 and mypy 2.4.1. Optional `--executable` points only to an already-approved scanner, not a dependency installation. Ruff compares `--show-files` with the exact tracked roster before accepting structured diagnostics. It keeps each source's existing Ruff config hierarchy and extends selectors only in separately requested profiles. It never autofixes. `security-review` is a report-only signal requiring review, not a security verdict.

The existing strict Visual Asset Intake pilot stays unchanged. The expanded mypy diagnostic uses strict, no-cache per-package runs, local first-party import roots, the supported Python floor from pinned packaging metadata where present, and the current interpreter for import discovery. There is no global missing-import suppression or plugin configuration execution. Exact requested source receipts and completion summaries must agree; missing or untyped imports remain an explicit incomplete-dependency outcome even when target analysis completed. A pinned healthy environment is still needed for an authoritative type baseline.

Each receipt records exact head/tree, input blobs, separate outcomes, runtime, and raw diagnostic locations in the output directory. An over-budget, mismatched, missing, unqualified, or unparseable scanner result is not a clean scan. Local results neither certify hosted execution nor confer merge, suppression, or remediation authority. Review the results before cutover: import-sort rules overlap any future isort policy, Black owns line formatting, and noisy test findings should stay separate from production policy decisions.
