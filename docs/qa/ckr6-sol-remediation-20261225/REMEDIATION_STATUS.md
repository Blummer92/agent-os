# CKR6 remediation status — December 25, 2026

The architecture integration checkpoint repairs RC-003 and RC-016 and incorporates the previous follow-up. [Current implementation](IMPLEMENTATION_REPORT.md) · [Architecture findings](ARCHITECTURE_FINDINGS.md)

The earlier remediation was reviewed against GitHub main at `858c64b1be73594c9f54e07150355af7bfbdd5c6`. The findings below refer to the attached root-cause register. See the test evidence for local qualification and the draft PR for exact-head CI.

| Finding | Classification and status | Files and evidence | Remaining uncertainty |
| --- | --- | --- | --- |
| RC-002 | Production selector defect. Repaired. | `coding_knowledge_selection.py`, `test_ckr2_negation_hints.py`. The 25% numerator uses distinct evidence from independently satisfied positive cases of one lesson. | Review tied hints and overlapping terms against held-out lessons. |
| RC-004–006 | Selector defects. Explicit exclusions and success phrasing repaired. Negated exclusion scope narrowed. | Same files. The asserted part of “no live run, only repository-side metadata” can veto; a negated metadata assertion alone cannot. | RC-006 remains open for other negation constructions. The success rule recognizes a repair or failure outcome in the same subclause. |
| RC-015 | Gateway defect before enablement. Repaired. | `ckr6_model_gateway/admission.py`, `test_ckr6_model_gateway.py`. Reused requests at 121 and 359 seconds pass offline. Expired, future-dated, and stale fresh requests are refused. | Native host verification remains outstanding. |
| RC-023, RC-024 | Continuation and reporting defects. Partially repaired. | `autonomous_dispatch.py`, `test_ckr6_autonomous_e2e.py`. Failed or expired uncertain attempts surface as blocked, including legacy claimed state. Durable one-use fencing remains in force. | Recovering an authorized PR after a verified transient failure still needs a bounded reconciliation contract. Other pending and refusal classifications remain open. |
| RC-031 | Protected publisher defect. Repaired. | `learning_connection.py`, `protected_publisher.py`, `test_protected_publisher_repair.py`. A valid protected non-reusable event with no proposal settles with no provider calls or publication receipt. Held, malformed, and inconsistent outcomes remain unresolved. | Protected host and live publisher remain unverified. |
| RC-036 | Governance. App publisher implementation already exists on main. | `.github/workflows/agent-os-trusted-status-pilot.yml` contains the default-branch-only App job. The active ruleset still binds the aggregate to the GitHub Actions integration. | Owner rollout and independent positive and negative proof remain open. |
| RC-037 | Governance. Open. | Live ruleset `19123362` has strict up-to-date checks disabled and no merge-queue rule. | Owner must qualify and select enforcement. See the QA handoff. |
| RC-038 | Trusted publisher compatibility. Repaired for the job introduced by #4486. | `agent_os_trusted_status_publisher.py`, `test_agent_os_trusted_status_publisher.py`. The new job and its comparison step must succeed when present, including in protected shadow mode. | Qualify against the actual #4486 provider-run job inventory. |
| RC-042 | Mutation-reporting defect. Separate apply-ready patch. | Exact #4470 head. Replayed its attached ready-lane inventory with 1,027 killed, 304 surviving and four no-tests. The patch writes the counts before the gate rejects incomplete evidence. | PR integration and CI remain pending. |
| RC-039 | Command reconciliation. Integrated into draft #4488. | General ingress excludes CKR6 and Notion-write commands handled by their dedicated workflows. The live audit compares only commands routed to the general ingress job. | Historical incomplete receipts still surface until they age out. |
| RC-040 | Focused QA reporting. Integrated into draft #4488. | The scope step explicitly reports when no focused suite applies. A failed diff still fails the scope step. | Hosted focused QA ran and passed at 7c7a9d5bdb8e86305d85324264729dfda4c1e163. |
| RC-043 | Production selector mutation coverage. Prepared and integrated into draft #4488. | The opt-in `ckr6-production-selector` campaign targets the actual selector, retrieval orchestrator, and issue-start preflight. Both lanes prepared with fail-closed inventory and kill replay. | Both campaigns must run and qualify before making a mutation-score claim. |
| RC-053 | Failed-repair negative controls. Added and integrated into draft #4488. | Independent tests cover green or unresolved checks, missing or unknown check configuration, unknown mergeability, and a mismatched attempt. | Verify against the original survivor list in the next approved campaign. |
| RC-054 | Architecture coverage. Integrated into draft #4488. | Pyan3 scope includes Scheduler. Local source-linked graph produced 89 Scheduler file shards with no raw graph truncation. | Official LikeC4 validation and snapshot publication passed at b10bac3a0e1748e8c590be98ddc3348eee8acab8. |
| RC-045–047 | Test isolation and assertion defects. Repaired. | Execution-service `conftest.py`, result consumption and host preflight tests. Ambient Notion binding is cleared, failed-repair execution proves the stub ran, and the checkout fixture is independent of ambient umask. | Run the full package suite on the authorized runtime before merge. |

**Open implementation work.** RC-019 and RC-050 remain open. The RC-023/024 retry and RC-037 ruleset items remain pending the verification or owner action described above. #4478 already forwards the private receipt at the checked head for RC-018. Its delivery and publication-order claims are pending that PR’s own verification. RC-001 retains the existing threshold pending a labeled relevance oracle. The remaining register rows retain their archived classifications.

## Independent QA corrections, December 26, 2026

An independent review of this branch reproduced these defects in the first remediation and corrected them here.

| Finding | What was wrong | Correction |
| --- | --- | --- |
| RC-004–006 | The words exclude, excluded, forbidden, skip and skipped also removed tokens from exclusion evidence. A lesson that excludes "skipped integration suites" could then match a skipped-suite task. Symptoms such as "returns 403 forbidden" stopped matching. | These words now act only as a leading instruction and never on exclusion evidence. Phrasing such as "excluding X" or "ignore X" is still read as a mention of X, as on `main`. |
| RC-016 | The receipt collector asked for 50 completed runs. Most completed runs are skipped comments: 42 of the newest 50 when checked. Provable runs were dropped. | The collector asks for successful and failed runs separately. |
| RC-016 | The verifier listed runs from 24 hours before the request, although such runs can never match. The busiest live window held 194 of the 200 allowed runs. | The listing starts at the request time. |
| RC-043 | `ckr6-receipt-provenance` left 55 survivors on the positive lane at `5cdf8336f0452e6b12fed3aa67d06f8cc9c16377`. | Unreachable branches were removed and behavioural tests added. The pull request's own campaign run is the evidence for the result. |
| Views | Bounded LikeC4 views hide every edge that crosses a view. | A complete source view was added and the bounded views are labelled partial. |

RC-016 still refuses a run whose failed jobs were re-run, because the producer job then belongs to an earlier attempt. That is fail-closed.
