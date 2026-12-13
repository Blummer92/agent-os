# CKR PR-4: offline SQLite FTS5 qualification

**Governing issue:** #4319. **Evaluation governance:** #4054. **Status:** Draft research implementation, not an approved retrieval policy or production feature.

## Design

\`agent_memory_context_manager.lesson_fts5_shadow.compare_fts5_shadow\` consumes a \`CodingKnowledgeRequest\`, an already-normalized, bounded list of \`LessonRecordEvidence\` records, and an explicit \`snapshot_complete\` assertion from its caller. It creates a temporary \`sqlite3.connect(":memory:")\` FTS5 table, computes BM25, and destroys the connection on return. Nothing is persisted, published, or delivered to Coder.

The result includes two independent **offline-only** views:

- \`shadow_ids\`: at most five candidate identities, ranked by BM25 **within existing canonical relevance buckets**. It cannot promote a previously unmatched candidate, change eligibility, or approve any lesson. The returned \`baseline_ids\` come from the canonical \`_bound_relevant_lessons_with_order\` implementation, used without modification.
- \`unqualified_lexical_leads\`: at most five lexically matching identities for which the existing matcher reports bucket zero. **These are not applicable lessons.** They are investigation leads for independent blinded review, never production selections.

Only the existing structured request fields (\`capability_keywords\`, \`library_hints\`, \`ecosystem_hints\`, \`language_hints\`, and \`target_path_hints\`) enter the FTS query. \`task_reference\` prose, \`structural_findings\`, known lesson IDs, Notion status, guardrails, and GitHub references do not create lexical query terms. Text inside excluded applicability cases is not indexed. Query values are bound parameters and FTS tokens are quoted as literals.

A closed \`state\` reports \`scored\`, \`unavailable\`, or \`unscorable\`. Incomplete snapshots, oversized inputs, conflicting identities, missing query signals, and unavailable SQLite FTS5 never produce a ranked result. This module cannot verify that \`snapshot_complete=True\` is genuine. Only a trusted caller using the canonical Notion reader with a verified complete pagination/revision receipt may assert it; this code never performs a provider read or supplies that receipt.

## Integration boundary

The existing \`08_Tooling/ckr6-4026-one-time/replay.py\` is a **separately frozen, SHA-tested LL-122 replay harness**. Changing it would invalidate the existing source hash and the owner's freeze protocol. PR-4 deliberately does not modify its code, workflow, private fixtures, or published prediction format. An independently approved evaluation coordinator may call the scorer *after* the existing \`load_snapshot\` and \`normalize_lesson_row\` steps have verified a complete read. Do not use the scorer as a replacement for the trusted replay's own selected-lesson result.

This new comparison module is an isolated evaluation API, **not** a new CKR6 selector, Notion reader, intent router, model gateway, or deployed feature. There is no environment flag or production path that calls it. PR-5 remains separately conditional on ratified #4054 blinded evaluation.

## Testing

Run:

\`\`\`bash
PYTHONPATH=08_Tooling/agent-memory-context-manager/src python -m pytest -q \
  08_Tooling/agent-memory-context-manager/tests/test_lesson_fts5_shadow.py
\`\`\`

Verify hosted Python's SQLite FTS5 support explicitly:

\`\`\`bash
python -c 'import sqlite3; c=sqlite3.connect(":memory:"); c.execute("CREATE VIRTUAL TABLE t USING fts5(x)"); print("FTS5 available", sqlite3.sqlite_version); c.close()'
\`\`\`

The tests cover bounded ranking, deterministic row permutations, identical versus conflicting identities, incomplete input, unsafe text, absent or oversized signals, excluded archived lessons, FTS5-unavailable outcomes, and in-memory-only operation. They do **not** prove relevance improvement, private guidance delivery, natural-language Coder initiation, exact-head acceptance, hosted latency, or a completed blinded evaluation.

No live Notion snapshot or private evaluation labels are included. A trusted holder must authorize and independently verify a complete snapshot before scoring. The ratification, roles, blinding, frozen cohort, and approved outputs of #4054 remain prerequisites for any independent relevance claim.

## Acceptance and rollback

Before Ready, require focused hosted tests, aggregate validation, independent code QA, an approved #4054 protocol and a private read-only replay with blinded labels. Keep the PR Draft until those conditions are satisfied. Roll back by deleting this module, its tests, and this documentation; there are no schema changes, persisted state, permissions, external writes, or runtime integrations.
