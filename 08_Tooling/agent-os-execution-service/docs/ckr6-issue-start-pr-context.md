# CKR6 issue-start PR context (Phase 1)

This is an **opt-in, advisory-only** enrichment of the existing GitHub issue-comment
CKR6 preflight. It does not start a worker, change the Workflow Scheduler, change
CKR2 applicability rules, or authorize repository mutation.

## Activation

Default: **disabled**. The existing issue-start request and result bytes remain
unchanged when the environment variable is absent or not exactly `enabled`.
To enable for an authorized test execution, set
`AGENT_OS_CKR6_ISSUE_START_PR_CONTEXT=enabled` on the existing CKR6 bridge
process. A `GITHUB_TOKEN` with read access to the target repository is also
required. Do not enable globally without owner approval and independent QA.

The request must provide exactly one PR number and exact head SHA in the
`task_reference`, and must identify the PR's verified linked issue. Only
repository-authenticated PR/issue reads and a complete exact-base-to-head
comparison may contribute changed-path hints. Scope is limited to the issue's
verified `required_files` overlapping the current PR diff, including safe
non-Python filenames. Structural analysis only applies to eligible `.py` files.
Unsupported scope, truncated comparisons (300 or more files), missing
references, or missing/malformed required Python blob provenance produce no
new context. A changed PR head is refused, not accepted as current evidence.
When optional context is stale, ambiguous, unavailable, or oversized, it
abstains with a finite stderr code; the governed CKR6 result still executes.
The opt-in flag without a readable `GITHUB_TOKEN` also abstains.

When the pinned `ast-grep-py` engine is available, the existing code-evidence
reader can produce `StructuralFinding` observations bound to the verified
head, Git blob and touched definition lines. Missing engine or unverifiable
blob causes AST context to abstain; no synthetic findings are created.
The original `CodingKnowledgeRequest` fields carry these signals through the
existing `activate_issue_start_lesson_preflight` and CKR2/CKR6 selectors.

## Read telemetry and authority

The separate sanitized `retrieval-diagnostics.json` and Actions summary can
include `provider_read_attempted` (boolean) and `provider_read_count`
(bounded integer). These count actual bridge reader invocations, including
invocations that raise provider errors handled by the production lesson reader.
Unexpected reader exceptions outside that contract can prevent a diagnostic
record; unavailable routes and learning operations are not covered by this
per-invocation telemetry. They do not claim successful Notion responses or
qualified knowledge. The existing `read_count` remains an
independent CKR11 diagnostic, while the historical public
`notion_read_performed` result field continues to mean an admissible,
completed bounded read. All observational values remain outside the trusted
result-comment schema and cannot influence admission or authorization.

A no-relevant-candidate outcome does **not** prove that Notion was never read,
and semantic or structural similarity never makes a lesson authoritative.
Provider read counts are trustworthy only when supplied by the actual bridge
invocation wrapper, not when projected from arbitrary source mappings.
The comparison path hints are capped at six verified review targets and merged
into at most twenty request hints. Nonmatching structural findings can affect
definition-case selection under the existing selector; enrichment must not be
described as promotion-only.

## Boundaries and rollback

The integration adds no SQLite index, vector store, Notion mutation, new
provider, new Scheduler claim, or background runner. Disable the opt-in flag
to return to the previous issue-start behavior. Retrieval-diagnostics fields
remain observational even when the opt-in flag is off.

To validate the implementation, execute focused tests in
`tests/test_ckr6_retrieval_diagnostics.py` and
`tests/test_ckr6_issue_scope_context.py`, plus existing CKR2/CKR6/CKR11
regressions. The issue-start preflight does not prove guided worker delivery;
that remains a separate owner-gated integration milestone.
