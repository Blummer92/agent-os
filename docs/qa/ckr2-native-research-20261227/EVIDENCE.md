# CKR2 December 27 evidence reconciliation — bounded native assessment follow-up

Source baseline: main@8f69ae4fad1bd3ba997de39d0000a9bb7af12960; issue #4492. This is an experimental QA change, **not** production integration or authorization.

## Primary observations

| Source | Exact revision | Observed result | Classification |
| --- | --- | --- | --- |
| [Schema probe #52171679074](https://github.com/Blummer92/agent-os/actions/runs/52171679074) | 9cc2351f73914cb5669cb9b06b1541a195fad592 | Offline controls passed. Four Qwen calls were VERIFIER-ACCEPTED; three produced expected lesson sets. The fourth (`cache-ttl`) was VERIFIER-ACCEPTED but wrongly selected LL-502. Workflow exited 4 by its first failing gold gate. | Model semantic false positive; schema failure **not** demonstrated in these four calls. |
| [Focused pilot #52171745281](https://github.com/Blummer92/agent-os/actions/runs/52171745281) | 9cc3ce0cd9b3f4592625e8f36ba4ab81ee214c75 | Eight offline coding fixtures passed reference/baseline checks, but protocol preflight stopped: `task_reference contains control characters`. No Qwen coding A/B arms executed. | Frozen pilot harness/data construction blocker; do not relax input validation. |
| CKR2 runtime v2/v3 evidence | 8f69ae4fad1bd3ba997de39d0000a9bb7af12960 | v2: 22 attempts; 17 verifier refusals, 3 model failures, 1 setup failure, 1 verified with zero selections. v3: 9 cases; 8 verifier refusals, 1 timeout, 32 invalid pointer instances. | Earlier experiments used synthetic host/session and fixture data; no authenticated live receiving-host receipt. |
| Original Qwen coding study | Earlier frozen experiment | 8 paired scenarios; all 16 arm files were infrastructure errors (`config.yaml` expected, `config.json` written). | Zero valid A/B comparisons. |

## Source-controlled correction under test

The `cache-ttl` synthetic lesson previously supplied the TTL exception as free-text `guardrail` / `avoid_when` but **no structured `applicability_cases` exclusion**. The receiving model was asked to infer an exclusion from prose, and selected LL-502 in a TTL-only case. The canonical `native_match_veto` explicitly protects structured source-owned exclusions but does not promise that all free-text guardrails are deterministic applicability rules. This is a fixture/semantic-evaluation gap; it is not proof that production CKR2 should guess or rewrite arbitrary guardrails.

This follow-up makes the synthetic TTL exclusion explicit in `applicability_cases`, checks the source veto even under a forced model-positive verdict, and clarifies the model's exclusion-first instructions. The experiment records both the model's relevant-ID set and CKR2's final selected-ID set, requiring each to match frozen expectations. No production selector, verifier or CKR6 governance code is changed.

## Acceptance and safety

- Check the offline exclusion-first controls and all four actual Qwen assessments in GitHub Actions.
- Preserve strict pointer, packet, task, source revision, and authority checks.
- No raw model response or task prose in uploaded result artifacts; only candidate IDs, status, refusal code, model-output hash, timings.
- A PASS here means only **synthetic Qwen + strict CKR2 contract demonstrated**. It does not qualify authenticated receiving host, source-owned Notion retrieval, coding improvement, protected CKR6 admission, or production enablement.
- The separate focused pilot needs a bounded diagnostic of the control-character **producer**, then one real mini-SWE-agent tool-use smoke and paired A/B before effect can be claimed. Do not normalize control chars silently.

Historical evaluation records must not be double-counted (the interrupted checkpoint duplicates v2). The authoritative Notion-backed Evidence Index / Backlog Reconciliation Ledger have **not** been edited by this branch; append once actual resulting evidence is independently checked.
