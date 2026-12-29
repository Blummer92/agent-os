## F06 extended mutation evidence (PR #4431)

A separate CI-only positive/negative mutmut campaign now targets three
protected Scheduler writers, instead of just the shared helper:
- Positive lane: reservation and guidance binding.
- Negative lane: independent settlement and terminal audit.
The target inventories are DISJOINT. The linked test files contain
positive and negative scenarios; the labels describe the mutation partition.

This only schedules a broader campaign. No unexecuted mutant is counted
as killed; survivors, uninstrumented imports, failures and timeouts remain
blocking evidence. Before merge, independently replay all material survivors,
test false-positive and false-negative behavior, and verify exact-head
source and test scopes. The old 15/15 helper result is historical and narrower.

No GitHub write tokens, live provider, protected Scheduler dispatch or
cross-run shared state are added.
