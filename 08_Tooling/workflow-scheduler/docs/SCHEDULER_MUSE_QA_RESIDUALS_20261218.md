# Muse independent QA residual remediation — non-executing Draft

**Evidence origin:** Muse report supplied by owner for PR #4431 pinned at `2082823b8563f3c81d583720814fbfba6037d91b`.
Full original QA ZIP is external and could not be fetched here. Muse verdicts
are therefore attributed to Muse; our new hosted tests independently qualify
the narrower changed behavior at their exact new head.

**F01:** Muse VERIFIED. No code change.

**F02:** _init_db wrapped with the established BEGIN IMMEDIATE + finally-
rollback helper; failed constructor closes its connection. No migration
change. Test forces lock contention then constructs a healthy repository.

**F03:** generic release_execution_claim now refuses an externally armed
claim with external_execution_state, regardless of whether its launch was
reserved. Never interprets a timeout as permission to redispatch. This is
a defensive safety fix, NOT owner-authorized recovery orchestration.

**F04:** guidance launch UPDATE now checks that a registered parent remains
draft/pending/running. Because the check executes inside BEGIN IMMEDIATE
with the launch-state write, a registered stopped parent cannot slip
between the check and write on the same SQLite file. Tests cover stop
after reservation, active parents, and preserved original claims.

**F05:** unchanged; Muse found three sibling row selectors with potential
case-fold ambiguity, but no production collision source. Requires
specific independent reproduction before modifying all selectors.

**F06:** unchanged; 2 original CI diffs still missing and count discrepancy,
strict mutmut gate remains red. Do NOT reinterpret equivalent as killed.

**F07:** unchanged; non-atomic fallback for noncanonical executor/logger
compositions remains a separate P1/P2 safety issue. Do not claim it fixed.

**F08, multi-host:** untouched; CKR6 failure and cross-run GitHub-native
durable atomic claims still block merge/activation.

No Google Cloud, no real worker dispatch, no provider API, and no merge.
