# CKR6 live canary — issue #4370

This is a deliberately inert test artifact for the real GitHub-to-Notion CKR6 selection and source-verification path.

## Canary task

Review whether a selected Lessons Learned row has an authentic original Notion URL, stable lesson identity, matching source revision and guidance SHA-256 digest before any coding-model guidance is claimed. Check the CKR6 exact-head evidence and guardrail QA reporting against this change.

Candidate for comparison: LL-15, observed in a prior issue #4310 integration run. This file does not assert that LL-15 must be selected or is still current.

## Pass/fail assertions

- The authenticated owner issues exactly one bounded CKR6 request naming this issue, this Draft PR, and the exact 40-hex head SHA.
- The live hosted workflow replies on the correct thread with a parseable signed result card or a reasoned refusal.
- Any selected lesson has verified identity, revision, digest and original Notion source link if the source actually supplies a verifiable link.
- An absent or unverified code anchor is reported as such, not invented from this Markdown fixture.
- The card does not conflate selection, launch binding, model-provider receipt, coder application or independent guardrail QA.
- There is no public posting of private selected lesson instructions without exact-digest owner publication approval.
- Failure to select exactly one lesson is recorded as a genuine result, never hidden by broadening the task or relaxing the selector.

## Safety boundary

No code execution or deployment from this fixture; no merge into main; no provider request, credential or Notion write. Stage 2 (one real provider call) and Stage 3 (guided coding/independent QA) require separately configured isolated-host prerequisites and owner approval.
