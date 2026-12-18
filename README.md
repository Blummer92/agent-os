# Agent OS architecture snapshot (preview)

Generated, read-only data. Do not edit by hand; the workflow
`.github/workflows/agent-os-architecture-live.yml` replaces it.

- Source commit: `6caebfeb63350e925824331cee29f39de0922985` (refs/pull/4421/head)
- Generated: 2026-12-18T18:51:37Z

## Retrieval contract

1. Read `manifest.json` first. `source_commit` is the exact commit the graph describes.
2. Check freshness: the snapshot is current only when `source_commit` equals the
   current commit of `main` (`GET https://api.github.com/repos/Blummer92/agent-os/commits/main`)
   and `generated_at` is less than 30 hours old.
   Otherwise say it is stale and name both commits. `status.json` reports the last
   publication attempt, including failures that left this snapshot in place.
3. For a consistent read, pin every later fetch to the commit of this branch you read
   the manifest from, and compare each file's sha256 with `manifest.json`.
4. Start from `query/index.json`. Do not download `graph.json` for a single question.
   - Find a symbol: `query/symbols.json` (short name -> id and shard file).
   - Its callers, callees, parameters and fields: `query/files/<path with / as __>.json`.
   - Workflows, triggers, jobs, `needs` and `if` guards: `query/workflows.json`.
   - Traced paths (admission, issue to task, lesson delivery, CI to PR, publishing):
     `query/paths/*.json`. A hop marked `unknown` has no static path; never fill it in.
   - What GitHub reported running: `query/workflow-observations.json`.
5. Every relationship names its source, target, type, evidence class, commit and a
   permalink. Follow the permalink before relying on it.

## Evidence classes

- `source-defined`: present in committed code or workflow YAML. Pyan3 call edges are approximate.
- `workflow-observed`: GitHub reported that a run or job executed or was skipped.
- `runtime-verified`: trusted execution evidence. Not connected yet; nothing is labeled this way.

A green check is never proof that Coder executed, received a lesson or contacted ModelGateway.

Raw base URL: https://raw.githubusercontent.com/Blummer92/agent-os/architecture-snapshot-preview/
