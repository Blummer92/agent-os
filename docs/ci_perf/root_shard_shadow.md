# Root shard shadow
This trial only runs on the dedicated owner-authored same-repository
`ci/root-shard-shadow-20261127` PR branch. It checks current pytest collection
before assigning whole tracked test files. Historical timings influence only
balance. The 2026-11-27 #4143 receipt supplied the eight historical weights.
Untimed/new modules receive a deterministic per-case weight.

Compare one full-root serial control and four isolated root jobs for the
same exact head, run and attempt. The serial job still checks independent
root completeness. Missing, unsuccessful or mismatched lanes do not produce
a passing parity result. Review provider setup, queue, collection, and join
times separately from the emitted pytest timings.

This trial does not run or validate package coverage, does not replace the
existing workflow, and is not a merge verdict. Before proposing any change
to required validation, benchmark the complete package and root workload on
the same revision, compare exact identities, skips and subtests, and require
independent completeness and coverage receipt parity. Keep five minutes as
the ceiling; three minutes is the stretch goal. No branch-setting changes
are part of this pilot.

### Optional timing-weight experiment (no workflow activation)

For an isolated observe-only comparison, pass both `--timing-junit <serial root.xml>`
and `--timing-junit-sha256 <verified sha256>` to the existing `plan` command.
Use a previous, clean serial shadow artifact whose run, attempt, head, and
digest have been verified separately. The digest binds the bytes, not the
provider or freshness. Missing or malformed requested timing evidence refuses
the experiment; omitting both flags preserves the current behavior exactly.
A fresh collection still exclusively defines the module roster. Prior times
only change whole-module placement; new modules get an estimate based on the
median time per case. The plan records the digest and matched/fallback counts.
Nothing in this mode writes an aggregate result, changes collection, or modifies
the canonical validation or evidence contracts.
