# Related-history review

On each pull request, one bot comment shows where the change touches code that an
earlier merged pull request wrote. It is advisory: it is not a required check, it
selects no lesson and it changes no CKR6 authorization.

## When it runs

`.github/workflows/agent-os-pr-history-review.yml` runs from `main` on
`pull_request_target` when a same-repository PR targeting `main` is opened,
pushed to, reopened or marked Ready. It posts first, then waits up to 35 minutes
for the test workflows and updates the same comment with their results.

To run it by hand, printing only: from the repository root, with Python 3.11 or
later:

```bash
python -m pip install \
  -e 08_Tooling/reusable-capability-registry \
  -e 08_Tooling/agent-memory-context-manager \
  -e 08_Tooling/workflow-scheduler \
  -e src \
  -e . \
  -e 08_Tooling/agent-os-execution-service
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
  characters, imports, comments and decorators do not count, nor do lines this
  change adds back elsewhere), or
- both change the same Python function or class, by qualified name.

PRs that only share a file are listed by number. A PR is listed separately as not
compared when its code could not all be read: GitHub left out a large patch, a
file read failed, or the request budget ran out. With no code evidence no comment
is posted; an existing one is updated to say so.

"Tests passed" is stated only when aggregate validation succeeded. When only the
baseline comparison ran, as on a Draft PR, the comment says there are no new
execution-service failures and that the full suite has not run.

## Limits

- A matching line or function is not proof that an earlier change or lesson
  applies, or that the earlier PR was correct.
- Only the most recent commits to each file are searched, so older history can be
  missed. A line moved between files is not traced.
- Definitions are found for Python only.
- A failed history read fails the job and leaves any earlier comment as it was;
  it is never reported as "no history".
- The publisher installs and runs the event's trusted `main` checkout. It reads
  PR-head code and diffs through GitHub as review data. The reviewed head is
  passed to the publisher only for evidence reads and a live head check before
  creating or updating the comment.

## Rollback

Delete the workflow file. No data or settings change.
