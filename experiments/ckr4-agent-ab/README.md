# CKR4 real coding-agent A/B pilot — Gate A only

Part of #4520; coordinate with #4218, #1146, #4375 and #4054.

## Present capability

This PR **only qualifies real historical red coding tasks**, in isolated
checkout worktrees, using withheld tests from a frozen source revision. The
workflow is PR-triggered but **uses no model credentials, makes no API calls,
and produces no lesson-on/off result**. It cannot support a claim that an
external coding model received or used lesson guidance.

Development cases are historical LL-37 and LL-38 bugs already repaired in
PR #4512. They test the harness, not generalization or holdout accuracy.
Source baseline and hidden-test origin are frozen in `tasks.json`. A hidden
test modification, missing history or broken import fails qualification;
`pytest` must demonstrate actual pre-fix assertion failure (not a setup error).

## Execution

```
python -m unittest discover -s experiments/ckr4-agent-ab -p 'test_*.py' -v
python experiments/ckr4-agent-ab/preflight.py --offline --report /tmp/ckr4-agent-ab-offline.json
```

GitHub Actions [manual offline dispatch](/.github/workflows/ckr4-real-coding-ab-qualification.yml)
requires `expected_sha` and uses `contents: read`. A PR can run the
no-cost offline qualification without exposing secrets.

## Unmet gates before a *paid* experiment

1. Review and qualify one trusted GitHub-hosted, version-pinned Codex
   execution job with isolated clean task checkouts and no GitHub write token,
   plus an explicit owner API-spend acknowledgment and provider account cap.
   Pin model ID and reasoning effort, identical on/off run configuration and
   time/token/attempt ceilings; record independently observed token usage.
2. Integrate the **existing** CKR2/CKR6 selector and authenticated Notion
   reader. Select or abstain on the task before either model edits code; re-read
   the selected revision and verify guidance digest and source applicability.
   Do not introduce a second selector or insert an expected LL ID into a
   supposedly autonomous selection request.
3. Prove actual guidance delivery via provider request IDs, request-body
   digests and independent receipt readback; do not store raw private lesson
   text or prompt/trace artifacts in public GitHub Actions artifacts.
4. Run the same model and fixed coding task under two isolated arms with only
   lesson delivery varied. Blindly apply withheld tests *after* patch
   production; record failures, patches, hidden test outcomes, wall time,
   retries and provider token costs. Reuse the existing `lesson_impact.py`
   accounting comparator with independently qualified evidence.
5. Preserve a hard negative for false lesson selection and a no-match
   control. Record a one-pair result as **feasibility only**, not causal proof;
   reserve truly unseen tasks for a later holdout.

Do not enable live model calls or merge this experimental workflow simply
because the offline red-test qualification passes. No system provisioning,
Notion write, protected worker, merge authority or user Mac/Ubuntu is needed
for this *offline* gate.
