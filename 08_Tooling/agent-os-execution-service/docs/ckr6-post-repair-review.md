# Post-repair review comment

After a verified coding repair, one pull request comment shows what changed and
what supports it. It is advisory: no gate reads it, it selects no lesson, and
neither it nor a lesson decision blocks authorized coding.

## Run it

```bash
export PYTHONPATH="08_Tooling/agent-os-execution-service/src:08_Tooling/agent-memory-context-manager/src:."
GITHUB_TOKEN=... python -m agent_os_execution_service.ckr6_repair_review --finding repair.json
```

This prints the comment. `--publish` posts it once per verified head, using only
the repository owner's credential. A rerun for the same head posts nothing.

`repair.json`:

| Field | Required | Meaning |
| --- | --- | --- |
| `pr`, `head_sha` | yes | The open PR and its exact current head. |
| `explanation` | yes | One or two sentences, at most 400 characters. |
| `tests` | yes | 1-4 test files at that head, each `{"path", "name"}`. |
| `focus` | no | `{"path", "line"}` of the change to show, by new-side line. |
| `before_sha` | no | An earlier commit of this PR, to show only the repair. |
| `lesson` | no | The finding accepted by `lesson_approval --finding`. |

Without `focus`, the first edit in the most-changed code file is shown.

## What the comment can claim

- **Code.** A contiguous slice, at most 15 lines, of the patch GitHub returns for
  the compared commits. It is never rewritten or shortened inside a line.
- **Verified.** It is produced only when no suite job failed on this head and
  either aggregate validation succeeded, or the exact-ID baseline comparison
  succeeded and every named test is in the execution-service suite it compares.
  A completed shard is not reported as passed. Other results, including a red
  gate, are listed under all workflow results.
- **Independent QA.** Only a GitHub approval or change request on this head by
  someone other than the PR author. Automated jobs are not reported as review.
- **Earlier PRs.** The same code evidence as the
  [related-history review](pr-history-review.md). A shared file is stated as
  exactly that. A lesson is quoted only when a reviewed catalogue entry cites
  the PR.
- **Lesson candidate.** Shown as unapproved, and only when CKR5 finds a reusable
  rule. Approval stays with `lesson_approval` once the PR is Ready.

## Refusals

No comment is produced for a stale or closed head, an unverified repair, a
supporting test outside the suites that ran, a named test that is not in the file, a focus outside the diff, or text that looks
private (addresses, tokens, local paths, private page links) or that carries an
Agent OS marker. Choose another focus rather than editing the excerpt.

## Limits

Nothing runs this command automatically. The
[related-history review](pr-history-review.md) is the automatic one.
