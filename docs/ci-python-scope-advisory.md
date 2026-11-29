# Local Ruff/mypy expanded advisory baseline

This adds no required check and does not change the existing Python-quality pilot or root Ruff invocation. It consumes the shared Git-tree source inventory from `scripts/agent_os_ci_source_inventory.py`. Stage the intended checkout's tracked files and relevant Ruff configurations, then verify each Git blob before launching either tool. No working source or scanner settings are rewritten.

```sh
sha=$(git rev-parse HEAD)
python -m scripts.agent_os_ci_python_scope --root . --head "$sha" --tool ruff \
  --scope all --profile correctness --out /tmp/agent-os-ruff-correctness
python -m scripts.agent_os_ci_python_scope --root . --head "$sha" --tool mypy \
  --scope production --out /tmp/agent-os-mypy-production
```

Use empty output directories and pinned versions: Ruff 0.17.6 and mypy 2.4.1. Optional `--executable` points only to an already-approved scanner, not a dependency installation. Ruff compares `--show-files` with the exact tracked roster before accepting structured diagnostics. It keeps each source's existing Ruff config hierarchy and extends selectors only in separately requested profiles. It never autofixes. `security-review` is a report-only signal requiring review, not a security verdict.

The existing strict Visual Asset Intake pilot stays unchanged. The expanded mypy diagnostic uses strict, no-cache per-package runs, local first-party import roots, the supported Python floor from pinned packaging metadata where present, and the current interpreter for import discovery. There is no global missing-import suppression or plugin configuration execution. Exact requested source receipts and completion summaries must agree; if every reported error is a missing or untyped import, the unit is explicitly incomplete even when target analysis completed. Mixed errors remain findings with the dependency limitation noted. A pinned healthy environment is still needed for an authoritative type baseline.

Each receipt records exact head/tree, input blobs, separate outcomes, runtime, and redacted diagnostic locations in the output directory. An over-budget, mismatched, missing, unqualified, or unparseable scanner result is not a clean scan. Local results neither certify hosted execution nor confer merge, suppression, or remediation authority. Review the results before cutover: import-sort rules overlap any future isort policy, Black owns line formatting, and noisy test findings should stay separate from production policy decisions.


## Exit and grouping contract

- Exit **0**: a locally completed clean scan or advisory findings; findings do not block.
- Exit **1**: scanner error, incomplete evidence, or output refusal. A pre-existing
  receipt is never overwritten. If a writable empty output directory is available,
  the refusal is recorded in `receipt.json`; otherwise it is reported on stderr.
- Exit **2**: invalid CLI arguments, handled by argparse before scanning.

Mypy targets are grouped into `08_Tooling/<package>` units, separate root `src`
and `scripts` units, and other units keyed by the shared inventory component
(including `(root)`). The units and paths are ordered. Findings can overlap
across units and are not deduplicated. The configured `requires-python` lower
bound supplies the major/minor target and accepts an optional patch and a common
upper bound; an unsupported or contradictory constraint is a refusal. The current
interpreter provides third-party import resolution, not hosted environment attestation.

Only regular committed source/config inputs are staged, at up to 8 MB each and
64 MB total. Ruff path settings are validated against the private staged tree;
a contained, committed relative `extend` is allowed, cycles are not. Scanners
run with a bounded in-memory output stream and are terminated on overflow or
timeout. Reports redact the temporary stage and tool environment after parsing.
All results are advisory only; no job or required check changes.
