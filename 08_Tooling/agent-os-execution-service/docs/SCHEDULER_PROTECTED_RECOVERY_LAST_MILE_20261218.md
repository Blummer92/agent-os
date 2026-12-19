# F03/F04 protected dispatch follow-on — Draft, not deployment approval

Stacked on PR #4433, which is stacked on pinned Muse-audited PR #4431.
No existing branches were modified.

F03 protected recovery readback is wired into the existing protected
Scheduler/CKR6 seam after current signed CKR6 head/owner authorization,
task/approval/workflow validation and original-token readback. However a
held pre-reservation unconfirmed claim is not proof that the original
executor is dead. The protected route therefore refuses to release, abort
or relaunch such a claim without independent holder-liveness proof. The
existing abort_unlaunched_coding_worker_claim primitive remains available
for a future authenticated controller that ALSO establishes the original
holder has stopped. F03 runtime recovery remains OPEN.

F04 adds _require_bound_task/reverified current owner status at the last
host-owned pre-provider boundary, AFTER the SQLite guidance-launch record.
Guidance and unguided launches both use the guard; the original claim remains
durable if the guard fails.

**Unavoidable race:** final SQLite read and a remote provider call are not one
transaction. Cancellation after that final read may still race provider I/O.
This is not a general guaranteed cancellation, exactly-once side effects,
or multi-host safety claim. To guarantee no provider starts after cancellation
would need a separately qualified cancellation/dispatch gate with explicit
linearization policy and durable atomic shared state.

This is synthetic same-host testing, not production deployment. F06/07/08
and multi-host durable state remain independent HOLD gates.
