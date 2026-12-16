# Excluded Surface Baseline

## Purpose

Provide one shared reference for repository work surfaces that remain excluded
unless separately authorized.

## Baseline

Excluded unless separately authorized:

- merge or auto-merge
- issue closure
- direct protected-branch writes
- protected settings, rulesets, or required checks
- GitHub Actions workflow changes
- credentials, secrets, OAuth, IAM, tenant, billing, or permission changes
- production systems
- external-system writes
- governed fields or governed-field mutation
- source-of-truth changes
- classroom artifact routing or storage changes
- persistence paths
- material architecture, ownership, schema, compatibility, authority, workflow,
  protected-setting, production, or external-effect changes
- irreversible actions

## Use

Reference this file from issues, templates, overlays, and shared standards when
the same excluded-surface list would otherwise be repeated.

Managed GitHub issue `status:*` labels are non-authoritative readiness projections, not governed Notion/Sheets/Drive readiness fields. Their correction remains a GitHub write requiring the existing GitHub Service Agent label-mutation authorization and canonical readback; a label alone cannot establish or erase a substantive owner decision. Unknown or conflicting labels still fail closed.\n\nThis file restates existing authorization boundaries. It does not authorize work,
replace live verification, or create a new governance mechanism.

For protected settings, `separately authorized` means the exact mutation needs
its own current repository-owner or governing-path authorization. It does not
require a second execution identity or a generic admin-capable surface after that
authorization exists. The canonical GitHub Service Agent may execute an already-
authorized finite/content-bound protected-setting operation only when the
implementation fixes the repository, target, operation, and changed setting;
binds fresh pre-state; rejects stale, malformed, ambiguous, or expanded input;
performs immediate canonical readback; and has bounded rollback. If any invariant
or required execution capability is absent, the operation remains excluded and
fails closed. Arbitrary ruleset/branch-protection administration, permissions,
credentials, IAM, secrets, workflows, and unrelated protected-setting writes
remain excluded.

## Finite Advisory Workflow Authorization

GitHub Actions workflow changes remain excluded until separately authorized by the repository owner through the governing path. One explicit, current, bounded authorization may cover a finite set of related edits to an existing read-only, non-required advisory scanner job, its tests, documentation, and evidence reporting. The authorization must identify the repository, exact workflow/job, intended changes, permitted operations, and current source revision. It is not standing permission for future changes.

Within that same authorization, the canonical GitHub Service Agent may continue from implementation through validation and Draft PR handoff without repeatedly asking for the same decision, provided it verifies the current source and changed paths at each write. Scope drift, unknown or changed permissions/triggers, required-check or status-publisher changes, new workflows, or ambiguous authorization still require a fresh explicit decision. This does not authorize merging, closing issues, modifying protected settings, or bypassing required CI.

## Version

0.3.0

## Changelog

- 0.3.0: Clarify bounded reuse of an already-approved advisory workflow edit authorization without weakening excluded-surface controls.

- 0.2.0 clarifies #2644: exact finite protected-setting authorization may execute through the canonical GitHub Service Agent without a redundant second admin surface, while generic administration and missing safety invariants remain excluded.

- 0.1.0 initial shared excluded-surface baseline for #901.
