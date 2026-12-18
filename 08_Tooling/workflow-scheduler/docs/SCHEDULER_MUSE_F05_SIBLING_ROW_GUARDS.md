# F-05 Muse sibling claim-read hardening
The independent Muse report at pinned PR #4431 identified three reader
paths with case-insensitive sqlite3.Row access and a narrower original claim
guard already repaired. This patch reuses the canonical positional mapping
rather than guessing from a case-folded alias. No production code path
was found emitting a collision: defense-in-depth, not an exploit claim.
Hosted tests are required before acceptance. This PR remains Draft and
stacked on #4431, with no protected recovery authorization or dispatch.
