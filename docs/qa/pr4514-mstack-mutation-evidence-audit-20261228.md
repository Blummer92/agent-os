# MStack results audit — PR #4514 behavioral mutation and reuse

## Research spine
**Claim:** On the frozen runtime implementation `3e860a18c110a7f2ab591b5cebfe79a2635cda32`, six valid mutmut lanes reveal reproducible survivor gaps in lineage/identity/provenance checks; neither killed-mutant counts nor static similarity establish safe code reuse.

**Who must change their mind:** Reviewers who treat all kills as duplicative code, all survivors as bugs, or green baseline tests as proof of exhaustive behavior coverage.

**Carried by:** [Actions run 52427778697](https://github.com/Blummer92/agent-os/actions/runs/52427778697), its nine preserved artifact archives, six `summary.json` verdicts, `mutation-triage.json`, `finding-diffs.txt`, `direct-survivor-replay.json`, JUnit parity pairs, and `reuse-candidates.json`.

**Strongest rival:** Internal diagnostic-string mutations and other semantically equivalent mutations survive because their changes are not externally observable; some tool-reported kills may reflect test-runner failures rather than exercised assertions.

**Does not cover:** Full program-wide mutation adequacy, live production-host integration, actual CKR6 admission, or proof that refactoring two similar functions preserves authorization/failure semantics.

## Data and provenance (exploratory, not preregistered)

- Implementation source: `3e860a18c110a7f2ab591b5cebfe79a2635cda32`, exact checkout verified in the CI lane.
- QA workflow: `PR4514 behavior and reuse mutation QA`, run `52427778697`.
- Mutator: pinned `mutmut==3.10.0` on GitHub Ubuntu/Python 3.11.
- All reported results were scoped by functions via each `selection.json`; `generated_mutant_inventory` represents a larger whole-module universe, **not** the denominator for each scoped result.
- Raw artifacts: [run's artifact collection](https://github.com/Blummer92/agent-os/actions/runs/52427778697#artifacts), including exact source SHA, selected target and test IDs, baseline JUnit, mutmut log, survivor diff and independent direct replay.

| Campaign | Lane | Reported killed | Replayed alive | Scoped total | Baseline |
| --- | --- | ---: | ---: | ---: | --- |
| Later lesson reuse | positive | 140 | 13 | 153 | 46 passed |
| Later lesson reuse | negative | 369 | 41 | 410 | 46 passed |
| Reviewer independence | positive | 58 | 9 | 67 | 116 passed |
| Reviewer independence | negative | 131 | 23 | 154 | 116 passed |
| Activation witness | positive | 35 | 8 | 43 | 43 passed |
| Activation witness | negative | 101 | 21 | 122 | 43 passed |
| **Six valid lanes** | | **834** | **115** | **949** | All baseline pairs passed |
| Same-session lesson delivery | positive | **unverified** | **unverified** | — | 63 passed before mutmut runner failure |
| Same-session lesson delivery | negative | **unverified** | **unverified** | — | 63 passed before mutmut runner failure |

The 115 scoped survivors were individually replayed with exit code 0 under the same selected tests. The six matrix jobs correctly **failed** after the replay guard raised `N scoped survivors require behavioral triage`; their failure is not a missing artifact. The two delivery lanes failed before valid mutation accounting with `io.UnsupportedOperation: fileno`: their subprocess test calls `stderr.fileno()` under mutmut's captured stream. A source QA runner change to add `pytest -s` is proposed/committed but must be verified on a fresh hosted run.

**Interpretation:** 834 / 949 is an 87.9% reported kill fraction, *not* a defensible assertion-verified mutation score. The 115 / 949 alive fraction (12.1%) contains meaningful negative guards and equivalent/private diagnostic mutations. We do not treat a surviving mutant as proof that code is deletable.

## Code-based classification

1. **High consequence — single-field trust checks masked by downstream validation:** in `ckr6_production/learning_acceptance.py`, mutants in `_publication_matches`, `_future_execution_matches` and `verify_published_lesson_reuse` change adjacent `or` guards to `and`. A one-field corrupted receipt, wrong-run provider lookup, missing task field, malformed head SHA, replayed observation or mismatched selection should fail **at the correct boundary**. Tests have been added to isolate each predicate rather than relying on a whole workflow that may fail later for a different reason.
2. **Exact review/publisher contract:** `reviewed_candidate` mutants alter `capability_kind=reviewed-regression`, severity, owner and regression reference; `load_reviewer` mutants lose duplicate-key detection and change exact boundary limits. Tests now assert candidate fields, duplicate JSON keys, and 1/50/51-area and 100/101-character boundaries.
3. **Activation file fail-closed boundary:** activation `_records` mutations change `O_NOFOLLOW`/`O_CLOEXEC`, `rb` reads, and a one-megabyte size boundary. Tests now assert the intended bounded binary FD read with no-follow flags and a boundary-size positive record.
4. **Likely equivalent or low-impact mutants:** `raise ValueError("path-not-absolute")` -> `raise ValueError("XX...XX")` where the function catches and maps it to the same external `ActivationRecordsUnavailable` reason; `rsplit("#",1)` vs `split("#",1)` on a constrained exactly-one-# regression reference. These should be **documented as equivalent candidates and challenged**, not removed from source merely to get 100% killed.
5. **Other survivor hypotheses** remain unresolved until another exact-head mutation run and per-mutant diff review. A test change is **not** itself evidence that a mutant has been killed.

## Behavior reuse test, not a code deletion mandate

Read-only scan of 14 source files/93 eligible functions found **one** likely reuse pair:
- `FileTaskRequestJournal.read_worker_output` at `journal.py:271`
- `FileTaskRequestJournal.read_ci_repair` at `journal.py:322`
- Token similarity **0.8923**, AST shape not identical, node ratio **0.8235**.

Both acquire the journal lock and validate `version,key,state,payload`, but they own **different identities, expected states, CI repair payload schema and replay semantics**. Extracting a shared helper may reduce only a handful of lines while obscuring safeguards. No refactor is justified until caller/contract parity, mutant preservation, and a real net-value gate are demonstrated. A killed mutant merely demonstrates an observable behavior under tests, **not** duplicated code.

## Intervention record

- [PR #4514](https://github.com/Blummer92/agent-os/pull/4514): commits `a0239325274c09646e225516b23a3dbb727cd9c6`, `9d374df9df15f5df50c176ca4aa37764b50fe8c9`, `e1b63185780a9e356d2719201ba8d59a8126a4fe` add narrow receipt/future-execution/reader-readback, reviewer identity/config, and activation file-boundary tests. These tests must be validated on the fresh head and against the mutated diff IDs.
- [QA PR #4515](https://github.com/Blummer92/agent-os/pull/4515): commit `4404566d221a501466d23f749a08a91ee96bb39c` adjusts capture only for the delivery subprocess test; `8776c206681aec747889ae16ab5599bafe4256ca` pins the new implementation head `e1b63185780a9e356d2719201ba8d59a8126a4fe`.
- [Fresh mutation run 52430042887](https://github.com/Blummer92/agent-os/actions/runs/52430042887) is required to distinguish newly killed mutants, survivors, equivalent variants and infrastructure failures. **Its outcome is not claimed here.**
- Protected learning/publisher code remains unchanged by these QA tests. New PR head means CKR6 exact-head admission must be reacquired before merge.

## Reproducibility / reporting gate

For every subsequent mutation result: record immutable target SHA, generated mutant inventory, scoped target list, each mutant ID/diff, baseline JUnit parity, original runner result and direct replay state. Only count kills with an attributable assertion failure; record timeouts/setup failures separately. For surviving mutants, add the smallest one-variable negative/positive test or mark a defensible equivalence claim with the constrained input proof. Do not drop unique baseline tests, weaken guard predicates, change security defaults or alter production learning permissions to improve the score.

**Verdict on original run:** CONDITIONAL / genuine guard coverage gaps, no all-green mutation qualification. **Verdict on patched head:** pending fresh evidence, no claims of survivor eradication.
