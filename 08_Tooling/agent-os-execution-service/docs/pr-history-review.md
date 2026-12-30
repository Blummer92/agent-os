# Related-history review

On each pull request, one bot comment shows where the change touches code that an
earlier merged pull request wrote. It is advisory: it is not a required check, it
selects no lesson and it changes no CKR6 authorization.

## When it runs

`.github/workflows/agent-os-pr-history-review.yml` runs on `pull_request` when a
PR is opened, pushed to, reopened or marked Ready. It skips forks, whose token
cannot comment. It posts first, then waits up to 35 minutes for the test
workflows and updates the same comment with their results.

Run it by hand, printing only:

```bash
export PYTHONPATH="08_Tooling/agent-os-execution-service/src:08_Tooling/agent-memory-context-manager/src:."
GITHUB_TOKEN=... python -m agent_os_execution_service.pr_history_review --pr N --head FULL_SHA
```

## What it compares

1. Up to 4 changed code files that existed before.
2. Up to 8 merged PRs into `main` whose commits changed those files, taken from
   up to 20 commits.
3. Every file of those PRs, read with the resumable history collector
   (`pr_history_resumable`) and ordered by the history index
   (`pr_history_index`). Nothing is stored between runs.

A PR is described only when there is code evidence:

- this change removes or rewrites a line that PR added (lines shorter than 24
  characters, imports, comments and decorators do not count), or
- both change the same Python function or class.

PRs that only share a file are listed by number. With no code evidence no comment
is posted; an existing one is updated to say so.

## Limits

- A matching line or function is not proof that an earlier change or lesson
  applies, or that the earlier PR was correct.
- Only the most recent commits to each file are searched, so older history can be
  missed. A line moved between files is not traced.
- Definitions are found for Python only.
- A failed history read fails the job; it is never reported as "no history".
- The job runs the reviewed head's own code, as other `pull_request` jobs do.

## Rollback

Delete the workflow file. No data or settings change.
