# Muse F07 canonical audit composition

Independent Muse QA reproduced that an exact SQLiteRepository paired with a
missing, different or subclassed AuditLogger could mark work completed without
an atomic durable audit. The new canonical pre-dispatch guard fails closed.
A mismatched workflow audit ownership now reports a blocked result rather
than propagating ValueError; database rollback still preserves the claim.

This is intentionally narrow: custom SQLiteRepository subclasses and
noncompletion settlement paths still use the legacy two-step flow and remain
unqualified. No claim of F07 full closure, provider runtime approval, or
distributed single-winner claims. Do not merge until independent QA.
