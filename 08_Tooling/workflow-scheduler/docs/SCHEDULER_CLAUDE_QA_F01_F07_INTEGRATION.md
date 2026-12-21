# Combined Claude QA Scheduler F01-F07 repair candidate

Draft-only integration of main-based source from PR #4424 (F05 F06),
#4428 (F01 F02), #4429 (F03 F04), and #4430 (F07). The original
Scheduler file overlap is resolved in this candidate, not in donor branches.

All runtime authorization is still disabled. F06 full SQL-writer mutation
testing and independent provider/negative QA remain open. F08 CKR6 gate
failure is still a separate blocker. No GitHub-native durable shared claim
store is proven. An owner-authorized protected caller must authenticate
the prelaunch abort request and exact head before enabling it.
No GCE, no cloud host, no autonomous launch, no merge.

Re-run all exact-head hosted regression suites, negative and positive
mutation campaigns, plus independent adversarial review. This is
source/CI evidence only and must not authorize production execution.
