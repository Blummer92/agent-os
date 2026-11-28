# Track E: independently frozen, additional real-PR qualification probes

## Scope and stage separation

The input is four exact historical PR heads, each with its GitHub compare merge base, complete changed-path inventory, one task-relevant primary file, and Git blob/digest-qualified source bytes. The normalized lesson rows and real CKR2/CKR6/CKR11 offline retrieval path are inherited from the unchanged earlier experiment. I inspected pinned changes against the retained LL-98 applicability contract and froze **task-specific target labels before running** the original adapters. This was a new sample for the earlier narrow rules, not fully blind review (the evaluator was aware of LL-98 and selected the scopes). The exercise scores target membership only, never every possible alternative lesson. Expected IDs enter only post-run scoring, not source detection or CKR requests. No live Notion, provider, delivery or authoritative writes.

| PR and scoped task | Expected | Independent source anchor |
|---|---|---|
| [#4109](https://github.com/Blummer92/agent-os/pull/4109): establish which changed readback relevance matcher ran using the same positive and negative tests at main and exact head | LL-98 applies to the *qualification task*, not simply a writer implementation concern. | [Exact matcher delta](https://github.com/Blummer92/agent-os/blob/8d01551311bf7a1af8979fcef83161183409dbc0/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L589-L607). |
| [#4111](https://github.com/Blummer92/agent-os/pull/4111): establish which changed REST-evidence relevance matcher actually executed | LL-98 applies; no claim that the matcher implementation itself compares repository revisions. | [New lesson-owned relevance helper](https://github.com/Blummer92/agent-os/blob/3965d0a50f6649de42b4211ca5c4a42e5ed15e55/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L487-L493), [new selector call](https://github.com/Blummer92/agent-os/blob/3965d0a50f6649de42b4211ca5c4a42e5ed15e55/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L649-L655). |
| [#4153](https://github.com/Blummer92/agent-os/pull/4153): check CI aggregate routing for advisory dependency changes | LL-98 irrelevant to the scoped job-profile mapping. | [Validation profile change](https://github.com/Blummer92/agent-os/blob/c7c4344d5f4297f62a40f13927450895f0fadc1c/scripts/agent_os_remote_validation/validation_profiles.yml#L6). |
| [#4101](https://github.com/Blummer92/agent-os/pull/4101): scope to qualifying a reviewed writer-create entry using the specified existing selector | LL-98 irrelevant to judging typed test inputs and reviewed entry within the chosen writer function. Other functions/files and hypothetical tasks comparing executed revisions were not judged. | [Writer's scoped advisory qualifier](https://github.com/Blummer92/agent-os/blob/80dd99d630f2eddb21249a9505464cc4a41b101b/scripts/agent_os_notion_lessons_write/relevance_qualification.py#L56-L80). |

## Observations and counterclaims

| Arm | Target matched / positives | Correctly absent / negatives | Unobserved |
|---|---:|---:|---:|
| A narrative/title + explicit benchmark task | 0/4 | 4/4 | 0 |
| B plus exact inventoried paths | 0/4 | 4/4 | 0 |
| C diff through prior adapter | 0/4 | 2/2 | 2 |
| D prior AST/workflow structural adapter | 0/4 | 2/2 | 2 |
| E prior narrow mechanism detectors | 0/4 | 2/2 | 2 |
| F prior hybrid source-veto lane | 0/4 | 2/2 | 2 |
| T native Tree-sitter structural adapter | 0/4 | 4/4 | 0 |

Each 4 denominator repeats **2 distinct scoped tasks in two corpora**, not four independent positives or four independent negatives. Each 2/2 correct omission reflects the #4101 near miss duplicated across corpora. The prior C–F adapter expects GitHub Actions workflow YAML; #4153's non-workflow config threw `workflow-shape`, so those cells are **unobserved**, not analysis successes. T could parse the #4153 config but exposed no relevant selected grammar fields in its existing projection, so its CKR omission is not evidence the mechanism was understood. On the three Python cases, 203 + 215 + 119 = **537 independently checked source span entries** (per one pass over the three PRs; not inflated by the second identical corpus). All 48 observed output cells were deterministic under corpus reversal. There are 28 real target misses, 20 correct omissions, 8 unobserved, 0 harness errors in the qualified run. No selector selected a lesson in these cells; this is not a claim that retrieval yielded zero candidates. A first import failure (`setup-first.log`) came from a raw YAML grammar shared object taking precedence over the PyYAML package on `PYTHONPATH`; it was separated from analytical performance.

The two fresh positives disprove generalization of the old narrow AST mechanism rules to this related change family. They do not establish ast-grep or Semgrep lift; this track did not invoke these engines. Human source/line verification does not establish full, correct semantic applicability. Existing library trials measured 0/3 lift for Tree-sitter on the old development cohort and left native ast-grep/Semgrep unobserved; neither evidence set justifies declaring Python AST primary.

## Immutable archive checks

`check_archives.py` and `archive-checks.jsonl` preserve ZIP byte checksums, all ZIP CRCs and listed member manifests of the prior four bundles (177, 2, 125, and 98 individually hashed members). The 12-member paired bundle's internal frozen list covers only two input files; outer SHA and archive CRC cover its remaining bytes. No past artifacts were edited.

## Reproduction

Use the prior research bundles and an authorized local clone containing every pinned commit object in `PRs.json`, or authorized exact captured bytes identified by each side's Git blob. The small harness reads local capture bytes from `.input/` in the original run, but raw captures and the genuine historical lesson snapshot are **not distributed**. Use the exact memory-context manager implementation with its checked core blob manifest, and local PyYAML 6.0.3 plus the previously verified Tree-sitter 0.26.0 environment. Put the installed PyYAML package before any directory containing an unnamespaced YAML grammar shared object. Include memory package `src` and `tests`, the earlier `ckr-pr-aware/experiment`, and prior libraries `tree` and `baseline` dirs on Python's module search path. The authorized historical provider snapshot must satisfy the old harness SHA-256 pin; scope and no-target-ID assertions remain active.

```sh
(cd qa && sha256sum -c inputs.sha256)
python qa/run.py --git-repo /authorized/clone --out /isolated/fresh-rerun
```

Review `fresh.jsonl`, `fresh.xml`, and `fresh.exit`. Exit 1 reflects frozen applicability misses. Timing fields are approximate single local observations, not GitHub CI or end-to-end latency. No existing benchmark labels, production behavior, or delivery were changed.
