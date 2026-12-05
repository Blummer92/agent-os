# Offline CKR code-aware annotations

This is an explicit, reviewer-invoked replay tool, not a registered Coder feature, CI gate or GitHub publisher. It pairs exact changed-code observations with lessons already accepted by the canonical CKR2/CKR11 path. A verified scope and reviewed binding can produce a structured advisory and an unpublished, RIGHT-side diff draft. When no line can be defended, it emits an unposted file advisory or abstains.

## Inputs and boundaries

- Only an already authorized local Git object store is used to build the replay files. The lock names the exact source objects and demonstration PR revisions; the projector never fetches. Trust the object store and its repository-local Git configuration; do not pass an untrusted checkout. A repo/head/blob or line mismatch fails closed. A complete file slice with omitted PR paths may render reviewed advice for that path but is never sent onward as complete structural evidence.
- AST-grep's existing bounded analyzer and structural mapper are reused, as are current-main CKR11 and CKR2. No duplicated catalog, selector or parser. An optional offline candidate report intersects reviewed exact-revision bindings only. It never sets a known lesson ID, changes canonical admission, or imports another branch or tool.
- Conflicting qualified historical mechanisms for the same lesson revision are withheld. Stale, superseded, future, wrong-incident and unreviewed historical evidence cannot promote an advisory. Raw source, private lesson prose and review text are not rendered in drafts. Synthetic fixture lesson IDs are withheld from public-shaped drafts. Keep the agent packet internal: it can contain private lesson references.
- The fixed #4204 replay demonstrates exact-line anchoring, a base failure and a repaired head. Its catalog data is synthetic, not independently verified applicability. The #4192 source replay demonstrates the bounded correction with transport doubles, not live use. A different future PR needs qualified exact source and independently reviewed lesson and line mappings.
- No auto-run or writer exists. Coder runtime consumption, permissions and posting would require separate changes and qualification.

## Run a clean replay

Use CPython 3.12 with the same approved AST-grep dependency as the repository's native advisory fixture (`ast-grep-py==0.51.3`). Use the repository's pinned dependency/qualification route; this module does not add a packaging dependency or install one. The optional `AST_GREP_DEPS` variable points to an existing absolute import directory. The test runner checks the native import and pin before discovery; a setup refusal is not a test result.

Run from the checkout that contains the new module. Provide a separate, already authorized object store containing the commits listed in the lock. The module reads and verifies only these local objects. It does not check out those commits.
```sh
python3.12 -m scripts.agent_os_ckr_code_annotations.prepare_projection /path/to/authorized/agent-os /tmp/ckr-annotations-replay
scripts/agent_os_ckr_code_annotations/run-tests.sh /tmp/ckr-annotations-replay
scripts/agent_os_ckr_code_annotations/run-source-replays.sh /tmp/ckr-annotations-replay
```
The original 14 discovery pilot tests are carried separately as untouched archived regression evidence and are not a dependency of this module. They can be rerun with their archived `python -I run.py test`. No tests or source from another branch are vendored here.

At the next gate, independently label a real positive and near miss from the same diff hunk against an exact lesson revision. Keep that qualification separate from the Draft PR. If qualified later, connect a read-only packet at Coder's trusted request-preparation boundary; do not register an automatic publisher or feed incomplete observations into canonical selection.
