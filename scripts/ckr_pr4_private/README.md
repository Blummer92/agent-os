# CKR6 #4318: private FTS5 capture and repeat (Draft / operator-only)

This is an **opt-in private operator utility**, not an approved data collection, a Notion connection, a production integration, or a new GitHub Actions workflow. It calls the **existing `orchestrate_lesson_retrieval()` complete-snapshot path** through `resolve_lesson_read_route()`. CKR11 owns `start_cursor`, repeated-cursor refusal, page and row bounds, and completeness; the utility only records the pages returned by that canonical path. `NotionReadOnlyAdapter` remains the original read-only Notion transport. No second paginator or dependence on the disposable #4026 capture harness. The separate replay command accepts only an independently issued SHA-256 pin. It does not modify the frozen #4026 capture/replay tooling, production CKR2/CKR6, selectors, flags, or Notion state.

**Stop before any private read** unless the repository owner has appointed an authorized Notion snapshot custodian, approved one exact #4318 capture, and designated a separate independent receipt verifier/issuer. Governance issue #4054 remains a paused blinded evaluation; running this one comparison does not ratify that study or authorize PR-5.

## Pinned identity

- `Blummer92/agent-os`, PR #4318 at `ca10b3f454319104c0a85c49d263c9f623b090af`.
- Exact CKR6 comment: `https://github.com/Blummer92/agent-os/pull/4318#issuecomment-7674974450`.
- The compact JSON representation of that original comment, delivered as `request.json` in the operator handoff, has SHA-256 `4958d0fa8abc243a95bf06a7dca415a0d8bcb9c964009867c8c8099e80b82502`. The utility rejects a different request; it does not substitute the public result card.
- The pinned **merged evaluator/runtime** is commit `4685bd5e72bad5f33b025f9600e9354bedab93b5` from #4320. The utility refuses any other checkout SHA, a dirty tracked/untracked checkout, or modules imported from outside that checkout.
- Historical live card: LL-126, **reference only**, never an expected replay answer, label or scoring hint.

## Approved execution (not performed by this PR)

Use a **private, access-controlled operator machine** with an owner-approved read-only Notion integration. Do **not** run this in a public PR CI job or use the one-time #4026 workflow. The FTS5 utility script must be copied from this Draft into an operator-controlled location **outside** the pinned checkout. Check out the merge SHA in a separate clean worktree, and install its existing memory manager, execution-service, workflow scheduler and other required project packages with editable imports from that checkout; do not use packages from another version.

Create a private owner-only directory and place the exact `request.json` inside it (retain its original bytes). The parent of a new capture directory must be owned by the invoking user and have mode `0700`. The script creates the capture directory `0700`, each page `0600`, and the receipt `0600`. The captured private Notion rows **must never be committed, uploaded as a public artifact, printed to a job log, or shared with Coder**.

### Step A — approved custodian captures once

```bash
# Example paths: all private. `CHECKOUT` must be a clean checkout at the exact merge SHA.
python /operator/agent_os_ckr_fts5_private_handoff.py \
  --checkout "$CHECKOUT" --request /private/fts5-4318/request.json \
  capture --output /private/fts5-4318/snapshot \
  --acknowledge-approved-capture
```

The `--acknowledge-approved-capture` flag is a deliberate operator assertion, **not** a cryptographic authorization or a way to self-appoint a custodian. This step requires existing `NOTION_TOKEN` and `AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID` bindings. It invokes the pinned `orchestrate_lesson_retrieval()` used by CKR6, with the ordinary `resolve_lesson_read_route()` executor, recording exactly the pages that the orchestrator dispatches. No new cursor state, page loop, query selection, completion policy, or Notion adapter is introduced. The existing CKR11 snapshot contract is up to **32 pages / 3,200 rows** (one provider page per canonical read); incomplete reads produce no receipt. On a complete read, the utility writes `page_NNN.json` and the `ckr500-canonical-snapshot/v1` receipt privately, pinned to the #4318 canonical query and the #4320 runtime. The captured UTC timestamp and source-revision watermark are retained. No "approved" digest is generated. Its UTC capture date is a **new snapshot**, not the historical live run.

If Notion is unavailable, pagination is incomplete, a cursor is malformed/repeated, a bound is exceeded, the request differs, or the runtime is wrong, capture fails without a complete receipt. Do not reuse a failed directory: investigate privately before obtaining any separate authorization for another capture.

### Step B — independent issuer approves receipt pin

A **different, authorized issuer** verifies approved provenance, query, page chain, row counts, snapshot completeness, captured UTC and owner consent; the issuer then supplies the SHA-256 of the exact `receipt.json` **through a separate approved channel**. The replay operator must not invent, calculate from the directory being tested, or self-approve the `--approved-receipt-sha256` value. Digest equality alone is not proof of Notion or issuer identity.

### Step C — replay twice on the pinned implementation

```bash
python /operator/agent_os_ckr_fts5_private_handoff.py \
  --checkout "$CHECKOUT" --request /private/fts5-4318/request.json \
  compare --snapshot /private/fts5-4318/snapshot \
  --approved-receipt-sha256 "$INDEPENDENTLY_APPROVED_SHA256" \
  --output /private/fts5-4318/replay
```

This invokes the existing `python -m agent_memory_context_manager.lesson_fts5_replay` twice with **identical** request, snapshot and custodian-approved digest. The existing evaluator validates the receipt, page hashes, query, normalization and pagination, computes canonical selected IDs/status/shortlist, and separately computes shadow FTS5 ordering and unqualified lexical leads. Each evaluator stdout stays privately saved as `run1.json`/`run2.json`; a successful scored, deterministic comparison is written as `private-comparison.json`. The only console message is a bounded status; private lesson IDs and raw data are not logged. The private report includes Python's `sqlite3.sqlite_version`, pinned merge SHA and approved receipt hash. The evaluator refusal or a mismatched second run fails closed.

Do not run this command with synthetic fixtures and call it a real comparison. Report **only owner-approved counts, IDs, and hashes** after independent review. Indicate whether LL-126 appears in canonical selected IDs, canonical shortlist, FTS5 shortlist or unqualified lexical leads, and what changed in order. It is not evidence that FTS5 improves relevance or that #4054 blinded scoring passed.

## Local technical QA

```bash
python -m unittest discover -s scripts/ckr_pr4_private -p 'test_*.py' -v
```

These stdlib tests verify the read-only page recorder, private receipt and replay boundaries using synthetic pages with a mocked CKR11 orchestrator. The existing production CKR11 orchestrator owns cursor sequencing and completeness; these mocks do not independently prove its live Notion behavior. A passing test never establishes live Notion access, approval, authenticated source provenance, independent digest issuance or real-data ranking.

## Non-goals and boundaries

No deployment, owner/issuer appointment, workflow/permissions change, private destination provisioning, live Notion read by this PR, auto-hashing approval, ledger write, lesson creation, code dispatch, merge or FTS5 activation. Keep Draft until independently reviewed. The one-time #4026 workflow remains unmodified, including its private destination and snapshot export prohibitions.