# F-07 atomic settlement candidate

This Draft candidate extends existing canonical SQLite normal-completion
atomicity to failure, retry, governance and approval settlements.

The canonical AuditLogger captures task audit intent in a context-local buffer.
The repository inserts the versioned audit envelopes within the same
BEGIN IMMEDIATE transaction as the guarded task/approval update, committing
all events only if all inserts and state writes succeed. In-memory events
are published after successful commit.

Failing a second audit insert rolls back the first insert, task status,
lease release and approval request. The original F07 normal completion
path is preserved and regression-tested.

**Limitations:** alternate repository implementations, override-based SQLite
subclasses, and external or non-Executor state changes are not yet
independently qualified. This is not a general event sourcing architecture,
an execution authorization, or a distributed single-winner guarantee.
Keep draft, no merge, no provider dispatch until adversarial QA.
