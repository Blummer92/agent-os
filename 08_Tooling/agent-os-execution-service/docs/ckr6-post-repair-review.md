# Post-repair review comment

After a verified coding repair, one pull request comment shows what changed and
what supports it. It is advisory: no gate reads it, it selects no lesson, and
neither it nor a lesson decision blocks authorized coding.

## Run it

From the repository root, with Python 3.11 or later:

```bash
python -m pip install \
  -e 08_Tooling/reusable-capability-registry \
  -e 08_Tooling/agent-memory-context-manager \
  -e 08_Tooling/workflow-scheduler \
  -e src \
  -e . \
  -e 08_Tooling/agent-os-execution-service
GITHUB_TOKEN=... python -m agent_os_execution_service.ckr6_repair_review --finding repair.json
```

This prints the comment. `--publish` posts it once per verified head, using only
the repository owner's credential. A rerun for the same head posts nothing. Two
runs at the same moment can both post, because GitHub has no conditional create;
the later one then prints `duplicate_of` with the comment to keep.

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
- **Verified.** It is produced only when both test workflows could be read, no
  test job on this head (the validation plan and frontend checks included)
  failed or is unfinished, and either aggregate validation succeeded, or the
  exact-ID baseline comparison succeeded and every named test is in the
  execution-service suite it compares. That comparison finds new failures only,
  so the comment then says that it does not prove each named test passed.
  A completed shard is not reported as passed. Other results, including a red
  gate, are listed under all workflow results.
- **Independent QA.** Only a GitHub approval or change request on this head by a
  person with access to this repository other than the PR author. Automated jobs
  and bot approvals are not reported as review, nor are approvals from accounts
  without access, which anyone can give in a public repository.
- **Earlier PRs.** The same code evidence as the
  [related-history review](pr-history-review.md). A shared file is stated as
  exactly that. A lesson is quoted only when a reviewed catalogue entry cites
  the PR, and never when this PR changes the catalogue itself.
- **Lesson candidate.** Shown as unapproved, and only when CKR5 finds a reusable
  rule. Approval stays with `lesson_approval` once the PR is Ready.

## Refusals

No comment is produced for a stale or closed head, an unverified repair, a
supporting test outside the suites that ran, a named test that is not in the
file, a focus outside the diff, or text that looks private (addresses, tokens,
local paths, private page or document links) or that carries an Agent OS marker. Choose another focus rather than editing the excerpt.

## Limits

Nothing runs this command automatically. The
[related-history review](pr-history-review.md) is the automatic one.
