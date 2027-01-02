# LikeC4 zoomed architecture overlay — Phase 2 Path A

Source-linked LikeC4 views showing which architecture gaps backlog PRs close.
Built on the sealed snapshot vocabulary; **no PR/repo code was executed**,
no GitHub writes were made. Evidence ceiling: SOURCE-DEFINED /
WORKFLOW-OBSERVED static audit at pinned SHAs. **Zero RUNTIME-VERIFIED edges.**

## Pins
`pins.json` — main `b95ac8c0a2a83d45ab3d8ff42901d107de150f52`, snapshot branch
`cd16bb9899ba1e66f2ef99b89eb1d4cb87b6b6a5` (sealed `architecture.c4` sha256
`b2b314cc381b490c831f9e90c49c6f1acf72c3e9d0016e39d71ab426b4718008`, verified),
10 PR heads (#4441 re-pinned to `589b8aa3`; Phase 1 `0d80ab98` superseded).
Re-pin before any reuse: heads decay.

## Layout
- `model/specification.c4` — existing 11 element kinds + 3 tags verbatim,
  plus documented evidence-class tag extension (no new element kinds).
- `model/overview.c4` — view `index` gap map (navigation arrows only).
- `model/views-01-03-ckr6.c4`, `views-04-06-qa.c4`,
  `views-07-08-11-12.c4`, `views-09-10-ckr2.c4` — views v01–v12.
- `sealed/` — sealed snapshot `architecture.c4` + `manifest.json` (reference;
  validate separately, never merge dirs with overlay or unified-lifecycle).
- `screenshots/` — PNG per view (13). `site/` — built static site.
- [Google Sheets evidence ledger](https://docs.google.com/spreadsheets/d/1CIONrtaFH0XoabSZ-xu79ZWM0Wipl_5pDmbA1YeaNHM/edit) — active editable ledger (163 edge rows, audit notes, and Markdown archive).\n- `EVIDENCE-LEDGER.md` — historical pinned offline fixture retained for\n  `tests/test_agent_os_architecture_overlay.py`; do not append new findings here.\n- `COMPLIANCE-REPORT.md`, `INSPECTION.md`,
  `link-check.txt`, `link-spotcheck.txt`, `link_check.py`.
- `tests/test_agent_os_architecture_overlay.py` in repo — 25 methods; sandboxed local run 2026-12-20: 24 pass, 1 skipped (network checks). Hosted CI has no architecture/overlay job yet, so CI does not exercise them.

## Repeatable build / validation (exact version; do not upgrade silently)
```bash
npx --yes likec4@1.61.1 validate --max-warnings 0 model
npx --yes likec4@1.61.1 build --base ./ -o site model
# first PNG export needs Playwright Chromium headless shell:
npx --yes playwright@1.64.1 install --only-shell chromium
npx --yes likec4@1.61.1 export png --flat -o screenshots model
python3 link_check.py
```
Verified 2026-12-20: validate ✓ (6 files, 0 warnings), build ✓,
export ✓ 13 views. Sealed model also validates alone.

## Proposed repo paths for the future architecture PR (not created)
Following the existing pipeline (`scripts/agent_os_architecture_live.py`
generates `architecture.c4`; workflow `.github/workflows/agent-os-architecture-live.yml`
validates `likec4@1.61.1` and publishes snapshot/preview):
- Overlay sources: `docs/architecture/overlay/model/*.c4` (hand-authored,
  beside `docs/AGENT_OS_LINKED_ARCHITECTURE.md`; NOT in unified_lifecycle,
  whose vocabulary/baseline differ).
- Active evidence ledger: [Google Sheet](https://docs.google.com/spreadsheets/d/1CIONrtaFH0XoabSZ-xu79ZWM0Wipl_5pDmbA1YeaNHM/edit).\n  The original `docs/architecture/overlay/EVIDENCE-LEDGER.md` remains a\n  frozen historical snapshot because the architecture regression test parses\n  its exact edge rows without network access. Do not treat it as the live ledger.\n- Compliance and pin fixture: `docs/architecture/overlay/COMPLIANCE-REPORT.md`,\n  `pins.json`.
- Screenshots: generated in CI preview artifact, not committed (PNG export
  does not exist in repo yet; add to architecture workflow preview job,
  one exact-head preview per PR, no overwrite).
- Tests: `tests/test_agent_os_architecture_overlay.py` (extend the existing
  5-file/57-method suite; also add overlay paths + scheduler_internals/
  storage_choices to the workflow PR path filter — known Phase 1 gap).
- Generator integration (later, separate approval): teach
  `agent_os_architecture_live.py` to emit/merge overlay views so previews
  regenerate per exact head instead of hand-maintained pins.

## Remaining (separate approvals)
1. Existing architecture tests + generator integration (executes repo code; separate approval).
2. Merge = owner per-PR call; CKR6 admission for the exact head required by the mutation gate.
3. Any runtime-verified evidence: requires authorized live runs/receipts per view.

## PR #4571: linked caller and QA zooms

[LikeC4 views 13-14](model/views-13-14-ckr6-retirement.c4) and [caller/consumer map](CKR6_MUTATION_GATE_CALLER_MAP.md) provide source-linked method, object and configuration detail at `e8aaecd0`. Older views remain historical with their own pins. The deleted workflow job, obsolete CLI, and unproven hosted QA connection are intentionally disconnected.
