# CKR4 Coder 1/2 — ten additional source repair diagnostics

**Status:** Development-only harness diagnosis. Not CKR2 relevance or CKR6 effectiveness.
**Source:** Qwen 3.5 9B, Ollama local no paid API, separate GitHub Actions model and grader workers.
**Prior observed failure:** Original Coder 1 and Coder 2 trials on PR #4525
run 52455217932 produced 0 edits in each of six arms, nearly no public-test
feedback, repeated inspections and invalid JSON tool actions. We cannot tell
whether model capability or the interface dominated those failures.

## Scientific question

Can Qwen 3.5 9B repair simple Agent OS source regressions after its tool
protocol is improved, when it is allowed to observe one publicly specified,
genuinely failing behavioral probe but must still pass withheld original
module tests on an independent runner? Distinguish three mechanisms:

A. Direct JSON source replacement (single inference; no tools).
B. Previous-style constrained JSON pseudo-tool actions with initial source
   excerpt and a red visible public probe.
C. Actual **Ollama native function tool calls** with separate inspection,
   source-only edit, run-public-probe and finish functions.

If A repairs but B/C don't, the principal problem likely lies in interaction
protocol/tool steering. If C repairs and B fails, prefer native tools. If
all three fail, evaluate Qwen capacity, prompt, task difficulty and optional
reasoning mode separately. This is a diagnostic comparison, not a resource-
controlled causal model benchmark: A gets one turn, B/C up to six.

## Why this protocol

- Ollama's official tool-calling contract defines
  assistant message tool_calls, a function argument object, and tool role
  replies. We implement that wire protocol rather than inventing pseudo-tools
  inside text.
  https://docs.ollama.com/capabilities/tool-calling
- Ollama documents JSON output and thinking as distinct options. We keep
  temperature=0, seed=20261229, num_ctx=8192, num_predict=1200,
  think=false fixed across arms to limit CPU/memory confounding.
  https://docs.ollama.com/capabilities/structured-outputs
  https://docs.ollama.com/capabilities/thinking
- mini-SWE-agent's benchmark work motivates using iterative code inspection,
  edits and test feedback. Our narrow allowlisted interface is deliberately
  less expressive than a fully autonomous terminal agent and does not claim
  equivalent production autonomy.
  https://github.com/SWE-agent/mini-swe-agent
- SWE-bench's distinction between coding-agent submissions and tests used to
  grade a solved issue motivates independent withheld original pytest modules.
  https://www.swebench.com/

## Exact 10 new source-owned cases

Ten *additional* cases, none repeating original Coder 1 corpus index 4 or
Coder 2 corpus index 7. Seven were already baseline-green/mutant-red
qualified in the PR #4524 source corpus; three Coder 1 cases are new,
source-anchored mutations with an extra red/green proof on the same exact
head. Each has a different original heldout regression identity.

| Case | Subsystem file | Public behavioral requirement (target test withheld) |
|---|---|---|
| C1-01 | ci_review_learning.py | Valid escaped regressions remain admissible |
| C1-02 | ci_review_learning.py | Combined bounded reference overflow fails closed |
| C1-03 | ci_review_learning.py | Expected passing/noise signals are not lessons |
| C1-04 | ci_review_learning.py | Property counterexamples require durable evidence |
| C1-05 | ci_review_learning.py | Structured review findings survive normalization |
| C2-01 | coding_failure_learning.py | Stale proposed evidence cannot be projected |
| C2-02 | coding_failure_learning.py | Missing future-use hints prevent surfacing |
| C2-03 | coding_failure_learning.py | Reusable failures produce deterministic proposals |
| C2-04 | coding_failure_learning.py | Materially different guardrails remain distinct |
| C2-05 | coding_failure_learning.py | Raw multiline logs cannot become structured evidence |

All 10 public probes are separately developed non-hidden inputs and must
pass on pristine source and fail on the exact corresponding mutant *before*
the first model call. Qualification must fail closed when any probe lacks a
real red result, when a case ID or target regression is duplicated, or when
the branch head or source digests do not match. Seven cases (indices 5, 6, 8, 9, 11, 13, 14) are explicitly removed
from the former 90-case future evaluation pool and reclassified as
DEVELOPMENT DATA. They must never be reused as confirmatory holdouts.
Only 83 of the original 100-case corpus remain untouched for subsequent
holdout evaluation; the first 10 calibration cases were already used.
The 3 custom Coder 1 cases are new and not part of that 100-case corpus.

## Repair protocol and safeguards

- Every protocol receives identical bug requirement and line-numbered source
  excerpt centered on the function, instead of having to burn steps only
  finding the code. No original patch token or hidden assertion is provided.
- Only the exact frozen source module may be edited, via unique exact old/new
  substring. No arbitrary model-supplied file paths, shell, network, tests
  writes or private Notion material are accepted.
- Native tools are read_source, read_visible_tests (with target function
  AST-redacted), run_public_probe, edit_source, finish; other function names
  and extra arguments fail closed. JSON arm uses the corresponding same
  model-independent validator. Direct uses one source-only exact edit.
- Native protocol sends original tool_calls back in an assistant message,
  followed by a role=tool response with tool_name, as specified by Ollama.
  Parsing failures are measured as protocol errors. Two invalid actions or
  four tool steps without an edit end that arm, preventing 13-minute loops
  with no patch.
- Each arm uses fresh git worktree, same model tag and digest, same mutation
  SHA and public probe, at most 6 agent steps, 3 edits, 3 visible test probes,
  15 minutes wall per arm. Direct arm uses one response and no tools by
  construction. Each task runs its three arms in rotated order.
- The withheld full source-module pytest suite is run **only** in a fresh
  grading job, and patch digest, exact task ID, source file, source SHA and
  model digest must match. Public probe pass is not full correctness.
- Model worker uses no external provider keys, access-controlled Notion
  lessons, GitHub write credential, production mutation or protected
  scheduler host ports. This is not a formally hardened network sandbox,
  so do not use private lessons or credentials with it.

## Reporting and interpretation

Per protocol: number of source patches, public probe passes, independent
original pytest successes, invalid tool calls, zero-edit loops, model
requests, tokens, and elapsed time. Preserve all failures, timeouts, empty
patches and abstentions. Ten task pairs are exploratory; three protocols
are interaction treatments, not CKR6 lesson guidance conditions. No
'lesson effectiveness' claim is authorized from any outcome.

**Research spine**
- **Claim:** A model that receives functioning constrained tools and genuine
  debugging feedback may solve bugs that a blind JSON patch loop could not.
- **Who must change their mind:** Agent OS engineers deciding whether an
  underperforming coder model or a defective test harness caused zero edits.
- **Carried by:** Ten baseline-green/mutant-red source regressions and
  thirty true model-repair attempts with independent original module grades.
- **Strongest rival:** Showing the source code up front and supplying red
  public probes explains all gains, not the native tool protocol alone.
- **Does not cover:** CKR2 private selection, CKR6 hosted delivery, model
  improvement over frontier models, or results on unknown real production bugs.

## Promotion gate

If at least one real task is fixed and grader validity is 100%, use the
winning protocol to build a **separate** stronger model pilot with authentic
task-applicable lesson delivery. Review the relevant lesson source and
provenance independently. A public proxy is insufficient to qualify CKR6
effectiveness. If all protocols fail, stop and investigate Qwen model
reasoning effort and task scaffold; do not spend API money by default.
