# CKR4 calibration 10: stronger free model, genuine bounded coding loop

**Phase:** DEVELOPMENT CALIBRATION, not a CKR6 outcome demonstration.
**Owner issue:** #4520. **Study branch:** experiment/ckr4-10-qwen35-agent-calibration-20261229.
**Research question:** Can a locally served open-weight model perform a nontrivial fraction
of source repairs when it can inspect code, see *visible* tests, edit, and retry?
If so, is the apparent effect of public lesson-like advice distinguishable from
an irrelevant-text placebo on these development tasks?

## Model selection (verified public sources, December 2026)

- Standard public GitHub-hosted Linux: 4 CPUs, 16 GiB RAM, 14 GiB storage.
  Free standard hosted execution for public repositories.
  https://docs.github.com/en/actions/reference/runners/github-hosted-runners
- Primary: **qwen3.5:9b** via Ollama: 6.6–7.6 GB downloaded weights, supports
  reasoning and structured interactions. Fit is plausible with more RAM/disk
  headroom than larger models; CPU speed and code-repair accuracy are unknown
  until measured.
  https://ollama.com/library/qwen3.5/tags
- Conditional next model: **gpt-oss:20b**, OpenAI's Apache-2.0 open-weight
  reasoning model with strong tool-use benchmarks; OpenAI specifies about
  16 GB system memory just to run it. Its ~13 GB weights plus KV cache and
  operating-system overhead make the same free 16 GB RAM / 14 GB disk runner
  borderline. Do **not** silently change models between treatment arms.
  https://developers.openai.com/cookbook/articles/gpt-oss/run-locally-ollama
  https://openai.com/index/gpt-oss-model-card/
- Agent design follows mini-SWE-agent's evidence that terminal feedback and
  iterative commands matter. Instead of exposing an arbitrary shell in this
  public CI trial, a purpose-built tool boundary restricts the agent to
  inspect(source/sanitized visible tests), test(excluding target holdout),
  exact-edit(source only), and finish. That is a narrower, not fully
  equivalent, real coding-agent interface.
  https://github.com/SWE-agent/mini-swe-agent
- Ollama supports top-level chat \`think=false\` and JSON output. Explicit
  non-thinking is an intentionally bounded CPU inference profile, compensated
  by independent tool feedback across several steps. Future reasoning-effort
  comparisons require separate pilot strata.
  https://docs.ollama.com/capabilities/thinking

## Pre-registered calibration controls

- Select immutable task indices **[0,4,7,17,25,62,64,67,78,87]** from the
  canonical exact-head 100-task source-regression qualification. Requires 10
  different Python source modules, 5 memory + 5 execution service, >=4 distinct
  mutation families. The other 90 distinct cases are excluded from calibration
  and must not be inspected for experiment tuning.
- Three **independent fresh worktrees from the same source SHA and mutant**:
  (A) no auxiliary guidance; (B) irrelevant unrelated text placebo;
  (C) pre-selected public LL-37 or LL-38 supporting-case guidance when
  thematically relevant, otherwise explicit abstention. Latin-square rotation
  of arm order by frozen task index.
- **Important:** Relevant hints are pre-registered thematic labels, **NOT**
  source-authenticated CKR2 autonomous selection or privately delivered CKR6
  guidance. No confidential Notion text enters the public GitHub model job.
  Results cannot establish actual CKR6 lesson efficacy.
- Same exact model tag/digest, temperature 0, seed 20261229, 8 tool steps,
  3 source edits, 3 visible-test attempts, 8192 context, and 1100 maximum
  model output tokens per call for every arm. A 30-minute per-arm wall cap and
  180-minute per-task job limit stop runaway local CPU inference. Exhaustion,
  timeouts, malformed model actions and refusals are measured, not removed.
- Model can inspect current source and sanitized test excerpts, run original
  **visible** tests excluding the target failure, and revise. Only the final
  independently graded job may run the withheld target and complete test
  module; model output is not grading evidence.
- Protected model API credentials, Notion credentials, GitHub write tokens,
  provider calls, production/host mutation, automatic merging, and private
  lesson delivery are not in scope. The connected GitHub Actions runner is
  not proven to be a hardened no-network or production security sandbox.

## Outcomes and stop decision

Primary **calibration** metrics: no-guidance repair success, independent
regression correctness across the three arms, grader validity, rate of valid
model/tool actions, visible test use, wall time, and input/output token counts.

Compute **descriptive** within-task differences in success vs control for both
relevant and irrelevant guidance, with paired bootstrap intervals. For relevant
guidance, separately report eligible tasks; abstentions are retained in the
intention-to-treat report. 10 tasks are not powered for convincing CKR6
effectiveness claims, and only one model / project is tested.

Operational adequacy gate: for the no-guidance arm, 2–8 of 10 successful
repairs (avoid floor/ceiling), <=3 invalid/timeout grader outcomes across all
30 arms, nonzero input tokens for each arm and >=1 visible test run per arm.
A failed adequacy gate requires a **redesign**, not a lesson efficacy verdict.
No 100-task confirmation is approved merely because this gate passes.

## Future pre-registered confirmatory design (separate approval)

1. Freeze the untouched 90 tasks plus additional independently sourced
   real-world issues (not just synthetic mutation tests); include negative
   controls and leakage checks.
2. Qualify CKR2 autonomous task-specific retrieval or honest abstention.
   Authenticate source revision/digest and delivery to the receiving model
   through the protected CKR6 host. Keep secrets out of agent workspaces.
3. Record retrieval overhead, model/effort/tool budgets, first coding action,
   run receipts, independent grader provenance and negative effects.
4. Analyze repair correctness, token/time/retry cost, harmful guidance and
   matched effects by lesson family. Cluster uncertainty by code module or
   underlying bug family; 100 correlated mutations are not 100 independent
   field incidents.
5. Do not publish as CKR6 effectiveness until a nontrivial independently
   held-out experiment with real authenticated lesson delivery has passed.

**Research spine**
- **Claim:** Source-verified and applicable lessons may improve a capable
  coding agent's independently graded repair success or efficiency.
- **Who must change their mind:** Users skeptical that learned guidance
  actually transfers into better coding behavior.
- **Carried by:** Complete real A/B worktree patches, grading receipts,
  task/lesson provenance, paired estimates and negative controls.
- **Strongest rival:** A better underlying model and iteration interface
  explain all improvement, regardless of lessons.
- **Does not cover:** Paid frontier models, other codebases, live private
  CKR6 lesson delivery, or user production performance.
