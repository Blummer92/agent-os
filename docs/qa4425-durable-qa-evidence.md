# QA-v2 — Durable cross-run evidence store: private GCS backend (Draft)

**2026-12-18** — Source contract and GitHub-hosted synthetic QA only.  
**Parent:** stacked on [#4423](https://github.com/Blummer92/agent-os/pull/4423), which is stacked on [#4391](https://github.com/Blummer92/agent-os/pull/4391).  
**Related bridge:** [#4422](https://github.com/Blummer92/agent-os/pull/4422).  
**Decision:** use one private transactional cloud-object namespace for QA records, not per-runner SQLite and not a public Git ref or GitHub artifact. **Nothing is deployed.**

## Architectural finding and repair

`ProtectedQARecordStore` already enforces insert-once for a single SQLite file but cannot establish global uniqueness across isolated GitHub-hosted machines. Two different local paths can both accept the same signed QA-v2 event. The new `GCSQARecordStore` implements the existing `put(record) -> bool`, `get(task, head)`, `bootstrap()` interface over one privately provisioned GCS bucket.

The **only remote authority-producing operation** is a write with `if_generation_match=0`. Google Cloud Storage guarantees the write can succeed only when no live object exists at that exact name, enforced by the service, even when clients race. A precondition failure is resolved by an independent exact record read: identical bytes return `False` (already stored); different/invalid content is a hard conflict. No application-level query-then-insert race or local lock is authoritative. Network failures after uncertain writes fail closed, permitting later *reconciliation*, never a speculative successful return.

The object key is `agent-os/qa-v2/v1/<sha256-original-task-id>/<exact-40-hex-pr-head>.json`. The payload is the **existing signed QA-v2 record**, with no new finding schema. Reads fetch and compare exact GCS generation and size before and after bounded download, parse unambiguous canonical JSON, and confirm the stored task/head identity. The normal QA-v2 reader separately verifies original owner approval, run/job/current head, QA-v2 HMAC, and linked issue.

The QA signer now accepts **only** two exact store classes: `ProtectedQARecordStore` or `GCSQARecordStore`. It still refuses worker-supplied arbitrary duck-typed storage. The protected host's `_qa_store` supports `AGENT_OS_QA_STORAGE_BACKEND=gcs` only with `AGENT_OS_QA_GCS_ENABLED=approved` and an explicitly configured private bucket; default remains local SQLite. This is opt-in, not automatic migration or promotion.

## Security and deployment constraints (all MUST be separately verified)

1. **Private bucket:** operator creates a dedicated GCS bucket, distinct from Scheduler and all public artifact stores, with uniform bucket-level access, public access prevention, and an intentionally selected **locked retention policy at least 365 days**. Locking retention is irreversible; it needs explicit operator approval. This PR creates no bucket, keys, IAM, endpoints or billing charges.
2. **Identity:** protected issuer host only, using Google ADC from an attached workload identity/service account; allow tightly scoped object create and read, but no object delete/update or bucket administration. The PR/worker Actions workflows receive **no GCS identity, OIDC write grant, signed QA key or protected owner approval credentials**.
3. **Access control:** the protected QA host is the sole signer. An independently authorized host/readback process accesses the same bucket; never pass a candidate-supplied bucket name or token. The backend must fail if the bucket configuration cannot be independently read or the uniform/locked retention preflight fails.
4. **Retention:** a locked policy prevents deletion during its retention term but is not mathematically permanent history beyond that term. Administrator deletion, loss of credential, project shutdown, cross-region service failure or disaster recovery needs an explicit governance plan. Ensure no principal with delete/update privileges can silently change evidence.
5. **Secret/candidate handling:** records can contain engineering findings and signed QA evidence. Store privately; do not use a public Git tag, PR comment or Actions artifact as the canonical body. A protected verifier must still check current grant and SHA after every read.
6. **Installation:** install the optional `agent-os-execution-service[qa-gcs]` distribution only on the protected host and configure `AGENT_OS_QA_STORAGE_BACKEND=gcs`, `AGENT_OS_QA_GCS_ENABLED=approved`, and `AGENT_OS_QA_GCS_BUCKET=<prequalified-private-bucket>`. The current host must have cloud object access. The CLI `qa-bootstrap` is preflight only in this mode.
7. **Live qualification:** create one signed canary under an owner-approved synthetic assignment in a **dedicated nonproduction protected bucket**. Independently run writer A, reader B and writer C on separate trusted executions using the same bucket, with simultaneous create, different payload conflict, lost ACK recovery, restart, permissions revoked, object tamper, and host currentness readback. Preserve run IDs, effective IAM, bucket configuration and exact object-generation evidence. Do **not** use production QA lesson records for the canary.
8. **Integration:** adopt #4423/#4391's protected issuer run/definition checks before writing. #4422 remains a read-only interface and must never hold the GCS signing credential or storage writer role. End-to-end CKR5 learning/Notion publication still requires separate review and authorization.

## Source + hosted evidence scope

| Scenario | Expected |
| --- | --- |
| Two independent `GCSQARecordStore` instances pointing at one backend | one signed record; authenticated QA-v2 reader returns the same outcome |
| 16 competing synthetic writers | exactly one returns new, 15 read back same |
| Two separate **Python processes** using one simulated remote service | exactly one creates, one replays; same signed record survives |
| Same original assignment/head with changed signed verdict | refuse conflict and preserve original |
| Lost successful upload response | refuse uncertain, subsequent identical signed reconciliation returns already-stored |
| Wrong signature, moved PR head, changed owner grant | existing QA-v2 reader refuses after remote read |
| Deleted/unauthorized object, changed generation, malformed or oversized body | fail closed, never treat as qualified |
| Unprotected bucket, non-uniform ACL or unlocked/short retention | refuse before any object write |
| Untrusted runtime attempts to enable GCS | explicit `approved` gate blocks; no worker credential |

The GitHub-hosted `qa4425-gcs-durable-state-qualification.yml` runs with **contents:read only**, no OIDC or secrets, and uses simulated remote-object APIs plus the real signing and QA-v2 verification code. These tests prove an implementation contract, including multi-process simulation—not live cross-GitHub-run remote persistence or effective GCP IAM. A passing workflow does NOT close the production durability finding until the live qualification above succeeds.

## Reuse / duplication review

- **Reused:** `qa_producer._record_key`, canonical QA-v2 record format, `attest_independent_qa`, `qa_outcome_reader`, `AuthenticatedQAOutcomeReader`, protected CLI store composition. No competing signer, MAC, catalog, learning decision, local file journal, Scheduler or Notion publisher.
- **Intentionally distinct:** GCS generation-precondition identity and locked retention replace single-file SQLite transaction semantics. Reusing `scripts.agent_os_notion_lessons_write.create_reservation` would incorrectly bind QA storage to a **public** Notion title reservation tag namespace and store no signed record; do not conflate at-most-once Notion creation with private QA evidence.
- **Future refactor:** if multiple cloud-backed stores emerge, move common record-key/canonical parsing into a protected QA record model module under the QA owner, preserving exact admissible store types. Do not prematurely generalize authorization or introduce shared mutable writer abstractions.
- **Not eliminated:** independently complete CKR5 catalog, protected assignment lookup, original signer/issuer deployment, Notion grant and later lesson reuse remain separate findings.

**Disposition:** The durable-store **code path is implemented**, but the original production finding is **NOT VERIFIED FIXED** until IAM/bucket provisioning and real independent-run readback/concurrency are demonstrated. Keep this stacked PR Draft and unmerged.
