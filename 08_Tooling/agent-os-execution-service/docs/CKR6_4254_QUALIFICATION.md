# CKR6 deployment and qualification record for #4254

Status: unqualified. Complete this record for one explicitly approved test environment. Record provider IDs, revisions, digests, timestamps and evidence locations. Keep tokens, key material and private lesson contents out of evidence.

| Responsibility | Accountable component | Required deployment evidence |
| --- | --- | --- |
| Assignment authority | Existing engineering authorization source | Original owner decision ID, authorized repository, issue, operation and scope, validity window, criteria digest and current revocation generation |
| Trusted installation | Runner administrator | Runner group ID, allowed repository and exact workflow/ref restriction, reviewed default-branch SHA, installed package digest and trusted interpreter path. Verify installation before loading producer code |
| Current protected state | Protected state store | Durable volume identity, exclusive writer access, transactional lease and accepted-head cursor, backup and recovery procedure |
| Rollback detection | Independent witness service | Durable monotonic generation and state digest outside the store's restore and credential boundary. Missing or conflicting witness blocks admission |
| Dispatch and recovery | Trusted reconciliation host | Dispatch-only principal ID, durable intent before dispatch, reconciliation interval, lease deadline and provider correlation for ambiguous acknowledgments |
| Provider reads | Read-only GitHub principal | Independently verified identity and read permissions for issues, PRs, runs and artifacts |
| Signed evaluation | Default-branch CKR6 producer | Provider-attested run ID and attempt, source revision, signer key ID, exact current head and artifact ID/digest |
| Key lifecycle | Key administrator | Protected key creation location, activation time, rotation procedure and retired-key rejection test |
| Verdict publication | Dedicated status writer | Independently verified writer identity, allowed status context and tested revocation invalidation |
| CKR6 admission | Mutation gate | Independently reacquired grant, issue digest, current head, revocation, completed successful producer run and exact signed artifact |
| Overall validation | Agent OS Validation Gate | CKR6 evidence and every other required validation result on the same head |
| Alerts | Runtime operator | Delivery receipt for an expired lease, unavailable witness, failed producer and invalidated prior success |

## Hosted A to B procedure

1. Record test repository, issue, PR, base ref, trusted producer SHA, runner group and four distinct principal IDs. Obtain approval to run the producer and exercise revocation there. Record authorization and start time.
2. Create a single engineering assignment whose authenticated scope covers the test issue, allowed changes and continued CKR6 evaluation. Save its ID, criteria digest and initial comment inventory. If the issuer cannot express the required scope, stop and record the missing field.
3. Push an eligible commit A. Wait for scheduled reconciliation. Capture dispatch intent, provider run and attempt URL, workflow revision, artifact ID and digest, current head, CKR6 gate job and aggregate job. Require a completed producer and accepted current-head evidence.
4. Push an eligible descendant B. Repeat the same captures. Verify the accepted-head progression, unchanged grant ID, distinct current-head evaluation, and zero new owner CKR6 commands or manual reruns between A and B.
5. In the test environment, present the A receipt for B. Require a recorded rejection. Exercise a failing independent validation on an eligible head and retain both the successful CKR6 result and the failing overall decision.
6. Revoke the grant after a passing verdict. Allow reconciliation to run. Verify that current admission rejects the previous receipt and that the published result is invalidated. Save the revocation generation, timestamps and check URLs.
7. Have an independent reviewer compare provider records with the evidence archive, verify artifact hashes and sign off on each criterion in #4254. Missing observations remain open.

Production rollout requires separate authorization. This document records no credential provisioning, workflow dispatch or successful hosted trial.
