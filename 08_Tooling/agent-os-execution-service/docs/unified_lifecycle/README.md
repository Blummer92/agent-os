# Unified coding lifecycle: verified call graph and architecture package

Pinned to `Blummer92/agent-os@32cf19bc4b52348f3cb696ba0a3e095c1754c6b1` (`main`, merge of #4372).
`main` has moved since (it was `eb5dddd` at 20:45Z on 2026-12-15, after #4380 merged); every link and
record stays pinned to the baseline until `--rebaseline`.
The [lifecycle simplification](../lifecycle_simplification/README.md) then removed duplicate paths and
updated only the nodes and edges it changed. The production connections that followed did the same
(E030, E044, E045, E056, E072 to E077). Source links and `--git-pin` still resolve at the baseline
commit; the files in `evidence/` describe that baseline, including the launch gate removed since.
The audit itself was documentation and verification only: no dispatch, host, worker, workflow, setting or credential
was changed, and nothing here makes a path production-reachable.

## Why admission and CKR6 evidence do not guarantee delivery to the worker

Admission and lesson selection are one chain. Delivery to a coding worker is two chains that
are not joined on `main` (edges E032, E042 in the manifest):

| Route | What it holds | What it lacks |
|---|---|---|
| A, Gateway: `TrustedCoderHost.spawn_worker` -> `ModelGateway.invoke` -> `_record_provider_delivery` -> `verify_guidance_delivery` | Can verify the guidance digest reached a provider (`PROVIDER_RECEIVED`), in the canary | No Scheduler claim or lease, no link to the publisher. Only `ckr6_delivery_canary.run_canary` starts it |
| B, Scheduler: `run_guarded_host` -> `run_admitted_coding_stage` -> `_run_claimed_stage` -> `_guided_invoke` -> `ProtectedClaudeCodingWorkerHost.guided_launcher` | Holds the SQLite claim (`try_claim_execution`); its launch can carry verified guidance when an owner-installed binding builds `AssignmentConnection`, which constructs `ProtectedClaudeCodingWorkerHost` | The CLI's provider traffic is unobservable, so it records only `LAUNCH_BOUND` (`launch-bound-provider-receipt-unverified`) |

The audit named a possible join, `gated_claude_launch` -> `ModelGateway.gate_launch`. It had no
production caller and refused every launch once guidance was configured, so it has been removed. Joining
the routes still needs a provider receipt for the CLI (E032). `TrustedCoderHost.edit` and `run` gate on result admission only, not on
guidance delivery. So a lesson can be selected, verified and posted (issue #4375, comment
7744389995, LL-103) while nothing proves it reached a model.

Four further gaps sit behind that one:

1. **No issue-launch dispatcher.** The only workflow that starts the protected host
   (`agent-os-ckr6-prewrite.yml`) requires a pull-request conversation, the repository owner as actor
   (`github.actor == 'Blummer92'`) and a comment that starts with `/agent-os begin-coding ` (trailing
   space included). For the #4375 issue comment both jobs were skipped (run 49606968928, EV-GH-003).
   This is E012. Whether to close it is the repository owner's decision: the owner's disposition on
   PR #4376 (comment 7744922571, EV-GH-008) says not to install an issue-opened auto-coding subscriber.
   On PR #4376 the same workflow did admit (run 49609853163, attempt 2, GITHUB_VERIFIED) and its
   dispatch job was skipped, so by the job condition the variable was not `true` at that time (E013 to E016).
2. **Host bindings live outside the repository.** `run_guarded_host` needs `load_admitted_execution`
   from an owner-installed `/opt/agent-os/ckr6_host_bindings.py` and fails closed with
   `ckr6-host-installation-missing` without it (E017). Whether the dispatch variable is on could not be read (EV-GH-006).
3. **The publisher is connected on one route only.** `autonomous_cli publish-result` reaches
   `publish_verified_head_result` through `AssignmentConnection` (E056, E072). An owner-installed binding
   must still construct that connection (E077, MISSING). `publish_scoped_result`, the owner-comment route
   with its own 8-key claim, is still called only from tests (E044). Both end in the same publication body, which commits to an existing PR branch;
   it does not create PRs. The lower-level `execute_atomic_commit_from_blobs` does have another caller,
   the plan/confirm CLI at `scripts/agent_os_github_git_objects/cli.py:113`, which is not the scoped publisher path.
4. **CI is observed, not acted on.** `Ckr6AutonomyService._latest_run` and `list_run_jobs` are read-only.
   The trigger into failed-repair exists only in open Draft #4374 (E051 to E055, PROPOSED), and `REPAIR` is refused on `main`.

The mission's premise that the lesson never reaches the worker is therefore partly outdated. Route B's
source can carry guidance and record launch binding, but only when owner-installed bindings supply a host
class that only an owner-installed binding builds, and no run has been observed. What is missing is the join,
the provider receipt, the issue dispatcher, the installed bindings and the CI trigger. The first four are
`MISSING` edges with an owner and next action; the CI trigger is a `PROPOSED` edge that depends on #4374.

Two more entry routes exist and are not modelled as edges, because their effect could not be observed:
`agent-os-governed-invocation.yml` (issue comments that are not on a PR, a fixed read-only pilot probe) and
the autonomy route `autonomous_cli` / `Ckr6AutonomyService`, whose continuation also comes from an
owner-installed bindings module (`load_autonomous_continuation`, default off). Both stop at the same
owner-installed seam, so neither changes the conclusion.

## Package contents

| Path | Purpose |
|---|---|
| `evidence-manifest.json` | Single source of truth: symbols (path, line, signature digest), nodes, edges, deployment, evidence per claim |
| `specification.c4` | Hand-written LikeC4 vocabulary: element kinds, status tags, one relationship kind per classification |
| `model.generated.c4`, `views.generated.c4` | Generated from the manifest; the checker compares them byte for byte |
| `evidence/evidence-index.json` and `evidence/{architecture,ckr6,debugging,github,qa}/` | One record per fact with provenance label, SHA and payload digest |

Six views (`views.generated.c4`): `production_architecture` (VERIFIED edges only),
`issue_to_pr_sequence`, `ci_debugging_loop`, `lesson_writing_lifecycle` (dynamic sequence views, steps
ordered by manifest), `deployment_trust_boundaries` (missing or unobserved deployments shown as such) and
`gap_analysis` (MISSING, PROPOSED, TEST_ONLY and UNVERIFIED edges). Every symbol-backed element carries
pinned `https://github.com/.../blob/<sha>/<path>#L<line>` links; edges carry their `edge_id` and
classification as metadata. `production_architecture` is the static call graph of `main`: it shows what
calls what, not what runs. Nodes tagged `test_only` there have a static edge but no production caller.
No Mermaid is used.

### Edge classification

| Class | Needs | Does not mean |
|---|---|---|
| `VERIFIED_STATIC` | A production call site or text line found by AST or text read | Deployed or enabled |
| `VERIFIED_RUNTIME` | A `runtime_record` with `REAL_*` provenance and status `VERIFIED` | Reachable from the next run |
| `TEST_ONLY` | A test that calls it and zero production references | Dead code |
| `PROPOSED` | The symbol is absent on `main` and an open PR or record names it | Implemented |
| `MISSING` | An absence assertion, an owner and a next action | A defect in existing code |
| `UNVERIFIED` | A stated reason | False |

Counts: 47 VERIFIED_STATIC, 11 VERIFIED_RUNTIME, 0 TEST_ONLY, 4 PROPOSED, 7 MISSING, 6 UNVERIFIED (75 edges, 76 nodes, 60 symbols).

## Reproduce

```bash
# 1. Verify manifest, evidence, symbols, call sites and generated files against the working tree (about 15 s)
python -m scripts.agent_os_lifecycle_architecture.check
# 2. Compile the model with LikeC4 and cross-check the compiled edges and views (tested with likec4 1.61.1)
P=08_Tooling/agent-os-execution-service/docs/unified_lifecycle
npx likec4@1.61.1 validate $P
npx likec4@1.61.1 export json --skip-layout -o /tmp/lc4.json $P
python -m scripts.agent_os_lifecycle_architecture.check --compiled-model /tmp/lc4.json
# 3. After a legitimate source change moved a pinned line: refresh lines and regenerate (never changes a class)
python -m scripts.agent_os_lifecycle_architecture.check --write
# 4. Unit, negative and mutation tests
python -m pytest tests/agent_os_lifecycle_architecture
```

Validate the package directory only; `docs/CKR6_4254_ARCHITECTURE.c4` declares its own specification.
Findings: a moved line is a warning (error under `--strict`); a removed symbol or changed signature, a
`TEST_ONLY` symbol gaining a production caller, a `PROPOSED` symbol landing on `main`, a `MISSING` path
appearing, a hand-edited generated file, a record from another SHA, a `REAL_PROVIDER_EXECUTION` record
without a receipt and provider, a `NOT_VERIFIED` record that carries an execution or receipt, a runtime or
external record cited for a claim it does not list in `supports`, a call site that touches neither
endpoint of its edge, a `text_line` cited from a document or test, or a tampered artifact is an error.
`--git-pin` re-reads the pinned lines from the baseline commit and is an error when that commit is absent
from the clone; `--rebaseline` accepts reviewed signature changes and moves the pin to `HEAD`.

The pytest suite does not parse the real tree, so an unrelated PR moving a line cannot fail it. It runs
the checker against synthetic repositories and checks the committed files agree with each other.
Running the checker in CI needs a workflow change, which is an excluded surface and was not made.

## Diagrams as hypotheses

| Hypothesis | Result on `main` |
|---|---|
| Writer: `evaluate_draft` is proposed | Exists (`draft_evaluation.py`), reached through the `_evaluate_draft` CLI command, not a call chain (E070 UNVERIFIED) |
| Writer: `generate_lesson_content`, `discover_writer_protocol` | Not defined anywhere on `main`; stay PROPOSED or absent |
| Writer: `build_live_materials` is the build entry | Called only from `cli.main` |
| Diagram (13): CKR6 admission, Scheduler, trusted host | Not attached. `CKR6_4254_ARCHITECTURE.c4` and source were used instead |
| A merged PR implies a deployed path | False here: #4358, #4359, #4360, #4369 and #4372 merged, yet the protected host path has no verified deployment |

## Production readiness

| Stage | SOURCE_IMPLEMENTED | TEST_VERIFIED | PROVIDER_VERIFIED | GITHUB_VERIFIED | DEPLOYED | PRODUCTION_REACHABLE |
|---|---|---|---|---|---|---|
| Issue comment to CKR6 result (LL-103) | yes | not run here | n/a | yes (run 49606969083) | yes (hosted workflow) | yes |
| Prewrite admission to protected-host dispatch | yes | not run here | n/a | admission on PR #4376 succeeded (run 49609853163, attempt 2); dispatch skipped; skipped for the issue comment | unverified (variable not readable) | no for issues; PR path admits, dispatch not observed |
| Guided Scheduler launch (Route B) | yes | not run here | no (LAUNCH_BOUND only) | no | unverified | needs owner host bindings |
| Gateway delivery receipt (Route A) | yes | not run here | no | no | no | canary only |
| Publication (`publish_verified_head_result`) | yes | yes, simulated GitHub | n/a | no | no | no (needs owner bindings, a grant and a credential) |
| Publication (`publish_scoped_result`) | yes | not run here | n/a | no | no | no |
| CI observation (read-only) | yes | not run here | n/a | no (the observer was not run; CI runs do exist on the baseline head, E047) | unverified | unverified |
| CI failure to repair trigger | open Draft #4374 only | no | no | no | no | no |
| Lesson capture and publication | yes | not run here | n/a | no | unverified | unverified |
| This package (checker, views, evidence) | yes | yes | n/a | see PR checks | docs only | n/a |

"Not run here" means tests exist in the repository but were not executed in this session.

## Overlap and limits

* Open Drafts #4374 (CI debugging re-entry; 16 files including `ckr6_scheduler_dispatch.py`, `gateway.py`
  and a workflow), #4378 (live linked architecture explorer), #4376, #4377 and #4379 touch nearby
  code. #4380 was a Draft at capture and merged at 20:29Z. This package creates only new files and shares no path with them. PROPOSED edges name #4374's
  symbols; if it merges, run `--write` and reclassify those edges by hand.
* The PR head merges `main` at `eb5dddd` (after #4380) so the CI base-versus-head test comparison sees every
  base test. The checker now reports 0 errors and 15 warnings, all
  `SYMBOL_STALE_LINE`: those definitions moved, and their links stay on the baseline line. The package stays pinned to `32cf19bc`; links and `--git-pin`
  still resolve there, and no claim depended on the changed code.
* The call graph is static. Import aliases and `getattr(obj, "name")` with a literal are followed;
  computed names, `importlib`, `python -c` in workflows, files outside the declared production roots,
  directories named `fixtures`, and the owner-installed bindings file are invisible.
* The checker proves cited evidence still holds; it cannot prove a claim was not deleted or relabelled.
  A reviewer must read the manifest diff for downgraded classes and removed `MISSING` edges.
  `test_readme_counts_match_the_manifest` catches a stale README count only.
* No REAL_PROVIDER_EXECUTION exists. No provider receipt was fabricated, replayed or simulated
  (`EV-CKR6-002`). The CKR6 preflight for this task was not run because a trusted result needs an owner
  `/agent-os ckr6` comment (`EV-CKR6-003`). No failure was reproduced (`EV-DBG-001`).
* Actions variables could not be read (`EV-GH-006`); whether dispatch is enabled is unknown.
* Evidence payloads for GitHub are trimmed projections of REST responses with their ids and timestamps.
* The records were produced by session-local authoring scripts that are not committed (they only read
  GitHub and the tree, and write the JSON in `evidence/`). The checker verifies the records' digests,
  vocabulary and consistency; it cannot re-run those reads. `captured_utc` is the baseline capture time;
  later readbacks carry their own timestamps.
* An independent QA pass re-derived 82 evidence items with its own script and found no blockers. Its
  findings are what the claims above are corrected to (`EV-QA-004`).

## CKR6 startup admission: six clickable LikeC4 views

Open the [CKR6 admission walkthrough](CKR6_ADMISSION_MAP.md) and choose the **ckr6_admission_start_here** view. The new [admission overlay](ckr6_admission.c4) reuses this project's existing source-pinned nodes and edges, while labeling manual, unverified and proposed connections. It does not change the generated model or assert that a protected runner is deployed.
