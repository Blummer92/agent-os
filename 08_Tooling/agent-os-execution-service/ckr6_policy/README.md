# CKR6 lesson-fulfillment policy (protected)

`lesson_requirements.json` is the owner-approved requirement plan that the
trusted landing check (`agent_os_execution_service.ckr6_fulfillment_ci`, run by
`.github/workflows/agent-os-ckr6-lesson-fulfillment.yml`) reads from the
**default-branch checkout only**. A pull request cannot change the policy it is
judged by: the workflow checks out the default branch with
`persist-credentials: false`, never the PR head.

It ships empty (`"lessons": {}`), so any PR whose CKR6 lookup selected a lesson
is **red** until the owner approves a plan for that exact lesson revision.
A verified complete no-match, or a verified not-needed result, passes.

Schema (strict; unknown keys fail closed):

```json
{"version": 1, "lessons": {
  "LL-12": {
    "source_revision": "<exact Notion last_edited_time selected by CKR6>",
    "guidance_sha256": "<64-hex guidance digest selected by CKR6>",
    "criteria": [{
      "criterion_id": "restores-clock",
      "verifier": "junit_testcase_passed.py",
      "verifier_sha256": "<sha256 of verifiers/junit_testcase_passed.py bytes>",
      "workflow_path": ".github/workflows/agent-os-validation.yml",
      "job_name": "<exact Actions job name>",
      "artifact_name": "junit-plan-focused-{run_attempt}",
      "arguments": {"junit_member": "exec.xml", "testcase": "tests.test_x::test_restores_clock"}
    }]
  }}}
```

Rules enforced in code: at most 16 criteria per lesson; the lesson id,
revision and digest must all equal the CKR6 selection (a changed lesson needs a
re-approved entry); the verifier is re-hashed before every use and must match
`verifier_sha256`; evidence must come from the newest successful run of the
named workflow for the **exact current head** whose only PR association is this
PR, one successful named job, and one unexpired artifact whose sha256 (and
GitHub-reported digest, when present) is bound into the proof. A verifier
returns `True` only after evaluating that criterion against that artifact.

The policy root is fixed: `--policy-root` must name this directory in the same
checkout the running module was imported from (from the checkout root, the
relative path `08_Tooling/agent-os-execution-service/ckr6_policy`). Any other
path, a symlinked directory, policy file or `verifiers/`, or an installed
(non-checkout) module fails as `policy-root-untrusted` before any network
access. This binds policy to the executing code; it does not authenticate a Git
revision. The launcher must still check out default-branch code.

Producer provenance (blocking): GitHub's artifact records bind an artifact to a
run, not to the job that uploaded it. A criterion is proven only with an
authenticated `ProducerBinding` (repository, PR, head, workflow, run, attempt,
job, artifact id and downloaded sha256) from a trusted producer reader. None
exists yet, so every selected lesson stays red even with an approved plan.

Residual (owner decision): the artifact is produced by the PR's own workflow
run, so a verifier attests what that run reported, not an independent
re-execution. Add `ckr6_policy/` to CODEOWNERS / the trusted publisher's
authority paths, and make the check required, before relying on it.
