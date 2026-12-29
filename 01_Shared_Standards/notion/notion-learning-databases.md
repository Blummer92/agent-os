# Notion Learning Databases

- Use bug log for bugs, pattern library for reusable patterns, lessons database for durable but scoped lessons.

## Lessons Learned Database Fields

Reference schema for the live "Lessons Learned" database (Curriculum
Operations Hub), so agents don't need to re-fetch it from Notion each
time. Confirm the live schema before writing if it may have changed.

- `Lesson ID` (unique ID / auto-increment) — stable logical identity; CKR11
  lesson activation uses this, never the Notion page URL, as `lesson_id`.
  Query it with a `unique_id` number filter.
- `Lesson Learned` (title) — short summary.
- `Status` (select) — `New | Applied | Needs follow-up | Archived note`.
  Present on the live data source; do not assume it is absent. Query it with a
  `select` filter; a `status` filter is rejected with HTTP 400 (#3032).
- `Owner / Agent` (text) — which agent/tool produced this.
- `What Happened` (text)
- `What To Do Next Time` (text)
- `Guardrail` (text)
- `Severity` (select) — Low, Medium, High, Critical.
- `Learning Type` (select) — Mistake, QA feedback, Testing lesson,
  Deployment lesson, Scope/permission lesson, Trigger lesson.
- `Area` (select) — Curriculum, Automation, Dashboard, Governance,
  Documentation, Testing.
- `Applies To` (multi-select) — Apps Script, Google Workspace, Drive,
  Notion, Curriculum, Dashboard, Deployment, Instructional Materials.
- `Source Type` (select) — Task, ADR, Incident, Reflection, Manual.
- `Source Link` (url)
- `Follow-up Needed?` (checkbox)
- `Surface Before Work?` (checkbox)
- `Usage Count`, `Recurrence Count` (number) — present on the live data
  source (verified 2026-10-08, #3418). Material use means one verified
  application of a lesson per mission, NOT retrieval, ranking, or a repeated
  reference. `lesson_learning_metrics.verified_lesson_application_events`
  now derives those deduplicated events from the existing owner-authored
  application receipts and trusted CKR6 result verifier. Source revision,
  lesson ID and task reference remain independently bound; skipped, forged,
  stale and duplicate receipts never increase the derived event count.
  `Recurrence Count` still tracks actual recurrence, not use.
  The metrics and CKR2 receiving model remain read-only: a protected,
  owner-controlled Notion writer must reconcile verified events with the
  existing counter and audit each update exactly once. **This writer is not
  yet connected for automatic counter mutation**; direct human-authorized
  updates require exact page readback and an application evidence link.
- `Related Task`, `Related Automation` (relations) — set only if a
  matching record already exists; do not create one just to link it.

## Version
0.1.5

## Changelog
- 0.1.5 defines receipt-backed, mission-deduplicated lesson-use event projection and preserves the separate owner-controlled Notion counter reconciliation boundary (#4514).
- 0.1.4 documents the live `Usage Count` and `Recurrence Count` number properties (#3418) and that they are not automatically written.
- 0.1.3 pins the live-verified `Lesson ID` (unique ID) and `Status` (select)
  property types and their query filter types (#3032).
